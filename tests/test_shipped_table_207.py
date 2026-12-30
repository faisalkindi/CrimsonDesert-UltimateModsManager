"""A whole game 2.06+ table a mod ships, as Format 3 intents.

NPC Wardrobe Unlocked ships partprefabdyeslotinfo whole: the 1,703
records of game 2.07.03's table byte for byte, then 872 new ones. Since
game 2.06 CDUMM writes a table only through its Format 3 engine, so the
shipped pair was left out, and with it every dye slot of the mod's 945
items. ``shipped_table_207.translate`` turns such a pair into intents
against the installed game's table; the engine builds exactly the
shipped records from them.

The synthetic tests use game 2.06.1's pinned formationinfo
(``tests/fixtures/vanilla_b27031466``); the game tests need a 2.07.0x
install (CDUMM_GAME_DIR, read only; a macOS copy may be given as the
folder that holds ``packages``).
"""
from __future__ import annotations

import json
import os
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.shipped_table_207 import translate
from cdumm.engine.table_lazy_206 import open_lazy

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b27031466"
GAME = "game 2.06.1"


def _fx(name: str) -> bytes:
    return zlib.decompress((FX / f"{name}.zlib").read_bytes())


@pytest.fixture(scope="module")
def vanilla() -> tuple[bytes, bytes]:
    return _fx("formationinfo.pabgb"), _fx("formationinfo.pabgh")


def _table(vanilla) -> C.Table:
    lz, why = open_lazy("formationinfo", *vanilla)
    assert lz is not None, why
    return lz.table


def _ship(vanilla, edit) -> tuple[bytes, bytes]:
    """The fixture table with ``edit(table)`` done to it, as a mod would
    ship it whole."""
    t = _table(vanilla)
    edit(t)
    return C.encode_table(t)


def _its(intents: list[dict]) -> list:
    return _parse_intents_block(json.loads(json.dumps(intents)))


def _built(vanilla, shipped) -> E.TableResult:
    its = _its(shipped.intents)
    _val, res = E.dry_run(shipped.target, *vanilla, its, game=GAME)
    return res


def _records(body: bytes, header: bytes, t: C.Table) -> dict:
    f = C.frame_table(body, header, t.fields, t.frame.key_size)
    ks = t.frame.key_size + 4
    return {r.key: (r.name, body[r.span[0] + ks:r.span[0] + r.span[1]])
            for r in f.records}


def test_the_game_table_itself_needs_nothing(vanilla):
    s = translate("formationinfo", *vanilla, *vanilla, game=GAME)
    assert s.why is None and s.intents == [] and s.refused == []
    assert s.same == len(_table(vanilla).records) == 124


def test_appended_changed_and_removed_records_build_the_shipped_table(
        vanilla):
    t0 = _table(vanilla)
    keys = [r.key for r in t0.records]
    changed, gone, last = keys[3], keys[10], keys[-1]

    def edit(t):
        t.set_value(changed, "_absoluteOffset", 1)
        tr = t.tree(keys[5])
        C.list_remove(tr, "_memberDataList", 0)
        t.delete_record(gone)
        src = t.tree(keys[7]).encode()
        t.add_record(9_000_001, "Formation_Shipped_A", src)
        rec = t.add_record(9_000_002, "Formation_Shipped_B", src)
        C.set_value(rec.tree, "_absoluteOffset", 1)

    body, header = _ship(vanilla, edit)
    s = translate("formationinfo", *vanilla, body, header, game=GAME)
    assert s.why is None and s.refused == []
    assert (s.same, s.changed, s.added, s.removed) == (121, 2, 2, 1)
    ops = [i["op"] for i in s.intents]
    assert ops.count("delete_record") == 1 and ops.count("new_record") == 2
    # each added record is copied from the one before it in the shipped
    # body, so it lands where the mod put it
    news = [i for i in s.intents if i["op"] == "new_record"]
    assert [c["source_key"] for c in news] == [last, 9_000_001]
    assert s.identical
    res = _built(vanilla, s)
    assert (res.new_body, res.new_header) == (body, header)
    assert "121 record(s) the same as game 2.06.1's" in s.summary(GAME)


