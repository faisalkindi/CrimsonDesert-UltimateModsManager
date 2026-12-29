"""equipslotinfo on a real game 2.07.0x: the weapon types of a slot, and
new slots in the names DMM's exports give them.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). The DLC has no copy of this table.
"""
from __future__ import annotations

import base64
import json
import struct

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import record_blob_207 as B
from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_lazy_206 import open_lazy

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

KLIFF, PRIMARY, GOBLIN = 1, 701, 708
#: the one-hand spear gun, a weapon type game 2.07 added
SPEAR_GUN = 777157756


@pytest.fixture(scope="module")
def lazy():
    lz, why = open_lazy("equipslotinfo", *table("equipslotinfo"))
    assert lz is not None, why
    return lz


def slots(t, key: int) -> list[dict]:
    return [e["m0"] for e in C.to_py(t.tree(key))["_list"]]


def build(*mods, **kw) -> E.TableResult:
    return E.build_table_207("equipslotinfo.pabgb", *table("equipslotinfo"),
                             batch(*mods), game="game 2.07.03", **kw)


def after(lazy, res) -> C.Table:
    assert not res.refused, res.refused
    return C.frame_table(res.new_body, res.new_header, lazy.table.fields,
                         lazy.table.frame.key_size, table="equipslotinfo")


def why(*mods, **kw) -> str:
    res = build(*mods, **kw)
    assert res.refused and not res.changes
    return res.refused[0][1]


def types(key: int, i: int, new, **kw) -> dict:
    return {"op": "set", "key": key, "field": f"entries[{i}].etl_hashes",
            "new": new, **kw}


def named(m: dict, **over) -> dict:
    """A slot's members in DMM's names."""
    out = {
        "etl_hashes": m["m0"], "name_hash": m["m1"], "slot_index": m["m2"],
        "field_u64": m["m3"], "name_hash_2": m["m4"],
        "fields_u32": [m[f"m{i}"] for i in range(5, 9)],
        "complex_u8": 0, "complex_u64": 0, "complex_blob": [],
        "tail_pad_u32": m["m10"], "slot_name_hash_116": m["m11"],
        "dyeing_field_a_113": m["m12"], "dyeing_field_b_113": m["m13"],
        "is_hide_equip_in_dyeing_process_113": m["m14"],
        **{f"tail_byte_{6 + i}": m[f"m{15 + i}"] for i in range(5)},
        "equip_save_type_204": m["m20"]}
    out.update(over)
    return out


def add(key: int, *new) -> dict:
    return {"op": "list_union", "key": key, "field": "entries",
            "new": list(new)}


# ── the game's table ────────────────────────────────────────────────────

def test_the_slots_hold_what_their_names_say(lazy):
    keys = {e.key for e in C.parse_header_206(
        *reversed(table("equiptypeinfo"))).entries}
    n = 0
    for r in lazy.table.records:
        for i, m in enumerate(slots(lazy, r.key)):
            n += 1
            assert m["m2"] == i
            assert m["m0"] and set(m["m0"]) <= keys
            assert m["m10"] == 0 or m["m10"] in keys
            assert m["m4"] == 3938836851
            assert m["m9"] == {"category": 0, "index": 0, "text": b""}
            assert {m[f"m{k}"] for k in (*range(14, 20), 21)} <= {0, 1}
            assert m["m20"] in (0, 1, 2)
    assert n > 250


# ── weapon types ────────────────────────────────────────────────────────

def test_a_type_the_mod_doesnt_know_is_kept_in_its_place(lazy):
    old = slots(lazy, KLIFF)[2]["m0"]
    assert SPEAR_GUN in old
    extra = slots(lazy, KLIFF)[0]["m0"][0]
    given = [extra, *(t for t in old if t != SPEAR_GUN)]
    res = build([types(KLIFF, 2, given)])
    got = slots(after(lazy, res), KLIFF)[2]["m0"]
    assert got == [extra, *old]
    assert any("slot 2: 777157756" in n and "were kept" in n
               for n in res.notes), res.notes


