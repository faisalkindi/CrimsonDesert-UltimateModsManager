"""Records given as bytes, and the small spellings beside them, on a
real game 2.07.0x and its dlc_01 copies.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every blob here is made in the test from the game's own record.
"""
from __future__ import annotations

import base64
import json
import struct

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import match_207 as M
from cdumm.engine import record_blob_207 as B
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_hooks_207 as H

from .test_format3_207_storeinfo_game import GAME, NEW_ITEM, STORE
from .test_match_207_game import build, lazies, replayed

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

BASKET = 1004237        # a fruit basket with one drop, 4 of it
OTHER = 1004238


def _fields(lz, key: int) -> list[C.Node]:
    rec = lz.table.record(key)
    return [C.decode_value(d, lz.table.vanilla_field(rec, i).encode())
            for i, (_n, d) in enumerate(lz.table.fields)]


def _amounts(node: C.Node) -> list[C.Node]:
    return [e.children[0].children[1].child("v").child("m1").child("pre")
            for e in node.children[1].children]


def _tail(key: int, change=None, **extra) -> dict:
    base, _dlc = lazies("gimmickinfo")
    names = base.field_names()
    fields = _fields(base, key)
    if change is not None:
        change({n: f for n, f in zip(names, fields, strict=True)})
    span = B.span_of("GimmickInfo", names, "tail._b64")
    return {"kind": "Raw", **extra, "_b64": B.to_text(
        b"".join(f.encode() for f in fields[slice(*span)]))}


def _double(f: dict[str, C.Node]) -> None:
    for pre in _amounts(f["_dropInfoDataList"]):
        for m in ("m6", "m7"):
            C.set_node(pre.child(m), 2 * pre.child(m).value)


def _after(stem: str, res: E.TableResult):
    base, _dlc = lazies(stem)
    return C.frame_table(res.new_body, res.new_header, base.table.fields,
                         base.table.frame.key_size, table=stem)


def _field(t, lz, key: int, name: str) -> C.Node:
    return t.tree(key).children[lz.field_names().index(name)]


# -- a gimmick's tail ---------------------------------------------------

def test_only_what_a_tail_changes_is_written():
    """Two mods on one gimmick: one gives its bytes with other amounts,
    the other sets a field those bytes hold too, and both stand."""
    base, _dlc = lazies("gimmickinfo")
    res = build("gimmickinfo",
                [{"key": BASKET, "op": "set", "field": "is_targetable",
                  "new": 1}],
                [{"key": BASKET, "op": "set", "field": "tail._b64",
                  "new": _tail(BASKET, _double)["_b64"]}])
    refused = [w for _b, w in res.refused]
    assert not refused, refused
    for t in (_after("gimmickinfo", res), replayed("gimmickinfo", res)[0]):
        lz = base
        tree = t.tree(BASKET)
        i = lz.field_names().index("_dropInfoDataList")
        assert [p.child("m6").value for p in _amounts(tree.children[i])] \
            == [8]
        assert _field(t, lz, BASKET, "_isTargetable").encode() == b"\1"


def test_a_match_on_a_tail_reads_the_games_own_bytes():
    was = _tail(BASKET)["_b64"]
    res = build("gimmickinfo", [
        {"match": {"tail._b64": was}, "op": "set", "field": "tail._b64",
         "new": _tail(BASKET, _double)["_b64"]}])
    assert not res.refused, res.refused
    assert BASKET in res.touched
    _after_it, touched = replayed("gimmickinfo", res)
    assert BASKET in touched


def test_a_match_on_a_tail_decodes_none_of_it():
    """Without a key it is held against all of the table's records: their
    bytes are compared, not read field by field (19 s of CPU time)."""
    base, _dlc = lazies("gimmickinfo")
    was, other = _tail(BASKET)["_b64"], _tail(OTHER)["_b64"]
    assert was != other
    m = M.Matcher(base, "game 2.07.03")

    def picks(want) -> set[int]:
        return {r.key for r in m.select(M.compile_match(
            {"tail._b64": want}))}
    every = {r.key for r in base.table.records}
    one, two = picks(was), picks(other)
    assert BASKET in one and OTHER in two and not one & two
    assert picks({"$in": [was, other]}) == one | two
    assert picks([was, other]) == one | two
    assert picks({"$ne": was}) == every - one
    assert picks({"$nin": [was, other]}) == every - one - two
    assert not picks(was[:-4])
    assert not m._fields and not m._values


def test_the_empty_list_an_export_shows_beside_the_bytes_is_checked():
    def empty(f):
        drops = f["_dropInfoDataList"].children[1]
        drops.children.clear()
        drops._touch()
    set_ = {"key": BASKET, "op": "set", "field": "tail"}
    ok = build("gimmickinfo", [
        {**set_, "new": _tail(BASKET, empty, drop_info_data_list=[])}])
    assert not ok.refused, ok.refused
    bad = build("gimmickinfo", [
        {**set_, "new": _tail(BASKET, drop_info_data_list=[])}])
    assert "both as bytes and by its parts" in bad.refused[0][1]


@pytest.mark.parametrize("data", ["AAAA", "not base64!"])
def test_bytes_that_are_no_record_are_refused(data):
    res = build("gimmickinfo", [{"key": BASKET, "op": "set",
                                 "field": "tail._b64", "new": data}])
    assert len(res.refused) == 1 and not res.touched


def test_a_whole_record_has_to_be_the_one_it_is_given_for():
    base, _dlc = lazies("gimmickinfo")
    rec = base.table.record(OTHER)
    whole = struct.pack("<I", len(rec.name)) + rec.name + \
        rec.key.to_bytes(base.table.frame.key_size, "little") + \
        b"".join(f.encode() for f in _fields(base, OTHER))
    new = base64.b64encode(whole).decode()
    res = build("gimmickinfo", [{"key": BASKET, "op": "set",
                                 "field": "_blob_b64", "new": new}])
    assert f"of record {OTHER}" in res.refused[0][1]
    same = build("gimmickinfo", [{"key": OTHER, "op": "set",
                                  "field": "_blob_b64", "new": new}])
    assert not same.refused and not same.touched
    assert any("changes nothing" in n for n in same.notes)


# -- a store as bytes ---------------------------------------------------

def _store(change) -> str:
    base, _dlc = lazies("storeinfo")
    rec = base.table.record(STORE)
    fields = _fields(base, STORE)
    change(fields[base.field_names().index("_stockDataList")])
    return base64.b64encode(
        struct.pack("<I", len(rec.name)) + rec.name
        + rec.key.to_bytes(base.table.frame.key_size, "little")
        + b"".join(f.encode() for f in fields)).decode()


def test_a_store_as_bytes_goes_through_the_stores_rules():
    """One row's amount, one row gone, one row added: the counts, places
    and save slots are the store's own, whatever the bytes say, and a row
    another mod adds stays."""
    base, _dlc = lazies("storeinfo")
    i = base.field_names().index("_stockDataList")
    rows = _fields(base, STORE)[i].children
    items = [H._item(r) for r in rows]

    def change(stock):
        C.set_node(stock.children[0].child("m3"), 999)
        src = next(r for r in stock.children
                   if len(r.child("m15").children) == 1)
        new = C.decode_value(src.desc, src.encode())
        for n in list(_numbers(new, H._item(src))):
            C.set_node(n, NEW_ITEM)
        del stock.children[2]
        new.parent = stock
        stock.children.append(new)
        stock._touch()
    other = {"key": STORE, "op": "set",
             "field": "stock_data_list[3].raw_c", "new": 77}
    res = build("storeinfo", [other],
                [{"key": STORE, "op": "set", "field": "_blob_b64",
                  "new": _store(change)}], item_keys=None)
    assert not res.refused, res.refused
    got = _after("storeinfo", res).tree(STORE).children[i].children
    assert [H._item(r) for r in got] == \
        [items[0], items[1], *items[3:], NEW_ITEM]
    assert got[0].child("m3").value == 999
    assert got[2].child("m3").value == 77


def _numbers(n: C.Node, value: int):
    if n.children is None:
        if n.kind == C.INT and n.value == value:
            yield n
        return
    for c in n.children:
        yield from _numbers(c, value)


# -- a record's bytes beside other changes ------------------------------

DROPS = 175001          # drops of items 30010, 103, 1000974 and 795052
CHILDREN = 1000350      # 2 child interactions, 30 in the DLC's copy
GROUP = 17177           # 93 items, 111 in the DLC's copy


def _blob(stem: str, key: int, change) -> dict:
    """The game's record ``key`` as a mod's bytes, after ``change``."""
    base, _dlc = lazies(stem)
    rec = base.table.record(key)
    fields = dict(zip(base.field_names(), _fields(base, key), strict=True))
    change(fields)
    data = struct.pack("<I", len(rec.name)) + rec.name + \
        key.to_bytes(base.table.frame.key_size, "little") + \
        b"".join(f.encode() for f in fields.values())
    return {"key": key, "op": "set", "field": "_blob_b64",
            "new": base64.b64encode(data).decode()}


def _put(lst: C.Node, data: bytes, at: int | None = None) -> C.Node:
    new = C.decode_value(lst.plan[1], data)
    new.parent = lst
    lst.children.insert(len(lst.children) if at is None else at, new)
    lst._touch()
    return new


def _cut(lst: C.Node, at: int) -> C.Node:
    lst._touch()
    return lst.children.pop(at)


def _drop(e: C.Node) -> tuple[C.Node, C.Node]:
    """A drop's item, and the amounts and rates beside it."""
    v = e.child("m0").child("v").child("value").child("v")
    return v, v.child("m1").child("pre")


def _new_drop(f: dict[str, C.Node], at: int | None = None) -> None:
    lst = f["_list"]
    v, _pre = _drop(_put(lst, lst.children[0].encode(), at))
    C.set_node(v.child("m0"), NEW_ITEM)
    C.set_node(v.child("m1").child("value"), NEW_ITEM)


def _drops(node: C.Node) -> list[tuple[int, int]]:
    """(item, highest amount) of each drop."""
    return [(_drop(e)[0].child("m0").value, _drop(e)[1].child("m7").value)
            for e in node.children]


def _tables(stem: str, res: E.TableResult):
    """The base table after an Apply, and the DLC's copy."""
    assert not res.refused, res.refused
    return _after(stem, res), replayed(stem, res)[0]


MAX_99 = {"key": DROPS, "op": "set", "field": "drops[1].max_value",
          "new": 99}


@pytest.mark.parametrize("bytes_last", [True, False])
def test_two_mods_change_one_shop_row(bytes_last):
    """One mod's price in a row given as bytes, another's amount in the
    same row: both stand, in either order."""
    base, _dlc = lazies("storeinfo")
    i = base.field_names().index("_stockDataList")
    mods = [[{"key": STORE, "op": "set", "new": 77,
              "field": "stock_data_list[0].raw_c"}],
            [_blob("storeinfo", STORE, lambda f: C.set_node(
                f["_stockDataList"].children[0].child("m1"), 2000000))]]
    res = build("storeinfo", *(mods if bytes_last else mods[::-1]))
    assert not res.refused, res.refused
    row = _after("storeinfo", res).tree(STORE).children[i].children[0]
    assert (row.child("m1").value, row.child("m3").value) == (2000000, 77)


@pytest.mark.parametrize("bytes_last", [True, False])
@pytest.mark.parametrize("at", [None, 0, 2])
def test_an_added_drop_leaves_the_other_drops_alone(bytes_last, at):
    base, _dlc = lazies("dropsetinfo")
    was = _drops(_fields(base, DROPS)[base.field_names().index("_list")])
    mods = [[MAX_99], [_blob("dropsetinfo", DROPS,
                             lambda f: _new_drop(f, at))]]
    res = build("dropsetinfo", *(mods if bytes_last else mods[::-1]))
    assert not res.refused, res.refused
    want = [was[0], (103, 99), *was[2:]]
    want.insert(len(want) if at is None else at, (NEW_ITEM, was[0][1]))
    assert _drops(_field(_after("dropsetinfo", res), base, DROPS,
                         "_list")) == want


@pytest.mark.parametrize("bytes_last", [True, False])
def test_a_drop_swapped_for_one_at_the_end(bytes_last):
    """As many drops as before, but not the same ones: another mod's
    ``drops[1]`` is still the drop of item 103."""
    base, _dlc = lazies("dropsetinfo")

    def turn(f):
        _new_drop(f)
        _cut(f["_list"], 0)
    mods = [[MAX_99], [_blob("dropsetinfo", DROPS, turn)]]
    res = build("dropsetinfo", *(mods if bytes_last else mods[::-1]))
    assert not res.refused, res.refused
    got = _drops(_field(_after("dropsetinfo", res), base, DROPS, "_list"))
    assert [i for i, _n in got] == [103, 1000974, 795052, NEW_ITEM]
    assert dict(got)[103] == 99 and dict(got)[1000974] != 99


def test_a_drop_moved_and_changed_keeps_another_mods_change():
    """The bytes put the drop of 103 last with another lowest amount."""
    base, _dlc = lazies("dropsetinfo")

    def move(f):
        e = _cut(f["_list"], 1)
        C.set_node(_drop(e)[1].child("m6"), 2)
        _put(f["_list"], e.encode())
    res = build("dropsetinfo", [MAX_99],
                [_blob("dropsetinfo", DROPS, move)])
    assert not res.refused, res.refused
    lst = _field(_after("dropsetinfo", res), base, DROPS, "_list")
    assert [i for i, _n in _drops(lst)] == [30010, 1000974, 795052, 103]
    pre = _drop(lst.children[3])[1]
    assert (pre.child("m6").value, pre.child("m7").value) == (2, 99)


def test_a_drop_the_bytes_leave_out_says_whose_change_goes_with_it():
    res = build("dropsetinfo", [MAX_99],
                [_blob("dropsetinfo", DROPS, lambda f: _cut(f["_list"], 1))])
    assert not res.refused, res.refused
    assert any("'mod 2'" in n and "'mod 1'" in n for n in res.notes), \
        res.notes
    # the other way round, the change has no drop to go to
    res = build("dropsetinfo",
                [_blob("dropsetinfo", DROPS, lambda f: _cut(f["_list"], 1))],
                [MAX_99])
    assert [w for _b, w in res.refused] == \
        ["element 1 was removed by 'mod 1'"]


