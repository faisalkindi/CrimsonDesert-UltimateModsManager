"""macOS loads CDUMM's runtime plugin through Steam's Launch Options, and
Mac Steam runs the line's first word as a program: the old line
(DYLD_INSERT_LIBRARIES=<packages>/cdumm/libCdummRuntime.dylib %command%)
fails with "OS Error 260", and so does a line naming a launch.sh that isn't
there. The line now runs <packages>/cdumm/launch.sh, which starts the game
with the plugin when it's there and without it when it isn't (proven on a
Mac, 2026-12-04). So "Remove runtime plugin" may delete the dylib but keeps
launch.sh while Steam's Launch Options name it, Settings hands out the line
only once launch.sh exists, and Settings, Launch Game and the CLI say so
when the line can't start the game (#458, PR #519).

Every Steam file here is a fake under tmp_path; nothing reads the real one.
"""
from __future__ import annotations

import os
import shlex
import subprocess
from pathlib import Path

import pytest

from cdumm.engine import runtime_apply as ra

from .test_runtime_apply import (
    _make_fake_macos_steam_game,
    _vdf_escape,
    _write_localconfig,
)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

APP_ID = "3321460"
STEAM_URI = ["open", f"steam://rungameid/{APP_ID}"]


@pytest.fixture(autouse=True)
def _home_in_tmp(tmp_path, monkeypatch):
    """macos_launch_options_state also reads
    ~/Library/Application Support/Steam/userdata; keep that under tmp_path
    so only this test's localconfig.vdf is ever read."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))


STEAM_RUNNING: list[bool | None] = [False]


@pytest.fixture(autouse=True)
def _steam_state(monkeypatch):
    """Whether Steam runs on the "Mac" (pgrep on a real one): closed unless
    a test says otherwise, so only Steam's saved settings decide. (Set
    without raising, so these tests also run against code from before the
    check, to show what they catch.)"""
    STEAM_RUNNING[0] = False
    monkeypatch.setattr(ra, "macos_steam_running", lambda: STEAM_RUNNING[0],
                        raising=False)


def _steam_mac_game(tmp_path: Path, *, launcher: bool = True
                    ) -> tuple[Path, Path, Path, Path]:
    """``(packages, userdata, dylib, launch_sh)`` for a fake macOS Steam
    install with the dylib in place and, unless ``launcher`` is False,
    launch.sh written as a macOS runtime Apply writes it."""
    packages, userdata = _make_fake_macos_steam_game(tmp_path)
    dylib = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME
    launch_sh = ra.macos_launcher_path(packages)
    assert dylib.is_file()
    if launcher:
        assert ra.install_macos_launcher(packages) == "installed"
    return packages, userdata, dylib, launch_sh


def _launch_options(userdata: Path, value: str | None, acct: str = "100") -> None:
    """Write Crimson Desert's Launch Options (``None``: none set)."""
    body = (f'"LaunchOptions" "{_vdf_escape(value)}"' if value is not None
            else '"LastPlayed" "1"')
    _write_localconfig(userdata, acct, f'                    "{APP_ID}" {{ {body} }}')


def _configure(packages: Path, userdata: Path, acct: str = "100") -> None:
    _launch_options(userdata, ra.macos_steam_launch_options(packages), acct)


def _old_line(packages: Path) -> str:
    """The line CDUMM handed out before launch.sh (Mac Steam can't run it)."""
    dylib = (ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).resolve()
    return f"DYLD_INSERT_LIBRARIES={shlex.quote(str(dylib))} %command%"


def _moved_install_line(tmp_path: Path) -> tuple[str, str]:
    """Launch Options running the launch.sh of an install folder that is
    gone (Steam's "Move install folder", or another game folder)."""
    old = tmp_path / "OldLibrary" / "steamapps" / "common" / "Crimson Desert"
    old_sh = (old / "packages" / "cdumm" / ra.MACOS_LAUNCHER_FILENAME).as_posix()
    return f'"{old_sh}" %command%', str(Path(old_sh))


def _bundle_dylib(tmp_path: Path, monkeypatch, bundled: bool = True) -> None:
    """Make this CDUMM build carry (or leave out) the macOS dylib, which
    decides whether the runtime plugin setting is offered."""
    src = tmp_path / "bundled" / ra.MACOS_PLUGIN_FILENAME
    if bundled:
        src.parent.mkdir(exist_ok=True)
        src.write_bytes(b"dylib")
    monkeypatch.setattr(
        ra, "_find_bundled_runtime_plugin",
        lambda *, macos=False: src if (macos and bundled) else None)


# ── remove_runtime_plugin ────────────────────────────────────────────


def test_remove_deletes_the_dylib_but_keeps_launch_sh_while_steam_runs_it(tmp_path):
    """Was: refused, dylib kept. launch.sh starts the game without the
    dylib now, so the dylib goes; launch.sh stays, with the reason."""
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    assert ra.macos_steam_launch_options_configured(packages) is True
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {
        "removed": [str(dylib)],
        "kept": [f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON}"],
    }
    assert not dylib.exists()
    assert launch_sh.is_file()
    reason = ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON
    assert "OS Error 260" in reason and "Remove again" in reason
    assert "safe to keep" in reason
    # Remove again with the line still there: launch.sh still kept.
    assert ra.remove_runtime_plugin(packages)["kept"] == rep["kept"]
    assert launch_sh.is_file()


def test_remove_keep_reason_names_the_steam_account_holding_the_line(tmp_path):
    """Steam keeps Launch Options per account: with two accounts, the kept
    reason says which one still runs launch.sh."""
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, None, acct="11111111")
    _configure(packages, userdata, acct="22222222")
    rep = ra.remove_runtime_plugin(packages)
    (kept,) = rep["kept"]
    assert kept.startswith(f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON}")
    assert "22222222" in kept
    assert str(userdata / "22222222" / "config" / "localconfig.vdf") in kept
    assert "11111111" not in kept
    assert "signed in to that Steam account" in kept
    assert launch_sh.is_file()


def test_remove_keeps_launch_sh_while_any_word_of_the_line_names_it(tmp_path):
    """A word before launch.sh stops Steam running it, but deleting the file
    the line names would still be wrong: kept."""
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, "FOO=1 " + ra.macos_steam_launch_options(packages))
    state = ra.macos_launch_options_state(packages)
    assert state.configured is False and state.referencing
    rep = ra.remove_runtime_plugin(packages)
    assert rep["kept"] == [f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON}"]
    assert launch_sh.is_file()


