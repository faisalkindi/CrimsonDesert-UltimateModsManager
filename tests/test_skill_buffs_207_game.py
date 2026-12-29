"""The buffs of a skill's levels in DMM's names, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every change is also replayed on the DLC's copy, as Apply does.
"""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import table_codec_206 as C

from .test_character_names_207_game import leaves, ok, one, why
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, lazies, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


def levels(t, key: int) -> list[list[dict]]:
    """Each level's buffs."""
    return [lv["m0"] for lv in leaves(C.to_py(t.tree(key))["_buffLevelList"])]


def raw(t, key: int) -> list[list[bytes]]:
    return [[b.encode() for b in lv.child("m0").children]
            for lv in t.tree(key).child("_buffLevelList").children]


def kind(b: dict) -> int:
    return b["m0"]["value"]["tag"]


def find(tag: int) -> tuple[int, int, int]:
    """A skill in both copies with a buff of kind ``tag``: key, level,
    buff."""
    base, dlc = lazies("skill")
    for r in base.table.records:
        if dlc.table.has(r.key) and raw(base.table, r.key) == raw(
                dlc.table, r.key):
            for i, lv in enumerate(levels(base.table, r.key)):
                for j, b in enumerate(lv):
                    if kind(b) == tag:
                        return r.key, i, j
    raise AssertionError(tag)


def body(t, at: tuple[int, int, int]):
    return levels(t, at[0])[at[1]][at[2]]["m0"]["value"]["value"]


def named(at, name: str) -> str:
    return f"buff_level_list[{at[1]}][{at[2]}].{name}"


@pytest.mark.parametrize(("tag", "name", "off", "fmt"), [
    (3, "f01", 4, "<q"), (12, "f01", 4, "<q"),
    (5, "f01.field_0", 4, "<q"), (5, "f01.field_8", 12, "<q")])
def test_the_number_of_a_status(tag, name, off, fmt):
    at = find(tag)
    was = body(lazies("skill")[0].table, at)
    for t in ok("skill", [one(at[0], named(at, f"variant.body.{name}"),
                              -7)]):
        assert body(t, at) == was[:off] + struct.pack(fmt, -7) + was[off + 8:]


def test_the_buff_and_level_a_buff_changes():
    at = find(79)
    keys = {e.key for e in C.parse_header_206(
        *reversed(table("buffinfo"))).entries}
    new = next(iter(sorted(keys)))

    def live(stem: str, k: int) -> bool:
        return stem != "buffinfo" or k in keys
    # a level below 0, with its sign and without
    for v in (-2, (1 << 32) - 2):
        for t in ok("skill", [
                one(at[0], named(at, "variant.body.f00"), new),
                one(at[0], named(at, "variant.body.f01"), v)], live_in=live):
            got = body(t, at)
            got = got if isinstance(got, bytes) else got.to_bytes(8, "little")
            assert struct.unpack("<Ii", got) == (new, -2)
    assert "is a key of buffinfo" in why("skill", [
        one(at[0], named(at, "variant.body.f00"), 5)], live_in=live)


@pytest.mark.parametrize(("tag", "name", "stem"), [
    (3, "f00", "statusinfo"), (5, "f00", "statusinfo"),
    (12, "f00", "statusinfo"), (79, "f00", "buffinfo"),
    (10, "u32_24", "characterinfo")])
def test_what_a_buff_names_must_exist(tag, name, stem):
    at = find(tag)
    keys = {e.key for e in C.parse_header_206(*reversed(table(stem))).entries}
    assert not keys & {0, 5}
    for v in (0, 5, 5.0):
        assert f"is a key of {stem}" in why("skill", [one(
            at[0], named(at, f"variant.body.{name}"), v)],
            live_in=lambda s, k: s != stem or k in keys)


def test_the_value_a_mod_expects():
    at = find(79)
    path = named(at, "variant.body.f01")
    got = body(lazies("skill")[0].table, at)
    got = got if isinstance(got, bytes) else got.to_bytes(8, "little")
    was = struct.unpack_from("<i", got, 4)[0]
    ok("skill", [one(at[0], path, was + 7, old=was)])
    # below 0, with its sign and without
    low = [one(at[0], path, -2)]
    for v in (-2, (1 << 32) - 2):
        ok("skill", [*low, one(at[0], path, 4, old=v)])
    assert "the mod was made for other values" in why(
        "skill", [one(at[0], path, 4, old=was + 1)])


def test_a_match_by_level_and_buff():
    at = find(79)
    base = lazies("skill")[0].table
    was = levels(base, at[0])[at[1]][at[2]]["m0"]["value"]["pre"]["m25"]
    path = named(at, "base.by132")
    for by in (path, path.replace(f"[{at[2]}]", f".m0[{at[2]}]"),
               path.replace(f"[{at[2]}]", "[*]")):
        t, _d = ok("skill", [{
            "op": "set", "match": {"key": at[0], by: was},
            "field": named(at, "base.id"), "new": 88}])
        assert levels(t, at[0])[at[1]][at[2]]["m0"]["value"]["pre"][
            "m0"] == 88
    res = build("skill", [{
        "op": "set", "match": {"key": at[0], path: was + 100},
        "field": named(at, "base.id"), "new": 88}])
    assert not res.refused and not res.changes


def test_the_members_every_buff_has():
    at = find(79)
    for t in ok("skill", [one(at[0], named(at, "base.qword_a"), 5000)],
                [one(at[0], named(at, "base.id"), 3)]):
        pre = levels(t, at[0])[at[1]][at[2]]["m0"]["value"]["pre"]
        assert (pre["m4"], pre["m0"]) == (5000, 3)


def test_a_summons_values():
    at = find(10)
    v = body(lazies("skill")[0].table, at)["m0"]
    for t in ok("skill", [
            one(at[0], named(at, "variant.body.u32_40"), 77),
            one(at[0], named(at, "variant.body.u8_64"), 1),
            one(at[0], named(at, "variant.body.u64_72"), 123)]):
        got = body(t, at)["m0"]
        assert got["m4"] == v["m4"][:8] + struct.pack("<I", 77) + v["m4"][12:]
        assert (got["m9"], got["m12"]) == (1, 123)
    assert why("skill", [one(at[0], named(at, "variant.body.u8_64"), 5)])


def test_a_kind_whose_body_is_not_known_is_refused():
    base, _dlc = lazies("skill")
    known = {3, 5, 10, 12, 79}
    at = next((r.key, i, j) for r in base.table.records
              for i, lv in enumerate(levels(base.table, r.key))
              for j, b in enumerate(lv) if kind(b) not in known)
    assert why("skill", [one(at[0], named(at, "variant.body.f01"), 1)])
