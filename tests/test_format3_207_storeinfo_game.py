"""Format 3 on game 2.07's storeinfo, through the record codec.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
storeinfo, its dlc_01 copy and iteminfo's .pabgh are pulled out of it.

Every shape a store mod in the wild uses (DMM's array_append with the
row under ``value`` or ``new``, list_append/extend/union/insert/remove/
set/merge, a whole stock list set, a row member set, an item swap, a
count set) goes through ``build_table_207``; after each, every store the
batch touched must keep the layout every vanilla store has (the counts
equal the flags, m5 is the row's position, buy rows before sell rows)
and ``verify_rebuild`` must pass on the new bytes.
"""
from __future__ import annotations

import copy
import os
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_hooks_207 as H
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy, open_lazy_dlc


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


GAME = _game_root()
pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

STORE = 3101          # Store_Her_General: 40 buy rows, no sell rows
NAME = "Store_Her_General"
NEW_ITEM = 1003828    # an item 3101 doesn't sell


def _row(item: int = NEW_ITEM, *, buy: int = 1, sell: int = 0,
         raw_c: int = 5, raw_e: int = 7, store: int = STORE) -> dict:
    """A stock row the way DMM exports one."""
    return {
        "lookup_a": store, "raw_a": 1000000, "raw_b": 1000000,
        "raw_c": raw_c, "low_price_threshold_count_116": 4294967295,
        "raw_d": 40, "raw_e": raw_e, "order_index_113": 4294967295,
        "flag_a": 0, "flag_b": sell, "flag_c": buy, "is_restore_item": 0,
        "value": {"raw_q": item, "disc": 0, "lookup_a": None,
                  "lookup_b": None, "lookup_c": None, "raw_a": 0,
                  "raw_b": 0, "raw_d": 0, "raw_e": 1, "raw_f": 0,
                  "raw_g": 65535,
                  "payload": {"type": "Disc0", "body": item}},
        "lookup_b": 0, "lookup_c": 0, "sub_data": None,
        "max_refill_condition_201": 0, "effect_list": []}


@pytest.fixture(scope="module")
def tables() -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    out = {}
    for pamt, want in ((GAME / "0008" / "0.pamt",
                        ("storeinfo", "iteminfo", "dropsetinfo")),
                       (GAME / "dlc" / "dlc_01" / "0008" / "0.pamt",
                        ("storeinfo.dlc_01",))):
        if not pamt.exists():
            continue
        got: dict[str, dict] = {}
        for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                            full_paths=True):
            fn = e.path.rsplit("/", 1)[-1].lower()
            for ext, k in ((".staticinfobody", "b"),
                           (".staticinfoheader", "h")):
                if fn.endswith(ext) and fn[:-len(ext)] in want:
                    got.setdefault(fn[:-len(ext)], {})[k] = e
        for stem, d in got.items():
            out[stem] = (_extract_from_paz(d["b"]) if "b" in d else b"",
                         _extract_from_paz(d["h"]) if "h" in d else b"")
    return out


@pytest.fixture(scope="module")
def item_keys(tables) -> set[int]:
    from cdumm.semantic.table_frame import parse_header_206
    body, header = tables["iteminfo"]
    fr = parse_header_206(header, body, 4)
    assert fr is not None
    return {e.key for e in fr.entries}


def _batch(*mods: list[dict]) -> list[E.BatchIntent]:
    out = []
    for m, raw in enumerate(mods, start=1):
        for i, it in enumerate(_parse_intents_block(copy.deepcopy(raw))):
            out.append(E.BatchIntent(m, f"mod{m}", i, it))
    return out


def _build(tables, item_keys, *mods, **kw) -> E.TableResult:
    body, header = tables["storeinfo"]
    return E.build_table_207("storeinfo.pabgb", body, header, _batch(*mods),
                             game="game 2.07.03",
                             item_keys=lambda: item_keys, **kw)


