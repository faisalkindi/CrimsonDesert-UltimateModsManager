"""Mods that change a table only a DLC has, from the import to Apply.

``test_dlc_only_tables_207`` puts most mods straight into the database.
These come in the way a player adds them: a JSON byte patch (which was
refused whole, its other files with it), and a table shipped whole under the
game's own file name (``npcfriendlyinfo.dlc_01.staticinfobody``) or the
plain one, in every shape a mod has. Made-up tables in a made-up game; the
Game Data index is at the end.
"""
from __future__ import annotations

import json
import os
import sqlite3
import zipfile
from pathlib import Path

import pytest

from cdumm.engine import game_index as gi
from cdumm.engine import runtime_apply as ra
from cdumm.engine.apply_engine import DLC_ONLY_ROUTE_WHY, ApplyWorker
from cdumm.storage.database import Database

from . import test_inplace_install as inplace
from .test_dlc_only_tables_207 import (
    BIN,
    DLC,
    FRIEND,
    MADE_UP,
    MISSING,
    SET,
    _game,
    _mod,
    _served,
    _values,
    pinned,  # noqa: F401 - a fixture
)
from .test_import_keeps_every_part import CB
from .test_runtime_apply import _add_entr_mod, _add_json_mod, _run_apply
from .test_whole_tables import _archive

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# whole imports and Applies, minutes in all: they run in CI's slow job
pytestmark = pytest.mark.slow

STEM = "npcfriendlyinfo"
SERVED = f"{STEM}.{DLC}.staticinfobody"
BODY, HEADER = MADE_UP[STEM]
#: the last byte is the last record's _friendlyType
LAST = 42 << 32 | 7
CHANGED = BODY[:-1] + b"\x03"
ASK = "Ask the mod's author"
NAMES = [f"{STEM}.pabgb", f"{BIN}/{STEM}.dlc_01.staticinfobody",
         f"dlc/dlc_01/0008/{BIN}/{STEM}.dlc_01.staticinfobody",
         f"DLC\\dlc_01\\0008\\{STEM}.DLC_01.StaticInfoBody"]


def _drop(env: dict, path: Path, mod_id: int | None = None):
    """Import ``path`` as the window does, and turn it on."""
    from cdumm.engine import import_handler as imp
    from cdumm.engine.snapshot_manager import SnapshotManager
    db = Database(env["db_path"])
    db.initialize()
    try:
        by = {".zip": imp.import_from_zip, ".json": imp.import_from_json_patch}
        res = by.get(path.suffix, imp.import_from_folder)(
            path, env["game"], db, SnapshotManager(db), env["deltas"],
            existing_mod_id=mod_id)
        db.connection.execute("UPDATE mods SET enabled = 1")
        db.connection.commit()
        rows = db.connection.execute(
            "SELECT file_path, byte_start, byte_end, entry_path "
            "FROM mod_deltas ORDER BY id").fetchall()
    finally:
        db.close()
    return res, rows


def _write(at: Path, files: dict[str, bytes | str]) -> Path:
    for name, data in files.items():
        p = at / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data.encode() if isinstance(data, str) else data)
    return at


def _names(env: dict) -> dict[str, bytes]:
    return {p.rsplit("/", 1)[-1]: b for p, b in _served(env).items()}


# ── a JSON byte patch ────────────────────────────────────────────────────


def _patch(env: dict, name: str, *, other: bool = True) -> str:
    speed = [{"game_file": "ui/hud/config.xml", "changes": [
        {"offset": env["xml_plain"].index(b"100"),
         "original": b"100".hex(), "patched": b"900".hex()}]}]
    return json.dumps({
        "name": "Old", "description": "for game 2.07.02",
        "patches": [{"game_file": name, "changes": [
            {"offset": len(BODY) - 1, "original": "01", "patched": "03"}]},
            *(speed if other else [])]})


def _as(kind: str, at: Path, text: str) -> Path:
    if kind == "json":
        return _write(at, {"Old.json": text}) / "Old.json"
    if kind == "folder":
        return _write(at / "Old", {"Old.json": text})
    at.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(at / "Old.zip", "w") as z:
        z.writestr("Old.json", text)
    return at / "Old.zip"


