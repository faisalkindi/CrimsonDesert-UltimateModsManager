"""Whether the DLC's things may be changed, on made-up Steam folders."""
from __future__ import annotations

import struct
from types import SimpleNamespace

import pytest

from cdumm.engine import dlc_gate as G

pytestmark = pytest.mark.save_editor

APP = "5001840"


def manifest(appid="3321460", flags=4, place="Crimson Desert", depots=(APP,),
             user="", mounted="") -> str:
    parts = "".join(
        f'"{i}"\n{{\n"manifest" "1"\n'
        + (f'"dlcappid" "{d}"\n' if d else "") + "}\n"
        for i, d in enumerate(("", *depots), 3321461))
    return (f'"AppState"\n{{\n\t"appid"\t\t"{appid}"\n"StateFlags" "{flags}"\n'
            f'"installdir" "{place}"\n// a "note"\n"InstalledDepots"\n'
            f'{{\n{parts}}}\n"UserConfig"\n{{\n"DisabledDLC" "{user}"\n}}\n'
            f'"MountedConfig"\n{{\n"DisabledDLC" "{mounted}"\n}}\n}}\n')


@pytest.fixture
def game(tmp_path):
    """The game in a Steam library, with the DLC."""
    root = tmp_path / "steamapps" / "common" / "Crimson Desert"
    meta = root / "dlc" / "DLC_01" / "meta"
    meta.mkdir(parents=True)
    (meta / "0.paeid").write_bytes(
        struct.pack("<I", len(APP)) + APP.encode() + bytes(64))
    say(root, manifest())
    return SimpleNamespace(game_dir=root, _roots=(root,), _dlc_reads=dict(
        dict.fromkeys(G.TABLES, True), other=False))


def say(root, text: str) -> None:
    (root.parents[1] / "appmanifest_3321460.acf").write_text(
        text, encoding="utf-8")


def test_all_of_it_in_order(game):
    got = G.access(game, {1})
    assert got == G.DlcAccess(1, "Charting the Unknown", "", True) \
        and got.open
    assert "hasn't been played with" in G.access(game, ()).why
    assert "game folder" in G.access(None, {1}).why


@pytest.mark.parametrize("text, why", [
    (manifest(appid="1"), "isn't in Steam's list"),
    (manifest(place="Another"), "isn't in Steam's list"),
    (manifest(place=""), "isn't in Steam's list"),
    (manifest()[:-6], "isn't in Steam's list"),
    ("", "isn't in Steam's list"),
    (manifest(flags=1026), "hasn't finished installing"),
    (manifest(depots=()), "Steam hasn't installed"),
    (manifest(depots=("50018",)), "Steam hasn't installed"),
    (manifest(user=f"7,{APP}"), "turned off in Steam"),
    (manifest(mounted=APP), "turned off in Steam"),
])
def test_what_steam_says(game, text, why):
    say(game.game_dir, text)
    got = G.access(game, {1})
    assert why in got.why and got.readable and not got.open


def test_no_list_of_steams(game):
    (game.game_dir.parents[1] / "appmanifest_3321460.acf").unlink()
    assert "isn't in Steam's list" in G.access(game, {1}).why
    game.game_dir = game.game_dir.rename(
        game.game_dir.parents[2] / "elsewhere")
    assert "isn't in Steam's list" in G.access(game, {1}).why


def test_the_game_in_the_folder_steam_installed(game):
    """As on a Mac, where the game's files are deeper in it."""
    inner = game.game_dir / "CrimsonDesert.app" / "packages"
    inner.mkdir(parents=True)
    (game.game_dir / "dlc").rename(inner / "dlc")
    game.game_dir = inner
    assert G.access(game, {1}).open


def test_the_dlcs_own_files(game):
    assert "couldn't read" in G.access(game, {1}, tables=("other",)).why
    paeid = game.game_dir / "dlc" / "DLC_01" / "meta" / "0.paeid"
    good = paeid.read_bytes()
    for bad in (b"", good[:9], b"\x07\0\0\0abcdefg" + bytes(9),
                struct.pack("<I", 1 << 30) + good[4:]):
        paeid.write_bytes(bad)
        assert "couldn't read" in G.access(game, {1}).why
    paeid.unlink()
    assert "couldn't read" in G.access(game, {1}).why
    paeid.parent.rmdir()
    paeid.parents[1].rmdir()
    got = G.access(game, {1})
    assert "isn't installed" in got.why and not got.readable


def test_files_that_changed_since_they_were_read(game):
    tables = game.game_dir / "dlc" / "DLC_01" / "0008"
    tables.mkdir()
    (tables / "0.paz").write_bytes(b"one")
    assert not G.changed(game)          # nothing was read yet
    assert G.access(game, {1}).open and not G.changed(game)
    (tables / "0.paz").write_bytes(b"other")
    got = G.access(game, {1})
    assert G.changed(game) and "changed since" in got.why
    (tables / "0.paz").unlink()
    assert not G.access(game, {1}).open


def test_a_dlc_that_was_installed_since(game):
    dlc = game.game_dir / "dlc" / "DLC_01"
    away = dlc.rename(game.game_dir / "elsewhere")
    G.remember(game)
    assert "isn't installed" in G.access(game, {1}).why
    away.rename(dlc)
    assert not G.changed(game)
    (dlc / "0008").mkdir()
    (dlc / "0008" / "0.pamt").write_bytes(b"new")
    assert G.changed(game) and not G.access(game, {1}).open


@pytest.mark.parametrize("bad", [
    '"a"', '"a" {', '{ }', '"a" "b" }', '"a" "b" x', '"a" { "b" }'])
def test_a_broken_list(bad):
    with pytest.raises(ValueError, match=r"\w"):
        G.read_acf(bad)


def test_a_list_is_read():
    assert G.read_acf('"A" "x\\\\y"\n"b" { "C" "" }\n\0') == {
        "a": "x\\y", "b": {"c": ""}}