def _rows(tables, res: E.TableResult, key: int = STORE) -> list[C.Node]:
    body, header = tables["storeinfo"]
    lz, _ = open_lazy("storeinfo", body, header)
    t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                       lz.table.frame.key_size, table="storeinfo")
    names = [n for n, _d in lz.table.fields]
    tree = t2.tree(key)
    rows = list(tree.children[names.index("_stockDataList")].children)
    why = H.store_invariants(
        key, rows, int(tree.children[names.index("_sellableStockCount")]
                       .value),
        int(tree.children[names.index("_buyableStockCount")].value))
    assert why is None, why
    return rows


def _it(op: str, field: str = "stock_data_list", **kw) -> dict:
    d = {"entry": NAME, "key": STORE, "op": op, "field": field}
    d.update(kw)
    return d


@pytest.mark.parametrize("raw", [
    _it("array_append", value=_row()),
    _it("array_append", new=_row()),
    _it("list_append", new=_row()),
    _it("list_extend", new=[_row()]),
    _it("list_union", new=[_row()]),
    _it("list_merge", new=[_row()], merge_key="value.payload.body"),
    _it("array_append", field="_stockDataList", value=_row()),
    {"match": {"string_key": NAME}, "op": "array_append",
     "field": "stock_data_list", "value": _row()},
    {"entry": NAME, "op": "array_append", "field": "stock_data_list",
     "value": _row()},
    {"entry": "StoreInfo", "key": STORE, "op": "array_append",
     "field": "stock_data_list", "value": _row()},
])
def test_adding_a_row(tables, item_keys, raw):
    res = _build(tables, item_keys, [raw])
    assert not res.refused, res.refused
    assert res.shape == "rebuild"
    assert res.body_delta == 118          # one minimal case-0 row
    rows = _rows(tables, res)
    assert len(rows) == 41
    assert [H._item(r) for r in rows].count(NEW_ITEM) == 1
    new = next(r for r in rows if H._item(r) == NEW_ITEM)
    assert int(new.child("m3").value) == 5
    assert int(new.child("m6").value) == 7      # the mod's raw_e is free
    assert len(res.changes) == 1 and res.header_change is not None
    assert res.changes[0][E.F3_206_REBUILD_TAG]


def test_two_mods_adding_the_same_row_stack(tables, item_keys):
    res = _build(tables, item_keys, [_it("array_append", value=_row())],
                 [_it("array_append", value=_row(raw_c=9))])
    assert not res.refused
    assert len(_rows(tables, res)) == 41
    assert any("wasn't added twice" in n for n in res.notes)


def test_two_mods_adding_rows_and_a_sell_row(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("array_append", value=_row())],
                 [_it("array_append", value=_row(1003829))],
                 [_it("array_append", value=_row(1003830, buy=0, sell=1))])
    assert not res.refused, res.refused
    rows = _rows(tables, res)
    assert len(rows) == 43
    assert H._runs(rows) == "BS"
    assert H._item(rows[-1]) == 1003830


def test_an_item_iteminfo_doesnt_know_is_refused(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("array_append", value=_row(999999999))])
    assert res.shape == "none"
    assert "isn't an item" in res.refused[0][1]


def test_a_condition_key_from_before_206_is_refused(tables, item_keys):
    row = _row()
    row["value"]["lookup_a"] = 4294967057 - 5
    res = _build(tables, item_keys, [_it("array_append", value=row)])
    assert res.shape == "none"
    assert "condition" in res.refused[0][1]


def test_indices_are_per_mod(tables, item_keys):
    """Mod 1 adds a row; mod 2's [3] is still vanilla row 3."""
    body, header = tables["storeinfo"]
    lz, _ = open_lazy("storeinfo", body, header)
    vanilla3 = H._item(lz.tree(STORE).children[
        lz.field_names().index("_stockDataList")].children[3])
    res = _build(tables, item_keys,
                 [_it("list_insert", new=_row(), index=0)],
                 [_it("set", field="stock_data_list[3].raw_c", new=77)])
    assert not res.refused, res.refused
    rows = _rows(tables, res)
    hit = [r for r in rows if int(r.child("m3").value) == 77]
    assert [H._item(r) for r in hit] == [vanilla3]


