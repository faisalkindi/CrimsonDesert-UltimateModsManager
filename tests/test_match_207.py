"""``match`` on a game 2.06+ table (``match_207``): the operators, what
is a refusal and what picks nothing, and that a match is made on the base
table and on its DLC copy apart.

On the real game 2.06.1 bytes of vehicleinfo and its dlc_01 copy
(``tests/fixtures/vanilla_b27031466``): 34 vehicles, 32 of them in the
copy too, which has 8 of its own. What vehicleinfo has no example of
(lists of texts, negative numbers, variants, a list that is longer in the
DLC's copy) runs on made-up tables of the same framing (``made``).
"""
from __future__ import annotations

import hashlib
import json
import re
import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm import i18n
from cdumm.engine import format3_206 as F
from cdumm.engine import format3_207 as E
from cdumm.engine import match_207 as M
from cdumm.engine import runtime_apply as ra
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_lazy_206 as TL
from cdumm.engine.format3_handler import Format3Intent, _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy, open_lazy_dlc
from cdumm.semantic import pabgb_types as PT
from cdumm.semantic.table_frame import parse_header_206

from .test_format3_207_dlc_routing import (  # noqa: F401 - a fixture
    _build,
    _value,
    tables,
)
from .test_runtime_dlc_mirror import BASE_BODY, DLC_BODY, _game

ONLY_BASE = {16998, 16999}
HORSE = 16960


@pytest.fixture(scope="module")
def both(tables):  # noqa: F811
    t = tables
    base, why = open_lazy("vehicleinfo", t["vb"], t["vh"])
    assert base is not None, why
    dlc, why = open_lazy_dlc("vehicleinfo", "dlc_01", t["db"], t["dh"],
                             t["vb"], t["vh"])
    assert dlc is not None, why
    return M.Matcher(base, "game 2.06.01"), M.Matcher(dlc, "game 2.06.01")


def _pick(m: M.Matcher, match) -> list[int]:
    return [r.key for r in m.select(M.compile_match(match))]


def _held(m: M.Matcher, field: str) -> dict[int, object]:
    i = m.names.index(field)
    return {r.key: C.to_py(m.field(r, i)) for r in m.lazy.table.records}


@pytest.mark.parametrize("want, fits", [
    (1, lambda v: v == 1), ("1", lambda v: v == 1),
    ([1, 4], lambda v: v in (1, 4)),
    ({"$eq": 4}, lambda v: v == 4), ({"$ne": 1}, lambda v: v != 1),
    ({"$in": [2, 11]}, lambda v: v in (2, 11)),
    ({"$in": 11}, lambda v: v == 11),
    ({"$nin": [1, 2]}, lambda v: v not in (1, 2)),
    ({"$nin": 1}, lambda v: v != 1),
    ({"$gt": 2}, lambda v: v > 2), ({"$gte": 2}, lambda v: v >= 2),
    ({"$lt": 2}, lambda v: v < 2), ({"$lte": 2}, lambda v: v <= 2),
    ({"$gt": 1, "$lt": 11}, lambda v: 1 < v < 11),
    ({"$gt": 1, "$lt": 11, "$ne": 4}, lambda v: v == 2),
    ({"$or": [{"$lt": 2}, {"$gt": 4}]}, lambda v: v < 2 or v > 4),
    ({"$and": [{"$gt": 1}, {"$lt": 4.5}]}, lambda v: 1 < v < 4.5),
])
def test_each_operator_on_base_and_dlc(both, want, fits):
    for m in both:
        held = _held(m, "_maxVehicleSeat")
        got = _pick(m, {"max_vehicle_seat": want})
        assert got == [k for k, v in held.items() if fits(v)]


def test_texts_and_the_records_own_key_and_name(both):
    base, _dlc = both
    docks = {k: v.decode() if isinstance(v, bytes) else v
             for k, v in _held(base, "_seatGimmickDockingTag").items()}
    f = "seat_gimmick_docking_tag"
    assert _pick(base, {f: {"$contains": "wheel"}}) == \
        [k for k, v in docks.items() if "wheel" in v] != []
    assert _pick(base, {f: {"$ncontains": "wheel"}}) == \
        [k for k, v in docks.items() if "wheel" not in v]
    assert _pick(base, {"string_key": {"$contains": "WarMachine"},
                        "key": {"$nin": [16998]}}) == [
        r.key for r in base.lazy.table.records
        if b"WarMachine" in r.name and r.key != 16998] != []
    # a list the game holds, whole and by what is in it
    ones = [k for k, v in _held(base, "_cargoSeatIndexList").items()
            if len(v) and list(v) == [1]]
    assert len(ones) == 1
    assert _pick(base, {"cargo_seat_index_list[]": 1}) == ones
    assert _pick(base, {"cargo_seat_index_list[0]": {"$gt": 0}}) == ones
    assert _pick(base, {"cargo_seat_index_list[5]": {"$ne": 7}}) == []


