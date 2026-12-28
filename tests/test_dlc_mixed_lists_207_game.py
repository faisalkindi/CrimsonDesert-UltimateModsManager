"""Lists that mix what the base game holds with what only the DLC has, on
a real game 2.07.0x: shop rows and drops, the restore rows of both tables
together, and an in-place install, which never writes the DLC's copy.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only) with dlc_01.
"""
from __future__ import annotations

import functools
import json

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import inplace_install as IP
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_hooks_207 as H

from . import test_record_blob_207_game as blob
from .test_dlc_new_store_207_game import _build, items
from .test_format3_207_storeinfo_game import GAME, NEW_ITEM, STORE, _row
from .test_match_207_game import lazies, table

__all__ = ["items"]

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

STOCK = "stock_data_list"
HELD = 4104             # a shop the DLC's copy holds too
RESTORED = 14305        # its only restore row is in shop 1, base game only
DROPS = 175001          # a drop set the DLC's copy doesn't hold
DROPS_HELD = 175127     # one it holds
LISTS = ("list_extend", "list_union", "list_merge")


def _lots(op: str, new: list, key: int = STORE, field: str = STOCK) -> dict:
    out = {"key": key, "op": op, "field": field, "new": new}
    if op == "list_merge":
        out["merge_key"] = "value.raw_q" if field == STOCK else "item_key"
    return out


def _drop(item: int, **kw) -> dict:
    return {"item_key": item, "rates": 1000, "min_value": 1, "max_value": 1,
            **kw}


def _after(stem: str, res: E.TableResult) -> tuple[C.Table, C.Table]:
    """The base table and the DLC's copy an Apply with ``res`` serves."""
    base, dlc = lazies(stem)
    *there, _t, _n, bad = E.replay_on(dlc, res.ops, "")
    assert not bad, bad
    got = []
    for lz, (body, header) in (
            (base, (res.new_body, res.new_header) if res.touched
             else table(stem)), (dlc, there)):
        got.append(C.frame_table(body, header, lz.table.fields,
                                 lz.table.frame.key_size, table=f"{stem}#t"))
    return got[0], got[1]


def _again(stem: str, res: E.TableResult) -> None:
    """The gate's build of the base table from the op log is the same."""
    batch = [E.BatchIntent(o["mod_id"], o["mod_name"], o["seq"],
                           E.intent_from_json(o["intent"]))
             for o in sorted((o for v in res.ops.values() for o in v
                              if not o.get("dlc")), key=lambda o: o["seq"])]
    got = E.build_table_207(f"{stem}.pabgb", *table(stem), batch)
    assert not got.refused
    assert (got.new_body, got.new_header) == (res.new_body, res.new_header)


def _rows(t: C.Table, key: int) -> list[C.Node]:
    i = [n for n, _d in t.fields].index("_stockDataList")
    return list(t.tree(key).children[i].children) if t.has(key) else []


def _sold(t: C.Table, key: int) -> list[int]:
    return [H._item(r) for r in _rows(t, key)]


@functools.lru_cache
def _drop_key() -> str:
    """Where a drop holds its item."""
    return E.N.new_element_spec(lazies("dropsetinfo")[0].layout,
                                "DropSetInfo", "DropSetInfo._list[]")["key"]


def _dropped(t: C.Table, key: int) -> list[int]:
    i = [n for n, _d in t.fields].index("_list")
    return [E.N._peek(e, _drop_key()) for e in t.tree(key)
            .children[i].children]


def _marked_twice(base: C.Table, dlc: C.Table) -> dict[int, list[int]]:
    """The items with two restore rows once the game has put the copy's
    shops in place of the base ones: it doesn't load its shops then."""
    out: dict[int, list[int]] = {}
    for t, keys in ((base, [r.key for r in base.records
                            if not dlc.has(r.key)]),
                    (dlc, [r.key for r in dlc.records])):
        for k in keys:
            for r in _rows(t, k):
                if int(r.child("m11").value):
                    out.setdefault(H._item(r), []).append(k)
    return {i: k for i, k in out.items() if len(k) > 1}


# -- restore rows ---------------------------------------------------------

@pytest.mark.parametrize("key", [STORE, HELD])
@pytest.mark.parametrize("op", LISTS)
def test_the_merged_shops_have_one_restore_row_an_item(items, op, key):
    only = min(items[1])
    res = _build("storeinfo", items, [_lots(op, [
        {**_row(RESTORED, store=key), "is_restore_item": 1},
        _row(only, store=key)], key)])
    assert not res.refused, res.refused
    base, dlc = _after("storeinfo", res)
    assert not _marked_twice(base, dlc)
    assert {RESTORED, only} <= set(_sold(dlc, key))
    assert any("is_restore_item" in n and "written as normal" in n
               for n in res.notes)


