"""New files a mod ships next to its ``.field.json``.

A mesh or prefab the mod's records point at is in no game archive yet.
Next to a ``.field.json`` it was named and left out, so the item pointed
at nothing. It is added to the game under its game path, and listed,
since a mistyped path would be added just the same; a path the game could
never read is refused with the reason.

Same synthetic game and made-up mods as ``test_import_keeps_every_part``.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from cdumm.archive.overlay_builder import build_overlay
from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine import import_handler as I
from cdumm.engine import inplace_install as IP
from cdumm.engine import runtime_apply as RA
from cdumm.engine.new_game_files import Homes
from cdumm.storage.config import Config
from tests.test_import_keeps_every_part import (
    CB,
    Bench,
    _byte_patch,
    _f3,
    _pack,
)
from tests.test_runtime_apply import _make_pe64

NEW = "gamedata/props/zz_madeup.prefab"
DATA = b"a new prefab " * 9


def _bench(tmp_path: Path, monkeypatch, kind: str = "folder") -> Bench:
    """The bench with one more archive in the game, whose index has the
    folder records new files are placed by."""
    b = Bench(tmp_path, monkeypatch, kind)
    paz, pamt, _ = build_overlay([(b"the game's", {
        "entry_path": "gamedata/props/known.prefab", "pamt_dir": "0009",
        "compression_type": 0})], game_dir=None)
    d = b.game.dir / "0009"
    d.mkdir()
    (d / "0.paz").write_bytes(paz)
    (d / "0.pamt").write_bytes(pamt)
    return b


@pytest.fixture(params=["folder", "zip", "7z"])
def bench(request, tmp_path, monkeypatch):
    b = _bench(tmp_path, monkeypatch, request.param)
    yield b
    b.db.close()


@pytest.fixture
def folder(tmp_path, monkeypatch):
    b = _bench(tmp_path, monkeypatch)
    yield b
    b.db.close()


def added(b: Bench, tmp_path: Path) -> dict[int, list[str]]:
    """The game paths in each card's own archives."""
    out: dict[int, list[str]] = {}
    for i, (mod, delta) in enumerate(b.db.connection.execute(
            "SELECT mod_id, delta_path FROM mod_deltas WHERE is_new = 1 "
            "AND file_path LIKE '%.pamt' ORDER BY id").fetchall()):
        at = tmp_path / f"read{b.n}_{i}"
        at.mkdir()
        (at / "0.pamt").write_bytes(Path(delta).read_bytes())
        out.setdefault(mod, []).extend(
            e.path for e in parse_pamt(str(at / "0.pamt"), paz_dir=str(at),
                                       full_paths=True))
    return out


def test_a_new_file_is_added_on_the_mods_own_card(bench, tmp_path):
    r = bench.drop({"x.field.json": _f3("Made Up"), NEW: DATA})
    assert r.error is None, r.error
    assert len(bench.cards()) == 1
    assert added(bench, tmp_path) == {r.mod_id: [NEW]}
    assert NEW in r.info and "new file" in r.info
    assert "not installed" not in r.info


def test_an_authors_folders_around_the_path_are_cut_off(folder, tmp_path):
    r = folder.drop({"x.field.json": _f3("Made Up"),
                     f"My Mod/files/{NEW}": DATA,
                     "My Mod/files/gamedata/props/new/two.prefab": DATA})
    assert sorted(added(folder, tmp_path)[r.mod_id]) == [
        "gamedata/props/new/two.prefab", NEW]


@pytest.mark.parametrize("files", [
    {"manifest.json": CB, "files/gamedata/thing.prefab": b"modded",
     f"files/{NEW}": DATA},
    {"mod.json": json.dumps({"modinfo": {"title": "Made Up"}}),
     "gamedata/thing.prefab": b"modded", NEW: DATA},
    {**_pack(), NEW: DATA},
    {"bytes.json": _byte_patch("Made Up"), NEW: DATA},
], ids=["cb", "loose", "pack", "byte-patch"])
def test_a_new_file_is_added_beside_every_other_kind(bench, tmp_path, files):
    r = bench.drop({**files, "x.field.json": _f3("Made Up")})
    assert r.error is None, r.error
    assert len(bench.cards()) == 2
    assert NEW in added(bench, tmp_path)[r.mod_id]
    assert NEW in r.info and "new file" in r.info


def test_new_files_beside_several_field_json_get_a_card(bench, tmp_path):
    files = {"a.field.json": _f3("Part A"), "b.field.json": _f3("Part B", 2)}
    r = bench.drop({**files, NEW: DATA})
    assert r.error is None, r.error
    cards = bench.cards()
    assert len(cards) == 3
    assert added(bench, tmp_path) == {cards[2][0]: [NEW]}
    assert cards[2][1] in r.info and NEW in r.info
    bench.drop({**files, NEW: DATA + b"2"}, mod_id=r.mod_id)
    assert len(bench.cards()) == 3
    assert list(added(bench, tmp_path).values()) == [[NEW]]