def test_and_or_hold_whole_conditions(both):
    base, _dlc = both
    seats, dmg = _held(base, "_maxVehicleSeat"), _held(base, "_sendDamageTo")
    assert _pick(base, {"$and": [{"_maxVehicleSeat": {"$gt": 1}},
                                 {"_sendDamageTo": 0}]}) == [
        k for k in seats if seats[k] > 1 and dmg[k] == 0]
    assert _pick(base, {"$or": [{"_maxVehicleSeat": 4}, {"key": HORSE}],
                        "_sendDamageTo": {"$ne": 9}}) == [
        k for k in seats if seats[k] == 4 or k == HORSE]
    long = [r.name.decode() for r in base.lazy.table.records][:20]
    assert len(_pick(base, {"string_key": long})) == 20
    assert _pick(base, {"key": [str(HORSE), *range(20)]}) == [HORSE]


@pytest.mark.parametrize("match, said", [
    ({"_maxVehicleSeat": {"$regex": "x"}}, "doesn't know '$regex'"),
    ({"_maxVehicleSeat": {"$gt": 1, "seats": 2}}, "doesn't know 'seats'"),
    ({"$nor": [{"key": 1}]}, "doesn't know '$nor'"),
    ({"$or": []}, "takes a list"),
    ({"_maxVehicleSeat": {"$gt": "3"}}, "compares numbers"),
    ({"cargo_seat_index_list[]": {"$ne": 1}}, "one element or every one"),
    ([1], "object of conditions"),
])
def test_what_cant_be_read_is_refused_by_name(match, said):
    with pytest.raises(M.MatchRefused, match=".*") as exc:
        M.compile_match(match)
    assert said in str(exc.value)


def test_a_name_cdumm_cant_place_never_reads_as_no_match(both):
    base, _dlc = both
    with pytest.raises(M.MatchRefused) as exc:
        _pick(base, {"no_such_field": 1})
    assert "match on 'no_such_field'" in str(exc.value)
    with pytest.raises(M.MatchRefused):
        _pick(base, {"key": HORSE, "cargo_seat_index_list.nope": 1})
    # another condition already rules every record out, or in
    assert _pick(base, {"key": 5, "no_such_field": 1}) == []
    assert _pick(base, {"$or": [{"no_such_field": 1}, {"key": {"$gt": 0}}]}
                 ) == [r.key for r in base.lazy.table.records]


def test_a_number_of_unknown_kind_has_no_size(both):
    """_removeFogRadius holds floats the layout calls u32."""
    base, _dlc = both
    with pytest.raises(M.MatchRefused) as exc:
        _pick(base, {"_removeFogRadius": {"$gt": 100}})
    assert "floating-point" in str(exc.value)
    assert len(_pick(base, {"_removeFogRadius": 1128792064})) == 3
    assert _held(base, "_checkDistanceToGround")
    # 200.0 is the float itself; 200 could be either, so it isn't "none"
    assert len(_pick(base, {"_removeFogRadius": 200.0})) == 3
    assert len(_pick(base, {"_removeFogRadius": [5.0, 200.0]})) == 3
    for want in (200, [200, 7], {"$ne": 200}):
        with pytest.raises(M.MatchRefused) as exc:
            _pick(base, {"_removeFogRadius": want})
        assert "the game holds 200.0 there" in str(exc.value)
        assert "write 200.0" in str(exc.value)
    assert _pick(base, {"_removeFogRadius": 199}) == []
    # a number known to be whole is held against the number only
    held = _held(base, "_maxVehicleSeat")
    assert _pick(base, {"_maxVehicleSeat": 1.0}) == \
        [k for k, v in held.items() if v == 1] != []
    # reading the kind leaves the table as it was
    assert all(r.tree is None for r in base.lazy.table.records)


def _match(match, field="_uiMapTextureInfo", new=5386) -> Format3Intent:
    return Format3Intent(entry="", key=0, field=field, op="set", new=new,
                         match=match)


