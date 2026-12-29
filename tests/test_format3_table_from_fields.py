"""A Format 3 file that doesn't say which table it changes
(``format3_handler.table_of_fields``)."""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cdumm.engine import format3_handler
from cdumm.engine import import_handler as I
from cdumm.engine.format3_handler import parse_format3_mod_targets, table_of_fields
from cdumm.engine.json_patch_handler import is_natt_format_3
from cdumm.engine.table_names_207 import tables_with

PARTS = ("cooltime.a", "cooltime.b", "cooltime.c")
PATCH = "<xml-patch><remove at='//a'/></xml-patch>"
ADD_TARGET = 'Its author has to add "target" with the table\'s name'


def doc(*fields: str, **more) -> dict:
    return {"modinfo": {"title": "Made up"}, "format": 3, "intents": [
        {"entry": "Item_Rat", "key": 1001335, "field": f, "op": "set",
         "new": 5} for f in fields], **more}


def test_the_one_table_that_has_the_fields():
    assert table_of_fields(doc(*PARTS)["intents"]) == "iteminfo.pabgb"
    # skill's and reserveslot's cooltime is one number, with no parts
    assert tables_with(["cooltime.a"]) == ["iteminfo"]
    assert sorted(tables_with(["cooltime"])) == [
        "iteminfo", "reserveslot", "skill"]


@pytest.mark.parametrize("intents, why", [
    (doc("cooltime")["intents"], "and 3 tables have its fields"),
    (doc("no_such_field")["intents"], "its fields don't show it"),
    ([], "its fields don't show it")])
def test_fields_that_show_no_table_are_refused(intents, why):
    with pytest.raises(ValueError, match=why):
        table_of_fields(intents)


@pytest.mark.parametrize("change", [
    {"entry": ""}, {"entry": None}, {"entry": "1001335"}, {"entry": 1001335},
    {"entry": "ItemInfo"}, {"match": {}}, {"op": "clone_record"},
    {"op": "delete_record"}, {"field": None}])
def test_a_change_without_a_record_name_shows_no_table(change):
    # its key, or its match, would find records in a wrong table too
    intents = doc("cooltime.a", "cooltime.b")["intents"]
    intents[1].update(change)
    with pytest.raises(ValueError, match="its fields don't show it"):
        table_of_fields(intents)


def test_the_tables_whose_records_have_no_names():
    from .test_format3_207_storeinfo_game import GAME
    if GAME is None:
        pytest.skip("set CDUMM_GAME_DIR to a game 2.07.0x install")
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.archive.table_ext import to_legacy_name
    from cdumm.engine import format3_206
    from cdumm.engine.json_patch_handler import _extract_from_paz
    folder = str(Path(GAME) / "0008")
    files = {to_legacy_name(e.path.lower()).rsplit("/", 1)[-1]: e
             for e in parse_pamt(f"{folder}/0.pamt", paz_dir=folder)}
    nameless = set()
    for stem in format3_206.load_policies()[0].tables:
        if f"{stem}.pabgb" in files:
            table, _why = format3_206.open_table(stem, *(
                _extract_from_paz(files[f"{stem}.{ext}"])
                for ext in ("pabgb", "pabgh")))
            if table and not all(e.name for e in table.by_key.values()):
                nameless.add(stem)
    assert nameless == format3_handler._NAMELESS


@pytest.mark.parametrize("fields, tables", [
    # these are only in the layouts of game 2.07.02
    (["cost_list", "level_data_list"], ["factionmanagement"]),
    (["cost_list"], ["factionmanagement", "housingobjectinfo"]),
    # a known name with an index or a member behind it, and raw names
    (["drops[0].rates"], ["dropsetinfo"]),
    (["cond_data_list[0].raw_a"], ["interactioninfo"]),
    (["_buff_data_raw"], ["skill"]),
    (["skeleton_name"], ["characterinfo"]),
    (["cooltime.a", "drops"], []), (["[0]"], []), (["a b"], [])])
def test_the_names_a_table_has(fields, tables):
    assert sorted(tables_with(fields)) == tables


def test_an_inventory_field_of_the_later_layout():
    from cdumm.semantic.build_layouts import builds
    late = next(b for b in builds() if b.build == "2.07.02")
    names = [n for n, _d in late.fields[late.tables["inventory"].cls]]
    assert tables_with(names) == ["inventory"]


