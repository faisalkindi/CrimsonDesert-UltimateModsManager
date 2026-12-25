"""Builds the pages that would hold up their first click while nobody is
using the window. The other late pages are quick enough to build on the click
(see ``_LATE_PAGES`` in fluent_window)."""
from __future__ import annotations

import time

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from cdumm.gui.pages.tool_page import ToolPageBase

#: One at a time and in this order. Settings and Game Data have the most
#: widgets, ReShade reads every preset, Fix Everything counts the backups.
_AHEAD = ("settings_page", "game_data_page", "reshade_page",
          "fix_everything_page")

_LOOK_MS = 250
#: How long nothing may have been pressed, typed or moved.
_QUIET_S = 2.0

_INPUT = frozenset((
    QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress,
    QEvent.Type.MouseButtonRelease, QEvent.Type.Wheel,
    QEvent.Type.KeyPress, QEvent.Type.KeyRelease,
    QEvent.Type.TouchBegin, QEvent.Type.TouchUpdate,
    QEvent.Type.DragEnter, QEvent.Type.DragMove, QEvent.Type.Drop,
    QEvent.Type.Resize, QEvent.Type.Move,
))


class PagesAhead(QObject):
    """Lives until its pages are built, by itself or by a click."""

    def __init__(self, win) -> None:
        super().__init__(win)
        self._win = win
        self._left = list(_AHEAD)
        self._handle = None
        self._last_input = 0.0
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._look)
        self._timer.start(_LOOK_MS)

    def stop(self) -> None:
        self._left.clear()
        self._timer.stop()
        if self._handle is not None:
            try:
                self._handle.removeEventFilter(self)
            except RuntimeError:
                pass  # already gone
            self._handle = None

    def eventFilter(self, watched, event) -> bool:
        # Only the native window is watched, all input comes in there. A
        # filter on the application would run for every event of every widget.
        if event.type() in _INPUT:
            self._last_input = time.monotonic()
        return False

    def _quiet(self) -> bool:
        win = self._win
        if not win.isVisible():
            # Hidden in the tray: two seconds again once it is back.
            self._last_input = time.monotonic()
            return False
        handle = win.windowHandle()
        if handle is not self._handle:  # just shown
            self._handle = handle
            handle.installEventFilter(self)
            self._last_input = time.monotonic()
        return (time.monotonic() - self._last_input >= _QUIET_S
                and win._active_worker is None
                and not getattr(win, "_import_queue", None)
                and not ToolPageBase.is_any_tool_running()
                and QApplication.mouseButtons() == Qt.MouseButton.NoButton
                and QApplication.activeModalWidget() is None
                and QApplication.activePopupWidget() is None
                # qfluentwidgets' dialogs are plain children of the window,
                # which activeModalWidget doesn't know.
                and not any(d.isVisible() for d in win.findChildren(QDialog)))

    def _look(self) -> None:
        while self._left and self._left[0] not in self._win._unbuilt_pages:
            del self._left[0]
        if not self._left:
            self.stop()
        elif self._quiet():
            try:
                getattr(self._win, self._left.pop(0))
            except RuntimeError:
                pass  # logged; the click tries again and tells the user