@pytest.mark.parametrize("kind", ["json", "zip", "folder"])
@pytest.mark.parametrize("name", NAMES)
def test_a_byte_patch_is_imported_and_applied(
        tmp_path, pinned, name, kind):  # noqa: F811
    env = _game(tmp_path, MADE_UP)
    drop = _as(kind, tmp_path / "in", _patch(env, name))
    res, rows = _drop(env, drop)
    assert not res.error, res.error
    assert "can be applied on" in res.info and STEM in res.info
    assert rows[0] == ("0008/0.paz", None, None, f"{STEM}.pabgb")
    assert len(rows) == 2 and rows[1][1] is not None
    ok, errors, warnings = _run_apply(env)
    assert ok and not errors and not warnings, (errors, warnings)
    got = _names(env)
    assert got[SERVED] == CHANGED
    assert b"<speed>900" in got["config.xml"]
    # and an update of the card
    res, again = _drop(env, drop, mod_id=res.mod_id)
    assert not res.error and again == rows


@pytest.mark.parametrize("kind", ["json", "zip", "folder"])
@pytest.mark.parametrize("name", NAMES)
def test_without_the_dlc_a_byte_patch_is_left_out_by_name(
        tmp_path, pinned, name, kind):  # noqa: F811
    env = _game(tmp_path, None)
    res, rows = _drop(env, _as(kind, tmp_path / "in", _patch(env, name)))
    assert not res.error and len(rows) == 2, res.error
    assert MISSING in res.info and "not affected" in res.info
    ok, errors, warnings = _run_apply(env)
    assert ok and not errors, errors
    said = "\n".join(warnings)
    assert "1 change(s) to 'npcfriendlyinfo.pabgb' left out" in said
    assert MISSING in said
    assert list(_names(env)) == ["config.xml"]


def test_a_byte_patch_to_that_table_alone_waits_for_the_dlc(
        tmp_path, pinned):  # noqa: F811
    env = _game(tmp_path, None)
    for kind in ("zip", "json"):
        res, _rows = _drop(env, _as(kind, tmp_path / kind, _patch(
            env, NAMES[1], other=False)))
        assert not res.error and MISSING in res.info
    _ok, errors, warnings = _run_apply(env)
    assert not errors and MISSING in "\n".join(warnings)
    assert _served(env) == {}


#: changes that can't be checked against the bytes they were made for
UNCHECKED = {
    "insert": {"type": "insert", "offset": 10, "bytes": "0011"},
    "no original": {"offset": len(BODY) - 1, "patched": "03"},
    "empty original": {"offset": len(BODY) - 1, "original": "",
                       "patched": "03"},
    "not hex": {"offset": len(BODY) - 1, "original": "zz", "patched": "03"}}


@pytest.mark.parametrize("tables", [MADE_UP, None], ids=["dlc", "no dlc"])
@pytest.mark.parametrize("change", UNCHECKED.values(), ids=UNCHECKED)
@pytest.mark.parametrize("name", NAMES)
def test_an_unchecked_change_stops_no_other_mod(
        tmp_path, pinned, name, change, tables):  # noqa: F811
    env = _game(tmp_path, tables)
    text = json.loads(_patch(env, name))
    text["patches"][0]["changes"] = [change]
    res, rows = _drop(env, _as("json", tmp_path / "in", json.dumps(text)))
    assert not res.error and len(rows) == 2, res.error
    ok, errors, warnings = _run_apply(env)
    assert ok and not errors, errors
    assert STEM in "\n".join(warnings)
    got = _names(env)
    assert list(got) == ["config.xml"] and b"<speed>900" in got["config.xml"]


def test_a_file_the_game_has_not_is_still_refused(
        tmp_path, pinned):  # noqa: F811
    env = _game(tmp_path, MADE_UP)
    for n, name in enumerate(("nothing.pabgb", STEM, f"ui/{STEM}.xml",
                              f"{STEM}.dlc_02.staticinfobody")):
        res, rows = _drop(env, _as("json", tmp_path / str(n),
                                   _patch(env, name)))
        assert res.error and not rows, name


# ── the table shipped whole ──────────────────────────────────────────────


