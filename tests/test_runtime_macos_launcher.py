"""CDUMM's macOS launcher: ``<packages>/cdumm/launch.sh`` (#458, PR #519).

Proven on a Mac (Steam on macOS 26.7.3, game 2.06.1, 2026-12-04):

* Steam Launch Options ``DYLD_INSERT_LIBRARIES='<dylib>' %command%`` fail
  with "OS Error 260": Mac Steam runs the first word as a program.
* ``"<packages>/cdumm/launch.sh" %command%`` runs the script, and Steam
  passes it one argument, ``$``, not the game's path.
* A script that finds the game from its own folder, exports
  ``DYLD_INSERT_LIBRARIES`` and execs the game started it from Steam with
  the plugin loaded and a mod showing in game.
* Starting the game outside Steam while Steam runs crashes it at startup,
  plugin or not, so CDUMM launches through ``steam://rungameid`` only.

These tests run on Windows: every game and Steam file is a fake under
tmp_path. The script itself runs under ``sh`` when one is on the host.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from cdumm.engine import runtime_apply as ra

from .test_runtime_apply import (
    _make_fake_arm64_macho,
    _make_fake_macos_steam_game,
    _vdf_escape,
    _write_localconfig,
)

REPO = Path(__file__).resolve().parents[1]
APP_ID = "3321460"

# The lines of the script proven on the Mac.
PROVEN_HERE = 'HERE="$(cd "$(dirname "$0")" && pwd)"'
PROVEN_GAME = ('GAME="$(cd "$HERE/../.." && pwd)/CrimsonDesert_Steam.app/'
               'Contents/MacOS/CrimsonDesert_Steam"')


@pytest.fixture(autouse=True)
def _home_in_tmp(tmp_path, monkeypatch):
    """Steam's per-user settings live under ~/Library; keep them in tmp_path."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", staticmethod(lambda: home))


# ── the script text ──────────────────────────────────────────────────


def test_script_keeps_the_proven_lines_and_adds_the_plugin_check():
    text = ra.macos_launcher_script()
    lines = text.split("\n")
    assert "\r" not in text
    assert text.endswith('exec "$GAME"\n')
    assert lines[0] == "#!/bin/sh"
    assert PROVEN_HERE in lines
    assert PROVEN_GAME in lines
    # DYLD_INSERT_LIBRARIES goes on only when the dylib is there.
    plugin_line = 'PLUGIN="$HERE/libCdummRuntime.dylib"'
    assert plugin_line in lines
    i_if = lines.index('if [ -f "$PLUGIN" ]; then')
    i_export = lines.index('    export DYLD_INSERT_LIBRARIES="$PLUGIN"')
    i_else = lines.index("else", i_if)
    assert i_if < i_export < i_else
    assert sum("DYLD_INSERT_LIBRARIES" in ln for ln in lines
               if not ln.startswith("#")) == 1
    # The game starts with no arguments: Steam passes "$", not its path.
    assert "$@" not in text and "$*" not in text
    assert [ln for ln in lines if ln.startswith("exec")] == ['exec "$GAME"']
    # Not executable: logged, and the script stops with a failure.
    i_x = lines.index('if [ ! -x "$GAME" ]; then')
    assert lines[i_x + 2] == "    exit 1"
    assert '>> "$LOG"' in lines[i_x + 1]


def test_script_log_holds_no_environment_but_steamappid():
    text = ra.macos_launcher_script()
    code = [ln for ln in text.split("\n") if not ln.lstrip().startswith("#")]
    env_refs = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", "\n".join(code)))
    assert env_refs == {"HERE", "GAME", "PLUGIN", "LOG", "NOTE", "SteamAppId"}
    assert 'LOG="$HERE/launch.log"' in code
    assert "$#" in text  # the argument count
    assert '-size +64k' in text  # capped


def test_script_header_says_who_wrote_it_and_that_it_is_safe_to_keep():
    header = []
    for ln in ra.macos_launcher_script().split("\n")[1:]:
        if not ln.startswith("#"):
            break
        header.append(ln)
    head = " ".join(header)
    assert "Written by CDUMM" in head
    assert "safe to keep" in head
    assert "only starts the" in head
    assert "OS Error 260" in head


def test_script_finds_the_game_for_a_bundled_layout():
    text = ra.macos_launcher_script("../../../MacOS/CrimsonDesert_Steam")
    assert 'GAME="$(cd "$HERE/../../.." && pwd)/MacOS/CrimsonDesert_Steam"' in text


