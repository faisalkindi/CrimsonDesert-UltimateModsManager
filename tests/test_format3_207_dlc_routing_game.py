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
                         "dropsetinfo", "spawningpoolautospawninfo")),
                       (GAME / "dlc" / "dlc_01" / "0008" / "0.pamt",
                        ("storeinfo.dlc_01", "iteminfo.dlc_01",
                         "questgaugeinfo.dlc_01", "dropsetinfo.dlc_01",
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


def test_a_row_naming_a_dlc_only_item_gives_the_dlc_copy_the_store(
        tables, items):
    """The DLC copy doesn't hold every store; the row needs this one there
    (test_dlc_new_store_207_game.py checks the record)."""
    key, name = _stores(tables, in_dlc=False)
    res = _build(tables, "storeinfo",
                 [{"entry": name, "key": key, "op": "array_append",
                   "field": "stock_data_list",
                   "value": _row(min(items.dlc_only()), store=key)}],
                 items=items)
    assert not res.refused, res.refused
    assert res.routed[(1, 0)][0] == key and not res.touched
    (op,) = res.ops[key]
    assert op["dlc"] is True and op["adds"] is True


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


# ── rows only the DLC's copy of a record both tables hold has ───────


def _mirrored(tables, stem: str, res: E.TableResult) -> dict[str, C.Table]:
    """Both tables as Apply leaves them, its base rebuild included."""
    from cdumm.engine import runtime_apply as RA
    bv, hv = _vfs(stem, ".staticinfobody"), _vfs(stem, ".staticinfoheader")
    patches = [{"game_file": bv, "changes": res.changes}]
    planned = []
    if res.touched:
        patches.append({"game_file": hv, "changes": [res.header_change]})
        planned = [RA.PlannedRuntimeEntry(bv, "0008", bv, res.new_body, ["m"]),
                   RA.PlannedRuntimeEntry(hv, "0008", hv, res.new_header,
                                          ["m"])]
    ops = RA.f3_206_ops(patches)
    assert RA.table_write_refusals(GAME, planned, None, ops) == []
    out, _notes = RA.add_dlc_mirrors(GAME, planned, (), ops)
    by = {e.game_path.rsplit("/", 1)[-1]: e.body for e in out}
    dlc = _dlc_lazy(tables, stem).table
    base, _why = open_lazy(stem, *tables[stem])
    return {
        "base": C.frame_table(res.new_body, res.new_header or tables[stem][1],
                              base.table.fields, base.table.frame.key_size,
                              table=f"{stem}#a"),
        "dlc": C.frame_table(by[f"{stem}.dlc_01.staticinfobody"],
                             by.get(f"{stem}.dlc_01.staticinfoheader",
                                    tables[f"{stem}.dlc_01"][1]),
                             dlc.fields, dlc.frame.key_size,
                             table=f"{stem}#b")}


def _rows(table: C.Table, key: int, field: str) -> list:
    i = [n for n, _d in table.fields].index(field)
    return C.to_py(table.tree(key).children[i])


FURNITURE = "Store_Bei_Furniture"


def _furniture(tables):
    """(key, base rows, DLC rows, items only the DLC's copy sells)."""
    base, _why = open_lazy("storeinfo", *tables["storeinfo"])
    dlc = _dlc_lazy(tables, "storeinfo")
    key = next(r.key for r in base.table.records
               if base.entry_name(r.key) == FURNITURE)
    b = _rows(base.table, key, "_stockDataList")
    d = _rows(dlc.table, key, "_stockDataList")
    new = [i for i in map(_sold, d) if i not in set(map(_sold, b))]
    return key, b, d, new


def _sold(row: dict) -> int:
    return row["m12"]["v"]["value"]["v"]["m0"]


def test_a_row_only_the_dlcs_copy_of_a_store_has_is_set_and_removed_there(
        tables, items):
    key, b, d, new = _furniture(tables)
    assert (len(b), len(d), len(new)) == (17, 35, 18)
    at = [_sold(row) for row in d]
    first = {"entry": FURNITURE, "key": key, "field": "_stockDataList"}
    res = _build(tables, "storeinfo", [
        # by its item, and by its place in the copy's list
        {**first, "op": "list_set", "where": {"item_key": new[0],
                                              "dlc": True},
         "new": {"raw_c": 77}},
        {**first, "op": "list_set",
         "where": {"item_key": new[1], "index": at.index(new[1]),
                   "dlc": True}, "new": {"raw_c": 78}},
        {**first, "op": "list_remove", "where": {"item_key": new[2],
                                                 "dlc": True}},
        # a row both hold
        {**first, "op": "list_set", "where": {"item_key": _sold(b[16])},
         "new": {"raw_c": 79}},
    ], items=items)
    assert not res.refused, res.refused
    assert sorted(seq for _m, seq in res.routed) == [0, 1, 2]
    assert res.touched == {key}
    out = _mirrored(tables, "storeinfo", res)
    want_b = copy.deepcopy(b)
    want_b[16]["m3"] = 79
    assert _rows(out["base"], key, "_stockDataList") == want_b
    want_d = copy.deepcopy(d)
    want_d[at.index(new[0])]["m3"] = 77
    want_d[at.index(new[1])]["m3"] = 78
    want_d[at.index(_sold(b[16]))]["m3"] = 79
    del want_d[at.index(new[2])]
    for i, row in enumerate(want_d):        # each row holds its place
        row["m5"] = i
    assert _rows(out["dlc"], key, "_stockDataList") == want_d


def test_a_dlc_row_that_isnt_there_is_refused_on_the_copy(tables, items):
    key, *_ = _furniture(tables)
    res = _build(tables, "storeinfo", [
        {"entry": FURNITURE, "key": key, "field": "_stockDataList",
         "op": "list_set", "where": {"item_key": 1, "dlc": True},
         "new": {"raw_c": 5}}], items=items)
    assert not res.routed and not res.touched
    assert "on storeinfo.dlc_01" in res.refused[0][1]


def test_a_drop_of_a_dlc_only_item_goes_into_the_dlcs_copy_of_a_list(
        tables, items):
    lz, _why = open_lazy("dropsetinfo", *tables["dropsetinfo"])
    dlc = _keys(tables, "dropsetinfo.dlc_01")
    item = min(items.dlc_only())
    size = {r.key: len(_rows(lz.table, r.key, "_list"))
            for r in lz.table.records[:400]}

    def add(key: int) -> E.TableResult:
        return _build(tables, "dropsetinfo", [
            {"entry": lz.entry_name(key), "key": key, "field": "_list",
             "op": "list_append",
             "new": {"item_key": item, "rates": 1000, "min_value": 1,
                     "max_value": 1}}], items=items)

    both = next(k for k, n in size.items() if k in dlc and n > 1)
    res = add(both)
    assert not res.refused, res.refused
    assert "the DLC copy of record" in res.routed[(1, 0)][1]
    out = _mirrored(tables, "dropsetinfo", res)
    assert len(_rows(out["base"], both, "_list")) == size[both]
    rows = _rows(out["dlc"], both, "_list")
    assert len(rows) == size[both] + 1
    assert rows[-1]["m0"]["v"]["value"]["v"]["m0"] == item

    alone = next(r.key for r in lz.table.records if r.key not in dlc)
    res = add(alone)
    assert not res.refused, res.refused
    assert res.routed[(1, 0)][0] == alone and not res.touched
    (op,) = res.ops[alone]
    assert op["dlc"] is True and op["adds"] is True


# ── two mods on the same drop ───────────────────────────────────────


def _drops(tables, items, want) -> dict:
    """The start of an intent on the first list of items that both tables
    hold alike and ``want`` takes, with its item keys under ``at``."""
    lz, _why = open_lazy("dropsetinfo", *tables["dropsetinfo"])
    dlc = _dlc_lazy(tables, "dropsetinfo")
    for r in lz.table.records:
        if not dlc.table.has(r.key):
            continue
        rows = _rows(lz.table, r.key, "_list")
        keys = [row["m0"]["v"]["value"]["v"].get("m0") for row in rows]
        if rows == _rows(dlc.table, r.key, "_list") and want(keys) \
                and all(k in items() for k in keys):
            return {"at": keys, "first": {"entry": lz.entry_name(r.key),
                                          "key": r.key, "field": "_list"}}
    raise AssertionError("no such list")


@pytest.mark.parametrize("other", [
    {"op": "list_set", "new": {"rates": 500_000}},
    {"op": "list_remove"},
    {"op": "set", "field": "_list[*].max_value", "new": 5}])
def test_a_drop_taken_from_the_dlcs_copy_never_stops_another_mod(
        tables, items, other):
    """A mod gives the only drop's row to a DLC item, in the DLC's copy;
    another changes that drop, in both tables. The first one's change is
    refused by name. It once stopped the whole Apply. A ``[*]`` is made on
    each table's own list, so it has nothing in its way."""
    got = _drops(tables, items, lambda keys: len(keys) == 1)
    first, where = got["first"], {"item_key": got["at"][0]}
    swap = {**first, "op": "list_set", "where": {**where, "dlc": True},
            "new": {"item_key": min(items.dlc_only()), "rates": 1000,
                    "min_value": 1, "max_value": 1}}
    change = {**first, "where": where, **other}
    if other["op"] == "set":
        del change["where"]
    res = _build(tables, "dropsetinfo", [swap], [change], items=items)
    if other["op"] == "set":
        assert not res.refused
        _mirrored(tables, "dropsetinfo", res)
        return
    [(bi, why)] = res.refused
    assert bi.mod_id == 1 and not res.routed
    assert "in the way of a change 'mod2' makes in both tables" in why
    out = _mirrored(tables, "dropsetinfo", res)
    alone = _mirrored(tables, "dropsetinfo", _build(
        tables, "dropsetinfo", [change], items=items))
    for name in ("base", "dlc"):
        assert out[name].body == alone[name].body
    # the other way round both fit, or the later one is refused
    res = _build(tables, "dropsetinfo", [change], [swap], items=items)
    assert len(res.refused) == (other["op"] == "list_remove")
    _mirrored(tables, "dropsetinfo", res)


@pytest.mark.parametrize("op", ["list_remove", "list_set"])
def test_an_index_of_a_drop_another_mod_removed_is_refused(tables, items,
                                                           op):
    """A place in the list is the mod's own: what stood there may be gone.
    A second removal stopped the whole Apply, and a change lost every
    mod's changes to the table."""
    got = _drops(tables, items,
                 lambda keys: len(keys) > 1 and keys[0] == keys[1])
    it = {**got["first"], "where": {"item_key": got["at"][1], "index": 1}}
    again = {**it, "op": op}
    if op == "list_set":
        again["new"] = {"rates": 500_000}
    res = _build(tables, "dropsetinfo", [{**it, "op": "list_remove"}],
                 [again], items=items)
    [(bi, why)] = res.refused
    assert bi.mod_id == 2 and "element 1 was removed by 'mod1'" in why
    out = _mirrored(tables, "dropsetinfo", res)
    key = it["key"]
    for name in ("base", "dlc"):
        assert len(_rows(out[name], key, "_list")) == len(got["at"]) - 1
