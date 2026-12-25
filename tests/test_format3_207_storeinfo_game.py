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
                        ("storeinfo", "iteminfo", "dropsetinfo",
                         "characterinfo", "stringinfo")),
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


def test_a_row_naming_a_dlc_only_item_says_so(tables, item_keys):
    """Expanded Vendor Inventory DLC Items' rows name items only
    iteminfo's DLC copy holds: refused with that reason, not 'isn't an
    item'."""
    from cdumm.engine.runtime_apply import dlc_copy_keys
    dlc_only = dlc_copy_keys(GAME, "iteminfo") - item_keys
    if not dlc_only:
        pytest.skip("no DLC copy of iteminfo with items of its own here")

    def keys():
        return item_keys
    keys.dlc_only = lambda: dlc_only
    body, header = tables["storeinfo"]
    res = E.build_table_207(
        "storeinfo.pabgb", body, header,
        _batch([_it("array_append", value=_row(min(dlc_only)))]),
        game="game 2.07.03", item_keys=keys)
    assert res.shape == "none"
    assert "is in a DLC copy of iteminfo only" in res.refused[0][1]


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
    """A count on a store whose rows the batch changes is computed (the
    mod's value is noted, not used); raw_d always is."""
    res = _build(tables, item_keys,
                 [_it("set", field="buyable_stock_count", new=99),
                  _it("scale", field="sellable_stock_count", factor=2)],
                 [_it("set", field="stock_data_list[3].raw_d", new=4)],
                 [_it("array_append", value=_row())])
    assert not res.refused, res.refused
    assert len(_rows(tables, res)) == 41
    assert sum("counts them itself" in n for n in res.notes) == 2
    assert any("raw_d is its position" in n for n in res.notes)


def test_a_count_on_a_store_whose_rows_dont_change_is_written(
        tables, item_keys):
    """Plan 2e: with no row op on the store a count set/add/scale is the
    mod's (the old same-size writer wrote it too)."""
    for raw in (_it("set", field="buyable_stock_count", new=10),
                _it("add", field="buyable_stock_count", new=-30),
                _it("scale", field="buyable_stock_count", factor=0.25)):
        res = _build(tables, item_keys,
                     [raw, _it("set", field="stock_data_list[3].raw_c",
                               new=8)])
        assert not res.refused, res.refused
        assert res.shape == "same_size"
        body, header = tables["storeinfo"]
        lz, _ = open_lazy("storeinfo", body, header)
        t2 = C.frame_table(res.new_body, res.new_header, lz.table.fields,
                           lz.table.frame.key_size)
        names = lz.field_names()
        assert int(t2.tree(STORE).children[
            names.index("_buyableStockCount")].value) == 10


def test_a_save_slot_isnt_changed(tables, item_keys):
    for raw in (_it("set", field="stock_data_list[3].raw_e", new=4),
                _it("scale", field="stock_data_list[1].raw_e", factor=2),
                _it("add", field="stock_data_list[1].m6", new=1),
                _it("list_set", index=1, new={"raw_e": 9}),
                _it("list_merge", merge_key="item_key",
                    new=[{"item_key": None, "raw_e": 9}])):
        if raw["op"] == "list_merge":
            body, header = tables["storeinfo"]
            lz, _ = open_lazy("storeinfo", body, header)
            raw["new"][0]["item_key"] = H._item(lz.tree(STORE).children[
                lz.field_names().index("_stockDataList")].children[1])
        res = _build(tables, item_keys, [raw])
        assert res.shape == "none", raw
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


# ── review round 2 ──────────────────────────────────────────────────────


def _shared_store(tables, runs: str = "B") -> tuple[int, str]:
    """A store both storeinfo and its dlc_01 copy hold, whose rows run
    ``runs``."""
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
               == runs and NEW_ITEM not in
               [H._item(x) for x in base.tree(r.key).children[idx].children])
    return key, base.entry_name(key)


