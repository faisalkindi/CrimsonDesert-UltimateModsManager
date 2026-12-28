"""Rows and drops only the DLC's copy of a table can hold, for a record
the copy doesn't have, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only) with dlc_01. The records and items are picked from its tables.
"""
from __future__ import annotations

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import runtime_apply as ra
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_hooks_207 as H

from .test_format3_207_storeinfo_game import GAME, NEW_ITEM, STORE, _row
from .test_match_207_game import batch, lazies, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

STOCK = "stock_data_list"


@pytest.fixture(scope="module")
def items() -> tuple[set[int], set[int]]:
    """The base table's items, and those only the DLC has."""
    base, dlc = lazies("iteminfo")
    b = {r.key for r in base.table.records}
    return b, {r.key for r in dlc.table.records} - b


def _build(stem: str, items, *mods, **kw) -> E.TableResult:
    _base, dlc = lazies(stem)

    def keys():
        return items[0]
    keys.dlc_only = lambda: items[1]
    return E.build_table_207(
        f"{stem}.pabgb", *table(stem), batch(*mods), game="game 2.07.03",
        dlc_keys=lambda: {r.key for r in dlc.table.records},
        dlc_copies=lambda: [("dlc_01", *table(f"{stem}.dlc_01"))],
        item_keys=keys, **kw)


def _add(item: int, **kw) -> dict:
    return {"key": STORE, "op": "list_append", "field": STOCK,
            "new": {**_row(item), **kw}}


def _stock(lz, t, key: int) -> dict[int, C.Node]:
    i = lz.field_names().index("_stockDataList")
    return {H._item(r): r for r in t.tree(key).children[i].children}


def test_a_store_only_the_base_has_gets_the_dlcs_row(items):
    """The copy's store is the finished base store and the DLC's row, at
    its place in the merged table; nothing else in the copy moves."""
    base, dlc = lazies("storeinfo")
    assert not dlc.table.has(STORE)
    only = min(items[1])
    res = _build("storeinfo", items, [_add(NEW_ITEM), _add(only)],
                 [{"key": STORE, "op": "set", "field": f"{STOCK}[0].raw_c",
                   "new": 321}])
    assert not res.refused, res.refused
    first = next(iter(_stock(base, base.table, STORE)))
    new = C.frame_table(res.new_body, res.new_header, base.table.fields,
                        base.table.frame.key_size, table="storeinfo")
    here = _stock(base, new, STORE)
    assert NEW_ITEM in here and only not in here

    before = {r.key: r.ordinal for r in dlc.table.records}
    nb, nh, touched, _n, bad = E.replay_on(dlc, res.ops, "")
    assert not bad and touched == {STORE}
    got = C.frame_table(nb, nh, base.table.fields,
                        base.table.frame.key_size, table="storeinfo.dlc_01")
    there = _stock(base, got, STORE)
    assert set(there) == set(here) | {only}
    assert there[first].child("m3").value == 321
    nums = [r.ordinal for r in got.records]
    assert nums == sorted(set(nums))
    assert {r.key: r.ordinal for r in got.records if r.key != STORE} == before
    # every base store before it is before it in the merged table
    assert got.record(STORE).ordinal == C.merged_ordinal(
        base.table, lazies("storeinfo")[1].table, STORE)
    old = {r.key: (r.name, r.span) for r in lazies("storeinfo")[1]
           .table.records}
    body = table("storeinfo.dlc_01")[0]
    for r in got.records:
        if r.key != STORE:
            name, (o, n) = old[r.key]
            assert name == r.name
            assert nb[r.span[0]:sum(r.span)] == body[o:o + n]


def test_a_store_picked_by_a_match_gets_the_dlcs_row_too(items):
    base, _dlc = lazies("storeinfo")
    add = _add(min(items[1]))
    del add["key"]
    res = _build("storeinfo", items, [
        {**add, "match": {"_key": STORE}}])
    assert not res.refused, res.refused
    nb, nh, touched, _n, bad = E.replay_on(
        lazies("storeinfo")[1], res.ops, "")
    assert not bad and touched == {STORE}
    got = C.frame_table(nb, nh, base.table.fields,
                        base.table.frame.key_size, table="storeinfo.dlc_01")
    assert min(items[1]) in _stock(base, got, STORE)


def test_a_whole_list_goes_into_the_base_store_and_the_copy(items):
    """Without the DLC the player still gets the rows of the game's own
    items."""
    base, dlc = lazies("storeinfo")
    shared, own = items[0], items[1]
    had = _stock(base, base.table, STORE)
    new = [i for i in sorted(shared) if i not in had][:1]
    late = sorted(own)[:2]
    rows = [_add(i)["new"] for i in (*new, *late)]
    res = _build("storeinfo", items, [
        {"key": STORE, "op": "set", "field": "stock_data_list",
         "new": rows}])
    assert not res.refused, res.refused
    assert res.touched == {STORE}

    def stock(body, header, lz):
        t = C.frame_table(body, header, lz.table.fields,
                          lz.table.frame.key_size, table="storeinfo#t")
        return list(_stock(lz, t, STORE))

    assert stock(res.new_body, res.new_header, base) == new
    nb, nh, _t, _n, bad = E.replay_on(dlc, res.ops, "")
    assert not bad and stock(nb, nh, dlc) == new + late


def test_the_apply_serves_the_copys_new_store(items, monkeypatch):
    """``mirror_dlc_replays`` counts the record the copy gets as one it
    holds, and serves the copy's header with it."""
    only = min(items[1])
    res = _build("storeinfo", items, [_add(only)])
    assert not res.refused and not res.touched
    monkeypatch.setattr(ra, "table_write_refusals", lambda *a, **k: [])
    ops = [op for v in res.ops.values() for op in v]
    out = ra.mirror_dlc_replays(GAME, [], {"storeinfo": ops})
    assert not out.refusals, out.refusals
    assert len(out.entries) == 2


def test_no_place_no_record():
    base, dlc = lazies("dropsetinfo")
    held = {r.key for r in dlc.table.records}
    got = {}
    for r in base.table.records:
        if r.key not in held:
            try:
                got[r.key] = C.merged_ordinal(base.table, dlc.table, r.key)
            except C.CodecError as exc:
                assert "another order" in str(exc)
    assert len(set(got.values())) == len(got) > 0
    with pytest.raises(C.CodecError):
        C.merged_ordinal(base.table, dlc.table, next(iter(held)))