def test_a_type_the_mod_names_elsewhere_can_be_taken_away(lazy):
    old = slots(lazy, KLIFF)[2]["m0"]
    given = [t for t in old if t != SPEAR_GUN]
    first = slots(lazy, KLIFF)[0]["m0"]
    res = build([types(KLIFF, 2, given),
                 types(KLIFF, 0, [*first, SPEAR_GUN])])
    t = after(lazy, res)
    assert slots(t, KLIFF)[2]["m0"] == given
    assert slots(t, KLIFF)[0]["m0"] == [*first, SPEAR_GUN]


@pytest.mark.parametrize("first", [True, False])
def test_a_build_from_the_log_keeps_the_same_types(lazy, first):
    """What the mod names is told by a refused change too, which isn't in
    the op log the final check builds the table again from. The check found
    other bytes there and refused the whole Apply."""
    old = slots(lazy, KLIFF)[2]["m0"]
    given = [t for t in old if t != SPEAR_GUN]
    gone = types(3900000001, 2, old)        # no such record
    good = types(KLIFF, 2, given)
    res = build([gone, good] if first else [good, gone])
    assert [bi.intent.key for bi, _w in res.refused] == [3900000001]
    assert not any(E.uses_raw(bi.intent) for bi in batch([good]))
    same_from_log(res)
    res.refused = []
    assert slots(after(lazy, res), KLIFF)[2]["m0"] == given


def same_from_log(res, types_only: bool = True) -> None:
    """A build from the op log alone gives the same table."""
    log = [E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                         E.intent_from_json(json.loads(json.dumps(
                             op["intent"]))))
           for ops in res.ops.values() for op in ops]
    # (the list as written is never a mod's own)
    assert not types_only or all(E.uses_raw(bi.intent) for bi in log)
    again = E.build_table_207("equipslotinfo.pabgb", *table("equipslotinfo"),
                              log, game="game 2.07.03")
    assert not again.refused, again.refused
    assert (again.new_body, again.new_header) == \
        (res.new_body, res.new_header)


def _copy(*patches) -> dict:
    return {"op": "clone_record", "source_key": KLIFF, "new_key": 999,
            "patches": [{"path": "string_key", "new": "Test_Slots"},
                        *({"path": p, "new": v} for p, v in patches)]}


@pytest.mark.parametrize("how", ["object", "list_set", "list_merge",
                                 "clone", "clone object", "all slots"])
def test_a_type_is_kept_whichever_way_the_slot_is_changed(lazy, how):
    """Only a set of ``etl_hashes`` itself kept it; every other way took it
    out of the slot without a word."""
    old = slots(lazy, KLIFF)
    extra = old[0]["m0"][0]
    new = {"etl_hashes": [extra, *(
        t for t in old[2]["m0"] if t != SPEAR_GUN)]}
    it = {"op": "set", "key": KLIFF, "field": "entries"}
    it = {
        "object": {**it, "field": "entries[2]", "new": new},
        "list_set": {**it, "op": "list_set", "where": {"slot_index": 2},
                     "new": new},
        "list_merge": {**it, "op": "list_merge", "merge_key": "slot_index",
                       "new": [{"slot_index": 2, **new}]},
        "clone": _copy(("entries[2].etl_hashes", new["etl_hashes"])),
        "clone object": _copy(("entries[2]", new)),
        "all slots": {**it, "new": [named(m, **(
            new if i == 2 else {"etl_hashes": [
                t for t in m["m0"] if t != SPEAR_GUN]}),
                **{"m0.m21": m["m21"]}) for i, m in enumerate(old)]},
    }[how]
    res = build([it])
    got = slots(after(lazy, res), 999 if how.startswith("clone") else KLIFF)
    assert [m["m0"] for m in got] == [
        [extra, *m["m0"]] if i == 2 else m["m0"] for i, m in enumerate(old)]
    same_from_log(res)
    assert any("slot 2: 777157756" in n and "were kept" in n
               for n in res.notes), res.notes


def test_one_list_for_several_slots_keeps_each_slots_own_types(lazy):
    old = slots(lazy, KLIFF)
    also = old[0]["m0"][0]
    hit = [i for i, m in enumerate(old) if m["m14"] == 1]
    assert len(hit) > 1
    res = build([{"op": "list_set", "key": KLIFF, "field": "entries",
                  "where": {"is_hide_equip_in_dyeing_process_113": 1,
                            "all": True},
                  "new": {"etl_hashes": [also]}}])
    got = slots(after(lazy, res), KLIFF)
    for i in hit:
        assert set(got[i]["m0"]) == {also, *old[i]["m0"]}
    same_from_log(res)