def test_active_runtime_state_is_still_refused_first(tmp_path):
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    ra.manifest_path(packages).write_text(
        "cdumm-runtime-manifest\tv=1\n", encoding="utf-8")
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.remove_runtime_plugin(packages)
    assert str(ei.value) == ra.REMOVE_PLUGIN_ACTIVE_MESSAGE
    assert dylib.is_file() and launch_sh.is_file()


def test_remove_when_steam_cant_be_read_keeps_launch_sh(tmp_path):
    packages, _userdata, dylib, launch_sh = _steam_mac_game(tmp_path)  # no localconfig.vdf
    assert ra.macos_steam_launch_options_configured(packages) is None
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {
        "removed": [str(dylib)],
        "kept": [f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_UNVERIFIED_REASON}"],
    }
    assert not dylib.exists()
    assert launch_sh.is_file()


def test_remove_on_a_non_steam_mac_install_removes_launch_sh(tmp_path):
    root = tmp_path / "Games" / "Crimson Desert"
    exe = root / "Crimson Desert.app" / "Contents" / "MacOS" / "CrimsonDesert"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "packages"
    dylib = packages / "cdumm" / ra.MACOS_PLUGIN_FILENAME
    dylib.parent.mkdir(parents=True)
    dylib.write_bytes(b"dylib")
    assert ra.install_macos_launcher(packages) == "installed"
    launch_sh = ra.macos_launcher_path(packages)
    log = launch_sh.with_name(ra.MACOS_LAUNCHER_LOG_NAME)
    log.write_text("launch\n", encoding="utf-8")
    assert ra.is_macos_game_dir(packages)
    assert ra.macos_steam_launch_options_configured(packages) is None
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {"removed": [str(dylib), str(launch_sh), str(log)], "kept": []}
    assert not (packages / "cdumm").exists()


def test_remove_when_no_line_names_it_and_steam_is_closed_removes_it(tmp_path):
    """Steam closed: its saved settings are what it runs, so launch.sh goes
    when no line names it, with nothing left to warn about."""
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    assert ra.macos_steam_launch_options_configured(packages) is False
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {"removed": [str(dylib), str(launch_sh)], "kept": []}
    assert not (packages / "cdumm").exists()


@pytest.mark.parametrize("running", [True, None])
def test_remove_keeps_launch_sh_while_steam_runs_or_might(tmp_path, running):
    """Was: removed whenever the saved settings didn't name it, with a note.
    Steam may only save a line pasted since it started when it closes, so
    the saved settings can't be trusted while it runs (or when that can't
    be told): Apply, paste, Revert, Remove, Launch would end in "OS Error
    260". The dylib still goes."""
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    STEAM_RUNNING[0] = running
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {
        "removed": [str(dylib)],
        "kept": [f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_STEAM_RUNNING_REASON}"],
    }
    assert launch_sh.is_file() and not dylib.exists()
    assert "quit Steam, then use Remove again" in ra.REMOVE_PLUGIN_LAUNCHER_STEAM_RUNNING_REASON
    STEAM_RUNNING[0] = False  # Steam quit: now it goes
    assert ra.remove_runtime_plugin(packages)["removed"] == [str(launch_sh)]


def test_remove_with_the_old_line_says_to_delete_it(tmp_path):
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, _old_line(packages))
    rep = ra.remove_runtime_plugin(packages)
    assert rep["removed"] == [str(dylib), str(launch_sh)]
    assert rep["note"] == ra.REMOVE_PLUGIN_OLD_LINE_NOTE
    assert "can't run" in ra.REMOVE_PLUGIN_OLD_LINE_NOTE


def test_remove_with_nothing_installed_and_no_line_has_no_note(tmp_path):
    packages, userdata, dylib, _launch_sh = _steam_mac_game(tmp_path, launcher=False)
    _launch_options(userdata, None)
    dylib.unlink()
    assert ra.remove_runtime_plugin(packages) == {"removed": [], "kept": []}


def test_revert_never_deletes_launch_sh(tmp_path):
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    ra.manifest_path(packages).write_text(
        "cdumm-runtime-manifest\tv=1\n", encoding="utf-8")
    (ra.files_dir(packages) / "ui").mkdir(parents=True)
    (ra.files_dir(packages) / "ui" / "a.xml").write_bytes(b"x")
    before = launch_sh.read_bytes()
    assert ra.revert_runtime_install(packages)["nothing"] is False
    assert not ra.has_runtime_state(packages)
    assert launch_sh.read_bytes() == before
    assert "launch.sh" in ra.plugin_left_installed_message(packages)


def test_remove_on_windows_never_reads_steam_launch_options(tmp_path, monkeypatch):
    game = tmp_path / "steamapps" / "common" / "Crimson Desert"
    bin64 = game / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "CrimsonDesert.exe").write_bytes(b"MZ")
    asi = bin64 / ra.PLUGIN_FILENAME
    asi.write_bytes(b"asi")

    def _boom(*a, **kw):
        raise AssertionError("Windows remove read Steam's Launch Options")

    monkeypatch.setattr(ra, "macos_steam_launch_options_configured", _boom)
    monkeypatch.setattr(ra, "macos_launch_options_state", _boom)
    assert ra.remove_runtime_plugin(game) == {"removed": [str(asi)], "kept": []}
    assert not asi.exists()


# ── macos_launch_options_missing_launcher / _old_line / _blocker ─────


@pytest.mark.parametrize(("launch", "launcher_present", "want"), [
    ("ours", False, True),     # the trap: Steam runs a launch.sh that isn't there
    ("ours", True, False),     # configured and written
    ("none", False, False),    # Steam doesn't run it
    ("no_vdf", False, False),  # can't verify: not reported as missing
])
def test_launcher_missing_helper(tmp_path, launch, launcher_present, want):
    packages, userdata, _dylib, launch_sh = _steam_mac_game(
        tmp_path, launcher=launcher_present)
    if launch == "ours":
        _configure(packages, userdata)
    elif launch == "none":
        _launch_options(userdata, None)
    assert (ra.macos_launch_options_missing_launcher(packages)
            == (str(launch_sh) if want else None))
    assert (ra.macos_launch_options_blocker(packages)
            == (ra.launch_options_launcher_missing_message(str(launch_sh))
                if want else None))


def test_a_missing_dylib_no_longer_stops_the_game(tmp_path):
    """Was the trap (dyld stopped the game): launch.sh now starts the game
    without the plugin, so nothing blocks."""
    packages, userdata, dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    assert ra.macos_launch_options_blocker(packages) is None


