"""The tick "I verified through Steam" stood beside the title of its card.
In Russian that left it room for a few letters in a small window."""
from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from cdumm import i18n

pytestmark = pytest.mark.save_editor

LANGUAGES = sorted(p.stem for p in (
    Path(i18n.__file__).parent / "translations").glob("*.json"))


@pytest.fixture
def language():
    was = i18n.current_language()
    yield i18n.load
    i18n.load(was)


@pytest.mark.parametrize("code", LANGUAGES)
def test_the_tick_is_written_in_full(code, language):
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    language(code)
    from cdumm.gui.pages.tool_page import FixEverythingPage
    page = FixEverythingPage()
    page.resize(950, 650)       # the smallest window, without its sidebar
    page.show()
    app.processEvents()
    tick = page._full_check
    assert tick.width() >= tick.sizeHint().width()
    assert not page._full_btn.isEnabled()
    tick.click()
    assert page._full_btn.isEnabled()
    page.close()
    page.deleteLater()
