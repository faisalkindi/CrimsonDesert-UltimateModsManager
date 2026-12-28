"""How big the bag should be: a number and a Max button, and what goes with it.

Up to 240 slots the save alone is enough. For more the game needs a mod, which
the page adds to CDUMM's list once this is accepted (``engine.save_bag``).
"""
from __future__ import annotations

from dataclasses import replace

from PySide6.QtWidgets import QWidget
from qfluentwidgets import MessageBoxBase, SubtitleLabel

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_bag as B
from cdumm.engine.save_editor import OpenSave
from cdumm.engine.save_items import in_a_row
from cdumm.gui.pages.mod_maker_widgets import (
    NumberField,
    button,
    label,
    stylesheet,
)
from cdumm.gui.pages.quest_dialogs import UNTRIED
from cdumm.i18n import tr, trn

__all__ = ["BagDialog", "bag_text"]


def bag_text(doc: OpenSave) -> str:
    """How full the bag is, and what is past the slots the game gives."""
    if doc.bag_note:
        return doc.bag_note
    size, most, past = doc.bag_size, doc.bag_most, doc.bag_past
    used = doc.bag_used
    # the game counts a stack that is too big as several slots, and picks
    # nothing up while they are more than the bag has
    fill = doc.fill()
    large = fill.split > fill.things
    used = max(used, fill.split)
    text = tr("save.page.bag_overfull" if used > size else
              "save.page.room_used", used=f"{used:,}", size=f"{size:,}")
    more = [tr("save.page.bag_large")] if large else []
    if full := large and fill.tight:
        more += [tr("save.page.bag_most", items=in_a_row(
                     f"{name} ({n:,})" for name, n in doc.takes_most())),
                 tr("save.page.bag_full")]
    if doc.bag_change:
        more.append(tr("save.page.room_next", n=f"{doc.bag_next:,}"))
    if doc.bag_needs_mod:
        more.append(tr("save.page.bag_needs_mod", most=f"{most:,}",
                       mod=B.MOD_NAME))
    if past and doc.bag_needs_mod:
        more.append(trn("save.page.bag_past_mod", past, most=f"{most:,}"))
    elif past and not full:             # that one says it already
        more.append(trn("save.page.bag_past", past, size=f"{size:,}"))
    return tr("save.page.room_and_more", room=text, more=" ".join(more)) \
        if more else text


class BagDialog(MessageBoxBase):
    """``slots`` is what was chosen once it is accepted. ``no_mod`` is why
    CDUMM can't add a mod now, or ""."""

    def __init__(self, doc: OpenSave, no_mod: str, parent: QWidget):
        super().__init__(parent)
        self._most, self._no_mod = doc.bag_most, no_mod
        self._setting = doc.bag_setting()
        self.widget.setFixedWidth(min(560, max(320, parent.width() - 60)))
        self.widget.setStyleSheet(stylesheet())
        self.setAccessibleName(tr("save.page.bag_size_ask"))
        self.viewLayout.addWidget(SubtitleLabel(self.accessibleName()))
        self.field = NumberField(self._setting, tr("save.page.bag_size_of"))
        self.field.typed.connect(
            lambda text: self._set(D.parse_text(self._setting, text)))
        self.field.stepped.connect(
            lambda n: self._set(self._setting.value + n))
        self.field.settled.connect(self._show)
        self.field.edit.textEdited.connect(lambda _text: self._show())
        self.most = button("", "plain", 32, 13)
        self.most.clicked.connect(self._max)
        self.field.row.addWidget(self.most)     # in line with the number
        self.viewLayout.addWidget(self.field)
        self._about = label("", "label", 13, wrap=True)
        self._why = label("", "bad", 13, wrap=True)
        for w in (self._about, self._why, label(tr(UNTRIED), "dim", 12,
                                                wrap=True)):
            self.viewLayout.addWidget(w)
        self.yesButton.setText(tr("save.page.bag_size_set"))
        self.cancelButton.setText(tr("save.page.bag_size_cancel"))
        self._show()

    @property
    def slots(self) -> int:
        return self._setting.value

    def _next_most(self) -> int:
        """What Max goes to: what the game gives by itself comes first."""
        s = self._setting
        return self._most if s.value < self._most and s.lo <= self._most \
            else s.hi

    def _max(self) -> None:
        self.field.edit.clearFocus()
        self._set(self._next_most())
        if self.field.bad:              # what was typed wrong is over
            self.field.bad = ""
            self.field.edit.setText(self._setting.text)
            self.field._style()

    def _set(self, slots: int) -> None:
        s = self._setting
        if slots != s.original:
            slots = max(s.lo, min(s.hi, slots))
        self._setting = replace(s, value=slots)
        self.field.show_setting(self._setting)
        self._show()

    def _show(self) -> None:
        s, most = self._setting, self._most
        self.most.setText(tr("save.page.bag_size_max",
                             n=f"{self._next_most():,}"))
        self.most.setEnabled(s.value < s.hi)
        why, slots = "", f"{most:,}"
        packs = tr("save.page.backpacks_keep") \
            if s.value in (most, s.hi) else \
            tr("save.page.backpacks_add", n=slots) \
            if s.value < most else \
            tr("save.page.backpacks_add_with_mod", n=f"{s.hi:,}")
        if s.value > most:
            points = [
                tr("save.page.bag_point_mod", n=slots, mod=B.MOD_NAME),
                tr("save.page.bag_point_without_mod", n=slots),
                packs,
                tr("save.page.bag_point_first_slots", n=slots),
                tr("save.page.bag_point_one_mod")]
            why = self._no_mod
        else:
            points = [tr("save.page.bag_point_no_mod", n=slots), packs]
        points.append(tr("save.page.bag_point_final"))
        self._about.setText("\n".join(f"\u2022  {x}" for x in points))
        self._why.setText(why)
        self._why.setVisible(bool(why))
        self.yesButton.setEnabled(not why and not self.field.bad)
        self.yesButton.setAccessibleDescription(why)

    def validate(self) -> bool:
        return self.field.finish() and self.yesButton.isEnabled()
