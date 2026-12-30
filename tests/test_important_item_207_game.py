"""``is_important_item`` on a real game 2.07.0x: what the old item table
says of it, then made-up mods that set it.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import zlib
from collections import Counter

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy

from .test_format3_207_dmm_names2_game import FIXTURES, GAME

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

ITEM = 1999001
NAME = "is_important_item"
FIELD = "_lostItemRecoveryType"
_HELD: list = []


def table() -> tuple[bytes, bytes]:
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        _find_pamt_entry,
    )
    if not _HELD:
        _HELD.extend(_extract_from_paz(_find_pamt_entry(p, GAME)) for p in (
            "iteminfo.pabgb", header_path_for("iteminfo.pabgb")))
    return _HELD[0], _HELD[1]


def lazy():
    lz, why = open_lazy("iteminfo", *table())
    assert lz is not None, why
    return lz


def types() -> dict[int, int]:
    lz = lazy()
    i = lz.field_names().index(FIELD)
    return {r.key: lz.table.vanilla_field(r, i).value
            for r in lz.table.records}


def build(*mods: list[dict]) -> E.TableResult:
    batch = [E.BatchIntent(m, f"mod{m}", i, it)
             for m, raw in enumerate(mods, start=1)
             for i, it in enumerate(_parse_intents_block(raw))]
    return E.build_table_207("iteminfo.pabgb", *table(), batch,
                             game="game 2.07.03")


def holds(res: E.TableResult, key: int) -> int:
    assert not res.refused, res.refused
    lz = lazy()
    t = C.frame_table(res.new_body, res.new_header or table()[1],
                      lz.table.fields, lz.table.frame.key_size,
                      table="iteminfo")
    return t.tree(key).child(FIELD).value


def change(key: int, new, field: str = NAME, **kw) -> dict:
    return {"op": "set", "entry": lazy().entry_name(key), "key": key,
            "field": field, "new": new, **kw}


def copy(source: int, *patches) -> dict:
    return {"op": "clone_record", "source_key": source, "new_key": ITEM,
            "patches": [{"path": "string_key", "new": "Test_Item"},
                        *({"path": p, "new": v} for p, v in patches)]}


@pytest.fixture(scope="module")
def held() -> dict[int, int]:
    return types()


@pytest.fixture(scope="module")
def one(held) -> dict[int, int]:
    """An item per number the field holds."""
    return {v: k for k, v in reversed(held.items())}


def test_the_old_flag_is_the_items_whose_number_is_0(held):
    from cdumm.engine import iteminfo_native_parser as P
    from cdumm.semantic.parser import parse_pabgh_index
    body, header = (zlib.decompress((
        FIXTURES / "vanilla_b25116796" / f"iteminfo.{x}.zlib").read_bytes())
        for x in ("pabgb", "pabgh"))
    _ks, at = parse_pabgh_index(header, "iteminfo", body)
    starts = sorted(set(at.values()))
    fields = P.detect_iteminfo_layout(body, starts)
    fields = fields[-1] if isinstance(fields, tuple) else fields
    got = Counter(
        (it[NAME], held[int(it["key"])])
        for it in P.parse_iteminfo_from_bytes(body, starts, fields=fields)
        if not it.get("_opaque_record") and int(it["key"]) in held)
    assert got == {(0, 2): 6147, (1, 0): 654, (0, 1): 1}


def test_a_set_writes_the_number(one):
    assert holds(build([change(one[2], 1)]), one[2]) == 0
    assert holds(build([change(one[0], 0)]), one[0]) == 2
    assert holds(build([change(one[1], 0)]), one[1]) == 1


def test_a_copy_of_an_item_takes_it(one):
    for source, new, want in ((2, 1, 0), (0, 0, 2), (1, 0, 1), (0, 1, 0)):
        res = build([copy(one[source], (NAME, new))])
        assert holds(res, ITEM) == want
        # the op log builds the same table again
        ops = [op for c in res.changes for op in c.get(E.OPS_KEY) or ()]
        again = E.build_table_207("iteminfo.pabgb", *table(), [
            E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                          E.intent_from_json(op["intent"])) for op in ops])
        assert (again.new_body, again.new_header) == (
            res.new_body, res.new_header)


def test_the_value_a_mod_expects_reads_as_it_was(one):
    assert holds(build([change(one[2], 1, old=0)]), one[2]) == 0
    res = build([change(one[2], 0, old=1)])
    assert "expected 1 here, found 0" in res.refused[0][1]


def test_what_is_no_yes_or_no_is_refused(one):
    res = build([copy(one[2], (NAME, 2))])
    assert res.refused[0][1] == \
        "is_important_item is a yes or no (1 or 0), not 2"
    res = build([{**change(one[2], 1), "op": "add"}])
    assert "only a set changes it" in res.refused[0][1]


def test_a_mod_that_names_the_number_too(one):
    own = "lost_item_recovery_type"
    for flag, number in ((1, 0), (0, 1), (0, 2)):
        for pair in (((NAME, flag), (own, number)),
                     ((own, number), (NAME, flag))):
            assert holds(build([copy(one[2], *pair)]), ITEM) == number
            res = build([change(one[2], v, f) for f, v in pair])
            assert holds(res, one[2]) == number
    # one says important and the other not: which was meant isn't known
    res = build([copy(one[2], (NAME, 1), (own, 2))])
    assert "two values" in res.refused[0][1] and NAME in res.refused[0][1]
    res = build([change(one[2], 1), change(one[2], 2, own)])
    assert len(res.refused) == 2


def test_the_note_of_two_mods_gives_the_fields_own_numbers(one):
    key, own = one[2], "lost_item_recovery_type"
    res = build([change(key, 1)], [change(key, 1, own)])
    assert holds(res, key) == 1
    assert [n for n in res.notes if "overrides" in n and "(0 -> 1)" in n]
    res = build([change(key, 1)], [change(key, 0)])
    assert holds(res, key) == 2
    assert [n for n in res.notes if "overrides" in n and "(0 -> 2)" in n]
    # and none where both mean the same number
    res = build([change(key, 1)], [change(key, 0, own)])
    assert not [n for n in res.notes if "overrides" in n]


def test_a_match_reads_it_as_it_was(held, one):
    top = max(held)
    want = {k for k, v in held.items() if v == 0}
    res = build([{"op": "set", "match": {NAME: 1},
                  "field": "max_stack_count", "new": 77}])
    assert not res.refused and res.touched == want and len(want) > 600
    for flag, picked in ((0, held[top] != 0), (1, held[top] == 0)):
        res = build([{"op": "set", "match": {NAME: flag, "key": top},
                      "field": "max_stack_count", "new": 77}])
        assert not res.refused and res.touched == ({top} if picked else set())


def test_the_last_mod_wins(one):
    res = build([change(one[2], 1)],
                [change(one[2], 1, "lost_item_recovery_type")])
    assert holds(res, one[2]) == 1
    res = build([change(one[2], 1, "lost_item_recovery_type")],
                [change(one[2], 0)])
    assert holds(res, one[2]) == 1
