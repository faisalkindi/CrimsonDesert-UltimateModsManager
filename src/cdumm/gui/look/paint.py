"""What the look draws itself: paper, strokes of a dry brush, lines that
fade, the ring for what is picked, and compass circles.

All of it is made here with a fixed seed, so it is the same every time; no
picture of the game is used. What takes longer than a line is kept.
"""
from __future__ import annotations

import math
import random
from collections import OrderedDict
from collections.abc import Callable

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QPolygonF,
    QRadialGradient,
)

_SMOOTH = QPainter.RenderHint.Antialiasing
#: at most this many bytes of drawings are kept, and twice the largest one:
#: the window's paper alone is more than this on a big or a Retina screen, and
#: what doesn't fit would be drawn again every time something moves
_ROOM = 48 << 20
_kept: OrderedDict[tuple, QPixmap] = OrderedDict()
#: a window that is made wider asks for every width there is: strokes longer
#: than the first are drawn in steps of the second, and pressed together
_WIDE, _STEP = 320, 48


def _bytes(pm: QPixmap) -> int:
    return pm.width() * pm.height() * 4


def _keep(at: tuple, w: int, h: int, dpr: float,
          draw: Callable[[QPainter], None]) -> QPixmap:
    at = (*at, w, h, dpr)
    pm = _kept.get(at)
    if pm is None:
        pm = QPixmap(max(1, round(w * dpr)), max(1, round(h * dpr)))
        pm.setDevicePixelRatio(dpr)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        p.setRenderHint(_SMOOTH)
        draw(p)
        p.end()
        _kept[at] = pm
        sizes = [_bytes(one) for one in _kept.values()]
        used, room = sum(sizes), _ROOM + 2 * max(sizes)
        while used > room and len(_kept) > 1:
            used -= _bytes(_kept.popitem(last=False)[1])
    else:
        _kept.move_to_end(at)
    return pm


def shade(colour: str, alpha: float) -> QColor:
    c = QColor(colour)
    c.setAlphaF(max(0.0, min(1.0, alpha)))
    return c


def grain(colour: str) -> QPixmap:
    """A tile of plaster: specks on slow clouds."""
    def draw(p: QPainter) -> None:
        rnd, c, n = random.Random(11), QColor(colour), 384
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        for size, most in ((9, 7), (64, 6), (n, 16)):
            # one byte of chance a pixel becomes its opacity
            much = bytes(v * (most + 1) >> 8 if size < n
                         else v * 17 // 90 if v < 90 else 0
                         for v in range(256))
            rows = bytearray(rnd.randbytes(size * size).translate(much))
            # the clouds run over the edge, or one would see the tile
            if size < n:
                for i in range(size):
                    rows[i * size + size - 1] = rows[i * size]
                rows[-size:] = rows[:size]
            mask = QImage(bytes(rows), size, size, size,
                          QImage.Format.Format_Alpha8)
            im = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
            im.fill(c)
            q = QPainter(im)
            q.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_DestinationIn)
            q.drawImage(0, 0, mask)
            q.end()
            p.drawImage(QRectF(0, 0, n, n), im)
    return _keep(("grain", colour), 384, 384, 1.0, draw)


def _slow(rnd: random.Random, long: float, every: float
          ) -> Callable[[float], float]:
    """A line that wanders between 0 and 1, turning every ``every`` px."""
    n = max(2, int(long / every) + 2)
    at = [rnd.random() for _ in range(n + 1)]

    def value(x: float) -> float:
        i, part = divmod(max(0.0, x) / every, 1)
        i = min(int(i), n - 1)
        part = part * part * (3 - 2 * part)
        return at[i] + (at[i + 1] - at[i]) * part
    return value


def _brushed(w: float, h: float, seed: int, rough: float) -> QPainterPath:
    """The outline of one stroke of a flat, dry brush: bristles along the
    sides, a point every 1.5 px, and ends where each hair stops a little
    sooner or later. The corners are blunt."""
    rnd = random.Random(seed)
    pts: list[QPointF] = []

    def side(long: float, deep: float, every: float,
             at: Callable[[float, float], QPointF], skip: float) -> None:
        slow, fine, x = _slow(rnd, long, every), 0.0, skip
        while x < long - skip:
            fine = fine * .35 + rnd.random() * .65
            out = slow(x) * .55 + fine * .45
            if rnd.random() < .04:            # a hair that is missing
                out += .7
            pts.append(at(x, out * deep))
            x += rnd.uniform(1.1, 1.9)
    end = min(h * .16, 4) * (rough / 1.6)
    side(w, rough, 46, lambda x, d: QPointF(x, d), end * .6)
    side(h, end, 9, lambda y, d: QPointF(w - d, y), rough)
    side(w, rough, 38, lambda x, d: QPointF(w - x, h - d), end * .6)
    side(h, end, 7, lambda y, d: QPointF(d, h - y), rough)
    path = QPainterPath()
    path.addPolygon(QPolygonF(pts))
    path.closeSubpath()
    return path