def test_a_match_reaches_the_records_only_the_dlc_holds(tables, both,  # noqa: F811
                                                        tmp_path):
    match = {"_maxVehicleSeat": 1, "_sendDamageTo": {"$gte": 1}}
    here, there = (_pick(m, match) for m in both)
    res = _build(tables, _match(match))
    assert not res.refused, res.refused
    assert res.touched == set(here)
    assert {k for _m, _s, k, _w in res.routes} == set(there) - set(here) \
        != set()
    # what both hold is one change, mirrored; what the base alone holds
    # says so to nobody
    assert not any("copies" in op for k in here for op in res.ops[k])
    # the Apply's own way: the mirror serves the copy
    game = _game(tmp_path, tables)
    ops = ra.f3_206_ops([{"game_file": BASE_BODY, "changes": res.changes}])
    planned = [ra.PlannedRuntimeEntry(BASE_BODY, "0008", BASE_BODY,
                                      res.new_body, ["mod1"])]
    assert ra.table_write_refusals(game, planned, None, ops) == []
    out, _notes = ra.add_dlc_mirrors(game, planned, (), ops)
    dlc = {e.game_path: e.body for e in out}[DLC_BODY]
    held = _held(both[1], "_uiMapTextureInfo")
    for k, was in held.items():
        assert _value(tables, dlc, tables["dh"], k) == \
            (5386 if k in there else was)


def test_a_change_made_in_each_copy_on_its_own_reaches_both(
        tables, both, tmp_path):  # noqa: F811
    """A match on a list's elements picks a record in the base table and
    in the DLC copy, each by its own list, and logs an op for each. Both
    come out of the changes the Apply collects, each once."""
    match = {"cargo_seat_index_list[]": {"$gte": 0}}
    here, there = (_pick(m, match) for m in both)
    shared = set(here) & set(there)
    assert shared
    res = _build(tables, _match(match))
    assert not res.refused, res.refused
    logged = [op for k in shared for op in res.ops[k]]
    assert len(logged) == 2 * len(shared)
    ops = ra.f3_206_ops([
        {"game_file": BASE_BODY, "changes": res.changes + res.changes}])
    got = [op for op in ops["vehicleinfo"] if op["key"] in shared]
    assert sorted((op["key"], bool(op.get("dlc"))) for op in got) == sorted(
        (k, dlc) for k in shared for dlc in (False, True))
    planned = [ra.PlannedRuntimeEntry(BASE_BODY, "0008", BASE_BODY,
                                      res.new_body, ["mod1"])]
    game = _game(tmp_path, tables)
    assert ra.table_write_refusals(game, planned, None, ops) == []
    out, _notes = ra.add_dlc_mirrors(game, planned, (), ops)
    dlc = {e.game_path: e.body for e in out}[DLC_BODY]
    for k, was in _held(both[1], "_uiMapTextureInfo").items():
        assert _value(tables, dlc, tables["dh"], k) == \
            (5386 if k in there else was)


def test_a_match_that_picks_nothing_says_so(tables):  # noqa: F811
    res = _build(tables, _match({"_maxVehicleSeat": 77}))
    assert not res.refused and not res.touched and not res.routes
    assert any("selected no record" in n and "does nothing" in n
               for n in res.notes)


def test_a_change_the_dlc_copy_cant_take_costs_only_itself(
        tables, both, monkeypatch):  # noqa: F811
    """The DLC's record is the one in play, so a change its copy refuses
    does nothing there and would make the Apply refuse everything."""
    real = E._Run.set_node_value

    def picky(self, key, node, v, r, **kw):
        if self.replay and key == HORSE:
            raise E._Refuse("the copy says no")
        return real(self, key, node, v, r, **kw)
    monkeypatch.setattr(E._Run, "set_node_value", picky)
    match = {"_sendDamageTo": [0, 1, 2]}
    here = _pick(both[0], match)
    res = _build(tables, _match(match),
                 Format3Intent(entry="Horse", key=HORSE, op="set", new=2,
                               field="_maxVehicleSeat"))
    assert res.touched == set(here) - {HORSE}
    assert sorted((bi.seq, bi.intent.key) for bi, _w in res.refused) == \
        [(0, HORSE), (1, HORSE)]
    assert all("the DLC's own copy of the table, can't take it: the copy "
               "says no" in w for _bi, w in res.refused)


# ── made-up tables ──────────────────────────────────────────────────────


def _bytes(desc: str, v) -> bytes:
    """``v`` as the bytes of ``desc``."""
    if desc == "CString":
        return struct.pack("<I", len(v)) + v.encode()
    if desc.startswith("CArray<"):
        return struct.pack("<I", len(v)) + b"".join(
            _bytes(desc[7:-1], x) for x in v)
    if desc in PT.SUBSTRUCT_DEFS:
        return b"".join(_bytes(d, x) for (_n, d), x in zip(
            PT.SUBSTRUCT_DEFS[desc], v, strict=True))
    if desc in PT.TAGGED_VARIANT_DEFS:
        d = PT.TAGGED_VARIANT_DEFS[desc]["variants"][v[0]]
        return bytes([v[0]]) + _bytes(d, v[1])
    if isinstance(v, float):
        return struct.pack("<f", v)
    n = int(desc[1:]) // 8
    return (v % (1 << 8 * n)).to_bytes(n, "little")


