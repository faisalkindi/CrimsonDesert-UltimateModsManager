"""An archive with one Format 3 file and loose game files (NPC Wardrobe
Unlocked: a .prefab and a whole partprefabdyeslotinfo table) imports the
Format 3 file and says which game files weren't installed and why; it
used to drop them without a word."""
from __future__ import annotations

from types import SimpleNamespace

from cdumm.engine.import_handler import _f3_left_behind, _f3_with_left_behind


def _tree(root):
    m = root / "Mod"
    (m / "gamedata" / "binarystaticinfo__" / "bin").mkdir(parents=True)
    (m / "character" / "bin__" / "prefab").mkdir(parents=True)
    f3 = m / "Mod.field.json"
    f3.write_text("{}", encoding="utf-8")
    (m / "modinfo.json").write_text("{}", encoding="utf-8")
    (m / "readme.txt").write_text("hi", encoding="utf-8")
    for n in ("partprefabdyeslotinfo.staticinfobody",
              "partprefabdyeslotinfo.staticinfoheader"):
        (m / "gamedata" / "binarystaticinfo__" / "bin" / n).write_bytes(b"x")
    (m / "character" / "bin__" / "prefab" / "a.prefab").write_bytes(b"x")
    return f3


BIN = "Mod/gamedata/binarystaticinfo__/bin/"


def test_the_game_files_left_behind_are_named(tmp_path):
    f3 = _tree(tmp_path)
    left = _f3_left_behind(tmp_path, f3)
    assert left == [
        "Mod/character/bin__/prefab/a.prefab",
        BIN + "partprefabdyeslotinfo.staticinfobody",
        BIN + "partprefabdyeslotinfo.staticinfoheader"]
    res = _f3_with_left_behind(tmp_path, f3,
                               SimpleNamespace(error=None, info=None))
    assert "3 game file(s)" in res.info
    assert "were not installed" in res.info
    assert "a.prefab" in res.info
    assert "data table file shipped whole" in res.info


def test_nothing_is_said_when_only_the_format3_file_is_there(tmp_path):
    f3 = tmp_path / "m.json"
    f3.write_text("{}", encoding="utf-8")
    (tmp_path / "readme.md").write_text("x", encoding="utf-8")
    res = _f3_with_left_behind(tmp_path, f3,
                               SimpleNamespace(error=None, info="kept"))
    assert res.info == "kept"


def test_the_note_comes_before_a_long_import_report(tmp_path):
    # NPC Wardrobe's report runs past 6,000 characters (one .paloc
    # section per language), so a note at the end is easy to miss.
    f3 = _tree(tmp_path)
    res = _f3_with_left_behind(tmp_path, f3,
                               SimpleNamespace(error=None, info="report"))
    assert res.info.endswith("\n\nreport")
    assert res.info.index("were not installed") < res.info.index("report")
