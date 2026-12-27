"""``is_important_item``, which game 2.07.03 keeps as a number
(``_lostItemRecoveryType``: 0 for an important item). Needs no game."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import record_fields_207 as RF
from cdumm.engine import table_names_207 as N

from .test_table_names_207 import _record, _resolve

FIELD = "_lostItemRecoveryType"


def _flag(holds: int = 0) -> N.Resolved:
    tree = _record("ItemInfo")
    r = _resolve("ItemInfo", tree, "is_important_item")
    r.node._val = holds
    return r


def _written(v, holds: int) -> int:
    r = _flag(holds)
    run = SimpleNamespace(game="game 2.07.03")
    return E._Run.encode_int(run, 1, r.node, v, r)


def test_the_name_leads_to_the_number_and_keeps_its_own_name():
    r = _flag()
    assert (r.path, r.transform) == (FIELD, "zero_flag")
    assert r.display == "is_important_item" and not r.positional
    own = _resolve("ItemInfo", _record("ItemInfo"), "lost_item_recovery_type")
    assert (own.path, own.transform) == (FIELD, None)


@pytest.mark.parametrize(("given", "holds", "want"), [
    (1, 2, 0), (1, 1, 0), (1, 0, 0), (True, 2, 0),
    (0, 0, 2), (0, 2, 2), (0, 1, 1), (False, 0, 2)])
def test_yes_is_0_and_no_is_any_other_number(given, holds, want):
    assert _written(given, holds) == want


@pytest.mark.parametrize("given", [2, -1, 0.5, "1", None, [1]])
def test_anything_but_yes_or_no_is_refused(given):
    with pytest.raises(E._Refuse, match="is a yes or no"):
        _written(given, 2)


def test_only_a_set_changes_it():
    r = _flag(2)
    with pytest.raises(E._Refuse, match="only a set changes it, not add"):
        E._Run._combine(SimpleNamespace(), "add", 2, -1, None, r)


def test_a_record_given_whole_reads_back():
    def ok(raw: int, v) -> bool:
        return RF.Readback._number(None, bytes([raw]), v, None, "zero_flag")
    assert ok(0, 1) and ok(2, 0) and ok(1, False)
    assert not ok(2, 1) and not ok(0, 0) and not ok(2, 2) and not ok(0, "1")


def test_the_two_names_of_the_number_agree_or_not():
    assert E._Flag(1) == 0 and E._Flag(0) == 1 and 2 == E._Flag(0)
    assert E._Flag(1) != 2 and 0 != E._Flag(0)
    assert E._Flag(1) == E._Flag(True) and E._Flag(1) != E._Flag(0)
    assert repr(E._Flag(1)) == "1"
