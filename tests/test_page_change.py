"""A page is shown at once, without the slide: on a Mac it lagged, and
everywhere a click just after changing the page was lost."""
from __future__ import annotations

import inspect
from types import SimpleNamespace

from PySide6.QtCore import QAbstractAnimation
from PySide6.QtWidgets import QWidget
from qfluentwidgets.window.stacked_widget import StackedWidget

from cdumm.gui import fluent_window


def _pages(qtbot) -> StackedWidget:
    pages = StackedWidget()
    qtbot.addWidget(pages)
    for _ in range(2):
        pages.addWidget(QWidget())
    pages.resize(300, 200)
    pages.show()
    return pages


def test_a_page_is_there_at_once(qtbot):
    pages = _pages(qtbot)
    fluent_window._show_pages_at_once(SimpleNamespace(stackedWidget=pages))
    changed = []
    pages.currentChanged.connect(changed.append)

    for to in (1, 0, 1):
        page = pages.widget(to)
        pages.setCurrentWidget(page, popOut=False)
        assert pages.view._ani is None
        assert page.isVisible() and page.y() == 0
    assert changed == [1, 0, 1]


def test_without_it_a_page_slides(qtbot):
    """The library still does what this is for."""
    pages = _pages(qtbot)
    pages.setCurrentWidget(pages.widget(1), popOut=False)
    assert pages.view._ani.state() == QAbstractAnimation.State.Running


def test_every_system_does_it():
    code = inspect.getsource(fluent_window.CdummWindow.__init__)
    assert "\n        _show_pages_at_once(self)\n" in code      # in no "if"