def test_one_list_for_the_games_slots_and_a_new_one(lazy):
    """What the log had for the list lacked the new slot, so the final
    check's build from it was refused."""
    old = slots(lazy, GOBLIN)
    new = named(slots(lazy, KLIFF)[12], slot_index=len(old),
                is_hide_equip_in_dyeing_process_113=old[0]["m14"])
    also = slots(lazy, KLIFF)[0]["m0"][0]
    res = build([add(GOBLIN, new), {
        "op": "list_set", "key": GOBLIN, "field": "entries",
        "where": {"is_hide_equip_in_dyeing_process_113": old[0]["m14"],
                  "all": True}, "new": {"etl_hashes": [also]}}])
    got = slots(after(lazy, res), GOBLIN)
    assert got[-1]["m0"] == [also] and also in got[0]["m0"]
    same_from_log(res, types_only=False)


def test_a_copied_record_keeps_its_slots_in_their_places():
    """A clone's patch gave a slot another slot's number."""
    says = "would leave number 9 at place 3"
    assert says in why([_copy(("entries[3].slot_index", 9))])
    assert says in why([_copy(("entries[3]", {"slot_index": 9}))])


def test_the_key_given_as_the_name(lazy):
    old = slots(lazy, KLIFF)[0]["m0"]
    new = [*old, SPEAR_GUN]
    t = after(lazy, build([types(KLIFF, 0, new, entry="1")]))
    assert slots(t, KLIFF)[0]["m0"] == new


def test_a_type_the_game_lacks_is_refused(lazy):
    old = slots(lazy, KLIFF)[0]["m0"]
    known = {e.key for e in C.parse_header_206(
        *reversed(table("equiptypeinfo"))).entries}

    def live(stem: str, k: int) -> bool:
        return stem == "equiptypeinfo" and k in known
    assert "is a key of equiptypeinfo" in why(
        [types(KLIFF, 0, [*old, 12345])], live_in=live)
    assert "is a key of equiptypeinfo" in why(
        [{"op": "list_union", "key": KLIFF, "new": [12345],
          "field": "entries[0].etl_hashes"}], live_in=live)
    # a number a tool saved as a decimal, and 0, which no slot lists
    for bad in (1.0, 0):
        assert "is a key of equiptypeinfo" in why(
            [types(KLIFF, 0, [*old, bad])], live_in=live)
    pad = {"op": "set", "key": KLIFF, "field": "entries[0].tail_pad_u32"}
    assert "is a key of equiptypeinfo" in why([{**pad, "new": 2.0}],
                                              live_in=live)
    # (the slots of the game that name no type there hold 0)
    assert not build([{**pad, "new": 0}], live_in=live).refused
    t = after(lazy, build([types(KLIFF, 0, [*old, float(SPEAR_GUN)])],
                          live_in=live))
    assert slots(t, KLIFF)[0]["m0"] == [*old, SPEAR_GUN]


# ── new slots ───────────────────────────────────────────────────────────

def test_new_slots_are_copies_of_the_games_but_for_their_number(lazy):
    src = slots(lazy, KLIFF)
    n = len(slots(lazy, GOBLIN))
    new = [named(src[12], slot_index=n,
                 is_hide_equip_in_dyeing_process_113=0),
           named(src[13], slot_index=n + 1)]
    res = build([add(GOBLIN, *new)])
    got = slots(after(lazy, res), GOBLIN)
    assert got[:n] == slots(lazy, GOBLIN)
    assert got[n:] == [{**src[12], "m2": n, "m14": 0},
                       {**src[13], "m2": n + 1}]
    assert any("don't say one value" in x for x in res.notes)


def test_a_record_that_holds_other_values_there_is_said(lazy):
    src = slots(lazy, KLIFF)
    n = len(slots(lazy, PRIMARY))
    res = build([add(PRIMARY, named(src[12], slot_index=n))])
    got = slots(after(lazy, res), PRIMARY)[n]
    assert got["m21"] == 1
    assert any("also hold others" in x for x in res.notes)


