"""Draw the pictures of the game's look into ``assets/look``.

    python scripts/draw_look_art.py [folder] [--sheet FILE]

Everything is made here: CDUMM's emblem is today's logo in ink and gold, the
landscapes, the grounds and the icons are drawn. No picture, font or icon of
the game is used. They are seen inside the window only: the icon of the app
stays the blue logo.
"""
from __future__ import annotations

import math
import os
import random
import sys
from functools import lru_cache
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image, ImageChops, ImageDraw, ImageFilter
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QImage,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPolygonF,
    QRadialGradient,
)
from PySide6.QtWidgets import QApplication

from cdumm.gui.look import art, paint
from cdumm.gui.look.fonts import SERIFS
from cdumm.gui.look.paint import shade
from cdumm.gui.look.tokens import DARK, LIGHT, Palette, mix, rgb

INK, BRONZE, GOLD, CRIMSON = "#1d1a18", "#b98a45", "#f2cb8b", "#a5322a"


# ── between the two libraries ──────────────────────────────────────────


def _canvas(w: int, h: int) -> tuple[QImage, QPainter]:
    im = QImage(w, h, QImage.Format.Format_ARGB32_Premultiplied)
    im.fill(Qt.GlobalColor.transparent)
    p = QPainter(im)
    p.setRenderHints(QPainter.RenderHint.Antialiasing
                     | QPainter.RenderHint.SmoothPixmapTransform)
    return im, p


def _qt(im: Image.Image) -> QImage:
    im = im.convert("RGBA")
    return QImage(im.tobytes(), im.width, im.height, im.width * 4,
                  QImage.Format.Format_RGBA8888).copy()


def _pil(im: QImage) -> Image.Image:
    im = im.convertToFormat(QImage.Format.Format_RGBA8888)
    return Image.frombytes("RGBA", (im.width(), im.height()),
                           bytes(im.constBits())[:im.sizeInBytes()])


def _serif(px: int) -> QFont:
    f = QFont()
    f.setFamilies(list(SERIFS))
    f.setPixelSize(px)
    return f


# ── the emblem ─────────────────────────────────────────────────────────


@lru_cache(maxsize=1)
def master() -> Image.Image:
    """Today's logo without its ground, in ink and gold, at twice its size.

    How red a pixel of the blue logo is says what it is: the blue has next to
    none, the light blue of the waves half, white all. That becomes ink,
    bronze and gold. The ground is what one reaches from the edge without
    crossing blue; along it the ink keeps the soft edge it had."""
    blue = Image.open(ROOT / "assets" / "cdumm-logo-dark.png").convert("RGBA")
    blue = blue.crop((104, 122, 912, 878))
    red, _g, b, solid = blue.split()
    ground = ImageChops.lighter(b.point(lambda v: 255 * (v < 75)),
                                solid.point(lambda v: 255 * (v < 250)))
    ImageDraw.Draw(ground).rectangle((0, 0, ground.width - 1,
                                      ground.height - 1), outline=255)
    ImageDraw.floodfill(ground, (0, 0), 128)
    ground = ground.point(lambda v: 255 * (v == 128))
    near = ground.filter(ImageFilter.MaxFilter(7))
    big = (blue.width * 2, blue.height * 2)

    def up(im: Image.Image) -> Image.Image:
        return im.resize(big, Image.Resampling.BICUBIC)
    # the source has specks in its flat parts
    red, near = up(red.filter(ImageFilter.MedianFilter(3))), up(near)
    soft = up(b).point(lambda v: min(255, max(0, round((v - 62) * 255 / 95))))
    alpha = Image.composite(soft, Image.new("L", big, 255), near)
    alpha = ImageChops.multiply(alpha, ImageChops.invert(up(
        ground.filter(ImageFilter.MinFilter(3)))))
    tones = [rgb(INK if v <= 45 else mix(INK, BRONZE, (v - 45) / 75)
                 if v <= 120 else mix(BRONZE, GOLD, min(1, (v - 120) / 128)))
             for v in range(256)]
    out = Image.merge("RGB", [red.point([t[i] for t in tones])
                              for i in range(3)])
    out.paste(rgb(INK), mask=ImageChops.multiply(
        near, red.point(lambda v: 255 * (v < 110))))
    out.putalpha(alpha)
    return out.crop(alpha.getbbox())


def emblem(wide: int) -> Image.Image:
    m = master()
    return m.resize((wide, round(wide * m.height / m.width)),
                    Image.Resampling.LANCZOS)



# ── landscapes in ink ──────────────────────────────────────────────────


