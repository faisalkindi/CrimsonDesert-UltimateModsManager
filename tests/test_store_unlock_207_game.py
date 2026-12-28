"""The unlock (``sub_data``) of a new store row, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). The unlocks are the game's own.
"""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_hooks_207 as H

from . import test_record_blob_207_game as blob
from .test_dlc_new_store_207_game import _add, _build, _stock, items
from .test_format3_207_storeinfo_game import GAME, NEW_ITEM, STORE
from .test_match_207_game import lazies

__all__ = ["items"]

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def _lock(know: int, b: int, c: int, **kw) -> dict:
    return {"flag": 1, "lookup_b": b, "lookup_c": c, "lookup_a": {
        "tail_a": 0, "tail_b": 0, "tail_c": 1, **kw,
        "tree": {"case": "ConditionData", "data": {
            "base": {"tag": 36},
            "option_block": {"option_present": 0, "option_data": None},
            "variant": {"type": "ConditionData_CheckKnowledge", "body": {
                "knowledge_key": know, "field_at_28": 1,
                "field_at_32": 0}}}}}}


def _a_lock() -> tuple[bytes, int, int, int]:
    """The unlock of one of the game's rows, and what it holds."""
    base, _dlc = lazies("storeinfo")
    i = base.field_names().index("_stockDataList")
    for rec in base.table.records:
        for row in base.table.vanilla_field(rec, i).children:
            raw = row.child("m15").encode()
            if raw[:6] == b"\1\1\1\3\x24\0" and len(raw) == 28 \
                    and raw[-9] == 1 and raw[10:15] == b"\1\0\0\0\0":
                return (raw, struct.unpack_from("<I", raw, 6)[0],
                        *struct.unpack_from("<II", raw, 20))
    raise AssertionError("no such row")


def test_a_new_row_unlocked_by_a_knowledge(items):
    raw, know, b, c = _a_lock()
    base, _dlc = lazies("storeinfo")
    res = _build("storeinfo", items,
                 [_add(NEW_ITEM, sub_data=_lock(know, b, c))],
                 live_in=lambda stem, k: True)
    assert not res.refused, res.refused
    new = C.frame_table(res.new_body, res.new_header, base.table.fields,
                        base.table.frame.key_size, table="storeinfo")
    assert _stock(base, new, STORE)[NEW_ITEM].child("m15").encode() == raw


def test_unlocks_that_arent_written(items):
    _raw, know, b, c = _a_lock()
    odd = _lock(know, b, c)
    odd["lookup_a"]["tree"] = {"case": "UnaryOp",
                               "child": odd["lookup_a"]["tree"]}
    for sub, why in ((_lock(know, b + 1, c), "what they name isn't known"),
                     (_lock(know, b, c, tail_a=1), "one CheckKnowledge"),
                     (odd, "one CheckKnowledge"),
                     ({"flag": 1, "lookup_a": 5}, "sub_data")):
        res = _build("storeinfo", items, [_add(NEW_ITEM, sub_data=sub)])
        assert why in res.refused[0][1], res.refused
        assert not res.touched
    res = _build("storeinfo", items,
                 [_add(NEW_ITEM, sub_data=_lock(know, b, c))],
                 live_in=lambda stem, k: stem != "knowledgeinfo")
    assert "knowledgeinfo" in res.refused[0][1]


def _whole(op: str, item: int, sub, **kw) -> dict:
    """The shop's row of ``item``, given whole by ``op``."""
    base, _dlc = lazies("storeinfo")
    rows = []
    for i, r in _stock(base, base.table, STORE).items():
        row = {**_add(i)["new"], "flag_b": int(r.child("m9").value),
               "flag_c": int(r.child("m10").value),
               "raw_c": int(r.child("m3").value)}
        del row["sub_data"]
        rows.append({**row, "sub_data": sub, **kw} if i == item else row)
    if op == "set":
        return {"key": STORE, "op": "set", "field": "stock_data_list",
                "new": rows}
    return {"key": STORE, "op": "list_set", "field": "stock_data_list",
            "where": {"item_key": item},
            "new": next(r for r in rows if "sub_data" in r)}


def _locked(res, item: int) -> C.Node:
    base, _dlc = lazies("storeinfo")
    new = C.frame_table(res.new_body, res.new_header, base.table.fields,
                        base.table.frame.key_size, table="storeinfo")
    return _stock(base, new, STORE)[item]


SOLD = 6001             # shop 3101 sells it, with another kind of unlock


