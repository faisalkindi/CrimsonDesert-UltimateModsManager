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
    # DYLD_INSERT_LIBRARIES goes on only when the dylib is there, isn't
    # empty, and its path has no ':' (dyld would split the list there).
    plugin_line = 'PLUGIN="$HERE/libCdummRuntime.dylib"'
    assert plugin_line in lines
    i_if = lines.index('if [ ! -f "$PLUGIN" ] || [ ! -s "$PLUGIN" ]; then')
    i_else = lines.index("else", i_if)
    assert "without the plugin (not installed, or empty)" in lines[i_if + 1]
    assert lines[i_else + 1] == '    case "$PLUGIN" in'
    i_colon = lines.index("    *:*)", i_else)
    i_any = lines.index("    *)", i_colon)
    i_export = lines.index('        export DYLD_INSERT_LIBRARIES="$PLUGIN"')
    assert i_else < i_colon < i_any < i_export
    assert "its path has a ':'" in "\n".join(lines[i_colon:i_any])
    assert sum("DYLD_INSERT_LIBRARIES" in ln for ln in lines
               if not ln.lstrip().startswith("#")) == 1
    # The game starts with no arguments: Steam passes "$", not its path.
    assert "$@" not in text and "$*" not in text
    assert [ln for ln in lines if ln.startswith("exec")] == ['exec "$GAME"']
    # Not executable: logged, and the script stops with a failure.
    i_x = lines.index('if [ ! -x "$GAME" ]; then')
    assert lines[i_x + 2] == "    exit 1"
    assert '>> "$LOG"' in lines[i_x + 1]


def test_script_never_lets_the_log_stop_the_game():
    """In a POSIX shell (macOS /bin/sh is bash in POSIX mode) a failed
    redirection on a special builtin such as ':' ends the script, so the
    game would not start. The log is reset with rm and written with printf,
    regular utilities, with their errors silenced."""
    text = ra.macos_launcher_script()
    code = [ln.strip() for ln in text.split("\n") if not ln.lstrip().startswith("#")]
    assert not any(re.match(r"(:|\.|eval|exec|export|set|exit)\s*>", ln) for ln in code)
    assert ': > "$LOG"' not in text
    assert 'rm -f "$LOG" 2>/dev/null' in code
    log_writes = [ln for ln in code if '>> "$LOG"' in ln]
    assert len(log_writes) == 4
    assert sum('"$LOG"' in ln for ln in code) == 6  # + the reset test and rm
    assert all(ln.startswith("printf ") and ln.endswith('2>/dev/null >> "$LOG"')
               for ln in log_writes)
    # A symlinked launch.log is replaced, not written through.
    assert 'if [ -L "$LOG" ] || [ -n "$(find "$LOG" -size +64k 2>/dev/null)" ]; then' in code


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


def _dash() -> str | None:
    """dash, a strict POSIX sh (Git for Windows ships one), if there is one."""
    dash = shutil.which("dash")
    if dash is None:
        sh = _sh()
        if sh is not None:
            for cand in (Path(sh).parent / "dash.exe",
                         Path(sh).parents[1] / "usr" / "bin" / "dash.exe"):
                if cand.is_file():
                    return str(cand)
    return dash


# macOS /bin/sh is bash in POSIX mode, which ends a script on a failed
# redirection of a special builtin. The script runs under the host's sh
# (Git for Windows' is bash, which turns POSIX mode on when started as sh),
# under it again with POSIXLY_CORRECT=1 forcing POSIX mode whatever sh is,
# and under dash, a strict POSIX sh.
SHELLS = ["sh", "sh-posix", "dash"]


def _shell(which: str) -> tuple[str, dict[str, str]]:
    sh = _dash() if which == "dash" else _sh()
    if sh is None:
        pytest.skip(f"no {which} on this host")
    return sh, ({"POSIXLY_CORRECT": "1"} if which == "sh-posix" else {})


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