def test_the_drop_two_mods_add_goes_in_once():
    base, _dlc = lazies("dropsetinfo")
    add = _blob("dropsetinfo", DROPS, _new_drop)
    res = build("dropsetinfo", [add], [add])
    assert not res.refused, res.refused
    got = _drops(_field(_after("dropsetinfo", res), base, DROPS, "_list"))
    assert [i for i, _n in got].count(NEW_ITEM) == 1 and len(got) == 5


def test_a_drop_given_by_name_and_in_the_bytes_goes_in_once():
    base, _dlc = lazies("dropsetinfo")
    drop = {"key": DROPS, "op": "list_append", "field": "drops",
            "new": {"item_key": NEW_ITEM, "rates": 1000, "min_value": 1,
                    "max_value": 1}}
    res = build("dropsetinfo", [drop])
    assert not res.refused, res.refused
    made = _field(_after("dropsetinfo", res), base, DROPS,
                  "_list").children[-1].encode()
    same = _blob("dropsetinfo", DROPS, lambda f: _put(f["_list"], made))
    for mod in ([drop, same], [same, drop]):
        res = build("dropsetinfo", mod)
        assert not res.refused, res.refused
        assert len(_field(_after("dropsetinfo", res), base, DROPS,
                          "_list").children) == 5


def test_a_drop_goes_between_the_ones_that_are_left():
    """The bytes put one before the third drop, which another mod takes
    out: it goes before the next one. The runtime gate builds the same
    from the op log."""
    base, _dlc = lazies("dropsetinfo")
    res = build("dropsetinfo",
                [{"key": DROPS, "op": "list_remove", "field": "drops",
                  "index": 2}],
                [_blob("dropsetinfo", DROPS, lambda f: _new_drop(f, 2))])
    assert not res.refused, res.refused
    got = _drops(_field(_after("dropsetinfo", res), base, DROPS, "_list"))
    assert [i for i, _n in got] == [30010, 103, NEW_ITEM, 795052]
    again = E.build_table_207(
        "dropsetinfo.pabgb", base.table.body, base.table.header,
        [E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                       E.intent_from_json(json.loads(json.dumps(
                           op["intent"])))) for op in res.ops[DROPS]],
        game="game 2.07.03")
    assert not again.refused and again.new_body == res.new_body


@pytest.mark.parametrize("bytes_last", [True, False])
def test_an_added_drop_of_a_gimmicks_tail(bytes_last):
    def more(f):
        lst = f["_dropInfoDataList"].children[1]
        _put(lst, lst.children[0].encode())
    mods = [[{"key": BASKET, "op": "set", "new": 40,
              "field": "tail.drop_info_data_list[0].max_value"}],
            [{"key": BASKET, "op": "set", "field": "tail._b64",
              "new": _tail(BASKET, more)["_b64"]}]]
    res = build("gimmickinfo", *(mods if bytes_last else mods[::-1]))
    base, _dlc = lazies("gimmickinfo")
    for t in _tables("gimmickinfo", res):
        got = [p.child("m7").value for p in _amounts(
            _field(t, base, BASKET, "_dropInfoDataList"))]
        assert sorted(got) == [4, 40]


@pytest.mark.parametrize("bytes_last", [True, False])
def test_an_added_value_leaves_the_values_of_the_others(bytes_last):
    """On the base table, and on the DLC's copy with the 28 more of its
    own."""
    base, dlc = lazies("interactioninfo")
    name = "_childInteractionInfoList"
    was = [[c.value for c in _field(z.table, base, CHILDREN, name).children]
           for z in (base, dlc)]
    mods = [[{"key": CHILDREN, "op": "list_append", "new": 1000352,
              "field": "child_interaction_info_list"}],
            [_blob("interactioninfo", CHILDREN, lambda f: _put(
                f[name], struct.pack("<I", 1000351)))]]
    res = build("interactioninfo", *(mods if bytes_last else mods[::-1]))
    for t, had in zip(_tables("interactioninfo", res), was, strict=True):
        now = [c.value for c in _field(t, base, CHILDREN, name).children]
        assert now[:len(had)] == had
        assert sorted(now[len(had):]) == [1000351, 1000352]


def test_the_dlcs_copy_keeps_the_items_only_it_has():
    base, dlc = lazies("itemgroupinfo")
    name = "_itemInfoList"
    was = [[c.value for c in _field(z.table, base, GROUP, name).children]
           for z in (base, dlc)]
    assert len(was[0]) < len(was[1])

    def change(f):
        _cut(f[name], 0)
        _put(f[name], struct.pack("<I", NEW_ITEM))
    res = build("itemgroupinfo", [_blob("itemgroupinfo", GROUP, change)])
    for t, had in zip(_tables("itemgroupinfo", res), was, strict=True):
        now = [c.value for c in _field(t, base, GROUP, name).children]
        had = list(had)
        had.remove(was[0][0])
        assert now == [*had, NEW_ITEM]


@pytest.mark.parametrize("stem, key, name, item", [
    ("itemgroupinfo", GROUP, "_itemInfoList", NEW_ITEM),
    ("interactioninfo", CHILDREN, "_childInteractionInfoList", 1000351)])
def test_a_value_put_in_the_middle_stays_between_its_two(stem, key, name,
                                                         item):
    """In both tables; and the Apply can keep the changes as JSON."""
    base, dlc = lazies(stem)
    was = [[c.value for c in _field(z.table, base, key, name).children]
           for z in (base, dlc)]
    res = build(stem, [_blob(stem, key, lambda f: _put(
        f[name], struct.pack("<I", item), 1))])
    json.dumps(res.changes)
    for t, had in zip(_tables(stem, res), was, strict=True):
        now = [c.value for c in _field(t, base, key, name).children]
        # (after the one before it, where the copy lacks the next one)
        at = had.index(was[0][1]) if was[0][1] in had else \
            had.index(was[0][0]) + 1
        assert now == [*had[:at], item, *had[at:]]


def test_a_value_the_bytes_move_moves_in_both_tables():
    base, dlc = lazies("itemgroupinfo")
    name = "_itemInfoList"
    was = [[c.value for c in _field(z.table, base, GROUP, name).children]
           for z in (base, dlc)]
    one, after = was[0][0], was[0][3]
    res = build("itemgroupinfo", [_blob("itemgroupinfo", GROUP, lambda f: _put(
        f[name], _cut(f[name], 0).encode(), 2))])
    json.dumps(res.changes)
    for t, had in zip(_tables("itemgroupinfo", res), was, strict=True):
        now = [c.value for c in _field(t, base, GROUP, name).children]
        want = [v for v in had if v != one]
        want.insert(want.index(after), one)
        assert now == want


def _turned(item: int, at: int = 1):
    """The drop at ``at`` made one of another item."""
    def change(f):
        v, _pre = _drop(f["_list"].children[at])
        C.set_node(v.child("m0"), item)
        C.set_node(v.child("m1").child("value"), item)
        f["_list"]._touch()
    return change


def test_the_later_of_two_that_put_another_in_one_place_counts():
    """Both mods' bytes make another drop of the one of item 103: the
    list has the later one's in its place, and the Apply says whose went.
    The gate builds the same from the op log."""
    base, _dlc = lazies("dropsetinfo")
    a, b = (_blob("dropsetinfo", DROPS, _turned(i))
            for i in (NEW_ITEM, 1000001))
    for one, two, kept in ((a, b, 1000001), (b, a, NEW_ITEM)):
        res = build("dropsetinfo", [one], [two])
        assert not res.refused, res.refused
        got = _drops(_field(_after("dropsetinfo", res), base, DROPS,
                            "_list"))
        assert [i for i, _n in got] == [30010, kept, 1000974, 795052]
        assert any("'mod 2'" in n and "'mod 1'" in n and "is lost" in n
                   for n in res.notes), res.notes
        again = E.build_table_207(
            "dropsetinfo.pabgb", base.table.body, base.table.header,
            [E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                           E.intent_from_json(json.loads(json.dumps(
                               op["intent"])))) for op in res.ops[DROPS]],
            game="game 2.07.03")
        assert not again.refused and again.new_body == res.new_body
    # a third one, and the same one twice
    res = build("dropsetinfo", [a], [b], [a], [a])
    got = _drops(_field(_after("dropsetinfo", res), base, DROPS, "_list"))
    assert [i for i, _n in got] == [30010, NEW_ITEM, 1000974, 795052]


def test_the_later_one_counts_in_the_dlcs_copy_too():
    base, dlc = lazies("itemgroupinfo")
    name = "_itemInfoList"
    was = [[c.value for c in _field(z.table, base, GROUP, name).children]
           for z in (base, dlc)]
    old = was[0][1]

    def turn(item):
        def change(f):
            _cut(f[name], 1)
            _put(f[name], struct.pack("<I", item), 1)
        return _blob("itemgroupinfo", GROUP, change)
    res = build("itemgroupinfo", [turn(NEW_ITEM)], [turn(1000001)])
    for t, had in zip(_tables("itemgroupinfo", res), was, strict=True):
        now = [c.value for c in _field(t, base, GROUP, name).children]
        assert sorted(now) == sorted(
            [*(v for v in had if v != old), 1000001])
        assert now[now.index(1000001) - 1] == was[0][0]


def test_two_that_put_more_than_one_in_a_place_are_said():
    """One drop taken out and two put in: which one stands for it isn't
    known, so all stay, and the Apply says so."""
    base, _dlc = lazies("dropsetinfo")

    def two(a, b):
        def change(f):
            lst = f["_list"]
            _put(lst, lst.children[1].encode(), 2)
            _turned(a, 1)(f)
            _turned(b, 2)(f)
        return _blob("dropsetinfo", DROPS, change)
    res = build("dropsetinfo", [two(NEW_ITEM, 1000001)],
                [two(1000101, 1000002)])
    assert not res.refused, res.refused
    assert len(_drops(_field(_after("dropsetinfo", res), base, DROPS,
                             "_list"))) == 7
    assert any("'mod 1'" in n and "'mod 2'" in n and "both" in n
               for n in res.notes), res.notes


def _copys_bytes(stem: str, key: int, change=None) -> dict:
    """The DLC's own record ``key`` as a mod's bytes, after ``change``."""
    base, dlc = lazies(stem)
    rec = dlc.table.record(key)
    fields = dict(zip(base.field_names(), _fields(dlc, key), strict=True))
    if change is not None:
        change(fields)
    data = struct.pack("<I", len(rec.name)) + rec.name + \
        key.to_bytes(base.table.frame.key_size, "little") + \
        b"".join(f.encode() for f in fields.values())
    return {"key": key, "op": "set", "field": "_blob_b64",
            "new": base64.b64encode(data).decode()}


def _own(stem: str, key: int, name: str) -> tuple[list[bytes], list[bytes]]:
    """The elements of the list in the base table and in the copy."""
    base, dlc = lazies(stem)
    a, b = ([e.encode() for e in _field(z.table, base, key, name).children]
            for z in (base, dlc))
    return a, b


@pytest.mark.parametrize("stem, key", [
    ("itemgroupinfo", GROUP), ("dropsetinfo", 175084),
    ("questinfo", 1001217)])
def test_the_copys_own_bytes_leave_the_copy_as_it_is(stem, key):
    """What the DLC's copy has more than the base record isn't put into
    the copy a second time."""
    _base, dlc = lazies(stem)
    was = b"".join(f.encode() for f in _fields(dlc, key))
    now, copy = _tables(stem, build(stem, [_copys_bytes(stem, key)]))
    assert copy.tree(key).encode() == was == now.tree(key).encode()


@pytest.mark.parametrize("stem, key, name", [
    ("itemgroupinfo", GROUP, "_itemInfoList"),
    ("dropsetinfo", 175084, "_list"),
    ("questinfo", 1001217, None)])
def test_an_element_the_copy_has_goes_into_the_base_list_only(stem, key,
                                                              name):
    base, dlc = lazies(stem)
    if name is None:
        name = next(n for n, f in zip(base.field_names(), _fields(dlc, key),
                                      strict=True)
                    if f.kind == C.LIST
                    and len(f.children) > len(_own(stem, key, n)[0]))
    had, has = _own(stem, key, name)
    more = next(e for e in has if e not in had)
    res = build(stem, [_blob(stem, key, lambda f: _put(f[name], more))])
    for t, want in zip(_tables(stem, res), ([*had, more], has), strict=True):
        assert [e.encode() for e in _field(t, base, key, name).children] \
            == want
    # twice is once more than the copy has it
    res = build(stem, [_blob(stem, key, lambda f: (
        _put(f[name], more), _put(f[name], more)))])
    got = [e.encode() for e in _field(_tables(stem, res)[1], base, key,
                                      name).children]
    assert got.count(more) == 2 and len(got) == len(has) + 1


def test_the_drop_the_copy_has_takes_the_amount_the_bytes_give():
    """And what the mod adds beside it goes in once. A later mod's bytes
    can put their own in, and the copy keeps the drop."""
    base, dlc = lazies("dropsetinfo")
    key = 175084
    was = _drops(_field(dlc.table, base, key, "_list"))

    def change(f):
        C.set_node(_drop(f["_list"].children[-1])[1].child("m7"), 77)
        _new_drop(f)
    mod = _copys_bytes("dropsetinfo", key, change)
    for mods in ([[mod]], [[mod], [mod]]):
        res = build("dropsetinfo", *mods)
        for t in _tables("dropsetinfo", res):
            assert _drops(_field(t, base, key, "_list")) == [
                *was[:-1], (was[-1][0], 77), (NEW_ITEM, was[0][1])]
    # the mod's own change to it, by the place it has in the mod's list
    res = build("dropsetinfo", [mod, {
        "key": key, "op": "set", "field": f"drops[{len(was) - 1}].max_value",
        "new": 88}])
    for t in _tables("dropsetinfo", res):
        assert _drops(_field(t, base, key, "_list"))[len(was) - 1][1] == 88

    def swap(item):
        def turn(f):
            _turned(item, 0)(f)
        return _blob("dropsetinfo", key, turn)
    res = build("dropsetinfo", [swap(was[-1][0])], [swap(NEW_ITEM)])
    now, copy = _tables("dropsetinfo", res)
    ids = [i for i, _n in was]
    assert [i for i, _n in _drops(_field(now, base, key, "_list"))] == \
        [NEW_ITEM, *ids[1:-1]]
    assert [i for i, _n in _drops(_field(copy, base, key, "_list"))] == \
        [NEW_ITEM, *ids[1:]]


