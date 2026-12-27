"""The notifications a save remembers, a part of the save editor's Journal.
They are only shown (``cdumm.engine.save_alerts``)."""
from __future__ import annotations

from PySide6.QtCore import QDateTime, QLocale, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IndeterminateProgressBar

from cdumm.engine.save_alerts import GROUPS, Alert, Later, named
from cdumm.gui.page_texts import Wrapped
from cdumm.gui.pages.quest_view import Chips
from cdumm.gui.pages.skill_tree_view import _clear, game_font
from cdumm.i18n import tr, trn

__all__ = ["AlertPage"]

#: at most this many more at once
_MOST = 80
#: the choice for all kinds, and what each choice is called
_EVERY = ""
_KINDS = {_EVERY: "save.journalui.alerts_all", **dict(zip(GROUPS, (
    "save.journalui.alerts_quests", "save.journalui.alerts_knowledge",
    "save.journalui.alerts_people", "save.journalui.alerts_items",
    "save.journalui.alerts_places", "save.journalui.alerts_other"),
    strict=True))}


class AlertPage(QWidget):
    """The newest first, under the day they came."""

    def __init__(self, label, button, scrolling):
        """What it is built with is as for ``quest_view.QuestPage``."""
        super().__init__()
        self._alerts: list[Alert] | None = None
        self._named: list[Alert] = []
        self._names: object = None
        self.family = ""
        self._group, self._most, self._text = _EVERY, _MOST, ""
        self._shown: object = None
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 0, 8, 0)
        col.setSpacing(6)
        self.about = label(tr("save.journalui.alerts_about"), 13, "dim")
        col.addWidget(self.about)
        self.bar = IndeterminateProgressBar(start=False)
        self.bar.setFixedWidth(240)
        self.bar.setAccessibleName(tr("save.journalui.loading"))
        self.bar.hide()
        col.addWidget(self.bar)
        self.chips = Chips(tr("save.journalui.alerts_kind"), button)
        self.chips.chosen.connect(self._on_group)
        col.addWidget(self.chips)
        self.much = label("", 14, "gold")
        col.addWidget(self.much)
        inner = QWidget()
        inner.setObjectName("journalBoard")
        rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 0, 14, 12)
        self._rows = QVBoxLayout()
        self._rows.setSpacing(4)
        rows.addLayout(self._rows)
        self.more = button("", "", 14, 32)
        self.more.clicked.connect(self._on_more)
        rows.addWidget(self.more, 0, Qt.AlignmentFlag.AlignLeft)
        rows.addStretch(1)
        self._scroll = scrolling(tr("save.journalui.tab_alerts"), inner)
        col.addWidget(self._scroll, 1)

    def show_alerts(self, alerts: list[Alert] | None, text: str,
                    names: Later | None = None, everything: bool = False,
                    reading: bool = False) -> None:
        """``names`` say who and where, ``everything`` that these name also
        what the player doesn't know yet, and ``reading`` that more of them
        are on the way."""
        if alerts is not self._alerts:
            self._alerts, self._group, self._most = alerts, _EVERY, _MOST
            self._shown = self._names = None
        names = names or Later()
        there = names.who is not None, names.where is not None, everything
        # all the names at once: making the rows anew takes long meanwhile
        if there != self._names and not (
                reading and self._names and self._names[2] == everything):
            self._names, self._shown = there, None
            self._named = [named(a, names) for a in alerts or ()]
        about = tr("save.journalui.alerts_about")
        self.about.setText(" ".join((
            about, tr("save.journalui.alerts_reading") if reading else
            "" if everything else tr("save.journalui.alerts_unnamed")
            if there[0] and there[1] else
            tr("save.journalui.alerts_no_names"))).strip()
            if alerts else about)
        self.bar.setVisible(reading)
        if reading:
            self.bar.start()
        else:
            self.bar.stop()
        if text != self._text:
            self._text, self._most = text, _MOST
        self._show()

    def _on_group(self, group: str) -> None:
        self._group, self._most = group, _MOST
        self._show()
        self._scroll.verticalScrollBar().setValue(0)

    def _on_more(self) -> None:
        self._most += _MOST
        self._show()

    def _show(self) -> None:
        # nothing that is changed in a save touches them
        now = self._group, self._most, self._text, self.family
        if now == self._shown:
            return
        self._shown = now
        have = self._named
        there = {a.group for a in have}
        self.chips.setVisible(bool(have))
        self.chips.show_names(
            {g: tr(name) for g, name in _KINDS.items()
             if g == _EVERY or g in there}, self._group)
        words = self._text.split()
        got = [a for a in have if self._group in (_EVERY, a.group) and all(
            w in f"{a.title} {a.text}".casefold() for w in words)]
        self.much.setText(
            tr("save.journalui.alerts_unknown") if self._alerts is None else
            trn("save.journalui.alerts_count", len(got)))
        _clear(self._rows)
        said, day = QLocale(), None
        for a in got[:self._most]:
            when = QDateTime.fromSecsSinceEpoch(a.when)
            if when.date() != day:
                day = when.date()
                self._add(self._words(said.toString(
                    day, QLocale.FormatType.LongFormat), 15, "gold"))
            self._add(self._row(a, said.toString(
                when.time(), QLocale.FormatType.ShortFormat)))
        left = max(0, len(got) - self._most)
        self.more.setVisible(bool(left))
        self.more.setText(tr("save.journalui.show_more_left",
                             n=f"{left:,}"))

    def _add(self, w: QWidget) -> None:
        self._rows.addWidget(w)
        w.show()

    def _words(self, text: str, px: int, part: str = "") -> QLabel:
        out = Wrapped(text)
        out.setTextFormat(Qt.TextFormat.PlainText)
        out.setProperty("part", part)
        out.setFont(game_font(self.family, px))
        return out

    def _row(self, a: Alert, time: str) -> QWidget:
        out = QFrame()
        out.setObjectName("journalBox")
        row = QHBoxLayout(out)
        row.setContentsMargins(12, 7, 12, 8)
        row.setSpacing(12)
        kind = self._words(a.title, 14, "gold")
        kind.setMinimumWidth(190)
        text = self._words(a.text, 14)
        text.setWordWrap(True)
        row.addWidget(kind)
        row.addWidget(text, 1)
        row.addWidget(self._words(time, 13, "dim"))
        out.setAccessibleName(", ".join(filter(None, (
            a.title, a.text, time))))
        return out