def _run_launch_sh(which: str, launch_sh: Path, tmp_path: Path) -> subprocess.CompletedProcess:
    sh, extra_env = _shell(which)
    env = {k: v for k, v in os.environ.items() if k != "DYLD_INSERT_LIBRARIES"}
    shdir = Path(sh).parent
    extra = [str(shdir)]
    if shdir.name.lower() == "bin" and (shdir.parent / "usr" / "bin").is_dir():
        extra.append(str(shdir.parent / "usr" / "bin"))
    env["PATH"] = os.pathsep.join([*extra, env.get("PATH", "")])
    env["SteamAppId"] = APP_ID
    env["CDUMM_TEST_SECRET"] = "hunter2-not-logged"
    env.update(extra_env)
    # Steam runs the script with one argument, "$".
    return subprocess.run([sh, launch_sh.as_posix(), "$"], env=env,
                          capture_output=True, text=True, timeout=60,
                          cwd=str(tmp_path), check=False)


def _game_saw(game: Path) -> tuple[str, str]:
    """``(argc, DYLD_INSERT_LIBRARIES or "unset")`` the fake game recorded."""
    argc, dyld = (game.parent / "ran.txt").read_text(encoding="utf-8").split("\n")[:2]
    return argc, dyld


@pytest.mark.parametrize("which", SHELLS)
@pytest.mark.parametrize("plugin", [True, False])
def test_launch_sh_starts_the_game_with_the_plugin_only_when_it_is_there(
        tmp_path, plugin, which):
    packages, game = _fake_game_layout(tmp_path)
    dylib = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME
    if not plugin:
        dylib.unlink()
    launch_sh = ra.macos_launcher_path(packages)
    res = _run_launch_sh(which, launch_sh, tmp_path)
    assert res.returncode == 0, res.stderr
    argc, dyld = _game_saw(game)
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


@pytest.mark.parametrize("which", SHELLS)
def test_launch_sh_starts_without_an_empty_dylib(tmp_path, which):
    """A zero-byte dylib (a copy cut short) would stop dyld, so the game
    starts without it."""
    packages, game = _fake_game_layout(tmp_path)
    (ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).write_bytes(b"")
    launch_sh = ra.macos_launcher_path(packages)
    res = _run_launch_sh(which, launch_sh, tmp_path)
    assert res.returncode == 0, res.stderr
    assert _game_saw(game) == ("0", "unset")
    assert "starting without the plugin" in launch_sh.with_name(
        "launch.log").read_text(encoding="utf-8")


@pytest.mark.parametrize("which", SHELLS)
def test_launch_sh_logs_and_fails_when_the_game_isnt_executable(tmp_path, which):
    packages, _game = _fake_game_layout(tmp_path, runnable=False)
    launch_sh = ra.macos_launcher_path(packages)
    res = _run_launch_sh(which, launch_sh, tmp_path)
    assert res.returncode == 1
    log = launch_sh.with_name("launch.log").read_text(encoding="utf-8")
    assert "not started: no executable game at" in log
    assert log.rstrip().endswith("/CrimsonDesert_Steam.app/Contents/MacOS/CrimsonDesert_Steam")


@pytest.mark.parametrize("which", SHELLS)
def test_launch_sh_starts_the_log_over_past_64_kib(tmp_path, which):
    packages, _game = _fake_game_layout(tmp_path)
    launch_sh = ra.macos_launcher_path(packages)
    log = launch_sh.with_name("launch.log")
    log.write_bytes(b"x" * 70_000)
    assert _run_launch_sh(which, launch_sh, tmp_path).returncode == 0
    after = log.read_bytes()
    assert len(after) < 1000 and b"launch: 1 arg(s)" in after
    # Under the cap: appended.
    assert _run_launch_sh(which, launch_sh, tmp_path).returncode == 0
    assert log.read_bytes().count(b"\n") == 2