def test_launcher_missing_when_the_line_names_a_moved_install(tmp_path):
    """The line runs another folder's launch.sh (Steam moved the game, or
    the game folder changed): this install's launch.sh is there, but Steam
    can't run the one named. Remove takes this install's launch.sh: the
    line doesn't name it."""
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    line, old_sh = _moved_install_line(tmp_path)
    _launch_options(userdata, line)
    state = ra.macos_launch_options_state(packages)
    assert state.configured is False
    assert state.missing == (old_sh,)
    assert ra.macos_launch_options_missing_launcher(packages) == old_sh
    # The old folder's launch.sh is back: nothing missing.
    Path(old_sh).parent.mkdir(parents=True)
    Path(old_sh).write_text("#!/bin/sh\n", encoding="utf-8")
    assert ra.macos_launch_options_missing_launcher(packages) is None
    assert ra.remove_runtime_plugin(packages)["removed"] == [str(dylib), str(launch_sh)]


def test_launcher_missing_ignores_other_programs_in_the_line(tmp_path):
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    other = (tmp_path / "elsewhere" / "run.sh").as_posix()
    _launch_options(userdata, f'"{other}" %command%')
    other_launch_sh = (tmp_path / "elsewhere" / "launch.sh").as_posix()
    assert ra.macos_launch_options_state(packages).missing == ()
    _launch_options(userdata, f'"{other_launch_sh}" %command%')  # not in a cdumm folder
    assert ra.macos_launch_options_state(packages).missing == ()
    assert ra.macos_launch_options_missing_launcher(packages) is None


def test_launcher_missing_helper_reuses_a_state_already_read(tmp_path, monkeypatch):
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    launch_sh.unlink()
    state = ra.macos_launch_options_state(packages)

    def _boom(*a, **kw):
        raise AssertionError("re-read Steam's localconfig.vdf")

    monkeypatch.setattr(ra, "macos_launch_options_state", _boom)
    assert ra.macos_launch_options_missing_launcher(packages, state=state) == str(launch_sh)
    assert ra.macos_launch_options_blocker(packages, state=state) is not None


@pytest.mark.parametrize("which", ["this", "other"])
def test_old_line_is_recognised_for_any_install(tmp_path, which):
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    line = (_old_line(packages) if which == "this" else
            "DYLD_INSERT_LIBRARIES='/Users/x/packages/cdumm/libCdummRuntime.dylib' %command%")
    _launch_options(userdata, line)
    assert ra.macos_launch_options_old_line(packages) is True
    assert ra.macos_steam_launch_options_configured(packages) is False
    assert ra.macos_launch_options_blocker(packages) == ra.launch_options_old_line_message(
        ra.macos_launch_options_state(packages))
    # Another tool's library: not CDUMM's old line.
    _launch_options(userdata, "DYLD_INSERT_LIBRARIES=/x/libOther.dylib %command%")
    assert ra.macos_launch_options_old_line(packages) is False


@pytest.mark.parametrize("bundled", [True, False])
def test_messages_point_at_the_setting_only_when_offered(
        tmp_path, monkeypatch, bundled):
    _bundle_dylib(tmp_path, monkeypatch, bundled)
    msg = ra.launch_options_launcher_missing_message("/x/cdumm/launch.sh")
    assert "/x/cdumm/launch.sh" in msg
    assert "OS Error 260" in msg
    assert "Launch Options" in msg
    assert ("through the CDUMM runtime plugin" in msg) is bundled
    old = ra.launch_options_old_line_message()
    assert "can't run it" in old and "OS Error 260" in old
    assert ("Copy Launch Options" in old) is bundled


@pytest.mark.parametrize("problem", ["old", "moved"])
def test_another_accounts_line_warns_without_blocking(tmp_path, problem):
    """Was: a blocker (Launch Game's don't-launch dialog, the CLI's exit 1)
    though account 1 starts the game fine and may be the one signed in.
    Now a warning naming account 2 only."""
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata, acct="11111111")
    _launch_options(userdata, _old_line(packages) if problem == "old"
                    else _moved_install_line(tmp_path)[0], acct="22222222")
    state = ra.macos_launch_options_state(packages)
    assert state.configured is True  # account 1 works, account 2 can't start
    assert ra.macos_launch_options_blocker(packages, state=state) is None
    found = ra.macos_launch_options_problem(packages, state=state)
    assert found is not None and found.blocking is False
    assert found.kind == ("old" if problem == "old" else "missing")
    assert found.accounts == (userdata / "22222222" / "config" / "localconfig.vdf",)
    msg = ra.macos_launch_options_warning(packages, state=state)
    assert msg == found.message
    assert msg.startswith(ra.LAUNCH_OPTIONS_OTHER_ACCOUNT_PREFIX)
    assert "22222222" in msg and "11111111" not in msg
    # Account 1's launch.sh gone too: nobody can start the game, so it blocks.
    launch_sh.unlink()
    state = ra.macos_launch_options_state(packages)
    assert ra.macos_launch_options_warning(packages, state=state) is None
    msg = ra.macos_launch_options_blocker(packages, state=state)
    assert msg is not None and not msg.startswith(ra.LAUNCH_OPTIONS_OTHER_ACCOUNT_PREFIX)
    if problem == "moved":
        assert "11111111" in msg and "22222222" in msg  # both run a missing one


# ── which lines count ────────────────────────────────────────────────


@pytest.mark.parametrize(("shape", "old", "configured"), [
    ("env_wrapper", False, False),        # /usr/bin/env runs the game with it
    ("launch_sh_first", False, True),     # Steam runs launch.sh; the rest are its arguments
    ("dyld_first", True, False),          # Steam tries to run "DYLD_INSERT_LIBRARIES=..."
    ("two_assignments", True, False),
])
def test_old_line_only_when_its_assignments_come_first(tmp_path, shape, old, configured):
    """Was: a DYLD_INSERT_LIBRARIES=...libCdummRuntime.dylib word anywhere
    before %command% counted, so two lines that work were flagged."""
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    dylib = shlex.quote(str((ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).resolve()))
    sh = f'"{launch_sh.resolve().as_posix()}"'
    line = {
        "env_wrapper": f"/usr/bin/env DYLD_INSERT_LIBRARIES={dylib} %command%",
        "launch_sh_first": f"{sh} DYLD_INSERT_LIBRARIES={dylib} %command%",
        "dyld_first": f"DYLD_INSERT_LIBRARIES={dylib} {sh} %command%",
        "two_assignments": f"MTL_HUD_ENABLED=1 DYLD_INSERT_LIBRARIES={dylib} %command%",
    }[shape]
    _launch_options(userdata, line)
    state = ra.macos_launch_options_state(packages)
    assert bool(state.old) is old
    assert state.configured is configured
    assert (ra.macos_launch_options_blocker(packages, state=state) is not None) is old


