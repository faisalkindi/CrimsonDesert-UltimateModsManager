"""The world map as the save editor draws it, from the player's own game
files: the game's painted map with the fog of a save over it, and the things
on it as pins. ``world_map_view`` is what lies around it.

WHERE THE PAINTED MAP LIES
--------------------------
It is 25 by 25 squares, each a picture where a pixel says how far it is from
an edge (of the land, a road, ...), so an edge stays sharp however near it
is. It begins at -19456, 8192 in the world and is 30720 wide: measured on
game 2.07.03, where moving or stretching it by a little already puts
hundreds of the map's 36,000 things in the water.

Places here are pixels of the map's fog, 10 by 10 in the world
(``Point.pixel``). To stay smooth the map is made in squares, a few for each
frame, over a rough picture of all of it.
"""
from __future__ import annotations

import logging
import math
import time
from array import array
from collections.abc import Callable
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFontMetricsF,
    QImage,
    QPainter,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QWidget

from cdumm.engine import map_tables as T
from cdumm.engine import save_map as M
from cdumm.engine.game_pictures import GamePictures, game_language
from cdumm.engine.mod_maker_data import Catalog, LoadCancelled
from cdumm.gui.pages.skill_tree_view import (
    _SMOOTH,
    DARK,
    DIM,
    GOLD,
    PICKED,
    TEXT,
    _draw,
    _letters,
    _sheet,
    game_font,
)
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

__all__ = ["MapArt", "MapCanvas", "Pin", "Veil", "load_art", "paint_pin",
           "veils"]

#: squares a side, and where they are in pixels of the fog
_SQUARES, _SQUARE = 25, 122.88
_LEFT, _TOP = T.pixel(-19456, 8192)
#: the part of the painted map that has fog
WORLD = QRectF(_LEFT, _TOP, _SQUARES * _SQUARE, T.SIZE - _TOP)
#: what is kept of each square: pixels a side, and more around it
_KEPT, _MORE = 256, 2
#: the rough picture's squares
_ROUGH = 40
_NEAREST = 5.0
#: how long making squares may take in one frame, in seconds, and how many
#: pixels of them are kept
_BUDGET, _MOST_KEPT = .012, 24_000_000

SEA, LAND = "#8e9caa", "#d3ccb8"
#: layer -> (which picture of the game, its lines' colour, strength)
_LINES = {"height": ("land_2", "#7c7f5b", .5),
          "mountain": ("mountain", "#6f7452", .75),
          "road": ("road", "#8a6f4d", .85),
          "wagon": ("road_wagon", "#8a6f4d", .5)}
FOG, GAIN, SHUT = "#59606b", "#ffd98a", "#2c2f3a"

#: card -> the colour of its pins
COLOURS = {
    f"{M.TRAVEL}ground": "#7cc4ff", f"{M.TRAVEL}sky": "#b9a5ff",
    f"{M.TRAVEL}sea": "#5fe0c8", f"{M.POINTS}chests": "#ffc45c",
    f"{M.POINTS}camps": "#ff9166", f"{M.POINTS}boxes": "#f2e3b3",
    f"{M.POINTS}bells": "#ffe45c", f"{M.POINTS}games": "#ff8fc8",
    f"{M.POINTS}plants": "#8fdc72", f"{M.POINTS}ores": "#c9d3de",
    f"{M.POINTS}ruins": "#7f93b8"}
_KINDS = {f"{start}{k.id}": k for start, kinds in (
    (M.TRAVEL, T.TRAVEL), (M.POINTS, T.KINDS)) for k in kinds}
#: the state of a pin that is chosen, and of one that is to be taken out; the
#: others are the engine's
WANT, GONE = "want", "gone"
_OUT = "#b3402f"
#: pins narrower than this have no icon
_TOO_SMALL = 15
#: near ones of a kind are drawn as one: as the first of these
_ORDER = {WANT: 0, GONE: 0, M.ADD: 1, M.HAVE: 2, M.HELD: 3}


def title_of(card: str) -> str:
    """What a card's pins are."""
    return _KINDS[card].title


# ── the art ────────────────────────────────────────────────────────────


@dataclass
class MapArt:
    """The game's pictures and font. Without the painted map the regions are
    drawn in flat colours, and without icons the pins have letters."""

    #: layer -> square -> its picture, or the one value it has everywhere
    layers: dict[str, dict[tuple[int, int], QImage | int]] = field(
        default_factory=dict)
    patterns: dict[str, QImage] = field(default_factory=dict)
    #: type of a point -> its icon
    icons: dict[int, QImage] = field(default_factory=dict)
    font: bytes | None = None
    #: the regions, for when the painted map isn't there
    regions: QImage | None = None
    #: all of it, small
    rough: QImage | None = None
    _tables: dict[tuple, list[int]] = field(default_factory=dict)

    @property
    def painted(self) -> bool:
        return "land" in self.layers


def _image(got: tuple[int, int, bytes]) -> QImage:
    w, h, data = got
    return QImage(data, w, h, w * 4, QImage.Format.Format_RGBA8888
                  ).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)


