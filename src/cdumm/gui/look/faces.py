"""Puts the fonts of ``fonts`` to work: the game's, read when a text needs
them, in every widget."""
from __future__ import annotations

import logging
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any

from PySide6.QtCore import QByteArray, Qt, QTimer
from PySide6.QtGui import QFont, QFontDatabase, QFontInfo, QResizeEvent
from PySide6.QtWidgets import QApplication, QLabel, QPushButton, QWidget
from qfluentwidgets import InfoBadge, SettingCard, setFontFamilies
from shiboken6 import isValid

from cdumm.gui.look import fonts

logger = logging.getLogger(__name__)
#: the font files of the player's game, and which of them were read
_files: dict[str, Any] = {}
_read: set[str] = set()
#: the lists in use, for texts and for titles
_faces: list[str] = []
_titles: list[str] = []
#: Qt keeps one set of fallbacks for all lists that start with the same font
#: at the same size. This flag, which changes nothing else for a font that is
#: there, keeps the list of another language apart from the window's.
_OTHER = QFont.StyleStrategy.PreferMatch
#: and this one the list of a title
TITLE = QFont.StyleStrategy.PreferQuality


def _language() -> str:
    from cdumm import i18n
    return i18n.current_language()


def families(title: bool = False) -> list[str]:
    return fonts.families(_language(), _files, title)


def use_game(game_dir: Path | None) -> None:
    """Write with the fonts of the player's game, or with the system's where
    it has none."""
    from cdumm.engine.game_pictures import font_files
    _files.clear()
    _read.clear()
    if game_dir is not None:
        try:
            _files.update(font_files(game_dir, fonts.FILES))
        except Exception as e:  # noqa: BLE001 - only fonts
            logger.info("look: the game's fonts weren't found: %s", e)
    _load(fonts.first(_language()))
    _apply()


@lru_cache(maxsize=16)
def big_only(family: str) -> bool:
    """Whether a font is the game's Korean one, whose small letters are hard
    to read. It is known by what it has: the Latin one has kana, too."""
    S = QFontDatabase.WritingSystem
    has = QFontDatabase.writingSystems(family)
    return S.Korean in has and S.Japanese not in has


def _load(files) -> bool:
    """Read these of the game's fonts; whether there is a new one."""
    from cdumm.engine.game_pictures import read_font
    new = False
    for file in files:
        if file not in _files or file in _read:
            continue
        _read.add(file)
        try:
            data = fonts.ready(file, read_font(_files[file]))
            new |= QFontDatabase.addApplicationFontFromData(
                QByteArray(data)) >= 0
        except Exception as e:  # noqa: BLE001 - the system has one, too
            logger.info("look: %s wasn't read: %s", file, e)
    return new


def _spaced(face: QFont) -> QFont:
    """The game's Latin font leaves little room between two words."""
    face.setWordSpacing(1 if fonts.family(fonts.LATIN) in _faces else 0)
    return face


def _apply() -> None:
    global _tall
    _faces[:], _titles[:] = families(), families(title=True)
    _tall = fonts.language(_language()) == "ar"
    setFontFamilies(_faces)
    app = QApplication.instance()            # for Qt's own widgets
    if app is not None:
        face = app.font()
        face.setFamilies(_faces)
        app.setFont(_spaced(face))


# ── a text in another script ───────────────────────────────────────────


def written(label: QLabel, text: str) -> None:
    """The right fonts for what a label is about to say."""
    other, files = fonts.asked(_language(), text)
    if _load(files):
        for w in QApplication.topLevelWidgets():
            w.update()
    face = label.font()
    was = face.styleStrategy()
    if other or was & _OTHER:
        title = bool(was & TITLE)
        face.setFamilies(fonts.families(other or _language(), _files, title))
        now = TITLE if title else QFont.StyleStrategy.PreferDefault
        face.setStyleStrategy(now | _OTHER if other else now)
        QLabel.setFont(label, face)


