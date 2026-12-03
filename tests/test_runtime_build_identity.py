"""Tying a live run to a build (#458, PR #519 review, major 4).

The plugin logs its version and git commit at every start; CDUMM logs the
sha256 of the plugin binary it leaves installed, so a tester's CDUMM log and
runtime.log both name the build. The build scripts inject the commit.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from cdumm.engine import runtime_apply as ra

REPO = Path(__file__).resolve().parents[1]
CRATE = REPO / "runtime" / "cdumm_runtime"


def test_cdumm_logs_the_installed_plugins_sha256(tmp_path, caplog):
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    loader = tmp_path / "winmm.dll"
    plugin = tmp_path / "CdummRuntime.asi"
    loader.write_bytes(b"LOADER")
    plugin.write_bytes(b"PLUGIN-BUILD-1")
    want = hashlib.sha256(b"PLUGIN-BUILD-1").hexdigest()
    with caplog.at_level(logging.INFO, logger="cdumm.engine.runtime_apply"):
        acts = ra.ensure_runtime_binaries(game, loader_src=loader,
                                          plugin_src=plugin)
    assert acts["plugin"] == "installed"
    assert acts["plugin_sha256"] == want
    assert f"sha256 {want}" in caplog.text
    assert "CdummRuntime.asi (installed)" in caplog.text

    # Already present: still logged, so every Apply names the build in use.
    caplog.clear()
    with caplog.at_level(logging.INFO, logger="cdumm.engine.runtime_apply"):
        acts = ra.ensure_runtime_binaries(game, loader_src=loader,
                                          plugin_src=plugin)
    assert acts["plugin"] == "present" and acts["plugin_sha256"] == want
    assert f"sha256 {want}" in caplog.text


def test_plugin_logs_version_and_injected_commit_at_start():
    lib = (CRATE / "src" / "lib.rs").read_text(encoding="utf-8")
    assert 'option_env!("CDUMM_RUNTIME_GIT_COMMIT")' in lib
    assert '_ => "unknown"' in lib
    init = (CRATE / "src" / "init.rs").read_text(encoding="utf-8")
    assert "crate::build_identity()" in init
    assert "plugin file sha256" in init
    mac = (CRATE / "src" / "macos.rs").read_text(encoding="utf-8")
    assert "crate::build_identity()" in mac


def test_build_scripts_inject_the_commit():
    ps1 = (CRATE / "build-asi.ps1").read_text(encoding="utf-8")
    assert "$env:CDUMM_RUNTIME_GIT_COMMIT = $commit" in ps1
    assert "git rev-parse --short=12 HEAD" in ps1
    sh = (REPO / "scripts" / "build-macos.sh").read_text(encoding="utf-8")
    assert "export CDUMM_RUNTIME_GIT_COMMIT" in sh
    assert "git rev-parse --short=12 HEAD" in sh