def test_the_copys_drop_that_loses_a_mods_change_is_said():
    """One mod changes the drop only the copy has, a later one's bytes
    give it another amount."""
    base, dlc = lazies("dropsetinfo")
    key = 175084
    item = _drops(_field(dlc.table, base, key, "_list"))[-1][0]
    res = build("dropsetinfo", [{
        "key": key, "op": "list_set", "field": "drops",
        "where": {"item_key": item, "dlc": True}, "new": {"max_value": 9}}],
        [_copys_bytes("dropsetinfo", key, lambda f: C.set_node(
            _drop(f["_list"].children[-1])[1].child("m7"), 77))])
    _now, copy = _tables("dropsetinfo", res)
    assert _drops(_field(copy, base, key, "_list"))[-1] == (item, 77)
    assert any("'mod 1'" in n and "'mod 2'" in n and "is lost" in n
               for n in res.notes), res.notes


@pytest.mark.parametrize("stem", ["itemgroupinfo", "dropsetinfo",
                                  "questinfo"])
def test_the_bytes_of_a_record_only_the_dlc_has(stem):
    base, dlc = lazies(stem)
    key = next(r.key for r in dlc.table.records if not base.table.has(r.key))
    want: list[bytes] = []

    def change(f):
        n = f["_isBlocked"]
        C.set_node(n, n.value ^ 1)
        want.append(b"".join(x.encode() for x in f.values()))
    res = build(stem, [_copys_bytes(stem, key, change)])
    assert not res.refused, res.refused
    assert not res.touched and res.written == {1: 1}
    assert replayed(stem, res)[0].table.tree(key).encode() == want[0]
    assert any("_isBlocked" in n for n in res.notes), res.notes
    # another record's bytes are still refused
    bad = _copys_bytes(stem, key)
    bad["new"] = "AAAA"
    res = build(stem, [bad])
    assert "name and key" in res.refused[0][1] and not res.ops


@pytest.mark.parametrize("turn", [False, True])
def test_a_value_by_name_in_a_drop_the_mods_own_bytes_leave_out(turn):
    """The mod says two things about one drop: neither is written."""
    held = _blob("dropsetinfo", DROPS, _turned(NEW_ITEM) if turn else
                 lambda f: _cut(f["_list"], 1))
    res = build("dropsetinfo", [MAX_99, held])
    assert len(res.refused) == 2 and not res.touched, res.refused
    assert all("leave out" in w and "99" in w for _b, w in res.refused)
    # the value the game has is no other one
    base, _dlc = lazies("dropsetinfo")
    was = _drops(_field(base.table, base, DROPS, "_list"))[1][1]
    assert not build("dropsetinfo", [{**MAX_99, "new": was},
                                     held]).refused


SHOP_HELD = 4104        # a shop the DLC's copy holds too


@pytest.mark.parametrize("key", [STORE, SHOP_HELD])
def test_a_price_by_name_in_a_row_the_mods_own_bytes_leave_out(key):
    res = build("storeinfo", [
        {"key": key, "op": "set", "field": "stock_data_list[0].raw_c",
         "new": 77},
        _blob("storeinfo", key, lambda f: _cut(f["_stockDataList"], 0))])
    assert len(res.refused) == 2 and not res.touched, res.refused
    assert all("leave out" in w and "77" in w for _b, w in res.refused)


@pytest.mark.parametrize("by_name", [True, False])
@pytest.mark.parametrize("key", [STORE, SHOP_HELD])
def test_a_shop_row_two_mods_take_out(key, by_name):
    """The rest of the later mod's bytes is written; one that changes the
    row is refused by the name of the mod that took it out."""
    base, _dlc = lazies("storeinfo")
    rows = _field(base.table, base, key, "_stockDataList").children
    ids = [H._item(r) for r in rows]
    first = {"key": key, "op": "list_remove", "field": "stock_data_list",
             "index": 0} if by_name else \
        _blob("storeinfo", key, lambda f: _cut(f["_stockDataList"], 0))

    def both(f):
        _cut(f["_stockDataList"], 0)
        C.set_node(f["_stockDataList"].children[0].child("m3"), 9)
    res = build("storeinfo", [first], [_blob("storeinfo", key, both)])
    for t in _tables("storeinfo", res)[:1 + (key != STORE)]:
        got = _field(t, base, key, "_stockDataList").children
        assert ids[0] not in [H._item(r) for r in got]
        assert next(r.child("m3").value for r in got
                    if H._item(r) == ids[1]) == 9
    assert any("already removed by 'mod 1'" in n and str(ids[0]) in n
               for n in res.notes), res.notes
    res = build("storeinfo", [first], [_blob(
        "storeinfo", key, lambda f: C.set_node(
            f["_stockDataList"].children[0].child("m3"), 9))])
    (_b, why), = res.refused
    assert "'mod 1'" in why and str(ids[0]) in why


@pytest.mark.parametrize("bytes_last", [True, False])
@pytest.mark.parametrize("key", [STORE, SHOP_HELD])
@pytest.mark.parametrize("how", ["set", "where", "row", "list"])
def test_a_rows_price_by_name_and_another_in_the_bytes(how, key, bytes_last):
    """One mod's two prices for one row: neither is written, as with any
    other value. The same one twice is one price."""
    base, _dlc = lazies("storeinfo")
    i = base.field_names().index("_stockDataList")
    row = _fields(base, key)[i].children[0]
    hid = (H._item(row), H._side(row))
    sides = {"flag_b": row.child("m9").value,
             "flag_c": row.child("m10").value}
    whole = {**sides, "lookup_a": key, "value": {
        "raw_q": hid[0], "payload": {"type": "Disc0", "body": hid[0]}}}

    def named(v: int) -> dict:
        it = {"key": key, "field": "stock_data_list"}
        if how == "set":
            return {**it, "op": "set", "new": v,
                    "field": "stock_data_list[0].raw_a"}
        if how == "list":
            rows = [{"lookup_a": key, "flag_b": r.child("m9").value,
                     "flag_c": r.child("m10").value,
                     "raw_a": r.child("m1").value,
                     "value": {"raw_q": H._item(r), "payload": {
                         "type": "Disc0", "body": H._item(r)}}}
                    for r in _fields(base, key)[i].children]
            rows[0]["raw_a"] = v
            return {**it, "op": "set", "new": rows}
        return {**it, "op": "list_set", "where": {
            "item_key": hid[0], **sides},
            "new": {**(whole if how == "row" else {}), "raw_a": v}}
    held = _blob("storeinfo", key, lambda f: C.set_node(
        f["_stockDataList"].children[0].child("m1"), 2000000))
    for v, bad in ((3000000, 2), (2000000, 0)):
        mod = [named(v), held]
        res = build("storeinfo", mod if bytes_last else mod[::-1])
        assert len(res.refused) == bad, res.refused
        assert all("two values" in w for _b, w in res.refused)
        if bad:
            assert not res.touched
        else:
            for t in _tables("storeinfo", res)[:1 + (key != STORE)]:
                got = [r.child("m1").value for r in _field(
                    t, base, key, "_stockDataList").children
                    if H._item(r) == hid[0]]
                assert 2000000 in got
    # another mod's price is another matter: the later one counts
    res = build("storeinfo", [named(3000000)], [held])
    assert not res.refused, res.refused


def _roll(n: int, more=None):
    def change(f):
        C.set_node(f["_dropRollCount"], n)
        if more is not None:
            C.set_node(_drop(f["_list"].children[1])[1].child("m7"), more)
    return change


@pytest.mark.parametrize("bytes_last", [True, False])
@pytest.mark.parametrize("spelled", ["drop_roll_count", "_dropRollCount"])
def test_a_value_by_name_and_the_same_one_in_the_bytes(spelled, bytes_last):
    """The two say the same, so nothing is in doubt; two different values
    are refused as ever, whichever of its names the field is given by."""
    base, _dlc = lazies("dropsetinfo")
    by_name = [{"key": DROPS, "op": "set", "field": spelled,
                "new": 3}, {**MAX_99, "new": 50}]
    mod = [*by_name, _blob("dropsetinfo", DROPS, _roll(3, 50))]
    res = build("dropsetinfo", mod if bytes_last else mod[::-1])
    assert not res.refused, res.refused
    t = _after("dropsetinfo", res)
    assert C.to_py(_field(t, base, DROPS, "_dropRollCount")) == 3
    assert _drops(_field(t, base, DROPS, "_list"))[1] == (103, 50)
    mod = [by_name[0], _blob("dropsetinfo", DROPS, _roll(4))]
    res = build("dropsetinfo", mod if bytes_last else mod[::-1])
    assert len(res.refused) == 2 and not res.touched
    assert all("two values" in w for _b, w in res.refused)


def _ints(t, base, key: int, name: str) -> list[int]:
    return [c.value for c in _field(t, base, key, name).children]


def _values(name: str, now: list[int]):
    """Makes the numbers of plain list ``name`` be ``now``."""
    def change(f):
        lst = f[name]
        lst.children[:] = [C.decode_value(lst.plan[1], v.to_bytes(
            len(lst.children[0].encode()), "little")) for v in now]
        for c in lst.children:
            c.parent = lst
        lst._touch()
    return change


@pytest.mark.parametrize("bytes_last", [True, False])
@pytest.mark.parametrize("stem, key, by, name, at, new", [
    ("itemgroupinfo", 18171, "item_info_list", "_itemInfoList", 3, 1003828),
    ("questinfo", 1000390, "stage_list", "_stageList", 0, 1001987)])
def test_a_value_that_says_what_the_element_is_given_both_ways(
        stem, key, by, name, at, new, bytes_last):
    """The bytes put another element in that place, for its value is what
    it is. By name it is the same change."""
    base, _dlc = lazies(stem)
    lst = _fields(base, key)[base.field_names().index(name)]
    want = [c.value for c in lst.children]
    want[at] = new
    by_name = {"key": key, "op": "set", "field": f"{by}[{at}]", "new": new}
    mod = [by_name, _blob(stem, key, _values(name, want))]
    res = build(stem, mod if bytes_last else mod[::-1])
    assert not res.refused, res.refused
    for t in _tables(stem, res):
        got = _ints(t, base, key, name)
        assert got.count(new) == 1 and lst.children[at].value not in got
    mod[0] = {**by_name, "new": new + 1}
    if bytes_last:      # (after the bytes a name counts the list they left)
        res = build(stem, mod)
        assert len(res.refused) == 2 and not res.touched
        assert all("neither is written" in w for _b, w in res.refused)


def test_a_drops_item_given_both_ways():
    base, _dlc = lazies("dropsetinfo")
    by_name = {"key": DROPS, "op": "set", "new": 1003828,
               "field": "drops[1].item_key"}
    held = _blob("dropsetinfo", DROPS, _turned(1003828))
    res = build("dropsetinfo", [by_name, held])
    assert not res.refused, res.refused
    got = [i for i, _n in _drops(_field(
        _after("dropsetinfo", res), base, DROPS, "_list"))]
    assert got.count(1003828) == 1 and 103 not in got
    res = build("dropsetinfo", [{**by_name, "new": 1003829}, held])
    assert len(res.refused) == 2 and not res.touched
    assert all("neither is written" in w for _b, w in res.refused)


COPYS_GROUPS = 1005551  # item groups: 18681, and five more in the DLC's copy


@pytest.mark.parametrize("stem, key, by, name, value, now", [
    ("iteminfo", COPYS_GROUPS, "item_group_info_list", "_itemGroupInfoList",
     18177, [18177, 17157]),
    ("iteminfo", COPYS_GROUPS, "item_group_info_list", "_itemGroupInfoList",
     18177, [17157, 18177]),
    ("itemgroupinfo", GROUP, "item_info_list", "_itemInfoList", 1006090,
     None)])
def test_an_element_turned_into_one_the_copy_has_of_its_own(
        stem, key, by, name, value, now):
    """One mod gives an element of the game's the value of one only the
    DLC's copy has, a later one's bytes put others in its place: the copy
    takes both, and loses none of its own."""
    base, dlc = lazies(stem)
    was = _ints(base.table, base, key, name)
    own = _ints(dlc.table, base, key, name)
    at = 0 if now else 92
    now = now or [*was[:at], value]
    assert value in own and value not in was
    res = build(stem, [{"key": key, "op": "set", "field": f"{by}[{at}]",
                        "new": value}],
                [_blob(stem, key, _values(name, now))])
    assert not res.refused, res.refused
    t, copy = _tables(stem, res)
    assert sorted(_ints(t, base, key, name)) == sorted(now)
    assert sorted(_ints(copy, base, key, name)) == sorted(
        [v for v in own if v != was[at]]
        + [v for v in now if v not in own])


def test_the_copys_own_value_counts_for_one_of_the_same():
    """The bytes hold a value three times that the copy has once and the
    mod adds twice by name: the copy has it three times too, not four."""
    base, dlc = lazies("iteminfo")
    add = {"key": COPYS_GROUPS, "op": "list_append", "new": 17157,
           "field": "item_group_info_list"}
    assert _ints(dlc.table, base, COPYS_GROUPS,
                 "_itemGroupInfoList").count(17157) == 1
    res = build("iteminfo", [add, add, _blob(
        "iteminfo", COPYS_GROUPS, _values("_itemGroupInfoList",
                                          [17157] * 3))])
    assert not res.refused, res.refused
    for t in _tables("iteminfo", res):
        assert _ints(t, base, COPYS_GROUPS,
                     "_itemGroupInfoList").count(17157) == 3