def _ridge(w: int, base: float, high: float, seed: int, peaks) -> list[float]:
    """The height of a chain of mountains at every pixel. ``peaks`` are
    (where, how high, how wide), all as shares; the rock comes from halving
    each stretch and moving its middle by chance."""
    rnd = random.Random(seed)
    n = 1024
    rough = [0.0] * (n + 1)
    step, much = n, 1.0
    while step > 1:
        half = step // 2
        for i in range(half, n, step):
            rough[i] = (rough[i - half] + rough[i + half]) / 2 \
                + rnd.uniform(-much, much)
        step, much = half, much * .58
    out = []
    for x in range(w + 1):
        t = x / w
        at = t * n
        i = min(int(at), n - 1)
        r = rough[i] + (rough[i + 1] - rough[i]) * (at - i)
        top = max(tall * max(0.0, 1 - abs(t - where) / wide) ** 1.25
                  for where, tall, wide in peaks)
        out.append(base - high * (top + r * .20 * (.30 + top)))
    return out


def _stroke(x: float, y: float, dx: float, dy: float, thick: float
            ) -> QPainterPath:
    """One touch of a pointed brush: it starts full and runs dry."""
    path = QPainterPath(QPointF(x, y))
    long = math.hypot(dx, dy) or 1
    nx, ny = -dy / long * thick, dx / long * thick
    path.quadTo(x + dx * .3 + nx, y + dy * .3 + ny, x + dx, y + dy)
    path.quadTo(x + dx * .3 - nx, y + dy * .3 - ny, x, y)
    return path


def _mountains(p: QPainter, w: int, h: int, line: list[float], colour: str,
               dark: str, light: str, seed: int, deep: float,
               strength: float = 1) -> None:
    """One chain: full at the ridge, gone in the mist ``deep`` below it, its
    slopes in dry strokes, darker where they face away from the sun."""
    rnd, top = random.Random(seed), min(line)
    shape = QPainterPath(QPointF(0, h))
    for x, y in enumerate(line):
        shape.lineTo(x, y)
    shape.lineTo(w, h)
    shape.closeSubpath()
    g = QLinearGradient(0, top, 0, top + deep)
    g.setColorAt(0, QColor(colour))
    g.setColorAt(.45, shade(colour, .92))
    g.setColorAt(1, shade(colour, 0))
    p.fillPath(shape, g)
    p.save()
    p.setClipPath(shape)
    unit = h / 540
    for _ in range(int(w * 2.2)):
        x = rnd.uniform(4, w - 5)
        i = int(x)
        slope = (line[min(w, i + 4)] - line[max(0, i - 4)]) / 8
        far = rnd.random() ** 1.7
        y = line[i] + far * deep * .55
        fade = strength * (1 - far) ** 1.1
        away = (slope > 0) == (x > w / 2) or abs(slope) < .12
        long = rnd.uniform(10, 48) * unit
        way = (1 if slope > 0 else -1) * rnd.uniform(.35, .95)
        p.fillPath(_stroke(x, y, way * long * .75, long * rnd.uniform(.6, 1),
                           rnd.uniform(.5, 2.2) * unit),
                   shade(dark if away else light,
                         fade * rnd.uniform(.10, .42 if away else .26)))
    p.restore()
    # the ridge itself, where the brush was pressed
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    x = 0
    while x < w - 6:
        long = rnd.randint(18, 90)
        end = min(w, x + long)
        a = strength * rnd.uniform(.15, .75)
        edge = QPolygonF([QPointF(i, line[i] - .3) for i in range(x, end)]
                         + [QPointF(i, line[i] + unit * (.5 + 2 * math.sin(
                             math.pi * (i - x) / long)))
                            for i in range(end - 1, x - 1, -1)])
        p.setBrush(shade(dark, a))
        p.drawPolygon(edge)
        x = end - rnd.randint(0, 6)
    p.restore()


def _sun(p: QPainter, x: float, y: float, r: float, ring: str, glow: float,
         marks: float) -> None:
    """A thin ring with light in it, and the scale of a compass around."""
    if not r:
        return
    g = QRadialGradient(x, y, r * 1.7)
    for at, a in ((0, .9), (.55, .55), (.62, .22), (1, 0)):
        g.setColorAt(at, shade(ring, a * glow))
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(g)
    p.drawEllipse(QPointF(x, y), r * 1.7, r * 1.7)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for wide, a in ((r * .075, .10), (r * .035, .22), (max(1.6, r * .014), 1)):
        p.setPen(QPen(shade(ring, a), wide))
        p.drawEllipse(QPointF(x, y), r, r)
    p.setPen(QPen(shade(ring, marks), max(1.0, r * .006)))
    p.drawEllipse(QPointF(x, y), r * 1.24, r * 1.24)
    for deg in range(0, 360, 3):
        a = math.radians(deg)
        near = 1.12 if deg % 45 == 0 else 1.16 if deg % 15 == 0 else 1.20
        p.drawLine(QPointF(x + math.cos(a) * r * near,
                           y + math.sin(a) * r * near),
                   QPointF(x + math.cos(a) * r * 1.24,
                           y + math.sin(a) * r * 1.24))


