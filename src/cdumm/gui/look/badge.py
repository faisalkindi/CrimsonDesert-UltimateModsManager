"""Small widgets of the pages that a style sheet can't draw."""
from __future__ import annotations

from pathlib import Path
from typing import ClassVar

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QLabel, QToolTip

from cdumm.gui import look
from cdumm.i18n import tr


class Badge(QLabel):
    """A label like any other, until :func:`put_on`: in the game's look it
    has no box, but a sign before it: a diamond, a hollow one for what waits
    for Apply, a cross for trouble."""

    _short: tuple[int, int] | None = None

    def set_short(self, short: bool) -> None:
        """Only the sign, where the list has little room."""
        if short and self._short is None:
            self._short = self.minimumWidth(), self.maximumWidth()
            self.setMinimumWidth(16)
            self.setMaximumWidth(16)
        elif not short and self._short is not None:
            self.setMaximumWidth(self._short[1])
            self.setMinimumWidth(self._short[0])
            self._short = None

    def event(self, e) -> bool:
        if e.type() == e.Type.ToolTip and self._short and not self.toolTip():
            QToolTip.showText(e.globalPos(), self.text(), self)
            return True
        return super().event(e)


def put_on() -> None:
    def align(self: Badge, _where) -> None:
        QLabel.setAlignment(self, Qt.AlignmentFlag.AlignLeading
                            | Qt.AlignmentFlag.AlignVCenter)

    def draw(self: Badge, e) -> None:
        QLabel.paintEvent(self, e)
        if not self.text():
            return
        from cdumm.gui.look import paint
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        x = self.width() - 6 if self.isRightToLeft() else 6
        y = self.height() / 2 + .5
        ink = self.palette().color(self.foregroundRole()).name()
        if self._short:                      # its words are in the tip
            x = self.width() / 2
        waits = bool(self.property("lookWaits"))
        if ink == look.c()["bad"] and not waits:
            paint.cross(p, x, y, 3, ink)
        else:
            paint.diamond(p, x, y, 4, ink, filled=not waits)
    Badge.setAlignment, Badge.paintEvent = align, draw


class CountMark(QLabel):
    """The sign before a number of the line on top of a list. Each count has
    its own, as the words beside the numbers go when there is no room."""

    _INK: ClassVar = {"total": "text", "active": "good", "enabled": "good",
                      "pending": "warn", "outdated": "bad"}

    def __init__(self, key: str) -> None:
        super().__init__()
        self._key, self._of = key, key.rpartition(".")[2].rpartition("_")[2]
        self.setFixedSize(16, 16)

    def event(self, e) -> bool:
        if e.type() == e.Type.ToolTip:       # in the language of now
            self.setToolTip(tr(self._key))
        return super().event(e)

    def paintEvent(self, _e) -> None:
        from cdumm.gui.look import paint
        p, ink = QPainter(self), look.c()[self._INK.get(self._of, "dim")]
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(ink), 1.8, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        at = QPointF(8, 8)
        if self._of == "total":
            paint.diamond(p, 8, 8, 5.5, ink)
        elif self._of in ("active", "enabled"):
            p.drawPolyline(QPolygonF([QPointF(2.5, 8.5), QPointF(6.5, 12.5),
                                      QPointF(13.5, 3.5)]))
        elif self._of == "pending":          # the hands of a clock
            p.drawEllipse(at, 6, 6)
            p.drawPolyline(QPolygonF([QPointF(8, 4.8), at,
                                      QPointF(10.4, 9.6)]))
        elif self._of == "outdated":         # there is a newer one
            p.drawPolyline(QPolygonF([QPointF(3.5, 7.5), QPointF(8, 3),
                                      QPointF(12.5, 7.5)]))
            p.drawLine(QPointF(8, 3.5), QPointF(8, 13.5))
        else:
            p.drawEllipse(at, 5.4, 5.4)


class Arrow(QLabel):
    """The arrow of a folder, drawn."""

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(QPen(QColor(look.c()["gold"]), 1.8))
        p.translate(9, self.height() / 2)
        if self.text() == "▾":
            pts = ((-5, -3), (0, 3), (5, -3))
        else:
            way = -1 if self.isRightToLeft() else 1
            pts = ((-3 * way, -5), (3 * way, 0), (-3 * way, 5))
        p.drawPolyline(QPolygonF([QPointF(*q) for q in pts]))


class StoreMark(QLabel):
    """The mark of the store the game is from, as the store has it; in the
    game's look with CDUMM's frame around it."""

    def __init__(self) -> None:
        super().__init__()
        self._mark = None

    def show_mark(self, path: Path) -> None:
        if look.on():
            from PySide6.QtSvg import QSvgRenderer
            self._mark = QSvgRenderer(str(path))
            self.update()
            return
        self.setPixmap(QPixmap(str(path)).scaled(
            36, 36, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))

    def paintEvent(self, e) -> None:
        if not look.on() or self._mark is None:
            super().paintEvent(e)
            return
        from cdumm.gui.look import paint
        p, t = QPainter(self), look.c()
        r = QRectF(self.rect()).center()
        paint.medal(p, r.x(), r.y(), self.width() / 2 - 1, t)
        size = self._mark.defaultSize().toSizeF()
        side = self.width() * .46 / max(size.width(), size.height(), 1)
        w, h = size.width() * side, size.height() * side
        self._mark.render(p, QRectF(r.x() - w / 2, r.y() - h / 2, w, h))