def test_list_remove_and_list_set(tables, item_keys):
    rows0 = _rows(tables, _build(tables, item_keys,
                                 [_it("set", field="reset_day", new=1)]))
    gone, kept = H._item(rows0[5]), H._item(rows0[6])
    res = _build(tables, item_keys,
                 [_it("list_remove", where={"value.payload.body": gone})],
                 [_it("list_set", where={"item_key": kept},
                      new={"raw_c": 3})])
    assert not res.refused, res.refused
    rows = _rows(tables, res)
    assert gone not in [H._item(r) for r in rows]
    assert next(int(r.child("m3").value) for r in rows
                if H._item(r) == kept) == 3


def test_whole_list_set_keeps_matched_rows(tables, item_keys):
    rows0 = _rows(tables, _build(tables, item_keys,
                                 [_it("set", field="reset_day", new=1)]))
    items = [H._item(r) for r in rows0]
    rows = [_row(i, raw_c=2) for i in [*items[1:], NEW_ITEM]]
    res = _build(tables, item_keys, [_it("set", new=rows)])
    assert not res.refused, res.refused
    got = _rows(tables, res)
    assert [H._item(r) for r in got] == items[1:] + [NEW_ITEM]
    assert all(int(r.child("m3").value) == 2 for r in got)
    # kept rows keep their save slots
    slots0 = {H._item(r): int(r.child("m6").value) for r in rows0}
    assert all(int(r.child("m6").value) == slots0[H._item(r)]
               for r in got[:-1])


def test_member_sets_and_item_swap_stay_same_size(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("set", field="stock_data_list[0].raw_c", new=9)],
                 [_it("set", field="stock_data_list[1].value.raw_q",
                      new=NEW_ITEM)])
    assert not res.refused, res.refused
    assert res.shape == "same_size"
    rows = _rows(tables, res)
    assert int(rows[0].child("m3").value) == 9
    assert H._item(rows[1]) == NEW_ITEM
    assert int(C.get(rows[1], "m12.v.value.v.m0").value) == NEW_ITEM


def test_counts_and_row_numbers_are_computed(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("set", field="buyable_stock_count", new=99)],
                 [_it("set", field="stock_data_list[3].raw_d", new=4)])
    assert not res.refused
    assert res.shape == "none"
    assert len(res.notes) == 2


def test_a_save_slot_isnt_changed(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("set", field="stock_data_list[3].raw_e", new=4)])
    assert res.shape == "none"
    assert "save slot" in res.refused[0][1]


def test_a_refused_intent_leaves_nothing_behind(tables, item_keys):
    """The row's first members are set before a later one fails."""
    res = _build(tables, item_keys,
                 [_it("list_set", index=0,
                      new={"raw_c": 4, "raw_a": 5, "raw_zz": 1})])
    assert res.shape == "none" and len(res.refused) == 1


def test_names_that_dont_exist_are_refused_with_the_known_ones(
        tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("set", field="stok_data_list[0].raw_c", new=1)],
                 [_it("set", field="stock_data_list[0].raw_zz", new=1)],
                 [_it("set", field="stock_data_list[99].raw_c", new=1)])
    whys = [w for _b, w in res.refused]
    assert len(whys) == 3
    assert "_stockDataList" in whys[0]
    assert "raw_c" in whys[1]
    assert "40 element" in whys[2]