def made(fields: dict[str, str], recs: dict[int, tuple], dlc: str = ""
         ) -> TL.LazyTable:
    """The table ``madeinfo`` with these fields and records, opened."""
    body, head = b"", struct.pack("<I", len(recs))
    for i, (key, values) in enumerate(recs.items()):
        raw = struct.pack("<II", key, i) + b"".join(
            _bytes(d, v) for d, v in zip(fields.values(), values,
                                         strict=True))
        name = f"Rec{key}".encode()
        head += struct.pack("<II", key, len(name)) + name \
            + struct.pack("<II", len(body), len(raw))
        body += raw
    frame = parse_header_206(head, body, 4)
    assert frame is not None
    stem = f"madeinfo.{dlc}" if dlc else "madeinfo"
    schema = SimpleNamespace(build="made", fields=[
        SimpleNamespace(name=n, type_descriptor=d)
        for n, d in fields.items()])
    t = F._Table206(stem, body, hashlib.sha256(body).hexdigest(), frame,
                    schema, frame.by_key(),
                    {e.name.decode(): [e.key] for e in frame.entries},
                    "MadeInfo")
    return TL.LazyTable(stem, t, TL._frame(t, head, stem), None, "made",
                        dlc or None, "MadeInfo")


def picks(lz: TL.LazyTable, field: str, want) -> list[int]:
    return _pick(M.Matcher(lz, "the game"), {field: want})


def refused(lz: TL.LazyTable, field: str, want) -> str:
    with pytest.raises(M.MatchRefused) as exc:
        picks(lz, field, want)
    return str(exc.value)


def test_texts_in_a_list():
    t = made({"_tags": "CArray<CString>"}, {
        1: (["Fish", "Boat"],), 2: (["Fish"],), 3: ([],), 4: (["Fishing"],)})
    assert picks(t, "_tags", {"$contains": "Fish"}) == [1, 2]
    assert picks(t, "_tags", {"$ncontains": "Fish"}) == [3, 4]
    assert picks(t, "_tags", ["Fish"]) == [2]
    assert picks(t, "_tags", {"$ne": ["Fish"]}) == [1, 3, 4]
    assert picks(t, "_tags[]", "Fish") == [1, 2]


NEG = {1: 0, 2: 3, 3: 12, 4: -1, 5: -5, 6: -5, 7: -15}


@pytest.mark.parametrize("width", ["u16", "u32", "u64"])
@pytest.mark.parametrize("want, fits", [
    (-5, lambda v: v == -5), ("-5", lambda v: v == -5),
    ({"$ne": -5}, lambda v: v != -5),
    ([-5, 3], lambda v: v in (-5, 3)), ({"$in": [-15]}, lambda v: v == -15),
    ({"$nin": [-5, -1]}, lambda v: v not in (-5, -1)),
    ({"$gt": 10}, lambda v: v > 10), ({"$gte": -1}, lambda v: v >= -1),
    ({"$lt": 0}, lambda v: v < 0), ({"$lte": -5}, lambda v: v <= -5),
])
def test_negative_numbers_the_layout_calls_unsigned(width, want, fits):
    """The table's own values say which: -15 to -1 and a few small ones."""
    t = made({"_level": width, "_levels": f"CArray<{width}>"},
             {k: (v, [100, v]) for k, v in NEG.items()})
    want_keys = [k for k, v in NEG.items() if fits(v)]
    assert picks(t, "_level", want) == want_keys
    if not isinstance(want, dict) or "$ne" not in want and "$nin" not in want:
        assert set(want_keys) <= set(picks(t, "_levels[]", want))
        assert picks(t, "_levels[1]", want) == want_keys


def test_a_negative_number_in_a_list():
    t = made({"_levels": "CArray<u64>"}, {
        1: ([-10000, 5],), 2: ([5],), 3: ([-10000],)})
    assert picks(t, "_levels", {"$contains": -10000}) == [1, 3]
    assert picks(t, "_levels", {"$ncontains": -10000}) == [2]
    assert picks(t, "_levels", [-10000]) == [3]