@pytest.mark.parametrize("which", SHELLS)
def test_launch_sh_starts_the_game_with_a_read_only_log_past_64_kib(tmp_path, which):
    """Was: `: > "$LOG"` failed on the read-only log, and a POSIX shell
    (macOS /bin/sh, dash) ended the script before the game started."""
    packages, game = _fake_game_layout(tmp_path)
    launch_sh = ra.macos_launcher_path(packages)
    log = launch_sh.with_name("launch.log")
    log.write_bytes(b"x" * 70_000)
    os.chmod(log, 0o444)
    try:
        res = _run_launch_sh(which, launch_sh, tmp_path)
    finally:
        if log.exists():
            os.chmod(log, 0o644)
    assert res.returncode == 0, res.stderr
    argc, dyld = _game_saw(game)
    assert argc == "0" and dyld.endswith("/libCdummRuntime.dylib")


@pytest.mark.parametrize("which", SHELLS)
def test_launch_sh_starts_the_game_when_the_log_cant_be_reset_or_written(
        tmp_path, which):
    """launch.log is a folder holding a file past 64 KiB: rm can't remove it
    and printf can't append to it; neither stops the game."""
    packages, game = _fake_game_layout(tmp_path)
    launch_sh = ra.macos_launcher_path(packages)
    log = launch_sh.with_name("launch.log")
    log.mkdir()
    (log / "big").write_bytes(b"x" * 70_000)
    res = _run_launch_sh(which, launch_sh, tmp_path)
    assert res.returncode == 0, res.stderr
    assert _game_saw(game)[0] == "0"
    assert (log / "big").stat().st_size == 70_000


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
    assert state.missing_in == (userdata / "1" / "config" / "localconfig.vdf",)
    msg = ra.macos_launch_options_blocker(packages, state=state)
    assert msg == ra.launch_options_launcher_missing_message(str(Path(moved)), state)
    # Two accounts: the message names the one whose line runs it.
    assert msg.startswith(ra.launch_options_launcher_missing_message(str(Path(moved))))
    assert f"1 ({state.missing_in[0]})" in msg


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


# ── writing it: modes, folders, a ':' in the path ────────────────────


class _PosixOs:
    """``os`` as runtime_apply sees it on macOS, for the mode checks this
    Windows host can't make: ``name`` is "posix", the rest is the real
    module unless given."""

    name = "posix"

    def __init__(self, **over) -> None:
        self.__dict__.update(over)

    def __getattr__(self, attr):
        return getattr(os, attr)


class _FakeFile:
    def __init__(self, data: bytes, mode: int) -> None:
        self.data, self.mode = data, mode

    def is_file(self) -> bool:
        return True

    def read_bytes(self) -> bytes:
        return self.data

    def stat(self):
        return type("S", (), {"st_mode": self.mode})()


@pytest.mark.parametrize(("mode", "current"), [
    (0o100755, True),
    (0o100777, True),   # exFAT/FAT library: every file 0777, chmod ignored
    (0o100775, True),
    (0o100644, False),  # not executable: Steam couldn't run it
    (0o100700, False),
])
def test_launch_sh_with_every_0755_bit_counts_as_present(monkeypatch, mode, current):
    """Was: exactly 0755, so on an exFAT library Apply rewrote launch.sh and
    reported "updated" every time."""
    data = ra.macos_launcher_script().encode()
    monkeypatch.setattr(ra, "os", _PosixOs())
    assert ra._launcher_current(_FakeFile(data, mode), data) is current
    assert ra._launcher_current(_FakeFile(b"#!/bin/sh\n", mode), data) is False


@pytest.mark.parametrize("executable", [True, False])
def test_write_tolerates_a_refused_chmod_only_on_an_executable_file(
        tmp_path, monkeypatch, executable):
    """Was: any chmod error refused the whole Apply, even on a file system
    whose files are executable already."""
    real_stat = os.stat

    def _chmod(path, mode):
        raise PermissionError(1, "Operation not permitted")

    def _stat(path, *a, **kw):
        if str(path).endswith(".tmp"):
            return type("S", (), {"st_mode": 0o100777 if executable else 0o100644})()
        return real_stat(path, *a, **kw)

    monkeypatch.setattr(ra, "os", _PosixOs(chmod=_chmod, stat=_stat))
    dst = tmp_path / "launch.sh"
    if executable:
        ra._write_durable(dst, b"#!/bin/sh\n", mode=0o755)
        assert dst.read_bytes() == b"#!/bin/sh\n"
    else:
        with pytest.raises(PermissionError):
            ra._write_durable(dst, b"#!/bin/sh\n", mode=0o755)
        assert not dst.exists()
    assert not dst.with_name("launch.sh.tmp").exists()


