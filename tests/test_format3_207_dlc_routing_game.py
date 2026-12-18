"""Format 3 intents routed to the dlc_01 copies on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). storeinfo, iteminfo and their dlc_01 copies are pulled out of it.

What the routing rests on, measured on 2.07.03 (Windows and macOS copies
hold the same bytes for these): when the DLC loads the game merges each
``<table>.dlc_01`` into its table record by record (``mergeKeyWithDLC``:
a DLC record whose key the base holds replaces it, any other is added),
and every DLC copy's u32 after the key is the record's position in base
+ DLC keys (unique in all 71 copies, the largest + 1 = the key count in
71 of 71 where the copy holds a key the base doesn't). Expanded Vendor
Inventory DLC Items names 615 rows of items only iteminfo.dlc_01 holds,
323 rows for store 8105 (Store_Housing_Furniture, only in
storeinfo.dlc_01) and a price for Leviathan_Scale (1005874, only in
iteminfo.dlc_01).
"""
from __future__ import annotations

import copy

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_hooks_207 as H
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy, open_lazy_dlc
from cdumm.semantic.record_header import parse_key_ordinal_index

from .test_format3_207_storeinfo_game import GAME, _row, _vfs

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

HOUSING = 8105            # Store_Housing_Furniture: storeinfo.dlc_01 only
LEVIATHAN = 1005874       # Leviathan_Scale: iteminfo.dlc_01 only


@pytest.fixture(scope="module")
def tables() -> dict[str, tuple[bytes, bytes]]:
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    out = {}
    for pamt, want in ((GAME / "0008" / "0.pamt",
                        ("storeinfo", "iteminfo", "questgaugeinfo",
                         "spawningpoolautospawninfo")),
                       (GAME / "dlc" / "dlc_01" / "0008" / "0.pamt",
                        ("storeinfo.dlc_01", "iteminfo.dlc_01",
                         "questgaugeinfo.dlc_01",
                         "spawningpoolautospawninfo.dlc_01"))):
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
            out[stem] = (_extract_from_paz(d["b"]), _extract_from_paz(d["h"]))
    if "storeinfo.dlc_01" not in out or "iteminfo.dlc_01" not in out:
        pytest.skip("no dlc_01 storeinfo or iteminfo in this install")
    return out


def _keys(tables, stem: str) -> set[int]:
    body, header = tables[stem]
    idx = parse_key_ordinal_index(header, body)
    assert idx is not None
    return {e.key for e in idx.entries}


@pytest.fixture(scope="module")
def items(tables):
    base = _keys(tables, "iteminfo")
    dlc_only = _keys(tables, "iteminfo.dlc_01") - base

    def keys():
        return base
    keys.dlc_only = lambda: dlc_only
    return keys


def _batch(*mods: list[dict]) -> list[E.BatchIntent]:
    out = []
    for m, raw in enumerate(mods, start=1):
        for i, it in enumerate(_parse_intents_block(copy.deepcopy(raw))):
            out.append(E.BatchIntent(m, f"mod{m}", i, it))
    return out


def _build(tables, stem: str, *mods, items=None) -> E.TableResult:
    body, header = tables[stem]
    return E.build_table_207(
        f"{stem}.pabgb", body, header, _batch(*mods), game="game 2.07.03",
        item_keys=items, dlc_keys=lambda: _keys(tables, f"{stem}.dlc_01"),
        dlc_copies=lambda: [("dlc_01", *tables[f"{stem}.dlc_01"])])


def _dlc_lazy(tables, stem: str):
    body, header = tables[stem]
    lz, why = open_lazy_dlc(stem, "dlc_01", *tables[f"{stem}.dlc_01"],
                            body, header)
    assert lz is not None, why
    return lz


def _stores(tables, *, runs: str = "B", in_dlc: bool = True
            ) -> tuple[int, str]:
    """A store of base storeinfo whose rows run ``runs``, held (or not)
    by the DLC copy too."""
    body, header = tables["storeinfo"]
    base, _ = open_lazy("storeinfo", body, header)
    dlc = _keys(tables, "storeinfo.dlc_01")
    idx = base.field_names().index("_stockDataList")
    key = next(r.key for r in base.table.records
               if (r.key in dlc) == in_dlc
               and H._runs(list(base.tree(r.key).children[idx].children))
               == runs)
    return key, base.entry_name(key)