def _spelled(launch_sh: Path, how: str) -> str:
    p = launch_sh.resolve().as_posix()
    return {
        "double_quoted": f'"{p}" %command%',
        "padded_with_args": f' \t"{p}"\t%command% -windowed',
        "single_quoted": f"'{p}' %command%",
        "backslash_escaped": p.replace(" ", "\\ ") + " %command%",
        "other_case": f'"{p[:-len("launch.sh")]}LAUNCH.SH" %command%',
    }[how]


@pytest.mark.parametrize(("how", "configured"), [
    ("double_quoted", True),
    ("padded_with_args", True),
    ("single_quoted", False),      # how Mac Steam reads these is unproven
    ("backslash_escaped", False),
    ("other_case", False),
])
def test_only_spellings_mac_steam_is_known_to_run_count_as_configured(
        tmp_path, how, configured):
    """Was: any spelling shlex reads (single quotes, backslash escapes)
    counted as configured, so no prompt said to paste the line. Each still
    names launch.sh, so Remove keeps it."""
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    cfg = userdata / "100" / "config" / "localconfig.vdf"
    _launch_options(userdata, _spelled(launch_sh, how))
    state = ra.macos_launch_options_state(packages)
    assert state.configured is configured
    assert state.referencing == (cfg,)
    rep = ra.remove_runtime_plugin(packages)
    assert rep["removed"] == [str(dylib)]
    assert rep["kept"] == [f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON}"]


def test_a_tilde_in_double_quotes_doesnt_count_as_configured(tmp_path, monkeypatch):
    """No shell expands ~ inside double quotes; whether Mac Steam does is
    unproven. Remove still keeps launch.sh for it."""
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    packages, userdata = _make_fake_macos_steam_game(home)
    ra.install_macos_launcher(packages)
    launch_sh = ra.macos_launcher_path(packages)
    rel = launch_sh.resolve().relative_to(home.resolve()).as_posix()
    _launch_options(userdata, f'"~/{rel}" %command%')
    state = ra.macos_launch_options_state(packages)
    assert state.configured is False and len(state.referencing) == 1
    assert ra.remove_runtime_plugin(packages)["kept"] == [
        f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON}"]


@pytest.mark.parametrize("shape", ["unbalanced_quote", "inside_a_word"])
def test_remove_keeps_launch_sh_for_lines_that_name_it_in_other_ways(tmp_path, shape):
    """Was: a line shlex can't split (an unbalanced quote in a game
    argument) or one holding the path inside a word (bash -c) named
    nothing, so Remove deleted launch.sh while Steam may still run it."""
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    p = launch_sh.resolve().as_posix()
    _launch_options(userdata, f'"{p}" %command% -name \'oops' if shape == "unbalanced_quote"
                    else f"/bin/bash -c '\"{p}\" \"$@\"' %command%")
    state = ra.macos_launch_options_state(packages)
    assert len(state.referencing) == 1
    rep = ra.remove_runtime_plugin(packages)
    assert rep["removed"] == [str(dylib)]
    assert rep["kept"] == [f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON}"]


def test_another_installs_launch_sh_doesnt_keep_this_one(tmp_path):
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    other = (tmp_path / "Other" / "packages" / "cdumm" / "launch.sh").as_posix()
    _launch_options(userdata, f'"{other}" %command%')
    assert ra.macos_launch_options_state(packages).referencing == ()
    assert ra.remove_runtime_plugin(packages)["removed"] == [str(dylib), str(launch_sh)]


def test_remove_keeps_launch_sh_when_an_accounts_settings_cant_be_read(
        tmp_path, monkeypatch):
    """Was: account 1 read with no line, account 2 unreadable, so
    "not configured" and launch.sh was removed, though account 2 may run
    it."""
    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, None, acct="1")
    _configure(packages, userdata, acct="2")
    bad = userdata / "2" / "config" / "localconfig.vdf"
    real = Path.read_text

    def _read_text(self, *a, **kw):
        if self == bad:
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **kw)

    monkeypatch.setattr(Path, "read_text", _read_text)
    state = ra.macos_launch_options_state(packages)
    assert state.configured is False and state.unreadable == (bad,)
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {
        "removed": [str(dylib)],
        "kept": [f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_UNVERIFIED_REASON}"],
    }
    assert "delete the file yourself" in ra.REMOVE_PLUGIN_LAUNCHER_UNVERIFIED_REASON


def test_remove_lists_a_launch_sh_folder_as_kept(tmp_path):
    """Was: a folder named launch.sh stayed without a word."""
    packages, userdata, dylib, _launch_sh = _steam_mac_game(tmp_path, launcher=False)
    _launch_options(userdata, None)
    folder = ra.macos_launcher_path(packages)
    folder.mkdir()
    rep = ra.remove_runtime_plugin(packages)
    assert rep == {"removed": [str(dylib)],
                   "kept": [f"{folder}: {ra.REMOVE_PLUGIN_LAUNCHER_FOLDER_REASON}"]}
    assert folder.is_dir()


def test_remove_treats_steams_game_outside_steamapps_as_a_steam_install(tmp_path):
    """Was: only "steamapps" in the path made it a Steam install, so a game
    reached through a symlink had launch.sh removed unchecked."""
    root = tmp_path / "Games" / "Crimson Desert"
    exe = root / "CrimsonDesert_Steam.app" / "Contents" / "MacOS" / "CrimsonDesert_Steam"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "packages"
    (packages / "cdumm").mkdir(parents=True)
    ra.install_macos_launcher(packages)
    launch_sh = ra.macos_launcher_path(packages)
    assert ra.is_macos_steam_game(packages)
    assert ra.remove_runtime_plugin(packages)["kept"] == [
        f"{launch_sh}: {ra.REMOVE_PLUGIN_LAUNCHER_UNVERIFIED_REASON}"]


# ── Settings > Game ──────────────────────────────────────────────────


def _settings_page(tmp_path, monkeypatch, packages):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert app is not None
    from cdumm.gui.pages import settings_page as sp_mod
    from cdumm.i18n import load as load_translations
    from cdumm.storage.database import Database

    load_translations("en")
    monkeypatch.setattr(sp_mod, "IS_MACOS", True)
    _bundle_dylib(tmp_path, monkeypatch)
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    page = sp_mod.SettingsPage()
    page.set_managers(db=db, game_dir=packages)
    return sp_mod, page, db


def _card_text(page) -> str:
    return page._macos_launch_opts_card.contentLabel.text()