def test_a_number_that_could_be_negative_has_no_size():
    """Only 65535 beside small numbers: -1, or "none"? Every reading says
    the same of $lt 70000 and $gt -5, so those have an answer."""
    t = made({"_level": "u16"}, {1: (3,), 2: (12,), 3: (-1,)})
    why = refused(t, "_level", {"$gt": 10})
    assert "the game holds 65535 there, which is also how it holds -1" in why
    assert refused(t, "_level", {"$lt": 0}) and \
        refused(t, "_level", {"$gte": 0})
    assert picks(t, "_level", {"$lt": 70000}) == [1, 2, 3]
    assert picks(t, "_level", {"$gt": 10, "$ne": 65535}) == [2]
    assert picks(t, "_level", -1) == picks(t, "_level", 65535) == [3]
    # values on both sides of the middle aren't negative ones
    t = made({"_hash": "u16"}, {1: (3,), 2: (0x7000,), 3: (0x9000,),
                                4: (0xFFFF,)})
    assert picks(t, "_hash", {"$gt": 10}) == [2, 3, 4]
    # a type the layout does know
    t = made({"_level": "i16"}, {1: (3,), 2: (-1,)})
    assert picks(t, "_level", {"$lt": 0}) == [2]


def test_keys_counted_down_from_the_top_arent_negative():
    """The game numbers many missions down from 2^32."""
    a, b = 4294964237, 4294964250
    t = made({"_mission": "u32", "_level": "u32"}, {
        1: (0, 0), 2: (1000500, 3), 3: (a, -20000), 4: (b, -100)})
    assert picks(t, "_mission", {"$gt": 0}) == [2, 3, 4]
    assert picks(t, "_mission", {"$gte": a}) == [3, 4]
    assert picks(t, "_mission", {"$lte": a}) == [1, 2, 3]
    # round ones that far down are negative numbers all the same ...
    assert picks(t, "_level", {"$lt": 0}) == [3, 4]
    # ... unless the mod's own number is past them
    assert picks(t, "_level", {"$gte": 4294960000}) == [4]


def test_floats_in_a_list():
    t = made({"_f": "CArray<u32>"}, {
        1: ([1.0, 2.5],), 2: ([2.5],), 3: ([1.0],), 4: ([],)})
    assert picks(t, "_f", {"$contains": 1.0}) == [1, 3]
    assert picks(t, "_f", {"$ncontains": 1.0}) == [2, 4]
    assert picks(t, "_f", [1.0]) == [3]
    assert picks(t, "_f", {"$in": [[1.0], [2.5]]}) == [2, 3]
    for want in ({"$contains": 1}, {"$ncontains": 1}, [1]):
        assert "write 1.0" in refused(t, "_f", want)


def test_in_and_nin_on_a_field_that_is_a_list():
    """Each value of $in is held against the whole list, as before."""
    t = made({"_groups": "CArray<u32>"}, {
        1: ([164],), 2: ([66],), 3: ([164, 66],), 4: ([],)})
    assert picks(t, "_groups", {"$in": [[164], [66]]}) == [1, 2]
    assert picks(t, "_groups", {"$nin": [[164]]}) == [2, 3, 4]
    assert picks(t, "_groups", {"$in": [164]}) == []
    assert picks(t, "_groups", {"$in": [[164, 66], []]}) == [3, 4]
    for same in ([164], {"$eq": [164]}):
        assert picks(t, "_groups", same) == [1]
    assert picks(t, "_groups", {"$contains": 164}) == [1, 3]


def test_isnt_never_picks_every_record_for_want_of_a_list():
    """A list is never 164, so "isn't 164" would also pick the records
    whose list holds it."""
    t = made({"_groups": "CArray<u32>", "_tags": "CArray<CString>"}, {
        1: ([164], ["Fish"]), 2: ([], [])})
    for field, want in (("_groups", {"$ne": 164}), ("_groups", {"$nin": [164]}),
                        ("_groups", {"$nin": 164}), ("_tags", {"$ne": "Fish"}),
                        ("_groups", {"$nin": [[164], 66]})):
        why = refused(t, field, want)
        assert "would pick every record; use $ncontains" in why
    assert picks(t, "_groups", {"$ne": [164]}) == [2]
    assert picks(t, "_groups", {"$ncontains": 164}) == [2]


@pytest.mark.parametrize("want, said", [
    (None, "null is no value"), ({"$ne": None}, "null is no value"),
    ({"$in": [1, None]}, "null is no value"), ({}, "says nothing"),
    ([{"$gt": 1}], "'$gt' is a test, and here it stands in a list"),
    ({"$in": [{"$gt": 1}]}, "in a list"),
    ({"$nin": [{"$gt": 1}]}, "in a list"),
    ({"$eq": {"$gt": 1}}, "as a value"),
    (float("nan"), "isn't a number"), ({"$gt": float("nan")}, "isn't a"),
    ({"gt": 1}, "the game holds a number there; a test is written '$gt'"),
    ({"$ne": {"a": 1}}, "is an object, and the game holds a number"),
])
def test_what_no_value_can_be_is_refused(want, said):
    t = made({"_n": "u32"}, {1: (1,), 2: (2,)})
    why = refused(t, "_n", want)
    assert "_n" in why and said in why


