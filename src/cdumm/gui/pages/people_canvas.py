"""The people around one person, as the save editor's People page draws them:
whom they answer to above, who answers to them below, friends to the left and
rivals to the right, each kind with a line, a sign and a name of its own.

:class:`TiesView` shows a :class:`Scene`, which ``people_view`` puts together
from the rules in ``cdumm.engine.save_people``. The portraits are the game's
own, read from the user's game files by :class:`Portraits` when they are
needed.
"""
from __future__ import annotations

import logging
import math
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import NamedTuple

from PySide6.QtCore import (
    QObject,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    Qt,
    QThread,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
)
from PySide6.QtWidgets import QAbstractButton, QPushButton, QWidget

from cdumm.engine import people_links as L
from cdumm.engine.game_pictures import GamePictures, game_language
from cdumm.engine.mod_maker_data import Catalog, stoppable
from cdumm.gui.pages.skill_tree_view import (
    _SMOOTH,
    DARK,
    DIM,
    GOLD,
    PICKED,
    TEXT,
    _draw,
    _ring,
    game_font,
)
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

__all__ = ["FACTION", "PLACE", "STYLES", "Face", "Frame",
           "PeopleArt", "PersonCard", "Portraits", "Scene", "TiesView",
           "load_art", "paint_face", "paint_sign"]

#: kinds of frames besides those of ``people_links``
FACTION, PLACE = "faction", "place"


@dataclass(frozen=True)
class Style:
    """How a kind of tie looks. The sign and the line tell it too, for who
    can't tell the colours apart."""

    colour: str
    #: the key of its name
    label: str
    pen: Qt.PenStyle = Qt.PenStyle.SolidLine
    width: float = 2.0
    double: bool = False

    @property
    def name(self) -> str:
        return tr(self.label)


STYLES = {
    L.FAMILY: Style(GOLD, "save.people.kind_family", double=True),
    L.SERVES: Style("#e8e4e0", "save.people.kind_serves"),
    FACTION: Style("#a3a6ae", "save.people.kind_faction",
                   Qt.PenStyle.DotLine),
    L.FRIEND: Style("#9ed27a", "save.people.kind_friends", width=3),
    L.RIVAL: Style("#ff7a6e", "save.people.kind_rivals",
                   Qt.PenStyle.DashLine, 3),
    L.LOVE: Style("#ff9fc4", "save.people.kind_love", double=True),
    L.KNOWN: Style("#9dbfff", "save.people.kind_known",
                   Qt.PenStyle.DashDotLine),
}
_SCENE_ART = ("cd_skilltree_bg_image_deco_00_1024x1024",
              "cd_portraitimage_character_bg")
#: the largest a portrait is kept
_LARGEST = 300


# ── the art ────────────────────────────────────────────────────────────


@dataclass
class PeopleArt:
    """The game's font and pictures, and where to get the portraits."""

    font: bytes | None = None
    pictures: dict[str, QImage] = field(default_factory=dict)
    source: GamePictures | None = None

    def get(self, name: str) -> QImage | None:
        return self.pictures.get(name)


def _image(got: tuple[int, int, bytes] | None) -> QImage | None:
    if got is None:
        return None
    w, h, data = got
    return QImage(data, w, h, w * 4, QImage.Format.Format_RGBA8888
                  ).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def load_art(catalog: Catalog) -> PeopleArt:
    """Read what the page is drawn with (some seconds: call it from a
    worker)."""
    source = GamePictures(catalog)
    out = PeopleArt(source.font(game_language(catalog)), source=source)
    for name in _SCENE_ART:
        if (im := _image(source.get(name))) is not None:
            out.pictures[name] = im
    source.done()
    return out