def test_an_update_does_not_pile_up_archives(bench, tmp_path):
    files = {"x.field.json": _f3("Made Up"), NEW: DATA}
    r = bench.drop(files)
    bench.drop({**files, NEW: DATA + b"2"}, mod_id=r.mod_id)
    assert added(bench, tmp_path) == {r.mod_id: [NEW]}
    bench.drop({"x.field.json": _f3("Made Up")}, mod_id=r.mod_id)
    assert added(bench, tmp_path) == {}


@pytest.mark.parametrize(("rel", "why"), [
    ("zz_madeup.prefab", "none of the game's folders"),
    ("My Mod/zz_madeup.prefab", "none of the game's folders"),
    ("gamedata/props/zz_madeup.made_up_kind", "no .made_up_kind files"),
    ("gamedata/props/zz_madeup.pabgb", ""),
])
def test_a_path_the_game_would_not_read_is_refused(folder, tmp_path, rel, why):
    r = folder.drop({"x.field.json": _f3("Made Up"), rel: DATA})
    assert r.error is None, r.error
    assert added(folder, tmp_path) == {}
    assert rel in r.info and "not installed" in r.info and why in r.info


def test_a_new_folder_below_one_of_the_games_is_taken(folder):
    home = Homes(folder.game.dir, {"x.prefab"}).find(
        "Wrap/GameData/Props/my_mod/x.prefab")
    assert (home.path, home.pamt_dir, home.why) == (
        "gamedata/props/my_mod/x.prefab", "0009", "")


def test_only_a_wrapper_is_cut_off_not_a_wrong_folder(folder):
    homes = Homes(folder.game.dir, {"x.prefab"})
    assert homes.find("GameData/gamedata/props/x.prefab").path == (
        "gamedata/props/x.prefab")
    assert homes.find("gamedata/props/gamedata/x.prefab").path == (
        "gamedata/props/gamedata/x.prefab")


def test_a_file_the_game_has_is_not_new(folder):
    homes = Homes(folder.game.dir, {"known.prefab"})
    assert "isn't new" in homes.find("gamedata/props/known.prefab").why
    assert "in gamedata/props/, not in this folder" in homes.find(
        "gamedata/typo/known.prefab").why


# ── Apply on the plugin route ───────────────────────────────────────────


@pytest.fixture
def applied(folder, tmp_path, monkeypatch):
    """Import, switch on, and Apply; what the plugin is told to serve."""
    plugin = tmp_path / "plugin.bin"
    plugin.write_bytes(b"PLUGIN")
    monkeypatch.setattr(RA, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: plugin)
    (folder.game.dir / "bin64").mkdir()
    (folder.game.dir / "bin64" / "CrimsonDesert.exe").write_bytes(
        _make_pe64())
    Config(folder.db).set(IP.SETTING_KEY, "false")
    Config(folder.db).set(RA.SETTING_KEY, "true")

    def run() -> str:
        from cdumm.engine.apply_engine import ApplyWorker
        errors: list[str] = []
        w = ApplyWorker(folder.game.dir, folder.game.cdmods / "vanilla",
                        folder.game.db_path)
        w.error_occurred.connect(errors.append)
        w.run()
        assert not errors, errors
        m = RA.runtime_dir(folder.game.dir) / "manifest.tsv"
        return m.read_text(encoding="utf-8") if m.exists() else ""
    return run


def test_the_plugin_serves_the_new_file_until_the_mod_is_off(folder, applied):
    r = folder.drop({"x.field.json": _f3("Made Up"), NEW: DATA})
    con = folder.db.connection
    con.execute("UPDATE mods SET enabled = 1")
    con.commit()
    assert "zz_madeup.prefab" in applied()
    con.execute("UPDATE mods SET enabled = 0")
    con.commit()
    assert "zz_madeup.prefab" not in applied()
    con.execute("UPDATE mods SET enabled = 1")
    con.commit()
    assert "zz_madeup.prefab" in applied()
    folder.mm.remove_mod(r.mod_id)
    assert "zz_madeup.prefab" not in applied()


def test_a_file_that_cannot_be_packed_costs_nothing_else(
        folder, monkeypatch):
    from cdumm.engine import texture_mod_handler as T
    monkeypatch.setattr(T, "build_new_files_overlay", lambda *a, **k: None)
    r = folder.drop({"x.field.json": _f3("Made Up"), NEW: DATA})
    assert r.error is None and r.mod_id
    assert NEW in r.info and "not installed" in r.info
    assert I._short_list([NEW]) in r.info