@pytest.mark.parametrize(("over", "says"), [
    ({"slot_index": 3}, "would leave number 3 at place"),
    ({"name_hash": 5}, "no element of the same kind"),
    ({"fields_u32": [0, 0, 0]}, "fields_u32 is 4 values, not 3"),
    ({"tail_byte_7": 2}, "tail_byte_7 can only be one of 0, 1"),
    ({"complex_blob": [1]}, "complex_blob can only be an empty list"),
    ({"name_hash_2": 1}, "name_hash_2 can only be 3938836851"),
])
def test_a_slot_unlike_the_games_is_refused(lazy, over, says):
    n = len(slots(lazy, GOBLIN))
    m = named(slots(lazy, KLIFF)[12], slot_index=n)
    m.update(over)
    assert says in why([add(GOBLIN, m)])


def test_an_empty_list_empties_no_other_text():
    """DMM writes a slot's empty ``complex_blob`` as ``[]``; every text of
    every table took that, and lost what it said."""
    stem = "partprefabdyeslotinfo"
    lz, says = open_lazy(stem, *table(stem))
    assert lz is not None, says
    res = E.build_table_207(f"{stem}.pabgb", *table(stem), batch([
        {"op": "set", "key": lz.table.records[0].key,
         "field": "mesh_file_name", "new": []}]), game="game 2.07.03")
    assert "[] isn't a string" in res.refused[0][1] and not res.changes


def test_a_new_slot_names_every_member(lazy):
    n = len(slots(lazy, GOBLIN))
    m = named(slots(lazy, KLIFF)[12], slot_index=n)
    del m["slot_name_hash_116"], m["fields_u32"]
    assert "missing: m0.m5, m0.m6, m0.m7, m0.m8, m0.m11" in why(
        [add(GOBLIN, m)])


def test_the_higher_priority_keeps_the_next_number(lazy):
    """The batch has the mod with the highest priority last. The first one
    kept the number, and the reason didn't name it."""
    n = len(slots(lazy, GOBLIN))
    m = [named(slots(lazy, KLIFF)[i], slot_index=n) for i in (12, 13, 3)]
    res = build(*([add(GOBLIN, x)] for x in m))
    assert [bi.mod_id for bi, _w in res.refused] == [1, 2]
    for (_bi, says), by in zip(res.refused, (2, 3), strict=True):
        assert (f"'mod {by}' adds slot number {n} to record {GOBLIN} too "
                f"and has the higher priority") in says
    same_from_log(res, types_only=False)
    res.refused = []
    assert slots(after(lazy, res), GOBLIN)[n:] == [
        {**slots(lazy, KLIFF)[3], "m2": n}]


def test_a_slot_that_fits_nowhere_costs_no_other_mod_its_own(lazy):
    """The later mod's numbers are wrong without the other mod too, or its
    change goes for another reason: the other keeps its slot."""
    n = len(slots(lazy, GOBLIN))
    m, m2, m3 = (named(slots(lazy, KLIFF)[i], slot_index=n)
                 for i in (12, 13, 3))

    def here(s: str, k: int) -> bool:
        return s == "equiptypeinfo" and k != 5
    for bad in ([{**m2, "slot_index": n + 5}], [m2, m3],
                [{**m2, "etl_hashes": [5]}]):
        res = build([add(GOBLIN, m)], [add(GOBLIN, *bad)], live_in=here)
        assert [bi.mod_id for bi, _w in res.refused] == [2]
        res.refused = []
        assert len(slots(after(lazy, res), GOBLIN)) == n + 1


def test_a_match_loses_the_number_on_that_record_only(lazy):
    many = {r.key for r in lazy.table.records
            if len(slots(lazy, r.key)) == len(slots(lazy, GOBLIN))}
    assert GOBLIN in many and len(many) > 1
    n = len(slots(lazy, GOBLIN))
    low, top = (named(slots(lazy, KLIFF)[i], slot_index=n) for i in (12, 13))
    every = {"op": "list_union", "match": {"key": {"$in": sorted(many)}},
             "field": "entries", "new": [low]}
    res = build([every], [add(GOBLIN, top)])
    assert [(bi.mod_id, bi.intent.key) for bi, _w in res.refused] == [
        (1, GOBLIN)]
    res.refused = []
    t = after(lazy, res)
    for k in many:
        assert slots(t, k)[n]["m0"] == (
            top if k == GOBLIN else low)["etl_hashes"]


