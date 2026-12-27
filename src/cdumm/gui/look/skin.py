"""Puts the look on the widgets that are there.

Two ways in, both on the class and both only when a look is on: every style
sheet passes through :func:`_dressed_sheet`, which recolours it and adds the
rules for that widget's class, and the few widgets that draw themselves get
another ``paintEvent``.
"""
from __future__ import annotations

import logging
import zlib
from functools import lru_cache
from time import perf_counter

from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QPointF,
    QRect,
    QRectF,
    Qt,
    QTimer,
)
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QApplication,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QStyle,
    QTextEdit,
    QWidget,
)
from qfluentwidgets import CustomStyleSheet, isDarkTheme
from shiboken6 import isValid

from cdumm.gui import look
from cdumm.gui.look import art, paint, parts, plain
from cdumm.gui.look import tokens as T
from cdumm.gui.look.parts import title_font
from cdumm.gui.look.recolour import recolour, recolour_one
from cdumm.i18n import tr

logger = logging.getLogger(__name__)
_ON = False
_AA = QPainter.RenderHint.Antialiasing
#: how high the main window's title and the line with the buttons are, less
#: the room a message keeps to the edge of the window
_TOP = 100
#: so many seconds at a time go into pages that nobody sees
_SLICE = .02
#: a style sheet as Qt has it -> the number of the colours it was made with
#: and the sheet as it was given. Not kept at the widget: a property would
#: send every widget one more event for each sheet it gets.
_GIVEN: dict[str, tuple[int, str]] = {}
#: what was given, and for which kind of widget -> what Qt gets
_MADE: dict[tuple, str] = {}


def put_on() -> None:
    """Change the widget classes; once."""
    global _ON
    if _ON:
        return
    _ON = True
    for part in (_sheets, _accent, _cards, _rows, _navigation,
                 _buttons, _bars, plain.put_on, _small_ones, _menu_arrow, _titles,
                 _messages, _dialogs):
        part()


# ── style sheets ───────────────────────────────────────────────────────


def _sheets() -> None:
    from qfluentwidgets import qconfig
    from qfluentwidgets.components.widgets.label import FluentLabelBase
    given, read = QWidget.setStyleSheet, QWidget.styleSheet
    made, new, last = FluentLabelBase._init, None, ""
    todo: list[QWidget] = []

    def init(self: FluentLabelBase) -> FluentLabelBase:
        """A new label sets two or three sheets, each with one rule more.
        Only the last one is wanted, and setting one is what takes long."""
        nonlocal new, last
        new, last = self, ""
        try:
            made(self)
        finally:
            new = None
        set_sheet(self, last)
        return self

    def set_sheet(self: QWidget, qss: str) -> None:
        nonlocal last
        if self is new:
            last = qss
        elif self.property("lookKeep"):
            given(self, qss)
        else:
            given(self, _dressed_sheet(self, qss))

    def get_sheet(self: QWidget) -> str:
        """As it was given, or what reads one, adds to it and sets it again
        would be dressed twice."""
        if self is new:
            return last
        now = read(self)
        return _GIVEN[now][1] if now in _GIVEN else now

    def again() -> None:
        """The theme or the accent changed. Many sheets are set once and
        never again, so all of the older ones are made anew: at once where
        one sees them, and on the other pages bit by bit after that."""
        plain.set_palette()
        todo[:] = QApplication.allWidgets()
        some()
        for w in QApplication.topLevelWidgets():
            w.update()

    def some() -> None:
        """What is seen, and a few of the others."""
        end = perf_counter() + _SLICE
        todo[:] = [w for w in todo if isValid(w)]
        # a page that was opened in the meantime comes first
        todo.sort(key=QWidget.isVisible)
        while todo:
            w = todo.pop()
            if not isValid(w):
                continue
            if perf_counter() > end and not w.isVisible():
                todo.append(w)
                rest.start(0)
                return
            now = read(w)
            if now not in _GIVEN:
                continue
            number, (was, qss) = look.number(), _GIVEN[now]
            then = _dressed_sheet(w, qss, look.was_dark(was)
                                  if was != number else None)
            if then != now:
                given(w, then)
        _forget({read(w) for w in QApplication.allWidgets()}, look.number())
    QWidget.setStyleSheet, QWidget.styleSheet = set_sheet, get_sheet
    FluentLabelBase._init = init
    timer = QTimer(QApplication.instance())
    timer.setSingleShot(True)
    timer.timeout.connect(again)
    rest = QTimer(QApplication.instance())
    rest.setSingleShot(True)
    rest.timeout.connect(some)
    # after everybody else who listens
    qconfig.themeChangedFinished.connect(lambda: timer.start(0))
    qconfig.themeColorChanged.connect(lambda _c: timer.start(0))


def _forget(used: set[str], number: int) -> None:
    """Drop the sheets of other colours that nothing wears any more."""
    for sheet in [s for s, (n, _q) in _GIVEN.items()
                  if n != number and s not in used]:
        del _GIVEN[sheet]
    for key in [k for k, s in _MADE.items() if s and s not in _GIVEN]:
        del _MADE[key]


def _shades() -> tuple[str, str, str]:
    t = look.c()
    return t["gold"], t["gold_up"], t["gold_down"]


def now_colour(colour: str) -> str:
    """A colour from a page as it is now: one of the look's own by its name,
    any other by what it means."""
    name = look.names().get(colour.lower())
    return look.c()[name] if name else recolour_one(
        colour.lower(), "color", look.c(), isDarkTheme())


def _dressed_sheet(w: QWidget, qss: str, dark: bool | None = None) -> str:
    """``qss`` in the look's colours, and the rules for this widget after it.
    ``dark`` is the theme it was written in, if that isn't today's.

    A long list sets the same few sheets thousands of times."""
    kind = _kind(type(w))
    fill = ""
    if kind == "CaptionLabel":
        if "ffffff" not in (CustomStyleSheet(w).darkStyleSheet()
                            or "ffffff").lower():
            kind = ""                        # it was given a colour
    elif kind in ("PushButton", "PrimaryPushButton"):
        fill = str(w.property("lookFill") or "")
    number = look.number()
    key = qss, kind, fill, number, dark
    made = _MADE.get(key)
    if made is None:
        colours = look.c()
        made = qss and recolour(
            qss, colours, isDarkTheme() if dark is None else dark,
            T.RADIUS, look.names())
        more = "" if qss and "{" not in qss else _rules(
            kind, fill, tuple(colours.items()))
        if more:
            made = f"{made}\n{more}"
        # two sheets that became the same one differ by a space at the end
        while made and _GIVEN.setdefault(made, (number, qss)
                                         ) != (number, qss):
            made += " "
        _MADE[key] = made
    return made