class Portraits(QThread):
    """The people's pictures by the game's name for them, read on this
    thread. What was asked for last comes first."""

    arrived = Signal(str)
    _read = Signal(str, object)              # QImage or None

    _WAITING, _KEPT = 120, 260

    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._source: GamePictures | None = None
        self._wanted: OrderedDict[str, None] = OrderedDict()
        self._wake = threading.Condition()
        self._ending = False
        self._kept: OrderedDict[str, QImage | None] = OrderedDict()
        #: asked for, and not here yet
        self._coming: set[str] = set()
        self._read.connect(self._keep, Qt.ConnectionType.QueuedConnection)

    def use(self, source: GamePictures | None) -> None:
        with self._wake:
            self._source = source
            self._wanted.clear()
        self._kept.clear()
        self._coming.clear()
        if source is not None and not self.isRunning() and not self._ending:
            self.start(QThread.Priority.LowPriority)

    def get(self, name: str) -> QImage | None:
        """The picture if it is here; else it is fetched and ``arrived``
        says so."""
        if not name or self._source is None:
            return None
        if name in self._kept:
            self._kept.move_to_end(name)
            return self._kept[name]
        with self._wake:
            if name in self._wanted or name not in self._coming:
                self._coming.add(name)
                self._wanted[name] = None
                self._wanted.move_to_end(name)
            while len(self._wanted) > self._WAITING:
                self._coming.discard(self._wanted.popitem(last=False)[0])
            self._wake.notify()
        return None

    @property
    def busy(self) -> bool:
        return bool(self._coming)

    def _keep(self, name: str, image: QImage | None) -> None:
        self._coming.discard(name)
        self._kept[name] = image
        while len(self._kept) > self._KEPT:
            self._kept.popitem(last=False)
        self.arrived.emit(name)

    def run(self) -> None:
        while True:
            with self._wake:
                while not self._wanted and not self._ending:
                    self._wake.wait()
                if self._ending:
                    return
                name = next(reversed(self._wanted))
                source = self._source
            image = None
            try:
                with stoppable(lambda: self._ending):
                    image = _image(source.get(name, _LARGEST))
            except Exception as e:  # noqa: BLE001 - only a picture
                logger.debug("people: picture of %s: %s", name, e)
            with self._wake:
                current = source is self._source
                self._wanted.pop(name, None)
                if not self._wanted:
                    source.done()
            if current:
                self._read.emit(name, image)

    def end(self, timeout_ms: int = 60000) -> bool:
        with self._wake:
            self._ending = True
            self._wanted.clear()
            self._wake.notify_all()
        if self.isRunning():                # somebody waits for it now
            self.setPriority(QThread.Priority.NormalPriority)
        return self.wait(timeout_ms)


# ── signs ──────────────────────────────────────────────────────────────


def paint_sign(p: QPainter, kind: str, x: float, y: float, d: float = 22
               ) -> None:
    """The sign of a kind of tie, on a round ground of its colour."""
    s = STYLES[kind]
    p.save()
    p.translate(x, y)
    p.scale(d / 22, d / 22)
    p.setPen(QPen(QColor(DARK), 2))
    p.setBrush(QColor(s.colour))
    p.drawEllipse(QPointF(0, 0), 11, 11)
    pen = QPen(QColor("#17181b"), 2.2, Qt.PenStyle.SolidLine,
               Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(Qt.BrushStyle.NoBrush)
    if kind == L.RIVAL:                     # two that cross
        p.drawLine(QPointF(-4, -4), QPointF(4, 4))
        p.drawLine(QPointF(4, -4), QPointF(-4, 4))
    elif kind == L.FRIEND:                  # two rings in each other
        p.drawEllipse(QPointF(-2.6, 0), 3.9, 3.9)
        p.drawEllipse(QPointF(2.6, 0), 3.9, 3.9)
    elif kind == L.LOVE:
        heart = QPainterPath(QPointF(0, 6))
        heart.cubicTo(-10, -1, -4.5, -8, 0, -2.6)
        heart.cubicTo(4.5, -8, 10, -1, 0, 6)
        p.fillPath(heart, QColor("#17181b"))
    elif kind == L.FAMILY:                  # a small house
        p.drawPolyline([QPointF(-6, -.5), QPointF(0, -6), QPointF(6, -.5)])
        p.drawPolyline([QPointF(-4, 0), QPointF(-4, 5), QPointF(4, 5),
                        QPointF(4, 0)])
    elif kind == L.SERVES:                  # one below the other
        p.drawPolyline([QPointF(-4.5, -4.5), QPointF(0, -.5),
                        QPointF(4.5, -4.5)])
        p.drawPolyline([QPointF(-4.5, .5), QPointF(0, 4.5),
                        QPointF(4.5, .5)])
    elif kind == FACTION:                   # a flag
        p.drawLine(QPointF(-4, -6), QPointF(-4, 6))
        p.setBrush(QColor("#17181b"))
        p.drawPolygon([QPointF(-3.5, -5.5), QPointF(5, -5.5),
                       QPointF(2.6, -2.5), QPointF(5, .5),
                       QPointF(-3.5, .5)])
    else:                                   # three dots
        p.setBrush(QColor("#17181b"))
        p.setPen(Qt.PenStyle.NoPen)
        for i in (-4.4, 0, 4.4):
            p.drawEllipse(QPointF(i, 0), 1.6, 1.6)
    p.restore()


def paint_line(p: QPainter, kind: str, path: QPainterPath) -> None:
    s = STYLES[kind]
    if s.double:
        p.strokePath(path, QPen(QColor(s.colour), 5))
        p.strokePath(path, QPen(QColor(DARK), 1.8))
        return
    p.strokePath(path, QPen(QColor(s.colour), s.width, s.pen))


def _lock(p: QPainter, x: float, y: float) -> None:
    p.save()
    p.translate(x, y)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(18, 19, 22, 220))
    p.drawEllipse(QPointF(0, 0), 11, 11)
    p.setPen(QPen(QColor(GOLD), 1.8))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawArc(QRectF(-3, -6.5, 6, 8), 0, 180 * 16)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(GOLD))
    p.drawRoundedRect(QRectF(-4.8, -2, 9.6, 7), 1, 1)
    p.restore()