def test_64_bit_numbers_are_compared_exactly():
    a = 1964818886470615630
    t = made({"_k": "u64", "_ks": "CArray<u64>"}, {
        1: (a, [a]), 2: (a + 1, [a + 1]), 3: (a - 2, [5, a - 2])})
    assert float(a) == float(a + 1)
    assert picks(t, "_k", a) == picks(t, "_ks[]", a) == [1]
    assert picks(t, "_ks", {"$contains": a}) == picks(t, "_ks", [a]) == [1]
    assert picks(t, "_k", {"$ne": a}) == [2, 3]


@pytest.fixture
def kinds(monkeypatch):
    monkeypatch.setitem(PT.SUBSTRUCT_DEFS, "made/spawn", (("rate", "u32"),))
    monkeypatch.setitem(PT.SUBSTRUCT_DEFS, "made/buff", (
        ("level", "u32"), ("info", "u32")))
    monkeypatch.setitem(PT.TAGGED_VARIANT_DEFS, "made/kind", {
        "discriminator": "u8", "variants": {1: "made/spawn",
                                            3: "made/buff"}})
    C.clear_plan_cache()
    yield made({"_buffs": "CArray<made/kind>"}, {
        1: ([(1, (7,))],), 2: ([(3, (2, 0))],), 3: ([(1, (2,)), (3, (5, 0))],),
        4: ([(3, (1, 0))],), 5: ([],)})
    C.clear_plan_cache()


def test_a_name_of_another_kind_of_the_value_doesnt_match(kinds):
    assert picks(kinds, "_buffs[].level", {"$gte": 2}) == [2, 3]
    assert picks(kinds, "_buffs[0].level", {"$gte": 1}) == [2, 4]
    assert picks(kinds, "_buffs[0].level", {"$ne": 2}) == [4]
    assert picks(kinds, "_buffs[].rate", {"$gt": 0}) == [1, 3]
    # a name no kind has is still refused, also where another is right
    assert "nope" in refused(kinds, "_buffs[].nope", 1)
    m = M.Matcher(kinds, "the game")
    assert _pick(m, {"key": 9, "_buffs[].nope": 1}) == []
    with pytest.raises(M.MatchRefused):
        _pick(m, {"_buffs[].level": 2, "_buffs[].nope": 1})
    assert "_buffs[0].level[0]" in refused(kinds, "_buffs[0].level[0]", 1)


# ── "[*]" on each table by itself ───────────────────────────────────────

ROWS = "_rows[*].amount"


@pytest.fixture
def shop(monkeypatch):
    """``shop(base, dlc)`` gives ``build(*mods)``: records of (item,
    amount) rows in the base table and in a DLC copy."""
    monkeypatch.setitem(PT.SUBSTRUCT_DEFS, "made/row", (
        ("item", "u32"), ("amount", "u32")))
    fields = {"_rows": "CArray<made/row>"}

    def give(base: dict, dlc: dict | None):
        def table(recs: dict, name: str = "") -> TL.LazyTable:
            return made(fields, {k: (v,) for k, v in recs.items()}, name)
        monkeypatch.setattr(E, "open_lazy", lambda *a: (table(base), None))
        monkeypatch.setattr(TL, "open_lazy_dlc",
                            lambda *a, **k: (table(dlc, "dlc_01"), None))
        t = table(base).table
        d = table(dlc, "dlc_01").table if dlc else None

        def build(*mods, **kw):
            batch = [E.BatchIntent(m, f"mod{m}", i, it)
                     for m, raw in enumerate(mods, start=1)
                     for i, it in enumerate(_parse_intents_block(raw))]
            left = kw.pop("left_out", ())
            return E.build_table_207(
                "madeinfo.pabgb", t.body, t.header, batch, game="the game",
                dlc_keys=lambda: set(dlc or ()),
                dlc_copies=(lambda: [("dlc_01", d.body, d.header)])
                if d else None,
                left_out=[(bi, "said before") for bi in batch
                          if (bi.mod_id, bi.seq) in left], **kw)

        def rows(res) -> tuple[dict, dict]:
            def read(z: TL.LazyTable) -> dict:
                return {r.key: [tuple(x.value for x in el.children) for el in
                                z.tree(r.key).children[0].children]
                        for r in z.table.records}
            b = table(base)
            if res.touched:
                b.table = C.frame_table(res.new_body, res.new_header,
                                        b.table.fields, 4, table="madeinfo")
            if not dlc:
                return read(b), {}
            z = table(dlc, "dlc_01")
            _b, _h, _t, _n, refusals = E.replay_on(z, res.ops, "the game")
            assert not refusals
            return read(b), read(z)
        return build, rows
    C.clear_plan_cache()
    yield give
    C.clear_plan_cache()