@pytest.fixture
def importing(tmp_path):
    """Import a made-up folder of files, or a zip of it, into no game."""
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    db = Database(tmp_path / "t.db")
    db.initialize()

    def run(files: dict, zipped: bool = False, existing=None, name="Pack"):
        src = tmp_path / name
        src.mkdir(exist_ok=True)
        for rel, data in files.items():
            f = src / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(data if isinstance(data, str) else json.dumps(data),
                         encoding="utf-8")
        how = I.import_from_folder
        if zipped:
            files, src = src, tmp_path / f"{name}.zip"
            with zipfile.ZipFile(src, "w") as z:
                for f in files.rglob("*"):
                    if f.is_file():
                        z.write(f, f.relative_to(files).as_posix())
            how = I.import_from_zip
        return how(src, tmp_path, db, SnapshotManager(db),
                   tmp_path / "CDMods" / "deltas", existing_mod_id=existing)
    run.db = db
    yield run
    db.close()


def test_target_goes_before_file_in_a_pack(tmp_path):
    from cdumm.engine.variant_handler import synthesize_merged_json
    (tmp_path / "variants").mkdir()
    (tmp_path / "variants" / "a.json").write_text(json.dumps(
        doc(*PARTS, target="iteminfo.pabgb", file="Fat 1")))
    merged = synthesize_merged_json(
        tmp_path, [{"filename": "a.json", "enabled": True}])
    (table, intents), = parse_format3_mod_targets(merged)
    assert table == "iteminfo.pabgb" and len(intents) == 3


def tables(db):
    path, = db.connection.execute("SELECT json_source FROM mods").fetchone()
    (table, intents), = parse_format3_mod_targets(Path(path))
    return table, [i.new for i in intents]


def pack(**more):
    made = {f"Food_{n}s.json": doc(*PARTS, **more) for n in (5, 9)}
    for n, data in zip((5, 9), made.values()):
        for change in data["intents"]:
            change["new"] = n
    return made


@pytest.mark.parametrize("zipped", [False, True])
@pytest.mark.parametrize("more", [{}, {"target": "iteminfo.pabgb"}])
def test_a_pack_of_versions(importing, tmp_path, monkeypatch, zipped, more):
    from cdumm.engine import table_names_207
    from cdumm.engine.variant_handler import update_variant_selection
    files = {**pack(**more), "read me.txt": "hello"}
    res = importing(files, zipped)
    assert res.error is None, res.error
    assert res.name == "Pack"
    assert ("so CDUMM uses that one." in (res.info or "")) is not bool(more)
    # the player's own file stays as it is
    assert json.loads((tmp_path / "Pack" / "Food_5s.json").read_text(
        "utf-8")) == files["Food_5s.json"]
    # a later CDUMM may know a second table with the same fields
    monkeypatch.setattr(table_names_207, "tables_with",
                        lambda _paths: ["iteminfo", "another"])
    assert tables(importing.db) == ("iteminfo.pabgb", [5] * 3)
    # the cog picks the other version
    update_variant_selection(
        res.mod_id, [{"enabled": False}, {"enabled": True}],
        tmp_path / "CDMods" / "mods", importing.db)
    assert tables(importing.db) == ("iteminfo.pabgb", [9] * 3)


def test_an_update_stays_on_its_card(importing):
    first = importing(pack())
    files = pack()
    for change in files["Food_5s.json"]["intents"]:
        change["new"] = 7
    res = importing(files, existing=first.mod_id)
    assert res.error is None and res.mod_id == first.mod_id
    assert tables(importing.db) == ("iteminfo.pabgb", [7] * 3)


@pytest.mark.parametrize("zipped", [False, True])
def test_a_pack_without_a_table_says_why(importing, zipped):
    res = importing({"a.json": doc("cooltime")}, zipped)
    assert res.mod_id is None
    assert res.error.startswith("Invalid Format 3 mod: this Format 3 file")
    assert res.error.endswith(ADD_TARGET)


def test_a_version_without_a_table_is_named(importing):
    res = importing({**pack(), "Food_odd.json": doc("cooltime")})
    assert res.error is None, res.error
    assert tables(importing.db) == ("iteminfo.pabgb", [5] * 3)
    assert "Food_odd.json (this Format 3 file doesn't say" in res.info