def test_a_value_in_what_the_mods_own_bytes_take_away():
    """The bytes hold nothing where the mod's name gives a value."""
    key = 1004309

    def none(f):
        opt = f["_inventoryChangeData"]
        opt.children[:] = C.decode_value(opt.desc, b"\0").children
        for c in opt.children:
            c.parent = opt
        opt._touch()
    mod = [{"key": key, "op": "set", "new": 5,
            "field": "inventory_change_data.value.m0"},
           _blob("iteminfo", key, none)]
    res = build("iteminfo", mod)
    assert len(res.refused) == 2 and not res.touched
    assert all("neither is written" in w for _b, w in res.refused)
    # another mod's is another matter: the later one counts, and says so
    res = build("iteminfo", mod[:1], mod[1:])
    assert not res.refused, res.refused
    assert any("'mod 1'" in n and "'mod 2'" in n for n in res.notes)


@pytest.mark.parametrize("bytes_last", [True, False])
def test_a_whole_list_by_name_and_another_in_the_bytes(bytes_last):
    """The bytes change one value of the list the name gives whole."""
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, 18171, "_itemInfoList")
    other = [was[0], NEW_ITEM, *was[2:]]
    mod = [{"key": 18171, "op": "set", "field": "item_info_list",
            "new": [was[0], *was[2:]]},
           _blob("itemgroupinfo", 18171, _values("_itemInfoList", other))]
    res = build("itemgroupinfo", mod if bytes_last else mod[::-1])
    assert len(res.refused) == 2 and not res.touched, res.refused
    mod[0]["new"] = other
    res = build("itemgroupinfo", mod if bytes_last else mod[::-1])
    assert not res.refused, res.refused


def test_after_the_bytes_a_place_counts_the_mods_own_list():
    """Also where another mod took out what lies beside it, or what the
    bytes take out too."""
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, 18171, "_itemInfoList")
    gone = {"key": 18171, "op": "list_remove", "field": "item_info_list"}
    # the bytes put one before element 1, so element 1 is the third
    res = build("itemgroupinfo", [{**gone, "index": 1}], [
        _blob("itemgroupinfo", 18171, _values(
            "_itemInfoList", [was[0], NEW_ITEM, *was[1:]])),
        {**gone, "index": 3}])
    assert not res.refused, res.refused
    want = [was[0], NEW_ITEM, *was[3:]]
    for t in _tables("itemgroupinfo", res)[:1]:
        assert _ints(t, base, 18171, "_itemInfoList") == want
    # both take element 1 out: the second is the game's element 2
    res = build("itemgroupinfo", [{**gone, "index": 1}], [
        _blob("itemgroupinfo", 18171, _values(
            "_itemInfoList", [was[0], *was[2:]])),
        {**gone, "index": 1}])
    assert not res.refused, res.refused
    for t in _tables("itemgroupinfo", res)[:1]:
        assert _ints(t, base, 18171, "_itemInfoList") == [was[0], *was[3:]]


@pytest.mark.parametrize("price", [False, True])
@pytest.mark.parametrize("what", ["place", "m5", "m6"])
@pytest.mark.parametrize("key", [3101, SHOP_HELD])
def test_the_place_or_save_slot_of_a_shop_row_is_said(key, what, price):
    """They are the shop's own, so what the bytes say there isn't written,
    and the player is told which mod and shop."""
    base, _dlc = lazies("storeinfo")
    was = _field(base.table, base, key, "_stockDataList")
    item = H._item(was.children[3])

    def change(f):
        lst = f["_stockDataList"]
        if price:
            C.set_node(lst.children[3].child("m1"), 4242)
        if what == "place":
            lst.children.insert(2, lst.children.pop(0))
            lst._touch()
        else:
            C.set_node(lst.children[0].child(what), 700)
    res = build("storeinfo", [_blob("storeinfo", key, change)])
    assert not res.refused, res.refused
    [note] = [n for n in res.notes if "of their own" in n]
    assert "'mod 1'" in note and base.entry_name(key) in note
    assert ("the save slot" if what == "m6" else "the place") in note
    if price:
        got = _field(_after("storeinfo", res), base, key, "_stockDataList")
        assert next(r.child("m1").value for r in got.children
                    if H._item(r) == item) == 4242
        assert [H._item(r) for r in got.children] == \
            [H._item(r) for r in was.children]
    else:
        assert not res.touched


@pytest.mark.parametrize("where", ["_put_list", "_append"])
def test_a_fault_in_one_change_leaves_the_other_mods_theirs(monkeypatch,
                                                            where):
    """An error CDUMM didn't expect refuses that change, by name. It must
    never take the table, or a DLC copy, away from the others."""
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, 18171, "_itemInfoList")
    bad = _blob("itemgroupinfo", 18171, _values(
        "_itemInfoList", [*was, NEW_ITEM])) if where == "_put_list" else {
        "key": 18171, "op": "list_append", "field": "item_info_list",
        "new": NEW_ITEM}
    other = {"key": 18171, "op": "set", "field": "item_info_list[0]",
             "new": 1003829}
    whole = getattr(E._Run, where)

    def fault(only: bool):
        def broken(self, *a, **k):
            if only and self._replay_ids is None:
                return whole(self, *a, **k)
            got = whole(self, *a, **k)      # (and what it did is undone)
            raise TypeError(f"no such thing {got}"[:13])
        return broken
    monkeypatch.setattr(E._Run, where, fault(False))
    res = build("itemgroupinfo", [other], [bad])
    [(bi, why)] = res.refused
    assert bi.mod_name == "mod 2" and "a fault of its own" in why
    assert _ints(_after("itemgroupinfo", res), base, 18171,
                 "_itemInfoList") == [1003829, *was[1:]]
    # the copy alone: the base build is asked again without the change
    monkeypatch.setattr(E._Run, where, fault(True))
    res = build("itemgroupinfo", [other], [bad])
    assert 18171 in res.touched
    assert {bi.mod_name for bi, _w in res.refused} <= {"mod 2"}
    out: list = []
    lz = lazies("itemgroupinfo")[1]
    body, head, *_ = E.replay_on(lz, res.ops, "", refused_out=out)
    t = C.frame_table(body, head, lz.table.fields,
                      lz.table.frame.key_size, table="itemgroupinfo")
    assert 1003829 in _ints(t, base, 18171, "_itemInfoList")
    assert all("a fault of its own" in str(x) for x in out)


def test_the_apply_says_the_bytes_may_be_an_older_games():
    """Bytes of an older game that still read can't be told from a mod's
    changes, so the note says what that would do."""
    res = build("dropsetinfo", [_blob("dropsetinfo", DROPS, _roll(3))])
    [note] = [n for n in res.notes if "as bytes" in n]
    assert "older version" in note and "_dropRollCount" in note


# -- the small spellings ------------------------------------------------

def test_a_merge_into_a_plain_list_adds_what_isnt_there():
    base, _dlc = lazies("itemgroupinfo")
    i = base.field_names().index("_itemInfoList")
    key = 18171
    held = [c.value for c in _fields(base, key)[i].children]
    res = build("itemgroupinfo", [
        {"key": key, "op": "list_merge", "field": "item_info_list",
         "merge_key": "key", "new": [held[0], NEW_ITEM, held[3], NEW_ITEM]}])
    assert not res.refused, res.refused
    new = [] if NEW_ITEM in held else [NEW_ITEM]
    for t in (_after("itemgroupinfo", res), replayed("itemgroupinfo", res)[0]):
        now = [c.value for c in _field(t, base, key, "_itemInfoList").children]
        assert now[-1:] == (new or now[-1:])
        assert len(now) == len(set(now)) or len(held) != len(set(held))
    bad = build("itemgroupinfo", [
        {"key": key, "op": "list_merge", "field": "item_info_list",
         "merge_key": "key", "new": [{"key": 1}]}])
    assert len(bad.refused) == 1


def test_a_number_below_zero_written_without_its_sign():
    base, _dlc = lazies("skill")
    i = base.field_names().index("_useResourceStatList")
    key = next(r.key for r in base.table.records
               if base.table.vanilla_field(r, i).children)
    field = "use_resource_stat_list[0].value"
    for v, want in ((2 ** 64 - 5, -5), (-7, -7)):
        res = build("skill", [{"key": key, "op": "set", "field": field,
                               "new": v}])
        assert not res.refused, res.refused
        raw = _field(_after("skill", res), base, key,
                     "_useResourceStatList").children[0].encode()
        assert struct.unpack_from("<q", raw, 6)[0] == want
        assert any("without its sign" in n for n in res.notes) == (v > 0)
    res = build("skill", [{"key": key, "op": "set", "field": field,
                           "new": 2 ** 64}])
    assert len(res.refused) == 1


DYER = 1000352          # sells ten dye colour groups, one for each target


def _colours(t, base) -> list[tuple[int, int]]:
    return [(c.value & 0xFFFFFFFF, c.value >> 32) for c in
            _field(t, base, DYER, "_dyeColorGroupDataList").children]


@pytest.mark.parametrize("by", ["dye_target_key", "dye_color_group_key"])
def test_a_merge_changes_the_number_with_named_parts_it_names(by):
    """A dye colour is one u64 whose halves have names: not a plain value."""
    base, _dlc = lazies("npcinfo")
    was = _colours(base.table, base)
    at = [g if by == "dye_color_group_key" else t for g, t in was]
    assert at.count(at[1]) == 1
    row = {"dye_color_group_key": was[1][0], "dye_target_key": was[1][1]}
    other = "dye_target_key" if by == "dye_color_group_key" else \
        "dye_color_group_key"
    row[other] = was[2][other == "dye_target_key"]
    fresh = {"dye_color_group_key": was[0][0], "dye_target_key": 1000999}
    merge = {"key": DYER, "op": "list_merge", "merge_key": by,
             "field": "dye_color_group_data_list"}
    res = build("npcinfo", [{**merge, "new": [row]}])
    assert not res.refused, res.refused
    want = [*was[:1], (row["dye_color_group_key"], row["dye_target_key"]),
            *was[2:]]
    assert _colours(_after("npcinfo", res), base) == want
    assert _colours(replayed("npcinfo", res)[0].table, base) == want
    if by == "dye_target_key":
        res = build("npcinfo", [{**merge, "new": [fresh]}])
        assert _colours(_after("npcinfo", res), base) == \
            [*was, (was[0][0], 1000999)]
    del merge["merge_key"]
    res = build("npcinfo", [{**merge, "new": [row]}])
    assert "merge_key" in res.refused[0][1]


@pytest.mark.parametrize("op", ["list_union", "list_merge"])
@pytest.mark.parametrize("stem, key, field, new, adds", [
    ("statusgroupinfo", 1000007, "_statusIndexList", [-1], []),
    ("statusgroupinfo", 1000007, "_statusIndexList", [4294967295.0], []),
    ("itemgroupinfo", 18171, "_itemInfoList", [2 ** 32 - 5, -5],
     [2 ** 32 - 5]),
    ("itemgroupinfo", 18171, "_itemInfoList", [-5, 2 ** 32 - 5, -5],
     [2 ** 32 - 5]),
    ("itemgroupinfo", 18171, "_itemInfoList", [1003828.0, 1003828],
     [1003828]),
    ("itemgroupinfo", 18171, "_itemInfoList", [1003828, 1003828.0],
     [1003828]),
])
def test_one_number_spelled_two_ways_goes_in_once(op, stem, key, field, new,
                                                  adds):
    base, _dlc = lazies(stem)
    was = [c.value for c in _field(base.table, base, key, field).children]
    if stem == "statusgroupinfo":
        assert 2 ** 32 - 1 in was
    res = build(stem, [{"key": key, "op": op, "field": field, "new": new}])
    assert not res.refused, res.refused
    now = _after(stem, res) if res.new_body else base.table
    assert [c.value for c in _field(now, base, key, field).children] == \
        was + [v for v in adds if v not in was]


def test_a_declared_number_below_zero_written_without_its_sign():
    """The amounts of a drop, whose type stands in the names table."""
    drops = {"key": 175127, "op": "set", "field": "list[0].max_amt"}
    basket = {"key": BASKET, "op": "set",
              "field": "tail.buyable_drop_item.min_value"}
    for stem, it, top in (("dropsetinfo", drops, "_list"),
                          ("gimmickinfo", basket, "_buyableDropItem")):
        key = it["key"]
        named, _ = lazies(stem)
        same = build(stem, [{**it, "new": -5}])
        assert not same.refused, same.refused
        assert not any("without its sign" in n for n in same.notes)
        res = build(stem, [{**it, "new": 2 ** 64 - 5}])
        assert not res.refused, res.refused
        assert any("-5 is written" in n for n in res.notes), res.notes
        for t, u in ((_after(stem, res), _after(stem, same)),
                     (replayed(stem, res)[0], replayed(stem, same)[0])):
            assert _field(t, named, key, top).encode() == \
                _field(u, named, key, top).encode()
        for v in (2 ** 63 - 1, -2 ** 63):
            assert not build(stem, [{**it, "new": v}]).refused
        for v in (2 ** 64, 2 ** 63, 9999999999999999999):
            bad = build(stem, [{**it, "new": v}])
            assert "doesn't fit a i64" in bad.refused[0][1]
    # a sum past the largest number isn't a spelling of a negative one
    res = build("dropsetinfo", [{**drops, "new": 2 ** 63 - 1},
                                {**drops, "op": "add", "new": 5}])
    assert len(res.refused) == 1, res.refused
    # ``where`` reads the number the game holds
    for v, bad in ((-5, 0), (2 ** 64 - 5, 1)):
        res = build("dropsetinfo", [{**drops, "new": -5}, {
            "key": 175127, "op": "list_set", "field": "list",
            "where": {"max_amt": v}, "new": {"rates": 7}}])
        assert len(res.refused) == bad, res.refused


