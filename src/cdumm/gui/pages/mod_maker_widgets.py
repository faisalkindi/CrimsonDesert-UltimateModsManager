"""The pieces of the mod maker's screen: colours, pictures loaded off the UI
thread, the virtual lists, and the cards the numbers are edited on.

``mod_maker_view`` puts them together. The cards are plain Qt widgets under
one stylesheet (a shop can have over 200 of them); the bars and buttons
around them are the app's Fluent ones.
"""
from __future__ import annotations

import logging
import re
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable

from PySide6.QtCore import (
    QAbstractListModel,
    QEvent,
    QModelIndex,
    QObject,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThread,
    QTimer,
    Signal,
)
from PySide6.QtGui import QColor, QFont, QImage, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    FluentIcon,
    ListItemDelegate,
    ListView,
    MessageBoxBase,
    SearchLineEdit,
    SmoothScrollArea,
    SubtitleLabel,
    SwitchButton,
    getFont,
    isDarkTheme,
)

from cdumm.engine import mod_maker_data as D
from cdumm.gui import accent, look
from cdumm.gui.look import parts
from cdumm.gui.page_texts import Wrapped, directed, start_aligned
from cdumm.i18n import is_rtl, tr

logger = logging.getLogger(__name__)

LIST_PIC, HEAD_PIC = 96, 192
_CARD_MIN, _GAP = 206, 12


# ── colours ────────────────────────────────────────────────────────────


def colours() -> dict[str, str]:
    """The page's colours in the current theme and accent."""
    if look.on():
        return look.page_colours()
    base, hover, _pressed = accent.accent_shades()
    shared = {"accent": base, "accent_hover": hover, "on_accent": accent.accent_fg()}
    if isDarkTheme():
        return shared | {
            "text": "#E8EAED", "dim": "#9AA3AF", "label": "#C5CBD3",
            "card": "#1D2128", "line": "#2F353F", "field": "#15181D",
            "well": "#0F1216", "button": "#2A2F38", "button_hover": "#343A45",
            "control": "#3A404B", "mark": "#E0A63C", "mark_text": "#FFD17A",
            "bad": "#E5675B", "bad_text": "#FF9B8F", "good": "#7FD08A",
            "dlc": "#8FB8F0",
            "bar": "#191D23", "hover": "rgba(255, 255, 255, 18)"}
    return shared | {
        "text": "#1A202C", "dim": "#5F6B7A", "label": "#3D4756",
        "card": "#FFFFFF", "line": "#DDE1E7", "field": "#FFFFFF",
        "well": "#EEF1F5", "button": "#F3F5F8", "button_hover": "#E6EAF0",
        "control": "#C6CDD7", "mark": "#D98A0B", "mark_text": "#8F5200",
        "bad": "#CF3B2E", "bad_text": "#B3261A", "good": "#1B7A35",
            "dlc": "#2A5DA8",
        "bar": "#FFFFFF", "hover": "rgba(0, 0, 0, 14)"}


_QSS = """
QLabel {{ background: transparent; color: {text}; }}
QLabel[mm="dim"] {{ color: {dim}; }}
QLabel[mm="label"] {{ color: {label}; }}
QLabel[mm="count"] {{ color: {mark_text}; }}
QLabel[mm="new"], QLabel[mm="good"] {{ color: {good}; }}
QLabel[mm="bad"] {{ color: {bad_text}; }}
QLabel[mm="dlc"] {{ color: {dlc}; border: 1px solid {dlc};
    border-radius: 4px; padding: 0 4px; }}
QLabel[mm="pic"] {{ background: {well}; border: 1px solid {line};
    border-radius: 6px; }}
QFrame[mm="card"] {{ background: {card}; border: 1px solid {line};
    border-radius: 9px; }}
QFrame[mm="card"][state="changed"] {{ border-color: {mark}; }}
QFrame[mm="card"][state="bad"] {{ border-color: {bad}; }}
QFrame[mm="add"] {{ background: transparent; border: 1px dashed {control};
    border-radius: 9px; }}
QFrame[mm="bar"] {{ background: {bar}; border: none;
    border-top: 1px solid {line}; }}
QFrame[mm="notice"] {{ background: {card}; border: 1px solid {line};
    border-radius: 8px; }}
QFrame[mm="side"] {{ background: transparent; border: none;
    border-{end}: 1px solid {line}; }}
QFrame[mm="rule"] {{ background: {line}; border: none; }}
QLineEdit[mm="number"] {{ background: {field}; color: {text};
    border: 1px solid {control}; border-radius: 6px; padding: 0 4px;
    selection-background-color: {accent};
    selection-color: {on_accent}; }}
QLineEdit[mm="number"][state="changed"] {{ border-color: {mark};
    color: {mark_text}; }}
QLineEdit[mm="number"]:focus {{ border: 2px solid {accent}; padding: 0 3px; }}
QLineEdit[mm="number"][state="bad"] {{ border: 1px solid {bad};
    color: {bad_text}; }}
QLineEdit[mm="number"]:disabled {{ color: {dim}; }}
QPushButton[mm] {{ background: {button}; color: {text};
    border: 1px solid {control}; border-radius: 6px; padding: 0 12px; }}
QPushButton[mm]:hover {{ background: {button_hover}; }}
QPushButton[mm]:focus {{ border: 2px solid {accent}; padding: 0 11px; }}
QPushButton[mm]:disabled {{ color: {dim}; }}
QPushButton[mm="step"], QPushButton[mm="step"]:focus {{ padding: 0; }}
QPushButton[mm="flat"] {{ background: transparent; }}
QPushButton[mm="flat"]:hover {{ background: {hover}; }}
QPushButton[mm="pill"] {{ border-radius: 16px; padding: 0 16px; }}
QPushButton[mm="pill"]:focus {{ border-radius: 16px; padding: 0 15px; }}
QPushButton[mm="pill"]:checked, QPushButton[mm="tab"]:checked {{
    background: {accent}; color: {on_accent}; border-color: {accent}; }}
QPushButton[mm="pill"]:checked:hover, QPushButton[mm="tab"]:checked:hover {{
    background: {accent_hover}; }}
QPushButton[mm="pill"]:checked:focus, QPushButton[mm="tab"]:checked:focus {{
    border-color: {text}; }}
"""


def stylesheet() -> str:
    return _QSS.format(**colours(), end="left" if is_rtl() else "right"
                       ) + look.page_qss()


def font(px: int, bold: bool = False) -> QFont:
    return getFont(look.at_least(px),
                   QFont.Weight.DemiBold if bold else QFont.Weight.Normal)


def mark(w: QWidget, name: str, value: str) -> None:
    """Set a property the stylesheet looks at, restyling ``w`` only when it
    changed."""
    if w.property(name) != value:
        w.setProperty(name, value)
        w.style().unpolish(w)
        w.style().polish(w)