def test_every_change_of_a_record_carries_the_op_log(tables, item_keys):
    """Only the first change of a record holds its log; the others hold
    an empty one, so the old same-width DLC mirror never takes them."""
    res = _build(tables, item_keys,
                 [_it("set", field="stock_data_list[0].raw_c", new=91),
                  _it("set", field="stock_data_list[1].raw_c", new=92),
                  _it("set", field="reset_day", new=6)])
    assert res.shape == "same_size" and len(res.changes) >= 3
    assert all(E.OPS_KEY in c for c in res.changes)
    assert sum(bool(c[E.OPS_KEY]) for c in res.changes) == 1


@pytest.mark.parametrize("fields", [
    ("stock_data_list[0].raw_c", "stock_data_list[1].raw_c"),
    ("is_blocked", "use_housing_gimmick")])
def test_two_sets_in_a_store_a_dlc_copy_holds_are_mirrored_once(
        tables, item_keys, fields):
    key, name = _shared_store(tables)
    RA, _res, patches, ops, planned = _runtime_case(
        tables, item_keys,
        [[{"entry": name, "key": key, "op": "set", "field": f, "new": 1}
          for f in fields]])
    changes = [(p["game_file"], p["changes"]) for p in patches]
    out, notes = RA.add_dlc_mirrors(GAME, planned, changes, ops)
    paths = [e.game_path for e in out]
    assert len(paths) == len(set(paths))
    assert any(p.endswith("storeinfo.dlc_01.staticinfobody") for p in paths)
    assert len(notes) == 1


def test_a_whole_list_set_naming_an_unknown_item_passes_the_gate(
        tables, item_keys):
    """The row with an item 2.07 lacks is left out at Apply, and the op
    log says so: the gate, with no iteminfo, builds the same table."""
    rows0 = _rows(tables, _build(tables, item_keys,
                                 [_it("set", field="reset_day", new=1)]))
    items = [H._item(r) for r in rows0][:10]
    mods = [[_it("set", new=[_row(i) for i in items] + [_row(987654321)])]]
    RA, res, _patches, ops, planned = _runtime_case(tables, item_keys, mods)
    assert not res.refused, res.refused
    assert any("987654321" in n for n in res.notes)
    assert len(_rows(tables, res)) == 10
    logged = ops["storeinfo"][0]["intent"]["new"]
    assert len(logged) == 10
    assert RA.table_write_refusals(GAME, planned, None, ops) == []


def test_one_bad_mod_costs_only_its_own_intent(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("set", field="stock_data_list[0].raw_c", new=33)],
                 [_it("array_append", value=_row(1003829))],
                 [_it("array_append", value=_row(sell=1))])
    assert [bi.mod_id for bi, _w in res.refused] == [3]
    assert "every vanilla store lists its buy rows first" in \
        res.refused[0][1]
    rows = _rows(tables, res)
    assert int(rows[0].child("m3").value) == 33
    assert 1003829 in [H._item(r) for r in rows]


def test_a_buy_row_in_a_store_of_both_sides_rows_says_the_rule(
        tables, item_keys):
    key, name = _shared_store(tables, "X")
    res = _build(tables, item_keys,
                 [{"entry": name, "key": key, "op": "array_append",
                   "field": "stock_data_list", "value": _row(store=key)}])
    assert len(res.refused) == 1
    assert "only rows that are on both sides" in res.refused[0][1]


def test_a_record_a_dlc_copy_holds_cant_be_deleted(tables, item_keys):
    from cdumm.engine import runtime_apply as RA
    key, name = _shared_store(tables)
    assert key in RA.dlc_copy_keys(GAME, "storeinfo")
    res = _build(tables, item_keys,
                 [{"entry": name, "key": key, "op": "delete_record"}],
                 dlc_keys=lambda: RA.dlc_copy_keys(GAME, "storeinfo"))
    assert len(res.refused) == 1 and "DLC copy" in res.refused[0][1]


def test_a_list_naming_a_row_twice_adds_it_once(tables, item_keys):
    rows0 = _rows(tables, _build(tables, item_keys,
                                 [_it("set", field="reset_day", new=1)]))
    items = [H._item(r) for r in rows0]
    res = _build(tables, item_keys,
                 [_it("set", new=[_row(i) for i in items]
                      + [_row(), _row(raw_c=3)])])
    assert not res.refused, res.refused
    rows = _rows(tables, res)
    assert [H._item(r) for r in rows].count(NEW_ITEM) == 1
    assert any("more than once" in n for n in res.notes)