def _record_infobars(monkeypatch, sp_mod) -> list[tuple[str, str, int]]:
    shown: list[tuple[str, str, int]] = []
    for kind in ("success", "warning"):
        monkeypatch.setattr(
            sp_mod.InfoBar, kind,
            lambda *a, _k=kind, **kw: shown.append(
                (_k, kw["content"], kw["duration"])))
    return shown


def test_settings_card_warns_when_steam_runs_a_missing_launch_sh(tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    launch_sh.unlink()
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        card = page._macos_launch_opts_card
        assert not card.isHidden()
        want = tr("settings.macos_steam_launch_options_launcher_missing")
        assert want != "settings.macos_steam_launch_options_launcher_missing"
        assert _card_text(page) == want
        assert "OS Error 260" in want
        assert "at least one mod enabled" in want
        assert not card.button.isEnabled()
        # Written again (Apply with the setting on): back to "configured".
        ra.install_macos_launcher(packages)
        page.refresh()
        assert _card_text(page) == tr("settings.macos_steam_launch_options_configured")
        assert card.button.isEnabled()
        page.close()
    finally:
        db.close()


def test_settings_card_stays_configured_without_the_dylib(tmp_path, monkeypatch):
    """Was "plugin missing, the game won't start": launch.sh starts it."""
    from cdumm.i18n import tr

    packages, userdata, dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        text = _card_text(page)
        assert text == tr("settings.macos_steam_launch_options_configured")
        assert "overlay" in text
        page.close()
    finally:
        db.close()


@pytest.mark.parametrize("launcher", [True, False])
def test_settings_card_says_the_old_line_doesnt_work(tmp_path, monkeypatch, launcher):
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path, launcher=launcher)
    _launch_options(userdata, _old_line(packages))
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        want = tr("settings.macos_steam_launch_options_old_line")
        assert want != "settings.macos_steam_launch_options_old_line"
        assert _card_text(page) == want
        assert "can't run" in want and "Replace it" in want
        # Copy offers the replacement once launch.sh is there.
        assert page._macos_launch_opts_card.button.isEnabled() is launcher
        page.close()
    finally:
        db.close()


def test_settings_card_warns_about_a_line_naming_a_moved_install(
        tmp_path, monkeypatch):
    """This install's launch.sh is there, so Copy stays on: the user needs
    this install's line to replace the stale one."""
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, _moved_install_line(tmp_path)[0])
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_launcher_missing")
        assert page._macos_launch_opts_card.button.isEnabled()
        page.close()
    finally:
        db.close()


@pytest.mark.parametrize("launch", ["none", "no_vdf"])
def test_settings_card_says_apply_first_before_launch_sh_is_written(
        tmp_path, monkeypatch, launch):
    """Copy is offered only once launch.sh exists: pasted before, the line
    names a file that isn't there and Steam can't start the game."""
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path, launcher=False)
    if launch == "none":
        _launch_options(userdata, None)
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        want = tr("settings.macos_steam_launch_options_install_first")
        assert want != "settings.macos_steam_launch_options_install_first"
        assert _card_text(page) == want
        assert "writes launch.sh" in want
        assert not page._macos_launch_opts_card.button.isEnabled()
        # Apply writes launch.sh: Copy is offered with the usual subtitle.
        ra.install_macos_launcher(packages)
        page.refresh()
        assert page._macos_launch_opts_card.button.isEnabled()
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_missing" if launch == "none"
            else "settings.macos_steam_launch_options_unverified")
        page.close()
    finally:
        db.close()


def test_settings_copy_refuses_before_launch_sh_then_copies_the_new_line(
        tmp_path, monkeypatch):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from cdumm.i18n import tr

    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path, launcher=False)
    _launch_options(userdata, None)
    sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    shown = _record_infobars(monkeypatch, sp_mod)
    try:
        QtWidgets.QApplication.clipboard().setText("untouched")
        page._on_copy_macos_launch_options()
        assert QtWidgets.QApplication.clipboard().text() == "untouched"
        assert shown == [("warning",
                          tr("settings.macos_steam_launch_options_install_first"), -1)]
        ra.install_macos_launcher(packages)
        shown.clear()
        page._on_copy_macos_launch_options()
        line = QtWidgets.QApplication.clipboard().text()
        assert line == f'"{launch_sh.resolve().as_posix()}" %command%'
        assert [k for k, _c, _d in shown] == ["success"]
        page.close()
    finally:
        db.close()


def test_settings_card_reads_steam_settings_once(tmp_path, monkeypatch):
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    calls: list[str] = []
    real = ra._extract_steam_app_launch_options
    monkeypatch.setattr(ra, "_extract_steam_app_launch_options",
                        lambda text, app_id: calls.append(app_id) or real(text, app_id))
    try:
        page._update_macos_launch_options_status()
        assert calls == [APP_ID]  # one localconfig.vdf, read once
        page.close()
    finally:
        db.close()


def test_settings_card_refreshes_when_the_page_is_shown(tmp_path, monkeypatch):
    """An Apply writes launch.sh while another page is up; the card must
    not keep saying it isn't there."""
    from cdumm.i18n import tr

    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    launch_sh.unlink()
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        page.show()
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_launcher_missing")
        page.hide()
        ra.install_macos_launcher(packages)  # Apply, elsewhere
        page.show()
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_configured")
        page.close()
    finally:
        db.close()


