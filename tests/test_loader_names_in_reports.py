"""The ASI loader goes by several names, and ``ASI_LOADER_NAMES`` lists
them. The mod diagnosis only looked for winmm.dll, and the bug report had a
list of its own, without dsound.dll. The bug report also accepts two names
only it knows, as before."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from cdumm.asi.asi_manager import ASI_LOADER_NAMES
from cdumm.engine.mod_diagnostics import diagnose_mod
from cdumm.gui import bug_report
from cdumm.storage.database import Database

LOADERS = sorted(ASI_LOADER_NAMES)


@pytest.fixture
def bin64(tmp_path) -> Path:
    folder = tmp_path / "game" / "bin64"
    folder.mkdir(parents=True)
    return folder


def _diagnosis(tmp_path: Path, game: Path) -> str:
    mod = tmp_path / "Plugin.zip"
    with zipfile.ZipFile(mod, "w") as zf:
        zf.writestr("Plugin.asi", b"MZ")
    report = diagnose_mod(mod, game, tmp_path / "cdumm.db", "")
    assert "Detected: ASI plugin" in report
    return report


def _bug_report(tmp_path: Path, game: Path, monkeypatch) -> str:
    monkeypatch.setattr(bug_report, "IS_MACOS", False)
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO asi_plugin_state (name) VALUES ('Plugin')")
    db.connection.commit()
    try:
        return bug_report.generate_bug_report(db, game, tmp_path / "appdata")
    finally:
        db.close()


@pytest.mark.parametrize("name", LOADERS)
def test_the_diagnosis_knows_every_loader_name(tmp_path, bin64, name):
    (bin64 / name).write_bytes(b"MZ")
    assert "ASI Loader" not in _diagnosis(tmp_path, bin64.parent)


def test_the_diagnosis_still_says_when_there_is_no_loader(tmp_path, bin64):
    said = _diagnosis(tmp_path, bin64.parent)
    assert "No ASI Loader found in bin64/" in said
    assert ", ".join(LOADERS) in said


@pytest.mark.parametrize("name", [*LOADERS, "d3d11.dll", "xinput1_3.dll"])
def test_the_bug_report_knows_every_loader_name(
        tmp_path, bin64, monkeypatch, name):
    (bin64 / name).write_bytes(b"MZ")
    report = _bug_report(tmp_path, bin64.parent, monkeypatch)
    assert f"ASI loader DLL(s): {name}" in report
    assert "no ASI loader DLL is in bin64/" not in report


def test_the_bug_report_still_says_when_there_is_no_loader(
        tmp_path, bin64, monkeypatch):
    (bin64 / "other.dll").write_bytes(b"MZ")
    report = _bug_report(tmp_path, bin64.parent, monkeypatch)
    assert "ASI loader DLL(s): NONE FOUND" in report
    assert "no ASI loader DLL is in bin64/" in report
    assert "another name, ignore this" in report
