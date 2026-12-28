"""The items of a place as the game's bag shows them: a grid of slots with a
picture, how many there are and how far it is refined. Its names are in the
details beside it, in the tooltip and for a screen reader."""
from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QModelIndex, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import QStyle, QWidget

from cdumm.engine import mod_maker_data as D
from cdumm.gui import look
from cdumm.gui.look import parts
from cdumm.gui.pages.mod_maker_widgets import (
    EntryDelegate,
    EntryList,
    EntryModel,
    Pictures,
    colours,
    draw_picture,
    draw_stand_in,
    font,
    scaled,
)

#: a slot is at least this wide, and grows until they fill the line
LEAST = 72
#: what the scroll bar takes on the right
BAR = 12


@dataclass(frozen=True)
class Slot(D.Entry):
    """An entry with the numbers in its slot."""

    count: int = 1
    refine: int = 0


def _well(p: QPainter, r: QRectF, c: dict[str, str]) -> None:
    p.setPen(QColor(c["line"]))
    p.setBrush(QColor(c["well"]))
    p.drawRoundedRect(r, look.corner(6), look.corner(6))


class SlotDelegate(EntryDelegate):
    """One slot."""

    def __init__(self, parent: SlotGrid, pictures: Pictures):
        super().__init__(parent, pictures)
        #: pictures and numbers as they are drawn
        self._kept: dict[tuple, QPixmap] = {}

    def sizeHint(self, option, index) -> QSize:
        return self.parent().gridSize()

    def paint(self, p: QPainter, option, index) -> None:
        e: Slot = index.data(EntryModel.EntryRole)
        c = colours()
        whole = option.rect.adjusted(3, 3, -3, -3)
        r = QRectF(whole).adjusted(.5, .5, -.5, -.5)
        round_ = look.corner(6)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)

        def place(at: QRect) -> QRect:
            """``at``, on the other side for a right-to-left language."""
            return QStyle.visualRect(option.direction, whole, at)
        p.save()
        p.setLayoutDirection(option.direction)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        _well(p, r, c)
        if chosen or index.row() == self.hoverRow:
            glow = QColor(c["accent"])
            glow.setAlpha(46 if chosen else 20)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(glow)
            p.drawRoundedRect(r, round_, round_)
        pic = self._pictures.get(e.item_key)
        if pic is not None:
            side = whole.width() - 14
            draw_picture(p, self._small(pic, side, p), whole, side)
        else:
            draw_stand_in(p, e.kind, QRectF(whole).adjusted(8, 8, -8, -8))
        if chosen:
            p.setPen(QPen(QColor(c["accent"]), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(r.adjusted(.5, .5, -.5, -.5), round_, round_)
        inside = whole.adjusted(5, 4, -5, -4)
        if e.refine:
            # U+200E: the plus stays in front in a right-to-left language
            self._number(p, place(inside), f"\u200e+{e.refine}",
                         c["mark_text"], c["well"], Qt.AlignmentFlag.AlignTop
                         | Qt.AlignmentFlag.AlignLeft)
        if e.count > 1:
            self._number(p, place(inside), f"{e.count:,}", c["text"],
                         c["well"], Qt.AlignmentFlag.AlignBottom
                         | Qt.AlignmentFlag.AlignRight)
        top = QRect(whole.right() - 14, whole.y() + 5, 10, 10)
        if index.model().is_changed(e.key):
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["mark"]))
            p.drawEllipse(place(top.adjusted(1, 1, -1, -1)))
            top.translate(-13, 0)
        if e.tag:                            # it was added, or it moves
            parts.sign(p, place(top), c["good"])
        p.restore()

    def _small(self, pic: QPixmap, side: int, p: QPainter) -> QPixmap:
        """``pic`` as it is drawn: the whole view is painted again for each
        slot the pointer crosses."""
        ratio = p.device().devicePixelRatioF()
        k = (pic.cacheKey(), side, ratio)
        got = self._kept.get(k)
        if got is None:
            if len(self._kept) > 3000:
                self._kept.clear()
            got = self._kept[k] = scaled(pic, side, ratio)
        return got

    def _number(self, p: QPainter, r: QRect, text: str, colour: str,
                edge: str, at: Qt.AlignmentFlag) -> None:
        """``text`` at ``at`` in ``r``, with an edge of the slot's own colour
        so it can be read on any picture, and no wider than ``r``."""
        ratio = p.device().devicePixelRatioF()
        k = (text, colour, edge, r.width(), ratio)
        got = self._kept.get(k)
        if got is None:
            f = font(12, True)
            p.setFont(f)
            m = p.fontMetrics()
            wide = m.horizontalAdvance(text)
            fit = min(1.0, r.width() / wide)
            path = QPainterPath()
            path.addText(QPointF(0, m.ascent()), f, text)
            path = QTransform().translate(2, 2).scale(fit, fit).map(path)
            size = QSize(round(wide * fit) + 4, round(m.height() * fit) + 4)
            got = QPixmap(size * ratio)
            got.setDevicePixelRatio(ratio)
            got.fill(Qt.GlobalColor.transparent)
            q = QPainter(got)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.strokePath(path, QPen(QColor(edge), 3.5, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap,
                                    Qt.PenJoinStyle.RoundJoin))
            q.fillPath(path, QColor(colour))
            q.end()
            self._kept[k] = got
        size = got.deviceIndependentSize().toSize()
        p.drawPixmap(QStyle.alignedRect(p.layoutDirection(), at, size,
                                        r.adjusted(-2, -2, 2, 2)), got)


class SlotModel(EntryModel):
    """Its tooltip says what the sign on a slot means, too."""

    def data(self, index: QModelIndex, role: int = 0):
        got = super().data(index, role)
        if role == Qt.ItemDataRole.ToolTipRole and got:
            e = super().data(index, self.EntryRole)
            return "\n".join(filter(None, (got, e.tag)))
        return got


class SlotGrid(EntryList):
    """The slots of a place, the free ones after what is in it."""

    def __init__(self, pictures: Pictures, name: str,
                 parent: QWidget | None = None):
        self._free = 0
        super().__init__(pictures, name, parent)
        self.setItemDelegate(SlotDelegate(self, pictures))
        self.setFlow(self.Flow.LeftToRight)
        self.setWrapping(True)
        self.setResizeMode(self.ResizeMode.Adjust)
        self._fit()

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
        return max(1, (self.viewport().width() - BAR) // LEAST)

    def _fit(self) -> None:
        side = max(LEAST, (self.viewport().width() - BAR) // self.in_a_line())
        if self.gridSize().width() != side:
            self.setGridSize(QSize(side, side))

    def resizeEvent(self, e) -> None:
        self._fit()
        super().resizeEvent(e)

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
            A = self.CursorAction
            action = {A.MoveLeft: A.MoveRight,
                      A.MoveRight: A.MoveLeft}.get(action, action)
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
        p.setOpacity(.45)
        c = colours()
        for r in self.free_slots():
            _well(p, QRectF(r).adjusted(3.5, 3.5, -3.5, -3.5), c)
        p.end()
