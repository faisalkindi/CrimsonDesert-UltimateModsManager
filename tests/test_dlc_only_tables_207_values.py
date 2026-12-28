"""Numbers with a named type in the tables only a DLC has, and whose change
is left out when an npcfriendlyinfo record breaks the table's rule.

The layout gives a member's width only. A name that says float32
(``_traffic``) reads and writes a decimal in every op, and the summon tags
are 4-byte hashes. Made-up tables; the last tests read a real copy (set
CDUMM_GAME_DIR to a game 2.07.03 folder; read only).
"""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy

from . import test_dlc_only_tables_207 as T
from .test_dlc_only_tables_207 import needs_dlc, real  # noqa: F401

STEM = "factionmanagement"
LOWEST = -struct.unpack("<f", bytes.fromhex("ffff7f7f"))[0]
TRAFFIC = (1.08, 1.5, LOWEST)
#: worker summon tags of game 2.07.03
WORKER_TAGS = (928178593, 558693874, 4163589546)


def _f32(v: float) -> float:
    return struct.unpack("<f", struct.pack("<f", v))[0]


def _faction() -> tuple[bytes, bytes]:
    """One record: three levels with ``TRAFFIC`` (and 0.5 as the refund
    rate), and a worker with ``WORKER_TAGS``."""
    fields, _ks = C.layout_fields(STEM, "2.07.02")
    zero = {n: C._zero(C._plan(d)[1], set()) for n, d in fields
            if n in ("_levelDataList", "_workerDataList")}
    own = {
        "_levelDataList": struct.pack("<I", 3) + b"".join(
            struct.pack("<5Iff", 0, 0, i, 0, 0, t, 0.5)
            + zero["_levelDataList"][28:] for i, t in enumerate(TRAFFIC)),
        # the four lists before the tags are empty
        "_workerDataList": struct.pack("<I", 1) + bytes(16)
        + struct.pack("<4I", 3, *WORKER_TAGS) + zero["_workerDataList"][20:]}
    return T._table("<H", [(700, "Faction_0", b"".join(
        own.get(n) or C._zero(d, set()) for n, d in fields))])


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setitem(T.MADE_UP, STEM, _faction())
    T.pinned.__wrapped__(monkeypatch)


def _build(stem: str, *mods: list[dict], pair=None):
    """The table with the intents of ``mods`` (one list per mod), what was
    refused as (mod number, place in its list, reason), and the notes."""
    pair = pair or T.MADE_UP[stem]
    assert open_lazy(stem, *pair)[0] is not None
    batch = [E.BatchIntent(m, f"Mod {m}", n, it)
             for m, intents in enumerate(mods, 1)
             for n, it in enumerate(_parse_intents_block(
                 [{"entry": "x", **i} if "key" in i and i["key"] == NEW
                  else i for i in intents]))]
    res = E.build_table_207(f"{stem}.pabgb", *pair, batch)
    table = T._table_of(stem, res.new_body or pair[0],
                        res.new_header or pair[1])
    return table, [(bi.mod_id, bi.seq, why) for bi, why in res.refused], \
        res.notes


def _floats(table: C.Table, member: str, key: int = 700) -> list[float]:
    return [struct.unpack("<f", struct.pack("<I", e[member]))[0]
            for e in T._py(table, key, "_levelDataList")]


# ── decimals ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("op, given, want", [
    ({"op": "add", "new": 0.5}, 0, _f32(1.08) + 0.5),
    ({"op": "add", "new": -2}, 0, _f32(1.08) - 2),
    ({"op": "scale", "factor": 2}, 0, _f32(1.08) * 2),
    ({"op": "scale", "factor": 0.1}, 1, 0.15),
    ({"op": "scale", "factor": -0.5}, 2, LOWEST * -0.5)])
def test_add_and_scale_work_on_the_decimal(pinned, op, given, want):
    table, refused, notes = _build(STEM, [
        {"key": 700, "field": f"_levelDataList[{given}]._traffic", **op}])
    assert not refused and not notes
    left = [_f32(t) for t in TRAFFIC]
    left[given] = _f32(want)
    assert _floats(table, "m5") == left
    assert _floats(table, "m6") == [0.5] * 3


def test_scaling_every_level_refuses_only_what_no_float_holds(pinned):
    table, refused, _n = _build(STEM, [
        {"op": "scale", "key": 700, "field": "_levelDataList[*]._traffic",
         "factor": 2}])
    assert len(refused) == 1 and "too large" in refused[0][2], refused
    assert _floats(table, "m5") == [_f32(2.16), 3.0, LOWEST]


def test_two_mods_adds_come_together_and_the_note_reads_well(pinned):
    add = {"op": "add", "key": 700, "field": "_levelDataList[0]._traffic",
           "new": 0.5}
    table, refused, notes = _build(STEM, [add], [add])
    assert not refused
    assert _floats(table, "m5")[0] == pytest.approx(2.08)
    assert any("(1.58 -> 2.08)" in n for n in notes), notes


