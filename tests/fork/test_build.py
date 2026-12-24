from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

import cdumm
from cdumm import fork_build, fork_policy

REPO = Path(__file__).resolve().parents[2]


def test_companion_module_imports_from_this_clone():
    assert Path(cdumm.__file__).resolve().is_relative_to(REPO / "src")


def _build_module():
    spec = importlib.util.spec_from_file_location(
        "cdumm_build_script", REPO / "scripts" / "build.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _fake_root(root: Path) -> tuple[Path, Path]:
    crate = root / "runtime" / "cdumm_runtime"
    crate.mkdir(parents=True)
    (crate / "build-asi.ps1").write_text("# fake", encoding="utf-8")
    spec = root / "cdumm.spec"
    spec.write_text("# fake", encoding="utf-8")
    return root, crate / "dist" / "CdummRuntime.asi"


def test_build_stops_before_artifacts_when_native_probe_fails(tmp_path, monkeypatch):
    module = _build_module()
    root, asi = _fake_root(tmp_path)
    calls = []

    def fake_run(command, cwd=None):
        calls.append(command)
        if str(command[-1]).endswith("build-asi.ps1"):
            asi.parent.mkdir(parents=True, exist_ok=True)
            asi.write_bytes(b"fresh ASI")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(module.shutil, "which", lambda name: f"C:/fake/{name}.exe")
    monkeypatch.chdir(root)
    monkeypatch.setattr(
        fork_policy, "require_native",
        lambda: (_ for _ in ()).throw(RuntimeError("simulated missing native module")))

    with pytest.raises(RuntimeError, match="simulated missing native module"):
        module.build(root, run=fake_run)
    assert calls == [], "native probe must run before build tools"


def test_build_rejects_a_project_outside_the_current_directory(tmp_path, monkeypatch):
    module = _build_module()
    root, _ = _fake_root(tmp_path / "project")
    other = tmp_path / "caller"
    other.mkdir()
    calls = []
    monkeypatch.setattr(module.shutil, "which", lambda name: f"C:/fake/{name}.exe")
    monkeypatch.chdir(other)

    with pytest.raises(SystemExit) as error:
        module.build(root)

    assert error.value.code != 0
    assert calls == [], "unsafe build root reached native or PyInstaller runner"


def test_build_verifies_artifacts_after_a_successful_runner(tmp_path, monkeypatch):
    module = _build_module()
    root, asi = _fake_root(tmp_path)
    exe = root / "dist" / "CDUMM.exe"
    calls = []

    def fake_run(command, cwd=None):
        calls.append(command)
        if str(command[-1]).endswith("build-asi.ps1"):
            asi.parent.mkdir(parents=True, exist_ok=True)
            asi.write_bytes(b"fresh ASI")
        else:
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_bytes(b"fake EXE")
        return subprocess.CompletedProcess(command, 0)

    verified = []
    monkeypatch.setattr(module.shutil, "which", lambda name: f"C:/fake/{name}.exe")
    monkeypatch.setattr(fork_policy, "require_native", lambda: None)
    monkeypatch.setattr(
        fork_policy, "verify_bundle",
        lambda actual_exe, actual_asi: verified.append((actual_exe, actual_asi)))

    with pytest.raises(SystemExit) as error:
        module.build(root, run=fake_run)

    assert error.value.code == 0
    assert len(calls) == 2
    assert verified == [(exe, asi)]


@pytest.mark.parametrize("failure", ["absent", "missing_export", "load_exception"])
def test_native_required_rejects_bad_module(monkeypatch, failure):
    if failure == "load_exception":
        monkeypatch.setattr(
            fork_build.importlib, "import_module",
            lambda name: (_ for _ in ()).throw(ImportError("simulated load failure")))
        monkeypatch.setattr(fork_build.importlib.util, "find_spec", lambda name: None)
    elif failure == "absent":
        monkeypatch.setattr(fork_build.importlib.util, "find_spec", lambda name: None)
        monkeypatch.setattr(
            fork_build.importlib, "import_module",
            lambda name: (_ for _ in ()).throw(ModuleNotFoundError(name)))
    else:
        monkeypatch.setattr(
            fork_build.importlib.util, "find_spec",
            lambda name: types.SimpleNamespace(
                origin=str(Path(sys.prefix) / "missing.pyd"),
                submodule_search_locations=None))
        monkeypatch.setattr(
            fork_build.importlib, "import_module",
            lambda name: types.SimpleNamespace(compute_hashlittle=lambda data, seed: 0))

    with pytest.raises(RuntimeError, match="cdumm_native"):
        fork_build.require_native()


@pytest.mark.parametrize("policy", [None, "0"])
def test_native_status_reports_missing_exports_from_nonempty_pyd(
        monkeypatch, tmp_path, policy):
    extension = tmp_path / "cdumm_native.cp314-win_amd64.pyd"
    extension.write_bytes(b"nonempty native fixture")
    module = types.SimpleNamespace(
        __file__=str(extension), compute_hashlittle=lambda data, seed: 0)
    monkeypatch.setattr(fork_build.sys, "prefix", str(tmp_path))
    monkeypatch.setattr(
        fork_build.importlib.util, "find_spec",
        lambda name: types.SimpleNamespace(
            origin=str(extension), submodule_search_locations=None))
    monkeypatch.setattr(fork_build.importlib, "import_module", lambda name: module)
    if policy is None:
        monkeypatch.delenv("CDUMM_FORK_POLICY", raising=False)
    else:
        monkeypatch.setenv("CDUMM_FORK_POLICY", policy)

    status = fork_build.native_status()

    assert status["extension"]
    assert not status["ok"]
    assert "exports" in status["errors"]


@pytest.mark.parametrize("name, expected", [
    ("cdumm_native.cp314-win_amd64.pyd", True),
    ("cdumm_native/cdumm_native.pyd", True),
    ("nested/cdumm_native.cp314-win_amd64.pyd", False),
    ("cdumm_native/nested/native.pyd", False),
    ("other/cdumm_native/native.pyd", False),
])
def test_native_pyd_is_limited_to_supported_locations(name, expected):
    assert fork_build._is_native_pyd(name) is expected


def test_extension_paths_skips_package_location_that_is_not_a_directory(
        tmp_path):
    path = tmp_path / "not-a-folder.pyd"
    assert fork_build._extension_paths(
        types.SimpleNamespace(origin=None, submodule_search_locations=[str(path)]),
        types.SimpleNamespace(__file__=str(tmp_path / "module.py")),
    ) == []


def test_bundle_contents_checks_native_asi_and_excluded_packages(monkeypatch, tmp_path):
    exe = tmp_path / "CDUMM.exe"
    asi = tmp_path / "CdummRuntime.asi"
    exe.write_bytes(b"fake executable")
    asi.write_bytes(b"fresh runtime")

    class FakeArchive:
        def __init__(self, path):
            self.toc = {
                "runtime/CdummRuntime.asi": (0, 12, 12, 0, "b"),
                "cdumm_native\\cdumm_native.cp314-win_amd64.pyd": (0, 1, 1, 0, "b"),
                "PYZ-00.pyz": (0, 0, 0, 0, "z"),
            }

        def extract(self, name):
            return b"fresh runtime"

        def open_embedded_archive(self, name):
            return types.SimpleNamespace(toc={
                "cdumm.fork_build": ("m", 0, 0),
                "cdumm.engine.crimson_rs_loader": ("m", 0, 0),
                "cdumm._vendor.skillinfo_parser": ("m", 0, 0),
            })

    reader_module = types.ModuleType("PyInstaller.archive.readers")
    reader_module.CArchiveReader = FakeArchive
    archive_module = types.ModuleType("PyInstaller.archive")
    archive_module.readers = reader_module
    package = types.ModuleType("PyInstaller")
    package.archive = archive_module
    monkeypatch.setitem(sys.modules, "PyInstaller", package)
    monkeypatch.setitem(sys.modules, "PyInstaller.archive", archive_module)
    monkeypatch.setitem(sys.modules, "PyInstaller.archive.readers", reader_module)

    fork_build.verify_bundle(exe, asi)

    def verify_with_native_entries(entries):
        def archive(path):
            result = FakeArchive(path)
            result.toc = {
                "runtime/CdummRuntime.asi": (0, 12, 12, 0, "b"),
                "PYZ-00.pyz": (0, 0, 0, 0, "z"),
                **{entry: (0, 1, 1, 0, "b") for entry in entries},
            }
            return result
        reader_module.CArchiveReader = archive
        with pytest.raises(RuntimeError, match="exactly one cdumm_native"):
            fork_build.verify_bundle(exe, asi)

    verify_with_native_entries([])
    verify_with_native_entries([
        "cdumm_native.cp314-win_amd64.pyd",
        "cdumm_native/another.pyd",
    ])
    verify_with_native_entries(["nested/cdumm_native.cp314-win_amd64.pyd"])

    def archive_with_outer_crimson_rs(path):
        archive = FakeArchive(path)
        archive.toc["crimson_rs/module.py"] = (0, 1, 1, 0, "b")
        return archive

    reader_module.CArchiveReader = archive_with_outer_crimson_rs
    with pytest.raises(RuntimeError, match="crimson_rs"):
        fork_build.verify_bundle(exe, asi)

    def archive_with_outer_package(package):
        archive = FakeArchive(str(exe))
        archive.toc[package + "\\module.py"] = (0, 1, 1, 0, "b")
        return archive

    for package in ("PyInstaller", "win32ctypes"):
        reader_module.CArchiveReader = lambda path, package=package: archive_with_outer_package(package)
        with pytest.raises(RuntimeError, match="excluded package"):
            fork_build.verify_bundle(exe, asi)

    def archive_with_embedded_package(package):
        archive = FakeArchive(str(exe))
        archive.open_embedded_archive = lambda name: types.SimpleNamespace(
            toc={package + ".module": ("m", 0, 0)})
        return archive

    for package in ("PyInstaller", "win32ctypes"):
        reader_module.CArchiveReader = lambda path, package=package: archive_with_embedded_package(package)
        with pytest.raises(RuntimeError, match="excluded package"):
            fork_build.verify_bundle(exe, asi)

    def invalid_archive(path):
        archive = FakeArchive(path)
        archive.open_embedded_archive = lambda name: types.SimpleNamespace(
            toc={"crimson_rs": ("m", 0, 0)})
        return archive

    reader_module.CArchiveReader = invalid_archive
    with pytest.raises(RuntimeError, match="crimson_rs"):
        fork_build.verify_bundle(exe, asi)

    asi.write_bytes(b"stale runtime")
    reader_module.CArchiveReader = FakeArchive
    with pytest.raises(RuntimeError, match="does not match"):
        fork_build.verify_bundle(exe, asi)


def test_fork_window_title_uses_companion_label(monkeypatch):
    monkeypatch.delenv("CDUMM_FORK_POLICY", raising=False)
    assert fork_policy.app_name("Crimson Desert Ultimate Mods Manager") == (
        "CDUMM Companion")
    assert fork_policy.window_title("CDUMM", "3.17.36") == (
        "CDUMM Companion v3.17.36+companion.1")
    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    assert fork_policy.app_name("Crimson Desert Ultimate Mods Manager") == (
        "Crimson Desert Ultimate Mods Manager")
    assert fork_policy.window_title("CDUMM", "3.17.36") == "CDUMM v3.17.36"
    assert "+companion" not in cdumm.__version__


def test_spec_setup_uses_pyinstaller_specpath_and_project_root(monkeypatch, tmp_path):
    spec_path = REPO / "cdumm.spec"
    spec = spec_path.read_text(encoding="utf-8")
    setup = spec[:spec.index("from PyInstaller.utils.hooks")]
    checks = []
    monkeypatch.setattr(fork_policy, "require_native", lambda: checks.append(True))

    monkeypatch.chdir(REPO)
    namespace = {"SPECPATH": str(REPO)}
    exec(compile(setup, str(spec_path), "exec"), namespace)  # noqa: S102
    assert checks == [True]
    assert namespace["_source_dir"] == os.path.realpath(REPO / "src")

    other = tmp_path / "other"
    other.mkdir()
    monkeypatch.chdir(other)
    with pytest.raises(SystemExit, match="run cdumm.spec from the project root"):
        exec(compile(setup, str(spec_path), "exec"), {"SPECPATH": str(REPO)})  # noqa: S102
    assert checks == [True]


def test_spec_excludes_crimson_rs_and_keeps_the_skill_parser():
    spec = (REPO / "cdumm.spec").read_text(encoding="utf-8")
    excludes = spec[spec.index("excludes=["):]
    hiddenimports = spec[spec.index("hiddenimports=["):spec.index("hookspath=[]")]
    assert "'crimson_rs'" in excludes
    assert "'cdumm._vendor.crimson_rs'" in excludes
    assert "'cdumm._vendor.crimson_rs.*'" not in excludes
    assert "'PyInstaller'" in excludes
    assert "crimson_rs" not in hiddenimports
    assert "_skill_parser_datas" in spec
    assert "skillinfo_parser_LICENSE_MPL2" in spec