def test_a_table_the_game_updated_keeps_its_update(vanilla, monkeypatch):
    """When an older build CDUMM pins holds other bytes for the table, a
    shipped table may have been made on it: a record it holds differently
    or leaves out may be the game's update, so neither is written; a
    record the mod adds still is."""
    import dataclasses

    from cdumm.engine import format3_206 as F
    real = F.load_policies()
    this = F.policy_for("formationinfo", *vanilla)
    assert this is not None
    pin = this.tables["formationinfo"]
    older = dataclasses.replace(this, game="2.05.9", tables={
        **this.tables, "formationinfo": dataclasses.replace(
            pin, pabgb_sha256="0" * 64)})
    monkeypatch.setattr(F, "load_policies", lambda: [*real, older])
    t0 = _table(vanilla)
    keys = [r.key for r in t0.records]
    changed, gone = keys[3], keys[10]

    def edit(t):
        t.set_value(changed, "_absoluteOffset", 1)
        t.delete_record(gone)
        t.add_record(9_000_001, "Formation_Shipped_A",
                     t.tree(keys[7]).encode())

    body, header = _ship(vanilla, edit)
    s = translate("formationinfo", *vanilla, body, header, game=GAME)
    assert (s.changed, s.added, s.removed) == (0, 1, 0)
    assert len(s.refused) == 2, s.refused
    assert all("between builds (2.05.9 hold" in w for w in s.refused)
    assert any(f"record {changed} " in w and "would undo" in w
               for w in s.refused), s.refused
    assert any(f"record {gone} " in w and "isn't deleted" in w
               for w in s.refused), s.refused
    assert [i["op"] for i in s.intents] == ["new_record"]


def test_a_record_added_after_a_refused_changed_one_is_still_written(
        vanilla, monkeypatch):
    """An added record is copied from the shipped record before it: when
    that one is a game record the drift rule refuses, the copy is still
    of the game's bytes (the engine copies before it sets), so the add
    doesn't depend on the refused change and is written."""
    import dataclasses

    from cdumm.engine import format3_206 as F
    real = F.load_policies()
    this = F.policy_for("formationinfo", *vanilla)
    pin = this.tables["formationinfo"]
    older = dataclasses.replace(this, game="2.05.9", tables={
        **this.tables, "formationinfo": dataclasses.replace(
            pin, pabgb_sha256="0" * 64)})
    monkeypatch.setattr(F, "load_policies", lambda: [*real, older])
    keys = [r.key for r in _table(vanilla).records]

    def edit(t):
        t.set_value(keys[-1], "_absoluteOffset", 1)
        t.add_record(9_000_001, "Formation_Shipped_A",
                     t.tree(keys[7]).encode())
        t.add_record(9_000_002, "Formation_Shipped_B",
                     t.tree(keys[8]).encode())

    body, header = _ship(vanilla, edit)
    s = translate("formationinfo", *vanilla, body, header, game=GAME)
    assert (s.changed, s.added, s.removed) == (0, 2, 0), s.refused
    assert len(s.refused) == 1 and f"record {keys[-1]} " in s.refused[0]
    want = _table(vanilla)
    edit(want)
    val, res = E.dry_run("formationinfo.pabgb", *vanilla, _its(s.intents),
                         game=GAME)
    assert not val.skipped, val.skipped
    got = C.frame_table(res.new_body, res.new_header, want.fields,
                        want.frame.key_size)
    for k in (9_000_001, 9_000_002):
        assert got.tree(k).encode() == want.tree(k).encode()
    assert got.tree(keys[-1]).encode() == \
        _table(vanilla).tree(keys[-1]).encode()


def test_a_renamed_record_is_refused_and_the_rest_still_written(vanilla):
    t0 = _table(vanilla)
    k = t0.records[2].key

    def edit(t):
        t.record(k).name = b"Formation_Renamed"
        t.add_record(9_000_003, "Formation_New", t.tree(k).encode())

    body, header = _ship(vanilla, edit)
    s = translate("formationinfo", *vanilla, body, header, game=GAME)
    assert len(s.refused) == 1 and f"record {k} " in s.refused[0]
    assert "can't rename a record" in s.refused[0]
    assert s.added == 1 and s.changed == 0
    got = _records(_built(vanilla, s).new_body,
                   _built(vanilla, s).new_header, t0)
    assert got[9_000_003][0] == b"Formation_New"
    assert got[k][0] == t0.record(k).name