def _row_in(table: C.Table, fields, key: int, item: int) -> bool:
    names = [n for n, _d in fields]
    rows = table.tree(key).children[names.index("_stockDataList")].children
    return item in [H._item(r) for r in rows]


@pytest.mark.parametrize("stem", ["storeinfo", "iteminfo", "questgaugeinfo",
                                  "spawningpoolautospawninfo"])
def test_the_dlc_u32_is_a_position_in_base_and_dlc_keys(tables, stem):
    """questgaugeinfo.dlc_01 holds 14 records, all new, at positions
    511-524 after base's 511; spawningpoolautospawninfo.dlc_01 holds 9
    of base's 148, each at its base position: a merge, not a
    replacement of the table."""
    body, header = tables[stem]
    dbody, dheader = tables[f"{stem}.dlc_01"]
    base = parse_key_ordinal_index(header, body)
    dlc = parse_key_ordinal_index(dheader, dbody)
    ks = dlc.key_size
    ords = {e.key: int.from_bytes(dbody[e.offset + ks:e.offset + ks + 4],
                                  "little") for e in dlc.entries}
    bkeys = [e.key for e in base.entries]
    union = set(bkeys) | set(ords)
    assert len(set(ords.values())) == len(ords)
    assert max(ords.values()) < len(union)
    if set(ords) - set(bkeys):
        assert max(ords.values()) + 1 == len(union)
    else:
        # no new key: every record keeps its base position
        assert all(ords[k] == bkeys.index(k) for k in ords)


def test_a_row_naming_a_dlc_only_item_goes_into_the_dlc_store_only(
        tables, items):
    from cdumm.engine import runtime_apply as RA
    key, name = _stores(tables)
    item = min(items.dlc_only())
    res = _build(tables, "storeinfo",
                 [{"entry": name, "key": key, "op": "array_append",
                   "field": "stock_data_list",
                   "value": _row(item, store=key)}], items=items)
    assert not res.refused, res.refused
    assert list(res.routed) == [(1, 0)]
    assert res.new_body == tables["storeinfo"][0]
    # through the runtime route: the DLC copy gets the row, the base
    # table stays as it is
    body_vfs = _vfs("storeinfo", ".staticinfobody")
    patches = [{"game_file": body_vfs, "changes": res.changes}]
    ops = RA.f3_206_ops(patches)
    assert ops["storeinfo"][0]["dlc"] is True
    out, notes = RA.add_dlc_mirrors(GAME, [], (), ops)
    by = {e.game_path.rsplit("/", 1)[-1]: e.body for e in out}
    assert sorted(by) == ["storeinfo.dlc_01.staticinfobody",
                          "storeinfo.dlc_01.staticinfoheader"]
    lz = _dlc_lazy(tables, "storeinfo")
    t2 = C.frame_table(by["storeinfo.dlc_01.staticinfobody"],
                       by["storeinfo.dlc_01.staticinfoheader"],
                       lz.table.fields, lz.table.frame.key_size,
                       table="storeinfo.dlc_01#chk")
    assert _row_in(t2, lz.table.fields, key, item)
    assert notes and str(key) in notes[0]


def test_a_row_naming_a_dlc_only_item_in_a_base_only_store_is_refused(
        tables, items):
    key, name = _stores(tables, in_dlc=False)
    res = _build(tables, "storeinfo",
                 [{"entry": name, "key": key, "op": "array_append",
                   "field": "stock_data_list",
                   "value": _row(min(items.dlc_only()), store=key)}],
                 items=items)
    assert not res.routed and len(res.refused) == 1
    assert f"no DLC copy of storeinfo holds store {key}" in res.refused[0][1]


