"""Files a mod adds to the game, next to a ``.field.json``.

A loose file no game archive holds is new: a mesh or prefab the mod's
records point at. It goes into an archive of the mod's own, under its
game path, compressed and encrypted the way the game does it for files of
that kind.

The path decides whether the game ever reads it, so it is only taken
where it reads as a game path: its first folder is one of the game's, and
the game keeps files of that extension below it. Folders an author wraps
around the game's (``files/``, ``My Mod/``, ``0009/``) are cut off. For
everything else :meth:`Homes.find` says what is wrong instead.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)

NO_SUCH_FILE = "the game's archives hold no file of that path"


@dataclass
class Home:
    """Where a new file goes, and how it is stored there."""

    path: str = ""          #: its game path
    pamt_dir: str = ""      #: the game's archive folder with files like it
    compress: bool = False
    encrypt: bool = False
    why: str = ""           #: set when it has no home

    def options(self, size: int) -> dict:
        from cdumm.engine.crimson_browser_handler import _RAW_BELOW
        return {"pamt_dir": self.pamt_dir, "encrypted": self.encrypt,
                "compression_type":
                    2 if self.compress and size >= _RAW_BELOW else 0}


@dataclass
class _Archive:
    name: str
    #: folder in lower case -> as the game spells it
    folders: dict[str, str] = field(default_factory=dict)
    #: (first folder, extension) pairs, and (folder, extension) pairs
    kinds: set[tuple[str, str]] = field(default_factory=set)
    convention: dict[str, tuple[int, bool]] = field(default_factory=dict)
    #: file name in lower case -> the folders that have it
    names: dict[str, list[str]] = field(default_factory=dict)


class Homes:
    """The folders of the game's archives; read once, when first asked."""

    def __init__(self, game_dir: Path, names: set[str]) -> None:
        self._game_dir = Path(game_dir)
        self._names = {n.lower() for n in names}
        self._archives: list[_Archive] | None = None

    def _load(self) -> list[_Archive]:
        from cdumm.archive.paz_parse import parse_pamt
        from cdumm.engine.crimson_browser_handler import (
            _file_ext,
            _is_game_folder,
            _vanilla_ext_convention,
        )
        if self._archives is not None:
            return self._archives
        self._archives = []
        for d in sorted(self._game_dir.iterdir()):
            if not (d.is_dir() and d.name.isdigit() and len(d.name) == 4
                    and _is_game_folder(d.name, self._game_dir)):
                continue
            try:
                entries = parse_pamt(str(d / "0.pamt"), paz_dir=str(d),
                                     full_paths=True)
            except Exception as e:  # noqa: BLE001 - one unreadable index
                logger.warning("%s/0.pamt not read: %s", d.name, e)
                continue
            a = _Archive(d.name, convention=_vanilla_ext_convention(entries))
            for e in entries:
                folder, _, name = e.path.replace("\\", "/").rpartition("/")
                if not folder:
                    continue
                low, ext = folder.lower(), _file_ext(name)
                if low not in a.folders:
                    at = 0
                    while at >= 0:
                        at = folder.find("/", at + 1)
                        part = folder if at < 0 else folder[:at]
                        a.folders.setdefault(part.lower(), part)
                a.kinds.add((low, ext))
                a.kinds.add((low.split("/", 1)[0], ext))
                if name.lower() in self._names:
                    a.names.setdefault(name.lower(), []).append(folder)
            self._archives.append(a)
        return self._archives

    def find(self, rel: str) -> Home:
        """The home of the file at ``rel``, its path in the mod."""
        from cdumm.archive.table_ext import is_table_path
        from cdumm.engine.crimson_browser_handler import _file_ext
        parts = [p for p in rel.replace("\\", "/").split("/") if p]
        ext = _file_ext(parts[-1]) if parts else ""
        if not ext or is_table_path(rel):
            return Home(why="not a kind of file CDUMM adds to the game")
        # The game path starts at the first folder that is one of the
        # game's, or further right where that is a whole path of the
        # game's (a wrapper called Texture/). Of those, the deepest folder
        # the game has, over every archive; of equals, an archive with
        # files of this kind in that very folder.
        best: tuple | None = None
        first: int | None = None
        for start in range(len(parts) - 1):
            top = parts[start].lower()
            for a in self._load():
                if top not in a.folders:
                    continue
                first = start if first is None else first
                if (top, ext) not in a.kinds or (start > first and (
                        start > len(parts) - 3 or "/".join(
                            parts[start:-1]).lower() not in a.folders)):
                    continue
                n = next(n for n in range(len(parts) - 1, start, -1)
                         if "/".join(parts[start:n]).lower() in a.folders)
                folder = "/".join(parts[start:n]).lower()
                rank = (n - start, (folder, ext) in a.kinds, -start)
                if best is None or rank > best[0]:
                    best = (rank, start, n, folder, a)
        if best is None:
            return Home(why=(
                f"the game has no {ext} files in that folder" if first is not None else
                f"{NO_SUCH_FILE}, and it lies in none of the game's folders"))
        _rank, _start, n, folder, a = best
        same = [f for other in self._load()
                for f in other.names.get(parts[-1].lower(), ())]
        if n == len(parts) - 1:
            if folder in (f.lower() for f in same):
                return Home(why="the game has that file, so it isn't new")
        elif same:
            # A folder the game doesn't have, and a file name it does: the
            # path is more likely wrong than the file new.
            return Home(why=(
                f"the game has a file of that name in {same[0]}/, not in "
                f"this folder, so the path may be wrong"))
        comp, enc = a.convention.get(ext, (0, False))
        return Home("/".join([a.folders[folder], *parts[n:]]), a.name,
                    comp == 2, enc)
