"""Whether what comes with a DLC may be changed in a save, and why not.

Qt-free, and for every part of the save editor. The game refuses to load a
save with DLC things in it when the DLC isn't there, so all of these have to
hold (:func:`access`):

* the game folder has the DLC, and CDUMM reads its tables;
* Steam's own list of what is installed (``appmanifest_3321460.acf``) says
  the game is fully installed, with the DLC's part of it, and the DLC isn't
  turned off;
* the game itself wrote the DLC's number in this save's ``lobby.save``.

That is *installed through Steam*, not proof of owning it: the list is the
computer's, and can be a little out of date. Without the list, as in other
stores, the DLC's things stay locked.

Nothing here writes. In particular the number in ``lobby.save`` is never
put in or taken out: it is how the game keeps a save from losing things.
"""
from __future__ import annotations

import logging
import os
import re
import struct
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from pathlib import Path

from cdumm.engine.mod_maker_data import TABLE_GROUP, Catalog, _peek_table
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

__all__ = ["DLC_1", "DlcAccess", "access", "app_id", "changed", "folder",
           "name", "read_acf", "remember", "steam_says"]

#: the only one there is: ``dlc/dlc_01``
DLC_1 = 1
_NAMES = {DLC_1: "Charting the Unknown"}
#: the tables that have to be readable, whatever the DLC is asked for
TABLES = ("knowledgeinfo", "regioninfo", "missioninfo", "questinfo")
#: the bit of Steam's StateFlags for "fully installed"
_INSTALLED = 4


@dataclass(frozen=True)
class DlcAccess:
    """What may be done with a DLC's things in one save."""

    number: int
    name: str
    #: why they are locked, for the user, or ""
    why: str = ""
    #: the DLC's tables can be read, so its things can at least be shown
    readable: bool = False

    @property
    def open(self) -> bool:
        return not self.why


def name(number: int) -> str:
    return _NAMES.get(number, f"DLC {number}")


def folder(game_dir: Path | str, number: int = DLC_1) -> Path | None:
    """The DLC's folder in the game's, or None."""
    try:
        return next((p for p in sorted((Path(game_dir) / "dlc").iterdir())
                     if p.name.lower() == f"dlc_{number:02}"
                     and p.is_dir()), None)
    except OSError:
        return None


def app_id(dlc: Path) -> str:
    """The DLC's own number in the store: a text at the start of a signed
    file. Raises :class:`ValueError` or :class:`OSError`."""
    data = (dlc / "meta" / "0.paeid").read_bytes()
    size = struct.unpack_from("<I", data)[0] if len(data) > 4 else 0
    text = data[4:4 + size]
    if not 0 < size <= 20 or len(data) <= 4 + size \
            or not re.fullmatch(rb"[1-9][0-9]*", text):
        raise ValueError("an unknown 0.paeid")
    return text.decode("ascii")


# ── Steam's list ───────────────────────────────────────────────────────

_TOKEN = re.compile(r'\s*(?:"((?:[^"\\]|\\.)*)"|([{}])|(//[^\n]*))', re.DOTALL)


def read_acf(text: str) -> dict:
    """Steam's text files as dicts, the keys in lower case. Raises
    :class:`ValueError` when one isn't whole."""
    top: dict = {}
    stack, key, at = [top], None, 0
    end = len(text.rstrip("\0 \t\r\n"))
    while at < end:
        m = _TOKEN.match(text, at)
        if m is None:
            raise ValueError(f"not understood at {at}")
        at = m.end()
        if m[3] is not None:
            continue
        if m[2] == "{":
            if key is None or len(stack) > 32:
                raise ValueError(f"a list without a name at {at}")
            new: dict = {}
            stack[-1][key] = new
            stack.append(new)
            key = None
        elif m[2] == "}":
            if key is not None or len(stack) == 1:
                raise ValueError(f"a list ends too early at {at}")
            stack.pop()
        elif key is None:
            key = re.sub(r"\\(.)", r"\1", m[1]).lower()
        else:
            stack[-1][key] = re.sub(r"\\(.)", r"\1", m[1])
            key = None
    if key is not None or len(stack) != 1:
        raise ValueError("it ends too early")
    return top


def _part(x: dict, key: str) -> dict:
    got = x.get(key)
    return got if isinstance(got, dict) else {}


def _is_in(game_dir: Path, installed: Path) -> bool:
    """Whether the game's folder is the one Steam installed, or in it (on a
    Mac it is)."""
    def plain(p: Path) -> str:
        return os.path.normcase(os.path.abspath(p))
    want = plain(installed)
    return any(plain(p) == want for p in (game_dir, *game_dir.parents))