def test_a_variant_given_whole_is_refused_in_few_words():
    base, _dlc = lazies("bitmapposition")
    path, node = next((p, n) for p, n in C.iter_paths(
        base.table.tree(1000002)) if n.kind == C.VARIANT)
    held = C.to_py(node)
    assert len(repr(held)) > 100_000
    res = build("bitmapposition", [{"key": 1000002, "op": "set",
                                    "field": path, "new": held}])
    [(_bi, why)] = res.refused
    assert "holds something" in why and len(why) < 600


def test_an_entry_that_is_the_key_or_no_stores_name():
    base, _dlc = lazies("storeinfo")
    name = base.entry_name(STORE)
    row = {"lookup_a": STORE, "raw_a": 1000000, "raw_b": 1000000,
           "raw_c": 5, "flag_b": 0, "flag_c": 1,
           "value": {"raw_q": NEW_ITEM,
                     "payload": {"type": "Disc0", "body": NEW_ITEM}}}
    add = {"key": STORE, "op": "list_append", "field": "stock_data_list",
           "new": row}
    for entry in (str(STORE), "Store_MadeUp_Name"):
        res = build("storeinfo", [{**add, "entry": entry}])
        assert not res.refused, res.refused
        assert res.touched == {STORE}
        assert any("Store_MadeUp_Name" in n and name in n
                   for n in res.notes) == (entry[0] == "S")
    other = base.entry_name(1)
    res = build("storeinfo", [{**add, "entry": other}])
    assert len(res.refused) == 1 and not res.touched
    res = build("storeinfo", [
        {**add, "entry": "Store_MadeUp_Name", "new": {**row, "lookup_a": 1}}])
    assert len(res.refused) == 1 and not res.touched


def test_a_variant_put_on_the_case_that_holds_nothing():
    base, _dlc = lazies("iteminfo")
    key = 4334
    f = "drop_default_data.default_sub_item"
    ok = build("iteminfo", [{"key": key, "op": "set", "field": f,
                             "new": {"type_id": 18, "value": None}}])
    assert not ok.refused, ok.refused
    for t in (_after("iteminfo", ok), replayed("iteminfo", ok)[0]):
        got = _field(t, base, key, "_dropDefaultData").children[1].child("m3")
        assert got.children[0].value == 18 and len(got.encode()) == 1
    for new, why in (({"type_id": 0, "value": None}, "holds something"),
                     ({"type_id": 18, "value": 5}, "holds nothing"),
                     ({"type_id": 201, "value": None}, "has no type 201")):
        bad = build("iteminfo", [{"key": key, "op": "set", "field": f,
                                  "new": new}])
        assert why in bad.refused[0][1], bad.refused


# -- whose change is lost, and one mod's names beside its bytes ---------

def _amount(item: int, high: int) -> dict:
    return {"key": DROPS, "op": "list_set", "field": "drops",
            "where": {"item_key": item}, "new": {"max_value": high}}


def _lost(res: E.TableResult, by: str) -> list[str]:
    """The notes on what ``by``'s change took away."""
    return [n for n in res.notes if n.startswith(f"'{by}'") and "lost" in n]


def _high(at: int, high: int, rolls: int | None = None):
    """The highest amount of the drop at ``at``, and the roll count."""
    def change(f):
        C.set_node(_drop(f["_list"].children[at])[1].child("m7"), high)
        if rolls is not None:
            C.set_node(f["_dropRollCount"], rolls)
    return change


def _cut_103(f) -> None:
    _cut(f["_list"], 1)


def test_an_amount_set_by_list_set_is_lost_with_a_message():
    """The later mod turns the drop into another item by name and in its
    bytes: the amount another mod gave the old one goes with it."""
    def turn(f):
        v, _pre = _drop(f["_list"].children[1])
        C.set_node(v.child("m0"), NEW_ITEM)
        C.set_node(v.child("m1").child("value"), NEW_ITEM)
        f["_list"]._touch()
    res = build("dropsetinfo", [_amount(103, 50)], [
        {"key": DROPS, "op": "set", "field": "drops[1].item_key",
         "new": NEW_ITEM}, _blob("dropsetinfo", DROPS, turn)])
    assert not res.refused, res.refused
    base, _dlc = lazies("dropsetinfo")
    got = _drops(_field(_after("dropsetinfo", res), base, DROPS, "_list"))
    assert got[1][0] == NEW_ITEM
    if got[1][1] != 50:
        assert any("'mod 1'" in n for n in _lost(res, "mod 2")), res.notes


def test_the_mod_whose_amount_goes_is_named_not_the_last_one_there():
    low = {"key": DROPS, "op": "set", "field": "drops[1].min_value",
           "new": 1}         # (what the game has)
    res = build("dropsetinfo", [_amount(103, 50)], [low],
                [_blob("dropsetinfo", DROPS, _cut_103)])
    assert not res.refused, res.refused
    note, = _lost(res, "mod 3")
    assert "'mod 1'" in note and "'mod 2'" not in note


def test_a_mod_that_changed_another_drop_is_not_named():
    base, _dlc = lazies("dropsetinfo")
    res = build("dropsetinfo", [_amount(30010, 50)], [_amount(103, 60)],
                [_blob("dropsetinfo", DROPS, _cut_103)])
    assert not res.refused, res.refused
    note, = _lost(res, "mod 3")
    assert "'mod 2'" in note and "'mod 1'" not in note
    assert _drops(_field(_after("dropsetinfo", res), base, DROPS,
                         "_list"))[0] == (30010, 50)


def test_a_shop_row_left_out_names_all_who_changed_it():
    key, at = 3302, 8
    base, _dlc = lazies("storeinfo")
    row = _field(base.table, base, key, "_stockDataList").children[at]
    assert H._item(row) == 1003848
    res = build(
        "storeinfo",
        [{"key": key, "op": "list_set", "field": "stock_data_list",
          "where": {"item_key": 1003848, "flag_c": 1, "flag_b": 0},
          "new": {"raw_a": 77}}],
        [{"key": key, "op": "set", "field": f"_stockDataList[{at}].m2",
          "new": 78}],
        [_blob("storeinfo", key, lambda f: _cut(f["_stockDataList"], at))])
    assert not res.refused, res.refused
    note, = _lost(res, "mod 3")
    assert "'mod 1'" in note and "'mod 2'" in note


@pytest.mark.parametrize("change", [
    _amount(103, 7),
    {"key": DROPS, "op": "list_remove", "field": "drops",
     "where": {"item_key": 103}}])
def test_a_later_change_by_name_says_whose_bytes_it_undoes(change):
    res = build("dropsetinfo", [_blob("dropsetinfo", DROPS, _high(1, 9))],
                [change])
    assert not res.refused, res.refused
    note, = _lost(res, "mod 2")
    assert "'mod 1'" in note


def _whole(high: int, cut: bool = False) -> dict:
    """The drops as a mod lists them, with ``high`` for item 103."""
    base, _dlc = lazies("dropsetinfo")
    rows = []
    for e in _field(base.table, base, DROPS, "_list").children:
        v, pre = _drop(e)
        item = v.child("m0").value
        if item == 103 and cut:
            continue
        rows.append({"item_key": item, "rates": pre.child("m4").value,
                     "min_value": pre.child("m6").value,
                     "max_value": high if item == 103
                     else pre.child("m7").value})
    return {"key": DROPS, "op": "set", "field": "drops", "new": rows}


@pytest.mark.parametrize("bytes_last", [True, False])
def test_the_drops_given_whole_and_the_same_ones_in_the_bytes(bytes_last):
    """One change, and the rest of the bytes is written with it. Bytes
    with another amount aren't: neither is written."""
    base, _dlc = lazies("dropsetinfo")
    for high, bad in ((9, 0), (5, 2)):
        mod = [_whole(9), _blob("dropsetinfo", DROPS, _high(1, high, 2))]
        res = build("dropsetinfo", mod if bytes_last else mod[::-1])
        assert len(res.refused) == bad, res.refused
        if bad:
            assert not res.touched
            assert all("neither is written" in w for _b, w in res.refused)
            continue
        t = _after("dropsetinfo", res)
        assert dict(_drops(_field(t, base, DROPS, "_list")))[103] == 9
        assert _field(t, base, DROPS, "_dropRollCount").value == 2


@pytest.mark.parametrize("bytes_last", [True, False])
@pytest.mark.parametrize("stem", ["dropsetinfo", "storeinfo"])
def test_an_element_taken_out_by_name_and_changed_in_the_bytes(stem,
                                                               bytes_last):
    if stem == "dropsetinfo":
        gone = {"key": DROPS, "op": "list_remove", "field": "drops",
                "where": {"item_key": 103}}
        held = _blob(stem, DROPS, _high(1, 9, 2))
    else:
        gone = {"key": SHOP_HELD, "op": "list_remove", "index": 1,
                "field": "stock_data_list"}
        held = _blob(stem, SHOP_HELD, lambda f: C.set_node(
            f["_stockDataList"].children[1].child("m1"), 8))
    mod = [gone, held]
    res = build(stem, mod if bytes_last else mod[::-1])
    assert len(res.refused) == 2 and not res.touched, res.refused
    assert all("takes that out" in w for _b, w in res.refused)


def test_an_element_both_ways_out_leaves_the_rest_of_the_bytes():
    base, _dlc = lazies("dropsetinfo")

    def change(f):
        _cut_103(f)
        C.set_node(f["_dropRollCount"], 2)
    res = build("dropsetinfo", [
        {"key": DROPS, "op": "list_remove", "field": "drops",
         "where": {"item_key": 103}}, _blob("dropsetinfo", DROPS, change)])
    assert not res.refused, res.refused
    t = _after("dropsetinfo", res)
    assert 103 not in dict(_drops(_field(t, base, DROPS, "_list")))
    assert _field(t, base, DROPS, "_dropRollCount").value == 2


@pytest.mark.parametrize("bytes_last", [True, False])
def test_a_drop_given_whole_that_the_bytes_leave_out(bytes_last):
    mod = [_whole(9), _blob("dropsetinfo", DROPS, _cut_103)]
    res = build("dropsetinfo", mod if bytes_last else mod[::-1])
    assert len(res.refused) == 2 and not res.touched, res.refused


@pytest.mark.parametrize("bytes_last", [True, False])
def test_a_whole_list_that_turns_what_the_bytes_leave_out(bytes_last):
    """The list by name has another number in the place the bytes take
    out. Both lists are shown as the mod gives them."""
    key = 17363
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, key, "_itemInfoList")
    named = [was[0], NEW_ITEM, *was[2:]]
    held = [was[0], *was[2:]]
    mod = [{"key": key, "op": "set", "field": "item_info_list",
            "new": named},
           _blob("itemgroupinfo", key, _values("_itemInfoList", held))]
    res = build("itemgroupinfo", mod if bytes_last else mod[::-1])
    assert len(res.refused) == 2 and not res.touched, res.refused
    for _b, why in res.refused:
        assert repr(named)[:60] in why, why
        assert repr(held)[:60] in why, why


def test_the_two_values_said_are_the_ones_the_mod_gives():
    """The bytes empty a part that can be missing, and a name gives a
    value in it: that value is said, not the part's flag."""
    key = 1004309

    def empty(f):
        a = f["_inventoryChangeData"]
        a.children[:] = C.decode_value(a.desc, b"\0").children
        for c in a.children:
            c.parent = a
        a._touch()
    res = build("iteminfo", [
        _blob("iteminfo", key, empty),
        {"key": key, "op": "set",
         "field": "inventory_change_data.value.m0", "new": 5}])
    assert len(res.refused) == 2 and not res.touched, res.refused
    assert all(" 5 (" in w and " 1 (" not in w for _b, w in res.refused), \
        res.refused


@pytest.mark.parametrize("instead", [NEW_ITEM, 1003848])
def test_a_new_item_is_not_taken_for_the_one_that_goes_for_another(instead):
    """Mod 1 has a new item in the place of the last one. Mod 2 has that
    item at the front, and the same or another in the last place: both of
    its new ones are in the list, in their places."""
    key = 17708
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, key, "_itemInfoList")
    mine = [NEW_ITEM, *was[:-1], instead]
    res = build("itemgroupinfo", *(
        [_blob("itemgroupinfo", key, _values("_itemInfoList", now))]
        for now in ([*was[:-1], NEW_ITEM], mine)))
    assert not res.refused, res.refused
    assert _ints(_after("itemgroupinfo", res), base, key,
                 "_itemInfoList") == mine


def test_two_of_one_mods_items_stay_when_another_has_the_same_in_one_place():
    """Mod 1 has the item in the place of the last one and once more at the
    front. Mod 2 has it in the last place too: that is the one there."""
    key = 17708
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, key, "_itemInfoList")
    held = _blob("itemgroupinfo", key, _values("_itemInfoList",
                                               [*was[:-1], NEW_ITEM]))
    res = build("itemgroupinfo", [held, {
        "key": key, "op": "list_insert", "field": "item_info_list",
        "index": 0, "new": NEW_ITEM}], [held])
    assert not res.refused, res.refused
    assert _ints(_after("itemgroupinfo", res), base, key,
                 "_itemInfoList") == [NEW_ITEM, *was[:-1], NEW_ITEM]
    assert not any("lost" in n for n in res.notes), res.notes


def test_an_item_the_dlcs_list_had_goes_in_once_in_both_tables():
    """Mod 1's first list takes the item out of the DLC's copy, its second
    puts it in; mod 2's bytes add it too, and it is there once."""
    key, item = 17739, 1005601
    base, dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, key, "_itemInfoList")
    assert item not in was
    assert item in _ints(dlc.table, dlc, key, "_itemInfoList")
    whole = {"key": key, "op": "set", "field": "item_info_list"}
    res = build("itemgroupinfo", [
        {**whole, "new": was}, {**whole, "new": [*was, item]}],
        [_blob("itemgroupinfo", key, _values("_itemInfoList",
                                             [*was, NEW_ITEM, item]))])
    for t in _tables("itemgroupinfo", res):
        now = _ints(t, base, key, "_itemInfoList")
        assert now.count(item) == now.count(NEW_ITEM) == 1, now


