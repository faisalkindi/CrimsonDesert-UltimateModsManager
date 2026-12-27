"""Pieces of the game's own menus, read from the user's game files when they
are needed: pictures by the name the game gives them, and its fonts.

Qt-free. Nothing of this is kept on the disk or comes with CDUMM. The game
packs small pictures into big sheets; ``ui/xml/texture/*.xml`` says which
part of which sheet a name is. A name that isn't there is a picture file of
its own.
"""
from __future__ import annotations

import io
import logging
import re
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from cdumm.engine.mod_maker_data import (
    ICON_GROUP,
    Catalog,
    LoadCancelled,
    _pamt_entries,
    go_on,
    text_groups,
)

logger = logging.getLogger(__name__)

__all__ = ["GamePictures", "font_files", "game_language", "read_font"]

_TEXTURE = re.compile(r"<Texture ([^<>]*)>")
_PART = re.compile(r'(Name|Filename|GetRect)="([^"]*)"')


def game_language(catalog: Catalog) -> str:
    """The game's own short word for the language its texts are shown in."""
    from cdumm.engine.language import GROUP_TO_PALOC_SUFFIX
    return GROUP_TO_PALOC_SUFFIX.get(
        next(iter(text_groups(catalog)), ""), "eng")


def _is_font(data: bytes) -> bool:
    return data[:4] in (b"\0\1\0\0", b"OTTO", b"true")


def font_files(game_dir: Path, names: Iterable[str]) -> dict[str, Any]:
    """Where the game has its fonts of these names, for :func:`read_font`."""
    want = {f"ui/fonts/{name}.ttf": name for name in names}
    out: dict[str, Any] = {}
    for e in _pamt_entries(game_dir, ICON_GROUP):
        name = want.get(e.path.lower())
        if name and name not in out and Path(e.paz_file).is_file():
            out[name] = e
    return out


def read_font(entry: Any) -> bytes:
    """One of :func:`font_files`; a ValueError when it isn't a font."""
    from cdumm.engine.json_patch_handler import _extract_from_paz
    data = bytes(_extract_from_paz(entry))
    if not _is_font(data):
        raise ValueError("not a font")
    return data


class GamePictures:
    """The game's pictures by name. Reading one takes a few milliseconds to
    a few hundred for the first of a sheet: use it from a worker, and only
    from one thread."""

    def __init__(self, catalog: Catalog):
        #: file path in lower case -> its entry, the user's own game last
        self._files: dict[str, Any] = {}
        dlc = sorted(p for p in (catalog.game_dir / "dlc").glob("*")
                     if p.is_dir())
        for root in (*catalog._roots, *dlc):
            go_on()
            try:
                for e in _pamt_entries(root, ICON_GROUP):
                    go_on()
                    p = e.path.lower()
                    if p.startswith("ui/") and p not in self._files \
                            and Path(e.paz_file).is_file():
                        self._files[p] = e
            except LoadCancelled:
                raise
            except Exception as e:  # noqa: BLE001 - fewer pictures
                logger.info("game pictures: %s not read: %s", ICON_GROUP, e)
        #: name in lower case -> (sheet, x, y, width, height)
        self._parts: dict[str, tuple[str, int, int, int, int]] = {}
        self._alone: dict[str, str] = {}
        for p in self._files:
            if p.endswith(".dds"):
                self._alone.setdefault(p.rpartition("/")[2][:-4], p)
            elif p.startswith("ui/xml/texture/") and p.endswith(".xml"):
                go_on()
                self._read_parts(p)
        self._sheets: dict[str, Any] = {}

    def _bytes(self, path: str) -> bytes | None:
        from cdumm.engine.json_patch_handler import _extract_from_paz
        e = self._files.get(path)
        if e is None:
            return None
        try:
            return bytes(_extract_from_paz(e))
        except Exception as e2:  # noqa: BLE001 - a picture is decoration
            logger.info("game pictures: %s not read: %s", path, e2)
            return None

    def _read_parts(self, path: str) -> None:
        text = (self._bytes(path) or b"").decode("utf-8", "replace")
        for m in _TEXTURE.finditer(text):
            a = dict(_PART.findall(m[1]))
            rect = a.get("GetRect", "").split(",")
            if "Name" in a and "Filename" in a and len(rect) == 4 \
                    and all(r.strip().isdigit() for r in rect):
                self._parts.setdefault(
                    a["Name"].lower(),
                    # some of the game's own names have a space in front
                    (a["Filename"].strip().lower(), *map(int, rect)))

    def __contains__(self, name: str) -> bool:
        name = name.lower()
        return name in self._parts or name in self._alone

    def _sheet(self, path: str) -> Any:
        if path not in self._sheets:
            from PIL import Image
            data, pic = self._bytes(path), None
            try:
                if data is not None:
                    with Image.open(io.BytesIO(data)) as im:
                        pic = im.convert("RGBA")
            except Exception as e:  # noqa: BLE001 - decoration
                logger.info("game pictures: %s not read: %s", path, e)
            self._sheets[path] = pic
        return self._sheets[path]

    def get(self, name: str, largest: int = 0) -> tuple[int, int, bytes] | None:
        """A picture as (width, height, RGBA bytes), at most ``largest``
        pixels a side when that is given, or None."""
        go_on()
        name = name.lower()
        if name in self._parts:
            path, x, y, w, h = self._parts[name]
            pic = self._sheet(path)
            if pic is None or x + w > pic.width or y + h > pic.height:
                return None
            pic = pic.crop((x, y, x + w, y + h))
        elif name in self._alone:
            pic = self._sheet(self._alone[name])
            if pic is None:
                return None
        else:
            return None
        if largest and max(pic.size) > largest:
            pic = pic.copy()
            pic.thumbnail((largest, largest))
        return pic.width, pic.height, pic.tobytes()

    def grey(self, name: str) -> tuple[int, int, bytes] | None:
        """A picture of one colour that is a file of its own, as (width,
        height, a byte for each pixel), or None. It isn't kept."""
        from PIL import Image
        data = self._bytes(self._alone.get(name.lower(), ""))
        try:
            if data is not None:
                with Image.open(io.BytesIO(data)) as im:
                    pic = im.convert("L")
                return pic.width, pic.height, pic.tobytes()
        except Exception as e:  # noqa: BLE001 - decoration
            logger.info("game pictures: %s not read: %s", name, e)
        return None

    def all(self, names: Iterable[str], largest: int = 0
            ) -> dict[str, tuple[int, int, bytes]]:
        """:meth:`get` of each that there is, by the name asked for."""
        out = {n: self.get(n, largest) for n in dict.fromkeys(names) if n}
        return {n: p for n, p in out.items() if p is not None}

    def done(self) -> None:
        """Let go of the big sheets."""
        self._sheets.clear()

    def font(self, language: str) -> bytes | None:
        """The game's font for a language (:func:`game_language`)."""
        for name in (f"basefont_{language}", "basefont_eng", "basefont"):
            data = self._bytes(f"ui/fonts/{name}.ttf")
            if data and _is_font(data):
                return data
        return None
