"""The texts of a page that is built once: set now, and set again after a
language change. Margins are here too, since layouts turn round for a
right-to-left language but their margins don't."""
from __future__ import annotations

import re
from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QLayout, QWidget

from cdumm.gui import look
from cdumm.i18n import is_rtl, tr

_RTL_LETTER = re.compile("[\u0590-\u08ff\ufb1d-\ufdff\ufe70-\ufefc]")


def directed(text: str) -> str:
    """``text`` for a label. Qt reads a text from the side its first letter
    is read from, so in a right-to-left language one that starts with a
    Latin name is told to start on the right. One without any letter of
    such a language stays as it is."""
    return "\u200f" + text if is_rtl() and _RTL_LETTER.search(text) else text


def start_aligned(lb: QLabel) -> None:
    """Put the text of ``lb`` on the side the page starts at. By itself a
    label goes by its first letter, so in a right-to-left language a Latin
    name would stand on the far side. A centred label stays centred."""
    now = lb.alignment()
    if now & Qt.AlignmentFlag.AlignHCenter:
        return
    side = (Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignAbsolute
            if lb.isRightToLeft() else Qt.AlignmentFlag.AlignLeft)
    if look.on():                            # an Arabic name in English, too
        side |= Qt.AlignmentFlag.AlignAbsolute
        lb.setProperty("lookStart", True)    # again after a language change
    lb.setAlignment(now & ~Qt.AlignmentFlag.AlignHorizontal_Mask | side)


class PageTexts:
    def __init__(self) -> None:
        self._set: list[Callable[[], object]] = []

    def do(self, setter: Callable[[], object]) -> None:
        """Call ``setter`` now and after every language change."""
        self._set.append(setter)
        setter()

    def __call__(self, setter: Callable[[str], object], key: str) -> None:
        """Give ``setter`` the text of ``key``."""
        self.do(lambda: setter(tr(key)))

    def margins(self, of: QLayout | QWidget, start: int, top: int, end: int,
                bottom: int) -> None:
        """Contents margins by where a line starts and ends."""
        self.do(lambda: of.setContentsMargins(
            *((end, top, start, bottom) if is_rtl()
              else (start, top, end, bottom))))

    def again(self) -> None:
        for setter in self._set:
            setter()