@pytest.mark.parametrize("zipped", [False, True])
def test_beside_another_mod_it_is_left_out(importing, zipped):
    res = importing({"gamedata/menu.xml.patch": PATCH,
                     "stray.json": doc("cooltime")}, zipped)
    assert res.error is None and res.mod_id is not None
    assert "stray.json (this Format 3 file doesn't say" in res.info
    assert ADD_TARGET in res.info


@pytest.mark.parametrize("beside", [
    "0008/0.paz", "gamedata/x.pabgb", "a.asi", "a.bat", "a.json",
    "ui/data.json", "ui/screen.html", "screen.html", "mod.json",
    "manifest.json"])
def test_only_alone_does_it_count(tmp_path, beside):
    for rel in ("Food.json", "modinfo.json", "docs/read me.txt", "README",
                "__MACOSX/._Food.json", "__MACOSX/x"):
        p = tmp_path / rel
        p.parent.mkdir(exist_ok=True)
        p.write_text(json.dumps(doc(*PARTS)) if rel == "Food.json" else "{}")
    assert [p.name for p in I._files_without_table(tmp_path)] == ["Food.json"]
    p = tmp_path / beside
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps(doc("cooltime", target="skill.pabgb")))
    assert I._files_without_table(tmp_path) == []


def test_beside_another_mod_the_table_to_add_is_named(importing):
    res = importing({"gamedata/menu.xml.patch": PATCH,
                     "stray.json": doc(*PARTS)})
    assert res.error is None and res.mod_id is not None
    assert "Import it on its own" in res.info
    assert '"target": "iteminfo.pabgb"' in res.info


@pytest.mark.parametrize("folder", ["ui/screen.html", "mod.json"])
def test_the_mod_beside_it_still_counts(importing, monkeypatch, folder):
    seen = []
    monkeypatch.setattr(I, "_import_folder_contents", lambda p, *_a, **_k: (
        seen.append(p.name), I.ModImportResult("x"))[1])
    good = doc("cooltime", target="skill.pabgb")
    assert importing({folder: good, "s.json": doc("cooltime")}).error is None
    assert seen == ["Pack"]


@pytest.mark.parametrize("name", ["Food ", "Food."])
def test_odd_names_and_read_only_files(importing, tmp_path, name):
    files = pack()
    files["Food_5s.json"]["modinfo"]["title"] = "broken \ud83d"
    folder = tmp_path / "Pack"
    assert importing(files).error is None
    for p in folder.iterdir():
        p.chmod(0o444)
    from cdumm.engine.snapshot_manager import SnapshotManager

    def again(how, src):
        return how(src, tmp_path, importing.db, SnapshotManager(importing.db),
                   tmp_path / "CDMods" / "deltas")
    try:
        assert again(I.import_from_folder, folder).error is None
        archive = tmp_path / f"{name}.zip"
        with zipfile.ZipFile(archive, "w") as z:
            for p in folder.iterdir():
                z.write(p, p.name)
        assert again(I.import_from_zip, archive).error is None
    finally:
        for p in folder.iterdir():
            p.chmod(0o666)


def test_one_file_on_its_own(tmp_path):
    from .test_format3_207_storeinfo_game import GAME
    if GAME is None:
        pytest.skip("set CDUMM_GAME_DIR to a game 2.07.0x install")
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    db = Database(tmp_path / "t.db")
    db.initialize()

    def run(name, *fields):
        p = tmp_path / name
        p.write_text(json.dumps(doc(*fields)), encoding="utf-8")
        assert not is_natt_format_3(p)
        assert I.detect_format(p) == "natt_format_3"
        return I.import_from_natt_format_3(
            p, GAME, db, SnapshotManager(db), tmp_path / "CDMods" / "deltas")
    try:
        res = run("made_up.json", *PARTS)
        assert res.error is None, res.error
        assert "all 3 intent(s) on iteminfo.pabgb ready to apply" in res.info
        assert "Only iteminfo.pabgb has all of its fields" in res.info
        assert tables(db)[0] == "iteminfo.pabgb"
        assert run("other.json", "cooltime").error.endswith(ADD_TARGET)
    finally:
        db.close()


def test_the_new_texts_are_in_every_language():
    folder = Path(I.__file__).parents[1] / "translations"
    for f in folder.glob("*.json"):
        texts = json.loads(f.read_text(encoding="utf-8"))
        assert texts["said.f3_no_table"], f.name
        assert "{n}" in texts["said.f3_no_table_many"], f.name
        assert "{file}" in texts["said.f3_table_found"], f.name