def test_a_mods_base_and_dlc_rows_split_between_the_copies(tables, items):
    from cdumm.engine import runtime_apply as RA
    key, name = _stores(tables)
    lz = _dlc_lazy(tables, "storeinfo")
    names = [n for n, _d in lz.table.fields]
    held = {H._item(r) for r in lz.tree(key).children[
        names.index("_stockDataList")].children}
    base_item = min(i for i in items() if i not in held and i > 1000000)
    dlc_item = min(items.dlc_only())
    res = _build(tables, "storeinfo",
                 [{"entry": name, "key": key, "op": "array_append",
                   "field": "stock_data_list",
                   "value": _row(i, store=key)}
                  for i in (base_item, dlc_item)], items=items)
    assert not res.refused, res.refused
    assert list(res.routed) == [(1, 1)]
    body, header = tables["storeinfo"]
    base, _ = open_lazy("storeinfo", body, header)
    t2 = C.frame_table(res.new_body, res.new_header, base.table.fields,
                       base.table.frame.key_size, table="storeinfo#chk")
    assert _row_in(t2, base.table.fields, key, base_item)
    assert not _row_in(t2, base.table.fields, key, dlc_item)
    body_vfs = _vfs("storeinfo", ".staticinfobody")
    hdr_vfs = _vfs("storeinfo", ".staticinfoheader")
    patches = [{"game_file": body_vfs, "changes": res.changes},
               {"game_file": hdr_vfs, "changes": [res.header_change]}]
    ops = RA.f3_206_ops(patches)
    planned = [RA.PlannedRuntimeEntry(body_vfs, "0008", body_vfs,
                                      res.new_body, ["mod1"]),
               RA.PlannedRuntimeEntry(hdr_vfs, "0008", hdr_vfs,
                                      res.new_header, ["mod1"])]
    # the gate builds the base again without the routed row
    assert RA.table_write_refusals(GAME, planned, None, ops) == []
    out, _notes = RA.add_dlc_mirrors(GAME, planned, (), ops)
    by = {e.game_path.rsplit("/", 1)[-1]: e.body for e in out}
    t3 = C.frame_table(by["storeinfo.dlc_01.staticinfobody"],
                       by["storeinfo.dlc_01.staticinfoheader"],
                       lz.table.fields, lz.table.frame.key_size,
                       table="storeinfo.dlc_01#chk")
    assert _row_in(t3, lz.table.fields, key, base_item)
    assert _row_in(t3, lz.table.fields, key, dlc_item)


def test_a_store_only_the_dlc_copy_holds_takes_its_rows(tables, items):
    assert HOUSING not in _keys(tables, "storeinfo")
    lz = _dlc_lazy(tables, "storeinfo")
    names = [n for n, _d in lz.table.fields]
    held = {H._item(r) for r in lz.tree(HOUSING).children[
        names.index("_stockDataList")].children}
    runs = H._runs(list(lz.tree(HOUSING).children[
        names.index("_stockDataList")].children))
    item = min(i for i in items.dlc_only() if i not in held)
    res = _build(tables, "storeinfo",
                 [{"entry": "Store_Housing_Furniture", "key": HOUSING,
                   "op": "array_append", "field": "stock_data_list",
                   "value": _row(item, store=HOUSING,
                                 sell=int(runs == "X"))}], items=items)
    assert not res.refused, res.refused
    assert "in a DLC copy of storeinfo only" in res.routed[(1, 0)][1]


def test_a_dlc_only_item_takes_a_price(tables):
    assert LEVIATHAN not in _keys(tables, "iteminfo")
    res = _build(tables, "iteminfo",
                 [{"entry": "Leviathan_Scale", "key": LEVIATHAN,
                   "op": "set", "field": "price_list",
                   "new": [{"key": 1, "price": {
                       "price": 50000, "sym_no": 0,
                       "item_info_wrapper": 1}}]}])
    assert not res.refused, res.refused
    assert list(res.routed) == [(1, 0)]
    body, _header = tables["iteminfo"]
    assert res.new_body == body


def test_a_buy_row_the_dlc_store_cant_take_is_refused_there(tables, items):
    """A store of both-sides rows takes no buy-only row, in base or in
    its DLC copy (vanilla stores' rule)."""
    key, name = _stores(tables, runs="X")
    res = _build(tables, "storeinfo",
                 [{"entry": name, "key": key, "op": "array_append",
                   "field": "stock_data_list",
                   "value": _row(min(items.dlc_only()), store=key)}],
                 items=items)
    assert not res.routed and len(res.refused) == 1
    why = res.refused[0][1]
    assert "on storeinfo.dlc_01" in why and "both sides" in why
