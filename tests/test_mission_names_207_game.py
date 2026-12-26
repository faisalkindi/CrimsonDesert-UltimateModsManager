"""missioninfo in DMM's names, on a real game 2.07.0x: the wait of a
branch and the kind of a mission's mark on the map.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every change is also replayed on the DLC's copy, as Apply does.
"""
from __future__ import annotations

import collections
import struct

import pytest

from cdumm import i18n

from .test_character_names_207_game import (
    LANGS,
    field,
    leaves,
    ok,
    one,
    why,
)
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, lazies

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

STEM = "missioninfo"


def mission(stages: bool, branches: int = 1) -> int:
    base, dlc = lazies(STEM)
    return next(
        r.key for r in base.table.records if dlc.table.has(r.key)
        and bool(leaves(field(base.table, r.key, "_executeStageList")))
        is stages
        and len(leaves(field(base.table, r.key, "_branchMissionList")))
        >= branches)


def test_the_wait_of_a_branch():
    key = mission(stages=False)
    was = [leaves(field(lz.table, key, "_branchMissionList"))
           for lz in lazies(STEM)]
    first = was[0][0]
    after = ok(STEM, [one(key, "execute_stage_list[0].raw_b", 90000)])
    for t, old in zip(after, was, strict=True):
        # the DLC's copy may list more branches, and not in this order
        i = old.index(first)
        got = leaves(field(t, key, "_branchMissionList"))
        assert got[i] == first[:12] + struct.pack("<I", 90000) + first[16:]
        assert got[:i] + got[i + 1:] == old[:i] + old[i + 1:]
        assert not leaves(field(t, key, "_executeStageList"))


def test_the_wait_a_mod_expects_or_matches():
    key, path = mission(stages=False), "execute_stage_list[0].raw_b"
    was = struct.unpack_from("<I", leaves(field(
        lazies(STEM)[0].table, key, "_branchMissionList"))[0], 12)[0]
    want = ok(STEM, [one(key, path, 90000)])[0].tree(key).encode()

    def matching(v: int, by: str = path) -> dict:
        return {"op": "set", "match": {"key": key, by: v}, "field": path,
                "new": 90000}
    for it in (one(key, path, 90000, old=was), matching(was),
               matching(was, "branch_mission_list[0].raw_b")):
        res = build(STEM, [it])
        assert not res.refused, res.refused
        assert ok(STEM, [it])[0].tree(key).encode() == want
    assert "the mod was made for other values" in why(
        STEM, [one(key, path, 90000, old=was + 1)])
    res = build(STEM, [matching(was + 1)])
    assert not res.changes and "selected no record" in " ".join(res.notes)
    # of the other missions it can't be told which list is meant
    assert "which of the two lists the mod means isn't known" in why(
        STEM, [{"op": "set", "match": {path: was}, "field": path,
                "new": 90000}])


def test_a_mission_with_stages_of_its_own_is_refused():
    key = mission(stages=True)
    said = why(STEM, [one(key, "execute_stage_list[0].raw_b", 0)])
    assert "which of the two lists the mod means isn't known" in said


@pytest.mark.parametrize("lang", LANGS)
def test_that_refusal_in_the_users_language(lang):
    path = "execute_stage_list[0].raw_b"
    said = why(STEM, [one(mission(stages=True), path, 0)])
    told = i18n._load_file(lang)["said.f3_branch_wait"]
    i18n.load(lang)
    try:
        for before, after in (("", ""), ("1000094.x: ", "1000094.x: ")):
            got = i18n.localize(before + said)
            assert got == after + told.format(
                game=i18n.localize("game 2.07.03"), name=path)
    finally:
        i18n.load("en")


def test_only_the_wait_is_known():
    key = mission(stages=False)
    assert why(STEM, [one(key, "execute_stage_list[0].raw_a", 0)])


def test_the_kind_of_a_mark_on_the_map():
    kinds: collections.Counter = collections.Counter()
    for lz in lazies(STEM):
        for r in lz.table.records:
            kinds[field(lz.table, r.key, "_uiDesc")["m6"][0]] += 1
    assert set(kinds) == {0, 1, 2, 3, 4} and min(kinds.values()) >= 10
    key = mission(stages=False)
    was = field(lazies(STEM)[0].table, key, "_uiDesc")["m6"]
    new = 1 if was[0] != 1 else 2
    for t in ok(STEM, [one(key, "ui_desc.flag_a", new)]):
        assert field(t, key, "_uiDesc")["m6"] == bytes([new]) + was[1:]
    assert "flag_a can only be one of 0, 1, 2, 3, 4, not 5" in why(
        STEM, [one(key, "ui_desc.flag_a", 5)])