def _pennant(p: QPainter, x: float, foot: float, tall: float, ink: str,
             cloth: str, light: str) -> None:
    """A lance planted in the ground, with a long torn cloth in the wind."""
    s = tall / 100
    p.save()
    p.translate(x, foot)
    p.scale(s, s)
    p.rotate(2.5)
    top = [(0, -92), (13, -96), (27, -90), (41, -94), (55, -88), (72, -91)]
    low = [(66, -84), (70, -80), (57, -79), (61, -74), (45, -76), (30, -69),
           (14, -74), (0, -66)]
    path = QPainterPath(QPointF(*top[0]))
    path.cubicTo(8, -98, 16, -97, 27, -90)
    path.cubicTo(36, -85, 44, -97, 55, -90)
    path.cubicTo(62, -86, 68, -88, *top[-1])
    for pt in low[:5]:
        path.lineTo(*pt)
    path.cubicTo(38, -78, 36, -66, 26, -70)
    path.cubicTo(18, -74, 10, -73, 0, -66)
    path.closeSubpath()
    g = QLinearGradient(0, 0, 72, 0)
    for at, c in ((0, mix(cloth, "#000000", .25)), (.2, cloth),
                  (.4, mix(cloth, light, .35)), (.55, mix(cloth, "#000000",
                                                          .35)),
                  (.75, mix(cloth, light, .18)), (1, cloth)):
        g.setColorAt(at, QColor(c))
    p.fillPath(path, g)
    rnd = random.Random(5)
    p.save()
    p.setClipPath(path)
    for _ in range(70):
        sx = rnd.uniform(-6, 66)
        p.fillPath(_stroke(sx, rnd.uniform(-96, -66), rnd.uniform(8, 30),
                           rnd.uniform(-3, 3), rnd.uniform(.2, .7)),
                   shade("#1a0503" if rnd.random() < .6 else light,
                         rnd.uniform(.08, .3)))
    p.restore()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(ink))
    p.drawPolygon(QPolygonF([QPointF(-1, 2), QPointF(-.8, -102),
                             QPointF(.8, -102), QPointF(1, 2)]))
    p.drawPolygon(QPolygonF([QPointF(0, -118), QPointF(2.6, -106),
                             QPointF(0, -101), QPointF(-2.6, -106)]))
    p.setBrush(shade(light, .8))
    p.drawPolygon(QPolygonF([QPointF(0, -118), QPointF(2.6, -106),
                             QPointF(0, -101)]))
    p.restore()


def land(w: int, h: int, *, night: bool, at: float = .5, sun: float = .26,
         high: float = .44, flag: bool = True) -> QImage:
    """Mountains in ink before a ring of light, open at every side. ``night``
    is for a dark ground: light comes through the mist; on paper the ink is
    dark and the mist is the paper."""
    im, p = _canvas(w, h)
    x, y, r = w * at, h * high, h * sun
    if night:
        _sun(p, x, y, r, GOLD, .30, .42)
        chains = (("#4d4640", "#2a2623", "#8f8069"),
                  ("#35302d", "#171412", "#75664f"),
                  ("#211d1b", "#0b0908", "#6b5a43"))
        ink, cloth, light = "#0b0908", "#a93329", "#f0c08a"
    else:
        _sun(p, x, y, r, "#a87423", .34, .55)
        chains = (("#b9ab94", "#8e7f69", "#dccfb8"),
                  ("#8b7d69", "#5f5344", "#b8a98f"),
                  ("#4a4036", "#2a231c", "#8d7d66"))
        ink, cloth, light = "#211a14", "#a02c24", "#e2a878"
    for (colour, dark, bright), base, tall, seed, deep, peaks in zip(
            chains, (.74, .80, .93), (.42, .36, .20), (12, 31, 7),
            (.50, .46, .34), (
                ((at - .33, .72, .22), (at - .12, .50, .17),
                 (at + .17, .62, .19), (at + .36, .92, .24)),
                ((at - .42, .95, .27), (at - .20, .42, .16),
                 (at + .24, .50, .18), (at + .45, .72, .22)),
                ((at - .30, .35, .30), (at, .95, .34), (at + .34, .40, .28)),
            ), strict=True):
        line = _ridge(w, h * base, h * tall, seed, peaks)
        _mountains(p, w, h, line, colour, dark, bright, seed, h * deep,
                   .95 if night else .8)
        last = line
    if flag:
        i = int(x - r * .22)
        _pennant(p, i, last[i] + h * .012, h * .40, ink, cloth, light)
    # birds, far away
    p.setBrush(Qt.BrushStyle.NoBrush)
    for bx, by, size in ((.62, .20, 1.0), (.655, .165, .75), (.68, .215, .6)
                         ) if flag else ():
        cx, cy, s = w * (bx + at - .5), h * by, h * .013 * size
        path = QPainterPath(QPointF(cx - s * 1.7, cy - s * .5))
        path.quadTo(cx - s * .7, cy - s * 1.1, cx, cy)
        path.quadTo(cx + s * .8, cy - s * 1.2, cx + s * 1.8, cy - s * .7)
        p.setPen(QPen(shade(chains[0][2] if night else chains[2][0], .85),
                      max(1.0, h / 330)))
        p.drawPath(path)
    p.end()
    return im


