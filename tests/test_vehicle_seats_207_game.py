"""DMM's names for a vehicle's seats, on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only). Every change is also replayed on the DLC's copy, as Apply does.
"""
from __future__ import annotations

import struct

import pytest

from .test_character_names_207_game import field, ok, one, why
from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import build, lazies

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

EMPTY = 0xEAC5E173


def test_the_bones_of_the_seats():
    seen = set()
    for lz in lazies("vehicleinfo"):
        for r in lz.table.records:
            seen |= set(struct.unpack("<16Q", field(
                lz.table, r.key, "_vehicleSeatDataList")))
    assert {v & 0xFFFFFFFF for v in seen} == {EMPTY}
    base, dlc = lazies("vehicleinfo")
    key = next(r.key for r in base.table.records if dlc.table.has(r.key))
    was = field(base.table, key, "_vehicleSeatDataList")
    # each of the game's seats, as a number and in quotes
    for i, v in enumerate(sorted(seen)):
        n = i % 16
        t, d = ok("vehicleinfo", [one(key, f"vehicle_seat_data_{n:02}",
                                      str(v) if i % 2 else v)])
        for x in (t, d):
            assert field(x, key, "_vehicleSeatDataList") == \
                was[:8 * n] + struct.pack("<Q", v) + was[8 * n + 8:]


def test_the_seat_a_mod_expects():
    base, dlc = lazies("vehicleinfo")
    key, was = next((r.key, s) for r in base.table.records
                    if dlc.table.has(r.key) for s in [struct.unpack(
                        "<16Q", field(base.table, r.key,
                                      "_vehicleSeatDataList"))]
                    if len(set(s)) > 1)
    i = next(i for i in range(16) if was[i] != was[0])
    for old in (was[i], str(was[i])):
        ok("vehicleinfo", [one(key, f"vehicle_seat_data_{i:02}", was[0],
                               old=old)])
    assert "the mod was made for other values" in why("vehicleinfo", [
        one(key, f"vehicle_seat_data_{i:02}", was[0], old=was[0])])


def test_a_bone_no_seat_has_is_refused():
    key = lazies("vehicleinfo")[0].table.records[0].key
    said = why("vehicleinfo", [one(key, "vehicle_seat_data_01", 5)])
    assert "a value the game's own records hold there, not 5" in said


def test_two_mods_with_the_same_seat_in_quotes_or_not():
    v, name = 17907108611164070259, "vehicle_seat_data_04"
    for a, b in ((v, str(v)), (str(v), v)):
        res = build("vehicleinfo", [one(16998, name, a)],
                    [one(16998, name, b)])
        assert not res.refused
        assert not [n for n in res.notes if "overrides" in n]