_KINDS = {"CaptionLabel", "PrimaryPushButton", "PushButton", "ComboBox",
          "LineEdit", "TextEdit", "PlainTextEdit", "TextBrowser", "SpinBox",
          "SettingCard", "SettingCardGroup", "MaskDialogBase", "FluentWindow",
          "InfoBar", "StateToolTip"}
#: Qt's own widgets that scroll
_SCROLL = {"QTextEdit", "QPlainTextEdit", "QScrollArea", "QAbstractItemView"}


#: what kind of message, and its colour
_TONES = {"Info": "info", "Success": "good", "Warning": "warn",
          "Error": "bad"}


@lru_cache(maxsize=1024)
def _kind(of: type) -> str:
    """Which rules a widget gets: the first of its classes that has some."""
    names = [k.__name__ for k in of.__mro__]
    kind = next((name for name in names if name in _KINDS), "")
    if not kind and _SCROLL.intersection(names) and not any(
            k.__module__.startswith("qfluentwidgets") for k in of.__mro__):
        return "scrolls"
    return kind


@lru_cache(maxsize=256)
def _rules(kind: str, fill: str,
           colours: tuple[tuple[str, str], ...]) -> str:
    t, r, size = dict(colours), T.RADIUS, T.TYPE
    if kind in ("PushButton", "PrimaryPushButton"):
        first = kind == "PrimaryPushButton" or fill == "first"
        ink = f"color: {t['text']};" if fill == "plain" else \
            f"color: {t['gold']};" if fill == "picked" else \
            f"color: {t['on_gold' if first else 'bone_text']};" \
            if first or fill == "accent" else ""
        # the slab under it is painted
        return "".join(
            f"{kind}{s} {{ background: transparent; border: none; {ink} }}"
            for s in ("", ":hover", ":pressed", ":disabled")
        ) + (f"{kind}:checked {{ color: {t['gold']}; }}"
             f"{kind}:disabled {{ color: {t['dim']}; }}")
    if kind in ("ComboBox", "LineEdit", "SpinBox"):
        return (f"{kind} {{ background: {t['well']}; color: {t['text']}; "
                f"border: none; border-bottom: 1px solid {t['edge']}; "
                f"border-radius: {r}px; "
                + (f"placeholder-text-color: {t['dim']}; "
                   if kind == "LineEdit" else "text-align: center; "
                   if kind == "ComboBox" else "") + "}"
                f"{kind}:hover {{ background: {t['raised']}; }}"
                f"{kind}:disabled {{ color: {t['dim']}; }}")
    if kind in ("TextEdit", "PlainTextEdit", "TextBrowser"):
        return "".join(
            f"{kind}{s} {{ background: {t['well']}; color: {t['text']}; "
            f"border: none; border-bottom: 1px solid {t[line]}; "
            f"border-radius: {r}px; }}" for s, line in (
                ("", "edge"), (":hover", "edge"), (":focus", "gold")))
    button = "".join(                        # painted, like the others
        f"QPushButton{s} {{ background: transparent; border: none; "
        f"color: {t['text' if s != ':disabled' else 'dim']}; "
        "padding: 6px 14px; }" for s in ("", ":hover", ":pressed",
                                         ":disabled"))
    if kind == "CaptionLabel":
        return f"CaptionLabel {{ color: {t['dim']}; }}"
    if kind == "SettingCard":
        return (button + f"QLabel {{ color: {t['text']}; "
                f"font-size: {size['row']}px; }}"
                f"QLabel#contentLabel {{ color: {t['dim']}; "
                f"font-size: {size['about']}px; }}")
    if kind in ("InfoBar", "StateToolTip"):
        edges = "".join(
            f'InfoBar[type="{of}"] {{ background: {t["panel"]}; '
            f'border: 1px solid {t["edge"]}; '
            f'border-{parts.near()}: 4px solid {t[tone]}; }}'
            for of, tone in _TONES.items())
        return (f"{kind} {{ background: {t['panel']}; "
                f"border: 1px solid {t['edge']}; border-radius: {r}px; }}"
                + (edges if kind == "InfoBar" else
                   f"StateToolTip {{ border-{parts.near()}: "
                   f"4px solid {t['gold']}; }}")
                + f"#titleLabel {{ color: {t['text']}; }}"
                f"#contentLabel {{ color: {t['label']}; "
                "background: transparent; }")
    if kind == "SettingCardGroup":
        return f"SettingCardGroup > QLabel {{ color: {t['gold']}; }}"
    if kind == "MaskDialogBase":
        return (button.replace("QPushButton", "QPushButton#cancelButton")
                + "QFrame#centerWidget, QFrame#buttonGroup "
                "{ background: transparent; border: none; }"
                f"QLabel#titleLabel {{ color: {t['gold']}; "
                f"font: {size['dialog']}px; }}"
                f"QLabel#contentLabel {{ color: {t['label']}; }}")
    if kind == "scrolls":
        return plain.bars_qss(t["edge"], t["gold"])
    if kind == "FluentWindow":
        return "StackedWidget { background: transparent; border: none; }"
    return ""


# ── the accent ─────────────────────────────────────────────────────────


def _accent() -> None:
    from qfluentwidgets.common.style_sheet import ThemeColor

    from cdumm.gui import accent

    def color(self) -> QColor:
        base, up, down = _shades()
        return QColor(base if self is ThemeColor.PRIMARY else
                      up if "Light" in self.value else down)
    ThemeColor.color = color
    accent.accent_shades = _shades
    accent.accent_fg = lambda: look.c()["on_gold"]


# ── cards ──────────────────────────────────────────────────────────────


def picked_row(p: QPainter, r: QRect | QRectF) -> None:
    """What is chosen in a list."""
    t, r = look.c(), QRectF(r)
    rtl = p.layoutDirection() == Qt.LayoutDirection.RightToLeft
    paint.slab(p, r, t["picked"], t["gold"], fade=.55, seed=3, hatch=.10,
               rtl=rtl)
    x = r.right() - 3 if rtl else r.x()
    p.fillRect(QRectF(x, r.y() + 3, 3, r.height() - 6), QColor(t["gold"]))
    p.save()
    if rtl:
        p.translate(2 * r.x() + r.width(), 0)
        p.scale(-1, 1)
    for y in (r.y() + 2, r.bottom() - 3):
        paint.rule(p, r.x() + 3, r.right(), y, t["gold"], .75, start=True)
    p.restore()