@pytest.mark.parametrize("op", ["set", "list_set"])
def test_a_row_the_shop_has_takes_the_unlock(items, op):
    raw, know, b, c = _a_lock()
    res = _build("storeinfo", items, [_whole(op, SOLD, _lock(know, b, c))],
                 live_in=lambda stem, k: True)
    assert not res.refused, res.refused
    assert _locked(res, SOLD).child("m15").encode() == raw
    assert not any("unlock" in n for n in res.notes)
    # the shop keeps its other rows' unlocks
    base, _dlc = lazies("storeinfo")
    for i, r in _stock(base, base.table, STORE).items():
        if i != SOLD:
            assert _locked(res, i).child("m15").encode() \
                == r.child("m15").encode()


@pytest.mark.parametrize("op", ["set", "list_set"])
def test_an_unlock_without_its_flag_is_one(items, op):
    """Only null or a flag of 0 is no unlock."""
    raw, know, b, c = _a_lock()
    sub = _lock(know, b, c)
    del sub["flag"]
    for s, want in ((sub, raw), ({**sub, "flag": 0}, b"\0")):
        for item, it in ((SOLD, _whole(op, SOLD, s)),
                         (NEW_ITEM, _add(NEW_ITEM, sub_data=s))):
            res = _build("storeinfo", items, [it],
                         live_in=lambda stem, k: True)
            assert not res.refused, res.refused
            assert _locked(res, item).child("m15").encode() == want
    # one that can't be written isn't taken for none
    res = _build("storeinfo", items, [_add(NEW_ITEM, sub_data={})])
    assert "sub_data" in res.refused[0][1]


@pytest.mark.parametrize("op", ["set", "list_set"])
def test_an_unlock_that_isnt_taken_is_said(items, op):
    """The rest of the row is written; its unlock stays, and the Apply
    says which and why. A build from the op log gives the same."""
    from cdumm.engine import format3_207 as E

    from .test_match_207_game import table
    base, _dlc = lazies("storeinfo")
    was = _stock(base, base.table, STORE)[SOLD].child("m15").encode()
    _raw, know, b, c = _a_lock()
    for sub, live, why in (
            (_lock(know, b + 1, c), True, "what they name isn't known"),
            (_lock(know, b, c), False, "knowledgeinfo")):
        res = _build("storeinfo", items, [_whole(op, SOLD, sub, raw_c=77)],
                     live_in=lambda stem, k, live=live: live)
        assert not res.refused, res.refused
        row = _locked(res, SOLD)
        assert row.child("m15").encode() == was
        assert int(row.child("m3").value) == 77
        (note,) = [n for n in res.notes if "unlock" in n]
        assert "'mod 1'" in note and f"item {SOLD}" in note and why in note
        got = E.build_table_207("storeinfo.pabgb", *table("storeinfo"), [
            E.BatchIntent(1, "mod 1", 0, E.intent_from_json(o["intent"]))
            for o in res.ops[STORE]])
        assert got.new_body == res.new_body


def test_the_unlock_a_row_has_already_is_no_change(items):
    base, _dlc = lazies("storeinfo")
    i = base.field_names().index("_stockDataList")
    for rec in base.table.records:
        for row in base.table.vanilla_field(rec, i).children:
            raw = row.child("m15").encode()
            if raw[:6] == b"\1\1\1\3\x24\0" and len(raw) == 28 \
                    and raw[10:15] == b"\1\0\0\0\0" and raw[-9] == 0:
                break
        else:
            continue
        break
    else:
        pytest.skip("no such row")
    js = {**_add(H._item(row))["new"], "lookup_a": rec.key,
          "flag_b": int(row.child("m9").value),
          "flag_c": int(row.child("m10").value),
          "sub_data": _lock(struct.unpack_from("<I", raw, 6)[0],
                            *struct.unpack_from("<II", raw, 20))}
    res = _build("storeinfo", items, [{
        "key": rec.key, "op": "list_set", "field": "stock_data_list",
        "where": {"item_key": H._item(row)}, "new": js}])
    assert not res.refused, res.refused
    assert not any("unlock" in n for n in res.notes), res.notes


@pytest.mark.parametrize("bytes_last", [True, False])
def test_a_rows_unlock_by_name_and_none_in_the_bytes(items, bytes_last):
    """One mod gives the row an unlock, and its bytes of the shop take
    the row's away: which it meant isn't known."""
    _raw, know, b, c = _a_lock()

    def off(f):
        row = next(r for r in f["_stockDataList"].children
                   if H._item(r) == SOLD)
        assert len(row.child("m15").children) > 1
        C.set_node(row.child("m15").children[0], 0)
    held = blob._blob("storeinfo", STORE, off)
    for sub, bad in ((_lock(know, b, c), 2), (None, 0)):
        mod = [_whole("list_set", SOLD, sub), held]
        res = _build("storeinfo", items, mod if bytes_last else mod[::-1],
                     live_in=lambda stem, k: True)
        assert len(res.refused) == bad, res.refused
        assert all("two values" in w for _b, w in res.refused)
        if not bad:
            assert _locked(res, SOLD).child("m15").encode() == b"\0"