def test_settings_remove_keeps_launch_sh_and_says_why(tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    shown = _record_infobars(monkeypatch, sp_mod)
    try:
        # Steam runs launch.sh: the dylib goes, launch.sh stays, and the
        # card still says the line works (the game starts without mods).
        page._on_remove_runtime_plugin()
        assert not dylib.exists() and launch_sh.is_file()
        assert len(shown) == 1
        kind, content, _duration = shown[0]
        assert kind == "success"
        assert tr("settings.remove_runtime_plugin_done", count=1) in content
        assert ra.REMOVE_PLUGIN_LAUNCHER_IN_USE_REASON in content
        assert _card_text(page) == tr("settings.macos_steam_launch_options_configured")

        # The line deleted in Steam, but Steam still running: kept, saying
        # to quit Steam first.
        _launch_options(userdata, None)
        STEAM_RUNNING[0] = True
        shown.clear()
        page._on_remove_runtime_plugin()
        assert launch_sh.is_file()
        assert [k for k, _c, _d in shown] == ["success"]
        assert ra.REMOVE_PLUGIN_LAUNCHER_STEAM_RUNNING_REASON in shown[0][1]

        # Steam closed: launch.sh goes too, with nothing left to warn about.
        STEAM_RUNNING[0] = False
        shown.clear()
        page._on_remove_runtime_plugin()
        assert not launch_sh.exists()
        assert len(shown) == 1
        kind, content, _duration = shown[0]
        assert kind == "success"
        assert tr("settings.remove_runtime_plugin_done", count=1) in content
        assert _card_text(page) == tr(
            "settings.macos_steam_launch_options_install_first")
        assert not page._macos_launch_opts_card.button.isEnabled()
        page.close()
    finally:
        db.close()


# ── Launch Game ──────────────────────────────────────────────────────


def _launch_window(tmp_path, monkeypatch, packages, *, bundled: bool = True):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert app is not None
    from cdumm.gui import fluent_window as fw_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    monkeypatch.setattr(fw_mod, "IS_MACOS", True)
    monkeypatch.setattr(fw_mod.InfoBar, "success", lambda *a, **kw: None)
    warnings: list[tuple[str, str, int]] = []
    monkeypatch.setattr(
        fw_mod.InfoBar, "warning",
        lambda *a, **kw: warnings.append((kw["title"], kw["content"], kw["duration"])))
    _bundle_dylib(tmp_path, monkeypatch, bundled)
    dialogs: list[tuple[str, str, str, str]] = []
    answer = ["dont_launch"]

    class _Signal:
        def __init__(self) -> None:
            self.slots: list = []

        def connect(self, slot) -> None:
            self.slots.append(slot)

        def emit(self) -> None:
            for slot in self.slots:
                slot()

    class _Btn:
        def __init__(self) -> None:
            self.text = ""
            self.clicked = _Signal()

        def setText(self, t: str) -> None:
            self.text = t

    class _FakeBox:
        """Stands in for qfluentwidgets' MessageBox: "dont_launch" clicks
        yesButton (accepted), "launch_anyway" clicks cancelButton and
        "escape" rejects without a click (both return 0, like exec())."""

        def __init__(self, title, body, parent=None) -> None:
            self.title, self.body = title, body
            self.yesButton, self.cancelButton = _Btn(), _Btn()

        def exec(self) -> int:
            dialogs.append((self.title, self.body, self.yesButton.text,
                            self.cancelButton.text))
            if answer[0] == "dont_launch":
                self.yesButton.clicked.emit()
                return 1
            if answer[0] == "launch_anyway":
                self.cancelButton.clicked.emit()
            return 0

    monkeypatch.setattr(fw_mod, "MessageBox", _FakeBox)
    launched: list[list[str]] = []
    monkeypatch.setattr(subprocess, "Popen",
                        lambda args, *a, **kw: launched.append(list(args)))

    cls = fw_mod.CdummWindow

    class _Window:
        _game_dir = packages
        _prompt_macos_steam_launch_options = cls._prompt_macos_steam_launch_options
        _confirm_macos_steam_can_start = cls._confirm_macos_steam_can_start
        _confirm_macos_launch_without_launcher = cls._confirm_macos_launch_without_launcher
        _on_launch_game = cls._on_launch_game
        # InfoBar.warning calls: (title, content, duration).
        shown_warnings = warnings

        def _hide_for_game_launch(self) -> None:
            pass

    return _Window(), dialogs, answer, launched


def test_launch_game_warns_about_a_missing_launch_sh_and_only_launch_anyway_launches(
        tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    launch_sh.unlink()
    win, dialogs, answer, launched = _launch_window(tmp_path, monkeypatch, packages)

    answer[0] = "dont_launch"
    win._on_launch_game()
    assert launched == []
    assert len(dialogs) == 1
    title, body, yes, no = dialogs[0]
    assert title == tr("macos_runtime.cant_start_title")
    assert body == tr("macos_runtime.launcher_missing_launch_body", path=str(launch_sh))
    assert str(launch_sh) in body
    assert "OS Error 260" in body
    assert "at least one mod enabled" in body
    assert (yes, no) == (tr("macos_runtime.dont_launch"),
                         tr("macos_runtime.launch_anyway"))

    # Esc or closing the dialog: rejected without a click, so no launch.
    answer[0] = "escape"
    win._on_launch_game()
    assert launched == []

    answer[0] = "launch_anyway"  # e.g. the line was just deleted in Steam
    win._on_launch_game()
    assert launched == [STEAM_URI]


def test_launch_game_warns_about_the_old_line(tmp_path, monkeypatch):
    """With a runtime manifest active, Launch Anyway after the old-line
    warning goes straight to Steam: no second dialog."""
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, _old_line(packages))
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    win, dialogs, answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert launched == []
    assert dialogs[0][:2] == (tr("macos_runtime.cant_start_title"),
                              tr("macos_runtime.old_line_launch_body"))
    assert "can't run it" in dialogs[0][1]
    answer[0] = "launch_anyway"
    dialogs.clear()
    win._on_launch_game()
    assert len(dialogs) == 1
    assert launched == [STEAM_URI]


@pytest.mark.parametrize("problem", ["missing", "old"])
def test_launch_game_body_doesnt_point_at_a_hidden_setting(
        tmp_path, monkeypatch, problem):
    """A build without the dylib hides the runtime plugin setting: the
    dialog only says to delete the line."""
    from cdumm.i18n import tr

    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    if problem == "missing":
        _configure(packages, userdata)
        launch_sh.unlink()
    else:
        _launch_options(userdata, _old_line(packages))
    win, dialogs, _answer, launched = _launch_window(
        tmp_path, monkeypatch, packages, bundled=False)
    assert not ra.runtime_route_offered(is_macos=True)
    win._on_launch_game()
    assert launched == []
    body = dialogs[0][1]
    assert body == (
        tr("macos_runtime.launcher_missing_launch_body_no_route", path=str(launch_sh))
        if problem == "missing"
        else tr("macos_runtime.old_line_launch_body_no_route"))
    assert "through the CDUMM runtime plugin" not in body
    assert "Delete the line" in body


def test_launch_game_warns_about_a_line_naming_a_moved_install(tmp_path, monkeypatch):
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    line, old_sh = _moved_install_line(tmp_path)
    _launch_options(userdata, line)
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert launched == []
    assert old_sh in dialogs[0][1]


@pytest.mark.parametrize("dylib_present", [True, False])
def test_launch_game_goes_through_steam_when_the_line_is_set(
        tmp_path, monkeypatch, dylib_present):
    """Configured: no dialog, and the launch goes through Steam, never
    `open --env DYLD_INSERT_LIBRARIES=...` (the game crashes when started
    outside Steam while Steam runs). A missing dylib no longer warns."""
    packages, userdata, dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    if not dylib_present:
        dylib.unlink()
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [STEAM_URI]
    assert not any("--env" in args for args in launched)


def test_launch_game_offers_the_new_line_when_steam_lacks_it(tmp_path, monkeypatch):
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    line = ra.macos_steam_launch_options(packages)
    win, dialogs, answer, launched = _launch_window(tmp_path, monkeypatch, packages)

    answer[0] = "dont_launch"  # yesButton is "Copy Launch Options" here
    QtWidgets.QApplication.clipboard().setText("")
    win._on_launch_game()
    assert launched == []
    assert dialogs[0][0] == tr("macos_runtime.launch_options_title")
    assert dialogs[0][1] == tr("macos_runtime.launch_options_launch_body",
                               launch_options=line)
    assert "overlay" in dialogs[0][1]
    assert QtWidgets.QApplication.clipboard().text() == line

    answer[0] = "launch_anyway"
    win._on_launch_game()
    assert launched == [STEAM_URI]


def test_launch_game_never_uses_open_env_for_a_non_steam_app(tmp_path, monkeypatch):
    root = tmp_path / "Games" / "Crimson Desert.app"
    exe = root / "Contents" / "MacOS" / "CrimsonDesert"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "Contents" / "Resources" / "packages"
    (packages / "cdumm").mkdir(parents=True)
    (packages / "cdumm" / ra.MACOS_PLUGIN_FILENAME).write_bytes(b"dylib")
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [["open", str(root)]]


def test_launch_game_launches_when_the_check_cant_read(tmp_path, monkeypatch):
    """A read error in the check mustn't turn Launch Game into an error."""
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)

    def _denied(*a, **kw):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(ra, "macos_launch_options_state", _denied)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [STEAM_URI]