def test_a_slot_after_the_lost_number_is_left_out_too(lazy):
    n = len(slots(lazy, GOBLIN))
    m = [named(slots(lazy, KLIFF)[12], slot_index=n + i) for i in (0, 1)]
    top = named(slots(lazy, KLIFF)[13], slot_index=n)
    res = build([add(GOBLIN, m[0]), add(GOBLIN, m[1])], [add(GOBLIN, top)])
    assert [bi.mod_id for bi, _w in res.refused] == [1, 1]
    assert all("'mod 2' adds slot" in w for _bi, w in res.refused)
    res.refused = []
    assert len(slots(after(lazy, res), GOBLIN)) == n + 1


def test_two_mods_change_one_slot_together(lazy):
    old = slots(lazy, KLIFF)[0]
    res = build([types(KLIFF, 0, [*old["m0"], SPEAR_GUN])],
                [{"op": "set", "key": KLIFF, "new": 1 - old["m14"], "field":
                  "entries[0].is_hide_equip_in_dyeing_process_113"}])
    got = slots(after(lazy, res), KLIFF)[0]
    assert got == {**old, "m0": [*old["m0"], SPEAR_GUN],
                   "m14": 1 - old["m14"]}


# ── a slot in the layout's names, a whole list, a record as bytes ───────

def codec(m: dict, **over) -> dict:
    """A slot in the names of the game's layout."""
    return {"m0": {**m, "m9": {**m["m9"], "text": ""}, **over}}


@pytest.mark.parametrize("how", ["append", "whole", "clone"])
def test_a_slot_given_whole_in_the_layouts_names(lazy, how):
    """It was refused as missing all of the members it gives."""
    old = slots(lazy, GOBLIN)
    n, new = len(old), slots(lazy, KLIFF)[12]
    every = [*(codec(m) for m in old), codec(new, m2=n)]
    it = {"append": {"op": "list_append", "key": GOBLIN, "field": "_list",
                     "new": every[-1]},
          "whole": {"op": "set", "key": GOBLIN, "field": "_list",
                    "new": every},
          "clone": {"op": "clone_record", "source_key": GOBLIN,
                    "new_key": 999, "patches": [
                        {"path": "string_key", "new": "Test_Slots"},
                        {"path": "entries", "new": every}]}}[how]
    res = build([it])
    assert slots(after(lazy, res), 999 if how == "clone" else GOBLIN) == [
        *old, {**new, "m2": n}]
    same_from_log(res, types_only=False)


def test_a_slot_in_the_layouts_names_still_gives_every_member(lazy):
    m = codec(slots(lazy, KLIFF)[12], m2=len(slots(lazy, GOBLIN)))
    del m["m0"]["m3"], m["m0"]["m20"]
    assert why([{"op": "list_append", "key": GOBLIN, "field": "_list",
                 "new": m}]).endswith("missing: m0.m3, m0.m20")


def test_every_character_takes_its_whole_list_in_dmms_names(lazy):
    """The one value those names don't have differs between the human
    characters, so 12 of 22 lists were refused. A slot the game has at its
    place keeps the game's value."""
    keys = [r.key for r in lazy.table.records]
    assert len(keys) > 20
    res = build([{"op": "set", "key": k, "field": "entries", "new": [
        named(m, field_u64=m["m3"] + (i == 2))
        for i, m in enumerate(slots(lazy, k))]} for k in keys])
    t = after(lazy, res)
    for k in keys:
        assert slots(t, k) == [{**m, "m3": m["m3"] + (i == 2)}
                               for i, m in enumerate(slots(lazy, k))]
    # another slot in its place doesn't get that slot's value
    old = slots(lazy, KLIFF)
    assert "doesn't give m0.m21" in why([
        {"op": "set", "key": KLIFF, "field": "entries", "new": [
            named(m, **({"slot_name_hash_116": 5} if i == 2 else {}))
            for i, m in enumerate(old)]}])


@pytest.mark.parametrize("field, m", [("slot_name_hash_116", "m11"),
                                      ("name_hash", "m1")])
