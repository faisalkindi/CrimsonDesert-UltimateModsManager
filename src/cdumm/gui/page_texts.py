"""The texts of a page that is built once: set now, and set again after a
language change. Margins are here too, since layouts turn round for a
right-to-left language but their margins don't."""
from __future__ import annotations

from collections.abc import Callable

from PySide6.QtWidgets import QLayout, QWidget

from cdumm.i18n import is_rtl, tr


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