def slab(p: QPainter, r: QRectF, colour: str, speck: str, *, fade: float = 1,
         seed: int = 0, hatch: float = 0, rough: float = 1.6,
         paint: float = 0, rtl: bool = False) -> None:
    """A stroke of ink. ``fade`` is how much of it is left at its far end,
    ``hatch`` how strong the slanted lines over it are, ``paint`` how much
    one sees of the brush inside it."""
    w, h = round(r.width()), round(r.height())
    if w < 4 or h < 4:
        return
    seed %= 7
    if w > _WIDE:                            # drawn a little wider, once
        w = -(-w // _STEP) * _STEP

    def draw(q: QPainter) -> None:
        path = _brushed(w, h, seed, min(rough, h / 9))
        g = QLinearGradient(0, 0, w, 0)
        g.setColorAt(0, QColor(colour))
        g.setColorAt(.45, QColor(colour))
        g.setColorAt(1, shade(colour, fade))
        q.fillRect(QRectF(0, 0, w, h), g)
        q.setOpacity(.35)
        q.fillRect(QRectF(0, 0, w, h), QBrush(grain(speck)))
        q.setOpacity(1)
        if hatch:
            q.setPen(QPen(shade(speck, hatch), 1.2))
            for x in range(-h, w, 7):
                q.drawLine(QPointF(x, h), QPointF(x + h, 0))
        rnd = random.Random(seed + 40)
        for _ in range(int(h * w / 260 * min(1, paint * 1.5))):
            long = rnd.uniform(.08, .45) * w
            x, y = rnd.uniform(-long * .5, w - long * .5), rnd.uniform(0, h)
            tone = speck if rnd.random() < .55 else "#ffffff"
            dark = rnd.uniform(.02, .11) * max(paint, .3)
            line = QLinearGradient(x, 0, x + long, 0)
            for at, a in ((0, 0), (.2, dark), (.7, dark * .8), (1, 0)):
                line.setColorAt(at, shade(tone, a))
            q.fillRect(QRectF(x, y, long, rnd.uniform(.6, 2.4)), line)
        # where the brush ran dry: along its edges, and at a far end
        q.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_DestinationOut)
        for _ in range(int(w / 26) if paint else 0):
            long = rnd.uniform(5, 26)
            y = rnd.uniform(.6, 2.8)
            y = y if rnd.random() < .5 else h - y - .6
            q.fillRect(QRectF(rnd.uniform(0, w - long), y, long,
                              rnd.uniform(.4, .8)),
                       QColor(0, 0, 0, rnd.randint(60, 170)))
        for i in range(int(h / 3) if paint else int(h / 7) if fade < .5
                       else 0):
            long = rnd.uniform(4, 15) if paint else rnd.uniform(18, 70)
            left = bool(paint) and i % 2 == 1
            out = QLinearGradient(long if left else w - long, 0,
                                  0 if left else w, 0)
            out.setColorAt(0, QColor(0, 0, 0, 0))
            out.setColorAt(1, QColor(0, 0, 0, 200))
            q.fillRect(QRectF(0 if left else w - long,
                              rnd.uniform(1, h - 2), long,
                              rnd.uniform(.5, 1.2)), out)
        # its outline last and once: that is what takes long
        shape = QPixmap(q.device().size())
        shape.setDevicePixelRatio(q.device().devicePixelRatioF())
        shape.fill(Qt.GlobalColor.transparent)
        cut = QPainter(shape)
        cut.setRenderHint(_SMOOTH)
        cut.fillPath(path, Qt.GlobalColor.black)
        cut.end()
        q.setCompositionMode(
            QPainter.CompositionMode.CompositionMode_DestinationIn)
        q.drawPixmap(0, 0, shape)
    pm = _keep(("slab", colour, speck, fade, seed, hatch, rough, paint),
               w, h, p.device().devicePixelRatioF(), draw)
    at = QRectF(r.x(), r.y(), min(w, round(r.width())), h)
    if rtl:
        p.save()
        p.translate(2 * at.x() + at.width(), 0)
        p.scale(-1, 1)
        p.drawPixmap(at, pm, QRectF(pm.rect()))
        p.restore()
    else:
        p.drawPixmap(at, pm, QRectF(pm.rect()))


def rule(p: QPainter, x0: float, x1: float, y: float, colour: str,
         alpha: float = 1, *, start: bool = False) -> None:
    """A line across that fades at its end, and at its start too unless
    ``start``."""
    g = QLinearGradient(x0, y, x1, y)
    g.setColorAt(0, shade(colour, alpha if start else 0))
    g.setColorAt(.5 if not start else .3, shade(colour, alpha))
    g.setColorAt(1, shade(colour, 0))
    p.fillRect(QRectF(x0, y, x1 - x0, 1), g)


def rule_down(p: QPainter, x: float, y0: float, y1: float, colour: str,
              alpha: float = 1) -> None:
    g = QLinearGradient(x, y0, x, y1)
    for at, a in ((0, 0), (.15, alpha), (.85, alpha), (1, 0)):
        g.setColorAt(at, shade(colour, a))
    p.fillRect(QRectF(x, y0, 1, y1 - y0), g)


