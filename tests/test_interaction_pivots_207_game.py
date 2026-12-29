"""DMM's names for an interaction's pivots, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every change is also replayed on the DLC's copy, as Apply does.
"""
from __future__ import annotations

import struct

import pytest

from .test_character_names_207_game import field, leaves, ok, one, why
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, lazies

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def near(want):
    return pytest.approx(want, abs=1e-6)


def pivoted() -> int:
    base, dlc = lazies("interactioninfo")
    return next(r.key for r in base.table.records if dlc.table.has(r.key)
                and leaves(field(base.table, r.key, "_interactionPivotList")))


def pivot(t, key: int) -> dict:
    return leaves(field(t, key, "_interactionPivotList"))[0]


def test_the_parts_of_a_pivot():
    key = pivoted()
    was = pivot(lazies("interactioninfo")[0].table, key)
    at = "interaction_pivot_list[0]"
    new = {"tag_a": "B_Test_01", "pivot_key_name_116": "My_Pivot",
           "vec_a": [1.0, 2.0, 3.0], "vec_c": [-1.2, 0.0, -0.3],
           "vec_e": [-3.14, 3.14, 0.52], "raw_e_3": 1076333878,
           "target_goto_offset_radius": 0,
           "raw_f": 0, "raw_f_1": 0, "raw_g": 0, "raw_g_1": 0}
    for t in ok("interactioninfo", [
            one(key, f"{at}.{k}", v) for k, v in new.items()]):
        got = pivot(t, key)
        assert (got["m0"], got["m1"]) == (b"My_Pivot", b"B_Test_01")
        assert struct.unpack("<3f", got["m2"]) == (1.0, 2.0, 3.0)
        assert struct.unpack("<3f", got["m6"]) == near((-1.2, 0.0, -0.3))
        assert got["m7"] in (0, bytes(8))
        assert struct.unpack("<3f", struct.pack(
            "<3I", got["m13"], got["m14"], got["m15"])) == near(
                (-3.14, 3.14, 0.52))
        assert got["m16"] == 1076333878
        assert [got[f"m{i}"] for i in range(17, 21)] == [0, 0, 0, 0]
        touched = {0, 1, 2, 6, 7, *range(13, 21)}
        assert all(got[k] == v for k, v in was.items()
                   if int(k[1:]) not in touched)


def test_two_mods_that_set_the_three_numbers():
    key, at = pivoted(), "interaction_pivot_list[0].vec_e"
    res = build("interactioninfo", [one(key, at, [4.0, 1.0, 2.0])],
                [one(key, at, [3.0, 1.0, 2.5])])
    assert not res.refused
    said = [n for n in res.notes if "overrides" in n]
    # each number they don't agree on, by its own name
    assert len(said) == 2
    assert "_interactionPivotList[0].m13 (4.0 -> 3.0)" in said[0]
    assert "_interactionPivotList[0].m15 (2.0 -> 2.5)" in said[1]
    # a mod that sets it twice clashes with nobody
    res = build("interactioninfo", [one(key, at, [4.0, 1.0, 2.0]),
                                    one(key, at, [3.0, 1.0, 2.0])])
    assert not [n for n in res.notes if "overrides" in n]


def test_the_three_numbers_a_mod_expects():
    key, at = pivoted(), "interaction_pivot_list[0].vec_e"
    was = pivot(lazies("interactioninfo")[0].table, key)
    old = list(struct.unpack("<3f", struct.pack(
        "<3I", *(was[f"m{i}"] for i in (13, 14, 15)))))
    ok("interactioninfo", [one(key, at, [1.0, 1.0, 1.0], old=old)])
    assert "the mod was made for other values" in why(
        "interactioninfo", [one(key, at, [1.0, 1.0, 1.0],
                                old=[old[0] + 9, *old[1:]])])


def test_the_vector_and_the_float_a_mod_expects():
    key, at = pivoted(), "interaction_pivot_list[0]"
    base = lazies("interactioninfo")[0].table
    vec = list(struct.unpack("<3f", pivot(base, key)["m2"]))
    # (3.1415927 is what an export shows of the stored float)
    for name, first, old, bad in (
            ("vec_a", vec, vec, [9.0, 9.0, 9.0]),
            ("vec_a", [1.1, 2.2, 3.3], [1.1, 2.2, 3.3], [1.1, 2.2, 3.4]),
            ("raw_e_3", 3.1415927, 3.1415927, 3.15),
            ("raw_e_3", 3.1415927, 1078530011, 3)):
        put = one(key, f"{at}.{name}", first)
        new = [1.0, 2.0, 3.0] if name == "vec_a" else 1.5
        ok("interactioninfo", [put, one(key, f"{at}.{name}", new, old=old)])
        assert "the mod was made for other values" in why(
            "interactioninfo", [put, one(key, f"{at}.{name}", new, old=bad)])


def test_what_is_not_known_of_a_pivot_is_refused():
    key, at = pivoted(), "interaction_pivot_list[0]"
    for name, v in (("tag_b", "x"), ("vec_b", [0.0, 0.0, 0.0]),
                    ("raw_f", 7), ("target_goto_offset_radius", 5)):
        assert why("interactioninfo", [one(key, f"{at}.{name}", v)])
    assert "can't read" in why("interactioninfo", [{
        "op": "set", "match": {f"{at}.vec_e": [0.0, 0.0, 0.0]},
        "field": f"{at}.raw_e_3", "new": 0}])
    assert "is 3 values, not" in why(
        "interactioninfo", [one(key, f"{at}.vec_e", [1.0, 2.0])])


def test_the_vector_a_mod_expects_may_be_no_number():
    """Most pivots hold three floats there that are none."""
    key, at, nan = 1000342, "interaction_pivot_list[0].vec_c", float("nan")
    assert pivot(lazies("interactioninfo")[0].table, key)["m6"] == \
        b"\xff" * 12
    for old in ([nan] * 3, [None] * 3):
        ok("interactioninfo", [one(key, at, [1.0, 2.0, 3.0], old=old)])
    for old in ([0.0] * 3, [nan, nan, 1.0]):
        assert "the mod was made for other values" in why(
            "interactioninfo", [one(key, at, [1.0, 2.0, 3.0], old=old)])