def test_a_table_made_for_another_build_is_refused(vanilla):
    body, header = vanilla
    # one byte short: the last record no longer reads with the layout
    s = translate("formationinfo", *vanilla, body[:-1], header, game=GAME)
    assert s.intents == [] and s.why
    assert "another game build" in s.why or "doesn't read" in s.why


def test_a_table_the_game_policy_doesnt_list_is_refused(vanilla):
    s = translate("notatable", *vanilla, *vanilla, game=GAME)
    assert s.intents == [] and "can't be written" in s.why


# ── the import of an archive: one Format 3 file and the files beside it ──


def _game_with(tmp_path, monkeypatch, vanilla, prefab: bytes):
    import tests.test_inplace_byte_patch_guard as guard
    from tests.test_inplace_byte_patch_guard import _extra, make_game
    extra = dict(_extra())
    extra.update({
        "ft": ("formationinfo", ".staticinfobody", 1, 0x02, vanilla[0]),
        "fth": ("formationinfo", ".staticinfoheader", 0, 0x00, vanilla[1]),
        "pf": ("thing", ".prefab", 0, 0x00, prefab),
    })
    monkeypatch.setattr(guard, "_extra", lambda: extra)
    return make_game(tmp_path, monkeypatch)


def test_the_import_writes_the_shipped_table_and_installs_the_loose_file(
        tmp_path, monkeypatch, vanilla):
    from cdumm.engine.delta_engine import load_entry_delta
    from cdumm.engine.import_handler import _import_lone_format3
    from cdumm.engine.snapshot_manager import SnapshotManager
    game = _game_with(tmp_path, monkeypatch, vanilla, b"vanilla prefab")
    t0 = _table(vanilla)
    first = t0.records[0]

    def edit(t):
        t.add_record(9_000_010, "Formation_From_Mod",
                     t.tree(t0.records[4].key).encode())

    body, header = _ship(vanilla, edit)
    mod = tmp_path / "drop" / "Mod"
    (mod / "gamedata" / "binarystaticinfo__" / "bin").mkdir(parents=True)
    (mod / "gamedata" / "binarystaticinfo__" / "bin"
     / "formationinfo.staticinfobody").write_bytes(body)
    (mod / "gamedata" / "binarystaticinfo__" / "bin"
     / "formationinfo.staticinfoheader").write_bytes(header)
    (mod / "gamedata" / "thing.prefab").write_bytes(b"modded prefab!")
    (mod / "gamedata" / "nothere.prefab").write_bytes(b"x")
    f3 = mod / "Mod.field.json"
    f3.write_text(json.dumps({
        "format": 3, "modinfo": {"title": "Shipped Table Mod"},
        "target": "formationinfo.pabgb",
        "intents": [{"entry": first.name.decode(), "key": first.key,
                     "field": "_absoluteOffset", "op": "set", "new": 1}]}),
        encoding="utf-8")
    db = game.db()
    try:
        res = _import_lone_format3(tmp_path / "drop", f3, game.dir, db,
                                   SnapshotManager(db), game.cdmods / "deltas")
        assert res.error is None, res.error
        rows = db.connection.execute(
            "SELECT entry_path, delta_path FROM mod_deltas WHERE mod_id=?",
            (res.mod_id,)).fetchall()
        src = db.connection.execute(
            "SELECT json_source FROM mods WHERE id=?",
            (res.mod_id,)).fetchone()[0]
    finally:
        db.close()
    # the stored Format 3 file holds the mod's intent and the table's
    doc = json.loads(Path(src).read_text(encoding="utf-8"))
    files = [t["file"] for t in doc["targets"]]
    assert files == ["formationinfo.pabgb", "formationinfo.pabgb"]
    shipped = doc["targets"][1]
    assert shipped["cdumm_shipped_table"].endswith(
        "formationinfo.staticinfobody")
    assert [i["op"] for i in shipped["intents"]] == ["new_record"]
    # the loose file is a file of the mod, with the shipped bytes
    entr = [(e, d) for e, d in rows if d]
    assert [e for e, _d in entr] == ["gamedata/thing.prefab"]
    assert load_entry_delta(Path(entr[0][1]))[0] == b"modded prefab!"
    # the report says what was written and what wasn't, first
    assert "1 added, written as 1 Format 3 intent(s)" in res.info
    assert "byte for byte the shipped one" in res.info
    assert "Installed with it: 1 game file(s)" in res.info
    assert "nothere.prefab (the game's archives hold no file of that " \
           "path" in res.info
    assert res.info.index("nothere") < res.info.index("Format 3 mod imported")