class Words(Wrapped):
    """A label whose text starts where the page does, whatever letter it
    starts with; many names have a Latin one in every language."""

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        start_aligned(self)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.LayoutDirectionChange:
            start_aligned(self)


def label(text: str, kind: str = "", px: int = 13, *, bold: bool = False,
          wrap: bool = False, parent: QWidget | None = None) -> QLabel:
    out = Words(parent)
    out.setTextFormat(Qt.TextFormat.PlainText)
    out.setText(text)
    out.setFont(font(px, bold))
    out.setProperty("mm", kind)
    out.setWordWrap(wrap)
    return out


def dlc_mark() -> QLabel:
    """The small sign on what only comes with the DLC."""
    out = label(tr("maker.dlc_tag"), "dlc", 10, bold=True)
    out.setFixedHeight(16)
    out.setToolTip(tr("maker.comes_with_dlc"))
    out.setAccessibleName(tr("maker.comes_with_dlc"))
    out.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
    parts.badge(out)
    return out


def button(text: str, kind: str, height: int = 32, px: int = 14,
           parent: QWidget | None = None) -> QPushButton:
    out = QPushButton(text, parent)
    out.setProperty("mm", kind)
    out.setFixedHeight(height)
    out.setFont(font(px))
    out.setCursor(Qt.CursorShape.PointingHandCursor)
    return out


def breakable(name: str) -> str:
    """An internal name that a wrapping label can break in the middle."""
    return re.sub(r"([_,(;])", "\\1\u200b", name)


# ── threads ────────────────────────────────────────────────────────────


class Task(QThread):
    """One call on its own thread; ``result`` or ``error`` when finished."""

    progress = Signal(int, str)

    def __init__(self, work: Callable[[Task], object], parent: QObject):
        super().__init__(parent)
        self._work = work
        self._cancel = threading.Event()
        #: for another worker that waits for this one: Qt may have deleted
        #: the thread itself by then
        self.over = threading.Event()
        self.result: object = None
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            self.result = self._work(self)
        except Exception as e:  # noqa: BLE001 - the view says it
            self.error = e
        finally:
            self.over.set()

    def cancel(self) -> None:
        self._cancel.set()

    def cancelled(self) -> bool:
        return self._cancel.is_set()


class Pictures(QThread):
    """Item pictures, read on this thread and handed out as pixmaps. What
    was asked for last comes first, so scrolling shows what is on screen."""

    arrived = Signal(int, int)               # item key, size
    _read = Signal(int, int, object)         # QImage or None

    _WAITING, _KEPT = 80, 900

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._catalog: D.Catalog | None = None
        self._wanted: OrderedDict[tuple[int, int], None] = OrderedDict()
        self._wake = threading.Condition()
        self._ending = False
        self._kept: OrderedDict[tuple[int, int], QPixmap | None] = \
            OrderedDict()
        self._read.connect(self._keep, Qt.ConnectionType.QueuedConnection)

    def use(self, catalog: D.Catalog | None) -> None:
        with self._wake:
            self._catalog = catalog
            self._wanted.clear()
        self._kept.clear()
        if catalog is not None and not self.isRunning() and not self._ending:
            self.start(QThread.Priority.LowPriority)

    def get(self, item: int | None, size: int = LIST_PIC) -> QPixmap | None:
        """The picture if it is here; else it is fetched and ``arrived``
        says so."""
        if item is None:
            return None
        at = (item, size)
        if at in self._kept:
            self._kept.move_to_end(at)
            return self._kept[at]
        with self._wake:
            self._wanted[at] = None
            self._wanted.move_to_end(at)
            while len(self._wanted) > self._WAITING:
                self._wanted.popitem(last=False)
            self._wake.notify()
        return None

    def _keep(self, item: int, size: int, image: QImage | None) -> None:
        self._kept[(item, size)] = \
            QPixmap.fromImage(image) if image is not None else None
        while len(self._kept) > self._KEPT:
            self._kept.popitem(last=False)
        self.arrived.emit(item, size)

    def run(self) -> None:
        while True:
            with self._wake:
                while not self._wanted and not self._ending:
                    self._wake.wait()
                if self._ending:
                    return
                (item, size), _none = self._wanted.popitem()
                catalog = self._catalog
            image = None
            try:
                with D.stoppable(lambda: self._ending):
                    png = catalog.picture(item, size) if catalog else None
                if png:
                    image = QImage.fromData(png)
            except Exception as e:  # noqa: BLE001 - only a picture
                logger.debug("mod maker: picture of %s: %s", item, e)
            with self._wake:
                current = catalog is self._catalog
            if current:
                self._read.emit(item, size, image)

    def end(self) -> None:
        with self._wake:
            self._ending = True
            self._wanted.clear()
            self._wake.notify_all()
        if self.isRunning():                # somebody waits for it now
            self.setPriority(QThread.Priority.NormalPriority)


def scaled(pic: QPixmap, side: int, ratio: float) -> QPixmap:
    """``pic`` at most ``side`` points a side on a screen of ``ratio``."""
    px = max(1, round(side * ratio))
    out = pic if max(pic.width(), pic.height()) <= px else pic.scaled(
        px, px, Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation)
    out = QPixmap(out)
    out.setDevicePixelRatio(max(ratio, max(out.width(), out.height()) / side)
                            if out.width() else ratio)
    return out


_ICONS = {D.SHOPS: FluentIcon.SHOPPING_CART, "characterinfo":
          FluentIcon.PEOPLE, "knowledgeinfo": FluentIcon.BOOK_SHELF,
          "knowledgegroupinfo": FluentIcon.BOOK_SHELF,
          "gimmickinfo": FluentIcon.HOME, "sublevelinfo": FluentIcon.FLAG,
          "gameplayvariableinfo": FluentIcon.FLAG,
          "globalgameevent": FluentIcon.FLAG}


def stand_in(c: D.Card) -> str:
    """What to draw for a row without a picture (``draw_stand_in``)."""
    thing = D.THINGS.get(c.tag)
    known = thing is not None and (c.internal or not c.raw_key)
    return thing.table if thing is not None and known else ""


def draw_stand_in(p: QPainter, kind: str, r: QRectF) -> None:
    """What stands where there is no picture: a cart for a shop, a parcel
    for a drop list, a sign for what isn't an item (:func:`stand_in`), a
    ``?`` for anything else."""
    colour = QColor(colours()["dim"])
    if kind in _ICONS:
        side = min(r.width(), r.height()) * 0.44
        at = QRectF(0, 0, side, side)
        at.moveCenter(r.center())
        _ICONS[kind].icon(color=colour).paint(p, at.toRect())
        return
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    if kind == D.LOOT:
        s = min(r.width(), r.height()) * 0.2
        c = r.center()
        pen = QPen(colour, max(1.3, s / 7))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(QRectF(c.x() - s, c.y() - s * 0.15, 2 * s, 1.25 * s))
        p.drawRect(QRectF(c.x() - 1.2 * s, c.y() - s * 0.65, 2.4 * s, s / 2))
        p.drawLine(QPointF(c.x(), c.y() - s * 0.65),
                   QPointF(c.x(), c.y() + s * 1.1))
        p.drawEllipse(QPointF(c.x() - s * 0.42, c.y() - s * 0.92),
                      s * 0.4, s * 0.27)
        p.drawEllipse(QPointF(c.x() + s * 0.42, c.y() - s * 0.92),
                      s * 0.4, s * 0.27)
    else:
        p.setPen(colour)
        p.setFont(font(max(12, int(r.height() * 0.4))))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, "?")
    p.restore()


