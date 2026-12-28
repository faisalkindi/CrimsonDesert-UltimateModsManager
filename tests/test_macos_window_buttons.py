"""On a Mac the window's buttons stay in one corner."""
from __future__ import annotations

import inspect
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, Qt
from PySide6.QtWidgets import QWidget
from qfluentwidgets import FluentTitleBar

from cdumm.gui import fluent_window


class _MacWindow(QWidget):
    """What qfluentwidgets leaves on a Mac: the system's buttons shown, the
    title bar's own hidden."""

    def __init__(self):
        super().__init__()
        self.system = True
        self.put_back = 0
        self.titleBar = FluentTitleBar(self)
        for b in self.buttons():
            b.hide()

    def buttons(self):
        return self.titleBar.minBtn, self.titleBar.maxBtn, self.titleBar.closeBtn

    def setSystemTitleBarButtonVisible(self, on):
        self.system = on

    def _updateSystemTitleBar(self):
        self.put_back += 1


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


@pytest.mark.parametrize("before, after", [
    ("showMaximized", Qt.WindowState.WindowMaximized),
    ("showNormal", Qt.WindowState.WindowNoState)])
def test_it_goes_back_to_the_size_before(qtbot, before, after):
    """Also when macOS started the full screen, not our button. The second
    round starts from the other size, so nothing is left from the first."""
    win = _MacWindow()
    qtbot.addWidget(win)
    fluent_window._use_own_window_buttons(win)
    handle = win.windowHandle()

    def now(state):
        qtbot.waitUntil(lambda: handle.windowState() == state)
        QCoreApplication.processEvents()

    win.showNormal() if before == "showMaximized" else win.showMaximized()
    QCoreApplication.processEvents()
    win.titleBar.maxBtn.click()
    now(Qt.WindowState.WindowFullScreen)
    win.titleBar.maxBtn.click()
    QCoreApplication.processEvents()

    getattr(win, before)()
    now(after)
    win.showFullScreen()
    now(Qt.WindowState.WindowFullScreen)
    win.titleBar.maxBtn.click()
    now(after)


def test_the_title_bar_is_put_back_after_full_screen(qtbot):
    """The handle hears of it also when showNormal ended it."""
    win = _MacWindow()
    qtbot.addWidget(win)
    fluent_window._use_own_window_buttons(win)
    win.show()
    win.showFullScreen()
    qtbot.waitUntil(lambda: win.windowHandle().windowState().name
                    == "WindowFullScreen")
    QCoreApplication.processEvents()

    before = win.put_back
    win.showNormal()
    qtbot.waitUntil(lambda: win.put_back > before)


def test_the_title_bar_is_put_back_around_a_dialog(qtbot):
    win = _MacWindow()
    qtbot.addWidget(win)
    fluent_window._use_own_window_buttons(win)
    for kind in (QEvent.Type.WindowBlocked, QEvent.Type.WindowUnblocked):
        before = win.put_back
        QCoreApplication.sendEvent(win.windowHandle(), QEvent(kind))
        assert win.put_back == before + 1
    QCoreApplication.sendEvent(win.windowHandle(), QEvent(QEvent.Type.User))
    assert win.put_back == before + 1


def test_the_library_still_has_what_puts_it_back():
    """Read as text: the Mac part can't be imported anywhere else."""
    import qframelesswindow

    mac = Path(qframelesswindow.__file__).parent / "mac" / "__init__.py"
    assert "def _updateSystemTitleBar(self):" in mac.read_text("utf-8")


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
