"""Proton needs WINEDLLOVERRIDES for the ASI loader (GitHub #540)."""
from pathlib import Path

import cdumm.platform as plat
from cdumm.engine import runtime_apply as ra


def _game(tmp_path: Path, manifest: bool = True, log: bool = False) -> Path:
    rdir = tmp_path / "bin64" / "cdumm"
    rdir.mkdir(parents=True)
    if manifest:
        (rdir / "manifest.tsv").write_text("", encoding="utf-8")
    if log:
        (rdir / "runtime.log").write_text("x", encoding="utf-8")
    return tmp_path


def test_hint_under_wine_with_manifest_and_no_log(tmp_path, monkeypatch):
    monkeypatch.setattr(plat, "_IS_WINE", True)
    hint = ra.wine_loader_hint(_game(tmp_path))
    assert hint is not None
    assert 'WINEDLLOVERRIDES="winmm=n,b" %command%' in hint
    assert "\u2014" not in hint


def test_no_hint_once_plugin_has_logged(tmp_path, monkeypatch):
    monkeypatch.setattr(plat, "_IS_WINE", True)
    assert ra.wine_loader_hint(_game(tmp_path, log=True)) is None


def test_no_hint_without_runtime_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(plat, "_IS_WINE", True)
    assert ra.wine_loader_hint(_game(tmp_path, manifest=False)) is None


def test_no_hint_on_real_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(plat, "_IS_WINE", False)
    assert ra.wine_loader_hint(_game(tmp_path)) is None
