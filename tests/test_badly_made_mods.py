"""A badly made JSON mod never breaks its import: what is wrong with it is
said, and Apply does what the import said.

Real imports and Applies on ``test_inplace_install``'s made-up game.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cdumm.engine import import_handler as IH
from cdumm.engine.json_patch_handler import _apply_byte_patches
from cdumm.engine.mod_json import plain_text, stored_name
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.storage.database import Database
from tests.test_inplace_install import Game, _apply, game  # noqa: F401

NOTES = "gamedata/notes.bin"
HALF = "Emo\ud83d ji"                       # half of an emoji
ROUTES = ("json", "zip", "folder")


def _mod(g: Game, **first) -> dict:
    """Two changes to one file, the first with ``first`` in it."""
    return {"modinfo": {"title": "Notes"}, "patches": [{
        "game_file": NOTES, "changes": [
            {**g.change("raw", 10, b"BBBB"), **first},
            g.change("raw", 30, b"CC")]}]}


def _import(g: Game, db, tmp_path: Path, doc, route: str = "json", **more):
    src = tmp_path / "in" / "Notes"
    src.mkdir(parents=True, exist_ok=True)
    docs = doc if isinstance(doc, dict) and "a.json" in doc else {
        "notes.json": doc}
    for name, d in docs.items():
        (src / name).write_text(json.dumps(d), encoding="utf-8")
    args = (g.dir, db, SnapshotManager(db), g.cdmods / "deltas")
    if route == "json":
        return IH.import_from_json_patch(src / "notes.json", *args, **more)
    if route == "folder":
        return IH.import_from_folder(src, *args, **more)
    with zipfile.ZipFile(src.parent / "Notes.zip", "w") as z:
        for name in docs:
            z.write(src / name, name)
    return IH.import_from_zip(src.parent / "Notes.zip", *args, **more)


def _cards(db) -> list[tuple]:
    return db.connection.execute(
        "SELECT name, author, version, description FROM mods").fetchall()


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("key", ["original", "patched"])
@pytest.mark.parametrize("value", [None, [66, 66], 42, 1.5, {"a": 1}, True,
                                   "zz", "424"])
def test_bytes_that_are_no_hex_are_told(
        game, tmp_path, route, key, value):  # noqa: F811
    db = game.db()
    got = _import(game, db, tmp_path, _mod(game, **{key: value}), route)
    assert not got.error
    assert "leaves out everything this mod changes in 1 game file(s)" \
        in got.info
    assert f"- {NOTES}: 1 of 2 change(s) (at offset 10: malformed hex in " \
        f"'{key}'" in got.info


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("break_it, why", [
    (lambda d: d["patches"].insert(1, None), "patch number 2 in it isn't"),
    (lambda d: d["patches"].append("x"), "patch number 2 in it isn't"),
    (lambda d: d["patches"][0].update(changes=3), "patch number 1 in it"),
    (lambda d: d["patches"][0]["changes"].append(None), "patch number 1"),
    (lambda d: d["patches"][0].update(game_file=[1]), "its game file"),
    (lambda d: d["patches"][0].update(signature=[1]), "isn't text"),
    (lambda d: d["patches"][0].update(changes=None), "changes nothing"),
    (lambda d: d["patches"][0].update(changes=[]), "changes nothing"),
])
def test_a_file_that_is_no_mod_is_refused_with_the_reason(
        game, tmp_path, route, break_it, why):  # noqa: F811
    db = game.db()
    doc = _mod(game)
    break_it(doc)
    got = _import(game, db, tmp_path, doc, route)
    assert "notes.json can't be used as a mod: " in got.error
    assert why in got.error
    assert _cards(db) == []


def test_patches_without_a_file_or_changes_are_passed_over(
        game, tmp_path):  # noqa: F811
    db = game.db()
    doc = _mod(game)
    doc["patches"] += [{"game_file": NOTES}, {"changes": [
        {"offset": 1, "patched": "00"}]}]
    got = _import(game, db, tmp_path, doc)
    assert not got.error and not got.info


@pytest.mark.parametrize("route", ROUTES)
def test_details_that_are_no_text(game, tmp_path, route):  # noqa: F811
    db = game.db()
    doc = _mod(game)
    doc["modinfo"] = {"title": HALF, "author": ["a"], "version": 1.5,
                      "description": HALF}
    got = _import(game, db, tmp_path, doc, route)
    assert not got.error
    ((name, author, version, text),) = _cards(db)
    assert name.startswith("Emo") and "\ud83d" not in name
    assert (author, version, text) == (None, "1.5", "Emo\ufffd ji")


@pytest.mark.parametrize("title", [5, ["a"], {"a": 1}, None, "", "L" * 400,
                                   "CON", "a\nb", "a\0b", "..."])
def test_every_title_can_be_imported(game, tmp_path, title):  # noqa: F811
    db = game.db()
    doc = _mod(game)
    doc["modinfo"]["title"] = title
    assert not _import(game, db, tmp_path, doc).error
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    errors, _w, _d = _apply(game)
    assert not errors
    assert game.read_entry("raw")[10:14] == b"BBBB"


def test_a_folder_keeps_its_good_mod(game, tmp_path):  # noqa: F811
    db = game.db()
    bad = _mod(game)
    bad["patches"].append(None)
    got = _import(game, db, tmp_path, {"a.json": bad, "b.json": _mod(game)},
                  "folder")
    assert not got.error
    assert "a.json (patch number 2 in it isn't written as one)" in got.info
    assert len(_cards(db)) == 1


def test_a_folder_of_bad_mods_names_each(game, tmp_path):  # noqa: F811
    db = game.db()
    bad, bad2 = _mod(game), _mod(game)
    bad["patches"].append(None)
    bad2["patches"][0]["changes"] = 3
    got = _import(game, db, tmp_path, {"a.json": bad, "b.json": bad2},
                  "folder")
    assert "a.json (patch number 2 in it" in got.error
    assert "b.json (patch number 1 in it" in got.error
    assert _cards(db) == []


@pytest.mark.parametrize("break_it", [
    lambda d: d["patches"].append(None),
    lambda d: d["patches"][0].update(changes=[])])
def test_an_archive_takes_the_first_json_that_can_be_used(
        game, tmp_path, break_it):  # noqa: F811
    db = game.db()
    bad = _mod(game)
    break_it(bad)
    good = _mod(game)
    good["modinfo"]["title"] = "Good"
    got = _import(game, db, tmp_path, {"a.json": bad, "b.json": good}, "zip")
    assert not got.error
    assert "not installed: a.json" in got.info
    assert [c[0] for c in _cards(db)] == ["Good"]


@pytest.mark.parametrize("text", [
    lambda t: t[:-1] + ",}", lambda t: "// mine\n" + t])
def test_a_file_only_the_import_can_read_is_stored_readable(
        game, tmp_path, text):  # noqa: F811
    db = game.db()
    src = tmp_path / "notes.json"
    src.write_text(text(json.dumps(_mod(game))), encoding="utf-8")
    got = IH.import_from_json_patch(
        src, game.dir, db, SnapshotManager(db), game.cdmods / "deltas")
    assert not got.error
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    errors, warnings, _d = _apply(game)
    assert not errors
    assert not any("can't be read" in w for w in warnings)
    assert game.read_entry("raw")[10:14] == b"BBBB"


@pytest.mark.parametrize("route", ROUTES)
def test_an_infinite_offset_is_told(game, tmp_path, route):  # noqa: F811
    db = game.db()
    got = _import(game, db, tmp_path, _mod(game, offset=float("inf")), route)
    assert not got.error
    assert f"- {NOTES}: 1 of 2 change(s)" in got.info


@pytest.mark.parametrize("route", ROUTES)
def test_the_check_only_reads_and_reads_an_archive_once(
        game, tmp_path, monkeypatch, route):  # noqa: F811
    from cdumm.engine import snapshot_manager as SM
    db = game.db()
    doc = _mod(game, original="00000000")
    doc["patches"].append({"game_file": game.path("lz4"), "changes": [
        {"offset": 1, "original": "0000", "patched": "4141"}]})
    files = {p.relative_to(game.cdmods) for p in game.cdmods.rglob("*")
             if "vanilla" in p.parts}
    hashed = []
    real = SM.hash_matches
    monkeypatch.setattr(SM, "hash_matches", lambda path, h: (
        hashed.append(str(path)), real(path, h))[1])
    assert "leaves out" in _import(game, db, tmp_path, doc, route).info
    assert len(hashed) == len(set(hashed))
    assert files == {p.relative_to(game.cdmods)
                     for p in game.cdmods.rglob("*") if "vanilla" in p.parts}


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("odd", [
    {"original": "00000000"}, {"offset": 900_000}, {"patched": ""}])
def test_no_half_patched_copy_is_kept(
        game, tmp_path, route, odd):  # noqa: F811
    db = game.db()
    got = _import(game, db, tmp_path, _mod(game, **odd), route)
    assert "leaves out" in got.info
    assert got.changed_files
    assert db.connection.execute(
        "SELECT entry_path, delta_path FROM mod_deltas").fetchall() == [
            (NOTES, "")]


def test_a_change_switched_off_isnt_told_again(game, tmp_path):  # noqa: F811
    db = game.db()
    doc = _mod(game, original="00000000")
    first = _import(game, db, tmp_path, doc, "zip")
    assert "leaves out" in first.info
    db.connection.execute("UPDATE mods SET disabled_patches = '[0]'")
    db.connection.commit()
    again = _import(game, db, tmp_path, doc, "zip",
                    existing_mod_id=first.mod_id)
    assert not again.error
    assert "leaves out" not in (again.info or "")


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("unsafe", [
    {"type": "insert", "bytes": "41"}, {"patched": "4141"},
    {"patched": "4141", "original": ""}])
def test_changes_this_game_version_never_takes(
        game, tmp_path, monkeypatch, route, unsafe):  # noqa: F811
    from cdumm.archive import papgt_manager as PM
    monkeypatch.setattr(PM, "game_uses_signed_index", lambda _d: True)
    db = game.db()
    doc = _mod(game)
    doc["patches"][0]["changes"].append({"offset": 50, **unsafe})
    got = _import(game, db, tmp_path, doc, route)
    assert "doesn't give the original bytes" in got.info


@pytest.mark.parametrize("route", ["zip", "folder"])
@pytest.mark.parametrize("odd", [
    {"original": "00000000"}, {"offset": 900_000}])
@pytest.mark.parametrize("index_backup", [False, True])
def test_an_author_can_allow_a_part(
        game, tmp_path, route, odd, index_backup):  # noqa: F811
    db = game.db()
    if index_backup:    # a backup with the index and not the archive
        kept = game.cdmods / "vanilla" / "0008"
        kept.mkdir(parents=True, exist_ok=True)
        (kept / "0.pamt").write_bytes(
            (game.dir / "0008" / "0.pamt").read_bytes())
    doc = {**_mod(game, **odd), "allow_partial_apply": True}
    got = _import(game, db, tmp_path, doc, route)
    assert "allows it to be installed without them" in got.info
    assert "1 of " in got.info and "leaves out everything" not in got.info
    rows = db.connection.execute(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = ?",
        (got.mod_id,)).fetchall()
    assert rows and all(r[0] for r in rows)


@pytest.mark.parametrize("before", ROUTES)
@pytest.mark.parametrize("route", ["zip", "folder"])
@pytest.mark.parametrize("same", [True, False])
def test_switched_off_changes_are_of_that_version(
        game, tmp_path, before, route, same):  # noqa: F811
    db = game.db()
    first = _import(game, db, tmp_path, _mod(game), before)
    db.connection.execute("UPDATE mods SET disabled_patches = '[1]'")
    db.connection.commit()
    doc = _mod(game)
    if not same:
        doc["patches"][0]["changes"].insert(0, game.change("raw", 50, b"DD"))
    got = _import(game, db, tmp_path, doc, route,
                  existing_mod_id=first.mod_id)
    assert not got.error
    assert db.connection.execute(
        "SELECT disabled_patches FROM mods").fetchall() == [
            ("[1]" if same else None,)]


def test_the_names_of_mods_files_leave_nothing_behind(
        game, tmp_path, monkeypatch):  # noqa: F811
    from cdumm.engine import temp_workspace as TW
    from cdumm.engine.apply_engine import collect_paz_dir_overrides
    db = game.db()
    db.connection.execute("INSERT INTO mods (id, name, mod_type, priority, "
                          "enabled) VALUES (9, 'pack', 'paz', 9, 1)")
    for name in ("0.paz", "0.pamt"):
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path) VALUES "
            "(9, ?, ?)", (f"0036/{name}", str(game.dir / "0008" / name)))
    db.connection.commit()
    made = []
    real = TW.make_temp_dir
    monkeypatch.setattr(TW, "make_temp_dir", lambda *a, **k: (
        made.append(real(*a, **k)), made[-1])[1])
    assert NOTES in collect_paz_dir_overrides(db, names_only=True)
    assert made and not any(p.exists() for p in made)


def test_a_second_way_to_the_place_counts():
    data = bytearray(b"abcdef")
    assert _apply_byte_patches(data, [{
        "entry": "First", "rel_offset": -8, "offset": 2,
        "original": b"cd".hex(), "patched": b"XY".hex()}],
        name_offsets={"First": 0})[:2] == (1, 0)
    assert data == b"abXYef"


def test_variant_details_are_text(tmp_path):
    from cdumm.engine.variant_handler import build_variants_metadata
    doc = {"version": [1, 2], "author": {"x": 1}, "patches": [
        {"game_file": NOTES, "changes": []}]}
    got = build_variants_metadata(
        [(tmp_path / "a.json", doc)], {tmp_path / "a.json"})
    assert "[1, 2]" not in str(got) and "{'x'" not in str(got)


def test_the_screens_take_what_the_import_takes(tmp_path):
    from cdumm.gui import preset_picker as PP
    for label in (None, 5, [1], HALF):
        doc = {"name": 5, "patches": [
            {"game_file": NOTES, "label": label, "changes": [
                {"offset": 1, "label": label}, {"offset": 1, "label": "x"}]},
            {"game_file": NOTES, "changes": None}]}
        PP.has_labeled_changes(doc)
        PP._detect_mutex_offset_groups(doc)
        PP._detect_preset_groups(doc)
        for n in "ab":
            (tmp_path / f"{n}.json").write_text(json.dumps(doc), "utf-8")
        for _p, got in PP.find_json_presets(tmp_path):
            assert got["name"] == "5"
            assert [len(p["changes"]) for p in got["patches"]] == [2, 0]


def test_an_empty_choice_stays_one_and_a_broken_one_doesnt(tmp_path):
    from cdumm.engine.mutex_json_folder import detect_mutex_folder_jsons
    from cdumm.gui.preset_picker import find_json_presets
    patch = {"game_file": NOTES, "changes": [
        {"offset": 1, "original": "00", "patched": "01"}]}
    for name, patches in (("off", [{**patch, "changes": []}]),
                          ("bad", [patch, None]), ("x2", [patch]),
                          ("x3", [patch])):
        (tmp_path / f"{name}.json").write_text(
            json.dumps({"patches": patches}), encoding="utf-8")
    assert [p.stem for p, _d in find_json_presets(tmp_path)] == [
        "off", "x2", "x3"]
    assert "bad" not in [p.stem for p, _d in
                         detect_mutex_folder_jsons(tmp_path)]


def test_one_file_never_ends_a_batch(game, tmp_path, monkeypatch):  # noqa: F811
    from cdumm import worker_process as WP
    db = game.db()
    db.close()
    said = []
    monkeypatch.setattr(WP, "_emit", said.append)
    good = tmp_path / "good.json"
    good.write_text(json.dumps(_mod(game)), encoding="utf-8")
    deep = tmp_path / "deep.json"
    deep.write_text("[" * 200_000, encoding="utf-8")
    paths = tmp_path / "paths.txt"
    paths.write_text(f"{deep}\n{good}\n", encoding="utf-8")
    WP._run_batch_import(str(paths), str(game.dir), str(game.db_path),
                         str(game.cdmods / "deltas"))
    items = {m["index"]: m for m in said if m.get("type") == "batch_item"}
    assert items[0].get("error")
    assert not items[1].get("error")


@pytest.mark.parametrize("route", ROUTES)
def test_a_broken_update_keeps_the_installed_version(
        game, tmp_path, route):  # noqa: F811
    db = game.db()
    first = _import(game, db, tmp_path, _mod(game), route)
    assert not first.error
    rows = db.connection.execute(
        "SELECT * FROM mod_deltas ORDER BY id").fetchall()
    bad = _mod(game)
    bad["patches"].append(None)
    got = _import(game, db, tmp_path, bad, route,
                  existing_mod_id=first.mod_id)
    assert got.error.endswith(
        "The previously installed version is still installed.")
    assert db.connection.execute(
        "SELECT * FROM mod_deltas ORDER BY id").fetchall() == rows


@pytest.mark.parametrize("route", ROUTES)
def test_the_import_tells_what_apply_leaves_out(
        game, tmp_path, route):  # noqa: F811
    db = game.db()
    good = game.add_mod(db, "good", {"raw": [game.change("raw", 100, b"OK")]})
    got = _import(game, db, tmp_path, _mod(game, original="00000000"), route)
    assert (f"- {NOTES}: 1 of 2 change(s) (at offset 10: the game has other "
            f"bytes there)") in got.info
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    errors, _w, _d = _apply(game)
    assert good and not errors
    now, was = game.read_entry("raw"), game.bodies["raw"][4]
    assert now[100:102] == b"OK"
    assert now[:100] == was[:100]           # nothing of the other mod


def test_another_mods_bytes_in_the_game_are_not_held_against_a_mod(
        game, tmp_path):  # noqa: F811
    """Installed in place, a mod's bytes are in the game's own archive."""
    db = game.db()
    game.add_mod(db, "first", {"raw": [game.change("raw", 10, b"XXXX")]})
    db.close()
    assert not _apply(game)[0]
    assert game.read_entry("raw")[10:14] == b"XXXX"
    db = Database(game.db_path)
    db.initialize()
    got = _import(game, db, tmp_path, _mod(game))
    assert not got.error and not got.info


@pytest.mark.parametrize("change, why", [
    ({"offset": 5000, "bytes": "00"}, "exceeds file size"),
    ({"offset": 1, "bytes": "zz"}, "malformed hex in 'bytes'"),
])
def test_an_insert_that_cant_be_made_counts(change, why):
    data, skipped = bytearray(b"abcdef"), []
    got = _apply_byte_patches(
        data, [{"type": "insert", **change}], skipped_out=skipped)
    assert got[:2] == (0, 1) and data == b"abcdef"
    assert why in skipped[0]["reason"]


def test_stored_names():
    assert stored_name("Better Swords") == "Better Swords"
    names = [stored_name(t) for t in (
        "Foo:Bar", "Foo?Bar", "con", "CON.x", "L" * 400, "L" * 401, "", ".")]
    assert len(set(names)) == len(names)
    for n in names:
        assert 0 < len(n) <= 110 and not set(n) & set('<>:"/\\|?*')
        assert n.split(".")[0].lower() != "con"


def test_plain_text():
    assert plain_text("\U0001f600 ok") == "\U0001f600 ok"
    assert plain_text(HALF) == "Emo\ufffd ji"
    assert [plain_text(v) for v in (5, 1.5, True, None, [1], 10 ** 5000)] \
        == ["5", "1.5", None, None, None, None]


def test_inspect_mod_says_what_is_wrong(game, tmp_path):  # noqa: F811
    from cdumm.engine.mod_diagnostics import _diagnose_json_patch
    doc = _mod(game)
    doc["patches"].append(None)
    said: list[str] = []
    _diagnose_json_patch(doc, "notes.json", game.dir, said)
    assert "patch number 2 in it isn't written as one" in said[-1]
