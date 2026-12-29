"""A new buff of a skill's level in DMM's names, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every change is also replayed on the DLC's copy, as Apply does.
"""
from __future__ import annotations

import struct

import pytest

from .test_character_names_207_game import ok, why
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, lazies
from .test_skill_buffs_207_game import raw

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

#: a passive whose first level has more buffs in the DLC's copy
BASICS = 66008


def buff(**over) -> dict:
    out = {"absent_flag": 0, "base": {
        "asset_path": "made up", "by132": 3, "by58": 0, "by68": 0, "by69": 0,
        "carray_u16": [], "carray_u32": [], "category": 0, "flags_a": 0,
        "flags_b": 2, "id": 0, "lookup_88": 3938836851,
        "lookup_90": 3938836851, "lookup_a_60": None, "lookup_b_62": 0,
        "lookup_c_64": 0, "lookup_d_66": 0, "name_id": 0, "qword_a": 0,
        "qword_b": 0, "qword_c": 0, "tag": 79, "u32_at128": 0,
        "u32_at136": 0, "u32_at72": 0, "u32_at76": 0, "u32_at80": 0,
        "u32_at84": 0},
        "variant": {"type": "ChangeBuffLevelBuffData",
                    "body": {"f00": 1000124, "f01": 1}}}
    out.update(over)
    return out


def add(*new) -> list[dict]:
    return [{"op": "list_union", "key": BASICS, "new": list(new),
             "field": "buff_level_list[0]"}]


def test_a_new_buff_goes_to_the_same_level_of_both_copies():
    base, dlc = lazies("skill")
    was = [raw(lz.table, BASICS) for lz in (base, dlc)]
    assert was[0] != was[1] and len(was[0]) == len(was[1])
    like = next(b for r in base.table.records for lv in raw(base.table, r.key)
                for b in lv if b[1:3] == b"\x4f\0")
    for t, old in zip(ok("skill", add(buff())), was, strict=True):
        got = raw(t, BASICS)
        assert got[0][:-1] == old[0] and got[1:] == old[1:]
        assert got[0][-1][:3] == like[:3]
        assert got[0][-1][-8:] == struct.pack("<Ii", 1000124, 1)


def test_a_buff_already_there_is_not_added_twice():
    res = build("skill", add(buff()), add(buff()))
    assert not res.refused, res.refused
    one_, two = ok("skill", add(buff())), ok("skill", add(buff()),
                                             add(buff()))
    for a, b in zip(one_, two, strict=True):
        assert raw(a, BASICS) == raw(b, BASICS)


def test_a_new_buff_gives_every_value():
    b = buff()
    del b["base"]["u32_at84"], b["variant"]["body"]["f01"]
    said = why("skill", add(b))
    assert "it leaves out" in said
    assert "base.u32_at84" in said and "variant.body.f01" in said


def test_a_new_buff_names_one_that_exists():
    for v in (0, 5):
        b = buff()
        b["variant"]["body"]["f00"] = v
        assert "is a key of buffinfo" in why(
            "skill", add(b), live_in=lambda s, k: s != "buffinfo" or k > 5)


@pytest.mark.parametrize(("tag", "name"), [
    (12, "VaryDataDefinedStatBuffData"), (79, "Another"), (999, None)])
def test_a_new_buff_of_a_kind_not_known(tag, name):
    b = buff()
    b["base"]["tag"], b["variant"]["type"] = tag, name
    said = why("skill", add(b))
    assert (f"known on game 2.07.03: 79 (ChangeBuffLevelBuffData), not {tag} "
            f"({name})") in said