def test_a_refused_intent_leaves_the_mods_indices_alone(tables, item_keys):
    """list_extend [good, unknown item] is refused whole, so the mod's
    next append is its element 40."""
    res = _build(tables, item_keys,
                 [_it("list_extend", new=[_row(1003829), _row(987654321)]),
                  _it("array_append", value=_row()),
                  _it("set", field="stock_data_list[40].raw_c", new=66)])
    assert [bi.seq for bi, _w in res.refused] == [0]
    rows = _rows(tables, res)
    hit = [r for r in rows if int(r.child("m3").value) == 66]
    assert [H._item(r) for r in hit] == [NEW_ITEM]
    assert 1003829 not in [H._item(r) for r in rows]


def test_a_new_row_never_takes_a_removed_rows_save_slot(tables, item_keys):
    rows0 = _rows(tables, _build(tables, item_keys,
                                 [_it("set", field="reset_day", new=1)]))
    gone = rows0[-1]
    slot = int(gone.child("m6").value)
    res = _build(tables, item_keys,
                 [_it("list_remove", where={"item_key": H._item(gone)})],
                 [_it("array_append", value=_row(raw_e=slot))])
    assert not res.refused, res.refused
    new = next(r for r in _rows(tables, res) if H._item(r) == NEW_ITEM)
    assert int(new.child("m6").value) not in \
        {int(r.child("m6").value) for r in rows0}
    # another free slot is as good, so it is no warning for the player
    assert res.notes == []


def test_a_value_match_sees_rows_other_mods_added(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("array_append", value=_row())],
                 [_it("list_remove", where={"item_key": NEW_ITEM})],
                 [_it("array_append", value=_row(1003829))],
                 [_it("list_set", where={"item_key": 1003829},
                      new={"raw_c": 12})])
    assert not res.refused, res.refused
    rows = _rows(tables, res)
    assert NEW_ITEM not in [H._item(r) for r in rows]
    assert next(int(r.child("m3").value) for r in rows
                if H._item(r) == 1003829) == 12


@pytest.mark.parametrize("merge_key", ["value.payload.body", "item_key"])
def test_list_merge_updates_part_of_a_row(tables, item_keys, merge_key):
    rows0 = _rows(tables, _build(tables, item_keys,
                                 [_it("set", field="reset_day", new=1)]))
    item = H._item(rows0[4])
    el = {"value": {"payload": {"body": item}}} \
        if merge_key != "item_key" else {"item_key": item}
    res = _build(tables, item_keys,
                 [_it("list_merge", merge_key=merge_key,
                      new=[{**el, "raw_c": 77}])])
    assert not res.refused, res.refused
    assert res.shape == "same_size"
    rows = _rows(tables, res)
    assert int(rows[4].child("m3").value) == 77 and H._item(rows[4]) == item


def test_an_old_no_unlock_value_on_an_existing_row(tables, item_keys):
    body, header = tables["storeinfo"]
    lz, _ = open_lazy("storeinfo", body, header)
    idx = lz.field_names().index("_stockDataList")
    key, i = next((r.key, i) for r in lz.table.records
                  for i, row in enumerate(lz.tree(r.key).children[idx]
                                          .children)
                  if len(row.child("m15").children) > 1)
    res = _build(tables, item_keys,
                 [{"key": key, "op": "set",
                   "field": f"stock_data_list[{i}].sub_data",
                   "new": {"flag": 0, "lookup_a": 0}}])
    assert not res.refused, res.refused
    assert res.body_delta < 0
    rows = _rows(tables, res, key)
    assert len(rows[i].child("m15").children) == 1


def test_is_restore_item_is_only_ever_set_to_0(tables, item_keys):
    res = _build(tables, item_keys,
                 [_it("set", field="stock_data_list[0].is_restore_item",
                      new=1)])
    assert len(res.refused) == 1
    assert "two restore rows" in res.refused[0][1]