def test_a_lower_mod_doesnt_cost_the_higher_its_whole_list(lazy, field, m):
    """The game's slot was looked up as the lower mod had left it, so the
    higher mod's slot wasn't known for the game's own and its whole list
    was refused."""
    for k in (KLIFF, GOBLIN):
        old = slots(lazy, k)
        whole = {"op": "set", "key": k, "field": "entries", "new": [
            named(s, field_u64=s["m3"] + (i == 2))
            for i, s in enumerate(old)]}
        for i in range(len(old)):
            res = build([{"op": "set", "key": k, "new": 5,
                          "field": f"entries[{i}].{field}"}], [whole])
            assert slots(after(lazy, res), k) == [
                {**s, "m3": s["m3"] + (j == 2)} for j, s in enumerate(old)]


def as_bytes(lazy, slot: dict) -> dict:
    """The goblin's record with one more slot, as a mod's bytes."""
    t = after(lazy, build([add(GOBLIN, slot)]))
    rec = t.record(GOBLIN)
    raw = struct.pack("<I", len(rec.name)) + rec.name \
        + GOBLIN.to_bytes(t.frame.key_size, "little") \
        + b"".join(c.encode() for c in t.tree(GOBLIN).children)
    return {"op": "set", "key": GOBLIN, "field": B.WHOLE,
            "new": base64.b64encode(raw).decode()}


@pytest.mark.parametrize("low", ["bytes", "names"])
@pytest.mark.parametrize("top", ["bytes", "names"])
def test_bytes_and_names_dont_leave_two_slots_with_one_number(lazy, low,
                                                              top):
    n = len(slots(lazy, GOBLIN))
    m = [named(slots(lazy, KLIFF)[i], slot_index=n) for i in (12, 13)]
    res = build(*([as_bytes(lazy, x) if how == "bytes" else add(GOBLIN, x)]
                  for how, x in zip((low, top), m, strict=True)))
    (bi, says), = res.refused
    assert bi.mod_id == 1
    assert f"'mod 2' adds slot number {n} to record {GOBLIN}" in says
    same_from_log(res, types_only=False)
    res.refused = []
    assert slots(after(lazy, res), GOBLIN)[n:] == [
        {**slots(lazy, KLIFF)[13], "m2": n}]


# ── a whole list or a record's bytes against another mod's slot ─────────

def goblins(lazy, n_new: int | None = None, **first) -> dict:
    """The goblin's whole list, slot 0 changed by ``first``, with one of
    Kliff's slots after it."""
    every = [named(m, **(first if i == 0 else {}))
             for i, m in enumerate(slots(lazy, GOBLIN))]
    if n_new is not None:
        every.append(named(slots(lazy, KLIFF)[n_new], slot_index=len(every)))
    return {"op": "set", "key": GOBLIN, "field": "entries", "new": every}


def test_a_new_slot_wins_over_a_lower_whole_list_that_changes_a_slot(lazy):
    """The changed slot counted as one the lower mod adds, so the higher
    one's was refused, and the reason didn't name the other mod."""
    n = len(slots(lazy, GOBLIN))
    top = named(slots(lazy, KLIFF)[13], slot_index=n)
    res = build([goblins(lazy, 12, field_u64=777)], [add(GOBLIN, top)])
    (bi, says), = res.refused
    assert bi.mod_id == 1 and f"'mod 2' adds slot number {n}" in says
    same_from_log(res, types_only=False)
    res.refused = []
    assert slots(after(lazy, res), GOBLIN) == [
        *slots(lazy, GOBLIN), {**slots(lazy, KLIFF)[13], "m2": n}]


def test_a_slot_that_needs_the_lower_mods_slots_costs_it_nothing(lazy):
    """The higher mod's number fits only behind the lower mod's slots, so
    it isn't used without them. The reason names that mod."""
    n = len(slots(lazy, GOBLIN))
    low = [named(slots(lazy, KLIFF)[12], slot_index=n + i) for i in (0, 1)]
    res = build([add(GOBLIN, *low)],
                [add(GOBLIN, named(slots(lazy, KLIFF)[13],
                                   slot_index=n + 1))])
    (bi, says), = res.refused
    assert bi.mod_id == 2 and "'mod 1' has a slot there" in says
    res.refused = []
    assert len(slots(after(lazy, res), GOBLIN)) == n + 2