class PictureBox(QLabel):
    """A framed item picture."""

    def __init__(self, side: int, pictures: Pictures, item: int | None,
                 stand_in: str = "", parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("mm", "pic")
        self.setFixedSize(side, side)
        self._size = LIST_PIC if side <= 48 else HEAD_PIC
        self._item = item
        self._stand_in = stand_in
        self._pictures = pictures
        self._pic: QPixmap | None = None
        pictures.arrived.connect(self._arrived)
        self._ask()

    def _ask(self) -> None:
        self._pic = self._pictures.get(self._item, self._size)

    def _arrived(self, item: int, size: int) -> None:
        if (item, size) == (self._item, self._size):
            self._ask()
            self.update()

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        if self._pic is None:
            # asks again for one dropped from a long queue
            self._ask()
        if self._pic is None:
            draw_stand_in(p, self._stand_in, QRectF(self.rect()))
        else:
            draw_picture(p, self._pic, self.rect(), self.width() - 6)
        p.end()


def draw_picture(p: QPainter, pic: QPixmap, box: QRect, side: int) -> None:
    ratio = p.device().devicePixelRatioF()
    out = scaled(pic, side, ratio)
    size = out.deviceIndependentSize()
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    p.drawPixmap(QPointF(box.x() + (box.width() - size.width()) / 2,
                         box.y() + (box.height() - size.height()) / 2), out)


# ── the lists ──────────────────────────────────────────────────────────


class EntryModel(QAbstractListModel):
    """The entries of a kind that match the search."""

    EntryRole = Qt.ItemDataRole.UserRole + 1

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._rows: list[D.Entry] = []
        self._at: dict[int, int] = {}
        self._changed: set[int] = set()

    def show(self, entries: Iterable[D.Entry], changed: set[int]) -> None:
        self.beginResetModel()
        self._rows = list(entries)
        self._at = {e.key: i for i, e in enumerate(self._rows)}
        self._changed = set(changed)
        self.endResetModel()

    def renew(self, entries: Iterable[D.Entry]) -> None:
        """New words for entries that are listed; the list stays put."""
        for e in entries:
            row = self._at.get(e.key)
            if row is not None and self._rows[row] != e:
                self._rows[row] = e
                i = self.index(row)
                self.dataChanged.emit(i, i)

    def set_changed(self, changed: set[int]) -> None:
        """Mark the entries the user changed."""
        for key in self._changed ^ changed:
            row = self._at.get(key)
            if row is not None:
                i = self.index(row)
                self.dataChanged.emit(i, i)
        self._changed = set(changed)

    def is_changed(self, key: int) -> bool:
        return key in self._changed

    def keys(self) -> list[int]:
        return [e.key for e in self._rows]

    def index_of(self, key: int | None) -> QModelIndex:
        row = self._at.get(key) if key is not None else None
        return self.index(row) if row is not None else QModelIndex()

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        return 0 if parent is not None and parent.isValid() \
            else len(self._rows)

    def data(self, index: QModelIndex, role: int = 0):
        if not index.isValid():
            return None
        e = self._rows[index.row()]
        if role == self.EntryRole:
            return e
        if role == Qt.ItemDataRole.DisplayRole:
            return e.title
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{e.title}\n{e.internal}" + (
                f"\n{tr('maker.comes_with_dlc')}" if e.dlc else "")
        if role == Qt.ItemDataRole.AccessibleTextRole:
            name = f"{e.title}, {e.internal}"
            if e.dlc:
                name = tr("maker.said_with_dlc", name=name)
            if e.tag:
                name += f", {e.tag.lower()}"
            if e.key in self._changed:
                name = tr("maker.said_changed", name=name)
            return name
        return None


class EntryDelegate(ListItemDelegate):
    """Picture, real name, and the internal name under it."""

    HEIGHT = 58

    def __init__(self, parent: ListView, pictures: Pictures):
        super().__init__(parent)
        self._pictures = pictures

    def sizeHint(self, option, index) -> QSize:
        return QSize(100, self.HEIGHT)

    def paint(self, p: QPainter, option, index) -> None:
        e: D.Entry = index.data(EntryModel.EntryRole)
        c = colours()

        def place(at: QRect) -> QRect:
            """``at``, on the other side for a right-to-left language."""
            return QStyle.visualRect(option.direction, option.rect, at)
        p.save()
        p.setLayoutDirection(option.direction)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = option.rect.adjusted(2, 2, -10, -2)
        whole = place(r)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        if chosen and look.on():
            look.picked_row(p, whole)
            chosen = False                  # its texts keep their colours
        elif chosen:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["accent"]))
            p.drawRoundedRect(whole, 6, 6)
        elif index.row() == self.hoverRow:
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(look.hover() if look.on() else
                       QColor(255, 255, 255, 16) if isDarkTheme()
                       else QColor(0, 0, 0, 12))
            p.drawRoundedRect(whole, look.corner(6), look.corner(6))
        box = QRect(r.x() + 6, r.y() + (r.height() - 42) // 2, 42, 42)
        x = box.right() + 11
        box = place(box)
        p.setPen(QColor(c["line"]))
        p.setBrush(QColor(c["well"]))
        p.drawRoundedRect(QRectF(box).adjusted(.5, .5, -.5, -.5),
                          look.corner(6), look.corner(6))
        pic = self._pictures.get(e.item_key)
        if pic is not None:
            draw_picture(p, pic, box, 36)
        else:
            draw_stand_in(p, e.kind, QRectF(box))
        right = r.right() - 8
        if index.model().is_changed(e.key):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["on_accent"] if chosen else c["mark"]))
            p.drawEllipse(place(QRect(right - 7, r.center().y() - 3, 8, 8)))
            right -= 14
        mid = r.center().y() + 1
        for said, colour in ((e.tag, "good"),
                             (tr("maker.dlc_tag") if e.dlc else "", "dlc")):
            if not said:
                continue
            p.setFont(font(10, True))
            wide = max(30, p.fontMetrics().horizontalAdvance(said) + 9)
            tag = place(QRect(right - wide, mid - 17, wide, 16))
            p.setPen(QColor(c["on_accent"] if chosen else c[colour]))
            p.setBrush(Qt.BrushStyle.NoBrush)
            if look.on():                    # a sign before it, no box
                parts.sign(p, place(QRect(right - wide - 13, mid - 17,
                                          12, 16)), c[colour])
            else:
                p.drawRoundedRect(QRectF(tag).adjusted(.5, .5, -.5, -.5),
                                  look.corner(4), look.corner(4))
            p.drawText(tag, Qt.AlignmentFlag.AlignCenter, said)
            wide += 13 * look.on()
            right -= wide + 8
        width = right - x
        for text, px, bold, top, colour in (
                (e.title, 13, True, mid - 19, "text"),
                (e.internal, 12, False, mid, "dim")):
            p.setFont(font(px, bold))
            pen = QColor(c["on_accent"] if chosen else c[colour])
            if chosen and not bold:
                pen.setAlpha(205)
            p.setPen(pen)
            p.drawText(place(QRect(x, top, width, 19)),
                       Qt.AlignmentFlag.AlignVCenter
                       | Qt.AlignmentFlag.AlignLeft,
                       p.fontMetrics().elidedText(
                           text, Qt.TextElideMode.ElideRight, width))
        p.restore()