def _restored(lz) -> dict[int, list[int]]:
    """Item -> the stores with a restore row of it."""
    out: dict[int, list[int]] = {}
    for r in lz.table.records:
        for row in lz.tree(r.key).child("_stockDataList").children:
            if int(row.child("m11").value):
                out.setdefault(H._item(row), []).append(r.key)
    return out


def _table_of(tables, res) -> C.Table:
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    return C.frame_table(res.new_body, res.new_header, lz.table.fields,
                         lz.table.frame.key_size, table="storeinfo")


def _restore_row(item: int = NEW_ITEM, **kw) -> dict:
    return {**_row(item, **kw), "is_restore_item": 1}


def test_an_item_has_one_restore_row_in_all_of_the_games_shops(tables):
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    got = _restored(lz)
    assert len(got) == 336 and all(len(v) == 1 for v in got.values())
    for r in lz.table.records:
        assert int(lz.tree(r.key).child("_hasRestoreItem").value) == any(
            r.key in v for v in got.values())


def test_a_new_restore_row_is_written_as_the_mod_gives_it(tables, item_keys):
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    assert not int(lz.tree(STORE).child("_hasRestoreItem").value)
    res = _build(tables, item_keys,
                 [_it("array_append", value=_restore_row())])
    assert not res.refused and not res.notes, (res.refused, res.notes)
    new = [r for r in _rows(tables, res) if H._item(r) == NEW_ITEM]
    assert [int(r.child("m11").value) for r in new] == [1]
    # the store says it has one, as every store of the game that has one
    assert int(_table_of(tables, res).tree(STORE).child(
        "_hasRestoreItem").value) == 1


@pytest.mark.parametrize("op", ["array_append", "list_extend", "set"])
def test_a_second_restore_row_is_written_as_a_normal_one(tables, item_keys,
                                                         op):
    """The game stops at an item with two: of a game item that has one,
    and of an item two mods (or one) give one each."""
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    held = next(iter(_restored(lz)))
    other = next(r.key for r in lz.table.records if r.key != STORE
                 and H._runs(list(lz.tree(r.key).child(
                     "_stockDataList").children)) == "B")
    kept = {"key": other, "op": "array_append", "field": "stock_data_list",
            "value": _restore_row(store=other)}
    rows = [_restore_row(held), _restore_row()]
    ops = [_it(op, value=r) for r in rows] if op == "array_append" else \
        [_it(op, new=rows)]
    res = _build(tables, item_keys, [kept], ops)
    assert not res.refused, res.refused
    t2 = _table_of(tables, res)
    marks = {H._item(r): int(r.child("m11").value) for r in
             t2.tree(STORE).child("_stockDataList").children}
    assert marks[held] == marks[NEW_ITEM] == 0
    assert int(t2.tree(STORE).child("_hasRestoreItem").value) == 0
    (note,) = [n for n in res.notes if "is_restore_item" in n]
    assert "'mod2': 2 shop row(s)" in note and str(held) in note
    first = [r for r in t2.tree(other).child("_stockDataList").children
             if H._item(r) == NEW_ITEM]
    assert [int(r.child("m11").value) for r in first] == [1]
    # the op log holds the rows as they were written, so the DLC copy of
    # the store gets the same ones
    for o in (o for v in res.ops.values() for o in v if o["mod_id"] == 2):
        new = o["intent"]["new"]
        for js in new if isinstance(new, list) else [new]:
            assert js["is_restore_item"] == 0


def test_a_second_restore_row_by_an_item_swap_is_refused(tables, item_keys):
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    got = _restored(lz)
    (a, (store,)), *_, (b, _s) = got.items()
    i = next(i for i, r in enumerate(lz.tree(store).child(
        "_stockDataList").children) if H._item(r) == a
        and int(r.child("m11").value))
    res = _build(tables, item_keys, [
        {"key": store, "op": "set",
         "field": f"stock_data_list[{i}].value.raw_q", "new": b}])
    assert len(res.refused) == 1
    assert "two rows with is_restore_item 1" in res.refused[0][1]