def _row(w: QWidget, hover: float, chosen: bool, seed: int) -> None:
    p, t, r = QPainter(w), look.c(), QRectF(w.rect())
    p.setRenderHint(_AA)
    p.setLayoutDirection(w.layoutDirection())
    if chosen:
        picked_row(p, r)
        return
    rtl = w.isRightToLeft()
    paint.slab(p, r, t["slab"], t["text"], fade=.16, seed=seed, rough=2.4,
               paint=.12, rtl=rtl)
    if hover > 0:
        p.setOpacity(hover)
        paint.slab(p, r, t["raised"], t["text"], fade=.3, seed=seed,
                   rough=2.4, paint=.12, rtl=rtl)


row = _row                                   # for ``parts``


def _group_cards() -> None:
    """The settings that come in one card are rows like the others, below a
    title like that of the others."""
    from qfluentwidgets.components.widgets.card_widget import (
        CardGroupWidget,
        GroupHeaderCardWidget,
    )
    was_post, was_line = GroupHeaderCardWidget._postInit, \
        CardGroupWidget.__init__

    def post(self) -> None:
        was_post(self)
        self.headerLayout.setContentsMargins(0, 0, 0, 0)
        self.headerView.setFixedHeight(42)
        self.separator.hide()
        self.groupLayout.setSpacing(4)

    def line(self, *a, **k) -> None:
        was_line(self, *a, **k)
        ink, dim = QColor(look.c()["text"]), QColor(look.c()["dim"])
        for lb, size, colour in ((self.titleLabel, "row", ink),
                                 (self.contentLabel, "about", dim)):
            f = lb.font()
            f.setPixelSize(look.px(size))
            lb.setFont(f)
            lb.setTextColor(colour, colour)
            # one long line in it made the whole page wider than a small
            # window
            lb.setWordWrap(True)
            lb.setMinimumWidth(1)
        self.setMinimumHeight(70)
        self.iconWidget.setFixedSize(16, 16)
        self.hBoxLayout.setContentsMargins(16, 12, 16, 12)
        self.hBoxLayout.setSpacing(16)
        self.textLayout.setSpacing(1)
        self.hBoxLayout.setAlignment(self.textLayout, Qt.AlignmentFlag(0))
        self.textLayout.setAlignment(Qt.AlignmentFlag(0))
        self.textLayout.insertStretch(0, 1)
        self.textLayout.addStretch(1)
        self.hBoxLayout.setStretchFactor(self.textLayout, 1)
        self.hBoxLayout.setStretch(self.hBoxLayout.count() - 1, 0)
    GroupHeaderCardWidget._postInit = post
    GroupHeaderCardWidget.paintEvent = lambda _s, _e: None
    CardGroupWidget.__init__ = line
    CardGroupWidget.setSeparatorVisible = lambda _s, _on: None
    CardGroupWidget.paintEvent = lambda self, _e: _row(
        self, 1 if self.underMouse() else 0, False, self.titleLabel.width())
    CardGroupWidget.enterEvent = lambda self, _e: self.update()
    CardGroupWidget.leaveEvent = lambda self, _e: self.update()


def _cards() -> None:
    from qfluentwidgets import HeaderCardWidget, SettingCard, SettingCardGroup
    from qfluentwidgets.components.widgets.card_widget import (
        CardWidget,
        SimpleCardWidget,
    )

    was_title = HeaderCardWidget.setTitle

    def set_title(self, words: str) -> None:
        """The title on a card is that of a group."""
        was_title(self, words)
        if not self.property("lookTitle"):
            self.setProperty("lookTitle", True)
            parts.headline(self.headerLabel)
    HeaderCardWidget.setTitle = set_title

    # the card's own animation runs from nothing to all of the hover
    CardWidget._normalBackgroundColor = lambda _s: QColor(0, 0, 0, 0)
    CardWidget._hoverBackgroundColor = lambda _s: QColor(0, 0, 0, 255)
    CardWidget._pressedBackgroundColor = lambda _s: QColor(0, 0, 0, 170)
    CardWidget.paintEvent = lambda self, _e: _row(
        self, self.backgroundColor.alphaF(),
        bool(getattr(self, "_selected", False)),
        int(getattr(self, "_mod_id", 0) or self.height()))
    SimpleCardWidget.paintEvent = lambda self, _e: _row(
        self, 0, False, self.height())
    SettingCard.paintEvent = lambda self, _e: _row(
        self, 1 if self.underMouse() else 0, False, self.titleLabel.width())
    SettingCard.enterEvent = lambda self, _e: self.update()
    SettingCard.leaveEvent = lambda self, _e: self.update()

    was_card, was_size = SettingCard.__init__, SettingCard.resizeEvent

    def card(self, *a, **k) -> None:
        """What is said about a setting goes on in a second line, where it
        was cut off."""
        was_card(self, *a, **k)
        words, row = self.contentLabel, self.hBoxLayout
        self.vBoxLayout.setSpacing(1)
        for lb in (self.titleLabel, words):
            lb.setWordWrap(True)
            lb.setMinimumWidth(1)
            self.vBoxLayout.setAlignment(lb, Qt.AlignmentFlag(0))
        # aligned, a layout keeps to one line's height
        row.setAlignment(self.vBoxLayout, Qt.AlignmentFlag(0))
        self.vBoxLayout.setAlignment(Qt.AlignmentFlag(0))
        self.vBoxLayout.insertStretch(0, 1)
        self.vBoxLayout.addStretch(1)
        row.setStretchFactor(self.vBoxLayout, 1)
        row.setStretch(row.count() - 1, 0)

    def card_size(self, e) -> None:
        was_size(self, e)
        words = self.contentLabel
        if words.isHidden() or self.minimumHeight() != self.maximumHeight():
            return
        self.hBoxLayout.activate()
        wide = words.width()
        if wide <= 40:
            return
        # each label gets just its height: with a height that depends on the
        # width, the row's layout kept to that of an earlier width
        high = 28 + self.vBoxLayout.spacing()
        for lb in (self.titleLabel, words):
            lb.setMinimumHeight(0)       # it counts that too
            tall = lb.heightForWidth(wide)
            lb.setFixedHeight(tall)
            high += tall
        self.hBoxLayout.invalidate()
        if self.height() != max(70, high):
            self.setFixedHeight(max(70, high))
        self.hBoxLayout.activate()
    SettingCard.__init__, SettingCard.resizeEvent = card, card_size

    _group_cards()                           # the other kind of setting row
    was = SettingCardGroup.__init__

    def group(self, *a, **k) -> None:
        was(self, *a, **k)
        parts.title(self.titleLabel)
        self.titleLabel.adjustSize()
        self.cardLayout.setSpacing(4)

    def group_line(self, _e) -> None:
        p, t, at = QPainter(self), look.c(), self.titleLabel.geometry()
        p.setRenderHint(_AA)
        text = self.titleLabel.fontMetrics().horizontalAdvance(
            self.titleLabel.text())
        x, y = text + 14, at.center().y() + 2
        if self.isRightToLeft():
            p.translate(self.width(), 0)
            p.scale(-1, 1)
        paint.diamond(p, x, y, 3, t["gold"])
        paint.rule(p, x + 9, self.width(), y, t["gold"], .55, start=True)
    from cdumm.gui.pages import tool_page

    def tool_card(self, _e) -> None:
        colour = getattr(self, "_accent", "") or getattr(self, "_color", "")
        _row(self, self.backgroundColor.alphaF(), False,
             self.width() + self.x())
        if not colour.startswith("#"):
            return
        p = QPainter(self)
        x = self.width() - 4 if self.isRightToLeft() else 0
        p.fillRect(QRectF(x, 5, 4, self.height() - 10), QColor(
            now_colour(colour)))
    for cls in (tool_page._StatCard, tool_page._ResultCard,
                tool_page._ShadowCard):
        cls.paintEvent = tool_card
    SettingCardGroup.__init__ = group
    SettingCardGroup.paintEvent = group_line