def _shapes(tail: str, body: bytes = CHANGED) -> dict[str, dict]:
    pair = {f"{BIN}/{STEM}{tail}.staticinfobody": body,
            f"{BIN}/{STEM}{tail}.staticinfoheader": HEADER}
    xml = {"ui/hud/config.xml": b"<config>modded</config>"}
    both = {**pair, **xml}
    f3 = json.dumps(_mod(("managementneedssynergyinfo.pabgb", [
        {"op": "set", "key": 501, "entry": "Synergy_1",
         "field": "_bonusDataList[0].count", "new": 8}])))
    return {
        "loose": both, "loose-alone": pair,
        "archive": _archive("0036", both),
        "archive-alone": _archive("0036", pair),
        "crimson-browser": {"manifest.json": CB, **{
            f"files/{k}": v for k, v in both.items()}},
        "crimson-browser-0008": {"manifest.json": CB, **{
            f"files/0008/{k}": v for k, v in both.items()}},
        "field-json": {"mod.field.json": f3, **both},
        "byte-patch": {"Old.json": json.dumps({"name": "Old", "patches": [{
            "game_file": "ui/hud/config.xml", "changes": [
                {"offset": 0, "original": "3c", "patched": "3e"}]}]}),
            **pair}}


@pytest.mark.parametrize("tail", ["", ".dlc_01"])
@pytest.mark.parametrize("shape", _shapes(""))
def test_a_whole_table_is_applied_under_either_name(
        tmp_path, pinned, shape, tail):  # noqa: F811
    env = _game(tmp_path, MADE_UP)
    res, _rows = _drop(env, _write(tmp_path / "Made Up",
                                   _shapes(tail)[shape]))
    assert not res.error, res.error
    assert "1 record(s) changed" in res.info or "1 changed" in res.info, \
        res.info
    ok, errors, warnings = _run_apply(env)
    assert ok and not errors and not warnings, (errors, warnings)
    got = _names(env)
    assert got[SERVED] == CHANGED
    assert ("config.xml" in got) == ("alone" not in shape)
    assert not [n for n in got if n.startswith(f"{STEM}.static")]


@pytest.mark.parametrize("tail", ["", ".dlc_01"])
@pytest.mark.parametrize("shape", [s for s in _shapes("")
                                   if s != "field-json"])
def test_without_the_dlc_a_whole_table_names_the_dlc(
        tmp_path, pinned, shape, tail):  # noqa: F811
    env = _game(tmp_path, None)
    res, _rows = _drop(env, _write(tmp_path / "Made Up",
                                   _shapes(tail)[shape]))
    assert not res.error, res.error
    assert STEM in res.info and MISSING in res.info, res.info
    _ok, errors, warnings = _run_apply(env)
    assert not errors, errors
    said = "\n".join(warnings)
    assert f"its whole {STEM} table was left out" in said and MISSING in said
    assert ASK not in said and "Format 3 mod" not in said, said
    assert ("holds nothing else" in said) == ("alone" in shape)
    assert not [n for n in _names(env) if STEM in n]


def test_beside_a_field_json_the_missing_dlc_is_the_reason(
        tmp_path, pinned):  # noqa: F811
    from cdumm.engine.import_handler import _shipped_tables_as_targets
    env = _game(tmp_path, None)
    files = [f"{STEM}.dlc_01.staticinfobody", f"{STEM}.dlc_01.staticinfoheader"]
    root = _write(tmp_path / "m", dict(zip(files, (CHANGED, HEADER))))
    why: dict[str, str] = {}
    assert _shipped_tables_as_targets(root, files, env["game"], [], why) \
        == ([], set())
    assert set(why) == set(files)
    assert all(MISSING in w for w in why.values())


@pytest.mark.parametrize("shape", ["archive", "crimson-browser"])
def test_a_dlcs_copy_of_a_base_table_stays_refused(
        tmp_path, pinned, shape):  # noqa: F811
    env = _game(tmp_path, MADE_UP)
    files = {
        "archive": lambda f: _archive("0036", f),
        "crimson-browser": lambda f: {"manifest.json": CB, **{
            f"files/0008/{k}": v for k, v in f.items()}}}[shape]({
                f"{BIN}/iteminfo.dlc_01.staticinfobody": b"x" * 40,
                "ui/hud/config.xml": b"<config>modded</config>"})
    res, _rows = _drop(env, _write(tmp_path / "Made Up", files))
    assert not res.error, res.error
    assert "a DLC's own copy of a table" in res.info
    ok, errors, warnings = _run_apply(env)
    assert ok and not errors, errors
    assert "a DLC's own copy of a table" in "\n".join(warnings)
    assert list(_names(env)) == ["config.xml"]