def put_on() -> None:
    from qfluentwidgets.common import style_sheet
    was, render = QLabel.setText, style_sheet.renderQss

    def put(self: QLabel, text: str) -> None:
        """Every label looks at its text; most are plain and cost nothing."""
        if not text.isascii():
            text = fonts.whole(text)
            written(self, text)
        was(self, text)
        if _tall and hasattr(self, "_look_high") and not isinstance(
                self, InfoBadge):
            _look_at(self)
    QLabel.setText = put
    for kind in (QLabel, QPushButton):
        kind.setFixedHeight = _set_high
    # a sheet that names the fonts would win over those of a label
    style_sheet.renderQss = lambda qss: render(
        qss.replace(" --FontFamilies", ""))


# ── a line that is higher than the pages have in mind ──────────────────

#: whether the lines of the window's language are
_tall = False
#: those with a fixed height to look at once their font and text are set
_waiting: list[QWidget] = []


def _set_high(self: QWidget, high: int) -> None:
    """The fixed height of a badge or a button, made for Latin letters."""
    self._look_high = high
    QWidget.setFixedHeight(self, high)
    if _tall and not isinstance(self, InfoBadge):    # a round one, of digits
        _look_at(self)


def _look_at(w: QWidget) -> None:
    if not _waiting:
        QTimer.singleShot(0, _give_room)
    _waiting.append(w)


def _give_room() -> None:
    """As much more as the line of its font is higher than a Latin one, but
    no more than its text needs. Arabic lost its marks and the lower part of
    its letters."""
    widgets, _waiting[:] = list(_waiting), ()
    for w in filter(isValid, widgets):
        high = w._look_high
        if _tall and not (isinstance(w, QLabel) and w.wordWrap()):
            w.ensurePolished()               # the font of its style sheet
            more = w.fontMetrics().height() - round(
                QFontInfo(w.font()).pixelSize() * sum(fonts.LINE))
            high = max(high, min(high + more, w.sizeHint().height()))
        if w.minimumHeight() != high or w.maximumHeight() != high:
            QWidget.setFixedHeight(w, high)


# ── another language while CDUMM runs ──────────────────────────────────


def _forget() -> None:
    """Make Qt look for the fonts anew: it does when one is added."""
    root = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) \
        else None
    file = Path(root or Path(__file__).resolve().parents[4]
                ) / "assets/fonts/Oxanium-VariableFont_wght.ttf"
    try:
        QFontDatabase.addApplicationFontFromData(
            QByteArray(file.read_bytes()))
    except OSError as e:
        logger.info("look: %s", e)


def language_changed() -> None:
    QTimer.singleShot(0, _settle)           # when the new texts are in
    was, titles = list(_faces), list(_titles)
    if families() == was:
        return
    _load(fonts.first(_language()))
    _apply()
    _forget()
    for w in QApplication.allWidgets():
        _renew(w, was, titles)


def _settle() -> None:
    """What goes by the texts, or by the side a line starts at. The row of a
    setting counts its height when its size changes."""
    from cdumm.gui.page_texts import start_aligned
    for w in QApplication.allWidgets():
        if isinstance(w, SettingCard):
            QApplication.sendEvent(w, QResizeEvent(w.size(), w.size()))
        elif isinstance(w, QLabel) and w.property("lookStart"):
            start_aligned(w)


def _renew(w: QWidget, was: list[str], titles: list[str]) -> None:
    face = w.font()
    title = bool(face.styleStrategy() & TITLE)
    # the others have the app's font, and some hand on what they are given
    if face.families() == (titles if title else was) and (
            isinstance(w, QLabel) or w.testAttribute(
                Qt.WidgetAttribute.WA_SetFont)):
        face.setFamilies(families(title))
        w.setFont(_spaced(face))
    if isinstance(w, QLabel) and not w.text().isascii():
        written(w, w.text())
    if hasattr(w, "_look_high"):
        w.setFixedHeight(w._look_high)