def test_verify_rebuild_catches_a_stray_change(tables, item_keys):
    res = _build(tables, item_keys, [_it("array_append", value=_row())])
    body, header = tables["storeinfo"]
    lz, _ = open_lazy("storeinfo", body, header)
    assert E.verify_rebuild(lz.pinned, body, header, res.new_body,
                            res.new_header, res.touched,
                            record_ops=False) is None
    # a byte of a record no intent touched
    other = next(e for e in lz.pinned.frame.entries if e.key != STORE)
    ks = lz.pinned.frame.key_size
    nb = bytearray(res.new_body)
    from cdumm.semantic.table_frame import parse_header_206
    ne = parse_header_206(res.new_header, bytes(nb), ks).by_key()[other.key]
    nb[ne.offset + ne.size - 1] ^= 1
    why = E.verify_rebuild(lz.pinned, body, header, bytes(nb),
                           res.new_header, res.touched, record_ops=False)
    assert why and str(other.key) in why


def test_dlc_copy_takes_the_same_rows(tables, item_keys):
    if "storeinfo.dlc_01" not in tables:
        pytest.skip("no dlc_01 storeinfo in this install")
    body, header = tables["storeinfo"]
    dbody, dheader = tables["storeinfo.dlc_01"]
    lz, why = open_lazy_dlc("storeinfo", "dlc_01", dbody, dheader, body,
                            header)
    if lz is None:
        pytest.skip(f"the DLC copy doesn't open: {why}")
    base, _ = open_lazy("storeinfo", body, header)
    idx = base.field_names().index("_stockDataList")
    # a store both copies hold, with buy rows only
    key = next(r.key for r in lz.table.records if base.table.has(r.key)
               and H._runs(list(base.tree(r.key).children[idx].children))
               == "B" and NEW_ITEM not in
               [H._item(x) for x in base.tree(r.key).children[idx].children])
    name = base.entry_name(key)
    res = E.build_table_207(
        "storeinfo.pabgb", body, header, _batch(
            [{"entry": name, "key": key, "op": "array_append",
              "field": "stock_data_list", "value": _row(store=key)}],
            [{"entry": name, "key": key, "op": "set",
              "field": "stock_data_list[0].raw_c", "new": 9}]),
        game="game 2.07.03", item_keys=lambda: item_keys)
    assert not res.refused, res.refused
    ops = {c["record_key"]: c[E.OPS_KEY] for c in res.changes}
    nb, nh, touched, _notes, refusals = E.replay_on(lz, ops,
                                                    "game 2.07.03")
    assert not refusals, refusals
    assert touched == {key}
    t2 = C.frame_table(nb, nh, lz.table.fields, lz.table.frame.key_size)
    rows = t2.tree(key).children[idx].children
    assert NEW_ITEM in [H._item(r) for r in rows]
    assert int(rows[0].child("m3").value) == 9
    why = H.store_invariants(
        key, list(rows),
        int(t2.tree(key).children[base.field_names().index(
            "_sellableStockCount")].value),
        int(t2.tree(key).children[base.field_names().index(
            "_buyableStockCount")].value))
    assert why is None, why