def test_a_dlc_row_isnt_a_second_restore_row(items):
    """The mark another mod gives the item in a shop only the base game
    has counts for a row that goes into the DLC's copy, whichever comes
    first; one a mod takes away doesn't."""
    own = sorted(items[1])[:2]
    whole = {"key": STORE, "op": "set", "field": STOCK, "new": [
        {**_row(NEW_ITEM), "is_restore_item": 1}]}
    both = [_lots("list_append", {**_row(own[0], store=HELD),
                                  "is_restore_item": 1}, HELD)]
    # (a DLC-only item can't be in a base shop, so the base item is
    # routed by a shop only the DLC has)
    base, dlc = lazies("storeinfo")
    alone = next(r.key for r in dlc.table.records
                 if not base.table.has(r.key) and _rows(dlc.table, r.key)
                 and H._runs(_rows(dlc.table, r.key)) in ("B", "BS")
                 and NEW_ITEM not in _sold(dlc.table, r.key))
    there = _lots("list_append", {**_row(NEW_ITEM, store=alone),
                                  "is_restore_item": 1}, alone)
    for mods in ([[whole], [there]], [[there], [whole]]):
        res = _build("storeinfo", items, *mods)
        assert not res.refused, res.refused
        assert not _marked_twice(*_after("storeinfo", res))
        assert any("in the DLC's copy" in n and "is_restore_item" in n
                   for n in res.notes), res.notes
    res = _build("storeinfo", items, both)
    assert not res.refused and not any("is_restore_item" in n
                                       for n in res.notes)
    _b, d = _after("storeinfo", res)
    assert int(_rows(d, HELD)[_sold(d, HELD).index(own[0])]
               .child("m11").value) == 1

    i = next(i for i, r in enumerate(_rows(base.table, 1))
             if H._item(r) == RESTORED and int(r.child("m11").value))
    res = _build("storeinfo", items, [
        {"key": 1, "op": "set", "field": f"{STOCK}[{i}].is_restore_item",
         "new": 0},
        _lots("list_append", {**_row(RESTORED, store=alone),
                              "is_restore_item": 1}, alone)])
    assert not res.refused, res.refused
    b, d = _after("storeinfo", res)
    assert not _marked_twice(b, d)
    assert int(_rows(d, alone)[_sold(d, alone).index(RESTORED)]
               .child("m11").value) == 1


# -- lists of both --------------------------------------------------------

@pytest.mark.parametrize("key", [STORE, HELD])
@pytest.mark.parametrize("op", LISTS)
def test_the_base_shop_gets_the_rows_of_its_own_items(items, op, key):
    a, b = sorted(items[1])[:2]
    res = _build("storeinfo", items, [_lots(op, [
        _row(a, store=key), _row(NEW_ITEM, store=key), _row(b, store=key)],
        key)])
    assert not res.refused, res.refused
    assert res.touched == {key} and res.written == {1: 1}
    base, dlc = _after("storeinfo", res)
    assert NEW_ITEM in _sold(base, key)
    assert not {a, b} & set(_sold(base, key))
    assert {a, b, NEW_ITEM} <= set(_sold(dlc, key))
    _again("storeinfo", res)


def test_a_whole_list_for_the_copy_alone_says_so(items):
    """A shop both tables hold takes a whole list with a DLC-only item in
    the copy only: the Apply says the base shop stays as it was."""
    only = min(items[1])
    lz, _dlc = lazies("storeinfo")
    was = _sold(lz.table, HELD)
    res = _build("storeinfo", items, [_lots("set", [
        _row(NEW_ITEM, store=HELD), _row(only, store=HELD)], HELD)])
    assert not res.refused, res.refused
    base, dlc = _after("storeinfo", res)
    assert _sold(base, HELD) == was
    assert set(_sold(dlc, HELD)) == {NEW_ITEM, only}
    assert any("'mod 1'" in n and "the DLC's copy" in n
               and "keeps its rows" in n for n in res.notes), res.notes


@pytest.mark.parametrize("key", [DROPS, DROPS_HELD])
@pytest.mark.parametrize("op", LISTS)
def test_the_base_set_gets_the_drops_of_its_own_items(items, op, key):
    a, b = sorted(items[1])[:2]
    res = _build("dropsetinfo", items, [
        _lots(op, [_drop(a), _drop(NEW_ITEM), _drop(b)], key, "_list")])
    assert not res.refused, res.refused
    base, dlc = _after("dropsetinfo", res)
    assert _dropped(base, key)[-1] == NEW_ITEM
    assert not {a, b} & set(_dropped(base, key))
    assert {a, b, NEW_ITEM} <= set(_dropped(dlc, key))
    _again("dropsetinfo", res)