def _real_dialog_proceeds(tmp_path, monkeypatch, action: str) -> bool:
    """Run _confirm_macos_steam_can_start with qfluentwidgets' real
    MessageBox and answer it with ``action``: a key name, or "click" for
    the Launch Anyway button."""
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    from PySide6.QtCore import Qt, QTimer
    from PySide6.QtTest import QTest

    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert app is not None
    from cdumm.gui import fluent_window as fw_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    monkeypatch.setattr(fw_mod, "IS_MACOS", True)
    _bundle_dylib(tmp_path, monkeypatch)
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    launch_sh.unlink()

    win = QtWidgets.QWidget()
    win._game_dir = packages
    win.resize(900, 700)
    win.show()
    seen: list[str] = []
    tries = [0]

    def _dialog():
        boxes = [w for w in win.findChildren(QtWidgets.QDialog)
                 if type(w).__name__ == "MessageBox" and w.isVisible()]
        return boxes[0] if boxes else None

    def _answer():
        dlg = _dialog()
        if dlg is None:
            tries[0] += 1
            if tries[0] < 100:
                QTimer.singleShot(50, _answer)
            return
        seen.append(action)
        if action == "click":
            dlg.cancelButton.click()
        else:
            QTest.keyClick(dlg.focusWidget() or dlg, getattr(Qt.Key, action))

    def _watchdog():
        dlg = _dialog()
        if dlg is not None:
            seen.append("watchdog")
            dlg.done(77)

    QTimer.singleShot(100, _answer)
    QTimer.singleShot(8000, _watchdog)
    try:
        proceed = fw_mod.CdummWindow._confirm_macos_steam_can_start(win)
    finally:
        win.close()
    assert seen == [action], seen
    return proceed


@pytest.mark.parametrize(("action", "want"), [
    ("Key_Escape", False),  # Esc must not launch into the failure
    ("Key_Return", False),
    ("click", True),
])
def test_real_dialog_launches_only_on_launch_anyway(tmp_path, monkeypatch,
                                                    action, want):
    assert _real_dialog_proceeds(tmp_path, monkeypatch, action) is want


# ── cdumm launch-game (CLI) ──────────────────────────────────────────


def _cli_launch(tmp_path, monkeypatch, packages, *, force: bool = False):
    from cdumm import cli
    from cdumm.engine import launcher

    cdmods = tmp_path / "CDMods"
    cdmods.mkdir(exist_ok=True)
    if not (cdmods / "cdumm.db").exists():
        (cdmods / "cdumm.db").write_bytes(b"")
    monkeypatch.setattr(cli, "_enforce_mutation_guards", lambda **kw: None)
    monkeypatch.setattr(cli, "_resolve_game_dir", lambda override: packages)
    monkeypatch.setattr(cli, "get_cdmods_root", lambda cfg, gd: cdmods)
    monkeypatch.setattr(cli, "_run_apply_worker", lambda *a, **kw: [])
    launched: list[Path] = []
    monkeypatch.setattr(launcher, "launch_game", launched.append)
    args = type("A", (), {"game_dir": str(packages), "force": force})()
    with pytest.raises(SystemExit) as exc:
        cli.cmd_launch_game(args)
    return exc.value.code, launched


@pytest.mark.parametrize("problem", ["missing", "old"])
def test_cli_launch_game_refuses_when_steam_cant_start_the_game(
        tmp_path, monkeypatch, capsys, problem):
    _bundle_dylib(tmp_path, monkeypatch)
    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    if problem == "missing":
        _configure(packages, userdata)
        launch_sh.unlink()
        want = ra.launch_options_launcher_missing_message(str(launch_sh))
    else:
        _launch_options(userdata, _old_line(packages))
        want = ra.launch_options_old_line_message(ra.macos_launch_options_state(packages))
    code, launched = _cli_launch(tmp_path, monkeypatch, packages)
    assert code == 1
    assert launched == []
    err = capsys.readouterr().err
    assert want in err
    assert "--force" in err

    code, launched = _cli_launch(tmp_path, monkeypatch, packages, force=True)
    assert code == 0
    assert launched == [packages]


def test_cli_launch_game_launches_when_the_line_is_set(tmp_path, monkeypatch, capsys):
    packages, userdata, dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    dylib.unlink()  # launch.sh starts the game without it
    code, launched = _cli_launch(tmp_path, monkeypatch, packages)
    assert code == 0
    assert launched == [packages]
    assert "Launch Options" not in capsys.readouterr().err


def test_cli_launch_game_prints_the_line_when_steam_lacks_it(tmp_path, monkeypatch, capsys):
    """Steam may only save a pasted line when it closes, so this doesn't
    block: it prints the line and launches."""
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, None)
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    code, launched = _cli_launch(tmp_path, monkeypatch, packages)
    assert code == 0
    assert launched == [packages]
    err = capsys.readouterr().err
    assert ra.macos_steam_launch_options(packages) in err
    assert "launch.sh" in err


