"""The game's own files: CDUMM's backup first, then the game's archives.

A PARTIAL BACKUP IS NORMAL. After every scan of the game CDUMM copies each
file of up to 10 MB into ``CDMods/vanilla`` and leaves larger ones to a
later Apply, which the runtime plugin route has no need to make. So the
backup holds every folder's index (``0.pamt``) but few archives: on game
2.07.03 it has the text of every language except Russian, whose ``0.paz``
is 10.4 MB (the next largest, Arabic, is 9.3 MB), and none of the archives
of 0008, 0009 or 0012. A reader that finds the backup's index must not take
the archive beside it for granted.

THE GAME'S ARCHIVE STANDS IN when the backup's is missing, cut short or
unreadable. :class:`GameSource` reads it only while it holds the game's own
bytes: an in-place install (:mod:`cdumm.engine.inplace_install`) writes
modded bytes into it, as other tools do. The snapshot tells: a file of
another hash than the scanned one is not read. Where the snapshot doesn't
know the file, the in-place install's journal says whether CDUMM changed it.

THE PLAIN FUNCTIONS DON'T ASK. :func:`first_whole_entry`, :func:`backup_file`
and :func:`entry_is_whole` only tell whether a copy is there and long
enough. Where the backup has no archive, their callers read the game's
unchecked: record headers when a byte patch mod is imported, xml/css/html
patches, bsdiff, Crimson Browser, OG xml and whole-archive mods.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")

MISSING = "missing"      # there is no such file
DAMAGED = "damaged"      # it is there, but it doesn't read
CHANGED = "changed"      # not the bytes CDUMM scanned
LOCKED = "locked"        # it can't be opened


class GameFileError(OSError):
    """No copy of a game file can be used. ``rel`` is the file
    (``0022/0.paz``), ``kind`` what is wrong with the game's own."""

    def __init__(self, rel: str, kind: str, detail: str = "") -> None:
        self.rel = rel
        self.kind = kind
        why = {MISSING: "is missing", DAMAGED: "is damaged",
               CHANGED: "isn't the game's original file",
               LOCKED: "can't be opened"}[kind]
        super().__init__(f"{rel} {why}" + (f" ({detail})" if detail else ""))


def entry_is_whole(entry: Any) -> bool:
    """Whether the archive ``entry`` (a ``PazEntry``) points into is there
    and long enough to hold it."""
    try:
        size = Path(entry.paz_file).stat().st_size
    except OSError:
        return False
    return size >= entry.offset + entry.comp_size


def first_whole_entry(game_file: str, *roots: Path) -> Any:
    """The ``PazEntry`` of ``game_file`` in the first of ``roots`` whose
    archive holds it (the game's, the last, is not checked for changes, and
    its index says which of several files of one name it is). When none
    does, the first one listed (reading it says what is wrong); None when no
    index lists the file."""
    from cdumm.engine.json_patch_handler import backup_entry
    listed = None
    for root in dict.fromkeys(roots):
        e = backup_entry(game_file, root, roots[-1])
        if e is not None:
            if entry_is_whole(e):
                return e
            listed = listed or e
    return listed


def backup_file(vanilla_dir: Path, rel: str) -> Path | None:
    """The backup's copy of ``rel`` (``0009/3.paz``), or None when it has
    none or an archive is shorter than the backup's index says."""
    path = Path(vanilla_dir) / rel
    if not path.is_file():
        return None
    if path.suffix.lower() == ".paz" and path.stem.isdigit():
        from cdumm.engine.inplace_install import pamt_paz_slots
        try:
            slots = pamt_paz_slots((path.parent / "0.pamt").read_bytes())
            if path.stat().st_size < slots[int(path.stem)][1]:
                logger.warning("backup %s is cut short; not used", path)
                return None
        except (OSError, ValueError, IndexError):
            pass        # no index beside it to check it against
    return path


