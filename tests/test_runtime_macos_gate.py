"""The macOS runtime plugin is opt-in at build time (#458, PR #519 review,
major 3).

The maintainer asked that macOS stay off in release builds until someone runs
it on an Apple Silicon Mac, while testers need it on. So build-macos.sh builds
and bundles libCdummRuntime.dylib only with CDUMM_MACOS_RUNTIME=1 (manual
workflow runs set it by default; tag releases only with a repository
variable), and a CDUMM build without the dylib hides the route on macOS and
refuses it with the reason. The Windows .asi carries no Mach-O code.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest

from cdumm.engine import runtime_apply as ra

REPO = Path(__file__).resolve().parents[1]


def _mac_game(root: Path) -> Path:
    exe = root / "CrimsonDesert_Steam.app" / "Contents" / "MacOS" / "CrimsonDesert_Steam"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + bytes(64))
    packages = root / "packages"
    (packages / "meta").mkdir(parents=True)
    assert ra.is_macos_game_dir(packages)
    return packages


def test_no_bundled_dylib_refuses_even_with_an_old_one_installed(
        tmp_path, monkeypatch):
    packages = _mac_game(tmp_path / "Crimson Desert")
    old = ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME
    old.parent.mkdir(parents=True)
    old.write_bytes(b"old dylib")
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: None)
    assert ra.macos_runtime_bundled() is False
    assert ra.macos_runtime_refusal(packages) == ra.MACOS_RUNTIME_UNAVAILABLE_MESSAGE
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.ensure_runtime_binaries(packages)
    assert str(ei.value) == ra.MACOS_RUNTIME_UNAVAILABLE_MESSAGE
    # It says how to get a build that has the plugin.
    assert "CDUMM_MACOS_RUNTIME=1 ./scripts/build-macos.sh" in str(ei.value)


def test_bundled_dylib_allows_the_route(tmp_path, monkeypatch):
    packages = _mac_game(tmp_path / "Crimson Desert")
    dylib = tmp_path / "libCdummRuntime.dylib"
    dylib.write_bytes(b"tester dylib")
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: dylib if macos else None)
    assert ra.macos_runtime_refusal(packages) is None
    acts = ra.ensure_runtime_binaries(packages)
    assert acts["plugin"] == "installed"


def test_windows_game_is_never_refused_for_the_dylib(tmp_path, monkeypatch):
    (tmp_path / "bin64").mkdir()
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: None)
    assert ra.macos_runtime_refusal(tmp_path) is None


def test_apply_worker_refuses_the_route_on_macos_without_the_dylib(
        tmp_path, monkeypatch):
    from cdumm.engine.apply_engine import ApplyWorker
    from cdumm.storage.config import Config
    from cdumm.storage.database import Database

    packages = _mac_game(tmp_path / "Crimson Desert")
    db_path = tmp_path / "CDMods" / "cdumm.db"
    db_path.parent.mkdir()
    db = Database(db_path)
    db.initialize()
    Config(db).set("cdmods_path", str(db_path.parent))
    db.close()
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: None)
    w = ApplyWorker(packages, db_path.parent / "vanilla", db_path)
    errs, fin = [], []
    w.error_occurred.connect(errs.append)
    w.finished.connect(lambda: fin.append(True))
    w._db = Database(db_path)
    w._db.initialize()
    try:
        w._run_runtime_apply()
    finally:
        w._db.close()
    assert errs == [ra.MACOS_RUNTIME_UNAVAILABLE_MESSAGE] and not fin
    assert not ra.has_runtime_state(packages)


@pytest.mark.parametrize("bundled", [False, True])
def test_settings_hide_the_toggle_on_macos_without_the_dylib(
        tmp_path, monkeypatch, bundled):
    pytest.importorskip("pytestqt")
    from PySide6.QtWidgets import QApplication

    import cdumm.gui.pages.settings_page as sp
    from cdumm.i18n import load as load_translations
    from cdumm.storage.config import Config
    from cdumm.storage.database import Database

    load_translations("en")
    _app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(sp, "IS_MACOS", True)
    dylib = tmp_path / "libCdummRuntime.dylib"
    dylib.write_bytes(b"d")
    monkeypatch.setattr(
        ra, "_find_bundled_runtime_plugin",
        lambda *, macos=False: dylib if (bundled and macos) else None)
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    page = sp.SettingsPage()
    page.set_managers(db=db, game_dir=tmp_path)
    assert page._runtime_plugin_card.isHidden() is (not bundled)
    assert page._runtime_plugin_switch.isEnabled() is bundled
    assert page._macos_launch_opts_card.isHidden() is (not bundled)
    if not bundled:
        page._runtime_plugin_switch.setChecked(True)
        assert page._runtime_plugin_switch.isChecked() is False
        assert Config(db).get(ra.SETTING_KEY) == "false"
    db.close()


def test_build_macos_sh_builds_the_dylib_only_when_asked():
    sh = (REPO / "scripts" / "build-macos.sh").read_text(encoding="utf-8")
    assert 'if [[ "${CDUMM_MACOS_RUNTIME:-0}" != "1" ]]; then' in sh
    gate = sh.index('"${CDUMM_MACOS_RUNTIME:-0}"')
    assert sh.index("cargo build --release )") > gate
    assert 'rm -f "$RT_DYLIB"' in sh[gate:sh.index("cargo build --release )")]


def test_build_macos_sh_copies_the_dylib_from_cargo_target_dir(tmp_path):
    """The copy honours CARGO_TARGET_DIR like build-asi.ps1, so a build with
    it set neither fails at the cp nor bundles a stale dylib from the
    default target/. Runs the script's own path lines through bash when
    bash is there."""
    import os
    import shutil
    import subprocess
    import sys

    sh = (REPO / "scripts" / "build-macos.sh").read_text(encoding="utf-8")
    start = sh.index('RT_TARGET="${CARGO_TARGET_DIR:-target}"')
    end = sh.index("esac", start) + len("esac")
    block = sh[start:end]
    copy = sh[end:sh.index("codesign", end)]
    assert 'cp "$RT_TARGET/release/libcdumm_runtime.dylib"' in copy
    assert "runtime/cdumm_runtime/target/release" not in sh
    bash = shutil.which("bash")
    if sys.platform == "win32":
        # Only Git's bash takes a Windows script path (System32's bash.exe is
        # WSL's); find it next to git.exe.
        git = shutil.which("git")
        cands = [Path(git).parents[1] / "bin" / "bash.exe"] if git else []
        bash = next((str(c) for c in cands if c.is_file()), None)
    if bash is None:
        pytest.skip("no usable bash to run the path lines")
    script = tmp_path / "rt_target.sh"
    script.write_text(block + '\nprintf "%s" "$RT_TARGET"\n', encoding="utf-8",
                      newline="\n")
    cases = {None: "runtime/cdumm_runtime/target",
             "/abs/tgt": "/abs/tgt",
             "rel/tgt": "runtime/cdumm_runtime/rel/tgt"}
    for value, want in cases.items():
        env = {k: v for k, v in os.environ.items() if k != "CARGO_TARGET_DIR"}
        if value is not None:
            env["CARGO_TARGET_DIR"] = value
        out = subprocess.run([bash, script.as_posix()], env=env,
                             capture_output=True, text=True, check=True)
        assert out.stdout == want, (value, out.stdout, out.stderr)


def test_release_workflow_defaults_on_for_manual_runs_off_for_tags():
    # The gate itself is evaluated per event and ref in
    # test_release_macos_workflow_gate.py.
    wf = (REPO / ".github" / "workflows" / "release-macos.yml").read_text(
        encoding="utf-8")
    m = re.search(r"macos_runtime:\n(?:\s+.*\n)*?\s+type: boolean\n\s+default: true", wf)
    assert m, "workflow_dispatch input macos_runtime (boolean, default true)"
    assert "CDUMM_MACOS_RUNTIME: ${{ " in wf


def test_macos_spec_bundles_the_dylib_only_if_present():
    spec = (REPO / "cdumm-macos.spec").read_text(encoding="utf-8")
    assert "if os.path.isfile(_rt_dylib):" in spec


def test_windows_asi_carries_no_macho_code():
    lib = (REPO / "runtime" / "cdumm_runtime" / "src" / "lib.rs").read_text(
        encoding="utf-8")
    assert '#[cfg(any(test, target_os = "macos"))]\npub mod macho;' in lib
    assert '#[cfg(target_os = "macos")]\npub mod macos;' in lib
