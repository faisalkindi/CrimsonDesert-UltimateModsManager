"""Game files that share a name inside one archive.

``parse_pamt`` keeps a path's first folder and its name, so in 0004 both
``sound/bin__/windows/a.pasound`` and ``soundcommon/bin__/windows/a.pasound``
come out as ``sound/a.pasound``. Most names are used once per archive and the
short path is enough; for the others only the whole path says which file is
meant. This module finds those names, and tells from what a mod gives (its
folder, its archive number, its archive index) which file it is. What can't
be told is refused by name, never guessed.
"""
from __future__ import annotations

import logging
import os
from collections.abc import Iterable
from dataclasses import replace
from functools import lru_cache
from pathlib import Path

from cdumm.archive.paz_parse import PazEntry, parse_pamt

logger = logging.getLogger(__name__)

_SHOWN = 6


def _norm(path: str) -> str:
    return path.replace("\\", "/").strip("/").lower()


def _base(path: str) -> str:
    return _norm(path).rsplit("/", 1)[-1]


def _record(e) -> tuple[int, int, int, int]:
    return e.paz_index, e.offset, e.comp_size, e.orig_size


@lru_cache(maxsize=24)
def _names(pamt: str, _mtime_ns: int, _size: int
           ) -> dict[str, str | tuple[PazEntry, ...]]:
    """Name -> its whole path, or every entry when files share the name."""
    found: dict[str, list[PazEntry]] = {}
    for e in parse_pamt(pamt, full_paths=True):
        found.setdefault(_base(e.path), []).append(e)
    return {
        name: (tuple(replace(e, full_path=e.path) for e in es)
               if len({_norm(e.path) for e in es}) > 1 else es[0].path)
        for name, es in found.items()}


def _names_of(pamt: str | Path) -> dict[str, str | tuple[PazEntry, ...]]:
    try:
        st = os.stat(pamt)
        return _names(str(pamt), st.st_mtime_ns, st.st_size)
    except (OSError, ValueError) as e:
        logger.debug("names of %s not read: %s", pamt, e)
        return {}


def same_name_entries(pamt: str | Path, path: str) -> tuple[PazEntry, ...]:
    """The entries of ``pamt`` that have the name ``path`` ends with, their
    ``path`` whole, when there are several files of that name; else ()."""
    es = _names_of(pamt).get(_base(path))
    return tuple(replace(e) for e in es) if isinstance(es, tuple) else ()


def whole_path(pamt: str | Path, entry) -> str | None:
    """The whole path of a record of ``pamt``, or ``None``."""
    es = _names_of(pamt).get(_base(entry.path))
    if es is None or isinstance(es, str):
        return es
    paths = {e.path for e in es if _record(e) == _record(entry)}
    return paths.pop() if len(paths) == 1 else None


def settle_path(given: str, paths: Iterable[str]) -> str | None:
    """The one of ``paths`` that ``given`` names, or ``None``: the path
    itself, with or without folders of the mod's own before it, or an end of
    it that only one of them has."""
    g = "/" + _norm(given)
    by_norm = {"/" + _norm(p): p for p in paths}
    hits = [n for n in by_norm if g.endswith(n)]
    if hits:
        return by_norm[max(hits, key=len)]
    hits = [n for n in by_norm if n.endswith(g)]
    return by_norm[hits[0]] if len(hits) == 1 else None


def settle_entry(given: str, entries: list[PazEntry],
                 chosen: PazEntry) -> PazEntry | None:
    """Which of ``entries`` (of any archive, as an index of short paths has
    them) a mod's ``given`` path names, or ``None``. ``chosen`` is preferred
    among archives that hold the same path.

    An entry whose name is shared inside its archive comes back with its
    whole path as ``path`` and ``full_path``.
    """
    if "/" not in given.replace("\\", "/").strip("/"):
        return None
    numbers = {p for p in _norm(given).split("/")[:-1]
               if len(p) == 4 and p.isdigit()}
    in_dir = [e for e in entries if Path(e.paz_file).parent.name in numbers]
    whole = [(e, w) for e in in_dir or entries
             if (w := whole_path(Path(e.paz_file).parent / "0.pamt", e))]
    paths = [w for _e, w in whole]
    path = settle_path(given, paths)
    if path is None and in_dir:
        # Read from the archive number on, without the mod's own folders
        parts = _norm(given).split("/")
        after = max(i for i, p in enumerate(parts) if p in numbers) + 1
        path = settle_path("/".join(parts[after:]), paths)
    if path is None:
        return None
    hits = [e for e, w in whole if _norm(w) == _norm(path)]
    hit = next((e for e in hits if e is chosen), hits[-1])
    if same_name_entries(Path(hit.paz_file).parent / "0.pamt", path):
        return replace(hit, path=path, full_path=path)
    return hit


def places_text(pamt_dir: str, entries: Iterable[PazEntry]) -> str:
    """``0004/sound/bin__/windows, 0004/soundcommon/bin__/windows``"""
    folders = sorted({
        f"{pamt_dir}/{e.path.rpartition('/')[0]}".strip("/")
        for e in entries})
    more = len(folders) - _SHOWN
    return ", ".join(folders[:_SHOWN]) + (f", +{more}" if more > 0 else "")


def left_out_at_import(path: str, places: str) -> str:
    """Said by the import (``said.same_name_import``)."""
    return (f"{path} was not installed: the game has that file name in "
            f"several folders ({places}), and the mod does not say which "
            f"one it means.")


def left_out_at_apply(mod: str, path: str, places: str) -> str:
    """Said by Apply (``said.same_name_apply``)."""
    return (f"'{mod}' was installed without {path}: the game has that file "
            f"name in several folders ({places}), and the mod does not say "
            f"which one it means. If the mod does name the folder, an older "
            f"CDUMM version imported it: import it again.")


def settle_overlay_entries(
    game_dir: Path, entries: list[tuple[bytes, dict]],
) -> tuple[list[tuple[bytes, dict]], list[str]]:
    """Take out the entries whose file can't be told from another one of the
    same name. Returns the rest and one message per entry taken out.

    What an import or a patch handler could settle carries ``full_path``.
    A short path without it is a guess, unless it is itself the whole path
    of one of the files and the delta was not made from another one.
    """
    kept: list[tuple[bytes, dict]] = []
    said: list[str] = []
    for body, meta in entries:
        pamt_dir = str(meta.get("pamt_dir") or "").strip("/\\")
        path = str(meta.get("entry_path") or "")
        if meta.get("full_path") or not pamt_dir or not path:
            kept.append((body, meta))
            continue
        same = same_name_entries(Path(game_dir) / pamt_dir / "0.pamt", path)
        if same:
            made_from = {
                _norm(e.path) for e in same
                if _record(e) == (
                    meta.get("paz_index"), meta.get("vanilla_offset"),
                    meta.get("vanilla_comp_size"),
                    meta.get("vanilla_orig_size"))}
            if (_norm(path) not in {_norm(e.path) for e in same}
                    or made_from - {_norm(path)}):
                said.append(left_out_at_apply(
                    str(meta.get("mod_name") or "?"), f"{pamt_dir}/{path}",
                    places_text(pamt_dir, same)))
                continue
        kept.append((body, meta))
    return kept, list(dict.fromkeys(said))
