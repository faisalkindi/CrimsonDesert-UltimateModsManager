"""What the character wears, as the game's inventory shows it: round and
square slots around a faint drawing. It can only be looked at.

What sits in a slot that the game's screen has no place for is listed under
the drawing with its name.
"""
from __future__ import annotations

from PySide6.QtCore import QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QFrame,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import SmoothScrollArea, isDarkTheme

from cdumm.engine import save_look as K
from cdumm.engine.mod_maker_data import Catalog
from cdumm.engine.save_editor import OpenSave, SavedItem
from cdumm.gui import look
from cdumm.gui.look import parts
from cdumm.gui.pages import slot_art as A
from cdumm.gui.pages.mod_maker_widgets import (
    LIST_PIC,
    Pictures,
    colours,
    font,
    label,
)
from cdumm.i18n import tr

#: how small and how big the drawing gets, against the game's
_LEAST, _MOST = .6, 1.15
#: above and beside it, and a line of the list under it
_EDGE, _ROW = 6, 46
_PAPER = "#17181a"


class _Slot(QAbstractButton):
    """A slot in the drawing, or a line under it."""

    def __init__(self, view: _Ring, place: K.Place, name: str,
                 item: SavedItem | None, shown: K.Shown | None,
                 listed: bool = False):
        super().__init__(view)
        self._view, self.place, self.listed = view, place, listed
        self.item, self.shown, self.name = item, shown, name
        self.found = True
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        said = tr("save.page.slot_empty", slot=name) if item is None else \
            tr("save.page.slot_holds", slot=name, item=item.title)
        if item is not None and item.refine:
            said = "\n".join((said, tr("save.page.line_refine",
                                       level=item.refine)))
        self.setToolTip(said)
        self.setAccessibleName(said.replace("\n", ", "))

    def set_found(self, found: bool) -> None:
        if found != self.found:
            self.found = found
            self.update()

    def focusInEvent(self, e) -> None:
        super().focusInEvent(e)
        self._view.stop_at(self)

    def keyPressEvent(self, e) -> None:
        """An arrow key also clicks the slot it gets to: that only looks at
        what is in it. Enter does what the space bar does."""
        if e.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if not e.isAutoRepeat():
                self.click()
            return
        self._view.walking = True
        try:
            super().keyPressEvent(e)
        finally:
            self._view.walking = False

    def hitButton(self, pos) -> bool:
        if self.listed or not self.place.round:
            return super().hitButton(pos)
        at = QRectF(self.rect()).center() - pos
        return at.x() ** 2 + at.y() ** 2 <= (self.width() / 2) ** 2

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not self.found:
            p.setOpacity(.25)
        r = QRectF(self.rect())
        if self.listed:
            side = r.height() - 4
            r = QRectF(QStyle.visualRect(
                self.layoutDirection(), self.rect(),
                QRect(2, 2, round(side), round(side))))
            c = colours()
            p.setFont(font(12))
            for text, y, colour in ((self.item.title, 2, c["text"]),
                                    (self.name, side / 2 + 2, c["dim"])):
                p.setPen(QColor(colour))
                p.drawText(QStyle.visualRect(
                    self.layoutDirection(), self.rect(),
                    QRect(round(side) + 12, round(y),
                          self.width() - round(side) - 14,
                          round(side / 2))),
                    Qt.AlignmentFlag.AlignVCenter
                    | Qt.AlignmentFlag.AlignLeading,
                    p.fontMetrics().elidedText(
                        text, Qt.TextElideMode.ElideRight,
                        self.width() - round(side) - 14))
        v = self._view
        v.art.worn(p, r, self.place, self.shown, v.pictures,
                   self.item.key if self.item is not None else None)
        round_ = self.place.round and not self.listed
        if self.isChecked():
            A.frame(p, r, round_)
        elif self.underMouse():
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(255, 255, 255, 18))
            if round_:
                p.drawEllipse(r)
            else:
                p.drawRect(r)
        if A.shows_focus(self):
            A.dotted(p, QRectF(self.rect()).adjusted(1, 1, -1, -1))
        p.end()


