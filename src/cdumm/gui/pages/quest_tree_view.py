"""A family tree of quests, painted on one canvas: drag or two fingers to
move it, the wheel or a pinch to zoom, the arrow keys to go from card to
card, and a small map of all of it in the corner.

It knows nothing of a save: ``quest_view`` says what each card shows
(:class:`Node`), and ``cdumm.engine.quest_layout`` where it stands.
"""
from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPointF,
    QRectF,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontMetrics,
    QInputDevice,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QToolTip, QWidget

from cdumm.engine.quest_layout import Places, Wire
from cdumm.engine.save_quests import DONE, NOW, UNMET
from cdumm.gui.pages.journal_board import _cover, _write
from cdumm.gui.pages.skill_tree_view import (
    _SMOOTH,
    DARK,
    DIM,
    GOLD,
    PICKED,
    TEXT,
    Art,
    _sheet,
    game_font,
)
from cdumm.gui.pages.world_map_view import GREEN
from cdumm.i18n import tr

__all__ = ["COLUMN", "ENDS", "ROW", "STARTS_ANEW", "Node", "QuestTree",
           "paint_sign"]

#: a card, and the room it takes with the space around it
_W, _H = 240, 86
COLUMN, ROW = _W + 28, _H + 62
_NEAREST, _FARTHEST, _READING = 1.6, 0.08, 1.0
#: below this a card is only its title, written large, and below the other
#: only how it stands
_SMALL, _TINY = 0.55, 0.2
#: the game completes it, or starts it anew, when it loads the save
ENDS, STARTS_ANEW = "ends", "starts anew"
_COLOURS = {DONE: GREEN, NOW: GOLD, UNMET: "#8a8683", ENDS: "#7fb8d8",
            STARTS_ANEW: "#d89a7f"}
_LEFT, _MID = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignVCenter
_CENTRE = Qt.AlignmentFlag.AlignHCenter
#: where the small map is, from the corner, and its longest side
_MAP_GAP, _MAP = 12, 170


@dataclass(frozen=True, slots=True)
class Node:
    """What a card shows."""

    key: int
    title: str
    #: the small line below the title, and how it stands
    line: str = ""
    state: str = UNMET
    picture: str = ""
    dlc: bool = False
    #: the game shows a line of it on screen
    tracked: bool = False
    #: small words on its upper and its lower edge
    above: str = ""
    below: str = ""


