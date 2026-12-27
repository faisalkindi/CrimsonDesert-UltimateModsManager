"""CDUMM's own drawings: the page icons and the lettering, and the pictures
that ``scripts/draw_look_art.py`` made: the emblem in ink and gold, the
landscape of an empty page, and the ground of the splash screen.
"""
from __future__ import annotations

import logging
import math
import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QPainter,
    QPainterPath,
    QPixmap,
    QPolygonF,
)
from PySide6.QtSvg import QSvgRenderer
from qfluentwidgets import FluentIconBase, Theme

logger = logging.getLogger(__name__)
_GOLD = "#f2cb8b"

#: 24 x 24: what is drawn in lines, and what is filled
ICONS = {
    "mods": (
        ("M3.5 19.5V11c0-3.3 2.2-5.5 5-5.5h7c2.8 0 5 2.2 5 5.5v8.5zM3.5"
        " 11.5h5.2M15.3 11.5h5.2M7.6 5.7v5.7M16.4 5.7v5.7"),
        "M12 8.5l3 3-3 3-3-3z"),
    "asi": (
        "M8.2 3.2l5 5-5 5-5-5zM10.7 10.7l9.1 9.1 2-2M15.8 15.8l2.6-2.6",
        "M8.2 6.5l1.7 1.7-1.7 1.7-1.7-1.7z"),
    "activity": (
        ("M6 3.5h12M6 20.5h12M7.6 3.5c0 5 8.8 5 8.8 8.5s-8.8 3.5-8.8 8."
        "5M16.4 3.5c0 5-8.8 5-8.8 8.5s8.8 3.5 8.8 8.5"),
        "M8.6 20c.3-2.4 1.8-4 3.4-4s3.1 1.6 3.4 4z"),
    "verify": (
        ("M12 3l7.5 2.6v5.9c0 4.6-3.2 7.9-7.5 9.5-4.3-1.6-7.5-4.9-7.5-9"
        ".5V5.6zM8.4 11.9l2.7 2.9 4.7-5.8"),
        ""),
    "health": (
        ("M12 20.3 4.3 12.4a4.5 4.5 0 0 1 6.4-6.3L12 7.5l1.3-1.4a4.5 4."
        "5 0 0 1 6.4 6.3zM4.6 12.7h4.2l1.7-2.9 2.5 4.9 1.5-2h4.9"),
        ""),
    "culprit": (
        ("M10.5 3.8a6.7 6.7 0 1 1 0 13.4 6.7 6.7 0 0 1 0-13.4zM15.6 15."
        "6l5 5"),
        ("M10.5 6.3l1.3 1.5-1.3 4.2-1.3-4.2zM10.5 12.7l1.2 1.2-1.2 1.2-"
        "1.2-1.2z")),
    "inspect": (
        ("M12 3v2M9 5h6M8 8.5 9 5M16 8.5 15 5M7.7 8.5h8.6l1.2 9.5h-11zM"
        "5.7 20.8h12.6"),
        "M12 10.5c2.3 2.3 2 4.6 0 5.6-2-1-2.3-3.3 0-5.6z"),
    "fix": (
        ("M13.7 3.9l6.4 6.4-3 3-6.4-6.4zM12.6 8.8 3.9 17.5v2.6h2.6l8.7-"
        "8.7"),
        "M13.7 3.9l6.4 6.4-3 3-6.4-6.4z"),
    "rescan": (
        ("M12 3.5a8.5 8.5 0 1 1 0 17 8.5 8.5 0 0 1 0-17zM15.7 8.3l-2.3 "
        "5.1-5.1 2.3 2.3-5.1zM12 3.5v1.8M12 18.7v1.8M3.5 12h1.8M18.7 1"
        "2h1.8"),
        "M15.7 8.3l-2.3 5.1-2.8-2.8z"),
    "data": (
        "M5.2 3.5h11l2.6 2.6v14.4H5.2zM8.6 13.2h6.8M8.6 16.6h6.8",
        "M12 6.2l2.2 2.2-2.2 2.2-2.2-2.2z"),
    "save": (
        ("M3.7 5.2c3-.9 6.2-.5 8.3 1.2v13.9c-2.1-1.7-5.3-2.1-8.3-1.2zM2"
        "0.3 5.2c-3-.9-6.2-.5-8.3 1.2v13.9c2.1-1.7 5.3-2.1 8.3-1.2zM6."
        "5 9.3c1-.1 2 .1 2.8.5M6.5 12.7c1-.1 2 .1 2.8.5"),
        "M15 5.2l2.9-.3v7l-1.5-1.2-1.4 1.5z"),
    "reshade": (
        ("M12 3.5v2.7M5.2 6.3l1.9 1.9M18.8 6.3l-1.9 1.9M2.8 14.2h18.4M6"
        " 17.5h12M9.5 20.5h5"),
        "M7.3 14.2a4.7 4.7 0 0 1 9.4 0z"),
    "bell": (
        "M5.7 17h12.6l-1.7-2.4V10a4.6 4.6 0 0 0-9.2 0v4.6zM12 5.4V3.3",
        "M9.4 19.2h5.2L12 21.6z"),
    "report": (
        ("M3.7 5.5h16.6v13H3.7zM3.7 5.5l5.9 5M20.3 5.5l-5.9 5M3.7 18.5l"
        "5.3-4.6M20.3 18.5 15 13.9"),
        "M12 9.3l3 3-3 3-3-3z"),
    "settings": (
        ("M10.34 5.2L10.61 2.8L13.39 2.8L13.66 5.2L15.63 6.02L17.52 4.5"
        "2L19.48 6.48L17.98 8.37L18.8 10.34L21.2 10.61L21.2 13.39L18.8"
        " 13.66L17.98 15.63L19.48 17.52L17.52 19.48L15.63 17.98L13.66 "
        "18.8L13.39 21.2L10.61 21.2L10.34 18.8L8.37 17.98L6.48 19.48L4"
        ".52 17.52L6.02 15.63L5.2 13.66L2.8 13.39L2.8 10.61L5.2 10.34L"
        "6.02 8.37L4.52 6.48L6.48 4.52L8.37 6.02zM12 9a3 3 0 1 1 0 6 3"
        " 3 0 0 1 0-6z"),
        ""),
    "about": (
        ("M12 3.5a8.5 8.5 0 1 1 0 17 8.5 8.5 0 0 1 0-17zM12 11.5v5M10.6"
        " 11.5H12"),
        "M12 6.5l1.5 1.5-1.5 1.5-1.5-1.5z"),
    "done": (
        ("M12 3.5a8.5 8.5 0 1 1 0 17 8.5 8.5 0 0 1 0-17zM8 12.2l2.9 2.9"
        " 5.2-6"),
        ""),
    "wrong": (
        ("M12 3.5 20.5 12 12 20.5 3.5 12zM9.4 9.4l5.2 5.2M14.6 9.4l-5.2"
        " 5.2"),
        ""),
    "warning": (
        "M12 3.3 21.3 19.7H2.7z",
        ("M12 8.3l1.4 1.6-1.4 4.6-1.4-4.6zM12 15.5l1.2 1.2-1.2 1.2-1.2-"
        "1.2z")),
}