# ── the side ───────────────────────────────────────────────────────────


def _navigation() -> None:
    from qfluentwidgets.common.icon import drawIcon
    from qfluentwidgets.components.navigation.navigation_widget import (
        NavigationPushButton,
        NavigationSeparator,
    )

    def item(self, _e) -> None:
        p, t = QPainter(self), look.c()
        p.setRenderHints(_AA | QPainter.RenderHint.SmoothPixmapTransform)
        if not self.isEnabled():
            p.setOpacity(.45)
        here, rtl = self._canDrawIndicator(), self.isRightToLeft()
        dot = False
        hover = (self.isEnter or self.isAboutSelected) and self.isEnabled()
        r = QRectF(self.rect())
        w, h = r.width(), r.height()
        if here or hover:
            paint.slab(p, r.adjusted(0, 1, 0, -1), t["raised"], t["gold"],
                       fade=.05, seed=2, hatch=.09 if here else 0, rtl=rtl)
        if here and self.isCompacted:
            p.fillRect(QRectF(w - 3 if rtl else 0, 9, 3, h - 18),
                       QColor(t["gold"]))
        elif here:
            p.save()
            if rtl:
                p.translate(w, 0)
                p.scale(-1, 1)
            paint.rule(p, 6, w, h - 2, t["gold"], .85, start=True)
            # a long name needs the room of the dot
            dot = self.fontMetrics().horizontalAdvance(self.text()) <= w - 74
            if dot:
                paint.picked(p, w - 20, h / 2, t["gold"], 4)
            p.restore()
        tone = t["gold"] if here else t["text"]
        at = QRectF(w - 30 if rtl else 10, (h - 20) / 2, 20, 20)
        if isinstance(self._icon, art.LookIcon):
            art.draw_icon(p, self._icon.name, at, tone, 1.6)
        else:
            drawIcon(self._icon, p, at.adjusted(2, 2, -2, -2))
        if self.isCompacted:
            return
        p.setFont(self.font())
        p.setPen(QColor(tone if here else t["label"]))
        end = 32 if dot else 8
        room = QRectF(end if rtl else 42, 0, w - 42 - end, h)
        p.drawText(room, Qt.AlignmentFlag.AlignVCenter
                   | Qt.AlignmentFlag.AlignAbsolute
                   | (Qt.AlignmentFlag.AlignRight if rtl
                      else Qt.AlignmentFlag.AlignLeft),
                   p.fontMetrics().elidedText(
                       self.text(), Qt.TextElideMode.ElideRight,
                       int(room.width()) + 2))

    def key(self, e) -> None:
        """Up and down go through the pages, Enter and Space open one."""
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter,
                       Qt.Key.Key_Space):
            self.clicked.emit(True)
        elif e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            _step(self, NavigationPushButton, e.key() == Qt.Key.Key_Down)
        else:
            e.ignore()
    NavigationPushButton.keyPressEvent = key
    NavigationPushButton.paintEvent = item
    NavigationSeparator.paintEvent = lambda self, _e: paint.rule(
        QPainter(self), 6, self.width() - 6, 1, look.c()["edge"], .8)


def _step(w: QWidget, kind: type, down: bool) -> None:
    """The keyboard to the next one of its kind below or above ``w``. The
    list has one stop for the Tab key, and that goes along."""
    top = w.window()
    at = [(v.mapTo(top, QPointF(0, 0)).y(), i, v) for i, v in enumerate(
        top.findChildren(kind)) if v.isVisible() and v.isEnabled()]
    at.sort(key=lambda x: x[:2])
    now = next((i for i, x in enumerate(at) if x[2] is w), -1)
    to = now + (1 if down else -1)
    if now < 0 or not 0 <= to < len(at):
        return
    other = at[to][2]
    w.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
    other.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    other.setFocus(Qt.FocusReason.TabFocusReason)
    up = other.parentWidget()
    while up is not None and not isinstance(up, QScrollArea):
        up = up.parentWidget()
    if up is not None:
        up.ensureWidgetVisible(other, 0, 12)


def _rows() -> None:
    """The mods by keyboard: up, down, Space for the tick, Enter to pick."""
    from cdumm.gui.components.mod_card import ModCard
    from cdumm.gui.pages.mods_page import ModsPage
    was = ModsPage._build_mod_cards

    def build(self) -> None:
        was(self)
        for i, card in enumerate(self._mod_cards):
            card.setFocusPolicy(Qt.FocusPolicy.ClickFocus if i
                                else Qt.FocusPolicy.StrongFocus)
    ModsPage._build_mod_cards = build

    def key(self, e) -> None:
        if e.key() in (Qt.Key.Key_Down, Qt.Key.Key_Up):
            _step(self, ModCard, e.key() == Qt.Key.Key_Down)
        elif e.key() == Qt.Key.Key_Space:
            self._checkbox.toggle()
        elif e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.set_selected(not self.is_selected)
        else:
            e.ignore()
    ModCard.keyPressEvent = key


