"""The game's own fonts, read from the user's game files when they are
needed. Qt-free. Nothing of this is kept on the disk or comes with CDUMM.
"""
from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from cdumm.engine.mod_maker_data import ICON_GROUP, _pamt_entries

__all__ = ["font_files", "read_font"]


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
