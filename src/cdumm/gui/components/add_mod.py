"""Adding mods without dragging: the "Add mod" button's menu, and the notice
that Windows blocks dragging."""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QObject, QPoint, Qt
from PySide6.QtWidgets import QLayout, QPushButton, QSizePolicy, QWidget
from qfluentwidgets import (
    Action,
    FluentIcon,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    RoundMenu,
)

from cdumm.gui.file_dialogs import pick_directory, pick_files
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

#: Every kind of file that does something when it is dropped on its own:
#: ``detect_format`` in the import code, ASI plugins and ReShade add-ons
#: (``AsiManager.contains_asi``) and ReShade presets.
MOD_FILES = (".zip", ".7z", ".rar", ".json", ".cdmod", ".asi", ".addon64",
             ".bat", ".py", ".bsdiff", ".xdelta", ".ini")


class AddMod(QObject):
    """Gives ``button`` a menu to choose mod files or a folder. Each path goes
    to ``add``, one after the other, as a drop hands them over."""

    def __init__(self, button: QPushButton,
                 add: Callable[[Path], object]) -> None:
        super().__init__(button)
        self._button, self._add = button, add
        self._menu: RoundMenu | None = None
        button.clicked.connect(self._open)

    def menu(self) -> RoundMenu:
        if self._menu is not None:
            self._menu.deleteLater()
        self._menu = menu = RoundMenu(parent=self._button)
        menu.addAction(Action(FluentIcon.DOCUMENT, tr("mod_list.add_files"),
                              triggered=lambda: self.add_files()))
        menu.addAction(Action(FluentIcon.FOLDER, tr("mod_list.add_folder"),
                              triggered=lambda: self.add_folder()))
        return menu

    def _open(self) -> None:
        menu, b = self.menu(), self._button
        x = b.width() - menu.sizeHint().width() if b.isRightToLeft() else 0
        menu.exec(b.mapToGlobal(QPoint(x, b.height())))

    def add_files(self) -> None:
        kinds = " ".join(f"*{ext}" for ext in MOD_FILES)
        self._hand_over(pick_files(
            self._button.window(), tr("mod_list.add_mod"),
            f"{tr('mod_list.mod_files')} ({kinds});;"
            f"{tr('gamedata.all_files')} (*)"))

    def add_folder(self) -> None:
        folder = pick_directory(self._button.window(), tr("mod_list.add_mod"))
        self._hand_over([folder] if folder else [])

    def _hand_over(self, paths: list[str]) -> None:
        for path in paths:
            logger.info("Add mod: %s", Path(path).name)
            self._add(Path(path))


class DropsBlockedBar(InfoBar):
    """Says why nothing can be dragged in, and what works. Part of the page,
    not a message over it; stays until it is closed."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(InfoBarIcon.WARNING, "", "", Qt.Orientation.Vertical,
                         True, -1, InfoBarPosition.NONE, parent)
        # The library breaks lines by a count of letters, for a message
        # that floats. In the page the text takes the width there is.
        for box in (self.hBoxLayout, self.textLayout):
            box.setSizeConstraint(QLayout.SizeConstraint.SetNoConstraint)
        self.hBoxLayout.setStretch(1, 1)
        for label in (self.titleLabel, self.contentLabel):
            label.setWordWrap(True)
            label.setMinimumWidth(1)
            label.setVisible(True)
        policy = QSizePolicy(QSizePolicy.Policy.Preferred,
                             QSizePolicy.Policy.Minimum)
        policy.setHeightForWidth(True)
        self.setSizePolicy(policy)
        self.retranslate_ui()

    def retranslate_ui(self) -> None:
        self.title = tr("mod_list.drops_blocked_title")
        self.content = tr("mod_list.drops_blocked",
                          button=tr("mod_list.add_mod"))
        self._adjustText()

    def _adjustText(self) -> None:
        self.titleLabel.setText(self.title)
        self.contentLabel.setText(self.content)


class ButtonRow(QWidget):
    """Two groups of a list's controls side by side, or one under the other
    where they don't fit: no button loses its text."""

    def __init__(self, first: QLayout, second: QLayout) -> None:
        super().__init__()
        from PySide6.QtWidgets import QBoxLayout
        self._groups = first, second
        self._box = QBoxLayout(QBoxLayout.Direction.LeftToRight, self)
        self._box.setContentsMargins(0, 0, 0, 0)
        self._box.addLayout(first, 1)
        self._box.addLayout(second)

    def _need(self) -> list[int]:
        # not minimumSize(): a check box's is less than its text
        return [group.sizeHint().width() for group in self._groups]

    def minimumSizeHint(self):
        size = self._box.minimumSize()
        size.setWidth(max(self._need()))    # one line must not hold the page
        return size

    def _fit(self) -> None:
        way = self._box.Direction
        room = self.width() - self._box.spacing()
        self._box.setDirection(way.LeftToRight if sum(self._need()) <= room
                               else way.TopToBottom)

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._fit()

    def event(self, e) -> bool:
        if e.type() == e.Type.LayoutRequest:    # a text or a button changed
            self._fit()
        return super().event(e)