def test_two_different_loose_versions_are_options(
        tmp_path, pinned):  # noqa: F811
    env = _game(tmp_path, MADE_UP)
    res, rows = _drop(env, _write(tmp_path / "Made Up", {
        f"a/{STEM}.staticinfobody": CHANGED,
        f"b/{STEM}.dlc_01.staticinfobody": BODY[:-1] + b"\x02"}))
    assert "more than one version" in res.error and not rows


# ── installed in place ───────────────────────────────────────────────────


@pytest.fixture
def in_place(tmp_path, monkeypatch, pinned):  # noqa: F811
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    monkeypatch.setattr(inplace.ip, "_game_running", lambda: False)
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: None)
    (tmp_path / "from").mkdir()
    env = _game(tmp_path / "from", MADE_UP)
    game = inplace.Game(tmp_path)
    (env["game"] / "dlc").rename(game.dir / "dlc")
    game.db().close()
    return game


def _said_in_place(game) -> str:
    before = game.hashes()
    errors, warnings, _ok = inplace._run(ApplyWorker, game)
    assert not errors, errors
    assert game.hashes() == before
    return "\n".join(warnings)


def test_in_place_a_byte_patch_is_called_one(in_place):
    _add_json_mod(in_place.db_path, in_place.cdmods, "BP", {
        "name": "BP", "description": "for game 2.07.02",
        "patches": [{"game_file": name, "changes": [
            {"offset": at, "original": "01", "patched": "03"}]}
            for name, at in ((NAMES[0], len(BODY) - 1),
                             (NAMES[1], len(BODY) - 1 - len(BODY) // 3))]},
        priority=1)
    said = _said_in_place(in_place)
    assert (f"Byte-patch mod 'BP': 2 change(s) to '{STEM}.pabgb' left out: "
            f"{DLC_ONLY_ROUTE_WHY}") in said, said
    assert "Format 3 mod" not in said and "Fix Everything" not in said


@pytest.mark.parametrize("change", UNCHECKED.values(), ids=UNCHECKED)
@pytest.mark.parametrize("name", NAMES)
def test_in_place_an_unchecked_change_stops_nothing(in_place, name, change):
    _add_json_mod(in_place.db_path, in_place.cdmods, "BP", {
        "name": "BP", "patches": [{"game_file": name, "changes": [change]}]},
        priority=1)
    said = _said_in_place(in_place)
    assert "Byte-patch mod 'BP': 0 of 1 change(s)" in said, said


def test_in_place_a_whole_table_is_called_one(in_place):
    deltas = in_place.cdmods / "deltas"
    deltas.mkdir(exist_ok=True)
    _add_entr_mod(in_place.db_path, deltas, "Whole", file_path="0008/0.paz",
                  pamt_dir="0008", entry_path=f"{BIN}/{SERVED}",
                  content=CHANGED)
    said = _said_in_place(in_place)
    assert (f"Mod 'Whole': its whole {STEM} table was left out: "
            f"{DLC_ONLY_ROUTE_WHY}") in said, said
    assert "1 mod(s) change only tables that belong to a DLC" in said
    assert "Format 3 mod" not in said


def test_in_place_a_format_3_mod_is_still_one(in_place):
    _add_json_mod(in_place.db_path, in_place.cdmods, "F3",
                  _mod((f"{STEM}.pabgb", SET)), priority=1)
    said = _said_in_place(in_place)
    assert (f"Format 3 mod 'F3': 1 intent(s) on '{STEM}.pabgb' left out: "
            f"{DLC_ONLY_ROUTE_WHY}") in said, said
    assert "1 Format 3 mod(s) change only tables that belong to a DLC" in said


# ── who reads the DLC folder ─────────────────────────────────────────────


def test_a_dlc_only_table_is_never_its_own_copy(
        tmp_path, pinned, monkeypatch):  # noqa: F811
    """``dlc_copy_tables`` gives what the folder holds (the people page
    reads the friends through it); the Format 3 import and Apply must not
    take a table only a DLC has for a copy of a base table."""
    from cdumm.engine import format3_207 as E
    from cdumm.engine.format3_handler import _parse_intents_block
    from cdumm.engine.import_handler import validate_format3_target
    env = _game(tmp_path, MADE_UP)
    (dlc, body, header), = ra.dlc_copy_tables(env["game"], STEM)
    assert dlc == DLC
    assert _values(STEM, (body, header), FRIEND)["_friendlyType"] == 1

    given = []

    def spy(real):
        def run(*a, **k):
            if k.get("dlc_copies") is not None:
                given.append(k["dlc_copies"]())
            return real(*a, **k)
        return run
    monkeypatch.setattr(E, "dry_run", spy(E.dry_run))
    monkeypatch.setattr(E, "build_table_207", spy(E.build_table_207))
    got = validate_format3_target(f"{STEM}.pabgb", _parse_intents_block(SET),
                                  env["game"])
    assert len(got.supported) == 1 and given and not any(given)
    given.clear()
    src = env["cdmods"] / "src"
    src.mkdir()
    _add_json_mod(env["db_path"], src, "F3", _mod((f"{STEM}.pabgb", SET)))
    ok, errors, _w = _run_apply(env)
    assert ok and not errors and given and not any(given)


# ── the Game Data index ──────────────────────────────────────────────────


def _index(app: Path, game: Path, *, old: bool = False) -> Path:
    from .test_gamedata_asset_ref import _entry
    app.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(app / "game_index.sqlite"))
    gi.create_schema(con)
    paz = str(game / "0008" / "0.paz")

    def add(folder: str, *files: tuple[str, int]) -> None:
        gi.insert_archive(con, folder, [
            _entry(f"{BIN}/{name}.{ext}", paz, 0, size)
            for name, size in files
            for ext in ("staticinfobody", "staticinfoheader")])
    add("0008", ("iteminfo", 900), ("storeinfo", 500))
    if not old:
        add(f"dlc/{DLC}/0008", (f"iteminfo.{DLC}", 700),
            (f"storeinfo.{DLC}", 600), (f"{STEM}.{DLC}", 50))
    gi.finalize(con)
    gi.write_stats(con)
    if old:
        con.execute("DELETE FROM stats WHERE key = 'index_format'")
    con.commit()
    con.close()
    return app / "game_index.sqlite"


def test_a_table_and_its_dlc_copy_are_one_table(tmp_path):
    con = sqlite3.connect(str(_index(tmp_path, tmp_path)))
    try:
        assert gi.get_stats(con)["data_table_distinct"] == "3"
        assert [(t["name"], t["archive"], t["orig_size"])
                for t in gi.list_data_tables(con)] == [
            ("iteminfo.staticinfobody", "0008", 900),
            (f"storeinfo.{DLC}.staticinfobody", f"dlc/{DLC}/0008", 600),
            (SERVED, f"dlc/{DLC}/0008", 50)]
    finally:
        con.close()


@pytest.mark.parametrize(("old", "dlc", "told"), [
    (True, True, 1), (True, False, 0), (False, True, 0)])
def test_an_index_without_the_dlcs_tables_says_so_once(
        tmp_path, old, dlc, told):
    pytest.importorskip("qfluentwidgets")
    from PySide6.QtWidgets import QApplication

    from cdumm.gui.pages.game_data_page import GameDataPage
    from cdumm.i18n import tr
    _app = QApplication.instance() or QApplication([])
    game = tmp_path / "game"
    for d in ["0008", *([f"dlc/{DLC}/0008"] if dlc else [])]:
        (game / d).mkdir(parents=True)
        (game / d / "0.pamt").write_bytes(b"")
    before = _index(tmp_path / "app", game, old=old).read_bytes()
    page = GameDataPage()
    try:
        page.set_managers(db=None, game_dir=game,
                          app_data_dir=str(tmp_path / "app"))
        said = []
        page._add_result_card = lambda *a: said.append(a)
        for text in (STEM, "iteminfo", STEM):
            page._on_search(text)
        assert len(said) == told
        if told:
            assert said[0][0] == tr("gamedata.old_index")
            assert tr("gamedata.build") in said[0][1]
        # nothing was built by itself
        assert page._thread is None
        assert (tmp_path / "app" / "game_index.sqlite").read_bytes() == before
    finally:
        page.deleteLater()
