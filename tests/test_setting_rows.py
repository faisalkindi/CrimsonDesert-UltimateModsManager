"""Long descriptions in the Classic settings."""
import pytest

from cdumm.gui import look
from cdumm.gui.look import tokens as T


@pytest.mark.parametrize("wide", [1000, 1280])    # 1000 is the least
def test_a_long_description_wraps_in_the_classic_settings(
        qapp, monkeypatch, tmp_path, wide) -> None:
    """It made the page wider than the window, and what one sets was off its
    side."""
    from PySide6.QtWidgets import QAbstractButton, QComboBox
    from qfluentwidgets import SettingCard
    from qfluentwidgets.components.widgets.card_widget import CardGroupWidget

    from cdumm.gui.pages.settings_page import SettingsPage
    monkeypatch.setattr("cdumm.platform.app_data_dir", lambda: tmp_path)
    monkeypatch.setattr(look, "_name", T.CLASSIC)
    page = SettingsPage()
    card = page._look_card
    page.resize(wide - 220, 700)             # beside the pages' names
    page.show()

    def settle() -> None:
        for _ in range(8):
            qapp.processEvents()

    def fits() -> None:
        settle()
        assert page.horizontalScrollBar().maximum() == 0
        rows = [*page.findChildren(SettingCard),
                *page.findChildren(CardGroupWidget)]
        assert len(rows) > 10
        for row in rows:
            if not row.isVisible():
                continue
            words = row.contentLabel
            assert words.height() >= words.heightForWidth(words.width())
            assert row.rect().contains(words.geometry())
            spare = [s.geometry().width() for s in (
                row.hBoxLayout.itemAt(i).spacerItem()
                for i in range(row.hBoxLayout.count())) if s]
            assert max(spare) <= 16          # the words have the room
            for w in (*row.findChildren(QComboBox),
                      *row.findChildren(QAbstractButton)):
                if w.isVisible():
                    right = w.mapTo(page, w.rect().topRight()).x()
                    assert right <= page.width(), w
    fits()
    low = card.height()
    card.setContent("A long description of what this does. " * 12)
    fits()
    assert card.height() > low
    card.setContent("Short.")
    fits()
    assert card.height() == 70
    page.close()