def cross(p: QPainter, x: float, y: float, r: float, colour: str) -> None:
    """The small sign of what is wrong or in the way."""
    p.setPen(QPen(QColor(colour), 1.7, Qt.PenStyle.SolidLine,
                  Qt.PenCapStyle.RoundCap))
    p.drawLine(QPointF(x - r, y - r), QPointF(x + r, y + r))
    p.drawLine(QPointF(x - r, y + r), QPointF(x + r, y - r))


def diamond(p: QPainter, x: float, y: float, r: float, colour: str,
            filled: bool = True) -> None:
    pts = QPolygonF([QPointF(x, y - r), QPointF(x + r, y), QPointF(x, y + r),
                     QPointF(x - r, y)])
    p.setPen(QPen(QColor(colour), 1.3) if not filled else Qt.PenStyle.NoPen)
    p.setBrush(QColor(colour) if filled else Qt.BrushStyle.NoBrush)
    p.drawPolygon(pts)


def picked(p: QPainter, x: float, y: float, colour: str, r: float = 4.5
           ) -> None:
    """The sign for where one is: a ring with a light in it."""
    glow = QRadialGradient(x, y, r * 3)
    glow.setColorAt(0, shade(colour, .38))
    glow.setColorAt(1, shade(colour, 0))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(glow)
    p.drawEllipse(QPointF(x, y), r * 3, r * 3)
    p.setPen(QPen(QColor(colour), 1.5))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(x, y), r, r)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(colour))
    p.drawEllipse(QPointF(x, y), r * .38, r * .38)


def medal(p: QPainter, x: float, y: float, r: float, c: dict[str, str]
          ) -> None:
    """A frame for a small mark: a dab of ink, a ring in it, and four
    diamonds on the ring."""
    p.setRenderHint(_SMOOTH)
    rnd, dab = random.Random(4), QPolygonF()
    out = 0.0
    for i in range(72):
        out = out * .5 + rnd.random() * .5
        a = math.radians(i * 5)
        dab.append(QPointF(x + math.cos(a) * r * (1 - .09 * out),
                           y + math.sin(a) * r * (1 - .09 * out)))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(c["well"]))
    p.drawPolygon(dab)
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(QColor(c["gold"]), 1.2))
    p.drawEllipse(QPointF(x, y), r * .82, r * .82)
    for sx, sy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
        diamond(p, x + sx * r * .82, y + sy * r * .82, r * .1, c["gold"])


def compass(p: QPainter, x: float, y: float, r: float, colour: str,
            alpha: float) -> None:
    """Two circles, and small lines between them over a part."""
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.setPen(QPen(shade(colour, alpha), 1))
    p.drawEllipse(QPointF(x, y), r, r)
    p.drawEllipse(QPointF(x, y), r * .8, r * .8)
    p.setPen(QPen(shade(colour, alpha * .8), 1))
    for deg in range(160, 330, 3):
        a = math.radians(deg)
        near = .84 if deg % 15 else .81
        p.drawLine(QPointF(x + math.cos(a) * r * near,
                           y + math.sin(a) * r * near),
                   QPointF(x + math.cos(a) * r * .96,
                           y + math.sin(a) * r * .96))


def ground(p: QPainter, w: int, h: int, c: dict[str, str], dark: bool,
           top: int = 0) -> None:
    """The whole window's paper; plain above ``top``, behind the title."""
    w, h = (-(-side // 64) * 64 for side in (w, h))      # what is over is cut
    def draw(q: QPainter) -> None:
        q.fillRect(0, 0, w, h, QColor(c["ground"]))
        q.setClipRect(0, top, w, h - top)
        light = QRadialGradient(w * .62, h * .1, w * .75)
        light.setColorAt(0, shade(c["raised"], .14 if dark else .5))
        light.setColorAt(1, shade(c["raised"], 0))
        q.fillRect(0, 0, w, h, light)
        q.setOpacity(.45)
        q.fillRect(0, 0, w, h, QBrush(grain(c["text"])))
        q.setOpacity(1)
        faint = .13 if dark else .22
        compass(q, w * .93, h * .98, h * .42, c["edge"], faint * 2)
        q.setPen(QPen(shade(c["edge"], faint), 1))
        q.drawLine(QPointF(w * .30, h), QPointF(w, h * .52))
        edge = QLinearGradient(0, h * .72, 0, h)
        edge.setColorAt(0, shade(c["shade"], 0))
        edge.setColorAt(1, shade(c["shade"], .28 if dark else .07))
        q.fillRect(0, 0, w, h, edge)
    p.drawPixmap(0, 0, _keep(("ground", c["ground"], c["edge"], top), w, h,
                             p.device().devicePixelRatioF(), draw))


def rail(p: QPainter, w: int, h: int, c: dict[str, str], rtl: bool) -> None:
    g = QLinearGradient(w if rtl else 0, 0, 0 if rtl else w, 0)
    g.setColorAt(0, shade(c["rail"], .96))
    g.setColorAt(.8, shade(c["rail"], .8))
    g.setColorAt(1, shade(c["rail"], .5))
    p.fillRect(0, 0, w, h, g)
    x = 0 if rtl else w - 1
    rule_down(p, x, 40, h - 24, c["edge"], .65)