def test_a_copy_of_a_shop_with_restore_rows_is_refused(tables, item_keys):
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    with_, without = (next(
        r.key for r in lz.table.records
        if int(lz.tree(r.key).child("_hasRestoreItem").value) == n)
        for n in (1, 0))
    res = _build(tables, item_keys, [
        {"op": "clone_record", "source_key": k, "new_key": 65000 + i,
         "new_name": f"Test_Store_{i}", "patches": []}
        for i, k in enumerate((with_, without))])
    ((bi, why),) = res.refused
    assert bi.seq == 0 and "two rows with is_restore_item 1" in why
    assert res.added == {65001}


def _one_restore_row(lz) -> tuple[int, int, int]:
    """A store with one restore row, the row's index and its item."""
    for r in lz.table.records:
        rows = lz.tree(r.key).child("_stockDataList").children
        hit = [i for i, x in enumerate(rows) if int(x.child("m11").value)]
        if len(hit) == 1 and len(rows) > 1:
            return r.key, hit[0], H._item(rows[hit[0]])
    raise AssertionError("no store with one restore row")


def _has_restore(tables, res, key: int = STORE) -> int:
    return int(_table_of(tables, res).tree(key).child(
        "_hasRestoreItem").value)


@pytest.mark.parametrize("flag_first", [True, False])
@pytest.mark.parametrize("two_mods", [True, False])
def test_has_restore_item_is_computed_with_a_note(tables, item_keys,
                                                  flag_first, two_mods):
    its = [_it("set", field="has_restore_item", new=0),
           _it("array_append", value=_restore_row())]
    if not flag_first:
        its.reverse()
    res = _build(tables, item_keys,
                 *([[i] for i in its] if two_mods else [its]))
    assert not res.refused, res.refused
    assert _has_restore(tables, res) == 1
    (note,) = res.notes
    who = "mod2" if two_mods and not flag_first else "mod1"
    assert note.startswith(f"'{who}': {NAME}.has_restore_item")
    assert "the value the mod gives (0) isn't used" in note


def test_has_restore_item_of_a_shop_whose_rows_dont_change_is_written(
        tables, item_keys):
    res = _build(tables, item_keys, [
        _it("set", field="has_restore_item", new=1),
        _it("set", field="stock_data_list[0].raw_c", new=9)])
    assert not res.refused and not res.notes, (res.refused, res.notes)
    assert _has_restore(tables, res) == 1


@pytest.mark.parametrize("op", ["add", "clear"])
def test_has_restore_item_goes_with_its_refused_rows(tables, op):
    """Row changes refused before a build (``dropped``, as build_table_207
    hands them on): the same mod's flag goes with them, another mod's is
    written."""
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    store, i, _item = _one_restore_row(lz)
    row = {"add": {"op": "array_append", "field": "stock_data_list",
                   "value": _restore_row(store=store)},
           "clear": {"op": "set", "new": 0,
                     "field": f"stock_data_list[{i}].is_restore_item"}}[op]
    flag = {"key": store, "op": "set", "field": "has_restore_item", "new": 0}
    gone, mine, other = _batch([{"key": store, **row}, flag], [flag])
    res = E._build_once("storeinfo", *tables["storeinfo"], [mine, other],
                        "game 2.07.03", None, None,
                        dropped=[(gone, "row refused")])
    ((bi, why),) = res.refused
    assert bi is mine
    assert "row refused" in why and "isn't written either" in why
    assert _has_restore(tables, res, store) == 0


@pytest.mark.parametrize("how", ["list", "remove", "mark"])
def test_a_shop_that_loses_its_last_restore_row_says_so(tables, item_keys,
                                                        how):
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    store, i, item = _one_restore_row(lz)
    lst = "stock_data_list"
    raw = {"list": {"op": "set", "field": lst,
                    "new": [_row(store=store)]},
           "remove": {"op": "list_remove", "field": lst,
                      "where": {"item_key": item}},
           "mark": {"op": "set", "field": f"{lst}[{i}].is_restore_item",
                    "new": 0}}[how]
    res = _build(tables, item_keys, [{"key": store, **raw}])
    assert not res.refused, res.refused
    t2 = _table_of(tables, res)
    assert not any(int(r.child("m11").value) for r in
                   t2.tree(store).child("_stockDataList").children)
    assert _has_restore(tables, res, store) == 0


