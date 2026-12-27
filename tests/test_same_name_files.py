"""A mod's file whose name the game has in several folders of one archive.

The game's 0004 holds ``sound/bin__/windows/soundbanksinfo_*.pasound`` and
the same names under ``soundcommon/``. CDUMM kept only the first folder and the name,
couldn't tell the two apart when applying, and refused the whole Apply for
every mod. The folder, the archive index or the patch target a mod gives
says which file it is; when nothing does, that one file is left out by name
and the rest is installed.

The game is test_runtime_apply's synthetic one plus an 0004; the mods are
made up.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cdumm.archive.overlay_builder import build_overlay
from cdumm.archive.paz_parse import parse_pamt
from cdumm.archive.same_name import (
    left_out_at_apply,
    left_out_at_import,
    settle_path,
)
from cdumm.engine import import_handler as I
from cdumm.engine import runtime_apply as ra
from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
from cdumm.storage.database import Database

from .test_runtime_apply import (
    _add_entr_mod,
    _make_signed_game,
    _run_apply,
)

SOUND = "sound/bin__/windows/voices.pasound"
COMMON = "audio/bin__/windows/voices.pasound"
MENU = "sound/menu.pasound"                 # its short path is this too
OLD_MENU = "sound/old/menu.pasound"
ALONE = "sound/bin__/windows/alone.pasound"
GAME = {p: (f"the game's {p} ".encode() * 9)[:200] for p in (
    COMMON, SOUND, OLD_MENU, MENU, ALONE)}
CB = json.dumps({"format": "crimson_browser_mod_v1", "id": "Made Up",
                 "files_dir": "files"})


def _archive(files: dict[str, bytes]) -> tuple[bytes, bytes]:
    """(0.pamt, 0.paz), with ``sound`` as the first folder of every short
    path, as in the game's 0004."""
    paz, pamt, _ = build_overlay(
        [(body, {"entry_path": p, "pamt_dir": "", "compression_type": 0})
         for p, body in files.items()], game_dir=None)
    return bytes(pamt), bytes(paz)


class Bench:
    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.env = _make_signed_game(tmp_path, install_binaries=True)
        self.game = self.env["game"]
        d = self.game / "0004"
        d.mkdir()
        pamt, paz = _archive(GAME)
        (d / "0.pamt").write_bytes(pamt)
        (d / "0.paz").write_bytes(paz)
        short = [e.path for e in parse_pamt(str(d / "0.pamt"))]
        assert short.count("sound/voices.pasound") == 2
        assert short.count("sound/menu.pasound") == 2
        self.db = Database(self.env["db_path"])
        self.db.initialize()
        for name in ("0.pamt", "0.paz"):
            h, size = hash_file(d / name)
            self.db.connection.execute(
                "INSERT INTO snapshots (file_path, file_hash, file_size) "
                "VALUES (?, ?, ?)", (f"0004/{name}", h, size))
        self.db.connection.commit()
        _add_entr_mod(
            self.env["db_path"], self.env["deltas"], "Another mod",
            file_path="0008/0.paz", pamt_dir="0008",
            entry_path="ui/config.xml", content=b"<config>mine</config>",
            priority=99)

    def drop(self, files: dict[str, bytes | str], name: str = "Made Up"):
        z = self.tmp / f"{name}.zip"
        with zipfile.ZipFile(z, "w") as out:
            for p, body in files.items():
                out.writestr(p, body)
        res = I.import_from_zip(
            z, self.game, self.db, SnapshotManager(self.db),
            self.env["deltas"])
        self.db.connection.execute("UPDATE mods SET enabled = 1")
        self.db.connection.commit()
        return res

    def apply(self) -> tuple[dict[str, bytes], list[str]]:
        done, errors, warnings = _run_apply(self.env)
        assert done and not errors, errors
        root = ra.files_dir(self.game)
        served = {p.relative_to(root).as_posix(): p.read_bytes()
                  for p in root.rglob("*") if p.is_file()}
        assert served.pop("ui/hud/config.xml") == b"<config>mine</config>"
        return served, warnings


@pytest.fixture
def bench(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "lad"))
    b = Bench(tmp_path)
    yield b
    b.db.close()


@pytest.mark.parametrize("target", [SOUND, COMMON, MENU, OLD_MENU])
@pytest.mark.parametrize("prefix", ["files/0004/", "files/", "files/Mine/0004/"])
def test_the_folder_a_mod_gives_settles_it(bench, prefix, target):
    res = bench.drop({"manifest.json": CB, prefix + target: b"new " * 40})
    assert not res.error
    served, warnings = bench.apply()
    assert served == {target: b"new " * 40}
    assert not [w for w in warnings if "folders" in w]


def test_a_mod_can_replace_both(bench):
    bench.drop({"manifest.json": CB, "files/0004/" + SOUND: b"one " * 30,
                "files/0004/" + COMMON: b"two " * 30})
    served, _ = bench.apply()
    assert served == {SOUND: b"one " * 30, COMMON: b"two " * 30}


