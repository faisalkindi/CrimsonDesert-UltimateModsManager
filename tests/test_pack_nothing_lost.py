"""No file of a pack is lost without a word: what lies beside the parts is
installed with them, and what can't be is named. All packs are made up."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import cdumm.gui.preset_picker as pp
from cdumm.engine import mod_parts as mp
from cdumm.engine.import_handler import (
    detect_format,
    import_from_folder,
    import_from_json_patch,
)
from cdumm.engine.mod_source_path import resolve_reimport_source
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.steam_fetch import offers
from tests.test_mod_parts import (  # noqa: F401
    NAMES,
    RAW,
    _apply,
    _switch_on,
    game,
    install,
    main_bytes,
    make_pack,
    three,
    toggle,
)
from tests.test_pack_parts import _checked, _json, _kinds, _tree, host  # noqa: F401

DLL = b"MZ" + bytes(200)


def _rows(pack, ticked=()) -> dict[str, dict]:
    return {r["filename"]: r for r in mp.describe(pack, set(ticked))}


def _texts(dlg) -> str:
    from qfluentwidgets import BodyLabel
    return "\n".join(w.text() for w in dlg.findChildren(BodyLabel)
                     if not w.isHidden())


# ── beside the parts ─────────────────────────────────────────────────

@pytest.mark.parametrize("rel", [
    "files/0008/gamedata/menu.xml", "files/gamedata/menu.xml",
    "0008/gamedata/menu.xml", "gamedata/menu.xml", "menu.xml"])
@pytest.mark.parametrize("listed", [False, True])
def test_files_beside_the_parts_are_always_installed(
        game, tmp_path, rel, listed):  # noqa: F811
    pack = make_pack(tmp_path, game, three())
    _tree(pack, {rel: "<a/>", "readme.txt": "x"})
    if listed:
        (pack / "dmm_pack.json").write_text('{"title": "T"}', "utf-8")
    db = game.db()
    res = install(game, db, pack, [NAMES[0]])
    assert res.error is None and not res.info, (res.error, res.info)
    assert {r[0] for r in db.connection.execute(
        "SELECT entry_path FROM mod_deltas")} >= {
        "gamedata/menu.xml", "gamedata/notes.bin"}
    db.close()


def test_a_plugin_beside_the_parts_is_installed(game, tmp_path):  # noqa: F811
    pack = make_pack(tmp_path, game, three())
    (pack / "cam.asi").write_bytes(DLL)
    (pack / "cam.ini").write_text("a=1", "utf-8")
    db = game.db()
    res = install(game, db, pack, [])
    assert res.error is None
    assert {Path(p).name for p in res.asi_staged} == {"cam.asi", "cam.ini"}
    db.close()


def test_what_cannot_join_the_parts_is_named(game, host, tmp_path):  # noqa: F811
    pack = make_pack(tmp_path, game, three())
    _tree(pack, {"0036/0.paz": "x", "0036/0.pamt": "x", "setup.bat": "x"})
    read = mp.read_pack(pack)
    assert [p.name for p in read.parts] == ["Main (required)", *NAMES]
    shown = _texts(pp.FolderVariantDialog([], host, pack=read))
    assert "0036/0.paz" in shown and "setup.bat" in shown
    db = game.db()
    res = install(game, db, pack, [NAMES[0]])
    assert res.error is None
    assert "0036/0.paz" in res.info and "setup.bat" in res.info
    db.close()


def test_an_underscore_folder_is_offered_and_not_ticked(host, tmp_path):  # noqa: F811
    pack = mp.read_pack(_tree(tmp_path / "P", {
        "dmm_pack.json": '{"title": "T"}', "files/0008/ui/x.css": "x",
        "A/a.json": _json(0), "B/b.json": _json(1),
        "_Optional/c.json": _json(2), "_Notes/readme.txt": "x",
        "_Tools/fix.exe": "x"}))
    dlg = pp.FolderVariantDialog([], host, pack=pack)
    assert [r["filename"] for r in dlg._rows] == [
        ".", "A", "B", "_Optional"]
    assert _checked(dlg) == [True, True, True, False]
    assert pack.skipped == ("_Tools",)


def test_folders_in_an_optional_folder_are_parts(tmp_path):
    files = {"Main (required)/a.json": _json(0),
             "Optional/Red/r.json": _json(1, "01"),
             "Optional/Blue/b.json": _json(1, "02")}
    rows = _rows(mp.read_pack(_tree(tmp_path / "P", files)))
    assert [(r["label"], r.get("clashes")) for r in rows.values()] == [
        ("Main", None), ("Optional / Blue", ["Optional/Red"]),
        ("Optional / Red", ["Optional/Blue"])]
    # a mod with a file of its own there is one part
    files["Optional/modinfo.json"] = "{}"
    del files["Optional/Blue/b.json"]
    files["Optional/Blue/b.json"] = _json(2)
    assert set(_rows(mp.read_pack(_tree(tmp_path / "Q", files)))) == {
        "Main (required)", "Optional"}


# ── plugins ──────────────────────────────────────────────────────────

def test_what_belongs_to_a_plugin_goes_with_it(game, tmp_path):  # noqa: F811
    from cdumm.asi.asi_manager import AsiManager
    pack = make_pack(tmp_path, game, three())
    _tree(pack / "Camera", {
        "cam.asi": "MZ", "cam.toml": "a", "other.ini": "b", "cam.dat": "c",
        "help.dll": "MZ", "data/x.bin": "d", "readme.txt": "e"})
    db = game.db()
    res = install(game, db, pack, ["Camera"])
    assert res.error is None
    staged = Path(res.asi_staged[0]).parent
    assert {f.relative_to(staged).as_posix() for f in staged.rglob("*")
            if f.is_file()} == {"cam.asi", "cam.toml", "other.ini",
                                "cam.dat", "help.dll", "data/x.bin"}
    bin64 = game.dir / "bin64"
    bin64.mkdir(exist_ok=True)
    AsiManager(bin64).install(staged)
    assert (bin64 / "cam.asi").is_file() and (bin64 / "cam.toml").is_file()
    db.close()


# ── files that can't be read or placed ───────────────────────────────

def test_broken_json_is_named(game, host, tmp_path):  # noqa: F811
    pack = make_pack(tmp_path, game, three())
    _tree(pack, {"beside.field.json": '{"a": "', "Bad/b.field.json": "{'",
                 "Main (required)/in.field.json": '{"a": "'})
    read = mp.read_pack(pack)
    shown = _texts(pp.FolderVariantDialog([], host, pack=read))
    assert "beside.field.json" in shown and "b.field.json" in shown
    db = game.db()
    res = install(game, db, pack, [NAMES[0]])
    assert res.error is None
    for name in ("beside.field.json", "Bad/b.field.json",
                 "Main (required)/in.field.json"):
        assert name in res.info
    db.close()


def test_new_files_without_a_number_do_not_stop_the_json(
        game, tmp_path):  # noqa: F811
    pack = _tree(tmp_path / "P", {
        "Main (required)/gamedata/props/zz_new.prefab": "new",
        "Main (required)/m.json": json.dumps({"patches": [{
            "game_file": game.path("raw"),
            "changes": [game.change("raw", 10, b"\x07" * 4)]}]}),
        "Extra/e.json": json.dumps({"patches": [{
            "game_file": game.path("raw"),
            "changes": [game.change("raw", 20, b"\x08" * 4)]}]})})
    db = game.db()
    res = install(game, db, pack, ["Extra"])
    assert res.error is None and "zz_new.prefab" in res.info
    _switch_on(db)
    db.close()
    assert _apply(game)[0] == []
    assert game.read_entry("raw")[10:14] == b"\x07" * 4
    assert game.read_entry("raw")[20:24] == b"\x08" * 4


def test_only_new_files_without_a_number_are_refused_by_name(
        game, tmp_path):  # noqa: F811
    pack = _tree(tmp_path / "P", {
        "Main (required)/gamedata/zz_new.prefab": "new",
        "Extra/gamedata/zz_more.prefab": "new"})
    db = game.db()
    res = install(game, db, pack, [])
    assert "zz_new.prefab" in res.error and "folder number" in res.error
    assert not db.connection.execute("SELECT * FROM mods").fetchall()
    db.close()


# ── parts that touch each other ──────────────────────────────────────

def test_listed_parts_that_cannot_be_layered_untick_each_other(tmp_path):
    def two(a: str, b: str) -> dict:
        return _rows(mp.read_pack(_tree(tmp_path / a, {
            "dmm_pack.json": '{"title": "T"}',
            "A/a.json": json.dumps(toggle(0, bytes(4), b"\1" * 4)),
            "B/b.json": b})))
    part = two("one", json.dumps(toggle(2, bytes(4), b"\2" * 4)))
    assert part["B"]["clashes"] == ["A"] and "overlaps" not in part["B"]


def test_parts_with_two_versions_of_a_file_are_refused(tmp_path):
    pack = mp.read_pack(_tree(tmp_path / "P", {
        "Main (required)/a.json": _json(0), "A/0008/ui/x.css": "1",
        "B/0008/ui/x.css": "2"}))
    with pytest.raises(mp.PartsRefused, match="both bring 0008/ui/x.css"):
        mp.compose(pack, pack.picked(["A", "B"]), tmp_path / "out")


@pytest.mark.parametrize("flags, kept", [((True, True), True),
                                         ((True, False), False)])
def test_partial_apply_and_game_version_are_kept(tmp_path, flags, kept):
    files = {}
    for i, (name, flag) in enumerate(zip(
            ("A (required)", "B"), flags, strict=True)):
        data = json.loads(_json(i))
        data["game_version"] = "2.07.03"
        if flag:
            data["allow_partial_apply"] = True
        files[f"{name}/x.json"] = json.dumps(data)
    pack = mp.read_pack(_tree(tmp_path / "P", files))
    out = json.loads(mp.compose(pack, pack.picked(["B"]), tmp_path / "out")
                     .json_path.read_text("utf-8"))
    assert out["game_version"] == "2.07.03"
    assert out.get("allow_partial_apply", False) is kept


# ── updates ──────────────────────────────────────────────────────────

def _source(db, game, mid) -> Path:  # noqa: F811
    from cdumm.storage.config import Config
    mod = dict(zip(("id", "name", "json_source", "source_path"),
                   db.connection.execute(
                       "SELECT id, name, json_source, source_path FROM mods "
                       "WHERE id = ?", (mid,)).fetchone(), strict=True))
    return Path(resolve_reimport_source(mod, game.dir, Config(db)))


def test_reimport_after_an_update_by_one_json(game, tmp_path):  # noqa: F811
    db = game.db()
    mid = install(game, db, make_pack(tmp_path, game, three()),
                  [NAMES[0]]).mod_id
    kept = game.cdmods / "sources" / str(mid)
    card_file = kept / "_game_files" / "x.bin"      # not the pack's
    new = tmp_path / "new.json"
    new.write_text(json.dumps({"name": "Made Up Pack", "patches": [{
        "game_file": game.path("raw"),
        "changes": [game.change("raw", 10, b"\x07" * 4)]}]}), "utf-8")

    def run():
        res = import_from_json_patch(
            new, game.dir, db, SnapshotManager(db), game.cdmods / "deltas",
            existing_mod_id=mid)
        card_file.parent.mkdir(parents=True, exist_ok=True)
        card_file.write_bytes(b"x")
        return res
    assert mp.updating_without_parts(db, mid, run).error is None
    assert not (kept / mp.PARTS_FILE).exists()
    assert {f for f in kept.rglob("*") if f.is_file()} <= {
        card_file, kept / new.name}
    assert card_file.is_file()
    source = _source(db, game, mid)
    assert detect_format(source) == "json_patch"
    assert b"07070707" in source.read_bytes()
    db.close()


def test_reimport_after_an_update_with_files_only(game, tmp_path):  # noqa: F811
    db = game.db()
    pack = make_pack(tmp_path, game, three())
    _tree(pack, {"Menu/m.json": json.dumps({"patches": [{
        "game_file": game.path("xml"),
        "changes": [game.change("xml", 4, b"zz")]}]})})
    mid = install(game, db, pack, ["Menu"]).mod_id
    offers.record_apply(db.connection, [{"mod_id": mid, "stem": "x"}], {mid})
    plain = tmp_path / "plain" / "files" / RAW
    plain.parent.mkdir(parents=True)
    plain.write_bytes(main_bytes(game))
    (tmp_path / "plain" / "mod.json").write_text(
        json.dumps({"modinfo": {"title": "Made Up Pack"}}), "utf-8")
    assert mp.updating_without_parts(db, mid, lambda: import_from_folder(
        tmp_path / "plain", game.dir, db, SnapshotManager(db),
        game.cdmods / "deltas", existing_mod_id=mid)).error is None
    assert db.connection.execute(
        "SELECT json_source FROM mods").fetchone()[0] is None
    assert offers.open_needs(db.connection) == {}
    assert detect_format(_source(db, game, mid)) != "parts"
    db.close()


# ── the window ───────────────────────────────────────────────────────

def test_old_ticks_that_clash_now_are_named(host, tmp_path):  # noqa: F811
    pack = mp.read_pack(_tree(tmp_path / "P", {
        "Main (required)/m.json": _json(9),
        "A/a.json": _json(0, "01"), "B/b.json": _json(0, "02")}))
    dlg = pp.FolderVariantDialog([], host, pack=pack, ticked={"A", "B"},
                                 known=["Main (required)", "A", "B"])
    assert _checked(dlg) == [True, False, True]
    assert "others that are checked: B\n" in _texts(dlg) + "\n"


def test_presets_that_clash_are_unticked_when_the_override_ends(
        host, tmp_path):  # noqa: F811
    presets = [(tmp_path / f"{n}.json", json.loads(_json(at, value)))
               for n, at, value in (("a", 0, "01"), ("b", 0, "02"),
                                    ("c", 5, "01"))]
    dlg = pp.PresetPickerDialog(presets, host)
    dlg._override_btn.click()
    for w in dlg._widgets:
        w.setChecked(True)
    assert _checked(dlg) == [True] * 3
    dlg._override_btn.click()
    assert _checked(dlg) == [True, False, True]
    assert "Unchecked" in _texts(dlg)


def test_a_checkbox_and_a_choice_that_clash(host):  # noqa: F811
    from PySide6.QtWidgets import QButtonGroup, QCheckBox, QRadioButton
    a, b, none, c = (QRadioButton(), QRadioButton(), QRadioButton(),
                     QCheckBox())
    group = QButtonGroup(host)
    for w in (a, b, none):
        group.addButton(w)
    a.setChecked(True)
    pp.untick_clashing({0: a, 1: b, 2: none, 3: c}, [{3}, {3}, set(), {0, 1}])
    c.setChecked(True)
    assert none.isChecked() and c.isChecked()
    b.setChecked(True)
    assert not c.isChecked()


def test_the_buttons_stay_in_a_small_window(host, tmp_path):  # noqa: F811
    files = {"Main (required)/m.json": _json(0)}
    files |= {f"A renamed part with a long name, number {i}/p.json":
              _json(i) for i in range(1, 31)}
    old = [f"An old part with a long name, number {i}" for i in range(30)]
    dlg = pp.FolderVariantDialog(
        [], host, pack=mp.read_pack(_tree(tmp_path / "P", files)),
        ticked=set(old), known=["Main (required)", *old])
    host.show()
    dlg.show()
    from PySide6.QtWidgets import QApplication
    QApplication.processEvents()
    from PySide6.QtCore import QPoint
    for button in (dlg.yesButton, dlg.cancelButton):
        bottom = button.mapTo(dlg, QPoint(0, button.height())).y()
        assert button.isVisible() and bottom <= 700
    assert "and 25 more" in _texts(dlg)
    dlg.close()