def _svg(name: str, colour: str, wide: float = 1.6) -> QByteArray:
    lines, filled = ICONS[name]
    return QByteArray((
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
        f'<path d="{lines}" fill="none" stroke="{colour}" '
        f'stroke-width="{wide}" stroke-linejoin="bevel" '
        'stroke-linecap="square"/>'
        + (f'<path d="{filled}" fill="{colour}"/>' if filled else "")
        + "</svg>").encode())


def draw_icon(p: QPainter, name: str, r: QRectF, colour: str,
              wide: float = 1.6) -> None:
    QSvgRenderer(_svg(name, colour, wide)).render(p, r)


class LookIcon(FluentIconBase):
    """One of :data:`ICONS`, in the colour of the text."""

    def __init__(self, name: str):
        self.name = name

    def _colour(self, theme=Theme.AUTO) -> str:
        from cdumm.gui import look
        return look.c()["text"]

    def path(self, theme=Theme.AUTO) -> str:
        return ""

    def icon(self, theme=Theme.AUTO, color=None) -> QIcon:
        pm = QPixmap(96, 96)
        pm.fill(Qt.GlobalColor.transparent)
        p = QPainter(pm)
        draw_icon(p, self.name, QRectF(0, 0, 96, 96),
                  QColor(color).name() if color else self._colour(theme))
        p.end()
        return QIcon(pm)

    def render(self, painter, rect, theme=Theme.AUTO, indexes=None,
               **attributes) -> None:
        draw_icon(painter, self.name, QRectF(rect),
                  attributes.get("fill") or self._colour(theme))


# ── pictures ───────────────────────────────────────────────────────────


def file(name: str) -> Path:
    """One of the pictures ``scripts/draw_look_art.py`` made."""
    root = getattr(sys, "_MEIPASS", None) if getattr(sys, "frozen", False) \
        else None
    return Path(root or Path(__file__).resolve().parents[4]
                ) / "assets" / "look" / name


@lru_cache(maxsize=8)
def picture(name: str, w: int, h: int) -> QPixmap:
    """A picture at that many real pixels; an empty one if it isn't there."""
    im = QImage(str(file(name)))
    if im.isNull():
        logger.warning("look: no picture %s", name)
        return QPixmap()
    return QPixmap.fromImage(im.scaled(
        w, h, Qt.AspectRatioMode.KeepAspectRatio,
        Qt.TransformationMode.SmoothTransformation))


#: the emblem's height for its width
TALL = 740 / 792


@lru_cache(maxsize=16)
def _emblem(px: int, rim: float) -> QPixmap:
    """The emblem ``px`` wide. ``rim`` pixels of gold go around it where its
    dark edge would be lost on a black ground."""
    pad = math.ceil(rim)
    inner = picture("emblem.png", px - 2 * pad, px)
    if inner.isNull():
        return inner
    out = QPixmap(px, inner.height() + 2 * pad)
    out.fill(Qt.GlobalColor.transparent)
    if rim:
        gold = QPixmap(inner)
        p = QPainter(gold)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
        p.fillRect(gold.rect(), QColor(_GOLD))
        p.end()
    p = QPainter(out)
    p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
    for deg in range(0, 360, 20) if rim else ():
        a = math.radians(deg)
        p.drawPixmap(QPointF(pad + math.cos(a) * rim,
                             pad + math.sin(a) * rim), gold)
    p.drawPixmap(pad, pad, inner)
    p.end()
    return out