@pytest.mark.parametrize("target", [SOUND, COMMON, MENU, OLD_MENU])
@pytest.mark.parametrize("prefix", ["", "Some Mod v1/", "Some Mod/0004/"])
def test_loose_files_without_a_manifest(bench, prefix, target):
    res = bench.drop({prefix + target: b"new " * 40})
    assert not res.error
    assert bench.apply()[0] == {target: b"new " * 40}


@pytest.mark.parametrize("target", [SOUND, COMMON, MENU, OLD_MENU])
def test_an_archive_with_its_own_index(bench, target):
    pamt, paz = _archive({**GAME, target: b"n" * 200})
    res = bench.drop({"0004/0.paz": paz, "0004/0.pamt": pamt})
    assert not res.error
    assert bench.apply()[0] == {target: b"n" * 200}


@pytest.mark.parametrize("target", [SOUND, COMMON, MENU, OLD_MENU])
def test_a_byte_patch_that_names_the_folder(bench, target):
    res = bench.drop({"patch.json": json.dumps({"name": "P", "patches": [{
        "game_file": target,
        "changes": [{"offset": 0, "original": GAME[target][:3].hex(),
                     "patched": b"NEW".hex()}]}]})})
    assert not res.error
    assert bench.apply()[0] == {target: b"NEW" + GAME[target][3:]}


def _places(said: str) -> None:
    assert "voices.pasound" in said
    assert "0004/sound/bin__/windows" in said
    assert "0004/audio/bin__/windows" in said


@pytest.mark.parametrize("short", ["sound/voices.pasound", "voices.pasound"])
def test_what_cannot_be_settled_is_left_out_alone(bench, short):
    res = bench.drop({"manifest.json": CB, "files/0004/" + short: b"x" * 50,
                      "files/0004/" + ALONE: b"alone " * 9})
    assert not res.error
    _places(res.info)
    served, _ = bench.apply()
    assert served == {ALONE: b"alone " * 9}


@pytest.mark.parametrize("files", [
    {"manifest.json": CB, "files/0004/sound/voices.pasound": b"x" * 50},
    {"Some Mod/voices.pasound": b"x" * 50}], ids=["overlay", "loose"])
def test_a_mod_of_one_such_file_stops_no_other(bench, files):
    res = bench.drop(files)
    served, warnings = bench.apply()
    assert served == {}
    _places(" ".join([res.error or "", res.info or "", *warnings]))


def test_a_byte_patch_without_the_folder_stops_no_other(bench):
    bench.drop({"patch.json": json.dumps({"name": "P", "patches": [{
        "game_file": "voices.pasound",
        "changes": [{"offset": 0, "original": GAME[SOUND][:3].hex(),
                     "patched": b"NEW".hex()}]}]})})
    served, warnings = bench.apply()
    assert served == {}
    _places(" ".join(warnings))


def test_a_mod_an_older_version_imported(bench):
    """Its stored change has the short path only."""
    _add_entr_mod(
        bench.env["db_path"], bench.env["deltas"], "Old import",
        file_path="0004/0.paz", pamt_dir="0004",
        entry_path="sound/voices.pasound", content=b"x" * 50)
    served, warnings = bench.apply()
    assert served == {}
    said = [w for w in warnings if "Old import" in w]
    assert len(said) == 1
    _places(said[0])
    assert "import it again" in said[0]


@pytest.mark.parametrize("target", [SOUND, COMMON, MENU, OLD_MENU])
def test_an_in_place_install_writes_the_same_file(bench, target):
    from cdumm.engine.inplace_install import plan_writes
    pamt = str(bench.game / "0004" / "0.pamt")
    offset = next(e.offset for e in parse_pamt(pamt, full_paths=True)
                  if e.path == target)
    writes = plan_writes(bench.game, [(b"n" * 200, {
        "pamt_dir": "0004", "entry_path": target, "full_path": target})])
    assert [w.offset for w in writes] == [offset]


def test_settle_path():
    both = [SOUND, COMMON]
    assert settle_path(SOUND, both) == SOUND
    assert settle_path("My Mod\\" + COMMON.upper(), both) == COMMON
    assert settle_path("voices.pasound", both) is None
    assert settle_path("bin__/windows/voices.pasound", both) is None
    assert settle_path("other/voices.pasound", both) is None
    assert settle_path("old/menu.pasound", [MENU, OLD_MENU]) == OLD_MENU
    assert settle_path("menu.pasound", [MENU, OLD_MENU]) is None


def test_the_messages_are_shown_in_every_language():
    from cdumm import i18n
    path, places = "0004/a.pasound", "0004/audio/bin__, 0004/sound/b"
    langs = sorted(p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json"))
    assert len(langs) == 16
    try:
        for said, key, given in (
                (left_out_at_import(path, places), "said.same_name_import",
                 {"file": path, "places": places}),
                (left_out_at_apply("My. Mod", path, places),
                 "said.same_name_apply",
                 {"mod": "My. Mod", "file": path, "places": places})):
            shown = set()
            for lang in langs:
                i18n.load(lang)
                shown.add(i18n.localize(said))
                assert i18n.localize(said) == i18n.tr(key, **given)
            assert len(shown) == 16
    finally:
        i18n.load("en")