def test_a_string_table_the_game_cant_read_stays_out_with_the_reason(
        tmp_path, monkeypatch, vanilla):
    """A loose .paloc beside the Format 3 file gets the same check as one
    beside any other JSON mod: one the game can't read isn't installed,
    and the other files still are."""
    import tests.test_inplace_byte_patch_guard as guard
    from cdumm.engine.import_handler import _import_lone_format3
    from cdumm.engine.snapshot_manager import SnapshotManager
    extra = dict(guard._extra())
    extra.update({
        "ft": ("formationinfo", ".staticinfobody", 1, 0x02, vanilla[0]),
        "fth": ("formationinfo", ".staticinfoheader", 0, 0x00, vanilla[1]),
        "pf": ("thing", ".prefab", 0, 0x00, b"vanilla prefab"),
        "pl": ("item", ".paloc", 0, 0x00, b"vanilla strings"),
    })
    monkeypatch.setattr(guard, "_extra", lambda: extra)
    game = guard.make_game(tmp_path, monkeypatch)
    first = _table(vanilla).records[0]
    mod = tmp_path / "drop"
    (mod / "gamedata").mkdir(parents=True)
    (mod / "gamedata" / "thing.prefab").write_bytes(b"modded prefab!")
    (mod / "gamedata" / "item.paloc").write_bytes(b"not a paloc at all")
    f3 = mod / "Mod.field.json"
    f3.write_text(json.dumps({
        "format": 3, "target": "formationinfo.pabgb",
        "intents": [{"key": first.key, "field": "_absoluteOffset",
                     "op": "set", "new": 1}]}), encoding="utf-8")
    db = game.db()
    try:
        res = _import_lone_format3(mod, f3, game.dir, db,
                                   SnapshotManager(db), game.cdmods / "deltas")
        rows = db.connection.execute(
            "SELECT entry_path FROM mod_deltas WHERE mod_id=? AND "
            "delta_path IS NOT NULL AND delta_path != ''",
            (res.mod_id,)).fetchall()
    finally:
        db.close()
    assert res.error is None, res.error
    assert [r[0] for r in rows] == ["gamedata/thing.prefab"]
    assert "Installed with it: 1 game file(s)" in res.info
    assert "gamedata/item.paloc (not a string table this game can read" \
        in res.info


def test_a_shipped_table_the_game_doesnt_read_stays_out_with_the_reason(
        tmp_path, monkeypatch, vanilla):
    from cdumm.engine.import_handler import _import_lone_format3
    from cdumm.engine.snapshot_manager import SnapshotManager
    game = _game_with(tmp_path, monkeypatch, vanilla, b"vanilla prefab")
    first = _table(vanilla).records[0]
    mod = tmp_path / "drop"
    (mod / "gamedata").mkdir(parents=True)
    (mod / "gamedata" / "formationinfo.staticinfobody").write_bytes(
        vanilla[0][:-1])
    (mod / "gamedata" / "formationinfo.staticinfoheader").write_bytes(
        vanilla[1])
    f3 = mod / "Mod.field.json"
    f3.write_text(json.dumps({
        "format": 3, "target": "formationinfo.pabgb",
        "intents": [{"key": first.key, "field": "_absoluteOffset",
                     "op": "set", "new": 1}]}), encoding="utf-8")
    db = game.db()
    try:
        res = _import_lone_format3(mod, f3, game.dir, db,
                                   SnapshotManager(db), game.cdmods / "deltas")
    finally:
        db.close()
    assert res.error is None, res.error
    assert "2 game file(s) next to its Format 3 file, and they were not " \
           "installed" in res.info
    assert "probably made for another game build" in res.info