def emblem(p: QPainter, r: QRectF, *, rim: bool) -> None:
    """CDUMM's emblem in the middle of ``r``, at the real pixels of what it
    is drawn on, so that it is sharp at every zoom."""
    dpr = p.device().devicePixelRatioF()
    wide = min(r.width(), r.height() / TALL)
    pm = _emblem(max(8, round(wide * dpr)), min(1.6, .8 + wide / 300) * dpr
                 if rim else 0)
    if pm.isNull():
        return
    w, h = pm.width() / dpr, pm.height() / dpr
    x, y = r.center().x() - w / 2, r.center().y() - h / 2
    # on whole pixels, or it would be blurred again
    p.drawPixmap(QRectF(round(x * dpr) / dpr, round(y * dpr) / dpr, w, h),
                 pm, QRectF(pm.rect()))


def lettering_width(h: float) -> float:
    return 4.92 * h


def lettering(p: QPainter, x: float, y: float, h: float, colour: str
              ) -> float:
    """CDUMM in cut letters, drawn for it; how wide it became."""
    s = h / 100
    p.save()
    p.translate(x, y)
    p.scale(s, s)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    col, at = QColor(colour), 0.0

    def poly(*pts: tuple[float, float]) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawPolygon(QPolygonF([QPointF(at + a, b) for a, b in pts]))

    def stem(a: float) -> None:
        poly((a, 0), (a + 20, 0), (a + 16, 7), (a + 15, 50), (a + 16, 93),
             (a + 20, 100), (a, 100), (a + 4, 93), (a + 5, 50), (a + 4, 7))

    def bow(a: float, w: float, start: float, sweep: float) -> None:
        out, inn = QRectF(at + a, 0, w, 100), QRectF(at + a + 14, 8,
                                                     w - 28, 84)
        path = QPainterPath()
        path.arcMoveTo(out, start)
        path.arcTo(out, start, sweep)
        path.arcTo(inn, start + sweep, -sweep)
        path.closeSubpath()
        p.fillPath(path, col)
    bow(0, 86, 48, 264)                                        # C
    poly((70, 6), (77, 6), (75, 32), (68, 24))
    at += 98
    stem(0)                                                    # D
    bow(-32, 118, 90, -180)
    poly((10, 0), (28, 0), (28, 8), (12, 8))
    poly((10, 100), (28, 100), (28, 92), (12, 92))
    at += 102
    poly((0, 0), (20, 0), (16, 7), (15, 64), (5, 64), (4, 7))  # U
    poly((58, 0), (78, 0), (74, 7), (73, 64), (63, 64), (62, 7))
    path = QPainterPath()
    path.arcMoveTo(QRectF(at + 5, 26, 68, 74), 180)
    path.arcTo(QRectF(at + 5, 26, 68, 74), 180, 180)
    path.arcTo(QRectF(at + 15, 34, 48, 56), 0, -180)
    path.closeSubpath()
    p.fillPath(path, col)
    at += 94
    for _ in range(2):                                         # M M
        stem(0)
        stem(72)
        poly((4, 0), (20, 0), (50, 66), (46, 84))
        poly((88, 0), (72, 0), (42, 66), (46, 84))
        at += 106
    p.restore()
    return (at - 14) * s


def splash(w: int, h: int, dpr: float, version: str) -> QPixmap:
    """What stands on the splash screen from the start; dark in both themes,
    as it comes before the theme is known."""
    from cdumm.gui.look import paint
    from cdumm.gui.look.tokens import DARK
    pm = QPixmap(round(w * dpr), round(h * dpr))
    pm.setDevicePixelRatio(dpr)
    pm.fill(QColor(DARK["rail"]))
    p = QPainter(pm)
    p.setRenderHints(QPainter.RenderHint.Antialiasing
                     | QPainter.RenderHint.SmoothPixmapTransform)
    ground = picture("splash.png", pm.width(), pm.height())
    p.drawPixmap(QRectF(0, 0, w, h), ground, QRectF(ground.rect()))
    # in the sun of that picture
    emblem(p, QRectF(w / 2 - 80, h * .362 - 80, 160, 160), rim=True)
    wide = lettering_width(27)
    lettering(p, (w - wide) / 2, 261, 27, DARK["text"])
    paint.rule(p, w * .2, w * .8, 299, DARK["gold"], .7)
    paint.diamond(p, w / 2, 299.5, 3, DARK["gold"])
    f = p.font()
    f.setPixelSize(15)
    p.setFont(f)
    p.setPen(QColor(DARK["gold"]))
    p.drawText(QRectF(0, 306, w, 22), Qt.AlignmentFlag.AlignCenter, version)
    p.end()
    return pm