def test_apply_refuses_before_writing_anything_when_launch_sh_is_a_folder(tmp_path):
    """Was: the dylib was copied first, then a raw OS error."""
    packages, dylib_src = _mac_apply_game(tmp_path)
    dylib = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME
    dylib.unlink()
    launch_sh = ra.macos_launcher_path(packages)
    launch_sh.mkdir()
    (launch_sh / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert "is a folder" in str(ei.value) and str(launch_sh) in str(ei.value)
    assert not dylib.exists()
    assert not ra.has_runtime_state(packages)
    assert (launch_sh / "keep.txt").read_text(encoding="utf-8") == "x"
    assert not launch_sh.with_name("launch.sh.tmp").exists()
    with pytest.raises(ra.RuntimeApplyRefused):
        ra.install_macos_launcher(packages)


def test_apply_refuses_a_folder_path_with_a_colon(tmp_path, monkeypatch):
    """A "/" in a Finder name is a ":" in the POSIX path, and
    DYLD_INSERT_LIBRARIES is a ":"-separated list: dyld would stop the game
    on the halves. (Windows can't make such a folder, so the resolved path
    is faked.)"""
    from pathlib import PurePosixPath

    packages, dylib_src = _mac_apply_game(tmp_path)
    dylib = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME
    dylib.unlink()
    fake = PurePosixPath("/Volumes/Games:2024/SteamLibrary/steamapps/common/"
                         "Crimson Desert/packages/cdumm/launch.sh")
    monkeypatch.setattr(ra, "_launcher_abs", lambda launcher: fake)
    assert ra.macos_launcher_plugin_path_refusal(packages) == (
        ra.MACOS_PLUGIN_PATH_COLON_MESSAGE.format(path=fake.parent.as_posix()))
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert "Games:2024" in str(ei.value) and "Nothing was changed" in str(ei.value)
    assert not dylib.exists()
    assert not ra.macos_launcher_path(packages).exists()
    assert not ra.has_runtime_state(packages)


def test_a_windows_drive_prefix_is_not_a_colon_in_the_path(tmp_path):
    packages, _userdata = _make_fake_macos_steam_game(tmp_path)
    assert ra.macos_launcher_plugin_path_refusal(packages) is None


# ── Apply rewrites an older launch.sh ────────────────────────────────


@pytest.mark.parametrize("stale", ["older_text", "crlf"])
def test_post_apply_flags_a_launch_sh_this_cdumm_didnt_write(tmp_path, stale):
    packages, dylib_src = _mac_apply_game(tmp_path)
    ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert ra.post_apply_issues(packages) == []
    launch_sh = ra.macos_launcher_path(packages)
    launch_sh.write_bytes(
        b"#!/bin/sh\n# an older CDUMM's\n" if stale == "older_text"
        else ra.macos_launcher_script().replace("\n", "\r\n").encode())
    issues = ra.post_apply_issues(packages)
    assert len(issues) == 1
    assert str(launch_sh) in issues[0][1] and "re-apply mods" in issues[0][1]
    ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    assert ra.post_apply_issues(packages) == []


@pytest.mark.parametrize("stale", [True, False])
def test_apply_up_to_date_path_doesnt_skip_a_stale_launch_sh(tmp_path, monkeypatch, stale):
    """ApplyWorker skips the Apply ("Already up to date!") when the mods
    match and post_apply_issues finds nothing. Was: a stale launch.sh
    wasn't an issue, so an older CDUMM's copy stayed; now Apply runs and
    rewrites it, and an up-to-date one still takes the short path."""
    from cdumm.engine import apply_engine as ae
    from cdumm.storage.database import Database

    packages, dylib_src = _mac_apply_game(tmp_path)
    ra.apply_runtime_entries(packages, [_entry()], plugin_src=dylib_src)
    if stale:
        ra.macos_launcher_path(packages).write_text(
            "#!/bin/sh\n# an older CDUMM's launch.sh\n", encoding="utf-8")
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    try:
        worker = ae.ApplyWorker(packages, tmp_path / "vanilla", tmp_path / "cdumm.db")
        worker._db = db
        cdmods = tmp_path / "CDMods"
        cdmods.mkdir()
        monkeypatch.setattr(ae, "get_cdmods_root", lambda cfg, gd: cdmods)
        monkeypatch.setattr(ra, "macos_runtime_refusal", lambda gd: None)
        monkeypatch.setattr(ra, "check_setting_conflict", lambda *a, **kw: None)
        # The runtime route hashes with its root set (the language line), as
        # the fingerprint a real runtime Apply stores is.
        worker._runtime_root = cdmods
        (cdmods / ".apply_fingerprint").write_text(
            worker._compute_apply_fingerprint(), encoding="utf-8")
        applied: list[bool] = []
        monkeypatch.setattr(worker, "_apply", lambda: applied.append(True))
        worker._run_runtime_apply()
    finally:
        db.close()
    assert applied == ([True] if stale else [])


# ── is Steam running? ────────────────────────────────────────────────


@pytest.mark.parametrize(("rc", "want"), [(0, True), (1, False), (2, None),
                                          ("missing", None)])
def test_steam_running_asks_pgrep_for_steam_osx(monkeypatch, rc, want):
    calls: list[list[str]] = []

    def _run(args, **kw):
        calls.append(list(args))
        if rc == "missing":
            raise FileNotFoundError(2, "No such file", "pgrep")
        return subprocess.CompletedProcess(args, rc, b"", b"")

    monkeypatch.setattr(ra.sys, "platform", "darwin")
    monkeypatch.setattr(ra.subprocess, "run", _run)
    assert ra.macos_steam_running() is want
    assert calls == [["pgrep", "-x", "steam_osx"]]


def test_steam_running_is_unknown_off_a_mac(monkeypatch):
    def _boom(*a, **kw):
        raise AssertionError("ran pgrep off a Mac")

    monkeypatch.setattr(ra.sys, "platform", "win32")
    monkeypatch.setattr(ra.subprocess, "run", _boom)
    assert ra.macos_steam_running() is None


# ── cdumm launch-game: a Steam game whose path lacks steamapps ───────


def _mac_game_outside_steamapps(tmp_path: Path, app: str, exe_name: str) -> tuple[Path, Path]:
    root = tmp_path / "Games" / "Crimson Desert"  # reached through a symlink, say
    exe = root / app / "Contents" / "MacOS" / exe_name
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "packages"
    packages.mkdir()
    assert "steamapps" not in str(packages).lower()
    return packages, root / app


@pytest.mark.parametrize(("app", "exe_name", "steam"), [
    ("CrimsonDesert_Steam.app", "CrimsonDesert_Steam", True),
    ("Crimson Desert.app", "CrimsonDesert", False),
])
def test_cli_launcher_starts_steams_game_through_steam(tmp_path, monkeypatch,
                                                       app, exe_name, steam):
    """Was: launch_game knew a Steam install only by "steamapps" in its
    path, and opened the sibling CrimsonDesert_Steam.app outside Steam,
    which crashes the game while Steam runs."""
    from cdumm import platform as cplat
    from cdumm.engine import game_monitor, launcher

    packages, bundle = _mac_game_outside_steamapps(tmp_path, app, exe_name)
    monkeypatch.setattr(cplat, "IS_MACOS", True)
    monkeypatch.setattr(game_monitor, "get_steam_app_id", lambda d: APP_ID)
    opened: list[str] = []
    monkeypatch.setattr(launcher, "_open_uri", opened.append)
    assert ra.is_macos_steam_game(packages) is steam
    launcher.launch_game(packages)
    assert opened == ([f"steam://rungameid/{APP_ID}"] if steam else [str(bundle)])
