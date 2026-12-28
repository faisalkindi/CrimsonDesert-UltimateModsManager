"""The items of a place as the game's bag shows them: a grid of slots with a
picture, signs, how many there are and how far it is refined, and above it
the groups to look through. A thing's names are in the details beside the
grid, in its tooltip and for a screen reader."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import QModelIndex, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractButton,
    QButtonGroup,
    QSizePolicy,
    QStyle,
    QWidget,
)

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_look as K
from cdumm.gui import look
from cdumm.gui.look import parts
from cdumm.gui.pages import slot_art as A
from cdumm.gui.pages.mod_maker_widgets import (
    EntryDelegate,
    EntryList,
    EntryModel,
    Pictures,
    colours,
    font,
)

#: a slot is at least this wide, and grows until they fill the line
LEAST = 72
#: the game has this many in a line, of this size
GAME_LINE, GAME_SIDE = 6, 86
#: what the scroll bar takes on the right
BAR = 12
#: a line with less than this left over goes on in the next one
SPARE = 4


@dataclass(frozen=True)
class Slot(D.Entry):
    """An entry with what is in its slot."""

    count: int = 1
    refine: int = 0
    #: all the game shows of it, None for only the numbers above
    look: K.Shown | None = None
    #: the signs in words
    said: str = ""

    @property
    def shown(self) -> K.Shown:
        return self.look or K.Shown(
            count=self.count if self.count > 1 else None, refine=self.refine)


def _mark(p: QPainter, r: QRectF, colour: str, added: bool) -> None:
    """One of CDUMM's own marks, with an edge that stands out on any
    picture."""
    p.setPen(QPen(QColor(A.SHADE), 2))
    p.setBrush(QColor(A.SHADE))
    p.drawEllipse(r.adjusted(-1.5, -1.5, 1.5, 1.5))
    if added:
        parts.sign(p, r.toRect(), colour)
        return
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(colour))
    p.drawEllipse(r.adjusted(1, 1, -1, -1))


class SlotDelegate(EntryDelegate):
    """One slot."""

    def __init__(self, parent: SlotGrid, pictures: Pictures, art: A.SlotArt):
        super().__init__(parent, pictures)
        self.art = art

    def sizeHint(self, option, index) -> QSize:
        return self.parent().gridSize()

    def paint(self, p: QPainter, option, index) -> None:
        e: Slot = index.data(EntryModel.EntryRole)
        r = QRectF(option.rect.adjusted(1, 1, -1, -1))
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.art.thing(p, r, e.shown, self._pictures.get(e.item_key))
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        if index.row() == self.hoverRow and not chosen:
            p.fillRect(r, QColor(255, 255, 255, 16))
        if chosen:
            A.frame(p, r)
        # below the game's '!', where the game has nothing
        side = max(9., r.width() * .13)
        at = QRectF(r.right() - side - r.width() * .07,
                    r.y() + r.height() * .34, side, side)
        if index.model().is_changed(e.key):
            _mark(p, at, A.CHANGED, False)
            at.translate(-side - 4, 0)
        if e.tag:                            # it was added, or it moves
            _mark(p, at, A.ADDED, True)
        p.restore()


class SlotModel(EntryModel):
    """Its tooltip says what the signs on a slot mean, too."""

    def data(self, index: QModelIndex, role: int = 0):
        got = super().data(index, role)
        if got and role in (Qt.ItemDataRole.ToolTipRole,
                            Qt.ItemDataRole.AccessibleTextRole):
            e = super().data(index, self.EntryRole)
            tip = role == Qt.ItemDataRole.ToolTipRole
            return ("\n" if tip else ", ").join(filter(None, (
                got, getattr(e, "said", ""), e.tag if tip else "")))
        return got


class SlotGrid(EntryList):
    """The slots of a place, the free ones after what is in it."""

    def __init__(self, pictures: Pictures, name: str,
                 parent: QWidget | None = None,
                 art: A.SlotArt | None = None):
        self._free = 0
        super().__init__(pictures, name, parent)
        self.art = art or A.SlotArt(self)
        self.art.arrived.connect(self.viewport().update)
        self.setItemDelegate(SlotDelegate(self, pictures, self.art))
        self.setFlow(self.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(self.ResizeMode.Adjust)
        self._keep_bar_free()
        self._fit()

    def _keep_bar_free(self) -> None:
        """The scroll bar is on the right in every language, and so is this
        room: Qt doesn't turn these margins round."""
        self.setViewportMargins(0, 0, BAR - SPARE, 0)

    def _make_model(self) -> SlotModel:
        return SlotModel(self)

    def set_free(self, n: int) -> None:
        """Show ``n`` free slots."""
        if n != self._free:
            self._free = n
            self.updateGeometries()
            self.viewport().update()

    def free(self) -> int:
        return self._free

    def in_a_line(self) -> int:
        """As many as the game has, fewer when they would get too small and
        more when they would get bigger than there."""
        wide = self.viewport().width() - SPARE
        return max(1, min(wide // LEAST, max(GAME_LINE, wide // GAME_SIDE)))

    def _fit(self) -> None:
        side = max(LEAST, (self.viewport().width() - SPARE) // self.in_a_line())
        if self.gridSize().width() != side:
            self.setGridSize(QSize(side, side))

    def resizeEvent(self, e) -> None:
        """What is in sight stays there: the chosen one, else the first."""
        at, how = self.currentIndex(), self.ScrollHint.EnsureVisible
        if not at.isValid() or not QRect(QPoint(), e.oldSize()).intersects(
                self.visualRect(at)):
            half = self.gridSize().width() // 2
            at, how = self.indexAt(QStyle.visualPos(
                self.layoutDirection(), self.viewport().rect(),
                QPoint(half, half))), self.ScrollHint.PositionAtTop
        was = self.gridSize()
        self._fit()
        super().resizeEvent(e)
        if at.isValid() and (was != self.gridSize() or
                             how == self.ScrollHint.EnsureVisible):
            self.scrollTo(at, how)

    def updateGeometries(self) -> None:
        """The free slots can be scrolled to as well."""
        if not self._free:
            super().updateGeometries()
            return
        bar = self.verticalScrollBar()
        was = bar.value()
        # Qt knows only of what is in the bag, and would scroll up to it
        blocked = bar.blockSignals(True)
        try:
            super().updateGeometries()
            lines = -(-(self.entries.rowCount() + self._free)
                      // self.in_a_line())
            bar.setRange(0, max(0, lines * self.gridSize().height()
                                - self.viewport().height()))
            bar.setPageStep(self.viewport().height())
            bar.setValue(was)
        finally:
            bar.blockSignals(blocked)
        bar.rangeChanged.emit(bar.minimum(), bar.maximum())
        if bar.value() != was:
            bar.valueChanged.emit(bar.value())

    def moveCursor(self, action, modifiers) -> QModelIndex:
        """Left is left in a right-to-left language as well."""
        if self.isRightToLeft():
            A_ = self.CursorAction
            action = {A_.MoveLeft: A_.MoveRight,
                      A_.MoveRight: A_.MoveLeft}.get(action, action)
        return super().moveCursor(action, modifiers)

    def free_slots(self) -> list[QRect]:
        """Where the free slots in sight are."""
        side, n = self.gridSize().width(), self.in_a_line()
        view, used = self.viewport().rect(), self.entries.rowCount()
        top = -self.verticalScrollBar().value()
        out = []
        for i in range(used, used + self._free):
            line, col = divmod(i, n)
            y = top + line * side
            if y > view.bottom():
                break
            if y + side > 0:
                out.append(QStyle.visualRect(self.layoutDirection(), view,
                                             QRect(col * side, y, side, side)))
        return out

    def paintEvent(self, e) -> None:
        super().paintEvent(e)
        if not self._free:
            return
        p = QPainter(self.viewport())
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setOpacity(.5)
        for r in self.free_slots():
            self.art.ground(p, QRectF(r.adjusted(1, 1, -1, -1)), K.PLAIN)
        p.end()


# ── the groups ─────────────────────────────────────────────────────────


class _Tab(QAbstractButton):
    """A group of things: the game's icon for it, or its name."""

    def __init__(self, group: K.Group, bar: GroupBar):
        super().__init__(bar)
        self.group, self._art = group, bar.art
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setFont(font(13))
        self.setText(group.name)
        self.setToolTip(group.name)
        self.setAccessibleName(group.name)

    def paintEvent(self, _e) -> None:
        c = colours()
        gold = c["accent"] if look.on() else c["mark_text"]
        on = self.isChecked()
        colour = gold if on else c["text"]
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        r = QRectF(self.rect())
        if on:
            wide = min(r.width(), 90)
            line = QRectF(r.center().x() - wide / 2, r.bottom() - 2, wide, 2)
            self._art.sprite(p, A.HALF, QRectF(
                line.x(), r.bottom() - 26, wide, 26), gold, .16)
            fade = QLinearGradient(line.topLeft(), line.topRight())
            for at, alpha in ((0, 0), (.22, 255), (.78, 255), (1, 0)):
                of = QColor(gold)
                of.setAlpha(alpha)
                fade.setColorAt(at, of)
            p.fillRect(line, fade)
        side = min(r.width(), r.height() - 4, 44)
        strong = 1 if on or self.underMouse() or self.hasFocus() else .78
        if not self._art.sprite(p, self.group.sprite, QRectF(
                r.center().x() - side / 2, r.y() + (r.height() - 3 - side) / 2,
                side, side), colour, strong):
            p.setPen(QColor(colour))
            p.setFont(self.font())
            p.drawText(r, Qt.AlignmentFlag.AlignCenter,
                       p.fontMetrics().elidedText(
                           self.text(), Qt.TextElideMode.ElideRight,
                           int(r.width())))
        if A.shows_focus(self):
            A.dotted(p, r.adjusted(2.5, 1.5, -2.5, -3.5), gold)
        p.end()


class GroupBar(QWidget):
    """The game's six groups above the grid. One is chosen; Tab gets to that
    one, and the arrow keys to the others."""

    #: the key of a group
    chosen = Signal(int)

    ICONS, WORDS = 42, 26

    def __init__(self, art: A.SlotArt, parent: QWidget | None = None):
        super().__init__(parent)
        self.art = art
        self.tabs: list[_Tab] = []
        self._one = QButtonGroup(self)
        self._one.idClicked.connect(self.chosen)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Fixed)
        art.arrived.connect(self._place)

    def show_groups(self, groups: Sequence[K.Group]) -> None:
        """These groups, with the first one chosen."""
        for t in self.tabs:
            self._one.removeButton(t)
            t.hide()
            t.deleteLater()
        self.tabs = [_Tab(g, self) for g in groups]
        for t in self.tabs:
            self._one.addButton(t, t.group.key)
            t.show()
        if self.tabs:
            self.choose(self.tabs[0].group.key)
        self._place()

    def choose(self, key: int) -> None:
        """Show ``key`` as the chosen one, without saying ``chosen``."""
        for t in self.tabs:
            on = t.group.key == key
            if on:
                t.setChecked(True)           # and the others are not
            t.setFocusPolicy(Qt.FocusPolicy.StrongFocus if on
                             else Qt.FocusPolicy.ClickFocus)

    def name_of(self, key: int) -> str:
        return next((t.group.name for t in self.tabs
                     if t.group.key == key), "")

    def pictured(self) -> bool:
        return all(t.group.sprite in self.art for t in self.tabs)

    def _lines(self) -> list[list[tuple[_Tab, int]]]:
        """The buttons and how wide they are, line by line."""
        if self.pictured():
            # beside each other, from where the slots below begin
            side = min(GAME_SIDE, (self.width() - BAR)
                       // max(1, len(self.tabs)))
            return [[(t, side) for t in self.tabs]]
        out: list[list[tuple[_Tab, int]]] = [[]]
        used = 0
        for t in self.tabs:
            wide = min(self.width(), t.fontMetrics().horizontalAdvance(
                t.text()) + 18)
            if out[-1] and used + wide > self.width():
                out.append([])
                used = 0
            out[-1].append((t, wide))
            used += wide
        return out

    def _place(self) -> None:
        lines = self._lines()
        high = self.ICONS if self.pictured() else self.WORDS
        for n, line in enumerate(lines):
            x = 0
            for t, wide in line:
                t.setGeometry(QStyle.visualRect(
                    self.layoutDirection(), self.rect(),
                    QRect(x, n * high, wide, high)))
                t.update()
                x += wide
        if self.height() != high * len(lines):
            self.setFixedHeight(high * len(lines))

    def resizeEvent(self, e) -> None:
        super().resizeEvent(e)
        self._place()

    def changeEvent(self, e) -> None:
        super().changeEvent(e)
        if e.type() == e.Type.LayoutDirectionChange:
            self._place()