# ── faces ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Face:
    """Somebody as a card shows them."""

    id: object = None
    name: str = ""
    picture: str = ""
    #: None when there is none
    trust: int | None = None
    changed: bool = False
    #: it can't be changed
    locked: bool = False
    #: the player doesn't know them, but asked to see everybody
    unmet: bool = False
    #: what they are to the one in the middle, as a sentence
    words: str = ""


def paint_face(p: QPainter, art: PeopleArt | None, r: QRectF, face: Face,
               image: QImage | None, family: str) -> None:
    """The picture of somebody, or the first letter of their name."""
    p.save()
    p.setClipRect(r)
    p.fillRect(r, QColor("#2c2d31"))
    if face.unmet:
        p.setOpacity(.45)
    c = r.center()
    ground = art.get("cd_portraitimage_character_bg") if art else None
    if ground is not None:
        side = max(r.width(), r.height())
        _draw(p, ground, c.x(), c.y(), side, side)
    if image is not None:
        k = max(r.width() / image.width(), r.height() / image.height())
        # heads are at the top of the higher ones
        h = image.height() * k
        _draw(p, image, c.x(), r.top() + h / 2, image.width() * k, h)
    else:
        p.setPen(QColor("#c9c2bb"))
        p.setFont(game_font(family, max(12, int(r.height() * .45))))
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, face.name[:1] or "?")
    p.restore()


def paint_bar(p: QPainter, r: QRectF, value: int, changed: bool) -> None:
    """A Trust from 0 to 100, with marks at the steps of the game."""
    p.save()
    p.setPen(QPen(QColor("#5b5c61"), 1))
    p.setBrush(QColor("#18191c"))
    p.drawRect(r)
    inner = r.adjusted(1, 1, -1, -1)
    share = max(0, min(100, value)) / 100
    p.fillRect(QRectF(inner.left(), inner.top(), inner.width() * share,
                      inner.height()), QColor(PICKED if changed else GOLD))
    p.setPen(QPen(QColor("#17181b" if share > .5 else "#8a8b90"), 1))
    x = inner.left() + inner.width() / 2
    p.drawLine(QPointF(x, inner.top()), QPointF(x, inner.bottom()))
    p.restore()


