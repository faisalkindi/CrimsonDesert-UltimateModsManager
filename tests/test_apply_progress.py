"""A long Format 3 build says that it goes on (``engine.apply_progress``):
the window stops an Apply that sends no progress for three minutes."""
from __future__ import annotations

import pytest

from cdumm.engine import apply_progress as P
from cdumm.engine import runtime_apply as ra
from cdumm.gui.apply_watchdog import APPLY_STALL_THRESHOLD_S

from .test_format3_207_dlc_routing import _build, _set
from .test_runtime_dlc_mirror import (  # noqa: F401
    BASE_BODY,
    HORSE,
    _game,
    tables,
)


@pytest.fixture
def clock(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(P.time, "monotonic", lambda: now[0])
    return now


def test_a_stage_repeats_with_its_time_while_work_goes_on(clock):
    got = []
    P.stage("nobody listens")
    P.tick()
    with P.reporting(lambda pct, msg: got.append((pct, msg)), 55):
        P.tick()                # before the first stage: nothing to say
        P.stage("Building game table x")
        for _ in range(4):
            clock[0] += P.EVERY / 2
            P.tick()
        clock[0] += 1
        P.stage("Building game table y")
        P.tick()
    P.stage("nobody listens")
    assert got == [(55, "Building game table x..."),
                   (55, "Building game table x... 5 s"),
                   (55, "Building game table x... 10 s"),
                   (55, "Building game table y...")]
    assert APPLY_STALL_THRESHOLD_S / 10 > P.EVERY


def test_a_long_mod_name_leaves_room_for_the_seconds():
    assert P.short("Fat Stacks") == "Fat Stacks"
    name = P.short("Better Inventory UI and Stacks")
    assert name == "Better Inventory UI a\u2026" and len(name) == 22


def test_reading_the_saved_archive_index_ticks(tmp_path, monkeypatch):
    """Every Apply reads it anew, and on a full game that takes seconds."""
    from types import SimpleNamespace

    from cdumm.engine import json_patch_handler as J
    ticks = []
    monkeypatch.setattr(J, "tick", lambda: ticks.append(1))
    entries = [SimpleNamespace(
        path=f"a/{i}.dds", paz_file="0.paz", offset=0, comp_size=1,
        orig_size=1, flags=0, paz_index=0, _encrypted_override=None)
        for i in range(3)]
    J._save_pamt_index_cache(tmp_path / "x.cache", entries)
    assert J._load_pamt_index_cache(tmp_path / "x.cache")
    assert len(ticks) == 3


def test_an_error_ends_the_report():
    with pytest.raises(ValueError), P.reporting(lambda *_a: None, 1):
        raise ValueError
    assert P._now is None


def test_the_build_and_both_checks_tick(tmp_path, tables, clock,  # noqa: F811
                                        monkeypatch):
    """Every piece of work takes the machine a minute here: no gap between
    two messages comes near the three the window waits."""
    at = []
    monkeypatch.setattr(P.time, "monotonic",
                        lambda: clock.__setitem__(0, clock[0] + 60)
                        or clock[0])
    with P.reporting(lambda _p, msg: at.append((clock[0], msg)), 55):
        P.stage("Building game table vehicleinfo")
        res = _build(tables, _set(HORSE, "Horse", 5386))
        built = len(at)
        ops = ra.f3_206_ops([{"game_file": BASE_BODY,
                              "changes": res.changes}])
        planned = [ra.PlannedRuntimeEntry(BASE_BODY, "0008", BASE_BODY,
                                          res.new_body, ["mod1"])]
        game = _game(tmp_path, tables)
        assert ra.table_write_refusals(game, planned, None, ops) == []
        ra.add_dlc_mirrors(game, planned, (), ops)
    assert built > 2
    said = [m for _t, m in at]
    assert "Checking game table vehicleinfo..." in said
    assert "Checking game table vehicleinfo.dlc_01..." in said


def test_reading_a_mods_whole_table_is_a_stage_of_its_own():
    """It is turned into changes before any table is built, and a large one
    takes as long as a build."""
    from cdumm.engine import whole_tables as W
    got = []
    with P.reporting(lambda pct, msg: got.append((pct, msg)), 55):
        assert W.translate_all(
            [W.Shipped(1, "Whole Mod", 1, "iteminfo", b"body")],
            lambda _stem: None, None, progress=P.stage) == []
    assert got == [(55, "Reading the iteminfo table of Whole Mod...")]