def test_windows_never_reads_steam_launch_options(tmp_path, monkeypatch):
    """The new helpers and cdumm launch-game stay out of Steam's settings
    on a Windows game (the CLI part held before this change too)."""
    game = tmp_path / "steamapps" / "common" / "Crimson Desert"
    (game / "bin64").mkdir(parents=True)
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ")

    def _boom(*a, **kw):
        raise AssertionError("Windows read Steam's Launch Options")

    monkeypatch.setattr(ra, "macos_launch_options_state", _boom)
    assert ra.macos_launch_options_missing_launcher(game) is None
    assert ra.macos_launch_options_old_line(game) is False
    assert ra.macos_launch_options_blocker(game) is None
    code, launched = _cli_launch(tmp_path, monkeypatch, game)
    assert code == 0
    assert launched == [game]


# ── review follow-ups: Launch Game, Settings, CLI ────────────────────


def test_launch_game_warns_about_another_accounts_line_and_launches(
        tmp_path, monkeypatch):
    """Was: "Steam Can't Start the Game" before every launch, naming no
    account, though the account signed in may start the game fine."""
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata, acct="11111111")
    _launch_options(userdata, _old_line(packages), acct="22222222")
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [STEAM_URI]
    (title, content, duration), = win.shown_warnings
    assert title == tr("macos_runtime.other_account_title")
    assert content.startswith(tr("macos_runtime.old_line_launch_body"))
    assert "22222222" in content and "11111111" not in content
    assert duration == -1


def test_launch_game_dialog_names_the_account_when_there_are_several(
        tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _launch_options(userdata, None, acct="11111111")
    _launch_options(userdata, _old_line(packages), acct="22222222")
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert launched == []
    (title, body, _yes, _no), = dialogs
    assert title == tr("macos_runtime.cant_start_title")
    cfg = userdata / "22222222" / "config" / "localconfig.vdf"
    assert body == (tr("macos_runtime.old_line_launch_body") + "\n\n"
                    + tr("macos_runtime.accounts_note", where=f"22222222 ({cfg})"))


def test_launch_game_says_when_a_manifest_has_no_launch_sh(tmp_path, monkeypatch):
    """Was: silent. A runtime manifest from a CDUMM that didn't write
    launch.sh (and no Steam line) meant the game started without mods."""
    from cdumm.i18n import tr

    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path, launcher=False)
    _launch_options(userdata, None)
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    win, dialogs, answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert launched == []
    (title, body, yes, no), = dialogs
    assert title == tr("macos_runtime.launch_options_title")
    assert body == tr("macos_runtime.launcher_not_written_launch_body",
                      path=str(ra.runtime_dir(packages)))
    assert "without mods" in body and "Apply once" in body
    assert (yes, no) == (tr("macos_runtime.dont_launch"), tr("macos_runtime.launch_anyway"))
    answer[0] = "escape"
    win._on_launch_game()
    assert launched == []
    answer[0] = "launch_anyway"
    win._on_launch_game()
    assert launched == [STEAM_URI]


def test_launch_game_doesnt_repeat_itself_when_steam_runs_the_missing_launch_sh(
        tmp_path, monkeypatch):
    from cdumm.i18n import tr

    packages, userdata, _dylib, launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata)
    launch_sh.unlink()
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    win, dialogs, answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    answer[0] = "launch_anyway"
    win._on_launch_game()
    assert [d[0] for d in dialogs] == [tr("macos_runtime.cant_start_title")]
    assert launched == [STEAM_URI]


def test_launch_game_starts_steams_bundled_game_through_steam(tmp_path, monkeypatch):
    """Was: a CrimsonDesert_Steam.app whose path doesn't name steamapps was
    opened with `open <app>`, outside Steam (the game aborts or crashes)."""
    root = tmp_path / "Games" / "CrimsonDesert_Steam.app"
    exe = root / "Contents" / "MacOS" / "CrimsonDesert_Steam"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "Contents" / "Resources" / "packages"
    packages.mkdir(parents=True)
    win, dialogs, _answer, launched = _launch_window(tmp_path, monkeypatch, packages)
    win._on_launch_game()
    assert dialogs == []
    assert launched == [STEAM_URI]


def test_settings_tooltip_shows_the_line_only_once_launch_sh_is_there(
        tmp_path, monkeypatch):
    """Was: the tooltip showed the line while Copy was off, so it could be
    typed into Steam before launch.sh existed (then Steam can't start the
    game)."""
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path, launcher=False)
    _launch_options(userdata, None)
    _sp_mod, page, db = _settings_page(tmp_path, monkeypatch, packages)
    try:
        card = page._macos_launch_opts_card
        assert card.toolTip() == ""
        assert not card.button.isEnabled()
        ra.install_macos_launcher(packages)
        page.refresh()
        assert card.toolTip() == ra.macos_steam_launch_options(packages)
        assert card.button.isEnabled()
        page.close()
    finally:
        db.close()


@pytest.mark.parametrize("key", ["missing", "unverified"])
def test_settings_card_says_to_replace_everything_in_the_box(key):
    """Steam runs the line's first word, so a line pasted after other
    options doesn't run launch.sh: the cards say to replace them."""
    import json

    for lang, words in (("en", ("Copy Launch Options", "replace everything")),
                        ("de", ("Startoptionen kopieren", "ersetze damit alles"))):
        text = json.loads((Path(ra.__file__).parents[1] / "translations"
                           / f"{lang}.json").read_text(encoding="utf-8"))[
            f"settings.macos_steam_launch_options_{key}"]
        assert all(w in text for w in words), (lang, text)


def test_cli_launch_game_warns_about_another_accounts_line_and_launches(
        tmp_path, monkeypatch, capsys):
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path)
    _configure(packages, userdata, acct="11111111")
    _launch_options(userdata, _old_line(packages), acct="22222222")
    code, launched = _cli_launch(tmp_path, monkeypatch, packages)
    assert code == 0
    assert launched == [packages]
    err = capsys.readouterr().err
    assert ra.LAUNCH_OPTIONS_OTHER_ACCOUNT_PREFIX in err and "22222222" in err


def test_cli_launch_game_says_when_a_manifest_has_no_launch_sh(tmp_path, monkeypatch, capsys):
    packages, userdata, _dylib, _launch_sh = _steam_mac_game(tmp_path, launcher=False)
    _launch_options(userdata, None)
    ra.manifest_path(packages).write_text("cdumm-runtime-manifest\tv=1\n",
                                          encoding="utf-8")
    code, launched = _cli_launch(tmp_path, monkeypatch, packages)
    assert code == 0
    assert launched == [packages]
    err = capsys.readouterr().err
    assert "launch.sh" in err and "without mods" in err and "Apply once" in err