@pytest.mark.parametrize("key", [DROPS, DROPS_HELD])
@pytest.mark.parametrize("op", LISTS)
def test_a_list_of_the_dlcs_drops_goes_into_the_copy(items, op, key):
    only = min(items[1])
    res = _build("dropsetinfo", items,
                 [_lots(op, [_drop(only)], key, "_list")])
    assert not res.refused, res.refused
    assert not res.touched
    _base, dlc = _after("dropsetinfo", res)
    assert only in _dropped(dlc, key)


def test_a_dlc_drop_is_inserted_before_the_same_drop(items):
    """The place is the base list's; in the copy it is before the same
    drop, wherever that is, and refused where it hasn't one."""
    only = min(items[1])
    res = _build("dropsetinfo", items, [
        {"key": DROPS, "op": "list_insert", "field": "_list", "index": 1,
         "new": _drop(only)}])
    assert not res.refused, res.refused
    base, dlc = _after("dropsetinfo", res)
    was = _dropped(base, DROPS)
    assert _dropped(dlc, DROPS) == [was[0], only, *was[1:]]


def test_a_change_after_a_split_list_finds_its_own_drop(items):
    """A drop the mod added with the DLC's ones is the same drop in both
    tables; one it can only count to in the copy is refused, not taken
    for the drop at that place in the base list."""
    a = min(items[1])
    n = len(_dropped(lazies("dropsetinfo")[0].table, DROPS))
    add = _lots("list_extend", [_drop(NEW_ITEM), _drop(a), _drop(1000001)],
                DROPS, "_list")

    def fix(i: int) -> dict:
        return {"key": DROPS, "op": "set", "field": f"_list[{i}].max_value",
                "new": 77}
    res = _build("dropsetinfo", items, [add, fix(n)])
    assert not res.refused, res.refused
    i = [k for k, _d in lazies("dropsetinfo")[0].table.fields].index("_list")
    for t in _after("dropsetinfo", res):
        at = _dropped(t, DROPS)
        for item, e in zip(at, t.tree(DROPS).children[i].children,
                           strict=True):
            assert ((77).to_bytes(8, "little") in e.encode()) \
                == (item == NEW_ITEM)
    for j in (n + 1, -1):
        res = _build("dropsetinfo", items, [add, fix(j)])
        ((bi, why),) = res.refused
        assert bi.seq == 1 and "the DLC's copy only" in why, why
    # another mod's numbers are its own
    res = _build("dropsetinfo", items, [add], [fix(-1)])
    assert not res.refused, res.refused


def test_numbers_after_a_row_of_the_dlcs(items):
    """The places before the DLC's row stay the mod's, also when it puts
    another row in before it; ``[*]`` says what it doesn't reach."""
    only = min(items[1])

    def at(i) -> dict:
        return {"key": STORE, "op": "set", "field": f"{STOCK}[{i}].raw_c",
                "new": 77}
    mod = [_lots("list_append", _row(only)),
           {**_lots("list_insert", _row(NEW_ITEM)), "index": 40}]
    res = _build("storeinfo", items, [*mod, at(40), at(41)])
    ((bi, why),) = res.refused
    assert bi.seq == 3 and "the DLC's copy only" in why
    for t in _after("storeinfo", res):
        assert [H._item(r) for r in _rows(t, STORE)
                if int(r.child("m3").value) == 77] == [NEW_ITEM]
    _again("storeinfo", res)
    res = _build("storeinfo", items, [*mod, at("*")])
    assert not res.refused, res.refused
    assert any("change to every element" in n for n in res.notes)
    _again("storeinfo", res)


def test_two_mods_with_one_row_of_the_dlcs(items):
    """The second mod's row isn't lost without a word."""
    only = min(items[1])
    res = _build("storeinfo", items, [_lots("list_append", _row(only))],
                 [_lots("list_append", _row(only, raw_c=9))])
    assert not res.refused, res.refused
    _base, dlc = _after("storeinfo", res)
    assert _sold(dlc, STORE).count(only) == 1
    (note,) = [n for n in res.notes if "wasn't added twice" in n]
    assert "'mod 2'" in note and str(only) in note


def test_a_dlc_drop_in_a_records_bytes(items):
    """A drop in a record given as bytes goes into the base game's list,
    whichever item it is for."""
    only = min(items[1])

    def change(f):
        blob._new_drop(f)
        v, _pre = blob._drop(f["_list"].children[-1])
        C.set_node(v.child("m0"), only)
        C.set_node(v.child("m1").child("value"), only)
    res = _build("dropsetinfo", items,
                 [blob._blob("dropsetinfo", DROPS, change)])
    assert not res.refused, res.refused
    base, dlc = _after("dropsetinfo", res)
    assert only in _dropped(base, DROPS) and not dlc.has(DROPS)


