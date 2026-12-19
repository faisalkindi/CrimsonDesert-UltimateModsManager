"""The Format 3 parser keeps DMM's list-op keys (where, merge_key, index).

DMM's Field JSON V3 author guide gives list_remove/list_set a ``where``
(member conditions) or an ``index``, list_merge a ``merge_key``, and
lets every op that adds elements carry them under ``value``. The parser
used to require ``new`` on list_remove, which rejected the whole mod
file, and dropped the other keys.
"""
from __future__ import annotations

import pytest

from cdumm.engine.format3_handler import Format3Intent, _parse_intents_block

ROW = {"lookup_a": 3101, "flag_c": 1, "value": {"raw_q": 1003828}}


def _one(raw: dict) -> Format3Intent:
    base = {"entry": "Store_Her_General", "key": 3101,
            "field": "stock_data_list"}
    base.update(raw)
    (it,) = _parse_intents_block([base])
    return it


def test_list_remove_needs_no_new():
    it = _one({"op": "list_remove", "where": {"value.payload.body": 1}})
    assert it.op == "list_remove"
    assert it.new is None
    assert it.where == {"value.payload.body": 1}


@pytest.mark.parametrize("op", ["array_append", "list_append",
                                "list_extend", "list_union", "list_insert",
                                "list_merge", "list_set"])
def test_value_is_new_for_every_adding_op(op):
    it = _one({"op": op, "value": ROW})
    assert it.new == ROW


def test_new_wins_over_value():
    it = _one({"op": "list_append", "new": ROW, "value": {"x": 1}})
    assert it.new == ROW


def test_where_index_and_merge_key_are_kept():
    it = _one({"op": "list_set", "where": {"index": 2}, "new": ROW})
    assert it.index == 2 and it.where == {"index": 2}
    it = _one({"op": "list_insert", "index": 0, "new": ROW})
    assert it.index == 0
    it = _one({"op": "list_merge", "merge_key": "value.payload.body",
               "new": [ROW]})
    assert it.merge_key == "value.payload.body"


@pytest.mark.parametrize("bad", [
    {"op": "list_remove", "where": [1, 2]},
    {"op": "list_set", "index": "2", "new": ROW},
    {"op": "list_set", "index": True, "new": ROW},
    {"op": "list_merge", "merge_key": 5, "new": ROW},
])
def test_bad_list_keys_are_refused(bad):
    with pytest.raises(ValueError):
        _one(bad)


def test_set_still_needs_new():
    with pytest.raises(ValueError):
        _one({"op": "set"})


def test_plain_set_is_unchanged():
    it = _one({"op": "set", "new": 5})
    assert it == Format3Intent(entry="Store_Her_General", key=3101,
                               field="stock_data_list", op="set", new=5)
    assert it.where is None and it.merge_key is None and it.index is None
