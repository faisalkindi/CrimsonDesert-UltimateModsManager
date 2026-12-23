"""Which cards of the mod list came out of one mod's archive.

An archive can hold more than one thing CDUMM keeps on a card of its own:
an overlay (or an archive pack) and a ``.field.json``, several
``.field.json`` files, a byte-patch JSON next to an archive. The first one
is the mod's card (the primary), the others are its companions.

Without a record of that, an update of the mod reused the primary's card
and added every companion again. ``mod_companions`` keeps, for each
primary, the files whose cards came with it, so an update finds them:

* ``kind``: ``f3`` (a ``.field.json``), ``json`` (a byte-patch JSON) or
  ``files`` (loose game files);
* ``file``: the file's path in the archive;
* ``mod_id``: its card. The primary's own id where the primary itself came
  from that file. NULL once the user has removed the card: an update then
  leaves it out instead of bringing it back.

Nothing here commits.
"""
from __future__ import annotations

import json
import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

F3, JSON, FILES = "f3", "json", "files"


@dataclass
class _Row:
    kind: str
    file: str
    title: str
    mod_id: int | None


@dataclass
class Claim:
    """What an update does with one file of the new version."""

    mod_id: int | None = None   #: the card to update; None: a new card
    removed: bool = False       #: the user removed its card
    old_file: str | None = None  #: the name it was recorded under