def _nav_icons(win) -> None:
    from cdumm.gui.fluent_window import _LATE_PAGES
    for page, name in (
            ("paz_mods_page", "mods"), ("asi_plugins_page", "asi"),
            ("activity_page", "activity"), ("verify_state_page", "verify"),
            ("check_mods_page", "health"), ("find_culprit_page", "culprit"),
            ("inspect_mod_page", "inspect"), ("fix_everything_page", "fix"),
            ("rescan_page", "rescan"), ("game_data_page", "data"),
            ("reshade_page", "reshade"), ("bug_report_page", "report"),
            ("settings_page", "settings"), ("about_page", "about"),
            ("notif_bell", "bell")):
        try:
            # most pages aren't built yet, and asking for one builds it
            route = page if page == "notif_bell" else \
                _LATE_PAGES.get(page) or getattr(win, page).objectName()
            win.navigationInterface.widget(route).setIcon(art.LookIcon(name))
        except Exception as e:  # noqa: BLE001 - it keeps the old icon
            logger.debug("look: no icon for %s: %s", page, e)


def dress(win) -> None:
    """What needs the finished main window."""
    from qfluentwidgets import NavigationPushButton
    if win.property("lookOn"):
        return
    first = win.navigationInterface.widget(win.paz_mods_page.objectName())
    for w in win.findChildren(NavigationPushButton):
        w.setFocusPolicy(Qt.FocusPolicy.StrongFocus if w is first or
                         first is not None and first.isAncestorOf(w)
                         else Qt.FocusPolicy.ClickFocus)
    win.setProperty("lookOn", True)
    _nav_icons(win)
    logo = getattr(win, "_logo_widget", None)
    if logo is not None:
        type(logo).paintEvent = _logo
    type(win).paintEvent = _window
    show_focus(win)


def _window(self, _e) -> None:
    p, t = QPainter(self), look.c()
    nav, rtl = self.navigationInterface, self.isRightToLeft()
    p.setRenderHint(_AA)
    paint.ground(p, self.width(), self.height(), t, isDarkTheme(),
                 self.titleBar.height())
    p.translate(nav.x(), 0)
    paint.rail(p, nav.width(), self.height(), t, rtl)


def _logo(self, _e) -> None:
    p, t = QPainter(self), look.c()
    p.setRenderHint(_AA)
    w, h = self.width(), self.height()
    if self.isCompacted or w < 150:
        art.emblem(p, QRectF((w - 36) / 2, (h - 36) / 2, 36, 36),
                   rim=isDarkTheme())
        return
    side, high = min(72, h - 14), 21
    wide = art.lettering_width(high)
    x, y = (w - side - 12 - wide) / 2, (h - side) / 2 - 4
    art.emblem(p, QRectF(x, y, side, side), rim=isDarkTheme())
    art.lettering(p, x + side + 12, y + (side - high) / 2, high, t["text"])
    paint.rule(p, 4, w - 4, h - 4, t["gold"], .6)
    paint.diamond(p, w / 2, h - 3.5, 3, t["gold"])


# ── buttons, fields, switches ──────────────────────────────────────────


def _under(self: QPushButton, *, first: bool = False, second: bool = False
           ) -> None:
    """The stroke below a button. There are three ranks: ``first`` is what
    the page is for, in gold; ``second`` stands beside it, in bone; all the
    others are dark, with a line above and below; it is gold where the button
    is one that stays pressed."""
    p, t = QPainter(self), look.c()
    p.setRenderHint(_AA)
    full = first or second
    stays = self.isChecked() or self.property("lookFill") == "picked"
    fill = t["gold"] if first else t["bone"] if second else t["raised"]
    r = QRectF(self.rect())
    if not self.isEnabled():                 # nothing to press: no stroke
        for y in (1, r.height() - 2):
            paint.rule(p, 2, r.width() - 2, y, t["edge"], .45)
        return
    if self.isDown():
        fill = t["gold_down"] if first else T.mix(fill, t["ground"], .22)
    elif self.underMouse():
        fill = t["gold_up"] if first else T.mix(fill, t["text"], .12)
    elif stays:
        fill = t["picked"]
    # by its text: two buttons side by side never have the same edge
    seed = zlib.crc32(self.text().encode())
    paint.slab(p, r, fill, t["shade"] if full else t["text"], fade=.96,
               seed=seed, rough=2 if r.width() > 60 else 1,
               paint=1 if full else .4)
    if not full:
        for y in (1, r.height() - 2):
            paint.rule(p, 2, r.width() - 2, y, t["gold" if stays else "edge"])


def _plain_one(self: QPushButton) -> bool:
    """A Qt button of CDUMM that is an ordinary one: of the mod maker, on a
    setting's row, or in a dialog."""
    from qfluentwidgets import SettingCard
    kind = self.property("mm")
    if kind:
        return kind not in ("pill", "tab")
    if self.property("lookRank"):
        return True
    return isinstance(self.parentWidget(), SettingCard) or \
        self.objectName() in ("cancelButton", "yesButton")


def _buttons() -> None:
    from qfluentwidgets import HyperlinkButton, PrimaryPushButton, PushButton

    from cdumm.gui.components import summary_bar as bar

    def under(cls) -> None:
        was = cls.paintEvent

        def event(self, e) -> None:
            if not isinstance(self, HyperlinkButton):
                rank = self.property("lookFill")
                first = rank == "first" or rank != "plain" and \
                    isinstance(self, PrimaryPushButton)
                _under(self, first=first, second=not first
                       and self.property("lookFill") == "accent")
            if self.property("lookShort"):   # there is room for its sign
                p, at = QPainter(self), QRectF(self.rect()).center()
                p.setRenderHints(_AA | QPainter.RenderHint
                                 .SmoothPixmapTransform)
                self._drawIcon(self._icon, p, QRectF(
                    at.x() - 8, at.y() - 8, 16, 16))
                return
            was(self, e)
        cls.paintEvent = event
    for cls in (PushButton, bar._CenteredPushButton,
                bar._CenteredPrimaryButton):
        under(cls)
    whole = PushButton.initStyleOption

    def dots(self, option) -> None:
        """Ends in dots where there is no room for its text."""
        whole(self, option)
        option.text = self.fontMetrics().elidedText(
            option.text, Qt.TextElideMode.ElideRight, self.width() - 18)
    bar._CenteredPushButton.initStyleOption = dots
    was_sign = PrimaryPushButton._drawIcon

    def sign(self, icon, *a) -> None:
        """Its sign is for a gold ground, and this one may have another."""
        if self.property("lookFill") == "plain":
            PushButton._drawIcon(self, icon, *a)
        else:
            was_sign(self, icon, *a)
    PrimaryPushButton._drawIcon = sign
    was_plain = QPushButton.paintEvent

    def own(self, e) -> None:
        if not isinstance(self, PushButton) and _plain_one(self):
            _under(self, first=self.property("lookRank") == "first")
        was_plain(self, e)
    QPushButton.paintEvent = own


