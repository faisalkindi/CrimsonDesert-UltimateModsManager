"""Mods ship new files in a numbered folder the game doesn't have
(``files/0036/character/...``). Such a mod imported as a card without a
single file: the converter stopped at the missing folder and dropped the
files of the mod's other folders with it. They go with the game folder
that holds files of their kind."""
from __future__ import annotations

from pathlib import Path

import pytest

from cdumm.engine import crimson_browser_handler as C

GAME = {
    "0009": ["character/model/pc/foot/a.pac", "character/texture/a.dds"],
    "0010": ["character/other/x.bin"],
    "0012": ["ui/xml/texture/list.xml"],
}


@pytest.fixture
def game(tmp_path, monkeypatch):
    for d in [*GAME, "0040"]:
        (tmp_path / d).mkdir()
        (tmp_path / d / "0.pamt").write_bytes(b"")
    monkeypatch.setattr(C, "_pamt_full_paths",
                        lambda p: GAME.get(p.parent.name, ["zzz/a.pac"]))
    return tmp_path


def _go(game, **dirs):
    files = {d[1:]: [(p, Path(p)) for p in ps] for d, ps in dirs.items()}
    left = C._into_game_folders(files, game)
    return ({d: [p for p, _s in v] for d, v in files.items()},
            [p for p, _s in left])


def test_new_files_go_with_the_games_files_of_their_kind(game):
    got, left = _go(
        game, _0012=["ui/new.xml"],
        _0036=["character/model/pc/foot/new.pac",       # its folder
               "Character/Model/PC/foot/A.pac",         # the file itself
               "character/model/pc/hand/new.pac",       # a folder above it
               "ui/xml/texture/list__mod.xml"])
    assert got == {
        "0009": ["character/model/pc/foot/new.pac",
                 "Character/Model/PC/foot/A.pac",
                 "character/model/pc/hand/new.pac"],
        "0012": ["ui/new.xml", "ui/xml/texture/list__mod.xml"]}
    assert left == []


def test_what_fits_nowhere_is_given_back(game):
    assert _go(game, _0036=["readme/me.bin"]) == ({}, ["readme/me.bin"])


def test_a_folder_the_game_has_is_left_as_it_is(game):
    dirs = {"_0009": ["nowhere/new.bin"], "_0040": ["character/x.pac"]}
    got, left = _go(game, **dirs)
    assert got == {"0009": ["nowhere/new.bin"], "0040": ["character/x.pac"]}
    assert left == []
