"""Under Wine/Proton, Launch must not hide CDUMM (GitHub #540)."""
import pytest

pytest.importorskip("PySide6")

import cdumm.platform as plat
from cdumm.gui import fluent_window as fw


class _Fake:
    _db = None

    def __init__(self):
        self.calls = []

    @property
    def _tray_icon(self):
        self.calls.append("tray")
        return None

    def showMinimized(self):
        self.calls.append("minimized")

    def hide(self):
        self.calls.append("hide")


def test_wine_keeps_window_visible(monkeypatch):
    monkeypatch.setattr(plat, "_IS_WINE", True)
    fake = _Fake()
    fw.CdummWindow._hide_for_game_launch(fake)
    assert fake.calls == []


def test_windows_still_hides(monkeypatch):
    monkeypatch.setattr(plat, "_IS_WINE", False)
    fake = _Fake()
    fw.CdummWindow._hide_for_game_launch(fake)
    assert "minimized" in fake.calls