def test_a_whole_list_of_drops_says_how_to_add_the_dlcs(items):
    res = _build("dropsetinfo", items, [_lots(
        "set", [_drop(min(items[1]))], DROPS, "_list")])
    ((_bi, why),) = res.refused
    assert "list_append" in why


# -- in place -------------------------------------------------------------

def _whole(items, more: list) -> dict:
    """Shop 3101's rows with new amounts, and ``more``."""
    base, _dlc = lazies("storeinfo")
    rows = [{**_row(H._item(r), buy=int(r.child("m10").value),
                    sell=int(r.child("m9").value),
                    raw_c=int(r.child("m3").value) + 1),
             "is_restore_item": int(r.child("m11").value)}
            for r in _rows(base.table, STORE)]
    for r in rows:
        del r["sub_data"]
    return _lots("set", rows + more)


def test_in_place_leaves_out_what_only_adds_to_the_copy(items):
    """An in-place install writes no DLC copy: the row is left out by
    name, and the Apply isn't refused over it."""
    only = min(items[1])
    res = _build("storeinfo", items, [_whole(items, [_row(only)])],
                 in_place=True)
    assert not res.refused and res.shape == "same_size"
    assert any(str(only) in n and "wasn't added" in n for n in res.notes)
    assert IP.byte_patch_refusals(
        [{"game_file": "gamedata/storeinfo.pabgb", "changes": res.changes}],
        {}, lambda gf: True) == []
    for stem, it in (("storeinfo", _lots("list_append", _row(only))),
                     ("dropsetinfo",
                      _lots("list_append", _drop(only), DROPS, "_list"))):
        res = _build(stem, items, [it], in_place=True)
        ((_bi, why),) = res.refused
        assert "in-place" in why, why


@pytest.mark.parametrize("op", LISTS)
@pytest.mark.parametrize("stem, key", [("storeinfo", STORE),
                                       ("dropsetinfo", DROPS)])
def test_in_place_a_list_keeps_the_base_games_ones(items, op, stem, key):
    """Only the ones the copy would have to get the record for are left
    out, each by name, and a number counted past them is refused."""
    a, b = sorted(items[1])[:2]
    shop = stem == "storeinfo"
    new = [_row(i) if shop else _drop(i) for i in (NEW_ITEM, a, 1000001, b)]
    field = STOCK if shop else "_list"
    res = _build(stem, items, [_lots(op, new, key, field)], in_place=True)
    assert not res.refused, res.refused
    assert res.touched == {key} and not res.routes
    got = (_sold if shop else _dropped)(_after(stem, res)[0], key)
    assert {NEW_ITEM, 1000001} <= set(got) and not {a, b} & set(got)
    for i in (a, b):
        assert any("'mod 1'" in n and str(i) in n and "wasn't added" in n
                   and "in-place" in n for n in res.notes), res.notes
    _again(stem, res)
    if not shop:
        n = len(got) - 1        # where the mod counts item 1000001's
        res = _build(stem, items, [_lots(op, new, key, field), {
            "key": key, "op": "set", "field": f"_list[{n}].max_value",
            "new": 7}], in_place=True)
        assert len(res.refused) == 1, res.refused
    res = _build(stem, items, [_lots(op, [new[1], new[3]], key, field)],
                 in_place=True)
    assert len(res.refused) == 1 and not res.touched


@pytest.mark.parametrize("in_place", [False, True])
def test_the_in_place_apply_tells_the_build(items, tmp_path, in_place):
    from cdumm.engine.format3_apply import expand_format3_into_aggregated
    from cdumm.storage.database import Database
    db = Database(tmp_path / "t.db")
    db.initialize()
    src = tmp_path / "m.json"
    src.write_text(json.dumps({
        "modinfo": {"title": "M", "version": "1", "author": "t",
                    "description": "t"},
        "format": 3, "target": "storeinfo.pabgb",
        "intents": [_whole(items, [_row(min(items[1]))])]}),
        encoding="utf-8")
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, "
        "json_source) VALUES (1, 'M', 'paz', 1, 1, ?)", (str(src),))
    db.connection.commit()

    def extractor(t):
        try:
            return table(t.rsplit(".", 1)[0])
        except KeyError:
            return None
    agg: dict = {}
    try:
        expand_format3_into_aggregated(agg, {}, db, extractor, game_dir=GAME,
                                       in_place=in_place)
    finally:
        db.close()
    why = IP.byte_patch_refusals(
        [{"game_file": g, "changes": c} for g, c in agg.items()], {1: "M"},
        lambda gf: True)
    assert agg and bool(why) is not in_place