def test_guard_max_is_compared_as_the_field_stores_it(pinned):
    scale = {"op": "scale", "key": 700, "factor": 1, "guard_max": 1.08}
    at = "_levelDataList[{}]._traffic"
    _t, refused, _n = _build(STEM, [{**scale, "field": at.format(0)}])
    assert not refused, refused
    _t, refused, _n = _build(STEM, [{**scale, "field": at.format(1)}])
    assert len(refused) == 1 and "guard_max" in refused[0][2]


@pytest.mark.parametrize("old, ok", [
    (1.08, True), (_f32(1.08), True), ([1.2, 1.08], True), (1.09, False),
    (1066024305, False), (1, False), (1e40, False)])
def test_old_is_compared_as_a_decimal(pinned, old, ok):
    table, refused, _n = _build(STEM, [
        {"op": "set", "key": 700, "field": "_levelDataList[0]._traffic",
         "old": old, "new": 1.6}])
    assert (not refused) is ok, refused
    assert _floats(table, "m5")[0] == _f32(1.6 if ok else 1.08)
    if not ok:
        assert f"expected {old!r} here, found 1.08 " in refused[0][2]


@pytest.mark.parametrize("want, hits", [
    (1.08, [0]), ("1.08", [0]), ({"$in": [1.08, 1.5]}, [0, 1]),
    ([1.5, 7], [1]), (1.0, []), (1066024305, [])])
def test_where_is_compared_as_a_decimal(pinned, want, hits):
    table, refused, _n = _build(STEM, [
        {"op": "list_set", "key": 700, "field": "_levelDataList",
         "where": {"_traffic": want, "all": True}, "new": {"_level": 9}}])
    assert bool(refused) is not bool(hits), refused
    assert [i for i, e in enumerate(T._py(table, 700, "_levelDataList"))
            if e["m2"] == 9] == hits


def test_merge_key_is_compared_as_a_decimal(pinned):
    table, refused, _n = _build(STEM, [
        {"op": "list_merge", "key": 700, "field": "_levelDataList",
         "merge_key": "_traffic", "new": [
             {"_traffic": 1.08, "_housingPresetRefundRate": 0.7}]}])
    assert not refused, refused
    assert _floats(table, "m6") == [_f32(0.7), 0.5, 0.5]
    assert _floats(table, "m5") == [_f32(t) for t in TRAFFIC]


def test_a_64_bit_decimal_reads_as_one_too():
    bits = struct.unpack("<Q", struct.pack("<d", 1.08))[0]
    assert E._as_type(bits, "f64", 8) == 1.08
    assert E._as_type(bits, "f32", 8) == bits     # another width: not one
    assert E._as_type(0xBF800000, "f32", 4) == -1.0
    assert E._as_type(0xFFFFFFFF, "i32", 4) == -1


# ── hashes ───────────────────────────────────────────────────────────────

TAGS = "_workerDataList[0]._summonTagList"


@pytest.mark.parametrize("name", [TAGS, "_workerDataList[0].m4"])
@pytest.mark.parametrize("change, want", [
    ({"op": "list_append", "new": 1385636079}, (*WORKER_TAGS, 1385636079)),
    ({"op": "list_union", "new": [558693874, 5]}, (*WORKER_TAGS, 5)),
    ({"op": "list_insert", "index": 0, "new": 3204568473},
     (3204568473, *WORKER_TAGS)),
    ({"op": "set", "new": [558693874, 1566810790]}, (558693874, 1566810790)),
    ({"op": "list_set", "where": {"index": 2}, "new": 7},
     (*WORKER_TAGS[:2], 7))])
def test_a_workers_summon_tags_take_hashes(pinned, name, change, want):
    table, refused, _n = _build(STEM, [{"key": 700, "field": name, **change}])
    assert not refused, refused
    assert T._py(table, 700, "_workerDataList[0].m4") == list(want)


def test_one_summon_tag_is_set_by_its_place(pinned):
    at = {"op": "set", "key": 700, "field": f"{TAGS}[0]"}
    table, refused, _n = _build(STEM, [{**at, "new": 4163589546}])
    assert not refused, refused
    assert T._py(table, 700, "_workerDataList[0].m4") \
        == [4163589546, *WORKER_TAGS[1:]]
    for bad in (1.5, -1, 1 << 32):
        table, refused, _n = _build(STEM, [{**at, "new": bad}])
        assert len(refused) == 1, bad
        assert T._py(table, 700, "_workerDataList[0].m4") \
            == list(WORKER_TAGS)


# ── whose change is left out ─────────────────────────────────────────────

FRIENDS = "npcfriendlyinfo"
NEW = 99 << 32 | 8


def _on_new(field: str, value: int) -> dict:
    return {"op": "set", "key": NEW, "entry": "Friend_New", "field": field,
            "new": value}


CLONE = {"op": "clone_record", "source_key": T.FRIEND, "new_key": NEW,
         "new_name": "Friend_New"}