def _bars() -> None:
    """The line with the counters on top of a list."""
    from cdumm.gui.components import summary_bar as bar
    from cdumm.gui.pages import asi_page

    def across(self, _e) -> None:
        p, t = QPainter(self), look.c()
        paint.rule(p, 0, self.width(), self.height() - 1, t["edge"], .9)

    def room(self, e) -> None:
        """Where it gets narrow the counters lose their words before the
        buttons run into each other; the words are in their tips then."""
        QWidget.resizeEvent(self, e)
        words, row = self._caption_labels, self.layout()
        big = getattr(self, "_revert_btn", None) is not None
        if big:
            row.setSpacing(20)
            self._lookWidths(40, 130)
        need = sum(w.sizeHint().width() + 6 for w in words)
        for w in words:
            w.hide()
        self.layout().invalidate()
        wide = self.width() >= self.layout().minimumSize().width() + need
        for w, n in zip(words, self._number_labels, strict=False):
            w.setVisible(wide)
            n.setToolTip("" if wide else w.text())
        tip = tr("action_bar.revert_vanilla_tooltip") if big else ""
        if big and not wide and row.minimumSize().width() > self.width():
            row.setSpacing(12)               # a word was cut off here
            self._lookWidths(26, 100)
            over = row.minimumSize().width() - self.width()
            b = self._revert_btn
            if over > 0:                     # its text ends in dots
                b.setMinimumWidth(max(90, b.minimumWidth() - over))
                tip = f"{b.text()}\n{tip}"
        if big:
            self._revert_btn.setToolTip(tip)

    def widths(self, room: int, least: int) -> None:
        for b in (self._apply_btn, self._revert_btn, self._launch_btn):
            b.setMinimumWidth(max(
                least, b.fontMetrics().horizontalAdvance(b.text()) + room))
    bar.SummaryBar._lookWidths = widths
    for cls in (bar.SummaryBar, asi_page._AsiSummaryBar):
        cls.paintEvent, cls.resizeEvent = across, room


def _menu_arrow() -> None:
    from qfluentwidgets import FluentIcon
    from qfluentwidgets.components.widgets.menu import (
        IndicatorMenuItemDelegate,
        MenuItemDelegate,
        SubMenuItemWidget,
    )

    def draw(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(_AA)
        if self.isRightToLeft():             # it lay on the text there
            p.translate(self.width(), 0)
            p.scale(-1, 1)
        FluentIcon.CHEVRON_RIGHT.render(p, QRectF(
            self.width() - 10, self.height() / 2 - 4.5, 9, 9))
    SubMenuItemWidget.paintEvent = draw

    def chosen(self, p: QPainter, option, index) -> None:
        """The mark of the chosen line, where the line starts."""
        MenuItemDelegate.paint(self, p, option, index)
        if option.state & QStyle.StateFlag.State_Selected:
            r = option.rect
            rtl = option.direction == Qt.LayoutDirection.RightToLeft
            p.fillRect(QRectF(r.right() - 8 if rtl else 6, r.y() + 11, 3, 15),
                       QColor(look.c()["gold"]))
    IndicatorMenuItemDelegate.paint = chosen


def _small_ones() -> None:
    from qfluentwidgets import SearchLineEdit
    from qfluentwidgets.components.widgets import scroll_bar as S
    from qfluentwidgets.components.widgets.switch_button import Indicator

    def switch(self, _e) -> None:
        p, t = QPainter(self), look.c()
        p.setRenderHint(_AA)
        if not self.isEnabled():
            p.setOpacity(.45)
        yes, y, x = self.isChecked(), self.height() / 2, self.sliderX + 6.0
        tone = t["gold"] if yes else t["text"] if self.isHover else t["edge"]
        p.fillRect(QRectF(2, y - .5, 38, 1), QColor(t["edge"]))
        p.setPen(QPen(QColor(tone), 1.5))
        p.setBrush(QColor(t["ground"]))
        p.drawEllipse(QPointF(x, y), 6, 6)
        if yes:
            p.fillRect(QRectF(2, y - 1, x - 8, 2), QColor(tone))
            paint.picked(p, x, y, tone, 6)
    Indicator.paintEvent = switch

    def handle(self, _e) -> None:
        p = QPainter(self)
        p.setOpacity(self.opacity)
        p.fillRect(self.rect(), QColor(look.c()["edge"]))
    S.ScrollBarHandle.paintEvent = handle
    was_arrow, was_find = S.ArrowButton.__init__, SearchLineEdit.__init__

    def arrow(self, *a, **k) -> None:        # no use to the keyboard
        was_arrow(self, *a, **k)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    S.ArrowButton.__init__ = arrow

    def find(self, *a, **k) -> None:
        was_find(self, *a, **k)
        _search_room(self)
    SearchLineEdit.__init__ = find
    was_clear = SearchLineEdit.setClearButtonEnabled

    def clear(self, on: bool) -> None:
        was_clear(self, on)
        _search_room(self)
    SearchLineEdit.setClearButtonEnabled = clear


def _search_room(edit) -> None:
    """The magnifier is at the end of the field, which is the left in a
    right-to-left language."""
    m = edit.textMargins()
    if edit.isRightToLeft() and m.right() > m.left():
        edit.setTextMargins(m.right(), 0, 0, 0)


def _titles() -> None:
    """The title of a page, whichever of the two labels it uses."""
    from qfluentwidgets import SubtitleLabel, TitleLabel
    for cls in (SubtitleLabel, TitleLabel):
        def font(self, was=cls.getFont) -> QFont:
            return title_font(was(self), "page")
        cls.getFont = font

        def put(self, f: QFont, cls=cls) -> None:
            # some pages then ask for a bold one of about this size
            if 24 <= f.pixelSize() < 30:
                f = title_font(f, "page")
            super(cls, self).setFont(f)
        cls.setFont = put


# ── messages ───────────────────────────────────────────────────────────


def _messages() -> None:
    from qfluentwidgets import InfoBadge, StateToolTip
    from qfluentwidgets.components.widgets import info_bar as I
    from qfluentwidgets.components.widgets.state_tool_tip import (
        StateCloseButton,
    )

    def sign(self, _e) -> None:
        kind = getattr(self.icon, "value", "")
        p = QPainter(self)
        p.setRenderHint(_AA)
        art.draw_icon(p, {"Success": "done", "Warning": "warning",
                          "Error": "wrong"}.get(kind, "about"),
                      QRectF(8, 8, 20, 20),
                      look.c()[_TONES.get(kind, "info")], 1.9)
    I.InfoIconWidget.paintEvent = sign

    for cls in (I.TopInfoBarManager, I.TopRightInfoBarManager):
        def below(self, bar, size=None, was=cls._pos) -> QPoint:
            """In the main window under the line with the buttons, which a
            message lay on for seconds."""
            at = was(self, bar, size)
            if hasattr(bar.parent(), "navigationInterface"):
                at.setY(at.y() + _TOP)
                if bar.isRightToLeft() and at.x() > bar.parent().width() / 2 \
                        - bar.width() / 2:   # the pages' names are there
                    at.setX(self.margin)
            return at
        cls._pos = below

    def state(self, _e) -> None:
        QWidget.paintEvent(self, _e)
        p, t = QPainter(self), look.c()
        p.setRenderHint(_AA)
        if self.isDone:
            art.draw_icon(p, "done", QRectF(11, 9, 18, 18), t["good"], 1.9)
            return
        p.translate(20, 18)                  # the ring of a compass, turning
        p.rotate(self.rotateAngle)
        p.setPen(QPen(QColor(t["edge"]), 1.6))
        p.drawEllipse(QPointF(0, 0), 7, 7)
        p.setPen(QPen(QColor(t["gold"]), 2))
        p.drawArc(QRectF(-7, -7, 14, 14), 0, 100 * 16)
    StateToolTip.paintEvent = state

    def shut(self, _e) -> None:
        p, r = QPainter(self), QRectF(self.rect()).center()
        p.setRenderHint(_AA)
        t = look.c()
        paint.cross(p, r.x(), r.y(), 4, t["text" if self.isEnter else "dim"])
    StateCloseButton.paintEvent = shut
    was = InfoBadge._backgroundColor

    def badge(self) -> QColor:
        c = was(self)
        return QColor(recolour_one(c.name(), "color", look.c(),
                                   isDarkTheme()))
    InfoBadge._backgroundColor = badge

    from qfluentwidgets.components.widgets.flyout import FlyoutViewBase
    FlyoutViewBase.backgroundColor = lambda _s: QColor(look.c()["panel"])
    FlyoutViewBase.borderColor = lambda _s: QColor(look.c()["edge"])


# ── dialogs ────────────────────────────────────────────────────────────


class _Band(QWidget):
    """Behind a dialog: ink across the whole window, fading up and down."""

    _OUT = 46

    def __init__(self, box) -> None:
        super().__init__(box)
        self._box = box
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        box.widget.installEventFilter(self)
        box.installEventFilter(self)
        self._fit()

    def eventFilter(self, _o: QObject, e: QEvent) -> bool:
        if e.type() in (QEvent.Type.Resize, QEvent.Type.Move):
            self._fit()
        return False

    def _fit(self) -> None:
        r = self._box.widget.geometry()
        self.setGeometry(0, r.y() - self._OUT, self._box.width(),
                         r.height() + 2 * self._OUT)
        self.stackUnder(self._box.widget)

    def paintEvent(self, _e) -> None:
        t, w, h = look.c(), self.width(), self.height()
        dpr = self.devicePixelRatioF()
        pm = QPixmap(round(w * dpr), round(h * dpr))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        q = QPainter(pm)
        q.fillRect(0, 0, w, h, QColor(t["rail"]))
        q.setOpacity(.4)
        q.fillRect(0, 0, w, h, paint.grain(t["text"]))
        q.setOpacity(1)
        q.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_DestinationIn)
        g, soft = QLinearGradient(0, 0, 0, h), min(.45, self._OUT / h)
        for at, a in ((0, 0), (soft, 246), (1 - soft, 246), (1, 0)):
            g.setColorAt(at, QColor(0, 0, 0, a))
        q.fillRect(0, 0, w, h, g)
        q.end()
        p = QPainter(self)
        p.drawPixmap(0, 0, pm)
        p.setRenderHint(_AA)
        # CDUMM's seal; where something is asked before it is lost, the
        # sign for that stands there instead
        seal = not self._box.property("lookTone")
        # or it stands on the window's own title
        whole = self.y() + self._OUT - 30 >= 36
        for y in (self._OUT - 8, h - self._OUT + 7):
            paint.rule(p, w * .12, w * .88, y, t["edge"], .9)
            head = seal and whole and y < self._OUT
            for i in range(-9, 10):
                if not head or abs(i) > 1:
                    paint.diamond(p, w / 2 + i * 13, y + .5, 1.6 if i else 4,
                                  t["edge"] if i else t["gold"])
        if seal and whole:
            art.emblem(p, QRectF(w / 2 - 22, self._OUT - 30, 44, 44),
                       rim=isDarkTheme())