class PersonCard(QAbstractButton):
    """Somebody with their picture, name and Trust. A click goes to them."""

    SMALL, BIG = QSize(108, 152), QSize(182, 246)

    def __init__(self, parent: QWidget, view: TiesView, face: Face,
                 kind: str = "", big: bool = False):
        super().__init__(parent)
        self.view, self.face, self.kind, self.big = view, face, kind, big
        self.resize(self.BIG if big else self.SMALL)
        self.setText(face.name)
        trust = tr("save.people.card_no_trust") if face.trust is None \
            else tr("save.people.card_trust_changed" if face.changed
                    else "save.people.card_trust", n=face.trust)
        self.setAccessibleName(", ".join(filter(None, (
            face.name, trust,
            tr("save.people.card_unmet") if face.unmet else "",
            tr("save.people.card_locked") if face.locked else ""))))
        self.setAccessibleDescription(face.words)
        self.setToolTip("\n".join(filter(None, (
            face.words or face.name, trust[:1].upper() + trust[1:],
            tr("save.people.card_unmet_tip")
            if face.unmet else ""))))
        if big:
            self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        else:
            self.setCursor(Qt.CursorShape.PointingHandCursor)

    def sizeHint(self) -> QSize:
        return self.size()

    def focusInEvent(self, event) -> None:
        super().focusInEvent(event)
        self.view.card_focused.emit(self)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        f, w, h = self.face, self.width(), self.height()
        hot = self.hasFocus() or self.underMouse() and not self.big
        body = QRectF(1.5, 1.5, w - 3, h - 3)
        p.fillRect(body, QColor("#1b1c20"))
        name_h, bar_h = (46, 26) if self.big else (34, 20)
        face = QRectF(4, 4, w - 8, h - 8 - name_h - bar_h)
        paint_face(p, self.view.art, face, f,
                   self.view.portraits.get(f.picture)
                   if self.view.portraits else None, self.view.family)
        p.setPen(QColor(DIM if f.unmet else TEXT))
        font = game_font(self.view.family, 17 if self.big else 13)
        p.setFont(font)
        p.drawText(QRectF(4, face.bottom() + 2, w - 8, name_h - 2),
                   Qt.AlignmentFlag.AlignCenter
                   | Qt.TextFlag.TextWordWrap,
                   _two_lines(f.name, QFontMetricsF(font), w - 10))
        y = h - bar_h - 3
        p.setFont(game_font(self.view.family, 15 if self.big else 12))
        if f.trust is None:
            p.setPen(QColor("#8d8a87"))
            p.drawText(QRectF(4, y, w - 8, bar_h - 2),
                       Qt.AlignmentFlag.AlignCenter,
                       tr("save.people.card_none"))
        else:
            number = 38 if self.big else 30
            paint_bar(p, QRectF(9, y + bar_h / 2 - 5, w - 18 - number, 7),
                      f.trust, f.changed)
            p.setPen(QColor(PICKED if f.changed else GOLD))
            p.drawText(QRectF(w - number - 8, y - 1, number, bar_h - 2),
                       Qt.AlignmentFlag.AlignRight
                       | Qt.AlignmentFlag.AlignAbsolute
                       | Qt.AlignmentFlag.AlignVCenter, str(f.trust))
        edge = PICKED if self.hasFocus() else GOLD if hot or self.big \
            else "#6d6f75"
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.setPen(QPen(QColor(edge), 2.4 if self.big or self.hasFocus()
                      else 1.4, Qt.PenStyle.DashLine if f.unmet
                      else Qt.PenStyle.SolidLine))
        p.drawRect(body)
        if self.kind in STYLES:
            paint_sign(p, self.kind, 15, 15, 20)
        if f.locked and f.trust is not None:
            _lock(p, w - 16, 16)
        p.end()


def _two_lines(name: str, m: QFontMetricsF, width: float) -> str:
    """A name on at most two lines."""
    if m.horizontalAdvance(name) <= width:
        return name
    words, first = name.split(" "), ""
    while words and m.horizontalAdvance(f"{first} {words[0]}".strip()
                                        ) <= width:
        first = f"{first} {words.pop(0)}".strip()
    if not first:
        first, words = words[0], words[1:]
    return "\n".join(m.elidedText(t, Qt.TextElideMode.ElideRight, width)
                     for t in (first, " ".join(words)) if t)


# ── the picture as a whole ─────────────────────────────────────────────

ABOVE, BELOW, LEFT, RIGHT, BOX = "above", "below", "left", "right", "box"


@dataclass(frozen=True)
class Frame:
    """People of the same kind to the one in the middle."""

    #: ABOVE, BELOW, LEFT, RIGHT, or BOX: without a line
    where: str
    kind: str
    title: str
    faces: tuple[Face, ...] = ()
    note: str = ""


@dataclass(frozen=True)
class Scene:
    """Somebody and the people around them."""

    middle: Face
    frames: tuple[Frame, ...] = ()
    #: at the bottom
    notes: tuple[str, ...] = ()


class _Size(NamedTuple):
    w: float
    h: float


@dataclass
class _Placed:
    """A frame with its cards."""

    frame: Frame
    rect: QRectF = field(default_factory=QRectF)
    cards: list[PersonCard] = field(default_factory=list)
    more: QPushButton | None = None


