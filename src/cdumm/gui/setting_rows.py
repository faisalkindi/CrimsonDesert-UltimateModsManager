"""A setting's description goes on in a second line where it is too long.

The rows of qfluentwidgets keep it in one line. It is cut off there, or makes
the page wider than the window, and what one sets is off its side.
"""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import SettingCard
from qfluentwidgets.components.widgets.card_widget import CardGroupWidget


def _all_the_room(row: QHBoxLayout, column: QVBoxLayout) -> None:
    """For the words, and none for the empty space behind them."""
    for i in range(row.count()):
        if row.itemAt(i).spacerItem():
            row.setStretch(i, 0)
    row.setStretchFactor(column, 1)


def wrap_card(card: SettingCard) -> None:
    """``fit_card`` then gives it its height, whenever its width changes."""
    column, row = card.vBoxLayout, card.hBoxLayout
    for label in (card.titleLabel, card.contentLabel):
        label.setWordWrap(True)
        label.setMinimumWidth(1)
        column.setAlignment(label, Qt.AlignmentFlag(0))
    # aligned, a layout keeps to one line's height
    row.setAlignment(column, Qt.AlignmentFlag(0))
    column.setAlignment(Qt.AlignmentFlag(0))
    column.insertStretch(0, 1)
    column.addStretch(1)
    _all_the_room(row, column)


def fit_card(card: SettingCard) -> None:
    words = card.contentLabel
    if words.isHidden() or card.minimumHeight() != card.maximumHeight():
        return
    card.hBoxLayout.activate()
    wide = words.width()
    if wide <= 40:
        return
    # each label gets just its height: with a height that depends on the
    # width, the row's layout kept to that of an earlier width
    high = 28 + card.vBoxLayout.spacing()
    for label in (card.titleLabel, words):
        label.setMinimumHeight(0)            # it counts that too
        tall = label.heightForWidth(wide)
        label.setFixedHeight(tall)
        high += tall
    card.hBoxLayout.invalidate()
    if card.height() != max(70, high):
        card.setFixedHeight(max(70, high))
    card.hBoxLayout.activate()


def wrap_line(line: CardGroupWidget) -> None:
    """The same for a setting that shares its card with others; its layouts
    find the height themselves."""
    for label in (line.titleLabel, line.contentLabel):
        label.setWordWrap(True)
        label.setMinimumWidth(1)
    column, row = line.textLayout, line.hBoxLayout
    row.setAlignment(column, Qt.AlignmentFlag(0))
    column.setAlignment(Qt.AlignmentFlag(0))
    column.insertStretch(0, 1)
    column.addStretch(1)
    _all_the_room(row, column)


class _Fit(QObject):
    """Fits a card again when it, its words or its font change."""

    def __init__(self, card: SettingCard) -> None:
        super().__init__(card)
        self._card, self._was = card, None
        card.installEventFilter(self)

    def eventFilter(self, _o: QObject, e: QEvent) -> bool:
        if e.type() in (QEvent.Type.Resize, QEvent.Type.Show,
                        QEvent.Type.LayoutRequest):
            c = self._card
            now = (c.width(), c.titleLabel.text(), c.contentLabel.text(),
                   c.contentLabel.font().toString(),
                   c.contentLabel.isHidden(), c.contentLabel.width())
            if now != self._was:
                fit_card(c)
                self._was = (*now[:-1], c.contentLabel.width())
        return False


def wrap(page: QWidget) -> None:
    """Every setting on ``page``."""
    for card in page.findChildren(SettingCard):
        wrap_card(card)
        _Fit(card)
    for line in page.findChildren(CardGroupWidget):
        wrap_line(line)