@pytest.mark.parametrize("bad", [
    "CrimsonDesert_Steam",                       # no ..
    "../..",                                     # no binary
    "../../a//b",                                # empty part
    "../../a/../b",                              # .. after the start
    '../../Crimson"Desert.app/Contents/MacOS/x',
    "../../$HOME/x", "../../`id`/x", "../../a\\b/x", "../../a\nb/x",
])
def test_script_refuses_a_game_path_the_shell_would_read(bad):
    with pytest.raises(ValueError):
        ra.macos_launcher_script(bad)


# ── the script under sh ──────────────────────────────────────────────


def _sh() -> str | None:
    """A POSIX sh to run launch.sh with (Git for Windows' on Windows)."""
    sh = shutil.which("sh")
    if sh is None:
        git = shutil.which("git")
        if git:
            for cand in (Path(git).parents[1] / "usr" / "bin" / "sh.exe",
                         Path(git).parents[1] / "bin" / "sh.exe"):
                if cand.is_file():
                    sh = str(cand)
                    break
    if sh is None or "system32" in sh.lower() or "windowsapps" in sh.lower():
        return None
    return sh


def _fake_game_layout(tmp_path: Path, *, runnable: bool = True) -> tuple[Path, Path]:
    """Steam's layout with a game that records how it was started."""
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    game = ra.find_macos_game_binary(packages)
    assert game is not None
    if runnable:
        game.write_text(
            "#!/bin/sh\n"
            'printf "%s\\n" "$#" "${DYLD_INSERT_LIBRARIES-unset}" '
            '> "$(dirname "$0")/ran.txt"\n',
            encoding="utf-8", newline="\n")
        os.chmod(game, 0o755)
    assert ra.install_macos_launcher(packages) == "installed"
    return packages, game


def _run_launch_sh(sh: str, launch_sh: Path, tmp_path: Path) -> subprocess.CompletedProcess:
    env = {k: v for k, v in os.environ.items() if k != "DYLD_INSERT_LIBRARIES"}
    shdir = Path(sh).parent
    extra = [str(shdir)]
    if shdir.name.lower() == "bin" and (shdir.parent / "usr" / "bin").is_dir():
        extra.append(str(shdir.parent / "usr" / "bin"))
    env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "")])
    env["SteamAppId"] = APP_ID
    env["CDUMM_TEST_SECRET"] = "hunter2-not-logged"
    # Steam runs the script with one argument, "$".
    return subprocess.run([sh, launch_sh.as_posix(), "$"], env=env,
                          capture_output=True, text=True, timeout=60,
                          cwd=str(tmp_path), check=False)


@pytest.mark.parametrize("plugin", [True, False])
def test_launch_sh_starts_the_game_with_the_plugin_only_when_it_is_there(
        tmp_path, plugin):
    sh = _sh()
    if sh is None:
        pytest.skip("no POSIX sh on this host")
    packages, game = _fake_game_layout(tmp_path)
    dylib = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME
    if not plugin:
        dylib.unlink()
    launch_sh = ra.macos_launcher_path(packages)
    res = _run_launch_sh(sh, launch_sh, tmp_path)
    assert res.returncode == 0, res.stderr
    argc, dyld = (game.parent / "ran.txt").read_text(encoding="utf-8").split("\n")[:2]
    assert argc == "0"  # no "$", no game path: no arguments at all
    if plugin:
        assert dyld.endswith("/packages/cdumm/libCdummRuntime.dylib")
    else:
        assert dyld == "unset"
    log = launch_sh.with_name("launch.log").read_text(encoding="utf-8")
    assert log.count("\n") == 1
    assert "launch: 1 arg(s), SteamAppId=3321460" in log
    assert ("starting with the plugin" in log) is plugin
    assert ("starting without the plugin" in log) is not plugin
    assert "hunter2" not in log


def test_launch_sh_logs_and_fails_when_the_game_isnt_executable(tmp_path):
    sh = _sh()
    if sh is None:
        pytest.skip("no POSIX sh on this host")
    packages, _game = _fake_game_layout(tmp_path, runnable=False)
    launch_sh = ra.macos_launcher_path(packages)
    res = _run_launch_sh(sh, launch_sh, tmp_path)
    assert res.returncode == 1
    log = launch_sh.with_name("launch.log").read_text(encoding="utf-8")
    assert "not started: no executable game at" in log
    assert log.rstrip().endswith("/CrimsonDesert_Steam.app/Contents/MacOS/CrimsonDesert_Steam")