class GameSource:
    """Reads game files for one game folder. ``vanilla_dir`` is CDUMM's
    ``CDMods/vanilla``; ``db`` supplies the snapshot."""

    def __init__(self, game_dir: Path, vanilla_dir: Path | None = None,
                 db: Any = None) -> None:
        self.game_dir = Path(game_dir)
        if vanilla_dir is None:
            vanilla_dir = _vanilla_dir(self.game_dir, db)
        self.vanilla_dir = Path(vanilla_dir)
        self._db = db
        self._checked: dict[tuple[str, int, int], GameFileError | None] = {}

    # ── the game's own archive ────────────────────────────────────────

    def check_game_file(self, rel: str) -> None:
        """Raise :class:`GameFileError` unless the game's ``rel`` is there
        and, as far as CDUMM can tell, holds the game's own bytes."""
        path = self.game_dir / rel
        try:
            st = path.stat()
        except FileNotFoundError:
            raise GameFileError(rel, MISSING) from None
        except OSError as e:
            raise GameFileError(rel, LOCKED, str(e)) from e
        key = (rel, st.st_size, st.st_mtime_ns)
        if key not in self._checked:
            self._checked[key] = self._changed(rel, path, st.st_size)
        bad = self._checked[key]
        if bad is not None:
            raise bad

    def _changed(self, rel: str, path: Path, size: int
                 ) -> GameFileError | None:
        from cdumm.engine.snapshot_manager import hash_matches
        row = None
        if self._db is not None:
            try:
                row = self._db.connection.execute(
                    "SELECT file_hash, file_size FROM snapshots "
                    "WHERE file_path = ?", (rel,)).fetchone()
            except Exception as e:  # noqa: BLE001 - no snapshot to ask
                logger.debug("snapshot not asked about %s: %s", rel, e)
        if row and row[0]:
            try:
                own = size == row[1] and hash_matches(path, row[0])
            except OSError as e:
                return GameFileError(rel, LOCKED, str(e))
            return None if own else GameFileError(rel, CHANGED)
        return GameFileError(rel, CHANGED) if self._in_place(rel) else None

    def _in_place(self, rel: str) -> bool:
        """Whether an in-place install is on record for ``rel``. A record
        that can't be read may be for any archive."""
        from cdumm.engine.inplace_install import InplaceRefused, Journal
        journal = Journal(self.vanilla_dir.parent)
        try:
            data = journal.load()
        except InplaceRefused:
            return True
        return bool(data) and (
            rel in (data.get("paz") or {})
            or any(e.get("paz") == rel for e in data.get("entries") or ()))

    # ── a whole folder ────────────────────────────────────────────────

    def has_group(self, group: str) -> bool:
        return any((r / group / "0.pamt").is_file()
                   for r in (self.vanilla_dir, self.game_dir))

    def roots(self, group: str, archives: tuple[str, ...] = ("0.paz",)
              ) -> Iterator[Path]:
        """The folders to read ``group`` from, in order: the backup when it
        has the index, then the game. The game's ``archives`` are checked
        only when its turn comes, so a reader that takes roots one by one
        pays for that check only if the backup's copy failed it. Raises
        :class:`GameFileError` at that point when they can't be used."""
        if (self.vanilla_dir / group / "0.pamt").is_file():
            yield self.vanilla_dir
        for name in ("0.pamt", *archives):
            self.check_game_file(f"{group}/{name}")
        yield self.game_dir

    def read(self, group: str, read: Callable[[Path], T],
             archives: tuple[str, ...] = ("0.paz",)) -> T:
        """``read(root)`` of the first root (:meth:`roots`) it works on.
        Raises :class:`GameFileError` when it works on none."""
        bad: GameFileError | None = None
        for root in self.roots(group, archives):
            try:
                return read(root)
            except Exception as e:  # noqa: BLE001 - every decoder has its own
                logger.warning("%s in %s doesn't read: %s", group, root, e)
                rel = f"{group}/{archives[0]}"
                kind = (MISSING if isinstance(e, FileNotFoundError)
                        else LOCKED if isinstance(e, OSError) else DAMAGED)
                bad = GameFileError(rel, kind, str(e))
                bad.__cause__ = e
        assert bad is not None
        raise bad

    # ── one file ──────────────────────────────────────────────────────

    def entry(self, game_file: str) -> Any:
        """The ``PazEntry`` to read ``game_file`` with: the backup's when
        its archive holds it, else the game's. None when no index lists the
        file; :class:`GameFileError` when the game's archive can't be used."""
        from cdumm.engine.json_patch_handler import (
            _find_pamt_entry,
            backup_entry,
        )
        if self.vanilla_dir.is_dir():
            e = backup_entry(game_file, self.vanilla_dir, self.game_dir)
            if e is not None and entry_is_whole(e):
                return e
        e = _find_pamt_entry(game_file, self.game_dir)
        if e is None:
            return None
        paz = Path(e.paz_file)
        rel = f"{paz.parent.name}/{paz.name}"
        self.check_game_file(rel)
        if not entry_is_whole(e):
            raise GameFileError(rel, DAMAGED)
        return e


def _vanilla_dir(game_dir: Path, db: Any) -> Path:
    from cdumm.engine.cdmods_paths import get_cdmods_root
    from cdumm.storage.config import Config
    return get_cdmods_root(Config(db) if db is not None else None,
                           game_dir) / "vanilla"
