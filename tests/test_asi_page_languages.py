"""The ASI page in other languages: the Enabled/Disabled badge is wide enough
for its word, and a language change reaches every text of the page."""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QWidget

from cdumm import i18n
from cdumm.gui.pages import asi_page
from cdumm.i18n import tr

LANGUAGES = [code for code, _name in i18n.available_languages()]


@pytest.fixture
def make_page(tmp_path, monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(asi_page, "IS_MACOS", False)
    monkeypatch.setattr(asi_page, "IS_LINUX", False)
    monkeypatch.setattr(asi_page.AsiPluginsPage, "_install_bundled_loader",
                        lambda self: None)
    bin64 = tmp_path / "bin64"
    bin64.mkdir()
    (bin64 / "First.asi").write_bytes(b"MZ")
    (bin64 / "Second.asi.disabled").write_bytes(b"MZ")
    pages = []

    def make():
        page = asi_page.AsiPluginsPage()
        pages.append(page)
        page.set_managers(game_dir=tmp_path)
        page.refresh()
        app.processEvents()
        assert len(page._cards) == 2
        return page
    yield make
    i18n.load("en")
    for page in pages:
        page.close()
        page.deleteLater()


def _texts(page) -> list[str]:
    return [w.text() for w in page.findChildren(QWidget)
            if isinstance(w, (QLabel, QAbstractButton)) and w.text()
            and w.isVisibleTo(page)]


@pytest.mark.parametrize("lang", LANGUAGES)
def test_the_status_badge_fits_its_word(make_page, lang):
    i18n.load(lang)
    badges = [c._status_badge for c in make_page()._cards]
    assert {b.text() for b in badges} == {tr("status.enabled"),
                                          tr("status.disabled")}
    assert len({b.width() for b in badges}) == 1    # one straight column
    for b in badges:
        assert b.width() >= 85
        assert b.width() >= b.sizeHint().width()


def test_a_language_change_reaches_the_cards_and_the_heading(make_page):
    i18n.load("en")
    page = make_page()
    i18n.load("de")
    page.retranslate_ui()
    assert _texts(page) == _texts(make_page())
    assert page._folder_groups[None].group_name == tr("asi.ungrouped")
    widths = {c._status_badge.width() for c in page._cards}
    assert widths == {c._status_badge.width() for c in make_page()._cards}


def test_the_placeholder_page_survives_a_language_change(monkeypatch):
    app = QApplication.instance() or QApplication([])
    monkeypatch.setattr(asi_page, "IS_LINUX", True)
    page = asi_page.AsiPluginsPage()
    page.retranslate_ui()
    page.close()
    page.deleteLater()
    app.processEvents()