def steam_says(game_dir: Path | str, dlc_app: str, title: str) -> str:
    """Why Steam's list doesn't show the DLC as installed, or ""."""
    from cdumm.engine.language import STEAM_APP_ID
    from cdumm.storage.game_finder import steamapps_dir_for
    game_dir = Path(game_dir)
    cant = tr("save.save.dlc_not_in_steam", dlc=title)
    steamapps = steamapps_dir_for(game_dir)
    try:
        app = _part(read_acf((
            steamapps / f"appmanifest_{STEAM_APP_ID}.acf").read_text(
                encoding="utf-8", errors="replace")), "appstate")
        flags = int(app.get("stateflags") or 0)
    except FileNotFoundError:
        return cant
    except (OSError, ValueError, TypeError) as e:
        logger.info("dlc gate: Steam's list not read: %s", type(e).__name__)
        return cant
    place = app.get("installdir")
    if app.get("appid") != str(STEAM_APP_ID) or not isinstance(place, str) \
            or not place or not _is_in(game_dir,
                                       steamapps / "common" / place):
        return cant
    if not flags & _INSTALLED:
        return tr("save.save.dlc_steam_installing")
    off = {n.strip() for part in ("userconfig", "mountedconfig")
           for n in str(_part(app, part).get("disableddlc") or "").split(",")}
    if dlc_app in off:
        return tr("save.save.dlc_off_in_steam", dlc=title)
    if not any(isinstance(d, dict) and d.get("dlcappid") == dlc_app
               for d in _part(app, "installeddepots").values()):
        return tr("save.save.dlc_steam_not_installed", dlc=title)
    return ""


# ── all of it ──────────────────────────────────────────────────────────


def _files(catalog: Catalog, number: int) -> tuple:
    """The files the DLC's tables are in, with their size and time."""
    dlc = folder(catalog.game_dir, number)
    try:
        return tuple(sorted(
            (p.name, (s := p.stat()).st_size, s.st_mtime_ns)
            for p in (dlc / TABLE_GROUP).iterdir())) if dlc else ()
    except OSError:
        return ()


def remember(catalog: Catalog, number: int = DLC_1) -> None:
    """Note how the DLC's files are, before the first of them is read."""
    if not hasattr(catalog, "_dlc_files"):
        catalog._dlc_files = _files(catalog, number)


def changed(catalog: Catalog, number: int = DLC_1) -> bool:
    """Whether the DLC's files aren't the ones that were read any more, as
    after an update of the game. The catalog has to be loaded anew then."""
    was = getattr(catalog, "_dlc_files", None)
    return was is not None and was != _files(catalog, number)


def _reads(catalog: Catalog, stems: Iterable[str]) -> bool:
    """Whether the DLC's copies of these tables are ones CDUMM knows; read
    once each."""
    try:
        known: dict[str, bool] = catalog._dlc_reads
    except AttributeError:
        known = catalog._dlc_reads = {}
    for stem in stems:
        if stem not in known:
            try:
                known[stem] = _peek_table(catalog.game_dir, stem,
                                          catalog._roots, True) is not None
            except Exception as e:  # noqa: BLE001 - then it stays locked
                logger.info("dlc gate: %s not read: %s", stem, e)
                known[stem] = False
        if not known[stem]:
            return False
    return True


def access(catalog: Catalog | None, saved_with: Collection[int],
           number: int = DLC_1, *, tables: Iterable[str] = ()) -> DlcAccess:
    """Whether a DLC's things may be changed in a save. ``saved_with`` is
    what its ``lobby.save`` lists (``_additionalResourceKeyList``);
    ``tables`` are ones to be readable besides :data:`TABLES`. Reading them
    takes a second or two the first time."""
    title = name(number)
    if catalog is None:
        return DlcAccess(number, title, tr("save.save.dlc_no_game_folder"))
    dlc = folder(catalog.game_dir, number)
    if dlc is None:
        return DlcAccess(number, title,
                         tr("save.save.dlc_not_installed", dlc=title))
    remember(catalog, number)
    if changed(catalog, number):
        return DlcAccess(number, title,
                         tr("save.save.dlc_files_changed", dlc=title))
    unknown = tr("save.save.dlc_files_unknown", dlc=title)
    if not _reads(catalog, (*TABLES, *tables)):
        return DlcAccess(number, title, unknown)
    try:
        dlc_app = app_id(dlc)
    except (OSError, ValueError) as e:
        logger.info("dlc gate: 0.paeid not read: %s", type(e).__name__)
        return DlcAccess(number, title, unknown, True)
    why = steam_says(catalog.game_dir, dlc_app, title)
    if not why and number not in saved_with:
        why = tr("save.save.dlc_not_played", dlc=title)
    return DlcAccess(number, title, why, True)