def _fade_sides(im: QImage, side: float, below: float) -> QImage:
    """Out into whatever is behind it, with no edge to see."""
    im = QImage(im)
    p = QPainter(im)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
    w, h = im.width(), im.height()
    across, down = QLinearGradient(0, 0, w, 0), QLinearGradient(0, 0, 0, h)
    for i in range(11):                      # slow at both ends
        t = i / 10
        a = QColor(0, 0, 0, round(255 * t * t * (3 - 2 * t)))
        across.setColorAt(side * t, a)
        across.setColorAt(1 - side * t, a)
        down.setColorAt(1 - below * t, a)
    down.setColorAt(0, QColor(0, 0, 0, 255))
    p.fillRect(0, 0, w, h, across)
    p.fillRect(0, 0, w, h, down)
    p.end()
    return im


def empty(night: bool) -> QImage:
    return _fade_sides(land(1240, 540, night=night), .26, .16)


def _wall(w: int, h: int, seed: int) -> Image.Image:
    """Dark plaster: slow clouds, long strokes of a wide brush, and grain."""
    rnd = random.Random(seed)
    rnd_bytes = random.Random(seed + 1)

    def noise(nw: int, nh: int) -> Image.Image:
        return Image.frombytes("L", (nw, nh), rnd_bytes.randbytes(nw * nh))
    clouds = noise(9, 7).resize((w, h), Image.Resampling.BICUBIC)
    clouds = Image.blend(clouds, noise(34, 26).resize(
        (w, h), Image.Resampling.BICUBIC), .4)
    brush = noise(12, h // 2).resize((w, h), Image.Resampling.BICUBIC)
    fine = noise(w, h).filter(ImageFilter.GaussianBlur(.6))
    mix_ = Image.blend(Image.blend(clouds, brush, .28), fine, .20)
    low, up = rgb("#0f0e0e"), rgb("#2f2b28")
    del rnd
    return Image.merge("RGB", [mix_.point(
        lambda v, a=a, b=b: round(a + (b - a) * v / 255))
        for a, b in zip(low, up, strict=True)])


def ground(w: int, h: int, *, at: float = .5, sun: float = .30,
           high: float = .36, land_from: float = .30) -> QImage:
    """The ground of the splash screen: the landscape on
    dark plaster, darker to the edges and where text stands."""
    im = _qt(_wall(w, h, 3)).convertToFormat(
        QImage.Format.Format_ARGB32_Premultiplied)
    p = QPainter(im)
    p.setRenderHints(QPainter.RenderHint.Antialiasing
                     | QPainter.RenderHint.SmoothPixmapTransform)
    _sun(p, w * at, h * high, h * sun, GOLD, .26, .40)
    far = land(w, round(h * (1 - land_from)), night=True, at=at, sun=0,
               flag=False)
    p.setOpacity(.92)
    p.drawImage(0, round(h * land_from), far)
    p.setOpacity(1)
    low = QLinearGradient(0, h * .55, 0, h)
    low.setColorAt(0, shade("#0a0909", 0))
    low.setColorAt(.55, shade("#0a0909", .80))
    low.setColorAt(1, shade("#0a0909", .92))
    p.fillRect(0, 0, w, h, low)
    dim = QRadialGradient(w * at, h * .42, max(w, h) * .72)
    dim.setColorAt(.45, shade("#050404", 0))
    dim.setColorAt(1, shade("#050404", .72))
    p.fillRect(0, 0, w, h, dim)
    p.end()
    return im


def splash() -> QImage:
    """460 x 380 on the screen, at twice that. The emblem, the version and
    what is being loaded are put on it when CDUMM starts."""
    w, h = 920, 760
    im = ground(w, h, sun=.262, high=.362)
    p = QPainter(im)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(QPen(shade(GOLD, .55), 2))
    p.setBrush(Qt.BrushStyle.NoBrush)
    m, c = 17.0, 26.0                        # a frame open at its corners
    for a, b in (((m + c, m), (w - m - c, m)), ((m + c, h - m),
                 (w - m - c, h - m)), ((m, m + c), (m, h - m - c)),
                 ((w - m, m + c), (w - m, h - m - c))):
        p.drawLine(QPointF(*a), QPointF(*b))
    for x in (m, w - m):
        for y in (m, h - m):
            p.setPen(QPen(shade(GOLD, .55), 2))
            sx, sy = (1 if x == m else -1), (1 if y == m else -1)
            p.drawPolyline([QPointF(x + sx * c, y), QPointF(x + sx * c,
                            y + sy * c), QPointF(x, y + sy * c)])
            paint.diamond(p, x + sx * 9, y + sy * 9, 6, GOLD)
    p.end()
    return im


# ── all of it on one page, to look at ──────────────────────────────────


def sheet() -> QImage:
    im, p = _canvas(1600, 1980)
    p.fillRect(im.rect(), QColor(DARK["ground"]))

    def head(x: float, y: float, text: str, ink: str = DARK["gold"]) -> None:
        p.setFont(_serif(20))
        p.setPen(QColor(ink))
        p.drawText(QRectF(x, y, 700, 30), text)

    def put(x: float, y: float, pic: Image.Image) -> None:
        p.drawImage(QPointF(x, y), _qt(pic))
    p.fillRect(800, 0, 800, 460, QColor(LIGHT["ground"]))
    for left in (40, 840):
        x = left
        for px in (256, 128, 64, 36, 22):
            put(x, 56, emblem(px))
            x += px + 14
    head(40, 20, "Emblem")
    head(40, 480, "Splash")
    p.drawImage(QRectF(40, 516, 460, 380), splash())
    head(40, 920, "Empty page")
    p.drawImage(QRectF(40, 956, 760, 331), empty(True))
    p.fillRect(810, 910, 790, 400, QColor(LIGHT["ground"]))
    p.drawImage(QRectF(825, 956, 760, 331), empty(False))
    head(40, 1330, "Page icons")
    for i, name in enumerate(art.ICONS):
        x, y = 40 + i % 10 * 152, 1370 + i // 10 * 110
        art.draw_icon(p, name, QRectF(x, y, 48, 48), DARK["text"])
        art.draw_icon(p, name, QRectF(x + 62, y + 24, 20, 20), DARK["gold"])
        p.setFont(_serif(15))
        p.setPen(QColor(DARK["dim"]))
        p.drawText(QRectF(x, y + 56, 160, 22), name)
    head(40, 1610, "Ink and lines")
    y = 1650
    for colour, hatch, fade, dry in (
            ("panel", 0, .16, .12), ("picked", .1, .55, 0),
            ("gold", 0, .96, 1), ("bone", 0, .96, 1)):
        paint.slab(p, QRectF(40, y, 540, 54), Palette(True).c[colour],
                   DARK["shade" if dry == 1 else "gold" if hatch else "text"],
                   fade=fade, hatch=hatch, seed=y, paint=dry, rough=2.2)
        y += 68
    p.end()
    return im


def main(args: list[str]) -> None:
    app = QApplication.instance() or QApplication([])
    del app
    fonts = Path(os.environ.get("WINDIR", "")) / "Fonts" / "pala.ttf"
    if fonts.is_file():                      # offscreen knows no system font
        QFontDatabase.addApplicationFont(str(fonts))
    to_sheet = args.pop(args.index("--sheet") + 1) if "--sheet" in args else ""
    args = [a for a in args if a != "--sheet"]
    out = Path(args[0]) if args else ROOT / "assets" / "look"
    out.mkdir(parents=True, exist_ok=True)
    if to_sheet:
        sheet().save(to_sheet)
    for name, im in {
            "emblem": emblem(792),
            "empty-dark": _pil(empty(True)),
            "empty-light": _pil(empty(False)),
            "splash": _pil(splash()).convert("RGB")}.items():
        im.save(out / f"{name}.png", optimize=True)


if __name__ == "__main__":
    main(sys.argv[1:])