_GAP, _PAD, _HEAD = 10, 12, 36
#: free at the sides, for lines to go along
_EDGE = 26
#: how many cards of a frame are shown before the rest is asked for
_FIRST = 12


class TiesView(QWidget):
    """The picture. It is as high as it needs to be for its width."""

    #: ``Face.id`` of the card that was clicked
    picked = Signal(object)
    #: a card that has to be in sight
    card_focused = Signal(object)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.art: PeopleArt | None = None
        self.portraits: Portraits | None = None
        self.family = ""
        self.scene: Scene | None = None
        self._placed: list[_Placed] = []
        self._middle: PersonCard | None = None
        self._open: set[tuple[str, str]] = set()
        self._beside = False
        self._notes: list[tuple[QRectF, str]] = []

    # -- what is shown --------------------------------------------------

    def show_scene(self, scene: Scene | None) -> None:
        """Show somebody. The same person again keeps what was unfolded and
        the card that has the focus."""
        old, held = self.scene, None
        if old is None or scene is None or old.middle.id != scene.middle.id:
            self._open.clear()
        else:
            held = next((c.face.id for c in self.cards if c.hasFocus()),
                        None)
        self.scene = scene
        self._build()
        for c in self.cards:
            if held is not None and c.face.id == held:
                c.setFocus()
                break

    @property
    def cards(self) -> list[PersonCard]:
        """The cards around the one in the middle."""
        return [c for f in self._placed for c in f.cards]

    def _build(self) -> None:
        for f in self._placed:
            for w in (*f.cards, f.more):
                if w is not None:
                    w.hide()
                    w.deleteLater()
        if self._middle is not None:
            self._middle.hide()
            self._middle.deleteLater()
        self._placed, self._middle = [], None
        if self.scene is not None:
            self._middle = PersonCard(self, self, self.scene.middle, big=True)
            for frame in self.scene.frames:
                self._placed.append(self._fill(frame))
        self._arrange()

    def _fill(self, frame: Frame) -> _Placed:
        out = _Placed(frame)
        at = frame.where, frame.kind + frame.title
        shown = frame.faces if at in self._open \
            or len(frame.faces) <= _FIRST + 1 else frame.faces[:_FIRST]
        for face in shown:
            c = PersonCard(self, self, face, frame.kind)
            c.clicked.connect(lambda _c=False, i=face.id: self.picked.emit(i))
            out.cards.append(c)
        if len(shown) < len(frame.faces):
            b = out.more = QPushButton(
                tr("save.people.show_all", n=len(frame.faces)), self)
            b.setProperty("part", "")
            b.setFont(game_font(self.family, 13))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setAccessibleName(tr("save.people.show_all_of",
                                   title=frame.title, n=len(frame.faces)))
            b.clicked.connect(lambda: self._unfold(at))
        return out

    def _unfold(self, at: tuple[str, str]) -> None:
        self._open.add(at)
        self._build()

    def use(self, art: PeopleArt | None, family: str,
            portraits: Portraits) -> None:
        self.art, self.family, self.portraits = art, family, portraits
        self._build()

    # -- places ---------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if event.size().width() != event.oldSize().width():
            self._arrange()

    def _size_of(self, f: _Placed, width: float) -> tuple[_Size, int]:
        """How big a frame is that may be ``width`` wide, and how many cards
        a line has."""
        w, h = PersonCard.SMALL.width(), PersonCard.SMALL.height()
        n = max(1, len(f.cards))
        fit = max(1, int((width - 2 * _PAD + _GAP) // (w + _GAP)))
        a_line = min(fit, n)
        lines = math.ceil(len(f.cards) / a_line)
        m = QFontMetricsF(game_font(self.family, 14))
        head = 32 + m.horizontalAdvance(f.frame.title)
        wide = max(a_line * (w + _GAP) - _GAP, min(head, width - 2 * _PAD))
        if f.frame.note:
            wide = max(wide, min(width - 2 * _PAD, 300))
        note = self._note_height(f.frame.note, wide)
        high = _HEAD + note + lines * (h + _GAP) - (_GAP if lines else 0) \
            + _PAD + (38 if f.more is not None else 0)
        return _Size(wide + 2 * _PAD, high), a_line

    def _note_height(self, text: str, width: float) -> float:
        if not text:
            return 0
        m = QFontMetricsF(game_font(self.family, 12))
        return m.boundingRect(QRectF(0, 0, width, 1000),
                              Qt.TextFlag.TextWordWrap, text).height() + 6

    def _put(self, f: _Placed, x: float, y: float, width: float
             ) -> float:
        """Put a frame there and say where it ends."""
        size, a_line = self._size_of(f, width)
        f.rect = QRectF(x, y, size.w, size.h)
        w, h = PersonCard.SMALL.width(), PersonCard.SMALL.height()
        top = y + _HEAD + self._note_height(f.frame.note, size.w - 2 * _PAD)
        for i, c in enumerate(f.cards):
            c.move(QPoint(round(x + _PAD + i % a_line * (w + _GAP)),
                          round(top + i // a_line * (h + _GAP))))
            c.show()
        if f.more is not None:
            b = f.more
            b.resize(b.sizeHint().width() + 20, 28)
            b.move(round(x + _PAD), round(y + size.h - _PAD - 28))
            b.show()
        return y + size.h

    def _row(self, frames: list[_Placed], y: float, width: float
             ) -> float:
        """Frames beside each other as far as there is room."""
        lines: list[list[_Placed]] = []
        left = 0.0
        for f in frames:
            size, _n = self._size_of(f, width)
            if not lines or size.w + 24 > left:
                lines.append([])
                left = width + 24
            lines[-1].append(f)
            left -= size.w + 24
        for line in lines:
            total = sum(self._size_of(f, width)[0].w for f in line) \
                + 24 * (len(line) - 1)
            x, end = _EDGE + (width - total) / 2, y
            for f in line:
                end = max(end, self._put(f, x, y, width))
                x += f.rect.width() + 24
            y = end + 30
        return y - 30 if lines else y

    def _arrange(self) -> None:
        if self._middle is None:
            self.setMinimumHeight(0)
            self.update()
            return
        width = max(300, self.width()) - 2.0 * _EDGE
        by: dict[str, list[_Placed]] = {}
        for f in self._placed:
            by.setdefault(f.frame.where, []).append(f)
        y = 20.0
        if ABOVE in by:
            y = self._row(by[ABOVE], y, width) + 44
        big = PersonCard.BIG
        side = (width - big.width()) / 2 - 46
        self._beside = side >= PersonCard.SMALL.width() + 2 * _PAD
        cx = _EDGE + width / 2
        ends = [y + big.height()]
        if self._beside:
            for where in (LEFT, RIGHT):
                at = y
                for f in by.get(where, ()):
                    size, _n = self._size_of(f, side)
                    x = cx - big.width() / 2 - 46 - size.w \
                        if where == LEFT else cx + big.width() / 2 + 46
                    at = self._put(f, x, at, side) + 16
                ends.append(at - 16)
        mid = y
        self._middle.move(round(cx - big.width() / 2), round(mid))
        self._middle.show()
        y = max(ends)
        if not self._beside:
            for where in (LEFT, RIGHT):
                if where in by:
                    y = self._row(by[where], y + 40, width)
        for where, gap in ((BELOW, 44), (BOX, 34)):
            if where in by:
                y = self._row(by[where], y + gap, width)
        y += 18
        self._notes = []
        for text in self.scene.notes:
            h = self._note_height(text, width - 40) + 8
            self._notes.append((QRectF(_EDGE, y, width, h), text))
            y += h + 6
        self.setMinimumHeight(round(y + 12))
        self.update()

    # -- drawing --------------------------------------------------------

    def _path(self, f: _Placed, lane: int) -> QPainterPath:
        """The way from the one in the middle to a frame."""
        c = QRectF(self._middle.geometry())
        r, where = f.rect, f.frame.where
        if where in (LEFT, RIGHT) and self._beside:
            y = max(r.top() + 20, min(r.bottom() - 20, c.center().y()))
            x = r.right() if where == LEFT else r.left()
            start = QPointF(c.left() if where == LEFT else c.right(),
                            max(c.top() + 20, min(c.bottom() - 20, y)))
            out = QPainterPath(start)
            half = (start.x() + x) / 2
            out.lineTo(half, start.y())
            out.lineTo(half, y)
            out.lineTo(x, y)
            return out
        up = r.bottom() < c.top() + 1
        # beside each other where they begin, when there is more than one
        same = [g for g in self._placed if g.frame.kind in STYLES
                and g.frame.where == where]
        aside = (same.index(f) - (len(same) - 1) / 2) * 12
        a = QPointF(c.center().x() + aside, c.top() if up else c.bottom())
        end = QPointF(r.center().x(), r.bottom() if up else r.top())
        out = QPainterPath(a)
        way = -1 if up else 1
        between = [g.rect for g in self._placed if min(a.y(), end.y())
                   < g.rect.center().y() < max(a.y(), end.y())
                   and not (self._beside and g.frame.where in (LEFT, RIGHT))]
        if between:
            # along the edge of the page, past what is in between
            k = lane % 3
            first = max(r.bottom() for r in between) if up \
                else min(r.top() for r in between)
            turn, near = first - way * (10 + 5 * k), end.y() - way * (
                18 + 4 * k)
            out.lineTo(a.x(), turn)
            out.lineTo(6 + 7 * k, turn)
            out.lineTo(6 + 7 * k, near)
            out.lineTo(end.x(), near)
        else:
            if len(same) == 1:              # no small step in the line
                a.setX(max(c.left() + 10, min(c.right() - 10, end.x())))
                out = QPainterPath(a)
            # who is farther to the side turns first, so none cross
            order = sorted(same, key=lambda g: abs(
                g.rect.center().x() - c.center().x()))
            turn = end.y() - way * (18 + 5 * (order.index(f) % 5))
            out.lineTo(a.x(), turn)
            out.lineTo(end.x(), turn)
        out.lineTo(end)
        return out

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        p.fillRect(event.rect(), QColor(DARK))
        if self._middle is None:
            p.end()
            return
        c = QPointF(self._middle.geometry().center())
        if self.art is not None:
            _draw(p, self.art.get(_SCENE_ART[0]), c.x(), c.y(), 760, 760, .1)
        for d, w, o in ((330, 1, .14), (560, 2, .07), (580, 1, .07),
                        (860, 3, .05)):
            _ring(p, c.x(), c.y(), d, w, o)
        tied = [f for f in self._placed if f.frame.kind in STYLES
                and f.frame.where != BOX]
        paths = [(f, self._path(f, i)) for i, f in enumerate(tied)]
        for f, path in paths:
            paint_line(p, f.frame.kind, path)
        for f in self._placed:
            self._paint_frame(p, f)
        for f, path in paths:
            at = path.pointAtPercent(.5 if f.frame.where in (LEFT, RIGHT)
                                     and self._beside else 1)
            paint_sign(p, f.frame.kind, at.x(), at.y(), 24)
        p.setFont(game_font(self.family, 12))
        for r, text in self._notes:
            p.setPen(QPen(QColor("#3a3b40"), 1))
            p.setBrush(QColor(30, 31, 35, 235))
            p.drawRoundedRect(r, 3, 3)
            p.setPen(QColor(DIM))
            p.drawText(r.adjusted(20, 0, -20, 0),
                       Qt.AlignmentFlag.AlignVCenter
                       | Qt.TextFlag.TextWordWrap, text)
        p.end()

    def _paint_frame(self, p: QPainter, f: _Placed) -> None:
        style = STYLES.get(f.frame.kind)
        colour = QColor(style.colour if style else "#7a7c83")
        p.setBrush(QColor(24, 25, 29, 238))
        p.setPen(QPen(colour if f.frame.where != BOX
                      else QColor("#55575e"), 1.4,
                      style.pen if style and f.frame.where != BOX
                      else Qt.PenStyle.SolidLine))
        p.drawRoundedRect(f.rect, 4, 4)
        x = f.rect.left() + _PAD
        if style is not None and f.frame.where == BOX:
            paint_sign(p, f.frame.kind, x + 8, f.rect.top() + 21, 18)
            x += 24
        p.setPen(colour)
        font = game_font(self.family, 14)
        p.setFont(font)
        r = QRectF(x, f.rect.top() + 10, f.rect.right() - x - _PAD, 24)
        p.drawText(r, Qt.AlignmentFlag.AlignLeft
                   | Qt.AlignmentFlag.AlignVCenter,
                   QFontMetricsF(font).elidedText(
                       f.frame.title, Qt.TextElideMode.ElideRight,
                       r.width()))
        if f.frame.note:
            p.setPen(QColor(DIM))
            p.setFont(game_font(self.family, 12))
            p.drawText(QRectF(f.rect.left() + _PAD, f.rect.top() + _HEAD - 2,
                              f.rect.width() - 2 * _PAD, 1000),
                       Qt.TextFlag.TextWordWrap, f.frame.note)
