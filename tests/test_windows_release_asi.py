"""Windows release builds build and bundle CdummRuntime.asi (#458, PR #519
review): scripts/build.py runs build-asi.ps1 before PyInstaller and stops if
that fails or leaves no .asi, and cdumm.spec refuses to build without it."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


def _build_module():
    spec = importlib.util.spec_from_file_location(
        "cdumm_build_script", REPO / "scripts" / "build.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _fake_root(tmp_path: Path) -> Path:
    crate = tmp_path / "runtime" / "cdumm_runtime"
    crate.mkdir(parents=True)
    (crate / "build-asi.ps1").write_text("# fake", encoding="utf-8")
    (tmp_path / "cdumm.spec").write_text("# fake", encoding="utf-8")
    return tmp_path


def test_build_runs_build_asi_before_pyinstaller(tmp_path, monkeypatch):
    mod = _build_module()
    root = _fake_root(tmp_path)
    asi = root / "runtime" / "cdumm_runtime" / "dist" / "CdummRuntime.asi"
    calls = []

    def fake_run(cmd, cwd=None):
        calls.append(cmd)
        if str(cmd[-1]).endswith("build-asi.ps1"):
            asi.parent.mkdir(parents=True, exist_ok=True)
            asi.write_bytes(b"ASI")
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(mod.shutil, "which", lambda name: f"C:/fake/{name}.exe")
    # The fork's build needs cdumm_native, which this job doesn't install.
    monkeypatch.setattr("cdumm.fork_policy.require_native", lambda: None)
    with pytest.raises(SystemExit) as ei:
        mod.build(root, run=fake_run)
    assert ei.value.code == 0
    assert len(calls) == 2
    assert str(calls[0][-1]).endswith("build-asi.ps1")
    assert calls[1][1:3] == ["-m", "PyInstaller"]


@pytest.mark.parametrize("outcome", ["fails", "no_asi"])
def test_build_stops_without_an_asi(tmp_path, monkeypatch, outcome):
    mod = _build_module()
    root = _fake_root(tmp_path)
    calls = []

    def fake_run(cmd, cwd=None):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1 if outcome == "fails" else 0)

    monkeypatch.setattr(mod.shutil, "which", lambda name: f"C:/fake/{name}.exe")
    with pytest.raises(SystemExit) as ei:
        mod.build_runtime_asi(root, run=fake_run)
    assert "not building a release without" in str(ei.value)
    assert len(calls) == 1


def test_build_stops_without_powershell(tmp_path, monkeypatch):
    mod = _build_module()
    monkeypatch.setattr(mod.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="PowerShell not found"):
        mod.build_runtime_asi(_fake_root(tmp_path), run=None)


def test_cdumm_spec_refuses_to_build_without_the_asi():
    spec = (REPO / "cdumm.spec").read_text(encoding="utf-8")
    assert "if not os.path.isfile(_runtime_asi):\n    raise SystemExit(" in spec
    assert "else []" not in spec[spec.index("_runtime_asi ="):
                                 spec.index("_runtime_asi_datas =") + 60]


def test_readme_build_section_says_the_asi_needs_rust_and_powershell():
    readme = (REPO / "README.md").read_text(encoding="utf-8")
    line = next(ln for ln in readme.splitlines()
                if ln.startswith("python scripts/build.py"))
    assert "build-asi.ps1" in line and "pyinstaller cdumm.spec" in line
    section = readme[readme.index("### Building the Executable"):
                     readme.index("python scripts/build.py")]
    assert "Rust toolchain" in section and "PowerShell" in section