def star(key: int | None = 1, match: dict | None = None, **kw) -> dict:
    who = {"match": match} if match is not None else {"key": key}
    return {**who, "field": ROWS, "op": "scale", "factor": 5, **kw}


BASE = {1: [(10, 1), (20, 2)], 2: [(30, 3)]}
DLC = {1: [(10, 1), (20, 2), (40, 4)], 3: [(10, 1), (50, 5)]}


@pytest.mark.parametrize("who", [
    {"key": 1}, {"match": {"key": 1}}, {"match": {"_rows[0].item": 10,
                                                  "key": 1}}])
def test_a_star_reaches_the_rows_only_the_dlc_has(shop, who):
    build, rows = shop(BASE, DLC)
    res = build([star(**who)])
    assert not res.refused and not res.notes and res.written == {1: 2}
    base, dlc = rows(res)
    assert base[1] == [(10, 5), (20, 10)]
    assert dlc[1] == [(10, 5), (20, 10), (40, 20)]
    # as before where there is no DLC
    build, rows = shop(BASE, None)
    res = build([star(**who)])
    assert rows(res)[0] == base and not res.routes
    assert not any("copies" in op or "dlc" in op for op in res.ops[1])


@pytest.mark.parametrize("who", [
    {"key": 1}, {"match": {"key": 1}}, {"match": {"_rows[0].item": 10,
                                                  "key": 1}}])
def test_a_star_the_base_record_already_agrees_with_reaches_the_dlc(
        shop, who):
    """Nothing changes in the base record, so its log rides on another
    change: what the Apply reads from the changes has to have it."""
    build, _rows = shop({1: [(10, 1), (20, 1)], 2: [(30, 3)]}, DLC)
    one = {**who, "field": ROWS, "op": "set", "new": 1}
    for more in ([], [{"key": 2, "field": "_rows[0].amount", "op": "set",
                       "new": 9}]):
        res = build([one, *more])
        assert not res.refused and not res.notes
        ops = ra.f3_206_ops([{"game_file": "x/madeinfo.pabgb",
                              "changes": res.changes}])["madeinfo"]
        by: dict[int, list[dict]] = {}
        for op in ops:
            by.setdefault(op["key"], []).append(op)
        assert set(by) == {1, 2} if more else {1}
        dlc = TL.open_lazy_dlc()[0]
        *_x, refusals = E.replay_on(dlc, by, "the game")
        assert not refusals
        assert [tuple(x.value for x in el.children) for el in
                dlc.tree(1).children[0].children] == [
                    (10, 1), (20, 1), (40, 1)]


def test_a_stars_where_compares_64_bit_numbers_exactly():
    from cdumm.engine.format3_apply import _match_value_equals as eq
    a = 7092405445801755457
    assert float(a) == float(a + 1) and not eq(a, a + 1)
    assert eq(a, a) and eq(a, str(a)) and eq(5, 5.0) and eq(a, [1, a])


def test_a_star_on_each_table_leaves_what_another_mod_adds(shop):
    build, rows = shop(BASE, DLC)
    add = {"key": 1, "op": "list_append", "field": "_rows",
           "new": {"item": 60, "amount": 6}}
    for mods in ([add], [star()]), ([star()], [add]):
        res = build(*mods)
        assert not res.refused
        base, dlc = rows(res)
        assert base[1] == [(10, 5), (20, 10), (60, 6)]
        assert dlc[1] == [(10, 5), (20, 10), (40, 20), (60, 6)]
    # and says so once, also for a record only the DLC has
    for key in (1, 3):
        res = build([{**add, "key": key}], [star(key)])
        assert [n for n in res.notes if "elements other mods add" in n] == [(
            f"'mod2': its changes to every element of a list leave the "
            f"elements other mods add to 1 record(s) as those mods give "
            f"them (Rec{key})")]


def test_an_element_a_star_cant_change_costs_only_itself(shop):
    build, rows = shop(BASE, DLC)
    res = build([star(guard_max=10)])
    [(bi, why)] = res.refused
    assert bi.seq == 0 and why.startswith(
        "on madeinfo.dlc_01, the DLC's own copy of the table: ")
    base, dlc = rows(res)
    assert base[1] == [(10, 5), (20, 10)]
    assert dlc[1] == [(10, 5), (20, 10), (40, 4)]
    # but not when the mod's changes to the list go together
    res = build([star(match={"key": 1, "_rows[0].item": 10}, guard_max=10)])
    base, dlc = rows(res)
    assert base[1] == [(10, 5), (20, 10)] and dlc == DLC