def test_launch_sh_starts_the_log_over_past_64_kib(tmp_path):
    sh = _sh()
    if sh is None:
        pytest.skip("no POSIX sh on this host")
    packages, _game = _fake_game_layout(tmp_path)
    launch_sh = ra.macos_launcher_path(packages)
    log = launch_sh.with_name("launch.log")
    log.write_bytes(b"x" * 70_000)
    assert _run_launch_sh(sh, launch_sh, tmp_path).returncode == 0
    after = log.read_bytes()
    assert len(after) < 1000 and b"launch: 1 arg(s)" in after
    # Under the cap: appended.
    assert _run_launch_sh(sh, launch_sh, tmp_path).returncode == 0
    assert log.read_bytes().count(b"\n") == 2


# ── writing it ───────────────────────────────────────────────────────


def test_install_writes_the_proven_script_for_steams_layout(tmp_path):
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    assert ra.macos_launcher_game_rel(packages) == ra.MACOS_STEAM_GAME_REL
    assert ra.install_macos_launcher(packages) == "installed"
    launch_sh = packages / "cdumm" / "launch.sh"
    data = launch_sh.read_bytes()
    assert data == ra.macos_launcher_script().encode()
    assert b"\r" not in data
    assert PROVEN_GAME.encode() in data
    if os.name != "nt":
        assert (launch_sh.stat().st_mode & 0o777) == 0o755
    assert not launch_sh.with_name("launch.sh.tmp").exists()
    assert ra.install_macos_launcher(packages) == "present"


def test_install_rewrites_a_stale_copy(tmp_path):
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    launch_sh = ra.macos_launcher_path(packages)
    launch_sh.write_text(
        "#!/bin/sh\nexport DYLD_INSERT_LIBRARIES=x\nexec \"$@\"\r\n",
        encoding="utf-8")
    assert ra.install_macos_launcher(packages) == "updated"
    assert launch_sh.read_bytes() == ra.macos_launcher_script().encode()
    if os.name != "nt":
        os.chmod(launch_sh, 0o644)
        assert ra.install_macos_launcher(packages) == "updated"
        assert (launch_sh.stat().st_mode & 0o777) == 0o755


def _symlink_or_skip(link: Path, target: Path, *, is_dir: bool = False) -> None:
    try:
        link.symlink_to(target, target_is_directory=is_dir)
    except (OSError, NotImplementedError) as e:
        pytest.skip(f"can't make symlinks here: {e}")


def _symlinked_launch_sh(packages: Path, tmp_path: Path, how: str,
                         monkeypatch) -> Path:
    """launch.sh as a symlink to a file outside the game: a real one, or
    ("simulated", for hosts that can't make symlinks) a plain file that
    reports itself as one. Returns the file whose bytes must not change."""
    launch_sh = ra.macos_launcher_path(packages)
    if how == "real":
        outside = tmp_path / "outside.sh"
        outside.write_text("keep me\n", encoding="utf-8")
        _symlink_or_skip(launch_sh, outside)
        return outside
    launch_sh.write_text("keep me\n", encoding="utf-8")
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink",
                        lambda self: self == launch_sh or real(self))
    return launch_sh


@pytest.mark.parametrize("how", ["real", "simulated"])
def test_install_refuses_to_write_through_a_symlinked_launch_sh(
        tmp_path, monkeypatch, how):
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    kept = _symlinked_launch_sh(packages, tmp_path, how, monkeypatch)
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.install_macos_launcher(packages)
    assert "symlink" in str(ei.value)
    assert kept.read_text(encoding="utf-8") == "keep me\n"
    assert ra.macos_launcher_path(packages).is_symlink()


def test_install_refuses_a_symlinked_runtime_folder(tmp_path, monkeypatch):
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    rdir = ra.runtime_dir(packages)
    real = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink",
                        lambda self: self == rdir or real(self))
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.install_macos_launcher(packages)
    assert str(rdir) in str(ei.value) and "symlink" in str(ei.value)
    assert not ra.macos_launcher_path(packages).exists()


def _mac_apply_game(tmp_path: Path) -> tuple[Path, Path]:
    """A macOS Steam install Apply can stage into, and a bundled dylib."""
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    game = ra.find_macos_game_binary(packages)
    game.write_bytes(_make_fake_arm64_macho(bytes(range(16))))
    (packages / "meta").mkdir()
    (packages / "meta" / "0.paver").write_bytes(b"\x02\x00\x06\x00")
    dylib_src = tmp_path / "bundled" / ra.MACOS_PLUGIN_FILENAME
    dylib_src.parent.mkdir()
    dylib_src.write_bytes(b"dylib v2")
    return packages, dylib_src