def test_a_second_copy_goes_into_the_dlcs_list_too():
    """The list by name holds the game's own element, which the DLC's copy
    lacks: it is built there and still counts as the game's, so another
    mod's bytes that add its like add it in both tables."""
    key, one = 1000015, b"\0\0\0\0"
    base, _dlc = lazies("skill")

    def more(f):
        _put(f["_buffLevelList"], one)
    res = build("skill", [{"key": key, "op": "set", "new": [{"m0": []}],
                           "field": "buff_level_list"}],
                [_blob("skill", key, more)])
    for t in _tables("skill", res):
        lst = _field(t, base, key, "_buffLevelList")
        assert [e.encode() for e in lst.children] == [one, one]


# -- a whole list by name, and which element is which after it -----------

def _to_item(item: int, at: int = 1):
    def change(f):
        v, _pre = _drop(f["_list"].children[at])
        C.set_node(v.child("m0"), item)
        C.set_node(v.child("m1").child("value"), item)
    return change


def _reverse(f) -> None:
    f["_list"].children.reverse()
    f["_list"]._touch()


def _first_to(at: int):
    def change(f):
        lst = f["_list"]
        lst.children.insert(at, lst.children.pop(0))
        lst._touch()
    return change


def _listed(res: E.TableResult) -> list[tuple[int, int]]:
    base, _dlc = lazies("dropsetinfo")
    return _drops(_field(_after("dropsetinfo", res), base, DROPS, "_list"))


def _whole_turned() -> dict:
    it = _whole(2)
    return {**it, "new": it["new"][::-1]}


@pytest.mark.parametrize("whole_first", [True, False])
@pytest.mark.parametrize("turned", [False, True])
def test_bytes_take_out_a_drop_another_mods_whole_list_changed(turned,
                                                               whole_first):
    """The list by name holds the drop with another amount: it is that drop
    still, so bytes that leave it out, or have another item there, act on
    it, and the note names the mod whose amount goes."""
    change = _to_item(NEW_ITEM) if turned else _cut_103
    held = _blob("dropsetinfo", DROPS, change)
    mods = [[_whole(9)], [held]]
    res = build("dropsetinfo", *(mods if whole_first else mods[::-1]))
    assert not res.refused, res.refused
    now = dict(_listed(res))
    assert not any("already removed" in n for n in res.notes), res.notes
    note, = _lost(res, "mod 2")
    assert "'mod 1'" in note
    if whole_first:
        assert 103 not in now and len(_listed(res)) == 3 + turned
        assert (NEW_ITEM in now) == turned
    else:
        assert now[103] == 9 and NEW_ITEM not in now


def test_bytes_change_a_drop_another_mods_whole_list_changed():
    def low(f):
        C.set_node(_drop(f["_list"].children[1])[1].child("m6"), 2)
    base, _dlc = lazies("dropsetinfo")
    res = build("dropsetinfo", [_whole(9)],
                [_blob("dropsetinfo", DROPS, low)])
    assert not res.refused, res.refused
    assert dict(_listed(res))[103] == 9
    lst = _field(_after("dropsetinfo", res), base, DROPS, "_list")
    assert _drop(lst.children[1])[1].child("m6").value == 2
    assert not _lost(res, "mod 2")
    # the same value: both stand, and a third mod's bytes take the drop
    # out with what the two did
    res = build("dropsetinfo", [_whole(9)],
                [_blob("dropsetinfo", DROPS, low)],
                [_blob("dropsetinfo", DROPS, _cut_103)])
    assert not res.refused, res.refused
    assert 103 not in dict(_listed(res))
    note, = _lost(res, "mod 3")
    assert "'mod 1' and 'mod 2'" in note


def test_the_dlcs_copy_follows_a_drop_a_whole_list_changed():
    base, dlc = lazies("dropsetinfo")

    def plain(e) -> bool:
        try:
            v, pre = _drop(e)
            return v.child("m1").children[0].value == 0 \
                and pre.child("m8").value == 65535
        except (C.CodecError, KeyError, IndexError, StopIteration):
            return False
    i = base.field_names().index("_list")

    def lst(lz, key):
        return lz.table.vanilla_field(lz.table.record(key), i)
    key = next(r.key for r in base.table.records if dlc.table.has(r.key)
               and len(lst(base, r.key).children) == 3
               and all(map(plain, lst(base, r.key).children))
               and len({d[0] for d in _drops(lst(base, r.key))}) == 3
               and lst(base, r.key).encode() == lst(dlc, r.key).encode())
    rows = []
    for n, e in enumerate(lst(base, key).children):
        v, pre = _drop(e)
        rows.append({"item_key": v.child("m0").value,
                     "rates": pre.child("m4").value,
                     "min_value": pre.child("m6").value,
                     "max_value": pre.child("m7").value + 5 * (n == 1)})
    res = build("dropsetinfo", [
        {"key": key, "op": "set", "field": "drops", "new": rows}],
        [_blob("dropsetinfo", key, lambda f: _cut(f["_list"], 1))])
    want = [(r["item_key"], r["max_value"]) for r in (rows[0], rows[2])]
    for t in _tables("dropsetinfo", res):
        assert _drops(_field(t, base, key, "_list")) == want


@pytest.mark.parametrize("change", [_cut_103, _first_to(3), _reverse])
def test_a_whole_list_that_puts_back_what_bytes_changed_says_so(change):
    base, _dlc = lazies("dropsetinfo")
    res = build("dropsetinfo", [_blob("dropsetinfo", DROPS, change)],
                [_whole(2)])
    assert not res.refused, res.refused
    assert _listed(res) == _drops(_field(base.table, base, DROPS, "_list"))
    note, = _lost(res, "mod 2")
    assert "'mod 1'" in note


def test_a_mod_that_makes_the_change_it_undid_again_loses_nothing():
    key = 18293
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, key, "_itemInfoList")
    whole = {"key": key, "op": "set", "field": "item_info_list"}
    held = _blob("itemgroupinfo", key, _values(
        "_itemInfoList", [*was, NEW_ITEM]))
    # (a third mod's change after it doesn't count)
    more = {"key": key, "op": "list_append", "field": "item_info_list",
            "new": 1003848}
    for last, lost in ([*was, NEW_ITEM], 0), (was, 1):
        res = build("itemgroupinfo", [held], [
            {**whole, "new": was[1:]}, {**whole, "new": last}], [more])
        assert not res.refused, res.refused
        assert _ints(_after("itemgroupinfo", res), base, key,
                     "_itemInfoList") == [*last, 1003848]
        assert bool(_lost(res, "mod 2")) == bool(lost), res.notes


def test_a_value_the_mods_name_sets_again_after_its_bytes_isnt_lost():
    def turned(now):
        return [_blob("itemgroupinfo", 17708, _values(
            "_itemInfoList", [*was[:-1], NEW_ITEM])), {
            "key": 17708, "op": "set", "new": now,
            "field": f"_itemInfoList[{len(was) - 1}]"}]
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, 17708, "_itemInfoList")
    for now, lost in (1003848, False), (1004274, True):
        res = build("itemgroupinfo", [{
            "key": 17708, "op": "set", "new": 1003848,
            "field": f"_itemInfoList[{len(was) - 1}]"}], turned(now))
        assert not res.refused, res.refused
        assert _ints(_after("itemgroupinfo", res), base, 17708,
                     "_itemInfoList") == [*was[:-1], now]
        assert bool(_lost(res, "mod 2")) == lost, res.notes


def test_a_price_two_mods_gave_is_lost_to_both():
    by_name = {"key": STORE, "op": "set", "new": 77,
               "field": "stock_data_list[0].raw_c"}
    base, _dlc = lazies("storeinfo")
    row = _field(base.table, base, STORE, "_stockDataList").children[0]
    side = H._side(row)
    which = {"flag_c": int(side in "BX"), "flag_b": int(side in "SX")}
    listed = {"key": STORE, "op": "list_set", "field": "stock_data_list",
              "where": {"item_key": H._item(row), **which},
              "new": {**which, "raw_c": 77, "value": {
                  "raw_q": H._item(row),
                  "payload": {"type": "Disc0", "body": H._item(row)}}}}

    def dear(f):
        C.set_node(f["_stockDataList"].children[0].child("m3"), 78)
    for second in by_name, listed:
        res = build("storeinfo", [by_name], [second],
                    [_blob("storeinfo", STORE, dear)])
        assert not res.refused, res.refused
        note, = _lost(res, "mod 3")
        assert "'mod 1' and 'mod 2'" in note


def test_a_number_the_bytes_left_out_put_back_by_a_whole_list():
    key = 18293
    base, _dlc = lazies("itemgroupinfo")
    was = _ints(base.table, base, key, "_itemInfoList")
    for held in ([was[0], *was[2:]], [*was[1:], was[0]]):
        res = build("itemgroupinfo", [_blob("itemgroupinfo", key, _values(
            "_itemInfoList", held))], [
            {"key": key, "op": "set", "field": "item_info_list",
             "new": [*was, NEW_ITEM]}])
        assert not res.refused, res.refused
        assert _ints(_after("itemgroupinfo", res), base, key,
                     "_itemInfoList") == [*was, NEW_ITEM]
        note, = _lost(res, "mod 2")
        assert "'mod 1'" in note


BAG = 1004309           # an item with an inventory change of five values
NO_BAG = "CannonBall"   # and one without


def _part(change=None, key: int = BAG):
    """Gives the item the inventory change of ``BAG``, after ``change``;
    None takes it away."""
    base, _dlc = lazies("iteminfo")

    def put(f):
        a = f["_inventoryChangeData"]
        raw = b"\0"
        if change is not None:
            held = _field(base.table, base, BAG, "_inventoryChangeData")
            got = C.decode_value(held.desc, held.encode())
            change(got.children[1])
            raw = got.encode()
        a.children[:] = C.decode_value(a.desc, raw).children
        for c in a.children:
            c.parent = a
        a._touch()
    return _blob("iteminfo", key, put)


def _bag(key: int, value, member: str | None = None) -> dict:
    return {"key": key, "op": "set", "new": value,
            "field": "inventory_change_data"
                     + (f".value.{member}" if member else "")}


def _bag_now(res: E.TableResult, key: int):
    base, _dlc = lazies("iteminfo")
    return [C.to_py(_field(t, base, key, "_inventoryChangeData"))["value"]
            for t in _tables("iteminfo", res)]


def test_a_part_the_bytes_emptied_filled_again_by_name_says_so():
    res = build("iteminfo", [_part()], [_bag(BAG, 5, "m0")])
    assert all(v["m0"] == 5 for v in _bag_now(res, BAG))
    note, = _lost(res, "mod 2")
    assert "'mod 1'" in note


def test_a_value_in_something_new_from_the_bytes_says_whose_it_was():
    """A drop, a shop row, a part of an item: each new from one mod's
    bytes, and another mod changes a value in it by name."""
    base, _dlc = lazies("iteminfo")
    key = next(r.key for r in base.table.records
               if base.entry_name(r.key) == NO_BAG)
    res = build("iteminfo", [_part(lambda v: C.set_node(
        v.child("m0"), 1), key)], [_bag(key, 9, "m0")])
    assert all(v["m0"] == 9 for v in _bag_now(res, key))
    assert "'mod 1'" in _lost(res, "mod 2")[0]

    res = build("dropsetinfo", [_blob("dropsetinfo", DROPS, _new_drop)],
                [_amount(NEW_ITEM, 9)])
    assert dict(_listed(res))[NEW_ITEM] == 9
    assert "'mod 1'" in _lost(res, "mod 2")[0]

    def row(f):
        lst = f["_stockDataList"]
        r = _put(lst, lst.children[3].encode())
        for path in (H._RAW_Q, H._BODY):
            C.set_node(H._get(r, path), NEW_ITEM)
        C.set_node(r.child("m1"), 5)
        C.set_node(r.child("m5"), len(lst.children) - 1)
        C.set_node(r.child("m6"), 900)
    store, _dlc = lazies("storeinfo")
    side = H._side(_field(store.table, store, 3302,
                          "_stockDataList").children[3])
    res = build("storeinfo", [_blob("storeinfo", 3302, row)], [
        {"key": 3302, "op": "list_set", "field": "stock_data_list",
         "where": {"item_key": NEW_ITEM, "flag_c": int(side in "BX"),
                   "flag_b": int(side in "SX")}, "new": {"raw_a": 9}}])
    assert not res.refused, res.refused
    assert "'mod 1'" in _lost(res, "mod 2")[0]


@pytest.mark.parametrize("own", [
    _whole(5) if GAME is not None else None, _amount(103, 5)])
@pytest.mark.parametrize("bytes_last", [True, False])
def test_an_amount_lost_to_a_mods_name_and_its_bytes_is_said(own,
                                                             bytes_last):
    """Whichever of the two the later mod gives first: its bytes set the
    amount, so what another mod gave there is lost with a message."""
    mod = [own, _blob("dropsetinfo", DROPS, _high(1, 5))]
    res = build("dropsetinfo", [_amount(103, 9)],
                mod if bytes_last else mod[::-1])
    assert not res.refused, res.refused
    assert dict(_listed(res))[103] == 5
    note, = _lost(res, "mod 2")
    assert "'mod 1'" in note


def test_a_drop_lost_to_a_mods_name_and_its_bytes_is_said():
    gone = {"key": DROPS, "op": "list_remove", "field": "drops", "index": 1}
    res = build("dropsetinfo", [_amount(103, 9)], [
        gone, _blob("dropsetinfo", DROPS, _cut_103)])
    assert not res.refused, res.refused
    note, = _lost(res, "mod 2")
    assert "leaves it out" in note and "'mod 1'" in note