@pytest.mark.parametrize("order", [1, -1])
def test_a_stars_where_reads_the_list_as_its_mod_sees_it(shop, order):
    """Another mod gives row 0 the picked item and row 1 another one: the
    mod's own row 1 is still the one meant, whichever mod goes first."""
    build, rows = shop(BASE, DLC)
    other = [{"key": 1, "op": "set", "field": "_rows[0].item", "new": 20},
             {"key": 1, "op": "set", "field": "_rows[1].item", "new": 99}]
    res = build(*[other, [star(where={"item": 20})]][::order])
    assert not res.refused and not res.notes
    base, dlc = rows(res)
    assert base[1] == [(20, 1), (99, 10)]
    assert dlc[1] == [(20, 1), (99, 10), (40, 4)]
    # its own changes count
    res = build(other, [
        {"key": 1, "op": "set", "field": "_rows[0].item", "new": 77},
        star(where={"item": 77})])
    assert rows(res)[0][1] == [(77, 5), (99, 2)]


def test_a_star_whose_where_picks_nothing_says_so(shop):
    build, rows = shop(BASE, DLC)
    what = f"{ROWS} where {{'item': 7}} picks no element in"
    for who in ({"key": 1}, {"match": {"key": 1}}):
        res = build([star(**who, where={"item": 7})])
        assert not res.refused and not res.changes and not res.written.get(1)
        assert res.notes == [(
            f"'mod1': {what} 1 record(s) of madeinfo.dlc_01 (Rec1), so that "
            f"change does nothing")]
    # in the DLC's copy alone it is fine, in the base table alone it isn't
    res = build([star(where={"item": 40})])
    assert not res.notes and res.written == {1: 1}
    assert rows(res)[1][1][2] == (40, 20) and rows(res)[0] == BASE
    build, rows = shop({1: [(10, 1), (7, 2)]}, DLC)
    res = build([star(where={"item": 7})])
    assert res.notes == [(
        f"'mod1': {what} 1 record(s) of madeinfo.dlc_01, the DLC's own copy "
        f"of the table, which the game reads (Rec1), so that change does "
        f"nothing there")]
    # a match on many records only has to pick in one of them
    build, rows = shop(BASE, DLC)
    res = build([star(match={"key": [1, 2, 3]}, where={"item": 50})])
    assert not res.notes and rows(res)[1][3] == [(10, 1), (50, 25)]


def test_a_change_left_out_before_the_build_takes_its_chain_along(shop):
    build, rows = shop({1: [(10, 1), (20, 2)]}, None)
    m = {"key": 1, "_rows[0].item": 10}
    mod = [{"match": m, "op": "set", "field": "_rows[0].item", "new": 20},
           {"match": m, "op": "set", "field": "_rows[1].item", "new": 10}]
    assert rows(build(mod))[0][1] == [(20, 1), (10, 2)]
    res = build(mod, left_out={(1, 1)})
    assert not res.touched
    assert [w for bi, w in res.refused if bi.seq == 0] == [
        E.CHAIN_WHY + "said before"]


# ── what is said, in every language ─────────────────────────────────────


def test_the_new_messages_are_known_in_every_language(shop, monkeypatch):
    build, _rows = shop({1: [(7, 1)]}, {1: [(8, 1)]})
    said = build([star(where={"item": 9})]).notes \
        + build([star(where={"item": 7})]).notes
    said.append(refused(made({"_level": "u16"}, {1: (3,), 2: (-1,)}),
                        "_level", {"$gt": 10}).split(": ", 1)[1])
    assert len(said) == 3
    files = sorted(Path(i18n.TRANSLATIONS_DIR).glob("*.json"))
    assert len(files) == 16
    keys = ("said.f3_star_none", "said.f3_star_none_dlc",
            "said.f3_match_sign")
    en = json.loads((Path(i18n.TRANSLATIONS_DIR) / "en.json").read_text(
        encoding="utf-8"))
    was = i18n.current_language()
    try:
        for f in files:
            got = json.loads(f.read_text(encoding="utf-8"))
            for k in keys:
                assert sorted(re.findall(r"\{\w+\}", got[k])) == \
                    sorted(re.findall(r"\{\w+\}", en[k])), (f.stem, k)
            i18n.load(f.stem)
            for text in said:
                shown = i18n.localize(text)
                assert (shown == text) == (f.stem == "en"), (f.stem, shown)
    finally:
        i18n.load(was)