def test_two_mods_through_the_apply_expansion(tables, item_keys, tmp_path):
    """Two mods on storeinfo through expand_format3_into_aggregated: one
    rebuild of the table (not two that undo each other), the .pabgh to
    its own file, and the byte patcher gives exactly the built bytes."""
    import json

    from cdumm.engine.format3_apply import expand_format3_into_aggregated
    from cdumm.engine.json_patch_handler import _apply_byte_patches
    from cdumm.storage.database import Database
    body, header = tables["storeinfo"]
    mods = [[_it("array_append", value=_row())],
            [_it("set", field="stock_data_list[0].raw_c", new=9),
             _it("set", field="stock_data_list[0].raw_zz", new=1)]]
    db = Database(tmp_path / "t.db")
    db.initialize()
    for n, intents in enumerate(mods, start=1):
        src = tmp_path / f"m{n}.json"
        src.write_text(json.dumps({
            "modinfo": {"title": f"M{n}", "version": "1", "author": "t",
                        "description": "t"},
            "format": 3, "target": "storeinfo.pabgb",
            "intents": intents}), encoding="utf-8")
        db.connection.execute(
            "INSERT INTO mods (id, name, mod_type, enabled, priority, "
            "json_source) VALUES (?, ?, 'paz', 1, ?, ?)",
            (n, f"M{n}", 10 - n, str(src)))
    db.connection.commit()
    agg: dict = {}
    warnings: list[str] = []
    refused: list[dict] = []

    def extractor(t):
        return tables.get(t.rsplit(".", 1)[0])

    try:
        expand_format3_into_aggregated(agg, {}, db, extractor,
                                       warnings_out=warnings,
                                       refused_206_out=refused)
    finally:
        db.close()
    assert sorted(agg) == ["storeinfo.pabgb", "storeinfo.pabgh"]
    assert len(agg["storeinfo.pabgb"]) == 1
    (c,) = agg["storeinfo.pabgb"]
    assert c[E.F3_206_REBUILD_TAG] and c["_source_mod_ids"] == [1, 2]
    assert len(refused) == 1 and refused[0]["mod_name"] == "M2"
    assert refused[0]["written"] == 1 and refused[0]["intents"] == 2
    assert "raw_zz" in refused[0]["reasons"][0]
    assert any("refused on game 2.07" in w for w in warnings)
    buf = bytearray(body)
    applied, mismatched, _ = _apply_byte_patches(
        buf, agg["storeinfo.pabgb"], vanilla_data=body)
    assert (applied, mismatched) == (1, 0)
    hbuf = bytearray(header)
    _apply_byte_patches(hbuf, agg["storeinfo.pabgh"], vanilla_data=header)
    res = _build(tables, item_keys, *mods)
    assert bytes(buf) == res.new_body and bytes(hbuf) == res.new_header
    rows = _rows(tables, res)
    assert len(rows) == 41 and int(rows[0].child("m3").value) == 9


def _vfs(stem: str, ext: str, dlc: str = "") -> str:
    from cdumm.archive.paz_parse import parse_pamt
    pamt = (GAME / "dlc" / dlc / "0008" / "0.pamt") if dlc else \
        (GAME / "0008" / "0.pamt")
    want = f"{stem}.{dlc}{ext}" if dlc else f"{stem}{ext}"
    for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                        full_paths=True):
        if e.path.rsplit("/", 1)[-1].lower() == want:
            return e.path
    raise AssertionError(f"{want} not in {pamt}")


def _runtime_case(tables, item_keys, mods):
    from cdumm.engine import runtime_apply as RA
    res = _build(tables, item_keys, *mods)
    body_vfs = _vfs("storeinfo", ".staticinfobody")
    hdr_vfs = _vfs("storeinfo", ".staticinfoheader")
    patches = [{"game_file": body_vfs, "changes": res.changes}]
    if res.header_change:
        patches.append({"game_file": hdr_vfs,
                        "changes": [res.header_change]})
    ops = RA.f3_206_ops(patches)
    planned = [RA.PlannedRuntimeEntry(body_vfs, "0008", body_vfs,
                                      res.new_body, ["mod1"])]
    if res.header_change:
        planned.append(RA.PlannedRuntimeEntry(hdr_vfs, "0008", hdr_vfs,
                                              res.new_header, ["mod1"]))
    return RA, res, patches, ops, planned


def test_runtime_gate_builds_the_table_again(tables, item_keys):
    RA, _res, patches, ops, planned = _runtime_case(
        tables, item_keys,
        [[_it("array_append", value=_row())],
         [_it("set", field="stock_data_list[0].raw_c", new=9)]])
    assert list(ops) == ["storeinfo"] and len(ops["storeinfo"]) == 2
    # the route takes the engine's tagged changes, and no other
    assert RA.byte_patch_refusals(patches, {}, lambda gf: True) == []
    assert RA.table_write_refusals(GAME, planned, None, ops) == []
    # one flipped byte in a record nobody touched
    bad = bytearray(planned[0].body)
    bad[-1] ^= 1
    planned[0] = RA.PlannedRuntimeEntry(planned[0].game_path, "0008",
                                        planned[0].entry_path, bytes(bad),
                                        ["mod1"])
    why = RA.table_write_refusals(GAME, planned, None, ops)
    assert len(why) == 1 and "builds again" in why[0]
    # without the op log a resized table is refused outright
    why = RA.table_write_refusals(GAME, planned, None, None)
    assert why