def _entry() -> ra.PlannedRuntimeEntry:
    return ra.PlannedRuntimeEntry(game_path="ui/config.xml", pamt_dir="0008",
                                  entry_path="ui/config.xml", body=b"<m/>",
                                  mods=["m"])


def test_apply_writes_launch_sh_and_rewrites_a_stale_one(tmp_path):
    packages, dylib_src = _mac_apply_game(tmp_path)
    launch_sh = ra.macos_launcher_path(packages)
    res = ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert res["macos_launcher"] == "installed"
    assert res["macos_launch_options"] == f'"{launch_sh.resolve().as_posix()}" %command%'
    assert launch_sh.read_bytes() == ra.macos_launcher_script().encode()
    assert ra.post_apply_issues(packages) == []

    launch_sh.write_text("#!/bin/sh\n# an older CDUMM's copy\n", encoding="utf-8")
    res = ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert res["macos_launcher"] == "updated"
    assert launch_sh.read_bytes() == ra.macos_launcher_script().encode()
    res = ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert res["macos_launcher"] == "present"


def test_apply_with_no_entries_refreshes_launch_sh_but_never_creates_it(tmp_path):
    packages, dylib_src = _mac_apply_game(tmp_path)
    launch_sh = ra.macos_launcher_path(packages)
    res = ra.apply_runtime_entries(packages, [], plugin_src=dylib_src)
    assert "macos_launcher" not in res
    assert not launch_sh.exists()
    launch_sh.write_text("#!/bin/sh\n# stale\n", encoding="utf-8")
    ra.apply_runtime_entries(packages, [], plugin_src=dylib_src)
    assert launch_sh.read_bytes() == ra.macos_launcher_script().encode()


@pytest.mark.parametrize("how", ["real", "simulated"])
def test_apply_refuses_before_writing_anything_when_launch_sh_is_a_symlink(
        tmp_path, monkeypatch, how):
    packages, dylib_src = _mac_apply_game(tmp_path)
    (ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).unlink()
    kept = _symlinked_launch_sh(packages, tmp_path, how, monkeypatch)
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert "symlink" in str(ei.value)
    assert kept.read_text(encoding="utf-8") == "keep me\n"
    assert not (ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).exists()
    assert not ra.has_runtime_state(packages)


def test_apply_refuses_before_writing_anything_for_a_path_steam_cant_name(
        tmp_path, monkeypatch):
    packages, dylib_src = _mac_apply_game(tmp_path)
    (ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).unlink()
    monkeypatch.setattr(ra, "macos_steam_launch_options",
                        lambda gd: (_ for _ in ()).throw(ra.RuntimeApplyRefused("no")))
    with pytest.raises(ra.RuntimeApplyRefused):
        ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert not (ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).exists()
    assert not ra.macos_launcher_path(packages).exists()
    assert not ra.has_runtime_state(packages)


def test_post_apply_flags_a_missing_launch_sh(tmp_path):
    packages, dylib_src = _mac_apply_game(tmp_path)
    ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    ra.macos_launcher_path(packages).unlink()
    issues = ra.post_apply_issues(packages)
    assert len(issues) == 1 and "launch.sh is missing" in issues[0][1]


def test_windows_apply_writes_no_launch_sh(tmp_path, monkeypatch):
    game = tmp_path / "Crimson Desert"
    (game / "bin64").mkdir(parents=True)
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"MZ")

    def _boom(*a, **kw):
        raise AssertionError("Windows wrote launch.sh")

    monkeypatch.setattr(ra, "install_macos_launcher", _boom)
    monkeypatch.setattr(ra, "macos_steam_launch_options", _boom)
    assert ra.runtime_dir(game) == game / "bin64" / "cdumm"
    res = ra.apply_runtime_entries(game, [])
    assert res == {"written": 0, "dds": 0, "pathc": False,
                   "reverted_previous": False}


# ── the Launch Options line ──────────────────────────────────────────


def test_launch_options_line_quotes_a_path_with_spaces(tmp_path):
    packages, _userdata = _make_fake_macos_steam_game(tmp_path, "Crimson Desert")
    line = ra.macos_steam_launch_options(packages)
    path = ra.macos_launcher_path(packages).resolve().as_posix()
    assert " " in path
    assert line == f'"{path}" %command%'
    assert "DYLD_INSERT_LIBRARIES" not in line


