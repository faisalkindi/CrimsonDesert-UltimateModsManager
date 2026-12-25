"""Which folders of a drop can be installed together: decided by what they
really change, not by the names of the files alone.

  * Versions of one thing (same bytes, different values): a radio group.
  * Everything else: checkboxes.

This is the engine's part; test_pack_parts.py has the window.
"""
from __future__ import annotations

import json
from pathlib import Path

from cdumm.engine.mod_parts import folder_clashes
from cdumm.engine.variant_handler import groups_from_clashes


def _make_json(path: Path, game_file: str, offset: int = 0,
               value: str = "01") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "name": path.stem,
        "patches": [{"game_file": game_file, "changes": [
            {"offset": offset, "original": "00", "patched": value}]}],
    }), encoding="utf-8")


def test_versions_of_one_thing_are_alternatives(tmp_path: Path):
    for i, n in enumerate("AB"):
        _make_json(tmp_path / n / "mod.json", "gamedata/x.pabgb",
                   value=f"0{i + 1}")
    clashes = folder_clashes([tmp_path / "A", tmp_path / "B"])
    assert clashes == [{1}, {0}]
    assert groups_from_clashes(clashes) == [0, 0]


def test_different_places_of_one_file_go_together(tmp_path: Path):
    _make_json(tmp_path / "A" / "mod.json", "gamedata/x.pabgb", 0)
    _make_json(tmp_path / "B" / "mod.json", "gamedata/x.pabgb", 1)
    assert folder_clashes([tmp_path / "A", tmp_path / "B"]) == [set(), set()]


def test_loose_files_clash_only_when_they_differ(tmp_path: Path):
    for n, body in (("A", b"1"), ("B", b"2"), ("C", b"1")):
        f = tmp_path / n / "files" / "0008" / "ui" / "made_up.css"
        f.parent.mkdir(parents=True)
        f.write_bytes(body)
    assert folder_clashes([tmp_path / n for n in "ABC"]) == [
        {1}, {0, 2}, {1}]


def test_archives_of_one_number_clash(tmp_path: Path):
    for n, number in (("A", "0036"), ("B", "0036"), ("C", "0037")):
        d = tmp_path / n / number
        d.mkdir(parents=True)
        (d / "0.paz").write_bytes(n.encode())
        (d / "0.pamt").write_bytes(n.encode())
    assert folder_clashes([tmp_path / n for n in "ABC"]) == [
        {1}, {0}, set()]


def test_only_the_pair_that_clashes_is_kept_apart(tmp_path: Path):
    _make_json(tmp_path / "A" / "a.json", "gamedata/x.pabgb", value="01")
    _make_json(tmp_path / "B" / "b.json", "gamedata/y.pabgb")
    _make_json(tmp_path / "C" / "c.json", "gamedata/x.pabgb", value="02")
    assert folder_clashes([tmp_path / n for n in "ABC"]) == [
        {2}, set(), {0}]


def test_a_folder_that_says_nothing_clashes(tmp_path: Path):
    """Can't tell: not offered as something to install as well."""
    (tmp_path / "Empty").mkdir()
    _make_json(tmp_path / "Real" / "r.json", "gamedata/z.pabgb")
    assert folder_clashes([tmp_path / "Empty", tmp_path / "Real"]) == [
        {1}, {0}]


def test_categories_with_a_choice_inside_go_together(tmp_path: Path):
    """Each folder holds versions to pick from. The folders are about
    different game files, so one of each can be installed."""
    for folder, gf in (("A", "gamedata/x.pabgb"), ("B", "gamedata/y.pabgb"),
                       ("C", "gamedata/y.pabgb")):
        for v in ("01", "02"):
            _make_json(tmp_path / folder / f"v{v}.json", gf, value=v)
    assert folder_clashes([tmp_path / n for n in "ABC"]) == [
        set(), {2}, {1}]