def test_a_mods_own_rebuild_tag_is_stripped_and_refused(tables, item_keys):
    from cdumm.engine import inplace_install as IP
    RA, res, patches, _ops, _planned = _runtime_case(
        tables, item_keys, [[_it("array_append", value=_row())]])
    # the in-place route can't serve a resized table, and says why
    why = IP.byte_patch_refusals(patches, {1: "mod1"}, lambda gf: True)
    assert why and all("runtime plugin" in w for w in why)
    # an untagged change on the table is refused on the runtime route
    plain = [{"game_file": patches[0]["game_file"],
              "changes": [{k: v for k, v in c.items()
                           if k not in (E.F3_206_REBUILD_TAG,)}
                          for c in res.changes]}]
    assert RA.byte_patch_refusals(plain, {}, lambda gf: True)


def test_runtime_dlc_replay_mirror(tables, item_keys):
    if "storeinfo.dlc_01" not in tables:
        pytest.skip("no dlc_01 storeinfo in this install")
    body, header = tables["storeinfo"]
    base, _ = open_lazy("storeinfo", body, header)
    dbody, dheader = tables["storeinfo.dlc_01"]
    lz, why = open_lazy_dlc("storeinfo", "dlc_01", dbody, dheader, body,
                            header)
    if lz is None:
        pytest.skip(f"the DLC copy doesn't open: {why}")
    idx = base.field_names().index("_stockDataList")
    key = next(r.key for r in lz.table.records if base.table.has(r.key)
               and H._runs(list(base.tree(r.key).children[idx].children))
               == "B" and NEW_ITEM not in
               [H._item(x) for x in base.tree(r.key).children[idx].children])
    name = base.entry_name(key)
    RA, _res, _patches, ops, planned = _runtime_case(
        tables, item_keys,
        [[{"entry": name, "key": key, "op": "array_append",
           "field": "stock_data_list", "value": _row(store=key)}]])
    mirror = RA.mirror_dlc_replays(GAME, planned, ops)
    assert not mirror.refusals, mirror.refusals
    paths = sorted(e.game_path.rsplit("/", 1)[-1] for e in mirror.entries)
    assert paths == ["storeinfo.dlc_01.staticinfobody",
                     "storeinfo.dlc_01.staticinfoheader"]
    assert len(mirror.mirrored) == 1 and str(key) in mirror.mirrored[0]
    out, notes = RA.add_dlc_mirrors(GAME, planned, (), ops)
    assert len(out) == 4 and notes == mirror.mirrored


def test_a_drop_sets_item_key_sets_both_copies(tables):
    """dropsetinfo's drops are the same DropInfo as a store row's value:
    DMM's item_key / payload.body both reach it, and either sets both."""
    body, header = tables["dropsetinfo"]
    lz, why = open_lazy("dropsetinfo", body, header)
    assert lz is not None, why
    idx = lz.field_names().index("_list")
    key = next(r.key for r in lz.table.records
               if lz.tree(r.key).children[idx].children
               and int(C.get(lz.tree(r.key).children[idx].children[0],
                             "m0.v.value.v.m1.tag").value) == 0)
    for field in ("drops[0].item_key", "drops[0].payload.body"):
        res = E.build_table_207(
            "dropsetinfo.pabgb", body, header,
            _batch([{"key": key, "op": "set", "field": field,
                     "new": NEW_ITEM}]), game="game 2.07.03")
        assert not res.refused, res.refused
        assert res.shape == "same_size"
        t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                           lz.table.frame.key_size)
        el = t2.tree(key).children[idx].children[0]
        assert int(C.get(el, "m0.v.value.v.m0").value) == NEW_ITEM
        assert int(C.get(el, "m0.v.value.v.m1.value").value) == NEW_ITEM
