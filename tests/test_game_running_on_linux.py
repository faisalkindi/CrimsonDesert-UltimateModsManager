"""The running game is noticed on Linux.

Linux keeps 15 characters of a process name, so under Proton the game is
``CrimsonDesert.e``. And psutil splits a command line that is a single path
with spaces, so ``...\\Crimson Desert\\bin64\\CrimsonDesert.exe`` arrives in two
parts. Either way CDUMM took the game for closed: Apply went on, Find Culprit
could not see it and ReShade presets could be switched while it ran.
"""
from __future__ import annotations

from types import SimpleNamespace

import psutil
import pytest

import cdumm.engine.game_monitor as gm
from cdumm.engine.reshade_preset import is_game_running
from cdumm.gui import fluent_window as fw

EXE = ("Z:\\home\\deck\\.local\\share\\Steam\\steamapps\\common\\"
       "Crimson Desert\\bin64\\CrimsonDesert.exe")
LINUX_EXE = ("/home/deck/.local/share/Steam/steamapps/common/"
             "Crimson Desert/bin64/CrimsonDesert.exe")


def _process(monkeypatch, name="wine64-preloader", cmdline=(), linux=True):
    monkeypatch.setattr(gm, "_IS_WINDOWS", False)
    monkeypatch.setattr(gm, "_IS_LINUX", linux)
    procs = [
        SimpleNamespace(info={"pid": 2, "name": "kworker", "cmdline": []}),
        SimpleNamespace(info={"pid": 3, "name": None, "cmdline": None}),
        SimpleNamespace(
            info={"pid": 7, "name": name, "cmdline": list(cmdline)}),
    ]
    monkeypatch.setattr(
        psutil, "process_iter", lambda attrs=None: iter(procs))


@pytest.fixture
def may_apply(monkeypatch):
    """What the check before Apply answers, and how often it warned."""
    shown = []
    monkeypatch.setattr(fw, "MessageBox", lambda *a: a)
    monkeypatch.setattr(fw.look, "warn", lambda box: SimpleNamespace(
        exec=lambda: shown.append(box)))
    return lambda: (
        fw.CdummWindow._check_game_running(SimpleNamespace()), len(shown))


@pytest.mark.parametrize("cmdline", [
    [EXE],
    [EXE, "PlatformServiceType=Steam"],
    EXE.split(" "),
    [*EXE.split(" "), "PlatformServiceType=Steam"],
])
def test_find_game_process_sees_a_path_with_a_space(monkeypatch, cmdline):
    _process(monkeypatch, cmdline=cmdline)
    assert gm.find_game_process() == 7


def test_the_short_name_stops_apply_and_reshade(monkeypatch, may_apply):
    _process(monkeypatch, "CrimsonDesert.e")
    assert may_apply() == (False, 1)
    assert is_game_running()


@pytest.mark.parametrize("name", ["CrimsonDesert.exe", "CrimsonDesert_Steam"])
def test_full_names_still_stop_apply(monkeypatch, may_apply, name):
    _process(monkeypatch, name, linux=False)
    assert may_apply() == (False, 1)


def test_the_short_name_means_nothing_elsewhere(monkeypatch, may_apply):
    _process(monkeypatch, "CrimsonDesert.e", linux=False)
    assert may_apply() == (True, 0)
    assert not is_game_running()


@pytest.mark.parametrize(("name", "cmdline"), [
    ("bash", ["bash", "/home/deck/Crimson Desert/run.sh"]),
    ("crashpad_handle", EXE.replace(
        "CrimsonDesert.exe", "crashpad_handler.exe").split(" ")),
    ("CrimsonDesertLa", ["Z:\\x\\CrimsonDesertLauncher.exe"]),
    ("steam.exe", ["c:\\windows\\system32\\steam.exe", EXE]),
    ("reaper", ["/home/deck/.local/share/Steam/ubuntu12_32/reaper",
                "SteamLaunch", "AppId=3321460", "--", LINUX_EXE]),
    ("python3", ["python3", "/x/Proton 9.0/proton", "waitforexitandrun",
                 LINUX_EXE]),
])
def test_other_programs_are_not_the_game(
        monkeypatch, may_apply, name, cmdline):
    _process(monkeypatch, name, cmdline)
    assert gm.find_game_process() is None
    assert may_apply() == (True, 0)
    assert not is_game_running()