FROM, TO = _on_new("_fromCharacterInfo", 99), _on_new("_toCharacterInfo", 8)
KIND = _on_new("_friendlyType", 2)
WRONG = _on_new("_toCharacterInfo", 55)


@pytest.mark.parametrize("mods, bad", [
    ([[CLONE, FROM, TO, KIND], [WRONG]], [(2, 0)]),
    ([[CLONE, FROM, TO, KIND], [_on_new("_friendlyType", 2), WRONG]],
     [(2, 1)]),
    ([[CLONE, FROM, TO, KIND], [WRONG, _on_new("_fromCharacterInfo", 5)]],
     [(2, 0), (2, 1)]),
    # the lower mod's change comes between the clone and its own sets
    ([[_on_new("_fromCharacterInfo", 5)], [CLONE, TO, KIND, FROM]], []),
    ([[_on_new("_fromCharacterInfo", 5)],
      [{**CLONE, "patches": [{"field": "_fromCharacterInfo", "new": 99}]},
       TO, KIND]], [(1, 0)]),
    ([[CLONE, FROM, TO, KIND], [WRONG], [KIND], [WRONG]], [(2, 0), (4, 0)]),
    ([[CLONE, FROM, TO, KIND, WRONG]], [(1, 4)]),
    *(([[CLONE, FROM, TO, WRONG, *[KIND] * n]], [(1, 3)])
      for n in range(1, 10))])
def test_a_wrong_change_costs_only_itself(pinned, mods, bad):
    """The clone alone breaks the table's rule, and is right once its own
    mod set both characters: it isn't what a later wrong change costs."""
    table, refused, _n = _build(FRIENDS, *mods)
    assert sorted((m, n) for m, n, _w in refused) == bad, refused
    assert all("whose key is" in w for _m, _n, w in refused)
    assert T._py(table, NEW, "_fromCharacterInfo") == 99
    assert T._py(table, NEW, "_toCharacterInfo") == 8
    assert T._py(table, NEW, "_friendlyType") == 2


def test_a_clone_left_with_the_wrong_characters_is_refused(pinned):
    table, refused, _n = _build(FRIENDS, [CLONE, FROM], [
        {"op": "set", "key": T.FRIEND, "entry": "Friend_1",
         "field": "_friendlyType", "new": 3}])
    assert (1, 0) in {(m, n) for m, n, _w in refused}
    assert {m for m, _n, _w in refused} == {1}
    assert not table.has(NEW)
    assert T._py(table, T.FRIEND, "_friendlyType") == 3


def test_the_search_takes_few_builds(pinned, monkeypatch):
    many = [KIND] * 60
    tries = []
    once = E._build_once

    def counted(*a, **k):
        tries.append(bool(k.get("hooks_only")))
        return once(*a, **k)
    monkeypatch.setattr(E, "_build_once", counted)
    for own in ([*many, WRONG], [WRONG, *many], [*many[:30], WRONG,
                                                 *many[30:]]):
        tries.clear()
        _t, refused, _n = _build(FRIENDS, [CLONE, FROM, TO], own)
        assert [(m, n) for m, n, _w in refused] == [(2, own.index(WRONG))]
        assert sum(tries) <= 14


# ── a real copy of game 2.07.03 ──────────────────────────────────────────


@needs_dlc
def test_the_real_numbers_and_tags(real):  # noqa: F811
    key, pair = 16960, real[STEM]
    was = T._table_of(STEM, *pair)
    traffic, tags = _floats(was, "m5", key), "_workerDataList[0].m4"
    at = {"key": key, "field": "_levelDataList[5]._traffic"}
    table, refused, _n = _build(STEM, [
        {"op": "set", **at, "old": 1.5, "new": 1.6},
        {"op": "add", "key": key, "field": "_levelDataList[0]._traffic",
         "new": 0.5},
        {"op": "list_set", "key": key, "field": "_scoreDataList",
         "where": {"_minCheckTier": 1.0}, "new": {"_minCheckTier": 1.5}},
        {"op": "list_append", "key": key, "field": TAGS,
         "new": 928178593},
        {"op": "list_set", "key": key, "field": TAGS,
         "where": {"index": 0}, "new": 4163589546}], pair=pair)
    assert not refused, refused
    assert _floats(table, "m5", key) == [
        _f32(traffic[0] + 0.5), *traffic[1:5], _f32(1.6), *traffic[6:]]
    assert T._py(table, key, tags) == [
        4163589546, *T._py(was, key, tags)[1:], 928178593]
    # the lowest float32 there can't be doubled
    lows = [i for i, e in enumerate(T._py(was, key, "_scoreDataList"))
            if e["m7"] == 0xFF7FFFFF]
    table, refused, _n = _build(STEM, [
        {"op": "scale", "key": key, "field": "_scoreDataList[*]."
         "_minCheckTier", "factor": 2}], pair=pair)
    assert lows and len(refused) == len(lows)
    assert all("too large" in w for _m, _n, w in refused)