@pytest.mark.parametrize("op", ["set", "list_set"])
@pytest.mark.parametrize("mark", [0, 1])
def test_a_row_the_shop_has_keeps_its_restore_mark_with_a_note(
        tables, item_keys, op, mark):
    """A row given whole is matched to the shop's own, which keeps its
    mark: the player is told when the mod gives the other one."""
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    if mark:
        store, i = STORE, 0
        item = H._item(lz.tree(store).child("_stockDataList").children[0])
    else:
        store, i, item = _one_restore_row(lz)
    old = lz.tree(store).child("_stockDataList").children[i]
    row = _row(item, store=store, raw_c=3,
               buy=int(old.child("m10").value),
               sell=int(old.child("m9").value))
    for given in (mark, 1 - mark):
        js = {**row, "is_restore_item": given}
        res = _build(tables, item_keys, [
            {"key": store, "op": op, "field": "stock_data_list",
             **({"new": [js]} if op == "set" else {"index": i, "new": js})}])
        assert not res.refused, res.refused
        got = next(r for r in _table_of(tables, res).tree(store).child(
            "_stockDataList").children if H._item(r) == item)
        assert int(got.child("m11").value) == 1 - mark
        assert int(got.child("m3").value) == 3
        assert _has_restore(tables, res, store) == 1 - mark
        notes = [n for n in res.notes if "is_restore_item" in n]
        assert len(notes) == (given == mark)
        if notes:
            assert f"item {item} stays {1 - mark}" in notes[0]


def test_the_gate_and_the_dlc_copy_take_restore_rows(tables, item_keys):
    if "storeinfo.dlc_01" not in tables:
        pytest.skip("no dlc_01 storeinfo in this install")
    lz, _ = open_lazy("storeinfo", *tables["storeinfo"])
    copy_, why = open_lazy_dlc("storeinfo", "dlc_01",
                               *tables["storeinfo.dlc_01"],
                               *tables["storeinfo"])
    assert copy_ is not None, why
    # an item only the base table's shops restore, and two shops both
    # copies hold: the DLC copy alone can't tell that it has a row already
    in_copy = _restored(copy_)
    held = next(i for i in _restored(lz) if i not in in_copy)
    key = next(r.key for r in copy_.table.records if lz.table.has(r.key)
               and H._runs(list(lz.tree(r.key).child(
                   "_stockDataList").children)) == "B")
    RA, _res, _patches, ops, planned = _runtime_case(
        tables, item_keys, [[
            {"key": key, "op": "array_append", "field": "stock_data_list",
             "value": _restore_row(i, store=key)}
            for i in (held, NEW_ITEM)]])
    assert RA.table_write_refusals(GAME, planned, None, ops) == []
    mirror = RA.mirror_dlc_replays(GAME, planned, ops)
    assert not mirror.refusals, mirror.refusals
    got = {e.game_path.rsplit(".", 1)[-1]: e.body for e in mirror.entries}
    t2 = C.frame_table(got["staticinfobody"], got["staticinfoheader"],
                       copy_.table.fields, copy_.table.frame.key_size)
    marks = {H._item(r): int(r.child("m11").value) for r in
             t2.tree(key).child("_stockDataList").children}
    assert (marks[held], marks[NEW_ITEM]) == (0, 1)


def test_the_new_row_template_isnt_a_restore_or_ordered_row(tables):
    body, header = tables["storeinfo"]
    lz, _ = open_lazy("storeinfo", body, header)
    run = E._Run(lz, "game 2.07.03")
    data = run.hook.template(run)
    lst = lz.tree(STORE).children[lz.field_names().index("_stockDataList")]
    row = C._coerce(lst.plan[1], C._plan(lst.plan[1]), data)
    assert int(row.child("m7").value) == 0xFFFFFFFF
    assert int(row.child("m11").value) == 0