def _read_layer(pictures: GamePictures, name: str,
                go_on: Callable[[], None]) -> dict:
    """One layer of the painted map; empty unless every square is there."""
    from PIL import Image
    n = _SQUARES
    whole = Image.new("L", (n * _KEPT, n * _KEPT))
    flat: dict[tuple[int, int], int] = {}
    for x in range(n):
        go_on()
        for y in range(n):
            got = pictures.grey(f"cd_worldmap_{name}_sdf_51200x51200_{x}_{y}")
            if got is None:
                return {}
            w, h, data = got
            box = (x * _KEPT, y * _KEPT, (x + 1) * _KEPT, (y + 1) * _KEPT)
            if data.count(data[0]) == len(data):
                flat[x, y] = data[0]
                whole.paste(data[0], box)
            else:
                whole.paste(Image.frombytes("L", (w, h), data).resize(
                    (_KEPT, _KEPT), Image.Resampling.BOX), box)
    out: dict[tuple[int, int], QImage | int] = dict(flat)
    side = _KEPT + 2 * _MORE
    for x in range(n):
        for y in range(n):
            if (x, y) not in flat:
                left, top = x * _KEPT - _MORE, y * _KEPT - _MORE
                out[x, y] = QImage(
                    whole.crop((left, top, left + side, top + side)
                               ).tobytes(), side, side, side,
                    QImage.Format.Format_Grayscale8).copy()
    return out


def _region_picture(book: T.MapBook) -> QImage | None:
    """The regions in flat colours of our own."""
    if book.land is None:
        return None
    side, colours = book.land.small(4)
    shade = {}
    for c in set(colours):
        shade[c] = QColor(SEA).rgb() if not c or c in book.away else QColor.fromHsv(
            c * 47 % 360, 45 + c * 13 % 40, 165 + c * 29 % 50).rgb()
    data = array("I", (shade[c] for c in colours)).tobytes()
    return QImage(data, side, side, side * 4, QImage.Format.Format_RGB32
                  ).copy()


def load_art(catalog: Catalog, book: T.MapBook,
             cancelled: Callable[[], bool] = lambda: False) -> MapArt:
    """Read everything the map is drawn with (a few seconds: call it from a
    worker). The map can be used without it, so it never fails."""
    def go_on() -> None:
        if cancelled():
            raise LoadCancelled
    try:
        out = _read_art(catalog, book, go_on)
    except LoadCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - decoration
        logger.warning("save map: pictures not read: %s", type(e).__name__)
        out = MapArt()
    if not out.painted:
        out.regions = _region_picture(book)
    go_on()
    out.rough = _rough(out)
    return out


def _read_art(catalog: Catalog, book: T.MapBook,
              go_on: Callable[[], None]) -> MapArt:
    pictures = GamePictures(catalog)
    go_on()
    out = MapArt(font=pictures.font(game_language(catalog)))
    if land := _read_layer(pictures, "land", go_on):
        out.layers["land"] = land
        for layer, (name, _colour, _strength) in _LINES.items():
            if got := _read_layer(pictures, name, go_on):
                out.layers[layer] = got
    for name in ("paper", "sea", "cloud"):
        if got := pictures.get(f"cd_worldmap_{name}_pattern", 256):
            out.patterns[name] = _image(got)
    names = {t: p for t, (_name, p) in book.looks.items()}
    icons = pictures.all(names.values(), 64)
    pictures.done()
    out.icons = {t: _image(icons[p]) for t, p in names.items() if p in icons}
    return out


# ── the map itself ─────────────────────────────────────────────────────


def _mix(a: QColor, b: QColor, part: float) -> QColor:
    return QColor.fromRgbF(*(x + (y - x) * part for x, y in zip(
        a.getRgbF()[:3], b.getRgbF()[:3], strict=True)))


def _table(art: MapArt, layer: str, scale: float) -> list[int]:
    """The colours for a layer's values, soft by a pixel at its edges when
    it is drawn at ``scale``."""
    at = layer, round(scale, 3)
    if at in art._tables:
        return art._tables[at]
    # the values change by about 8 from one kept pixel to the next
    soft = max(2.0, min(60.0, 5 / scale))

    def over(v: float) -> float:
        return max(0.0, min(1.0, (v - 128) / soft + .5))
    out = []
    if layer == "land":
        inside, line, near = QColor(LAND), QColor("#53553c"), QColor("#66747f")
        for v in range(256):
            a = over(v)
            edge = max(0.0, 1 - abs(v - 128) / (soft * 1.3 + 3))
            # the sea is darker near the coast
            shore = max(0.0, min(1.0, (v - 40) / 88)) * .55 * (1 - a)
            c = _mix(near, _mix(inside, line, edge * .85), a)
            c.setAlphaF(max(a, shore))
            out.append(c.rgba())
    else:
        _name, colour, strength = _LINES[layer]
        for v in range(256):
            c = QColor(colour)
            c.setAlphaF(strength * (
                max(0.0, 1 - abs(v - 127) / (soft + 2)) if layer == "height"
                else over(v)))
            out.append(c.rgba())
    art._tables[at] = out
    return out