def test_the_mod_still_imports_when_its_tables_intents_dont(
        tmp_path, monkeypatch, vanilla):
    """Should the Format 3 file with the tables' intents fail to import,
    the mod's own file is imported and the tables named, with why."""
    from cdumm.engine import shipped_table_207 as S
    from cdumm.engine.import_handler import _import_lone_format3
    from cdumm.engine.snapshot_manager import SnapshotManager
    game = _game_with(tmp_path, monkeypatch, vanilla, b"vanilla prefab")
    t0 = _table(vanilla)
    first = t0.records[0]
    body, header = _ship(vanilla, lambda t: t.add_record(
        9_000_020, "Formation_X", t.tree(first.key).encode()))
    monkeypatch.setattr(S, "as_target", lambda s, rel: {
        "file": s.target, "intents": [{"op": "new_record"}]})
    mod = tmp_path / "drop"
    (mod / "gamedata").mkdir(parents=True)
    (mod / "gamedata" / "formationinfo.staticinfobody").write_bytes(body)
    (mod / "gamedata" / "formationinfo.staticinfoheader").write_bytes(header)
    f3 = mod / "Mod.field.json"
    f3.write_text(json.dumps({
        "format": 3, "target": "formationinfo.pabgb",
        "intents": [{"key": first.key, "field": "_absoluteOffset",
                     "op": "set", "new": 1}]}), encoding="utf-8")
    db = game.db()
    try:
        res = _import_lone_format3(mod, f3, game.dir, db,
                                   SnapshotManager(db), game.cdmods / "deltas")
    finally:
        db.close()
    assert res.error is None and res.mod_id
    assert "were not installed" in res.info
    assert "new_record needs an integer 'new_key'" in res.info
    assert "written as" not in res.info


# ── a game 2.07.0x install (CDUMM_GAME_DIR) ──────────────────────────────


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        try:
            paver = (root / "meta" / "0.paver").read_bytes()
        except OSError:
            continue
        return root if paver[:4] == b"\x02\x00\x07\x00" else None
    return None


GAME207 = _game_root()
needs_207 = pytest.mark.skipif(
    GAME207 is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def _dye_table(rows):
    """The game's partprefabdyeslotinfo, and the same with a record per
    (mesh file, name) of ``rows`` under the key of its mesh, as a mod ships
    it. Returns (game body, game header, body, header)."""
    from cdumm.archive.hashlittle import hashlittle
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        _find_pamt_entry,
    )
    p = "gamedata/binarystaticinfo__/bin/partprefabdyeslotinfo.staticinfobody"
    vb = _extract_from_paz(_find_pamt_entry(p, GAME207))
    vh = _extract_from_paz(_find_pamt_entry(header_path_for(p), GAME207))
    lz, why = open_lazy("partprefabdyeslotinfo", vb, vh)
    assert lz is not None, why
    t = lz.table
    src = t.records[0].key
    for mesh, name in rows:
        rec = t.add_record(hashlittle(mesh.encode(), 0xC5EDE), name,
                           t.tree(src).encode())
        C.set_value(rec.tree, "_meshFileName", mesh.encode())
    return (vb, vh, *C.encode_table(t))


def _dye_built(vb, vh, intents):
    """``intents`` put on the game's dye table: {key: name} of the records
    added, and the notes."""
    its = _parse_intents_block(json.loads(json.dumps(intents)),
                               target="partprefabdyeslotinfo.pabgb")
    res = E.build_table_207(
        "partprefabdyeslotinfo.pabgb", vb, vh,
        [E.BatchIntent(1, "m", i, it) for i, it in enumerate(its)],
        game="game 2.07.03")
    assert not res.refused, res.refused
    lz, why = open_lazy("partprefabdyeslotinfo", vb, vh)
    assert lz is not None, why
    t = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                      lz.table.frame.key_size)
    return {k: t.record(k).name for k in res.added}, res.notes