def test_old_text_on_a_string_field(tables):
    body, header = tables["stringinfo"]
    lz, _ = open_lazy("stringinfo", body, header)
    key = lz.table.records[0].key
    text = C.get(lz.tree(key), "_buffer").value.decode("utf-8")
    res = E.build_table_207(
        "stringinfo.pabgb", body, header,
        _batch([{"key": key, "op": "set", "field": "buffer",
                 "old": text, "new": text + "!"},
                {"key": key, "op": "set", "field": "buffer",
                 "old": "not it", "new": "x"}]), game="game 2.07.03")
    assert [bi.mod_id for bi, _w in res.refused] == [1]
    assert len(res.refused) == 1 and "expected" in res.refused[0][1]
    assert res.body_delta == 1


def test_a_wrapped_scalar_takes_a_plain_number(tables):
    body, header = tables["characterinfo"]
    lz, _ = open_lazy("characterinfo", body, header)
    key = lz.table.records[0].key
    for raw in ({"key": key, "op": "set", "field": "_callMercenaryCoolTime",
                 "new": 601},
                {"key": key, "op": "add", "field": "_callMercenaryCoolTime",
                 "new": 1}):
        res = E.build_table_207("characterinfo.pabgb", body, header,
                                _batch([raw]), game="game 2.07.03")
        assert not res.refused, res.refused
        assert res.shape == "same_size"


def test_a_fraction_isnt_written_into_a_hash_field(tables):
    body, header = tables["dropsetinfo"]
    lz, _ = open_lazy("dropsetinfo", body, header)
    key = lz.table.records[0].key
    res = E.build_table_207(
        "dropsetinfo.pabgb", body, header,
        _batch([{"key": key, "op": "set", "field": "_dropTagNameHash",
                 "new": 1.5}]), game="game 2.07.03")
    assert len(res.refused) == 1


def test_the_gate_wants_body_and_header_as_a_pair(tables, item_keys):
    from cdumm.engine import runtime_apply as RA
    _ra, _res, _patches, ops, planned = _runtime_case(
        tables, item_keys, [[_it("array_append", value=_row())]])
    body_e, hdr_e = planned
    assert RA.table_write_refusals(GAME, planned, None, ops) == []
    body, header = tables["storeinfo"]
    van_b = RA.PlannedRuntimeEntry(body_e.game_path, "0008",
                                   body_e.entry_path, body, ["mod1"])
    van_h = RA.PlannedRuntimeEntry(hdr_e.game_path, "0008",
                                   hdr_e.entry_path, header, ["mod1"])
    for case in ([body_e], [hdr_e], [van_b, hdr_e], [body_e, van_h]):
        why = RA.table_write_refusals(GAME, case, None, ops)
        assert why and "go together" in why[-1], case


def test_the_aliases_evidence_holds_on_the_games_bytes(tables):
    """table_aliases_207.evidence: every vanilla store (and its dlc_01
    copy's) keeps the layout the store hook relies on, and every case-0
    DropInfo of a stock row holds its item key twice."""
    for stem in ("storeinfo", "storeinfo.dlc_01"):
        if stem not in tables:
            continue
        body, header = tables[stem]
        if "." in stem:
            lz, why = open_lazy_dlc("storeinfo", "dlc_01", body, header,
                                    *tables["storeinfo"])
            if lz is None:
                pytest.skip(f"the DLC copy doesn't open: {why}")
        else:
            lz, _ = open_lazy(stem, body, header)
        names = lz.field_names()
        n = 0
        for rec in lz.table.records:
            tree = lz.tree(rec.key)
            rows = list(tree.children[names.index("_stockDataList")]
                        .children)
            assert H.store_invariants(
                rec.key, rows,
                int(tree.children[names.index("_sellableStockCount")].value),
                int(tree.children[names.index("_buyableStockCount")].value)
            ) is None, rec.key
            for r in rows:
                if int(C.get(r, "m12.v.value.v.m1.tag").value) == 0:
                    n += 1
                    assert int(C.get(r, "m12.v.value.v.m0").value) == \
                        int(C.get(r, "m12.v.value.v.m1.value").value)
        assert n > 1000


def test_the_apply_names_the_game_it_runs_on():
    from cdumm.engine.format3_206 import game_label
    assert game_label(GAME).startswith("game 2.07.0")