def _tile(p: QPainter, art: MapArt, name: str, r: QRectF, scale: float,
          x: float, y: float) -> None:
    """Lay a pattern over ``r`` that goes on in the squares beside it."""
    im = art.patterns.get(name)
    if im is not None:
        brush = QBrush(im)
        t = brush.transform()
        t.translate(-x, -y)
        t.scale(scale, scale)
        brush.setTransform(t)
        p.fillRect(r, brush)


def paint_square(art: MapArt, x: int, y: int, side: int) -> QImage:
    """One square of the map without its fog, ``side`` pixels wide."""
    im = QImage(side, side, QImage.Format.Format_RGB32)
    im.fill(QColor(SEA))
    p = QPainter(im)
    p.setRenderHints(_SMOOTH)
    r = QRectF(0, 0, side, side)
    if not art.painted:
        if art.regions is not None:
            s = _SQUARE / 4
            p.drawImage(r, art.regions, QRectF(
                _LEFT / 4 + x * s, _TOP / 4 + y * s, s, s))
        p.end()
        return im
    mode = QPainter.CompositionMode
    if side >= 90:
        p.setCompositionMode(mode.CompositionMode_Multiply)
        p.setOpacity(min(.55, (side - 60) / 200))
        _tile(p, art, "sea", r, .8, x * side, y * side)
        p.setOpacity(1)
        p.setCompositionMode(mode.CompositionMode_SourceOver)
    for layer, squares in art.layers.items():
        got = squares[x, y]
        table = _table(art, layer, side / _KEPT)
        if isinstance(got, int):
            p.fillRect(r, QColor.fromRgba(table[got]))
            continue
        grey = QImage(side, side, QImage.Format.Format_Grayscale8)
        q = QPainter(grey)
        q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        s = side / _KEPT
        if s < .7:
            wide = max(1, round(got.width() * s))
            q.drawImage(QPointF(-_MORE * s, -_MORE * s), got.scaled(
                wide, wide, Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        else:
            q.drawImage(r, got, QRectF(_MORE, _MORE, _KEPT, _KEPT))
        q.end()
        shaded = QImage(grey.constBits(), side, side, grey.bytesPerLine(),
                        QImage.Format.Format_Indexed8)
        shaded.setColorTable(table)
        p.drawImage(0, 0, shaded)
    p.setCompositionMode(mode.CompositionMode_Multiply)
    p.setOpacity(.5)
    _tile(p, art, "paper", r, 1, x * side, y * side)
    p.end()
    return im


def _rough(art: MapArt) -> QImage:
    im = QImage(_SQUARES * _ROUGH, _SQUARES * _ROUGH,
                QImage.Format.Format_RGB32)
    p = QPainter(im)
    for x in range(_SQUARES):
        for y in range(_SQUARES):
            p.drawImage(x * _ROUGH, y * _ROUGH,
                        paint_square(art, x, y, _ROUGH))
    p.end()
    return im


# ── the fog ────────────────────────────────────────────────────────────

#: pixels of the fog for one of a :class:`Veil`'s
_HALF = 2


@dataclass
class Veil:
    """What lies over the map, as how much of it is at each place."""

    #: covered
    cover: QImage | None = None
    #: covered now, and not any more once it is saved
    gain: QImage | None = None
    #: belongs to the DLC, which can't be used
    shut: QImage | None = None


def _bits(bits: bytes, size: int, turned: bool = False) -> QImage | None:
    """A map of bits as a :class:`Veil` has it, None when there is nothing
    in it. ``turned``: where the bits aren't set, and all around an older
    save's smaller map."""
    if size == T.SIZE and bits.count(255 if turned else 0) == len(bits):
        return None
    im = QImage(bits, size, size, size // 8, QImage.Format.Format_MonoLSB)
    im.setColorTable([0xFFFFFFFF, 0xFF000000] if turned
                     else [0xFF000000, 0xFFFFFFFF])
    small = im.scaled(size // _HALF, size // _HALF,
                      Qt.AspectRatioMode.IgnoreAspectRatio,
                      Qt.TransformationMode.SmoothTransformation)
    side = T.SIZE // _HALF
    out = QImage(side, side, QImage.Format.Format_Grayscale8)
    out.fill(255 if turned else 0)
    at = (T.SIZE - size) // 2 // _HALF
    p = QPainter(out)
    p.drawImage(at, at, small)
    p.end()
    return QImage(out.constBits(), side, side, out.bytesPerLine(),
                  QImage.Format.Format_Alpha8).copy()


def veils(edits: M.MapEdits) -> tuple[Veil, Veil]:
    """What lies over the map as it is in the save, and once it is
    uncovered. Takes a moment: call it from a worker."""
    now, book, shut = edits.fog, edits.book, None
    if not edits.dlc.open and book.land is not None and book.dlc_colours:
        shut = _bits(book.land.mask(book.dlc_colours), T.SIZE)
    if not now:
        return Veil(shut=shut), Veil(shut=shut)
    size, after = edits.fog_size, edits.fog_after()
    gain = (int.from_bytes(after, "little")
            & ~int.from_bytes(now, "little")).to_bytes(len(now), "little")
    return (Veil(_bits(now, size, True), None, shut),
            Veil(_bits(after, size, True), _bits(gain, size), shut))


def _paint_veil(p: QPainter, art: MapArt, veil: Veil, source: QRectF,
                side: QSize, at: QPointF) -> None:
    """The veil over ``source`` (pixels of the fog) from the painter's
    corner on, ``side`` big. ``at`` is where that is in the whole picture,
    so the clouds go on."""
    r = QRectF(0, 0, side.width(), side.height())
    s = QRectF(source.x() / _HALF, source.y() / _HALF,
               source.width() / _HALF, source.height() / _HALF)
    box = s.toAlignedRect().adjusted(-1, -1, 1, 1)
    mode = QPainter.CompositionMode
    for mask, strength in ((veil.gain, .3), (veil.cover, .86),
                           (veil.shut, .55)):
        if mask is None:
            continue
        part = mask.copy(box)
        if not any(part.constBits()):
            continue
        im = QImage(side, QImage.Format.Format_ARGB32_Premultiplied)
        im.fill(QColor(FOG) if mask is veil.cover else QColor(GAIN)
                if mask is veil.gain else Qt.GlobalColor.transparent)
        q = QPainter(im)
        q.setRenderHints(_SMOOTH)
        if mask is veil.cover:
            q.setCompositionMode(mode.CompositionMode_Multiply)
            _tile(q, art, "cloud", r, 1.2, at.x(), at.y())
        elif mask is veil.shut:
            q.setPen(QPen(QColor(SHUT), 1.6))
            step, h = 9, side.height()
            for i in range(-int(at.x() + at.y()) % step - step,
                           side.width() + h + step, step):
                q.drawLine(QPointF(i + step, -step),
                           QPointF(i - h - step, h + step))
        q.setCompositionMode(mode.CompositionMode_DestinationIn)
        q.drawImage(r, part, s.translated(-box.x(), -box.y()))
        q.end()
        p.setOpacity(strength)
        p.drawImage(0, 0, im)
        p.setOpacity(1)


# ── pins ───────────────────────────────────────────────────────────────


@dataclass(slots=True)
class Pin:
    """What is drawn at one place: one thing, or some of a kind that are
    close together."""

    card: str
    place: M.Place
    state: str
    x: float
    y: float
    many: int = 1


def paint_pin(p: QPainter, art: MapArt, card: str, kind: int, state: str,
              d: float) -> None:
    """A pin ``d`` wide around 0, 0."""
    colour = QColor(COLOURS[card])
    held = state == M.HELD
    p.save()
    if state == WANT:
        p.setPen(QPen(QColor(GOLD), d * .09))
        p.setBrush(QColor("#6b4c16"))
        p.drawEllipse(QPointF(0, 0), d * .56, d * .56)
    small = d < _TOO_SMALL              # for an icon or a mark
    p.setPen(QPen(QColor("#75777d") if held else colour,
                  d * (.2 if small else .085)))
    p.setBrush(QColor({M.HAVE: "#2f6b2a", WANT: GOLD, GONE: _OUT}.get(
        state, "#1b1d22") if small else "#2b2c31" if held else "#1b1d22"))
    r = d * .44
    if card.startswith(M.TRAVEL):       # so it isn't only another colour
        p.drawPolygon([QPointF(0, -r * 1.16), QPointF(r * 1.16, 0),
                       QPointF(0, r * 1.16), QPointF(-r * 1.16, 0)])
    else:
        p.drawEllipse(QPointF(0, 0), r, r)
    if small:
        p.restore()
        return
    icon = art.icons.get(kind)
    if held:
        p.setOpacity(.4)
    if icon is not None:
        _draw(p, icon, 0, 0, d * .66, d * .66 * icon.height()
              / max(1, icon.width()))
    else:
        f = game_font("", max(6, round(d * .36)))
        f.setBold(True)
        p.setFont(f)
        p.setPen(colour)
        p.drawText(QRectF(-d / 2, -d / 2, d, d),
                   Qt.AlignmentFlag.AlignCenter, _letters(title_of(card)))
    p.setOpacity(1)
    c = QPointF(d * .33, d * .33)
    p.setPen(Qt.PenStyle.NoPen)
    if state == M.HAVE:                 # a tick
        p.setBrush(QColor("#2f6b2a"))
        p.drawEllipse(c, d * .2, d * .2)
        p.setPen(QPen(QColor("#ffffff"), max(1.2, d * .07)))
        p.drawPolyline([c + QPointF(-d * .1, 0),
                        c + QPointF(-d * .02, d * .08),
                        c + QPointF(d * .1, -d * .07)])
    elif state == GONE:                 # a cross
        p.setBrush(QColor(_OUT))
        p.drawEllipse(c, d * .2, d * .2)
        p.setPen(QPen(QColor("#ffffff"), max(1.2, d * .07)))
        a = d * .08
        p.drawLine(c + QPointF(-a, -a), c + QPointF(a, a))
        p.drawLine(c + QPointF(-a, a), c + QPointF(a, -a))
    elif held:                          # a lock
        light = QColor("#e8e4e0")
        p.setBrush(light)
        p.drawRoundedRect(QRectF(c.x() - d * .13, c.y() - d * .09, d * .26,
                                 d * .2), 1, 1)
        p.setPen(QPen(light, max(1.1, d * .06)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawArc(QRectF(c.x() - d * .08, c.y() - d * .2, d * .16, d * .2),
                  0, 180 * 16)
    p.restore()


# ── the canvas ─────────────────────────────────────────────────────────


class MapCanvas(QWidget):
    """The map: drag to move, wheel or + and - to zoom, click to pick; the
    arrow keys pick the next pin that way, with Shift they move the map."""

    picked = Signal(object)                 # a Pin, or None
    pressed = Signal()                      # Enter on what is picked
    regrouped = Signal()                    # another count for that pin

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMinimumSize(260, 180)
        self.setAccessibleName(tr("save.map.world_map"))
        self.art = MapArt()
        self.family = ""
        self.veil = Veil()
        self.home = QRectF(WORLD)
        self._free = QRectF()               # see :attr:`free`
        self.covers: list[QRectF] = []      # what lies on the map
        self.region: Callable[[float, float], str] = lambda _x, _y: ""
        self.name: Callable[[Pin], str] = lambda _p: ""
        self.zoom = 1.0
        self.middle = QPointF(WORLD.center())
        self.selected: Pin | None = None
        self.hover: Pin | None = None
        self.missing = True                 # squares are still to be made
        self._under = ""                    # the region under the mouse
        self._layers: list[tuple[str, list[tuple[M.Place, str]]]] = []
        self.pins: list[Pin] = []
        self._fitted = True
        self._drag: tuple[QPointF, QPointF] | None = None
        self._moved = False
        self._side = 0                      # of the squares there are
        self._squares: dict[tuple[int, int], QPixmap] = {}
        self._rough: QPixmap | None = None
        self._sprites: dict[tuple, QPixmap] = {}
        self._sharpen = QTimer(self)
        self._sharpen.setSingleShot(True)
        self._sharpen.setInterval(140)
        self._sharpen.timeout.connect(self._draw_anew)
        self._more = QTimer(self)
        self._more.setSingleShot(True)
        self._more.timeout.connect(self.update)

    # -- what is shown --------------------------------------------------

    def use(self, art: MapArt, family: str) -> None:
        self.art, self.family = art, family
        self._sprites.clear()
        self._forget()

    def show_veil(self, veil: Veil) -> None:
        if veil is not self.veil:
            self.veil = veil
            self._forget()

    def _forget(self) -> None:
        self._squares.clear()
        self._rough = None
        self.update()

    def show_layers(self, layers: list[tuple[str, list[tuple[M.Place, str]]]]
                    ) -> None:
        """The things to show, by card: each with its state."""
        self._layers = layers
        self._gather()
        self.hover = None
        self.update()

    def _gather(self) -> None:
        """Put the things of a kind that are close together in one pin. The
        one that is picked stays itself, with those now close to it."""
        self.pins = []
        old, self.selected = self.selected, None
        cell = 2.1 * self.pin_radius("") / self.zoom
        for card, got in self._layers:
            mine = next((g for g in got if g[0].point is old.place.point),
                        None) if old is not None and old.card == card else None
            if mine is not None:
                self.selected = Pin(card, *mine, *mine[0].point.pixel)
            if card.startswith(M.TRAVEL):   # each can be picked
                self.pins += [Pin(card, p, state, *p.point.pixel)
                              for p, state in got]
                continue
            near: dict[tuple[int, int], Pin] = {}
            for p, state in got:
                x, y = p.point.pixel
                at = int(x / cell), int(y / cell)
                pin = near.get(at)
                if pin is None:
                    near[at] = Pin(card, p, state, x, y)
                    continue
                pin.many += 1
                if _ORDER[state] < _ORDER[pin.state]:
                    pin.place, pin.state, pin.x, pin.y = p, state, x, y
            self.pins += near.values()
            if mine is not None:
                pin = self.selected
                pin.many = near[int(pin.x / cell), int(pin.y / cell)].many

    # -- places ---------------------------------------------------------

    def to_screen(self, x: float, y: float) -> QPointF:
        return QPointF((x - self.middle.x()) * self.zoom + self.width() / 2,
                       (y - self.middle.y()) * self.zoom + self.height() / 2)

    def to_map(self, at: QPointF) -> QPointF:
        return QPointF(
            (at.x() - self.width() / 2) / self.zoom + self.middle.x(),
            (at.y() - self.height() / 2) / self.zoom + self.middle.y())

    @property
    def free(self) -> QRectF:
        """The part of the widget that nothing big lies on."""
        whole = QRectF(self.rect())
        got = self._free & whole
        return got if got.width() > 40 and got.height() > 40 else whole

    def lie_on(self, covers: list[QRectF], free: QRectF) -> None:
        """Say what lies on the map, and which part has nothing on it."""
        self.covers = covers
        if free != self._free:
            wide = self._free.left(), self._free.right()
            self._free = QRectF(free)
            # not when only what is picked came or went
            if self._fitted and wide != (free.left(), free.right()):
                self.fit(at_once=not self._sharpen.isActive())
            elif not self._fitted and self.zoom < self._farthest():
                self.zoom = self._farthest()    # the window grew
                self._keep_in()
                self._sharpen.start()

    def _farthest(self) -> float:
        """The whole map is seen, or what makes it out is too small."""
        f = self.free
        return max(.12, min(f.width() / WORLD.width(),
                            f.height() / WORLD.height(), 1))

    def _keep_in(self) -> None:
        """Have as much of the map as there is in the free part."""
        def held(v: float, first: float, size: float, view: float) -> float:
            half = min(size, view / self.zoom) / 2
            return max(first + half, min(first + size - half, v))
        f = self.free
        off = (f.center() - QRectF(self.rect()).center()) / self.zoom
        at = self.middle + off
        self.middle = QPointF(
            held(at.x(), WORLD.x(), WORLD.width(), f.width()),
            held(at.y(), WORLD.y(), WORLD.height(), f.height())) - off

    def _to_middle(self, at: QPointF) -> None:
        """Have a place of the map in the middle of the free part."""
        self.middle = at - (self.free.center()
                            - QRectF(self.rect()).center()) / self.zoom

    def fit(self, at_once: bool = True) -> None:
        """Show the land the game plays on, beside what lies on the map."""
        self._fitted = True
        b, f = self.home, self.free
        self.zoom = max(self._farthest(), min(
            _NEAREST, f.width() / b.width(), f.height() / b.height()))
        self._to_middle(b.center())
        self._keep_in()
        if at_once:
            self._draw_anew()
        else:
            self._sharpen.start()
        self.update()

    def pin_radius(self, card: str) -> float:
        r = 3.5 + 6.5 * min(1.0, self.zoom / .9) ** 1.5 \
            + 3 * max(0.0, min(1.0, (self.zoom - .9) / 1.6))
        return r * (1.2 if card.startswith(M.TRAVEL) else 1)

    def pin_at(self, at: QPointF) -> Pin | None:
        """The pin under a point of the screen."""
        best, near = None, math.inf
        for pin in reversed(self.pins):     # the one on top
            c = self.to_screen(pin.x, pin.y)
            d = math.hypot(c.x() - at.x(), c.y() - at.y())
            if d <= max(9, self.pin_radius(pin.card) + 2) and d < near:
                best, near = pin, d
        return best

    # -- moving ---------------------------------------------------------

    def zoom_by(self, factor: float, at: QPointF | None = None) -> None:
        at = at if at is not None else self.free.center()
        under = self.to_map(at)
        self.zoom = max(self._farthest(), min(_NEAREST, self.zoom * factor))
        self.middle += under - self.to_map(at)
        self._after_move()
        self._sharpen.start()

    def move_by(self, x: float, y: float) -> None:
        """By pixels of the screen."""
        self.middle += QPointF(x, y) / self.zoom
        self._after_move()

    def _after_move(self) -> None:
        self._fitted = False
        self._keep_in()
        self.update()

    def go_to(self, pin: Pin) -> None:
        """Pick a pin and bring it into view."""
        self.selected = pin
        self.show_picked()
        self.update()

    def show_picked(self) -> None:
        """Move the map when what is picked is out of view or under
        something."""
        pin = self.selected
        if pin is None:
            return
        at, r = self.to_screen(pin.x, pin.y), 16
        round_it = QRectF(at.x() - r, at.y() - r, 2 * r, 2 * r)
        if not self.rect().adjusted(30, 30, -30, -30).contains(at.toPoint()) \
                or any(c.intersects(round_it) for c in self.covers):
            self._to_middle(QPointF(pin.x, pin.y))
            self._after_move()

    def pick(self, pin: Pin | None) -> None:
        if pin is not None:
            self.go_to(pin)
        self.selected = pin
        self._describe()
        self.picked.emit(pin)
        self.show_picked()                  # its card may lie on it now
        self.update()

    def _describe(self) -> None:
        pin = self.selected
        self.setAccessibleDescription(
            self.name(pin).replace("\n", ", ") if pin is not None else "")

    def wheelEvent(self, event) -> None:
        self.zoom_by(1.0015 ** event.angleDelta().y(), event.position())
        event.accept()

    def mousePressEvent(self, event) -> None:
        if event.button() in (Qt.MouseButton.LeftButton,
                              Qt.MouseButton.MiddleButton):
            self._drag = (event.position(), QPointF(self.middle))
            self._moved = False

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None:
            by = event.position() - self._drag[0]
            if not self._moved and by.manhattanLength() < 6:
                return
            self._moved = True
            self.middle = self._drag[1] - by / self.zoom
            self._after_move()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        self._hover_on(event.position())

    def _hover_on(self, at: QPointF | None) -> None:
        pin = self.pin_at(at) if at is not None else None
        where = self.to_map(at) if at is not None else None
        under = self.region(where.x(), where.y()) if where is not None else ""
        if pin is not self.hover or under != self._under:
            self.hover, self._under = pin, under
            self.setCursor(Qt.CursorShape.PointingHandCursor if pin
                           else Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        drag, self._drag = self._drag, None
        if drag is None:
            return
        pin = self.pin_at(event.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if pin
                       else Qt.CursorShape.ArrowCursor)
        if not self._moved and event.button() == Qt.MouseButton.LeftButton:
            self.pick(pin)

    def leaveEvent(self, _event) -> None:
        self._hover_on(None)

    def keyPressEvent(self, event) -> None:
        ways = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        key = event.key()
        if key in ways:
            x, y = ways[key]
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self.move_by(x * 80, y * 80)
            else:
                self._pick_next(x, y)
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal):
            self.zoom_by(1.25)
        elif key == Qt.Key.Key_Minus:
            self.zoom_by(.8)
        elif key == Qt.Key.Key_Home:
            self.fit()
        elif key == Qt.Key.Key_Escape and self.selected is not None:
            self.pick(None)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space) \
                and self.selected is not None:
            self.pressed.emit()
        else:
            super().keyPressEvent(event)

    def _pick_next(self, dx: int, dy: int) -> None:
        if not self.pins:
            return
        here = self.selected
        if here is None:
            c = self.to_map(self.free.center())
            self.pick(min(self.pins, key=lambda n: math.hypot(
                n.x - c.x(), n.y - c.y())))
            return

        def cost(n: Pin) -> float:
            along = (n.x - here.x) * dx + (n.y - here.y) * dy
            aside = abs((n.x - here.x) * dy) + abs((n.y - here.y) * dx)
            return along + 2 * aside if along > .5 and aside <= 2 * along \
                else math.inf
        best = min(self.pins, key=cost)
        if cost(best) < math.inf:
            self.pick(best)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fitted:
            self.fit(at_once=False)
        else:
            self.zoom = max(self.zoom, self._farthest())
            self._keep_in()
            self._sharpen.start()

    # -- drawing --------------------------------------------------------

    def _draw_anew(self) -> None:
        """Make the squares for this zoom. It moves to the next one where a
        square is a whole number of pixels, so they are drawn as they are."""
        self._sharpen.stop()
        ratio = self.devicePixelRatioF()
        side = max(8, round(_SQUARE * self.zoom * ratio))
        self.zoom = side / ratio / _SQUARE
        self._keep_in()
        if side != self._side:
            self._side = side
            self._squares.clear()
            many = self.selected.many if self.selected is not None else 0
            self._gather()
            if self.selected is not None and self.selected.many != many:
                self._describe()
                self.regrouped.emit()
        self.update()

    def _corner(self) -> QPointF:
        """Where the map begins on the screen, in whole pixels of it."""
        c, r = self.to_screen(WORLD.x(), WORLD.y()), self.devicePixelRatioF()
        return QPointF(round(c.x() * r) / r, round(c.y() * r) / r)

    def _make(self, x: int, y: int) -> QPixmap:
        side = self._side
        im = paint_square(self.art, x, y, side)
        p = QPainter(im)
        _paint_veil(p, self.art, self.veil, QRectF(
            _LEFT + x * _SQUARE, _TOP + y * _SQUARE, _SQUARE, _SQUARE),
            QSize(side, side), QPointF(x * side, y * side))
        p.end()
        if len(self._squares) * side * side > _MOST_KEPT:
            seen = set(self._seen())
            for k in [k for k in self._squares if k not in seen]:
                del self._squares[k]
        return QPixmap.fromImage(im)

    def _seen(self) -> list[tuple[int, int]]:
        """The squares that are in view, those in the middle first."""
        c, s = self._corner(), _SQUARE * self.zoom
        rows = math.ceil(WORLD.height() / _SQUARE)

        def span(first: float, view: int, most: int) -> range:
            return range(max(0, math.floor(-first / s)),
                         min(most, math.ceil((view - first) / s)))
        mx, my = ((self.width() / 2 - c.x()) / s - .5,
                  (self.height() / 2 - c.y()) / s - .5)
        return sorted(
            ((x, y) for x in span(c.x(), self.width(), _SQUARES)
             for y in span(c.y(), self.height(), rows)),
            key=lambda k: (k[0] - mx) ** 2 + (k[1] - my) ** 2)

    def _rough_picture(self) -> QPixmap | None:
        if self._rough is None and self.art.rough is not None:
            im = self.art.rough.copy()
            p = QPainter(im)
            _paint_veil(p, self.art, self.veil, QRectF(
                _LEFT, _TOP, _SQUARES * _SQUARE, _SQUARES * _SQUARE),
                im.size(), QPointF(0, 0))
            p.end()
            self._rough = QPixmap.fromImage(im)
        return self._rough

    def _paint_map(self, p: QPainter) -> None:
        c, s = self._corner(), _SQUARE * self.zoom
        p.save()
        p.setClipRect(QRectF(c.x(), c.y(), WORLD.width() * self.zoom,
                             WORLD.height() * self.zoom))
        still = not self._sharpen.isActive() \
            and self._side == round(s * self.devicePixelRatioF())
        seen, end = self._seen(), time.perf_counter() + _BUDGET
        if still:
            for k in seen:
                if k not in self._squares:
                    self._squares[k] = self._make(*k)
                    if time.perf_counter() > end:
                        break
        self.missing = not still or any(k not in self._squares for k in seen)
        if self.missing:
            rough = self._rough_picture()
            if rough is not None:
                p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                p.drawPixmap(QRectF(c.x(), c.y(), _SQUARES * s, _SQUARES * s),
                             rough, QRectF(rough.rect()))
            if still:
                self._more.start(0)
        for k in seen:
            pix = self._squares.get(k)
            if pix is not None:
                p.drawPixmap(QRectF(c.x() + k[0] * s, c.y() + k[1] * s, s, s),
                             pix, QRectF(pix.rect()))
        p.restore()

    def _sprite(self, pin: Pin, d: float) -> QPixmap:
        ratio = self.devicePixelRatioF()
        at = pin.card, pin.place.point.type, pin.state, round(d, 1), ratio
        if at not in self._sprites:
            if len(self._sprites) > 600:
                self._sprites.clear()
            side = math.ceil(d * 1.3) + 2
            im = _sheet(side, side, ratio)
            p = QPainter(im)
            p.setRenderHints(_SMOOTH)
            p.translate(side / 2, side / 2)
            paint_pin(p, self.art, pin.card, pin.place.point.type, pin.state,
                      d)
            p.end()
            self._sprites[at] = QPixmap.fromImage(im)
        return self._sprites[at]

    def _grown(self, pin: Pin) -> float:
        """How much bigger the pin under the mouse is drawn: to a size where
        it has its icon."""
        return max(1.25, 13 / self.pin_radius(pin.card))

    def _paint_pin(self, p: QPainter, pin: Pin, grow: float = 1) -> None:
        c = self.to_screen(pin.x, pin.y)
        if not (-30 < c.x() < self.width() + 30
                and -30 < c.y() < self.height() + 30):
            return
        sprite = self._sprite(pin, 2 * self.pin_radius(pin.card) * grow)
        half = sprite.deviceIndependentSize() / 2
        p.drawPixmap(QPointF(round(c.x() - half.width()),
                             round(c.y() - half.height())), sprite)

    def paintEvent(self, _event) -> None:
        if not self._side:
            self._draw_anew()
        p = QPainter(self)
        p.fillRect(self.rect(), QColor(DARK))
        self._paint_map(p)
        p.setRenderHints(_SMOOTH)
        for pin in self.pins:
            self._paint_pin(p, pin)
        for pin in (self.hover, self.selected):
            if pin is not None:
                self._paint_pin(p, pin, self._grown(pin))
        if self.selected is not None:
            pin = self.selected
            r = self.pin_radius(pin.card) * self._grown(pin) + 5
            p.setBrush(Qt.BrushStyle.NoBrush)
            for colour, wide in (("#101114", 5), (PICKED, 2.5)):
                p.setPen(QPen(QColor(colour), wide))
                p.drawEllipse(self.to_screen(pin.x, pin.y), r, r)
        self._paint_words(p)
        if self.hasFocus() and self.selected is None:
            p.setPen(QPen(QColor(PICKED), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRect(self.rect().adjusted(1, 1, -2, -2))
        p.end()

    def _paint_words(self, p: QPainter) -> None:
        """The region under the mouse, and the name of the pin there."""
        if self._under:
            self._bubble(p, [self._under], lambda w, _h: QPointF(
                self.width() - w - 10, 10))
        if self.hover is None:
            return
        c = self.to_screen(self.hover.x, self.hover.y)
        off = self.pin_radius(self.hover.card) \
            * self._grown(self.hover) + 7

        def place(w: float, h: float) -> QPointF:
            y = c.y() + off if c.y() + off + h < self.height() - 6 \
                else c.y() - off - h
            return QPointF(max(6, min(self.width() - w - 6, c.x() - w / 2)),
                           y)
        self._bubble(p, self.name(self.hover).split("\n"), place)

    def _bubble(self, p: QPainter, lines: list[str],
                place: Callable[[float, float], QPointF]) -> None:
        fonts = [game_font(self.family, 13 if i else 15)
                 for i in range(len(lines))]
        sizes = [(QFontMetricsF(f).horizontalAdvance(t),
                  QFontMetricsF(f).height())
                 for f, t in zip(fonts, lines, strict=True)]
        w, h = max(x for x, _y in sizes) + 22, sum(y for _x, y in sizes) + 10
        at = place(w, h)
        p.setPen(QPen(QColor(255, 255, 255, 45), 1))
        p.setBrush(QColor(16, 17, 20, 235))
        p.drawRoundedRect(QRectF(at.x(), at.y(), w, h), 3, 3)
        y = at.y() + 5
        for i, (f, t) in enumerate(zip(fonts, lines, strict=True)):
            p.setFont(f)
            p.setPen(QColor(DIM if i else TEXT))
            p.drawText(QRectF(at.x(), y, w, sizes[i][1]),
                       Qt.AlignmentFlag.AlignCenter, t)
            y += sizes[i][1]