class EntryList(ListView):
    """A virtual list of :class:`EntryModel` rows."""

    chosen = Signal(int)

    def __init__(self, pictures: Pictures, name: str,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._selecting = False
        self.entries = self._make_model()
        self.setModel(self.entries)
        self.setItemDelegate(EntryDelegate(self, pictures))
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(self.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setEditTriggers(self.EditTrigger.NoEditTriggers)
        self.setAccessibleName(name)
        self.selectionModel().currentChanged.connect(self._moved)
        pictures.arrived.connect(self._arrived)

    def _make_model(self) -> EntryModel:
        return EntryModel(self)

    def _arrived(self, _item: int, size: int) -> None:
        if size == LIST_PIC:
            self.viewport().update()

    def _moved(self, now: QModelIndex, _before: QModelIndex) -> None:
        e = now.data(EntryModel.EntryRole) if now.isValid() else None
        if e is not None and not self._selecting:
            self.chosen.emit(e.key)

    def select(self, key: int | None) -> None:
        """Show ``key`` as the chosen one, without saying ``chosen``."""
        i = self.entries.index_of(key)
        self._selecting = True
        self.clearSelection()
        self.setCurrentIndex(i)
        self._selecting = False
        if i.isValid():
            self.scrollTo(i)
        self.viewport().update()

    def current_key(self) -> int | None:
        e = self.currentIndex().data(EntryModel.EntryRole)
        return e.key if e is not None else None


# ── numbers ────────────────────────────────────────────────────────────


class NumberField(QWidget):
    """A setting: its label, its original, and - [ number ] +."""

    #: the text to set, once it is one the setting takes
    typed = Signal(str)
    stepped = Signal(int)
    #: the field no longer holds something that isn't taken
    settled = Signal()

    def __init__(self, s: D.Setting, thing: str, *, title: bool = True,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self._s = s
        # typing "20" over 5 passes through "2": the fewest and the most
        # move each other, so those two wait until the typing is done
        self._live = s.name not in ("fewest", "most")
        self._typing = False
        #: what the field held before the typing going on, "" when none is
        self._before = ""
        self.bad = ""
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(4)
        #: what a message calls it
        self.label = s.label if title is False else f"{s.label} ({thing})"
        name = s.label + (f" ({s.unit_text})" if s.unit and s.unit != "%"
                          else " %" if s.unit else "")
        top = QHBoxLayout()
        top.setSpacing(6)
        self.name = label(name if title else "", "label", 12)
        self.original = label("", "dim", 12)
        top.addWidget(self.name)
        top.addStretch(1)
        top.addWidget(self.original)
        col.addLayout(top)
        #: the line of the number, where more may be put
        self.row = row = QHBoxLayout()
        row.setSpacing(5)
        self.less = button("\u2212", "step", 32, 17)
        self.more = button("+", "step", 32, 17)
        self.edit = QLineEdit()
        self.edit.setProperty("mm", "number")
        self.edit.setFixedHeight(32)
        self.edit.setMinimumWidth(50)
        self.edit.setFont(font(14))
        self.edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.edit.setMaxLength(24)
        for b, n, verb in ((self.less, -1, tr("maker.less")),
                           (self.more, 1, tr("maker.more"))):
            b.setFixedWidth(34)
            b.setAutoRepeat(True)
            b.setAutoRepeatDelay(400)
            b.setAutoRepeatInterval(60)
            b.setAccessibleName(tr("maker.action_on", action=verb,
                                   what=f"{name}, {thing}"))
            b.clicked.connect(lambda _c=False, n=n: self._step(n))
        self.edit.setAccessibleName(f"{name}, {thing}")
        row.addWidget(self.less)
        row.addWidget(self.edit, 1)
        row.addWidget(self.more)
        col.addLayout(row)
        self.message = label("", "bad", 12, wrap=True)
        self.message.hide()
        col.addWidget(self.message)
        self.edit.textEdited.connect(self._edited)
        self.edit.editingFinished.connect(self.finish)
        self.show_setting(s)

    def show_setting(self, s: D.Setting) -> None:
        """Show ``s``, but leave what is being typed alone."""
        moved = s.value != self._s.value
        self._s = s
        self.original.setText(
            tr("maker.original", value=s.original_text)
            if s.original is not None else "")
        tip = D.range_text(s)
        self.edit.setToolTip(tip)
        self.edit.setAccessibleDescription(
            " ".join(filter(None, (self.original.text(), tip))))
        self.less.setEnabled(s.value == s.unset or s.value > s.lo)
        self.more.setEnabled(s.value == s.unset or s.value < s.hi)
        if self._typing or (self.bad and not moved):
            return
        self.bad = ""
        self.edit.setText(s.text)
        self._style()

    def _style(self) -> None:
        mark(self.edit, "state", "bad" if self.bad else
             "changed" if self._s.changed else "")
        self.message.setText(self.bad)
        if self.message.isHidden() == bool(self.bad):
            self.message.setVisible(bool(self.bad))
            self.settled.emit()

    def _edited(self, text: str) -> None:
        self._before = self._before or self._s.text
        try:
            value = D.parse_text(self._s, text)
        except D.BadValue as e:
            self.bad = str(e)
            self._style()
            # not left at what was half typed before it
            self._say_typed(self._before)
            return
        self.bad = ""
        self._style()
        mark(self.edit, "state",
             "changed" if value != self._s.original else "")
        self._say_typed(text)

    def _say_typed(self, text: str) -> None:
        if self._live and text != self._s.text:
            self._typing = True
            try:
                self.typed.emit(text)
            finally:
                self._typing = False

    def _step(self, n: int) -> None:
        self.finish()
        if self.bad:
            self.bad = ""
            self.edit.setText(self._s.text)
            self._style()
        self._before = ""
        self.stepped.emit(n)

    def finish(self) -> bool:
        """Take what was typed. False when it isn't taken; it stays there
        with the reason under it."""
        text = self.edit.text()
        if self.bad:
            return False
        self._before = ""
        if text != self._s.text:
            self.typed.emit(text)
            self.edit.setText(self._s.text)
            self._style()
        return True


class SwitchField(QWidget):
    """An on/off setting."""

    switched = Signal(int)
    settled = Signal()

    def __init__(self, s: D.Setting, thing: str, *, title: bool = True,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.bad = ""
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.switch = SwitchButton()
        self.switch.setOnText(tr("maker.on"))
        self.switch.setOffText(tr("maker.off"))
        self.switch.setAccessibleName(f"{s.label}, {thing}")
        self.original = label("", "dim", 12)
        row.addWidget(self.switch)
        row.addStretch(1)
        row.addWidget(self.original)
        self.setFixedHeight(32)
        self.show_setting(s)
        self.switch.checkedChanged.connect(
            lambda on: self.switched.emit(int(on)))

    def show_setting(self, s: D.Setting) -> None:
        self.original.setText(tr("maker.original", value=s.original_text))
        was = self.switch.blockSignals(True)
        self.switch.setChecked(bool(s.value))
        self.switch.blockSignals(was)

    def finish(self) -> bool:
        return True


# ── cards ──────────────────────────────────────────────────────────────


class SettingCard(QFrame):
    """One setting of an item on a card of its own."""

    resized = Signal()

    def __init__(self, s: D.Setting, thing: str,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("mm", "card")
        self.key = s.name
        col = QVBoxLayout(self)
        col.setContentsMargins(12, 11, 12, 12)
        col.setSpacing(3)
        unit = f" ({s.unit_text})" if s.unit else ""
        col.addWidget(label(s.label + unit, "", 13, bold=True, wrap=True))
        self.hint = label(s.hint, "dim", 12, wrap=True)
        if not s.hint:
            self.hint.hide()
        col.addWidget(self.hint)
        col.addStretch(1)
        self.field: NumberField | SwitchField = (
            SwitchField if s.kind == "switch" else NumberField)(
                s, thing, title=False)
        self.fields = {s.name: self.field}
        self.field.settled.connect(self.resized)
        self.why = label("", "bad", 12, wrap=True)
        self.why.hide()
        col.addWidget(self.field)
        col.addWidget(self.why)
        self.show_setting(s)

    def show_setting(self, s: D.Setting, why: str = "") -> None:
        self.field.show_setting(s)
        if self.hint.text() != s.hint:
            self.hint.setText(s.hint)
            self.hint.setVisible(bool(s.hint))
            self.resized.emit()
        _say_why(self, why)
        mark(self, "state", "bad" if why else
             "changed" if s.changed else "")


def _say_why(card, why: str) -> None:
    if card.why.text() != why:
        card.why.setText(why)
        card.why.setVisible(bool(why))
        card.resized.emit()


class RowCard(QFrame):
    """Something a shop has, or a drop."""

    resized = Signal()
    remove = Signal()
    restore = Signal()

    def __init__(self, c: D.Card, pictures: Pictures,
                 parent: QWidget | None = None):
        super().__init__(parent)
        self.setProperty("mm", "card")
        self.key = c.id
        self._removed = False
        self.setAccessibleName(c.title)
        col = QVBoxLayout(self)
        col.setContentsMargins(11, 11, 11, 11)
        col.setSpacing(10)
        top = QHBoxLayout()
        top.setSpacing(10)
        top.addWidget(PictureBox(44, pictures, c.picture, stand_in(c)), 0,
                      Qt.AlignmentFlag.AlignVCenter)
        words = QVBoxLayout()
        words.setSpacing(1)
        words.addStretch(1)
        self.name = label(directed(c.title), "", 13, bold=True, wrap=True)
        self.name.setToolTip("\n".join(filter(None, (
            c.title, c.subtitle if c.is_item else c.internal))))
        words.addWidget(self.name)
        if not c.is_item:
            words.addWidget(label(c.subtitle, "dim", 11, wrap=True))
        self.internal = label("", "dim", 11, wrap=True)
        self.internal.hide()
        words.addWidget(self.internal)
        self.tag = label("", "new", 11)
        self.tag.hide()
        if c.dlc:
            self.setAccessibleName(
                tr("maker.said_with_dlc", name=c.title))
            tags = QHBoxLayout()
            tags.setContentsMargins(0, 2, 0, 0)
            tags.setSpacing(7)
            tags.addWidget(dlc_mark())
            tags.addWidget(self.tag)
            tags.addStretch(1)
            words.addLayout(tags)
        else:
            words.addWidget(self.tag)
        words.addStretch(1)
        top.addLayout(words, 1)
        col.addLayout(top)
        self.fields: dict[str, NumberField] = {}
        for s in c.settings:
            f = NumberField(s, c.title)
            f.settled.connect(self.resized)
            self.fields[s.name] = f
            col.addWidget(f)
        self.why = label("", "bad", 12, wrap=True)
        self.why.hide()
        col.addWidget(self.why)
        col.addStretch(1)
        self.away = button(tr("maker.remove"), "flat", 28, 12)
        self.away.setEnabled(c.removable)
        self.away.clicked.connect(
            lambda: (self.restore if self._removed else self.remove).emit())
        col.addWidget(self.away)
        self.show_card(c)

    def show_card(self, c: D.Card, why: str = "", internal: str = "") -> None:
        """``internal``: the game's own name, when another card has the
        same title."""
        for s in c.settings:
            f = self.fields[s.name]
            f.show_setting(s)
            f.setEnabled(not c.removed)
        if self.internal.text() != breakable(internal):
            self.internal.setText(breakable(internal))
            self.internal.setVisible(bool(internal))
            self.resized.emit()
        self._removed = c.removed
        tag = tr("maker.tag_new") if c.added else \
            tr("maker.tag_removed") if c.removed else ""
        self.tag.setText(tag)
        self.tag.setVisible(bool(tag))
        mark(self.tag, "mm", "bad" if c.removed else "new")
        f = self.name.font()
        if f.strikeOut() != c.removed:
            f.setStrikeOut(c.removed)
            self.name.setFont(f)
        self.away.setText(tr("maker.put_back") if c.removed
                          else tr("maker.remove"))
        self.away.setAccessibleName(tr(
            "maker.action_on", action=self.away.text(), what=c.title))
        _say_why(self, why)
        mark(self, "state", "bad" if why else
             "changed" if c.changed else "")


class CardGrid(QWidget):
    """Cards in as many equal columns as fit, a row's cards as tall as its
    tallest."""

    def __init__(self, parent: QWidget | None = None, *,
                 card_min: int = _CARD_MIN):
        super().__init__(parent)
        self._min = card_min
        self.cards: list[QFrame] = []
        self._again = QTimer(self)
        self._again.setSingleShot(True)
        self._again.setInterval(0)
        self._again.timeout.connect(self.place)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)

    def add(self, card: QFrame) -> None:
        """Take in a card made as a child of this grid."""
        self.cards.append(card)
        card.resized.connect(self._again.start)
        self._again.start()             # shown once it has its place

    def drop(self, card: QFrame) -> None:
        self.cards.remove(card)
        card.hide()
        card.deleteLater()
        self._again.start()

    def later(self) -> None:
        self._again.start()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self.place()

    def place(self) -> None:
        width = self.width()
        n = max(1, (width + _GAP) // (self._min + _GAP))
        w = (width - _GAP * (n - 1)) // n
        y = 0
        for i in range(0, len(self.cards), n):
            row = self.cards[i:i + n]
            h = 0
            for card in row:
                card.show()
                card.layout().activate()
                h = max(h, card.heightForWidth(w) if card.hasHeightForWidth()
                        else card.sizeHint().height())
            for j, card in enumerate(row):
                x = j * (w + _GAP)
                card.setGeometry(width - w - x if self.isRightToLeft() else x,
                                 y, w, h)
            y += h + _GAP
        self.setFixedHeight(max(0, y - _GAP))


# ── one record ─────────────────────────────────────────────────────────


class RecordEditor(SmoothScrollArea):
    """The right side: one item, shop or drop list as cards."""

    set_text = Signal(str, str, str)         # card id, setting, text
    set_value = Signal(str, str, int)
    stepped = Signal(str, str, int)
    removed = Signal(str)
    restored = Signal(str)
    add_asked = Signal()
    pressed = Signal(str)                    # a section's button: its title

    #: cards made at once; the rest follow while the page stays usable
    _FIRST, _BATCH = 24, 8

    def __init__(self, pictures: Pictures, parent: QWidget | None = None):
        super().__init__(parent)
        self._pictures = pictures
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        # Records take turns in this one: giving the scroll area another
        # widget would restyle all of the old one first.
        self._holder = QWidget()
        holder = QVBoxLayout(self._holder)
        holder.setContentsMargins(0, 0, 0, 0)
        self._page: QWidget | None = None
        self.setWidget(self._holder)
        self.enableTransparentBackground()
        self._holder.setObjectName("makerHolder")
        self._holder.setStyleSheet("#makerHolder { background: transparent; }")
        self.model: D.RecordModel | None = None
        self._why: dict[tuple[str, str], str] = {}
        self._cards: dict[str, RowCard] = {}
        self._settings: dict[str, SettingCard] = {}
        self._buttons: dict[str, QPushButton] = {}
        self._grids: dict[str, CardGrid] = {}
        self._waiting: list[tuple[str, D.Card]] = []
        self._more: CardGrid | None = None
        self._more_button: QPushButton | None = None
        self._more_box: QWidget | None = None
        self._goto: tuple[str, bool] | None = None
        self._more_open = False
        self._fill = QTimer(self)
        self._fill.setInterval(0)
        self._fill.timeout.connect(self._fill_some)
        self.show_hint("")

    # -- building -------------------------------------------------------

    def _fresh(self) -> QVBoxLayout:
        self._fill.stop()
        self._waiting.clear()
        self._cards, self._settings, self._grids = {}, {}, {}
        self._buttons = {}
        self._sec_notes: dict[str, QVBoxLayout] = {}
        self._more = self._more_button = None
        # not deleted here: an edit on one of its own cards can lead here
        if self._page is not None:
            self._holder.layout().removeWidget(self._page)
            self._page.hide()
            self._page.deleteLater()
        self._page = page = QWidget(self._holder)
        # a click beside the cards takes the focus, so typing is finished
        page.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        page.setObjectName("makerRecord")
        page.setStyleSheet("#makerRecord { background: transparent; }")
        col = QVBoxLayout(page)
        col.setContentsMargins(22, 16, 22, 22)
        col.setSpacing(0)
        self._holder.layout().addWidget(page)
        page.show()
        self.verticalScrollBar().setValue(0)
        return col

    def show_hint(self, text: str) -> None:
        """No record: say what to do instead."""
        self.model = None
        col = self._fresh()
        col.addStretch(1)
        lb = label(text, "dim", 14, wrap=True)
        lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
        if text:
            parts.nothing(lb)
        col.addWidget(lb)
        col.addStretch(2)

    def show_record(self, m: D.RecordModel,
                    why: dict[tuple[str, str], str]) -> None:
        self.model, self._why = m, why
        self._goto = None
        col = self._fresh()
        self._head(col, m)
        self._notes = QVBoxLayout()
        self._notes.setSpacing(0)
        col.addLayout(self._notes)
        for note in m.notes:
            self._add_note(note)
        if m.kind == D.ITEMS:
            self._item(col, m)
        else:
            self._rows(col, m)
        col.addStretch(1)

    def _head(self, col: QVBoxLayout, m: D.RecordModel) -> None:
        """The picture and the names."""
        head = QHBoxLayout()
        head.setSpacing(14)
        head.addWidget(PictureBox(68, self._pictures, m.item_key, m.kind))
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addStretch(1)
        name = label(directed(m.title), "", 20, bold=True, wrap=True)
        parts.title(name)
        words.addWidget(name)
        internal = label(breakable(m.internal), "dim", 12, wrap=True)
        words.addWidget(internal)
        if m.dlc:
            # its own row: a widget of a fixed width would hold the words
            # beside it to that width
            tags = QHBoxLayout()
            tags.setContentsMargins(0, 3, 0, 0)
            tags.addWidget(dlc_mark())
            tags.addStretch(1)
            words.addLayout(tags)
        words.addStretch(1)
        head.addLayout(words, 1)
        if m.can_add:
            add = button(tr("maker.add_item"), "plain", 34)
            add.clicked.connect(self.add_asked)
            head.addWidget(add, 0, Qt.AlignmentFlag.AlignVCenter)
        col.addLayout(head)

    def _add_note(self, text: str) -> None:
        lb = label(text, "dim", 12, wrap=True)
        lb.setContentsMargins(0, 10, 0, 0)
        self._notes.addWidget(lb)

    def _renew_notes(self, m: D.RecordModel) -> None:
        """The notes under the names, as they are after an edit."""
        while self._notes.count() > len(m.notes):
            lb = self._notes.takeAt(self._notes.count() - 1).widget()
            lb.hide()
            lb.deleteLater()
        for i, note in enumerate(m.notes):
            if i == self._notes.count():
                self._add_note(note)
            else:
                self._notes.itemAt(i).widget().setText(note)

    def _heading(self, col: QVBoxLayout, text: str) -> None:
        col.addSpacing(18)
        title = label(text, "label", 14, bold=True, wrap=True)
        if not text.endswith((".", "\u3002")):    # that is a sentence
            parts.headline(title)
        col.addWidget(title)
        col.addSpacing(10)

    def _item(self, col: QVBoxLayout, m: D.RecordModel) -> None:
        self._heading(col, m.sections[0].title)
        grid = CardGrid(card_min=230)
        col.addWidget(grid)
        for s in m.cards[0].settings:
            self._setting_card(grid, s)
        for sec in m.sections[1:]:
            self._more_section(col, sec)
        if not m.more:
            return
        col.addSpacing(18)
        row = QHBoxLayout()
        self._more_button = button("", "plain", 34)
        self._more_button.clicked.connect(
            lambda: self.open_more(not self._more_open))
        row.addWidget(self._more_button)
        row.addStretch(1)
        col.addLayout(row)
        self._more_box = QWidget()
        box = QVBoxLayout(self._more_box)
        box.setContentsMargins(0, 10, 0, 0)
        box.setSpacing(12)
        box.addWidget(label(tr("maker.more_settings_note"), "dim", 12,
                            wrap=True))
        self._more = CardGrid(card_min=230)
        box.addWidget(self._more)
        col.addWidget(self._more_box)
        self.open_more(self._more_open)

    def _more_section(self, col: QVBoxLayout, sec: D.Section) -> None:
        """Another section of an item. The names of its settings are only
        there once in the whole record."""
        col.addSpacing(18)
        head = QHBoxLayout()
        head.setSpacing(12)
        title = label(sec.title, "label", 14, bold=True, wrap=not sec.button)
        head.addWidget(title, 0 if sec.button else 1)
        if sec.button:
            b = self._buttons[sec.title] = button(sec.button, "plain", 32, 13)
            b.setAccessibleName(f"{sec.button}, {sec.title}")
            b.setEnabled(sec.button_on)
            b.clicked.connect(lambda: self.pressed.emit(sec.title))
            head.addWidget(b)
            head.addStretch(1)      # beside its title, however wide it is
        col.addLayout(head)
        notes = self._sec_notes[sec.title] = QVBoxLayout()
        notes.setSpacing(5)
        notes.setContentsMargins(0, 5, 0, 0)
        col.addLayout(notes)
        self._say_notes(sec)
        col.addSpacing(10)
        if not sec.cards:
            return
        grid = CardGrid(card_min=230)
        col.addWidget(grid)
        for c in sec.cards:
            for s in c.settings:
                self._setting_card(grid, s, c)

    def _say_notes(self, sec: D.Section) -> None:
        """The notes under the title of a section, as they are now."""
        notes = self._sec_notes[sec.title]
        while notes.count() > len(sec.notes):
            lb = notes.takeAt(notes.count() - 1).widget()
            lb.hide()
            lb.deleteLater()
        for i, note in enumerate(sec.notes):
            if i == notes.count():
                notes.addWidget(label(note, "dim", 12, wrap=True))
            elif notes.itemAt(i).widget().text() != note:
                notes.itemAt(i).widget().setText(note)

    def _setting_card(self, grid: CardGrid, s: D.Setting,
                      of: D.Card | None = None) -> None:
        assert self.model is not None
        thing, card_id = (self.model.title, D.ITEM_CARD) if of is None \
            else (of.title, of.id)
        card = SettingCard(s, thing, grid)
        card.show_setting(s, self._why.get((card_id, s.name), ""))
        self._wire(card, card_id)
        self._settings[s.name] = card
        grid.add(card)

    def open_more(self, on: bool) -> None:
        """Show or hide an item's remaining settings."""
        self._more_open = on
        m = self.model
        if self._more is None or self._more_button is None or m is None:
            return
        n = sum(s.changed for s in m.more)
        self._more_button.setText(
            tr("maker.more_settings_hide") if on else
            tr("maker.more_settings_changed", n=len(m.more), changed=n) if n
            else tr("maker.more_settings", n=len(m.more)))
        if on and not self._more.cards:
            for s in m.more:
                self._setting_card(self._more, s)
        self._more_box.setVisible(on)

    def _rows(self, col: QVBoxLayout, m: D.RecordModel) -> None:
        self._col = col                      # the page's, while it is up
        for sec in m.sections:
            self._section(sec)
        box = QFrame()
        box.setProperty("mm", "add")
        row = QHBoxLayout(box)
        row.setContentsMargins(14, 12, 14, 12)
        add = button(tr("maker.add_item_dots"), "plain", 34)
        add.clicked.connect(self.add_asked)
        row.addWidget(add)
        row.addWidget(label(
            tr("maker.add_to_shop") if m.kind == D.SHOPS else
            tr("maker.add_to_list"), "dim", 12, wrap=True), 1)
        col.addSpacing(14)
        col.addWidget(box)
        self._fill_some(self._FIRST)
        if self._waiting:
            self._fill.start()

    def _section(self, sec: D.Section) -> None:
        self._heading(self._col, sec.title)
        grid = CardGrid()
        self._grids[sec.side] = grid
        self._col.addWidget(grid)
        self._waiting += [(sec.side, c) for c in sec.cards]
        if not sec.cards:
            grid.setFixedHeight(0)

    def _fill_some(self, n: int = 0) -> None:
        for _i in range(n or self._BATCH):
            if not self._waiting:
                break
            self._row_card(*self._waiting.pop(0))
        if not n:
            # placed before anything is drawn, so no card or what follows
            # them is on top of another
            for g in self._grids.values():
                g.place()
            self._page.layout().activate()
        if not self._waiting:
            self._fill.stop()
            if self._goto is not None:
                self._go_there()

    def _row_card(self, side: str, c: D.Card) -> None:
        card = RowCard(c, self._pictures, self._grids[side])
        assert self.model is not None
        card.show_card(c, self._why.get((c.id, ""), ""),
                       self.model.told_apart(c))
        self._wire(card, c.id)
        card.remove.connect(lambda i=c.id: self.removed.emit(i))
        card.restore.connect(lambda i=c.id: self.restored.emit(i))
        self._cards[c.id] = card
        self._grids[side].add(card)

    def _wire(self, card, card_id: str) -> None:
        for name, f in card.fields.items():
            at = (card_id, name)
            if isinstance(f, SwitchField):
                f.switched.connect(
                    lambda on, at=at: self.set_value.emit(*at, on))
            else:
                f.typed.connect(lambda t, at=at: self.set_text.emit(*at, t))
                f.stepped.connect(lambda n, at=at: self.stepped.emit(*at, n))

    # -- keeping up -----------------------------------------------------

    def refresh(self, m: D.RecordModel,
                why: dict[tuple[str, str], str]) -> None:
        """Show ``m``, the same record after an edit, on the same cards."""
        if self.model is None or (m.kind, m.key) != (
                self.model.kind, self.model.key):
            return
        self.model, self._why = m, why
        if m.kind == D.ITEMS:
            self._renew_notes(m)
            for s in (*m.cards[0].settings, *m.more):
                if s.name in self._settings:
                    self._settings[s.name].show_setting(
                        s, why.get((D.ITEM_CARD, s.name), ""))
            for sec in m.sections[1:]:
                if sec.title in self._buttons:
                    b = self._buttons[sec.title]
                    b.setText(sec.button)
                    b.setAccessibleName(f"{sec.button}, {sec.title}")
                    b.setEnabled(sec.button_on)
                if sec.title in self._sec_notes:
                    self._say_notes(sec)
                for c in sec.cards:
                    for s in c.settings:
                        if s.name in self._settings:
                            self._settings[s.name].show_setting(
                                s, why.get((c.id, s.name), ""))
            if not self._more_open:
                self.open_more(False)
            return
        if {s.side for s in m.sections} != set(self._grids):
            self.show_record(m, why)   # its first thing on a side, or not
            return
        self._renew_notes(m)
        now = {c.id: c for c in m.cards}
        self._waiting = [(side, now[c.id]) for side, c in self._waiting
                         if c.id in now]
        waiting = {c.id for _side, c in self._waiting}
        for cid in [i for i in self._cards if i not in now]:
            card = self._cards.pop(cid)
            next(g for g in self._grids.values() if card in g.cards
                 ).drop(card)
        for sec in m.sections:
            for c in sec.cards:
                if c.id in self._cards:
                    self._cards[c.id].show_card(
                        c, why.get((c.id, ""), ""), m.told_apart(c))
                elif c.id not in waiting:
                    if self._waiting:
                        self._waiting.append((sec.side, c))
                    else:
                        self._row_card(sec.side, c)

    def field(self, card_id: str, name: str
              ) -> NumberField | SwitchField | None:
        card = self._settings.get(name) if card_id == D.ITEM_CARD \
            else self._cards.get(card_id)
        return card.fields.get(name) if card is not None else None

    def settle(self) -> None:
        """Take what is still being typed, before another edit."""
        for card in (*self._cards.values(), *self._settings.values()):
            for f in card.fields.values():
                f.finish()

    def finish_typing(self) -> str:
        """:meth:`settle`; the name of the first setting that holds
        something that isn't taken, which is shown, or ""."""
        for card in (*self._cards.values(), *self._settings.values()):
            for f in card.fields.values():
                if not f.finish():
                    if self._more is not None and card in self._more.cards:
                        self.open_more(True)
                    self._bring(card)
                    f.edit.setFocus()
                    return f.label
        return ""

    def _bring(self, card: QWidget) -> None:
        """Scroll to a card, which may just have been made or shown."""
        for g in (*self._grids.values(), self._more):
            if g is not None and card in g.cards:
                g.place()
        # A page that was just made has no height to scroll through yet. Its
        # cards may take another number of rows once it gets its width.
        for _ in range(2):
            self._page.layout().activate()
            self._holder.layout().activate()
            QApplication.sendEvent(self, QEvent(QEvent.Type.LayoutRequest))
        self.ensureWidgetVisible(card, 0, 24)

    def go_to(self, card_id: str, *, focus: bool = False) -> None:
        """Bring a card on screen (once it is made), or one of the further
        sections by its title."""
        self._goto = (card_id, focus)
        if not self._waiting:
            QTimer.singleShot(0, self, self._go_there)

    def _go_there(self) -> None:
        if self._goto is None:
            return
        card_id, focus = self._goto
        self._goto = None
        if (notes := self._sec_notes.get(card_id)) is not None:
            for w in (notes.itemAt(notes.count() - 1).widget()
                      if notes.count() else None, self._buttons.get(card_id)):
                if w is not None:           # the button counts more
                    self._bring(w)
            return
        if card_id.startswith(f"{D.ITEM_CARD}/"):
            name = card_id.partition("/")[2]
            if name not in self._settings:
                self.open_more(True)
            card = self._settings.get(name)
        else:
            card = self._cards.get(card_id)
        if card is None:
            return
        self._bring(card)
        if focus and card.fields:
            f = next(iter(card.fields.values()))
            if isinstance(f, NumberField):
                f.edit.setFocus()
                f.edit.selectAll()


# ── picking an item ────────────────────────────────────────────────────


class ItemPicker(MessageBoxBase):
    """Search over every item; ``item`` is the one that was picked.
    ``find`` gives the rows for a search, by default every item's."""

    def __init__(self, catalog: D.Catalog, pictures: Pictures, where: str,
                 add: Callable[[int], str], parent: QWidget,
                 find: Callable[[str], list[D.Entry]] | None = None):
        super().__init__(parent)
        self._rows = find or (lambda text: catalog.search(D.ITEMS, text))
        #: tries the item: "" when it was added, else why not
        self._add = add
        self.item: int | None = None
        self.widget.setMinimumWidth(460)
        self.widget.setStyleSheet(stylesheet())
        self.viewLayout.addWidget(SubtitleLabel(tr("maker.add_item")))
        said = BodyLabel(where)
        said.setWordWrap(True)
        self.viewLayout.addWidget(said)
        self.search = SearchLineEdit()
        self.search.setPlaceholderText(tr("maker.search"))
        self.search.setAccessibleName(tr("maker.search_to_add"))
        self.search.textChanged.connect(self._find)
        self.viewLayout.addWidget(self.search)
        self.list = EntryList(pictures, tr("maker.kind_items"))
        self.list.setFixedHeight(max(180, min(
            380, parent.window().height() - 330)))
        self.list.doubleClicked.connect(lambda _i: self.accept())
        self.viewLayout.addWidget(self.list)
        self.message = label("", "bad", 13, wrap=True)
        self.message.hide()
        self.viewLayout.addWidget(self.message)
        self.yesButton.setText(tr("maker.add"))
        self.cancelButton.setText(tr("main.cancel"))
        self.list.chosen.connect(lambda _k: self._say(""))
        self._find("")
        self.search.setFocus()

    def _find(self, text: str) -> None:
        self.list.entries.show(self._rows(text), set())
        if text and self.list.entries.rowCount():
            self.list.setCurrentIndex(self.list.entries.index(0))
        self._say("" if self.list.entries.rowCount() else
                  tr("maker.none_items"))

    def _say(self, text: str) -> None:
        self.message.setText(text)
        self.message.setVisible(bool(text))

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Down and self.search.hasFocus():
            self.list.setFocus()
            return
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.accept()
            return
        super().keyPressEvent(event)

    def validate(self) -> bool:
        key = self.list.current_key()
        if key is None:
            self._say(tr("maker.click_item_first"))
            return False
        why = self._add(key)
        self._say(why)
        if why:
            return False
        self.item = key
        return True

    def accept(self) -> None:
        # Add, Enter and a double click all come here; MessageBoxBase asks
        # validate() itself only for its button
        if self.item is not None or self.validate():
            super().accept()