def _norm(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def _base(file: str) -> str:
    return file.replace("\\", "/").rsplit("/", 1)[-1].lower()


def _rows(db, primary_id: int | None) -> list[_Row]:
    if primary_id is None:
        return []
    try:
        return [_Row(k, f, t or "", m) for k, f, t, m in db.connection.execute(
            "SELECT kind, file, title, mod_id FROM mod_companions "
            "WHERE primary_id = ? ORDER BY kind, file",
            (primary_id,)).fetchall()]
    except Exception as e:  # noqa: BLE001 - never costs an import
        logger.debug("companions of mod %s not read: %s", primary_id, e)
        return []


def _pair(old: list[_Row], new: list[tuple[str, str]]) -> dict[str, _Row]:
    """The old row for each new ``(file, title)``: the same path, else the
    same file name, else the same title, else the only one left of each
    (a file renamed with its version number). A name or title that several
    share pairs nothing."""
    out: dict[str, _Row] = {}
    left_old, left_new = list(old), list(new)

    def match(key_old: Callable[[_Row], str],
              key_new: Callable[[tuple[str, str]], str]) -> None:
        olds: dict[str, list[_Row]] = {}
        news: dict[str, list[tuple[str, str]]] = {}
        for r in left_old:
            olds.setdefault(key_old(r), []).append(r)
        for n in left_new:
            news.setdefault(key_new(n), []).append(n)
        for key, ns in news.items():
            rs = olds.get(key, [])
            if key and len(ns) == 1 and len(rs) == 1:
                out[ns[0][0]] = rs[0]
                left_old.remove(rs[0])
                left_new.remove(ns[0])

    match(lambda r: r.file.lower(), lambda n: n[0].lower())
    match(lambda r: _base(r.file), lambda n: _base(n[0]))
    match(lambda r: _norm(r.title), lambda n: _norm(n[1]))
    if len(old) == len(new) == len(left_old) == len(left_new) == 1:
        out[left_new[0][0]] = left_old[0]
    return out


def _adopt_unrecorded(db, primary_id: int, kind: str,
                      files: list[tuple[str, str]],
                      names: Iterable[str]) -> dict[str, int]:
    """Cards an import made before CDUMM recorded companions. They were
    added right after the primary, from a Format 3 file with the same
    title, under the primary's name or their own title. Only such a card
    is taken for a companion; anything less certain stays alone."""
    if kind != F3 or not files:
        return {}
    try:
        taken = {m for (m,) in db.connection.execute(
            "SELECT mod_id FROM mod_companions WHERE mod_id IS NOT NULL"
        ).fetchall()}
        rows = db.connection.execute(
            "SELECT id, name, json_source FROM mods WHERE id > ? AND id <= ? "
            "AND json_source IS NOT NULL AND json_source != '' ORDER BY id",
            (primary_id, primary_id + len(files))).fetchall()
    except Exception as e:  # noqa: BLE001
        logger.debug("unrecorded companions of %s not read: %s", primary_id, e)
        return {}
    known = {_norm(n) for n in names}
    out: dict[str, int] = {}
    for mid, name, source in rows:
        title = _norm(f3_title(Path(source)))
        if mid in taken or not title:
            continue
        same = [f for f, t in files if _norm(t) == title and f not in out]
        if len(same) == 1 and _norm(name) in known | {title}:
            out[same[0]] = mid
    return out


def f3_title(path: Path) -> str:
    """The title a Format 3 file gives itself ('' when it has none)."""
    try:
        with open(path, encoding="utf-8-sig") as f:
            doc = json.load(f)
        info = doc.get("modinfo")
        info = info if isinstance(info, dict) else {}
        return str(info.get("title") or info.get("name")
                   or doc.get("title") or doc.get("name") or "")
    except (OSError, ValueError, AttributeError):
        return ""


def claim(db, primary_id: int | None, kind: str,
          files: list[tuple[str, str]],
          names: Iterable[str] = ()) -> dict[str, Claim]:
    """A :class:`Claim` for each ``(file, title)`` of the new version.
    ``names``: what the primary is or was called, for cards imported
    before companions were recorded."""
    out = {f: Claim() for f, _t in files}
    if primary_id is None or not files:
        return out
    old = [r for r in _rows(db, primary_id)
           if r.kind == kind and r.mod_id != primary_id]
    if old:
        for file, row in _pair(old, files).items():
            out[file] = Claim(row.mod_id, row.mod_id is None, row.file)
        return out
    for file, mid in _adopt_unrecorded(
            db, primary_id, kind, files, names).items():
        out[file] = Claim(mid)
    return out


def own_file(db, primary_id: int | None, kind: str) -> str | None:
    """The file the primary's own card came from, where that is recorded."""
    for r in _rows(db, primary_id):
        if r.kind == kind and r.mod_id == primary_id:
            return r.file
    return None


def record(db, primary_id: int | None, kind: str, file: str, title: str,
           mod_id: int | None, old_file: str | None = None) -> None:
    """Note that ``file`` of the primary's archive is on card ``mod_id``."""
    if primary_id is None or mod_id is None:
        return
    try:
        if old_file is not None and old_file != file:
            db.connection.execute(
                "DELETE FROM mod_companions WHERE primary_id = ? AND "
                "kind = ? AND file = ?", (primary_id, kind, old_file))
        db.connection.execute(
            "INSERT OR REPLACE INTO mod_companions "
            "(primary_id, kind, file, title, mod_id) VALUES (?, ?, ?, ?, ?)",
            (primary_id, kind, file, title, mod_id))
    except Exception as e:  # noqa: BLE001 - the card itself is imported
        logger.warning("companion %s of mod %s not recorded: %s",
                       file, primary_id, e)


def switch_off_unshipped(db, primary_id: int | None,
                         shipped: set[tuple[str, str]]) -> list[str]:
    """Disable the companions whose file the new version no longer has
    (``shipped``: the ``(kind, file)`` pairs it has). The cards stay, for
    the user to remove. Returns the names of those that were on."""
    off = []
    for r in _rows(db, primary_id):
        if r.mod_id is None or r.mod_id == primary_id \
                or (r.kind, r.file) in shipped:
            continue
        row = db.connection.execute(
            "SELECT name, enabled FROM mods WHERE id = ?",
            (r.mod_id,)).fetchone()
        if row and row[1]:
            db.connection.execute(
                "UPDATE mods SET enabled = 0 WHERE id = ?", (r.mod_id,))
            off.append(row[0])
    return off


def primary_of(db, mod_id: int) -> int:
    """The mod card ``mod_id`` came with, or ``mod_id`` itself."""
    try:
        row = db.connection.execute(
            "SELECT primary_id FROM mod_companions WHERE mod_id = ? "
            "ORDER BY primary_id = mod_id DESC LIMIT 1",
            (mod_id,)).fetchone()
        return int(row[0]) if row else mod_id
    except Exception as e:  # noqa: BLE001
        logger.debug("primary of mod %s not read: %s", mod_id, e)
        return mod_id


def hand_over(db, old_primary: int, new_primary: int,
              remove: Callable[[int], object],
              names: Iterable[str] = ()) -> None:
    """Before ``old_primary`` is removed for ``new_primary``, the same mod
    imported anew: give each new companion the old one's place in the list,
    its on/off state and folder, and ``remove`` the old one. A companion
    the user had removed comes back switched off. One the new version has
    no file for is switched off."""
    new_rows = [r for r in _rows(db, new_primary)
                if r.mod_id is not None and r.mod_id != new_primary]
    old_rows = [r for r in _rows(db, old_primary) if r.mod_id != old_primary]
    pairs: list[tuple[_Row | None, _Row]] = []
    for kind in (F3, JSON, FILES):
        new = [(r.file, r.title) for r in new_rows if r.kind == kind]
        by_file = {r.file: r for r in new_rows if r.kind == kind}
        old = [r for r in old_rows if r.kind == kind]
        if old:
            found = _pair(old, new)
            pairs += [(by_file[f], r) for f, r in found.items()]
            pairs += [(None, r) for r in old if r not in found.values()]
        else:
            pairs += [(by_file[f], _Row(kind, f, "", mid)) for f, mid in
                      _adopt_unrecorded(db, old_primary, kind, new,
                                        names).items()]
    for new_row, old_row in pairs:
        if old_row.mod_id is None:
            continue
        state = db.connection.execute(
            "SELECT enabled, priority, group_id FROM mods WHERE id = ?",
            (old_row.mod_id,)).fetchone()
        if state is None:
            continue
        if new_row is None:
            db.connection.execute(
                "UPDATE mods SET enabled = 0 WHERE id = ?", (old_row.mod_id,))
            continue
        db.connection.execute(
            "UPDATE mods SET enabled = ?, priority = ?, group_id = ? "
            "WHERE id = ?", (*state, new_row.mod_id))
        db.connection.commit()
        remove(old_row.mod_id)
    db.connection.commit()