@pytest.mark.parametrize(("folder", "ok"), [
    ("Application Support", True),
    ("Finlay's Games", True),
    ('My "Games"', False),   # would end the quoted word
    ("My\\Games", False),    # an escape, or not: unproven on Mac Steam
    ("My $HOME", False),
    ("My `id`", False),
    ("My\nGames", False),
])
def test_launch_options_line_refuses_characters_steam_may_not_carry(folder, ok):
    """macOS paths can hold a double quote or a backslash; Windows ones
    can't, so the line builder is fed the macOS path text directly."""
    path = f"/Users/me/{folder}/Steam/steamapps/common/Crimson Desert/packages/cdumm/launch.sh"
    if ok:
        assert ra._launch_options_line(path) == f'"{path}" %command%'
    else:
        with pytest.raises(ra.RuntimeApplyRefused) as ei:
            ra._launch_options_line(path)
        assert "nothing was changed" in str(ei.value)


def test_launch_options_line_refuses_a_real_folder_with_a_dollar(tmp_path):
    root = tmp_path / "Games $x"
    packages, _userdata = _make_fake_macos_steam_game(root)
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.macos_steam_launch_options(packages)
    assert "Games $x" in str(ei.value)


def test_launch_options_line_names_a_symlinked_launch_sh_not_its_target(tmp_path):
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    outside = tmp_path / "elsewhere.sh"
    outside.write_text("#!/bin/sh\n", encoding="utf-8")
    _symlink_or_skip(ra.macos_launcher_path(packages), outside)
    line = ra.macos_steam_launch_options(packages)
    assert line.endswith('/packages/cdumm/launch.sh" %command%')


# ── detection in Steam's localconfig.vdf ─────────────────────────────


def _set_line(userdata: Path, acct: str, value: str | None) -> Path:
    body = (f'"LaunchOptions" "{_vdf_escape(value)}"' if value is not None
            else '"LastPlayed" "1"')
    return _write_localconfig(userdata, acct, f'                    "{APP_ID}" {{ {body} }}')


def test_detects_the_line_with_vdf_escaped_quotes_in_either_account(tmp_path):
    packages, userdata = _make_fake_macos_steam_game(tmp_path)
    ra.install_macos_launcher(packages)
    line = ra.macos_steam_launch_options(packages)
    _set_line(userdata, "11111111", None)
    cfg = _set_line(userdata, "22222222", line)
    raw = cfg.read_text(encoding="utf-8")
    assert '"LaunchOptions" "\\"' in raw and '\\" %command%"' in raw
    state = ra.macos_launch_options_state(packages)
    assert state.configured is True
    assert state.launching == (cfg,)
    assert state.referencing == (cfg,)
    assert state.missing == () and state.old == ()
    assert len(state.configs) == 2


def test_detects_a_line_naming_a_moved_install_and_the_old_line(tmp_path):
    packages, userdata = _make_fake_macos_steam_game(tmp_path)
    ra.install_macos_launcher(packages)
    old_root = tmp_path / "Old" / "steamapps" / "common" / "Crimson Desert"
    moved = (old_root / "packages" / "cdumm" / "launch.sh").as_posix()
    _set_line(userdata, "1", f'"{moved}" %command%')
    old_dylib = (old_root / "packages" / "cdumm" / ra.MACOS_PLUGIN_FILENAME).as_posix()
    cfg2 = _set_line(userdata, "2", f"DYLD_INSERT_LIBRARIES='{old_dylib}' %command%")
    state = ra.macos_launch_options_state(packages)
    assert state.configured is False
    assert state.missing == (str(Path(moved)),)
    assert state.old == (cfg2,)
    assert ra.macos_launch_options_blocker(packages, state=state) == (
        ra.launch_options_launcher_missing_message(str(Path(moved))))


# ── Launch Game never starts the game outside Steam ──────────────────


def test_launch_game_source_never_passes_dyld_to_open():
    src = (REPO / "src" / "cdumm" / "gui" / "fluent_window.py").read_text(encoding="utf-8")
    start = src.index("    def _on_launch_game(self)")
    body = "\n".join(
        ln for ln in src[start:src.index("\n    def ", start + 10)].split("\n")
        if not ln.lstrip().startswith("#"))
    assert '"--env"' not in body
    assert "DYLD_INSERT_LIBRARIES=" not in body
    launcher_src = (REPO / "src" / "cdumm" / "engine" / "launcher.py").read_text(
        encoding="utf-8")
    assert "--env" not in launcher_src and "DYLD_INSERT_LIBRARIES" not in launcher_src