@pytest.mark.parametrize("low", ["bytes", "whole"])
def test_the_reason_says_the_whole_change_is_left_out(lazy, low):
    n = len(slots(lazy, GOBLIN))
    m = [named(slots(lazy, KLIFF)[i], slot_index=n) for i in (12, 13, 3)]
    res = build([as_bytes(lazy, m[0]) if low == "bytes"
                 else goblins(lazy, 12, field_u64=777)],
                [add(GOBLIN, m[1])], [add(GOBLIN, m[2])])
    assert [bi.mod_id for bi, _w in res.refused] == [1, 2]
    for _bi, says in res.refused:
        # (the second mod's slot isn't used either)
        assert "so its slot is used" not in says
        assert "this change was left out as a whole" in says


def test_a_slot_the_higher_mods_list_takes_out_is_said(lazy):
    """The note said to check in the game that the slot works."""
    n = len(slots(lazy, GOBLIN))
    res = build([add(GOBLIN, named(slots(lazy, KLIFF)[12], slot_index=n))],
                [goblins(lazy, field_u64=777)])
    assert len(slots(after(lazy, res), GOBLIN)) == n
    assert not any("'mod 1'" in x and "Check in the game" in x
                   for x in res.notes), res.notes
    assert any("'mod 1'" in x and "'mod 2'" in x and "takes them out" in x
               for x in res.notes), res.notes


def test_a_refused_change_isnt_said_to_be_overridden(lazy):
    old = slots(lazy, GOBLIN)[0]

    def put(field: str, new) -> dict:
        return {"op": "set", "key": GOBLIN, "field": f"entries[0].{field}",
                "new": new}
    res = build([put("slot_index", 5)], [put("slot_index", 0)])
    assert [bi.mod_id for bi, _w in res.refused] == [1]
    assert not any("overrides" in x for x in res.notes), res.notes
    # one that was made before it still is
    res = build([put("field_u64", 5), put("slot_index", 5)],
                [put("field_u64", old["m3"] + 7)])
    assert any("'mod 2' overrides 'mod 1'" in x and "(5 -> " in x
               for x in res.notes), res.notes


# ── a new slot beside a copied character ────────────────────────────────

@pytest.mark.parametrize("how", ["other record", "in the copy", "whole"])
def test_a_new_slot_beside_a_copied_record(lazy, how):
    """The search for the value DMM's names don't have read the game's
    bytes of the copied record, which has none: an internal error."""
    old = slots(lazy, KLIFF)
    key = GOBLIN if how == "other record" else 999
    n = len(slots(lazy, key if key == GOBLIN else KLIFF))
    new = named(old[12], slot_index=n)
    if how == "whole":
        mod = [_copy(("entries", [*(named(m) for m in old), new]))]
    else:
        mod = [_copy(), add(key, new)]
    res = build(mod)
    got = slots(after(lazy, res), key)
    assert len(got) == n + 1 and got[n] == {**old[12], "m2": n}
    assert any("don't say one value" in x for x in res.notes)
    same_from_log(res, types_only=False)


@pytest.mark.parametrize("copy_first", [True, False])
def test_one_mod_copies_a_character_and_another_adds_a_slot(lazy,
                                                            copy_first):
    n = len(slots(lazy, GOBLIN))
    mods = [[_copy()],
            [add(GOBLIN, named(slots(lazy, KLIFF)[12], slot_index=n))]]
    t = after(lazy, build(*(mods if copy_first else mods[::-1])))
    assert slots(t, 999) == slots(lazy, KLIFF)
    assert len(slots(t, GOBLIN)) == n + 1


def test_a_slot_doesnt_cost_the_record_it_is_added_to(lazy):
    """Leaving out the change that adds the record leaves no record."""
    old = slots(lazy, KLIFF)
    n = len(old)
    res = build([_copy(("entries", [
        *(named(m) for m in old), named(old[12], slot_index=n)]))],
        [add(999, named(old[13], slot_index=n))])
    (bi, says), = res.refused
    assert bi.mod_id == 2 and "'mod 1' has a slot there" in says
    res.refused = []
    assert len(slots(after(lazy, res), 999)) == n + 1