class _Ring(QWidget):
    """The drawing with its slots."""

    def __init__(self, art: A.SlotArt, pictures: Pictures):
        super().__init__()
        self.art, self.pictures = art, pictures
        self.slots: list[_Slot] = []
        #: a key is being pressed, which can move to another slot
        self.walking = False
        self._one = QButtonGroup(self)
        self._scale = 1.
        self._field = QRectF()
        self.more = label(tr("save.page.worn_elsewhere"), "dim", 12,
                          wrap=True, parent=self)
        art.arrived.connect(self._again)
        pictures.arrived.connect(self._arrived)

    def _arrived(self, _item: int, size: int) -> None:
        if size == LIST_PIC:
            self._again()

    def _again(self) -> None:
        self.update()
        for s in self.slots:
            s.update()

    def put(self, slots: list[_Slot]) -> None:
        for s in self.slots:
            self._one.removeButton(s)
            s.hide()
            s.deleteLater()
        self.slots = slots
        for s in slots:
            self._one.addButton(s)
            s.show()
        if slots:
            self.stop_at(slots[0])
        self.more.setVisible(any(s.listed for s in slots))

    def stop_at(self, one: _Slot) -> None:
        """Tab gets to ``one``, and the arrow keys to the others."""
        for s in self.slots:
            s.setFocusPolicy(Qt.FocusPolicy.StrongFocus if s is one
                             else Qt.FocusPolicy.ClickFocus)

    def check(self, one: _Slot | None) -> None:
        self._one.setExclusive(False)
        for s in self.slots:
            s.setChecked(s is one)
        self._one.setExclusive(True)
        if one is not None:
            self.stop_at(one)

    def _below(self, width: int) -> int:
        """How high the list under the drawing is."""
        n = sum(s.listed for s in self.slots)
        return n * _ROW + self.more.heightForWidth(width) + 14 if n else 0

    def fit(self, width: int, height: int) -> None:
        """Draw it as big as it gets in this room."""
        wide, high = K.FIELD
        # the last slot ends before the field does
        high = max(p.y + p.side for p in K.PLACES)
        below = self._below(width)
        self._scale = k = max(_LEAST, min(
            _MOST, (width - 2 * _EDGE) / wide,
            (height - below - 2 * _EDGE) / high))
        self._field = QRectF((width - wide * k) / 2, _EDGE, wide * k,
                             high * k)
        self.setFixedHeight(max(height, round(
            high * k + 2 * _EDGE + below)))
        y = round(self._field.bottom()) + 10
        if below:
            tall = self.more.heightForWidth(width)
            self.more.setGeometry(0, y, width, tall)
            y += tall + 4
        for s in self.slots:
            if s.listed:
                s.setGeometry(0, y, width, _ROW)
                y += _ROW
            else:                           # the same in every language
                s.setGeometry(QRectF(
                    self._field.x() + s.place.x * k,
                    self._field.y() + s.place.y * k,
                    s.place.side * k, s.place.side * k).toRect())
        self.update()

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        if not isDarkTheme():               # it is dark in the game
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(_PAPER))
            p.drawRoundedRect(self._field.adjusted(
                -_EDGE, -_EDGE, _EDGE, _EDGE), look.corner(6), look.corner(6))
        k = self._scale
        x = self._field.center().x()
        y = self._field.y() + 194 * k
        side = 400 * k
        p.setClipRect(self._field.adjusted(-_EDGE, -_EDGE, _EDGE, _EDGE))
        self.art.sprite(p, A.RING, QRectF(x - side / 2, y - 215 * k,
                                          side, side), A.TEXT,
                        min(1., 1.6 * A.seen_opacity(.2)))
        p.end()