class _Sign(QWidget):
    """The warning at the head of a dialog."""

    def __init__(self, tone: str, parent: QWidget) -> None:
        super().__init__(parent)
        self._tone = tone
        self.setFixedSize(40, 40)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(_AA)
        art.draw_icon(p, "warning", QRectF(4, 3, 32, 32),
                      look.c()[self._tone], 1.6)


def _dialogs() -> None:
    from qfluentwidgets.components.dialog_box.mask_dialog_base import (
        MaskDialogBase,
    )
    was, was_mask = MaskDialogBase.showEvent, MaskDialogBase.setMaskColor
    MaskDialogBase.setMaskColor = lambda self, _c=None: was_mask(
        self, QColor(11, 10, 9, 165))

    def show(self, e) -> None:
        if not self.property("lookOn"):
            self.setProperty("lookOn", True)
            try:
                _dress_dialog(self)
            except Exception:
                logger.exception("look: dialog")
        was(self, e)
    MaskDialogBase.showEvent = show
    _colour_fields()


def _colour_fields() -> None:
    """The fields of the colour dialog, with corners like all the others."""
    from qfluentwidgets.components.dialog_box.color_dialog import (
        ColorCard,
        HuePanel,
    )

    def edge(p: QPainter, w: QWidget) -> None:
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(look.c()["edge"]), 1))
        p.drawRect(QRectF(w.rect()).adjusted(.5, .5, -.5, -.5))

    def hues(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHints(_AA | QPainter.RenderHint.SmoothPixmapTransform)
        p.drawPixmap(self.rect(), self.huePixmap)
        edge(p, self)
        p.setPen(QPen(QColor("black" if self.saturation > 153
                             or 40 < self.hue < 180 else "white"), 3))
        p.drawEllipse(self.pickerPos, 8, 8)

    def card(self, _e) -> None:
        p = QPainter(self)
        p.fillRect(self.rect(), self.color)
        edge(p, self)
    HuePanel.paintEvent, ColorCard.paintEvent = hues, card


def _dress_colours(box) -> None:
    """The colour dialog: all of it stands in the middle, below a title like
    that of the other dialogs."""
    title, gold = box.titleLabel, look.c()["gold"]
    for w in box.scrollWidget.children():
        if isinstance(w, QWidget) and w is not title:
            w.move(w.x() + 30, w.y())
    parts.title(title, "dialog")
    title.setStyleSheet(f"QLabel {{ color: {gold}; }}")
    title.setAlignment(Qt.AlignmentFlag.AlignCenter)
    title.setGeometry(0, 0, 392, 38)
    box.cancelButton.setText(tr("main.cancel"))


def _dress_dialog(box) -> None:
    from qfluentwidgets import ColorDialog, MessageBox, MessageBoxBase
    box.windowMask.setProperty("lookKeep", True)
    box.setMaskColor()
    if isinstance(box, ColorDialog):
        _dress_colours(box)
    elif isinstance(box, MessageBox):
        _dress_message(box)
    elif isinstance(box, MessageBoxBase):
        _dress_form(box)
    box.widget.setGraphicsEffect(None)
    _Band(box).show()


def _answers(box) -> None:
    """The buttons below a dialog: side by side in the middle, as wide as
    each other, and never as wide as the dialog."""
    row = box.buttonLayout
    for i in range(row.count()):
        row.setStretch(i, 0)
        b = row.itemAt(i).widget()
        if isinstance(b, QPushButton):
            b.setFixedHeight(36)
            b.setMinimumWidth(180)
            if b.text() == "Cancel":         # the library's own word
                b.setText(tr("main.cancel"))
    row.insertStretch(0, 1)
    row.addStretch(1)


def _first_label(layout) -> tuple[QLabel | None, object]:
    """What a dialog starts with, and the layout it is in."""
    item = layout.itemAt(0)
    if item is None:
        return None, layout
    if item.layout() is not None:
        return _first_label(item.layout())
    w = item.widget()
    return (w if isinstance(w, QLabel) else None), layout


def _dress_form(box) -> None:
    """A dialog with fields: its title and its buttons are those of a
    message."""
    from qfluentwidgets import StrongBodyLabel, SubtitleLabel, TitleLabel
    title, row = _first_label(box.viewLayout)
    if isinstance(title, (StrongBodyLabel, SubtitleLabel, TitleLabel)):
        # not through its class, that has a page's title in mind
        parts.title(title, "dialog")
        gold = QColor(look.c()["gold"])
        title.setTextColor(gold, gold)
        title.setWordWrap(True)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if row is not box.viewLayout:
            row.insertStretch(0, 1)
            title.setWordWrap(False)
    _answers(box)


def _dress_message(box) -> None:
    title, words = box.titleLabel, box.contentLabel
    parts.title(title, "dialog")
    title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    words.setAlignment(Qt.AlignmentFlag.AlignHCenter)
    _answers(box)
    tone = {"warning": "warn", "error": "bad"}.get(
        str(box.property("lookTone") or ""))
    high = 0
    if tone:
        box.textLayout.insertWidget(0, _Sign(tone, box.widget), 0,
                                    Qt.AlignmentFlag.AlignHCenter)
        high = 52
    title.ensurePolished()
    words.ensurePolished()
    high += title.sizeHint().height() + words.sizeHint().height() + 60 + 81
    wide = max(560, title.sizeHint().width() + 110,
               words.sizeHint().width() + 56)
    box.widget.setFixedSize(min(wide, box.width() - 40), high)


# ── focus ──────────────────────────────────────────────────────────────


class _FocusRing(QWidget):
    """A frame around what the keyboard is on, the same everywhere. It shows
    only when the keyboard put the focus there."""

    _ROOM = 4

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self._home, self._line, self._room = parent, [], self._ROOM
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.hide()

    def moved(self, _old: QWidget | None, now: QWidget | None) -> None:
        try:
            for w in self._line:
                w.removeEventFilter(self)
        except RuntimeError:                  # Qt deleted one of them
            pass
        self._line = []
        # a big one is a list or a page that scrolls: the frame lies inside
        big = now is not None and now.height() > 90 and \
            not now.property("lookPress")
        self._room = -1 if big else self._ROOM
        if now is None or now.isWindow() or big and (
                not isinstance(now, QAbstractScrollArea)
                or isinstance(now, (QTextEdit, QPlainTextEdit))) or \
                not now.window().testAttribute(
                    Qt.WidgetAttribute.WA_KeyboardFocusChange):
            self.setParent(self._home)
            self.hide()
            return
        w = now
        while w is not None and not w.isWindow():
            self._line.append(w)
            w.installEventFilter(self)
            w = w.parentWidget()
        if self.parentWidget() is not now.window():
            self.setParent(now.window())
        self._fit()

    def eventFilter(self, _o: QObject, e: QEvent) -> bool:
        if e.type() in (QEvent.Type.Move, QEvent.Type.Resize,
                        QEvent.Type.Show, QEvent.Type.Hide):
            self._fit()
        return False

    def _fit(self) -> None:
        if not self._line:
            return
        w, n = self._line[0], self._room
        try:
            if not w.isVisible() or w.visibleRegion().isEmpty():
                self.hide()
                return
            at = w.mapTo(w.window(), w.rect().topLeft())
        except RuntimeError:
            self._line = []
            self.hide()
            return
        self.setGeometry(QRect(at, w.size()).adjusted(-n, -n, n, n))
        self.show()
        self.raise_()

    def paintEvent(self, _e) -> None:
        p, t = QPainter(self), look.c()
        p.setRenderHint(_AA)
        r, rad = QRectF(self.rect()).adjusted(2, 2, -2, -2), 3
        p.setPen(QPen(QColor(t["ground"]), 4))
        p.drawRoundedRect(r, rad, rad)
        p.setPen(QPen(QColor(t["gold"]), T.FOCUS))
        p.drawRoundedRect(r, rad, rad)


def show_focus(win: QWidget) -> None:
    win._look_focus = _FocusRing(win)
    QApplication.instance().focusChanged.connect(win._look_focus.moved)


# ── an empty page ──────────────────────────────────────────────────────


class _Scene(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setFixedSize(620, 270)

    def paintEvent(self, _e) -> None:
        dpr = self.devicePixelRatioF()
        pm = art.picture(f"empty-{'dark' if isDarkTheme() else 'light'}.png",
                         round(620 * dpr), round(270 * dpr))
        QPainter(self).drawPixmap(QRectF(self.rect()), pm, QRectF(pm.rect()))


def empty_picture(card: QWidget, layout) -> None:
    title = layout.itemAt(0).widget()
    layout.setContentsMargins(24, 24, 24, 36)
    layout.insertWidget(0, _Scene(card), 0, Qt.AlignmentFlag.AlignHCenter)
    if isinstance(title, QLabel):
        parts.title(title, "empty")