@needs_207
def test_a_shipped_dye_record_with_another_name_gets_its_mesh_files():
    """The key is the one of its mesh, so the game finds the record: it is
    added, under the name the game's own records would have."""
    from cdumm.archive.hashlittle import hashlittle
    mesh = "character/model/test/my_test_a.pac"
    good = _dye_table([(mesh, "my_test_a")])
    vb, vh, body, header = _dye_table([(mesh, "zz")])
    s = translate("partprefabdyeslotinfo", vb, vh, body, header,
                  game="game 2.07.03")
    assert (s.why, s.refused) == (None, [])
    assert (s.same, s.added, s.renamed, s.identical) == (1703, 1, 1, False)
    assert "1 of the added records get the name of their mesh file" \
        in s.summary("game 2.07.03")
    added, notes = _dye_built(vb, vh, s.intents)
    assert added == {hashlittle(mesh.encode(), 0xC5EDE): b"my_test_a"}
    assert any("give another name" in n and "my_test_a" in n for n in notes)
    # the same table as when the mod ships it under the right name
    s2 = translate("partprefabdyeslotinfo", *good, game="game 2.07.03")
    assert s2.identical and not s2.renamed


@needs_207
def test_shipped_dye_records_of_one_file_name_keep_their_own_names():
    """Two folders hold a mesh file of one name. No two records share a
    name, so the record that can't have it keeps the shipped one."""
    a, b = (f"character/model/{d}/my_test_a.pac" for d in ("test", "other"))
    vb, vh, body, header = _dye_table([(a, "my_test_a"), (b, "zz")])
    s = translate("partprefabdyeslotinfo", vb, vh, body, header,
                  game="game 2.07.03")
    assert not s.refused and s.identical and not s.renamed, s.refused
    added, notes = _dye_built(vb, vh, s.intents)
    assert sorted(added.values()) == [b"my_test_a", b"zz"] and not notes
    # whichever comes first
    vb, vh, body, header = _dye_table([(b, "zz"), (a, "my_test_a")])
    s = translate("partprefabdyeslotinfo", vb, vh, body, header,
                  game="game 2.07.03")
    assert not s.refused and s.identical and not s.renamed, s.refused


@needs_207
@pytest.mark.parametrize("wrong", [0, 2])
def test_npc_wardrobe_shape_on_partprefabdyeslotinfo(wrong):
    """The shape NPC Wardrobe Unlocked ships: every record of the game's
    partprefabdyeslotinfo, then new records for other meshes. On 2.07.03
    the table is listed (1,703 records, 3 fields) and the 872 records
    that mod adds build back byte for byte; here 40 new records are made
    from the game's own (a mesh path and sub-mesh names of their own).
    One whose key isn't its mesh's is left out: the game finds none
    such."""
    from cdumm.archive.hashlittle import hashlittle
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        _find_pamt_entry,
    )
    p = "gamedata/binarystaticinfo__/bin/partprefabdyeslotinfo.staticinfobody"
    vb = _extract_from_paz(_find_pamt_entry(p, GAME207))
    vh = _extract_from_paz(_find_pamt_entry(header_path_for(p), GAME207))
    lz, why = open_lazy("partprefabdyeslotinfo", vb, vh)
    assert lz is not None, why
    t = lz.table
    assert len(t.records) == 1703
    assert [n for n, _d in t.fields] == [
        "_isBlocked", "_subMeshList", "_meshFileName"]
    srcs = [r.key for r in t.records[::42]][:40]
    for i, k in enumerate(srcs):
        name = f"cd_test_mesh_{i:04d}"
        mesh = f"character/model/test/{name}.pac".encode()
        rec = t.add_record(hashlittle(mesh, 0xC5EDE) if i < 40 - wrong
                           else 4_000_000_000 + i, name, t.tree(k).encode())
        C.set_value(rec.tree, "_meshFileName", mesh)
        for sub in rec.tree.child("_subMeshList").children:
            C.set_node(sub.children[0], name.encode())
    body, header = C.encode_table(t)
    s = translate("partprefabdyeslotinfo", vb, vh, body, header,
                  game="game 2.07.03")
    assert s.why is None and len(s.refused) == wrong
    assert all("isn't the one of its mesh file" in r for r in s.refused)
    assert (s.same, s.added, s.changed, s.removed) == (
        1703, 40 - wrong, 0, 0)
    assert s.identical is not bool(wrong)