class WornView(QWidget):
    """The worn gear with its title."""

    #: the number of a thing in ``OpenSave.worn``, ``K.AMMO`` for the arrows,
    #: or None for an empty slot
    chosen = Signal(object)
    #: the card of the arrows, which lie in the bag: go there
    ammo = Signal(str)

    def __init__(self, art: A.SlotArt, pictures: Pictures,
                 parent: QWidget | None = None):
        super().__init__(parent)
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 8, 0, 6)
        col.setSpacing(4)
        self.title = label("", "label", 14, bold=True, wrap=True)
        parts.headline(self.title)
        col.addWidget(self.title)
        self.ring = _Ring(art, pictures)
        self._area = _Area(self.ring)
        col.addWidget(self._area, 1)
        self.found = label("", "dim", 12, wrap=True)
        self.found.hide()
        col.addWidget(self.found)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Expanding)
        #: what is drawn now
        self._now: tuple = ()

    def show_gear(self, doc: OpenSave, catalog: Catalog | None) -> None:
        """What is worn in this save. The chosen one stays chosen."""
        ammo = doc.ammo
        now = (catalog, doc.worn, ammo)
        if self._now and all(a is b or a == b for a, b in zip(
                now, self._now, strict=True)):
            return
        self._now = now
        was = self.current()
        at: dict[int, SavedItem] = {}
        others = []
        for it in doc.worn:
            if it.worn_at in {p.slot for p in K.PLACES} and \
                    it.worn_at not in at:
                at[it.worn_at] = it
            else:
                others.append(it)

        def name(slot: int) -> str:
            return K.slot_name(catalog, slot) or (
                tr("save.page.slot_ammo") if slot == K.AMMO else
                tr("save.page.slot_number", n=slot))
        slots = []
        for place in K.PLACES:
            it = ammo if place.slot == K.AMMO else at.get(place.slot)
            shown = doc.shown(it) if it is not None else None
            slots.append(_Slot(self.ring, place, name(place.slot), it, shown))
        for it in others:
            slots.append(_Slot(
                self.ring, K.Place(it.worn_at, 0, 0, False, ""),
                name(it.worn_at), it, doc.shown(it), listed=True))
        for s in slots:
            s.clicked.connect(lambda _c=False, s=s: self._clicked(s))
        self.ring.put(slots)
        self.select(was)
        self._area.fit()

    def _clicked(self, s: _Slot) -> None:
        if _number(s) == K.AMMO and not self.ring.walking:
            self.ammo.emit(s.item.id)
        else:
            self.chosen.emit(_number(s))

    def current(self) -> int | None:
        return next((_number(s) for s in self.ring.slots if s.isChecked()),
                    None)

    def said(self) -> str:
        """The chosen slot in words."""
        return next((s.accessibleName() for s in self.ring.slots
                     if s.isChecked()), "")

    def select(self, number: int | None) -> None:
        """Show the thing with this number as chosen, or nothing."""
        self.ring.check(None if number is None else next(
            (s for s in self.ring.slots if _number(s) == number), None))

    def first_found(self) -> int | None:
        """The first thing that is looked for, as ``chosen`` says it."""
        return next((n for s in self.ring.slots if s.found
                     and (n := _number(s)) is not None), None)

    def take_focus(self) -> None:
        """Put the keyboard on the chosen slot."""
        for s in self.ring.slots:
            if s.isChecked():
                s.setFocus()

    def show_found(self, numbers: set[int] | None, text: str = "") -> None:
        """Only these are what is looked for; None: nothing is."""
        for s in self.ring.slots:
            s.set_found(numbers is None or _number(s) in numbers)
        self.found.setText(text)
        self.found.setVisible(bool(text))


def _number(s: _Slot) -> int | None:
    """Its number in ``OpenSave.worn``, ``K.AMMO`` for the arrows."""
    if s.place.slot == K.AMMO:
        return K.AMMO if s.item is not None else None
    return int(s.item.id.partition("/")[2]) \
        if s.item is not None and s.item.worn else None


class _Area(SmoothScrollArea):
    """The drawing as big as the room allows; what is too much for a low
    window can be scrolled to."""

    def __init__(self, ring: _Ring):
        super().__init__()
        self._ring = ring
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWidget(ring)
        self.enableTransparentBackground()
        ring.setObjectName("wornRing")
        ring.setStyleSheet("#wornRing { background: transparent; }")

    def fit(self) -> None:
        self._ring.fit(self.viewport().width(), self.viewport().height())

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self.fit()

    def minimumSizeHint(self) -> QSize:
        return QSize(120, 120)