def test_two_mods_with_one_order_lose_nothing():
    for change in (_first_to(3), _reverse):
        held = _blob("dropsetinfo", DROPS, change)
        res = build("dropsetinfo", [held], [held])
        assert not res.refused and not _lost(res, "mod 2"), res.notes
    held = _blob("dropsetinfo", DROPS, _reverse)
    res = build("dropsetinfo", [_whole_turned()], [held])
    assert not res.refused and not _lost(res, "mod 2"), res.notes
    turned = _listed(res)
    # bytes that move a drop where the first mod's order has it already
    res = build("dropsetinfo", [_whole_turned()],
                [_blob("dropsetinfo", DROPS, _first_to(1))])
    assert _listed(res) == turned and not _lost(res, "mod 2"), res.notes
    # and one that is put elsewhere
    for one, two in ((3, 2), (2, 3)):
        res = build("dropsetinfo",
                    [_blob("dropsetinfo", DROPS, _first_to(one))],
                    [_blob("dropsetinfo", DROPS, _first_to(two))])
        note, = _lost(res, "mod 2")
        assert "_list[0]" in note and "another place" in note


@pytest.mark.parametrize("bytes_last", [True, False])
def test_a_part_that_is_there_with_another_value_isnt_left_out(bytes_last):
    base, _dlc = lazies("iteminfo")
    key = next(r.key for r in base.table.records
               if base.entry_name(r.key) == NO_BAG)
    mod = [_bag(key, 9, "m1"), _part(lambda v: C.set_node(
        v.child("m1"), 0), key)]
    res = build("iteminfo", mod if bytes_last else mod[::-1])
    assert len(res.refused) == 2 and not res.touched, res.refused
    for _b, why in res.refused:
        assert "two values" in why and "leave out" not in why, why
        assert " 9 (" in why and "0" in why.partition(" 9 (")[2]


@pytest.mark.parametrize("bytes_last", [True, False])
def test_a_part_emptied_and_filled_by_name_beside_the_bytes(bytes_last):
    """The mod's bytes count on the part as the game has it, so they and
    the change that empties it are refused; the value stands."""
    held = _part(lambda v: C.set_node(v.child("m1"), 1))
    named = [_bag(BAG, None), _bag(BAG, 5, "m0")]
    res = build("iteminfo", [*named, held] if bytes_last
                else [held, *named])
    assert len(res.refused) == 2, res.refused
    assert all("neither is written" in w for _b, w in res.refused)
    base, _dlc = lazies("iteminfo")
    was = C.to_py(_field(base.table, base, BAG,
                         "_inventoryChangeData"))["value"]
    now = C.to_py(_field(_after("iteminfo", res), base, BAG,
                         "_inventoryChangeData"))["value"]
    assert now == {**was, "m0": 5}


def test_bytes_that_count_on_a_part_another_mod_emptied_are_refused():
    res = build("iteminfo", [_bag(BAG, None)], [
        _bag(BAG, 5, "m0"),
        _part(lambda v: C.set_node(v.child("m1"), 1))])
    [(bi, why)] = res.refused
    assert bi.intent.field == "_blob_b64"
    assert "emptied by 'mod 1'" in why


@pytest.mark.parametrize("op", ["list_insert", "list_append"])
@pytest.mark.parametrize("high", [2, 7])
@pytest.mark.parametrize("order", ["xnb", "xbn", "bxn", "nxb", "bnx"])
def test_a_mods_own_copy_goes_with_the_removal_it_is_for(op, high, order):
    """The mod takes drop 103 out by name, puts its own in, and its bytes
    change the game's: no order of the three leaves the drop there
    twice."""
    own = {**_whole(high)["new"][1]}
    new = {"key": DROPS, "op": op, "field": "drops", "new": own}
    if op == "list_insert":
        new["index"] = 1
    parts = {"x": {"key": DROPS, "op": "list_remove", "field": "drops",
                   "index": 2 if order[0] == "n" and op == "list_insert"
                   or order == "bnx" and op == "list_insert" else 1},
             "n": new, "b": _blob("dropsetinfo", DROPS, _high(1, 9))}
    res = build("dropsetinfo", [parts[c] for c in order])
    assert len(res.refused) == 3 and not res.touched, (
        res.refused, res.touched and _listed(res))
    # the bytes that say the same as the two are one change with them
    if order == "xnb" and op == "list_insert":
        res = build("dropsetinfo", [
            parts["x"], parts["n"],
            _blob("dropsetinfo", DROPS, _high(1, high, 2))])
        assert [d for d in _listed(res) if d[0] == 103] == [(103, high)]


@pytest.mark.parametrize("op", ["list_insert", "list_append"])
@pytest.mark.parametrize("high", [2, 9])
@pytest.mark.parametrize("bytes_high", [None, 9, 5])
@pytest.mark.parametrize("order", ["xnb", "xbn", "bxn"])
def test_a_mods_own_copy_goes_when_the_bytes_move_the_drop(
        op, high, bytes_high, order):
    """Bytes that put the drop in another place, with its amount changed
    or not, speak about it as well: the mod's own copy never stands
    beside it."""
    def move(f):
        lst = f["_list"]
        if bytes_high is not None:
            C.set_node(_drop(lst.children[1])[1].child("m7"), bytes_high)
        lst.children.append(lst.children.pop(1))
        lst._touch()
    new = {"key": DROPS, "op": op, "field": "drops",
           "new": {**_whole(high)["new"][1]}}
    if op == "list_insert":
        new["index"] = 1
    parts = {"x": {"key": DROPS, "op": "list_remove", "field": "drops",
                   "index": 3 if order == "bxn" else 1},
             "n": new, "b": _blob("dropsetinfo", DROPS, move)}
    res = build("dropsetinfo", [parts[c] for c in order])
    if res.touched:
        assert len([d for d in _listed(res) if d[0] == 103]) == 1, (
            _listed(res), res.refused)
    if order == "xnb" and op == "list_append" and high == (bytes_high or 2):
        # (the two by name make the very list the bytes hold)
        assert not res.refused, res.refused
        assert _listed(res)[-1] == (103, high)
    elif order != "bxn":
        assert len(res.refused) == 3 and not res.touched, res.refused


def test_bytes_before_a_whole_list_with_another_amount():
    """The list still has the drop, so nothing takes it out: the two give
    one place two values, and the reason says which."""
    res = build("dropsetinfo", [
        _blob("dropsetinfo", DROPS, _high(1, 5)), _whole(9)])
    assert len(res.refused) == 2 and not res.touched, res.refused
    for _b, why in res.refused:
        assert "two values" in why and "takes that out" not in why, why
        assert "the bytes 0500" in why and " 9 (" in why, why
    # one that leaves the drop out does take it out
    res = build("dropsetinfo", [
        _blob("dropsetinfo", DROPS, _high(1, 5)), _whole(9, cut=True)])
    assert len(res.refused) == 2 and not res.touched, res.refused
    assert all("takes that out" in w for _b, w in res.refused), res.refused


# -- which place a new element stands in, and which one it stands for ----

STAGES = 1000290        # a quest with 10 stages
LEVELS = 5205           # a skill with 5 levels, each about the same buffs
PARTS = 10129           # a skill with several levels alike


def _nums(stem: str, key: int, name: str, *mods: dict[int, int]):
    """The numbers of list ``name`` in the base table and the DLC's copy,
    after mods whose bytes put a number at each place (at the end: -1);
    and the build."""
    base, _dlc = lazies(stem)
    was = _ints(base.table, base, key, name)

    def now(mod):
        out = [mod.get(i, v) for i, v in enumerate(was)]
        return out + [mod[-1]] if -1 in mod else out
    res = build(stem, *([_blob(stem, key, _values(name, now(m)))]
                        for m in mods))
    return was, [_ints(t, base, key, name)
                 for t in _tables(stem, res)], res


@pytest.mark.parametrize("mods", [
    ({3: 1111111}, {2: 2222222}), ({2: 1111111}, {3: 2222222}),
    ({4: 4444444}, {3: 3333333}, {2: 2222222}),
    ({3: 3333333}, {2: 2222222}, {4: 4444444}),
    ({0: 1111111}, {1: 2222222}), ({9: 1111111}, {8: 2222222}),
    ({-1: 1111111}, {9: 2222222}), ({9: 2222222}, {-1: 1111111}),
    ({9: 2222222}, {8: 3333333}, {-1: 1111111})])
def test_neighbours_two_mods_replace_keep_their_places(mods):
    was, both, _res = _nums("questinfo", STAGES, "_stageList", *mods)
    put = {i: v for m in mods for i, v in m.items()}
    want = [put.get(i, v) for i, v in enumerate(was)] + \
        ([put[-1]] if -1 in put else [])
    for got in both:
        assert got == want


def _pre(e: C.Node) -> C.Node:
    """The buff ``e``'s own values."""
    return e.children[0].child("value").child("pre")


def _buffs(level: C.Node) -> C.Node:
    return level.children[0]


def _level(at: int, member: str, value: int):
    def change(f):
        C.set_node(_pre(_buffs(f["_buffLevelList"].children[at])
                        .children[0]).child(member), value)
    return change


def _skill(key: int, *changes) -> dict:
    def change(f):
        for c in changes:
            c(f)
    return _blob("skill", key, change)


def _levels(t, key: int, member: str) -> list[list[int]]:
    """``member`` of every buff, level by level."""
    base, _dlc = lazies("skill")
    return [[int(_pre(x).child(member).value) for x in _buffs(e).children]
            for e in _field(t, base, key, "_buffLevelList").children]


@pytest.mark.parametrize("turned", [False, True])
def test_neighbouring_levels_two_mods_replace_keep_their_places(turned):
    mods = [[_skill(LEVELS, _level(3, "m8", 333))],
            [_skill(LEVELS, _level(2, "m8", 222))]]
    res = build("skill", *(mods[::-1] if turned else mods))
    for t in _tables("skill", res):
        now = [x[0] for x in _levels(t, LEVELS, "m8")]
        assert (now[2], now[3]) == (222, 333)
        assert 222 not in (now[:2] + now[3:])


def _less(at: int):
    """Level ``at`` without its first buff."""
    def change(f):
        buffs = _buffs(f["_buffLevelList"].children[at])
        buffs.children.pop(0)
        buffs._touch()
    return change


def _no_level(at: int):
    def change(f):
        _cut(f["_buffLevelList"], at)
    return change


def _named_level(at: int, value: int) -> dict:
    return {"key": LEVELS, "op": "set", "new": value,
            "field": f"_buffLevelList[{at}].m0[1].m0.value.pre.m25"}


@pytest.mark.parametrize("cut", ["a buff", "the level"])
@pytest.mark.parametrize("named_at", [2, 3])
@pytest.mark.parametrize("bytes_last", [True, False])
@pytest.mark.parametrize("one_mod", [True, False])
def test_a_change_to_one_level_never_lands_on_another(
        cut, named_at, bytes_last, one_mod):
    """All levels are about the same buffs. Bytes take a buff out of level
    2, or the level itself, and change level 3; a change by name to one
    of the two stays on that level, or a message says it is gone."""
    base, _dlc = lazies("skill")
    was = _levels(base.table, LEVELS, "m25")
    held = _skill(LEVELS, _less(2), _level(3, "m25", 4)) \
        if cut == "a buff" else \
        _skill(LEVELS, _no_level(2), _level(2, "m25", 4))
    # (by name after the bytes a mod counts its own list)
    at = named_at
    if one_mod and not bytes_last and cut == "the level":
        if at == 2:
            return                      # it has no such level any more
        at = 2
    both = [_named_level(at, 9), held]
    if not bytes_last:
        both.reverse()
    res = build("skill", both) if one_mod else \
        build("skill", *([x] for x in both))
    now = _levels(_after("skill", res), LEVELS, "m25") if res.touched \
        else was
    nines = [x for x in now if 9 in x]
    said = " ".join([*(w for _b, w in res.refused),
                     *(n for n in res.notes if "lost" in n)])
    if named_at == 3:
        [row] = nines
        assert row == [4, 9, *was[3][2:]], (now, said)
    elif not nines:
        assert said, res.notes
    else:
        assert [x[-1] for x in nines] == [9] and len(now) == len(was)
        assert now.index(nines[0]) == 2 and cut == "a buff"
    # what the bytes give level 3 is in no other one
    assert all(x[0] != 4 or x[-1] in (9, was[3][-1]) for x in now)


@pytest.mark.parametrize("first, second", [(4, 2), (2, 4)])
def test_two_levels_made_alike_both_stay(first, second):
    """Two mods each cut the only buff of a level, so both come out
    empty: they are two levels all the same."""
    base, _dlc = lazies("skill")
    was = [len(x) for x in _levels(base.table, PARTS, "m25")]
    res = build("skill", [_skill(PARTS, _less(first))],
                [_skill(PARTS, _less(second))])
    want = [n - (i in (first, second)) for i, n in enumerate(was)]
    for t in _tables("skill", res):
        assert [len(x) for x in _levels(t, PARTS, "m25")] == want


@pytest.mark.parametrize("stem, key, name, one, two", [
    ("questinfo", STAGES, "_stageList", 2, 5),
    ("questinfo", STAGES, "_stageList", 5, 2),
    ("questinfo", STAGES, "_stageList", 3, 2),
    ("itemgroupinfo", 17329, "_itemInfoList", 0, 1),
    ("itemgroupinfo", 17329, "_itemInfoList", 1, 0)])
def test_two_elements_two_mods_make_the_same_both_stay(stem, key, name,
                                                       one, two):
    new = 1111111 if stem == "questinfo" else 1003828
    was, both, res = _nums(stem, key, name, {one: new}, {two: new})
    for got in both:
        assert got[:len(was)] == [
            new if i in (one, two) else v for i, v in enumerate(was)]
    assert not any("added twice" in n for n in res.notes)
    # the same place twice is one element
    was, both, _res = _nums(stem, key, name, {one: new}, {one: new})
    assert all(got.count(new) == 1 for got in both)