def paint_sign(p: QPainter, state: str, x: float, y: float, r: float
               ) -> None:
    """How it stands, by its shape too: a tick, a diamond or a ring; a tick
    in a ring for what will be done, and an arrow in a circle for what
    starts anew."""
    colour = QColor(_COLOURS[state])
    p.save()
    p.translate(x, y)
    p.setPen(QPen(colour, r * .28))
    p.setBrush(Qt.BrushStyle.NoBrush)
    if state == DONE:
        p.setBrush(colour)
        p.drawEllipse(QPointF(0, 0), r, r)
        p.setPen(QPen(QColor(DARK), r * .32, Qt.PenStyle.SolidLine,
                      Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.drawPolyline([QPointF(-r * .45, 0), QPointF(-r * .1, r * .4),
                        QPointF(r * .5, -r * .4)])
    elif state == NOW:
        p.setBrush(colour)
        d = r * 1.15
        p.drawPolygon([QPointF(0, -d), QPointF(d, 0), QPointF(0, d),
                       QPointF(-d, 0)])
    elif state == ENDS:
        p.drawEllipse(QPointF(0, 0), r, r)
        p.drawPolyline([QPointF(-r * .45, 0), QPointF(-r * .1, r * .4),
                        QPointF(r * .5, -r * .4)])
    elif state == STARTS_ANEW:
        p.drawArc(QRectF(-r * .9, -r * .9, r * 1.8, r * 1.8),
                  30 * 16, -280 * 16)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(colour)
        p.drawPolygon([QPointF(-r * .25, -r * 1.5), QPointF(r * .7, -r * .85),
                       QPointF(-r * .25, -r * .25)])
    else:
        p.drawEllipse(QPointF(0, 0), r * .85, r * .85)
    p.restore()


class QuestTree(QWidget):
    """The canvas."""

    #: a card was chosen
    picked = Signal(int)
    #: other cards came into sight
    moved = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(260, 90)
        self.art, self.family = Art(), ""
        self.nodes: dict[int, Node] = {}
        self.places = Places()
        self.zoom, self.middle = _READING, QPointF()
        self.chosen = 0
        self.found: frozenset[int] = frozenset()
        self._hover = 0
        self._paths: list[tuple[Wire, QPainterPath, QPointF]] = []
        self._made: dict[int, tuple[float, QPixmap, bool]] = {}
        self._drag: tuple[QPointF, QPointF] | None = None
        self._dragged = self._on_map = False
        self._trail: list[tuple[float, QPointF]] = []
        self._speed = QPointF()
        self._roll = QTimer(self, interval=15)
        self._roll.timeout.connect(self._rolling)
        self._glide = QVariantAnimation(self)
        self._glide.setDuration(380)
        self._glide.setEasingCurve(QEasingCurve.Type.InOutCubic)
        self._glide.setStartValue(0.0)
        self._glide.setEndValue(1.0)
        self._glide.valueChanged.connect(self._gliding)
        self._way = (QPointF(), QPointF(), 1.0, 1.0)
        # cards are painted again, and pictures asked for, once it rests
        self._rest = QTimer(self, interval=120, singleShot=True)
        self._rest.timeout.connect(self._rested)

    # -- what it shows --------------------------------------------------

    def show_nodes(self, nodes: Iterable[Node], places: Places) -> None:
        """Other cards, or the same in another state."""
        new = {n.key: n for n in nodes}
        for key in [k for k in self._made if new.get(k) != self.nodes.get(k)]:
            del self._made[key]
        self.nodes = new
        if places is not self.places:
            self.places = places
            self._made.clear()
            self._paths = self._draw_paths()
            self.stop()
        self._keep_in()
        self._name()
        self._rest.start()
        self.update()

    def renew(self) -> None:
        """Paint the cards again: there are more pictures."""
        self._made.clear()
        self.update()

    def pictures(self) -> set[str]:
        """The names of the pictures of the cards in sight."""
        if self.zoom < _SMALL:
            return set()
        see = self._seen().adjusted(-COLUMN, -ROW, COLUMN, ROW)
        return {n.picture for k, n in self.nodes.items()
                if n.picture and self.box(k).intersects(see)}

    def box(self, key: int) -> QRectF:
        x, y = self.places.at[key]
        return QRectF(x - _W / 2, y - _H / 2, _W, _H)

    def _draw_paths(self) -> list[tuple[Wire, QPainterPath, QPointF]]:
        """The lines, those that end at one card side by side."""
        into: dict[int, list[Wire]] = defaultdict(list)
        for w in self.places.wires:
            into[w.link.after].append(w)
        out = []
        for wires in into.values():
            wires.sort(key=lambda w: w.points[-2][0])
            apart = min(24.0, (_W - 60) / len(wires))
            for i, w in enumerate(wires):
                shift = (i - (len(wires) - 1) / 2) * apart
                points = [QPointF(*at) for at in w.points]
                points[-1] += QPointF(shift, 0)
                path = QPainterPath(points[0] + QPointF(0, _H / 2))
                for a, b in pairwise(points):
                    top = QPointF(a.x(), a.y() + _H / 2)
                    end = QPointF(b.x(), b.y() - _H / 2)
                    path.lineTo(top)        # past the cards of a row
                    half = QPointF(0, (end.y() - top.y()) * .55)
                    path.cubicTo(top + half, end - half, end)
                out.append((w, path, path.currentPosition()))
        return out

    # -- where it is ----------------------------------------------------

    def _seen(self) -> QRectF:
        """What of the tree is in sight."""
        w, h = self.width() / self.zoom, self.height() / self.zoom
        return QRectF(self.middle.x() - w / 2, self.middle.y() - h / 2, w, h)

    def to_tree(self, at: QPointF) -> QPointF:
        return self.middle + (at - QPointF(self.rect().center())) / self.zoom

    def to_screen(self, at: QPointF) -> QPointF:
        return (at - self.middle) * self.zoom + QPointF(self.rect().center())

    def node_at(self, at: QPointF) -> int:
        spot = self.to_tree(at)
        return next((k for k in self.nodes if self.box(k).contains(spot)), 0)

    def _keep_in(self) -> None:
        """At least a part of the tree stays in sight; one that fits stands
        in the middle."""
        def kept(at: float, size: float, seen: float) -> float:
            seen /= self.zoom
            if size + 40 <= seen:
                return size / 2
            half = seen / 2 - 60 / self.zoom
            return max(min(half, size / 2), min(max(
                size - half, size / 2), at))
        self.middle = QPointF(
            kept(self.middle.x(), self.places.width, self.width()),
            kept(self.middle.y(), self.places.height, self.height()))

    def stop(self) -> None:
        """Stand still."""
        self._roll.stop()
        self._glide.stop()

    def go(self, key: int, glide: bool = True) -> None:
        """Bring a card to the middle, near enough to be read."""
        if key not in self.places.at:
            return
        self._go(QPointF(*self.places.at[key]),
                 max(self.zoom, _READING * .85), glide)

    def fit(self) -> None:
        """All of it."""
        self._go(QPointF(self.places.width / 2, self.places.height / 2),
                 max(_FARTHEST, min(1.0, self.width() / max(
                     1, self.places.width + 60), self.height() / max(
                     1, self.places.height + 60))), True)

    def _go(self, to: QPointF, zoom: float, glide: bool) -> None:
        self.stop()
        if glide and self.isVisible():
            self._way = QPointF(self.middle), to, self.zoom, zoom
            self._glide.start()
            return
        self.middle, self.zoom = to, zoom
        self._change()

    def _gliding(self, t: float) -> None:
        a, b, near, far = self._way
        self.middle = a + (b - a) * t
        self.zoom = near * (far / near) ** t
        self._change()

    def _rolling(self) -> None:
        """What a push is still good for after letting go."""
        self.middle -= self._speed * .015 / self.zoom
        self._speed *= .93
        self._change()
        if self._speed.manhattanLength() < 20:
            self._roll.stop()

    def _change(self) -> None:
        self._keep_in()
        self._rest.start()
        self.update()

    def _rested(self) -> None:
        self.update()
        self.moved.emit()

    def zoom_by(self, factor: float, at: QPointF | None = None) -> None:
        self.stop()
        at = at if at is not None else QPointF(self.rect().center())
        under = self.to_tree(at)
        self.zoom = max(_FARTHEST, min(_NEAREST, self.zoom * factor))
        self.middle += under - self.to_tree(at)
        self._change()

    def resizeEvent(self, _event) -> None:
        self._change()

    # -- the mouse, and a trackpad --------------------------------------

    def event(self, event) -> bool:
        if event.type() == QEvent.Type.NativeGesture:
            if event.gestureType() \
                    == Qt.NativeGestureType.ZoomNativeGesture:
                self.zoom_by(1 + event.value(), event.position())
                return True
        elif event.type() == QEvent.Type.ToolTip:
            n = self.nodes.get(self.node_at(QPointF(event.pos())))
            cut = n and (self.zoom < _SMALL
                         or self._made.get(n.key, (0, None, True))[2])
            QToolTip.showText(event.globalPos(), ", ".join(filter(None, (
                n.title, n.line))) if cut else "", self)
            return True
        return super().event(event)

    def wheelEvent(self, event) -> None:
        event.accept()
        zoom = event.modifiers() & Qt.KeyboardModifier.ControlModifier
        by = event.pixelDelta()
        if event.device().type() == QInputDevice.DeviceType.TouchPad \
                and not by.isNull() and not zoom:
            self.stop()
            self.middle -= QPointF(by) / self.zoom
            self._change()
        else:
            self.zoom_by(1.0015 ** event.angleDelta().y(), event.position())

    def mousePressEvent(self, event) -> None:
        self.stop()
        if event.button() not in (Qt.MouseButton.LeftButton,
                                  Qt.MouseButton.MiddleButton):
            return
        self._on_map = self._map_box().contains(event.position())
        if self._on_map:
            self._map_to(event.position())
            return
        self._drag = event.position(), QPointF(self.middle)
        self._dragged = False
        self._trail = [(time.monotonic(), event.position())]

    def mouseMoveEvent(self, event) -> None:
        at = event.position()
        if self._on_map:
            self._map_to(at)
            return
        if self._drag is None:
            over = 0 if self._map_box().contains(at) else self.node_at(at)
            if over != self._hover:
                self._hover = over
                self.setCursor(Qt.CursorShape.PointingHandCursor if over
                               else Qt.CursorShape.ArrowCursor)
                self.update()
            return
        by = at - self._drag[0]
        if not self._dragged and by.manhattanLength() < 6:
            return
        self._dragged = True
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        now = time.monotonic()
        self._trail = [t for t in self._trail if now - t[0] < .1]
        self._trail.append((now, at))
        self.middle = self._drag[1] - by / self.zoom
        self._change()

    def mouseReleaseEvent(self, event) -> None:
        drag, self._drag = self._drag, None
        if self._on_map or drag is None:
            self._on_map = False
            return
        key = self.node_at(event.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if key
                       else Qt.CursorShape.ArrowCursor)
        if self._dragged:
            now = time.monotonic()
            first = next((t for t in self._trail if now - t[0] < .1), None)
            if first and now - first[0] > .01:
                self._speed = (event.position() - first[1]) / (
                    now - first[0])
                if self._speed.manhattanLength() > 150:
                    self._roll.start()
        elif key and event.button() == Qt.MouseButton.LeftButton:
            self.pick(key)

    def leaveEvent(self, _event) -> None:
        self._hover = 0
        self.update()

    # -- the keyboard ---------------------------------------------------

    def pick(self, key: int) -> None:
        self.chosen = key
        self._name()
        self.update()
        self.picked.emit(key)

    def keyPressEvent(self, event) -> None:
        way = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
               Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}.get(
            event.key())
        if way:
            key = self.beside(self.chosen, *way)
            if key:
                self.pick(key)
                self.go(key)
        elif event.key() in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_by(1.25)
        elif event.key() == Qt.Key.Key_Minus:
            self.zoom_by(1 / 1.25)
        else:
            super().keyPressEvent(event)

    def beside(self, key: int, dx: int, dy: int) -> int:
        """The nearest card that way, or 0."""
        at = self.places.at
        if key not in at:
            return next(iter(at), 0)
        x, y = at[key]
        best = 0, math.inf
        for k, (a, b) in at.items():
            along = (a - x) * dx + (b - y) * dy
            across = abs((a - x) * dy) + abs((b - y) * dx)
            if along > 1 and (far := along + across * 2) < best[1] \
                    and (dy or across < ROW / 2):
                best = k, far
        return best[0]

    def _name(self) -> None:
        """For a screen reader: the card that is chosen."""
        n = self.nodes.get(self.chosen)
        self.setAccessibleName(tr(
            "save.journalui.tree_at", quest=", ".join(filter(None, (
                n.title, n.line)))) if n else tr("save.journalui.tree"))
        self.setAccessibleDescription(tr("save.journalui.tree_keys"))

    # -- painting -------------------------------------------------------

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        p.fillRect(self.rect(), QColor(DARK))
        p.save()
        p.translate(self.rect().center())
        p.scale(self.zoom, self.zoom)
        p.translate(-self.middle)
        see = self._seen()
        self._paint_wires(p, see)
        if self.places.loose is not None and self.places.wires:
            y = self.places.loose - 34
            _write(p, QRectF(16, y, 600, 24),
                   tr("save.journalui.tree_loose"), 17, self.family, GOLD,
                   _LEFT | _MID, 1)
        for key in self.nodes:
            box = self.box(key)
            if box.adjusted(-8, -24, 8, 24).intersects(see):
                self._paint_card(p, key, box)
        p.restore()
        self._paint_map(p)
        if self.hasFocus():
            p.setPen(QPen(QColor(PICKED), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.update()

    def focusOutEvent(self, event) -> None:
        super().focusOutEvent(event)
        self.update()

    def _paint_wires(self, p: QPainter, see: QRectF) -> None:
        def mine(w: Wire) -> bool:
            return self.chosen in (w.link.before, w.link.after)
        for hot in (False, True):
            for w, path, end in self._paths:
                if mine(w) != hot or not path.boundingRect().adjusted(
                        -9, -9, 9, 9).intersects(see):
                    continue
                before = self.nodes.get(w.link.before)
                done = before is not None and before.state == DONE
                colour = QColor(TEXT if hot else GOLD if done else "#77746f")
                if not hot:
                    colour.setAlphaF(.42)
                thick = 2.6 if w.link.whole else 1.5
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.setPen(QPen(QColor(DARK), thick + 4))
                p.drawPath(path)
                p.setPen(QPen(colour, thick, Qt.PenStyle.SolidLine if done
                              else Qt.PenStyle.DashLine))
                p.drawPath(path)
                p.setPen(QPen(colour, 1.4))
                p.setBrush(colour if w.link.whole else QColor(DARK))
                p.drawPolygon([end + QPointF(0, -1), end + QPointF(-6, -11),
                               end + QPointF(6, -11)])

    def _paint_card(self, p: QPainter, key: int, box: QRectF) -> None:
        ratio = self.zoom * self.devicePixelRatioF()
        old = self._made.get(key)
        busy = self._rest.isActive() or self._drag is not None
        if old is None or old[0] != ratio and not busy:
            im = _sheet(_W, _H, ratio)
            q = QPainter(im)
            q.setRenderHints(_SMOOTH)
            cut = self._card(q, self.nodes[key])
            q.end()
            old = self._made[key] = ratio, QPixmap.fromImage(im), cut
        p.drawPixmap(box, old[1], QRectF(old[1].rect()))
        n = self.nodes[key]
        if key == self.chosen or key in self.found or key == self._hover:
            strong = key == self.chosen
            p.setBrush(QColor(255, 210, 146, 26 if strong else 12))
            p.setPen(QPen(QColor(PICKED if strong else GOLD),
                          (3 if strong else 1.6) / min(1, self.zoom)))
            p.drawRoundedRect(box.adjusted(-2, -2, 2, 2), 4, 4)
        if self.zoom >= _SMALL:
            for text, y in ((n.above, box.top()), (n.below, box.bottom())):
                if text:
                    self._edge(p, text, box.center().x(), y)

    def _edge(self, p: QPainter, text: str, x: float, y: float) -> None:
        """Small words that lie on the edge of a card."""
        w = min(_W - 20, 14 + 6.4 * len(text))
        box = QRectF(x - w / 2, y - 8, w, 16)
        p.setPen(QPen(QColor("#5b5346"), 1))
        p.setBrush(QColor("#2f2a22"))
        p.drawRoundedRect(box, 8, 8)
        _write(p, box.adjusted(5, 0, -5, 0), text, 11, self.family,
               "#e2cfa9", _CENTRE | _MID, 1)

    def _card(self, p: QPainter, n: Node) -> bool:
        """Paint a whole card at 0, 0. Says whether its title is cut."""
        inner = QRectF(1, 1, _W - 2, _H - 2)
        shape = QPainterPath()
        shape.addRoundedRect(inner, 3, 3)
        p.fillPath(shape, QColor("#1b1c1f" if n.state == UNMET
                                 else "#26241f" if n.state == NOW
                                 else "#222325"))
        small = self.zoom < _SMALL
        im = self.art.get(n.picture.strip()) if n.picture else None
        if im is not None and not small:
            # fades out to the right, like the game's list of quests
            side = _sheet(110, _H, p.device().devicePixelRatio())
            q = QPainter(side)
            q.setRenderHints(_SMOOTH)
            q.setOpacity(.45 if n.state == UNMET else 1)
            _cover(q, im, QRectF(0, 0, 110, _H))
            q.setOpacity(1)
            q.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_DestinationIn)
            fade = QLinearGradient(50, 0, 108, 0)
            fade.setColorAt(0, QColor(0, 0, 0, 255))
            fade.setColorAt(1, QColor(0, 0, 0, 0))
            q.fillRect(QRectF(0, 0, 110, _H), fade)
            q.end()
            p.save()
            p.setClipPath(shape)
            p.drawImage(QRectF(0, 0, 110, _H), side)
            p.restore()
        edge = {DONE: "#5f7350", NOW: GOLD}.get(n.state, "#46474c")
        p.setPen(QPen(QColor(edge), 1.8 if n.state == NOW else 1.2))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(shape)
        colour = "#b9b4b0" if n.state == UNMET else TEXT
        if self.zoom < _TINY:
            fill = QColor(_COLOURS[n.state])
            fill.setAlphaF(.75)
            p.fillPath(shape, fill)
            return True
        if small:
            fits, _h = _write(p, inner.adjusted(24, 3, -8, -3), n.title, 25,
                              self.family, colour, _CENTRE | _MID, 3)
            paint_sign(p, n.state, 14, 14, 9)
            return not fits
        left = 96 if im is not None else 14
        fits, _h = _write(
            p, QRectF(left, 7, _W - left - 8, 46), n.title, 16, self.family,
            colour, _LEFT | _MID, 2)
        paint_sign(p, n.state, left + 7, _H - 19, 6)
        _write(p, QRectF(left + 20, _H - 29, _W - left - 26, 20),
               n.line, 12, self.family,
               GOLD if n.state == NOW else DIM, _LEFT | _MID, 1)
        if n.tracked:
            text = tr("save.journalui.card_tracked")
            wide = max(70, QFontMetrics(game_font(self.family, 11))
                       .horizontalAdvance(text) + 10)
            band = QRectF(_W - wide - 2, 2, wide, 16)
            p.fillRect(band, QColor(58, 50, 38, 240))
            _write(p, band, text, 11, self.family, GOLD, _CENTRE | _MID, 1)
        elif n.dlc:
            band = QRectF(_W - 38, 2, 36, 16)
            p.fillRect(band, QColor("#3b3358"))
            _write(p, band, tr("save.journalui.dlc"), 11, self.family, TEXT,
                   _CENTRE | _MID, 1)
        return not fits

    # -- the small map --------------------------------------------------

    def _map_box(self) -> QRectF:
        """Where the small map is; empty when all of the tree is seen."""
        w, h = self.places.width, self.places.height
        see = self._seen()
        if not self.nodes or see.width() >= w and see.height() >= h \
                or self.width() < 420 or self.height() < 260:
            return QRectF()
        s = min(min(_MAP, self.width() * .2) / w,
                min(_MAP * 1.5, self.height() * .55) / h)
        mw, mh = max(34.0, w * s + 10), max(24.0, h * s + 10)
        return QRectF(_MAP_GAP, self.height() - mh - _MAP_GAP, mw, mh)

    def _map_scale(self, box: QRectF) -> tuple[float, QPointF]:
        w, h = self.places.width, self.places.height
        s = min((box.width() - 10) / w, (box.height() - 10) / h)
        return s, box.center() - QPointF(w, h) * s / 2

    def _map_to(self, at: QPointF) -> None:
        box = self._map_box()
        if not box.isEmpty():
            s, corner = self._map_scale(box)
            self.middle = (at - corner) / s
            self._change()

    def _paint_map(self, p: QPainter) -> None:
        box = self._map_box()
        if box.isEmpty():
            return
        s, corner = self._map_scale(box)
        p.setPen(QPen(QColor("#4a4b50"), 1))
        p.setBrush(QColor("#18191c"))
        p.drawRoundedRect(box, 3, 3)
        for key, n in self.nodes.items():
            b = self.box(key)
            at = corner + b.topLeft() * s
            p.fillRect(QRectF(at.x(), at.y(), max(2.5, b.width() * s),
                              max(2.0, b.height() * s)),
                       QColor(PICKED if key == self.chosen
                              else _COLOURS[n.state]))
        see = self._seen()
        view = QRectF(corner + see.topLeft() * s, see.size() * s) \
            .intersected(box.adjusted(2, 2, -2, -2))
        p.setPen(QPen(QColor(TEXT), 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRect(view)
