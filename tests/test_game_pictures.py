"""The game's own menu pictures, found by name in made-up sheets."""
from __future__ import annotations

import io
from types import SimpleNamespace

import pytest
from PIL import Image

from cdumm.engine import game_pictures as P

pytestmark = pytest.mark.save_editor

SHEET = "ui/texture/icons.dds"
XML = "ui/xml/texture/icons.xml"


@pytest.fixture
def pictures(tmp_path, monkeypatch) -> P.GamePictures:
    """A sheet with a red left and a blue right half."""
    sheet = Image.new("RGBA", (8, 4), "red")
    sheet.paste("blue", (4, 0, 8, 4))
    png = io.BytesIO()
    sheet.save(png, "PNG")
    xml = ('<Texture Name="Plain" Filename="UI/Texture/Icons.dds" '
           'GetRect="0, 0, 4, 4"/>'
           '<Texture Name="Spaced" Filename=" UI/Texture/Icons.dds" '
           'GetRect="4, 0, 4, 4"/>')
    files = {SHEET: png.getvalue(), XML: xml.encode()}
    paz = tmp_path / "0.paz"
    paz.write_bytes(b"")
    monkeypatch.setattr(P, "_pamt_entries", lambda _root, _group: [
        SimpleNamespace(path=p, paz_file=str(paz)) for p in files])
    monkeypatch.setattr("cdumm.engine.json_patch_handler._extract_from_paz",
                        lambda e: files[e.path])
    return P.GamePictures(SimpleNamespace(game_dir=tmp_path,
                                          _roots=[tmp_path]))


def test_a_sheet_with_a_space_before_its_name(pictures):
    red, blue = (Image.new("RGBA", (4, 4), c).tobytes()
                 for c in ("red", "blue"))
    assert pictures.get("plain") == (4, 4, red)
    assert "Spaced" in pictures
    assert pictures.get("Spaced") == (4, 4, blue)