def test_an_append_isnt_the_element_other_bytes_put_in_a_place():
    base, _dlc = lazies("questinfo")
    was = _ints(base.table, base, STAGES, "_stageList")
    held = _blob("questinfo", STAGES, _values(
        "_stageList", [*was[:2], 1111111, *was[3:]]))
    res = build("questinfo", [held], [
        {"key": STAGES, "op": "list_append", "field": "_stageList",
         "new": 1111111}])
    for t in _tables("questinfo", res):
        assert _ints(t, base, STAGES, "_stageList") == [
            *was[:2], 1111111, *was[3:], 1111111]


def test_a_move_inside_a_level_another_mod_replaces_is_said():
    """The one change a mod made there was the order of two buffs."""
    key = 60012

    def move(f):
        buffs = _buffs(f["_buffLevelList"].children[2])
        buffs.children.append(buffs.children.pop(0))
        buffs._touch()

    def other(f):
        C.set_node(_pre(_buffs(f["_buffLevelList"].children[2])
                        .children[1]).child("m8"), 1)
    res = build("skill", [_skill(key, move)], [_skill(key, other)])
    assert not res.refused, res.refused
    note, = _lost(res, "mod 2")
    assert "'mod 1'" in note


def test_bytes_put_a_run_in_the_place_of_the_ones_it_comes_for():
    """The mod takes two neighbours out and puts three in: they go where
    those two were, also beside what another mod changed there."""
    base, _dlc = lazies("questinfo")
    was = _ints(base.table, base, STAGES, "_stageList")
    mine = _blob("questinfo", STAGES, _values(
        "_stageList", [*was[:3], 3333333, 4444444, 5555555, *was[5:]]))
    other = _blob("questinfo", STAGES, _values(
        "_stageList", [*was[:5], 6666666, *was[6:]]))
    want = [*was[:3], 3333333, 4444444, 5555555, 6666666, *was[6:]]
    for mods in ([mine], [other]), ([other], [mine]):
        for t in _tables("questinfo", build("questinfo", *mods)):
            assert _ints(t, base, STAGES, "_stageList") == want


# -- what a mod takes out by name in something its bytes replace ---------

DRAIN = 12486           # levels 0 and 1 with a buff of type 5 and one of 12
QUEST = 1000741         # filter 2 lists 3 things; the last one names 1203
FILTERS = "_questDialogFilterDataList"
TRADE = 5522            # 55 rows, all sold only; 61 in the DLC's copy


def _things(t, at: int = 2) -> list[list[int]]:
    """What each thing in list ``m1`` of filter ``at`` of the quest names."""
    base, _dlc = lazies("questinfo")
    e = _field(t, base, QUEST, FILTERS).children[at]
    return [[int(c.value) for c in _names_in(x).children]
            for x in e.children[0].child("m1").children]


def _names_in(thing: C.Node) -> C.Node:
    return thing.child("m0").child("pre").child("m0")


def _quest(change) -> dict:
    """The quest's bytes with the last thing of filter 2 first, after
    ``change`` of the list."""
    def go(f):
        lst = f[FILTERS].children[2].children[0].child("m1")
        lst.children.insert(0, lst.children.pop())
        change(lst)
        lst._touch()
    return _blob("questinfo", QUEST, go)


def _buff(at: int, member: str, value: int, cut: bool = False) -> dict:
    """The skill's bytes with a value of buff ``at`` of level 1 changed,
    and without its first buff (``cut``)."""
    def change(f):
        buffs = _buffs(f["_buffLevelList"].children[1])
        C.set_node(_pre(buffs.children[at]).child(member), value)
        if cut:
            buffs.children.pop(0)
            buffs._touch()
    return _blob("skill", DRAIN, change)


def _neither(res: E.TableResult, what: str) -> None:
    assert len(res.refused) == 2 and not res.touched, res.refused
    for _b, w in res.refused:
        assert what in w and "neither is written" in w


_NO_BUFF = {"key": DRAIN, "op": "list_remove", "index": 0,
            "field": "_buffLevelList[1].m0"}


@pytest.mark.parametrize("named, held", [
    (_NO_BUFF, lambda: _buff(1, "m8", 777)),
    # the buff that goes is the one the bytes change
    (_NO_BUFF, lambda: _buff(0, "m25", 1)),
    # the level itself is
    ({**_NO_BUFF, "field": "_buffLevelList", "index": 1},
     lambda: _buff(1, "m8", 777))])
def test_a_buff_taken_out_by_name_isnt_put_back_by_the_mods_bytes(named,
                                                                  held):
    """The bytes give the level's type or the like another value, so to
    them it is a new level, with every buff in it."""
    _neither(build("skill", [named, held()]), "list_remove of _buffLevelList")


def test_a_buff_both_ways_out_of_a_level_the_bytes_replace():
    """Both are one change then, and the rest of the bytes is written."""
    res = build("skill", [_NO_BUFF, _buff(1, "m8", 777, cut=True)])
    assert not res.refused, res.refused
    for t in _tables("skill", res):
        assert _levels(t, DRAIN, "m8")[:2] == [[0, 0], [777]]
    # the bytes first: the removal is made in the level they put in
    res = build("skill", [_buff(1, "m8", 777), _NO_BUFF])
    assert not res.refused, res.refused
    for t in _tables("skill", res):
        assert _levels(t, DRAIN, "m8")[:2] == [[0, 0], [777]]


@pytest.mark.parametrize("both", [False, True])
def test_a_removal_in_a_part_the_bytes_make_another_type(both):
    """No list element is replaced here: a part of buff 1 gets another type
    whose values are the same kind of list."""
    key, at = 259, "_buffLevelList[0].m0[1].m0.value.value.m0"
    left = []

    def change(f):
        part = _buffs(f["_buffLevelList"].children[0]).children[1].children[
            0].child("value").child("value").child("m0")
        assert part.kind == C.VARIANT and int(part.children[0].value) == 1
        part.children[0] = C.decode_value(
            part.desc, b"\x02" + part.encode()[1:]).children[0]
        part._touch()
        if both:
            part.children[-1].children.pop(0)
            part.children[-1]._touch()
        left.append(part.encode())
    res = build("skill", [
        {"key": key, "op": "list_remove", "field": f"{at}.value", "index": 0},
        _blob("skill", key, change)])
    if not both:
        _neither(res, f"put {at} in anew")
        return
    assert not res.refused, res.refused
    base, _dlc = lazies("skill")
    lst = _field(_after("skill", res), base, key, "_buffLevelList")
    assert _buffs(lst.children[0]).children[1].children[0].child(
        "value").child("value").child("m0").encode() == left[0]


def test_a_buff_another_mod_took_out_is_lost_with_a_message():
    res = build("skill", [_NO_BUFF], [_buff(1, "m8", 777)])
    assert not res.refused, res.refused
    note, = _lost(res, "mod 2")
    assert "'mod 1'" in note


_DEEP = {"key": QUEST, "field": f"{FILTERS}[2].m0.m1[2].m0.pre.m0"}


@pytest.mark.parametrize("named", [
    {"key": QUEST, "op": "list_remove", "field": f"{FILTERS}[2].m0.m1",
     "index": 1},
    # one level deeper, by its place and as an empty list
    {**_DEEP, "op": "list_remove", "index": 0},
    {**_DEEP, "op": "set", "new": []}])
def test_a_thing_taken_out_by_name_isnt_put_back_by_the_mods_bytes(named):
    base, _dlc = lazies("questinfo")
    assert _things(base.table) == [[], [], [1203]]
    _neither(build("questinfo", [named, _quest(lambda _l: None)]), FILTERS)


def test_a_list_by_name_is_held_against_its_own_one_in_the_bytes():
    """The bytes move the thing the list is in: the thing at its place now
    is another one, whose list happens to be what the mod gives."""
    def other(lst):
        C.set_node(_names_in(lst.children[0]).children[0], 1300)
    _neither(build("questinfo", [{**_DEEP, "op": "set", "new": []},
                                 _quest(other)]), "the value []")
    res = build("questinfo", [{**_DEEP, "op": "list_set", "index": 0,
                               "new": 1300}, _quest(other)])
    assert not res.refused, res.refused
    for t in _tables("questinfo", res):
        assert _things(t) == [[1300], [], []]


def test_a_thing_both_ways_out_in_one_the_bytes_move():
    def empty(lst):
        names = _names_in(lst.children[0])
        names.children.clear()
        names._touch()
    res = build("questinfo", [{**_DEEP, "op": "list_remove", "index": 0},
                              _quest(empty)])
    assert not res.refused, res.refused
    for t in _tables("questinfo", res):
        assert _things(t) == [[], [], []]


def test_a_removal_isnt_held_against_a_new_element_like_the_one_that_goes():
    """The bytes keep level 1 as the game has it and add one like it."""
    def more(f):
        lst = f["_buffLevelList"]
        new = _put(lst, lst.children[1].encode())
        C.set_node(_pre(_buffs(new).children[1]).child("m8"), 777)
    base, _dlc = lazies("skill")
    was = _levels(base.table, DRAIN, "m8")
    res = build("skill", [{**_NO_BUFF, "field": "_buffLevelList"},
                          _blob("skill", DRAIN, more)])
    assert not res.refused, res.refused
    for t in _tables("skill", res):
        assert _levels(t, DRAIN, "m8") == [*was[1:], [0, 777]]


# -- a shop's counts in a mod's bytes ------------------------------------

def _trade(row: int = 0) -> C.Node:
    base, _dlc = lazies("storeinfo")
    return _field(base.table, base, TRADE, "_stockDataList").children[row]


def _where_row(row: int = 0) -> dict:
    return {"key": TRADE, "field": "stock_data_list", "where": {
        "item_key": H._item(_trade(row)), "flag_c": 0, "flag_b": 1}}


def _counted(t) -> tuple[int, int, int, int]:
    base, _dlc = lazies("storeinfo")
    return (*(int(_field(t, base, TRADE, n).value) for n in (
        "_buyableStockCount", "_sellableStockCount", "_hasRestoreItem")),
        len(_field(t, base, TRADE, "_stockDataList").children))


def _again(res: E.TableResult) -> bytes:
    """The base table built a second time, from the op log."""
    base, _dlc = lazies("storeinfo")
    log = sorted((op for ops in res.ops.values() for op in ops
                  if not op.get("dlc")),
                 key=lambda op: (op["mod_id"], op["seq"]))
    got = E.build_table_207("storeinfo.pabgb", base.table.body,
                            base.table.header, [E.BatchIntent(
                                op["mod_id"], op["mod_name"], op["seq"],
                                E.intent_from_json(op["intent"]))
                                for op in log], game="game 2.07.03")
    assert not got.refused, got.refused
    return got.new_body


@pytest.mark.parametrize("count_first", [True, False])
@pytest.mark.parametrize("by_bytes", [True, False])
@pytest.mark.parametrize("field, value", [
    ("_sellableStockCount", 77), ("_buyableStockCount", 3),
    ("_hasRestoreItem", 1)])
@pytest.mark.parametrize("change, gone", [
    ({"op": "list_set", "new": {"raw_a": 5}}, 0),
    ({"op": "list_remove"}, 1), ("price", 0), ("cut", 1)])
def test_a_shops_count_from_bytes_is_a_wish_like_a_named_one(
        change, gone, field, value, by_bytes, count_first):
    """The other mod's change to the rows is written, CDUMM counts them in
    both tables, and a note says the value isn't used."""
    def rows(f):
        lst = f["_stockDataList"]
        if change == "cut":
            _cut(lst, 0)
        else:
            C.set_node(lst.children[0].child("m1"), 5)
    other = _blob("storeinfo", TRADE, rows) if isinstance(change, str) \
        else {**_where_row(), **change}
    count = _blob("storeinfo", TRADE, lambda f: C.set_node(
        f[field], value)) if by_bytes else \
        {"key": TRADE, "op": "set", "field": field, "new": value}
    mods = [[count], [other]]
    res = build("storeinfo", *(mods if count_first else mods[::-1]))
    assert not res.refused, res.refused
    base_t, copy = _tables("storeinfo", res)
    assert _counted(base_t) == (0, 55 - gone, 0, 55 - gone)
    assert _counted(copy) == (0, 61 - gone, 0, 61 - gone)
    note, = [n for n in res.notes if "isn't used" in n]
    who = "mod 1" if count_first else "mod 2"
    assert note.startswith(f"'{who}'") and f".{field} " in note
    assert f"({value})" in note
    assert _again(res) == res.new_body


def test_a_shops_count_from_bytes_alone_is_written_as_given():
    res = build("storeinfo", [_blob("storeinfo", TRADE, lambda f: C.set_node(
        f["_sellableStockCount"], 77))])
    assert not res.refused, res.refused
    base_t, copy = _tables("storeinfo", res)
    assert _counted(base_t)[1] == _counted(copy)[1] == 77
    assert _again(res) == res.new_body


@pytest.mark.parametrize("count, noted", [(54, False), (77, True),
                                          (None, False)])
def test_a_count_that_is_right_for_the_bytes_own_rows_needs_no_note(count,
                                                                    noted):
    def change(f):
        _cut(f["_stockDataList"], 0)
        if count is not None:
            C.set_node(f["_sellableStockCount"], count)
    res = build("storeinfo", [_blob("storeinfo", TRADE, change)])
    assert not res.refused, res.refused
    for t, n in zip(_tables("storeinfo", res), (54, 60), strict=True):
        assert _counted(t) == (0, n, 0, n)
    assert any("isn't used" in n for n in res.notes) == noted


def test_a_count_from_bytes_that_only_move_rows_isnt_left_out_unsaid():
    """The rows' places stay the shop's, so nothing counts them: the count
    is written as one given alone is."""
    def change(f):
        lst = f["_stockDataList"]
        lst.children.append(lst.children.pop(0))
        lst._touch()
        C.set_node(f["_sellableStockCount"], 77)
    res = build("storeinfo", [_blob("storeinfo", TRADE, change)])
    assert not res.refused, res.refused
    assert _counted(_after("storeinfo", res))[1] == 77
