"""On a Mac the window's buttons stay in one corner."""
from __future__ import annotations

import inspect

from PySide6.QtWidgets import QWidget
from qfluentwidgets import FluentTitleBar

from cdumm.gui import fluent_window


class _MacWindow(QWidget):
    """What qfluentwidgets leaves on a Mac: the system's buttons shown, the
    title bar's own hidden."""

    def __init__(self):
        super().__init__()
        self.system = True
        self.titleBar = FluentTitleBar(self)
        for b in self.buttons():
            b.hide()

    def buttons(self):
        return self.titleBar.minBtn, self.titleBar.maxBtn, self.titleBar.closeBtn

    def setSystemTitleBarButtonVisible(self, on):
        self.system = on


def test_the_title_bars_own_buttons_take_over(qtbot):
    win = _MacWindow()
    qtbot.addWidget(win)

    fluent_window._use_own_window_buttons(win)

    assert not win.system
    assert not any(b.isHidden() for b in win.buttons())


def test_the_middle_one_goes_in_and_out_of_full_screen(qtbot, monkeypatch):
    win = _MacWindow()
    qtbot.addWidget(win)
    fluent_window._use_own_window_buttons(win)
    did, full = [], [False]
    monkeypatch.setattr(win, "isFullScreen", lambda: full[0])
    monkeypatch.setattr(win, "showFullScreen", lambda: did.append("full"))
    monkeypatch.setattr(win, "showNormal", lambda: did.append("normal"))
    monkeypatch.setattr(win, "showMaximized", lambda: did.append("max"))

    win.titleBar.maxBtn.click()
    full[0] = True
    win.titleBar.maxBtn.click()

    assert did == ["full", "normal"]


def test_its_picture_shows_full_screen(qtbot, monkeypatch):
    win = _MacWindow()
    qtbot.addWidget(win)
    for full in (True, False):
        monkeypatch.setattr(win, "isFullScreen", lambda now=full: now)
        fluent_window._picture_of_the_middle_button(win)
        assert win.titleBar.maxBtn._isMax is full


def test_only_a_mac_does_it():
    """After qfluentwidgets has set the window up, or it hides them again."""
    code = inspect.getsource(fluent_window.CdummWindow.__init__)
    at = code.index("_use_own_window_buttons(self)")
    assert code[:at].rstrip().endswith("if IS_MACOS:")
    assert code.index("super().__init__") < at
