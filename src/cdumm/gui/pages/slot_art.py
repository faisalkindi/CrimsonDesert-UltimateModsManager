"""How the game draws a thing in a slot: its ground in the colour of its
kind, the picture, the refine strokes and the signs in the corners.

The pictures are read from the user's own game when a save is opened, on a
thread of their own. Until they are there, or when the game isn't, the same
things are drawn with plain lines and letters. The numbers are the ones of
the game's style sheets, for a slot of 84 points a side.
"""
from __future__ import annotations

import logging

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QTransform,
)
from PySide6.QtWidgets import QWidget

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_look as K
from cdumm.engine.game_pictures import GamePictures
from cdumm.gui import look
from cdumm.gui.pages.mod_maker_widgets import (
    Pictures,
    Task,
    draw_stand_in,
    font,
    scaled,
)

logger = logging.getLogger(__name__)

#: the side of a slot that all the numbers here are for
SIDE = 84
_SQUARE, _WORN = "cd_itemslot_inventory_slot_bg_00", \
    "cd_itemslot_equipment_bg_00"
_ROUND = "cd_itemslot_equipment_bg"
_STRIPES, _STRIPES_END = "cd_itemslot_color_type_bg_00", "cd_common_bg_10"
_NEW, _UNREAD = "cd_common_icon_slot_new", "cd_icon_common_knowledge_mark_00"
_SOCKET = "cd_slot_bg_small_abyssgear_socket"
RING = "cd_decoline_06"
LINES = "cd_common_decoline_pattern_diagonal_01_alpha"
HALF = "cd_common_bg_circle_half_01"
#: what lies behind the picture in the details, by the colour of its slot
BACKINGS = {K.PLAIN: "cd_ink_tooltip_bg_item_normal_00",
            K.TRADE: "cd_ink_tooltip_bg_item_trade_00",
            K.KEY: "cd_ink_tooltip_bg_item_important_00",
            K.SPECIAL: "cd_ink_tooltip_bg_item_pearl_inventory"}


def seen_opacity(css: float) -> float:
    """The game mixes in linear light: how strong a layer of its style sheet
    has to be here to look the same."""
    return css ** (1 / 2.2)


#: the ground of a slot, its stripes and how strong those are
_GROUNDS = {K.PLAIN: ("#41403f", "", 0.),
            K.TRADE: ("#384456", "#68d0ed", seen_opacity(.015)),
            K.KEY: ("#44394f", "#ab55ff", seen_opacity(.07)),
            K.SPECIAL: ("#534a42", "#d9bfa3", seen_opacity(.3))}
#: the strip behind a name
BANNERS = {K.PLAIN: "#8a8580", K.TRADE: "#618ea2", K.KEY: "#915eb4",
           K.SPECIAL: "#b5a795"}
TEXT, SHADE, GOLD, NEW, EDGE = \
    "#f6f0f0", "#181818", "#f9d598", "#f6b749", "#5a5755"
CHANGED, ADDED = "#ff9f4a", "#83cfa0"


def _names() -> tuple[str, ...]:
    """All that is read ahead. Few enough to be there after a moment."""
    return tuple(dict.fromkeys((
        _SQUARE, _WORN, _ROUND, _STRIPES, _STRIPES_END, _NEW, _UNREAD,
        _SOCKET, RING, LINES, HALF,
        *BACKINGS.values(), *K.sprites())))


def _read(catalog: D.Catalog, task: Task) -> dict[str, QImage]:
    with D.stoppable(task.cancelled):
        source = GamePictures(catalog)
        got = source.all(_names(), 512)
    return {name: QImage(data, w, h, w * 4, QImage.Format.Format_RGBA8888
                         ).convertToFormat(
                             QImage.Format.Format_ARGB32_Premultiplied)
            for name, (w, h, data) in got.items()}


def tinted(im: QImage, colour: str) -> QImage:
    """``im`` times ``colour``."""
    out = im.copy()
    p = QPainter(out)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
    p.fillRect(out.rect(), QColor(colour))
    p.setCompositionMode(
        QPainter.CompositionMode.CompositionMode_DestinationIn)
    p.drawImage(0, 0, im)
    p.end()
    return out


#: the most bytes of drawn pictures that are kept
KEPT = 48 << 20


class SlotArt(QObject):
    """The game's pictures of its slots, and how they are drawn."""

    #: they are here
    arrived = Signal()

    def __init__(self, parent: QObject | None = None):
        super().__init__(parent)
        self._catalog: D.Catalog | None = None
        self._images: dict[str, QImage] = {}
        #: as they are drawn: the whole view is painted again for each slot
        #: the pointer crosses
        self._kept: dict[tuple, QPixmap] = {}
        self._held = 0          # bytes in them
        self.tasks: list[Task] = []

    # -- reading --------------------------------------------------------

    def use(self, catalog: D.Catalog | None) -> None:
        """Take the pictures of this game, once they are read."""
        if catalog is self._catalog:
            return
        self._catalog = catalog
        self._images.clear()
        self._forget()
        for t in self.tasks:
            t.cancel()
        if catalog is None:
            return
        # a child of this object, which the page stops with its others
        task = Task(lambda t: _read(catalog, t), self)
        self.tasks.append(task)
        task.finished.connect(self._ended)
        task.start(Task.Priority.LowPriority)
        task.setProperty("of", id(catalog))

    def _ended(self) -> None:
        for task in [t for t in self.tasks if t.isFinished()]:
            self.tasks.remove(task)
            if task.error is not None and not isinstance(
                    task.error, D.LoadCancelled):
                logger.info("save editor: slots drawn plainly: %s",
                            type(task.error).__name__)
            if task.property("of") == id(self._catalog) and task.result:
                self.put(task.result)
            task.deleteLater()

    def put(self, images: dict[str, QImage]) -> None:
        self._images = dict(images)
        self._forget()
        self.arrived.emit()

    @property
    def busy(self) -> bool:
        return bool(self.tasks)

    def stop(self, timeout_ms: int = 60000) -> bool:
        for t in self.tasks:
            t.cancel()
        done = [t.wait(timeout_ms) for t in self.tasks]
        return all(done)

    def __contains__(self, name: str) -> bool:
        return name in self._images

    def image(self, name: str) -> QImage | None:
        return self._images.get(name)

    # -- drawing --------------------------------------------------------

    def _forget(self) -> None:
        self._kept.clear()
        self._held = 0

    def _keep(self, key: tuple, make) -> QPixmap:
        got = self._kept.get(key)
        if got is None:
            got = make()
            size = got.width() * got.height() * 4
            if self._held + size > KEPT:    # like after many window sizes
                self._forget()
            self._kept[key] = got
            self._held += size
        return got

    def sprite(self, p: QPainter, name: str, r: QRectF, colour: str = "",
               opacity: float = 1) -> bool:
        """Draw a picture of the game in ``r``, in ``colour`` when that is
        given; False when it isn't there."""
        im = self._images.get(name)
        if im is None:
            return False
        ratio = p.device().devicePixelRatioF()
        w, h = max(1, round(r.width() * ratio)), max(
            1, round(r.height() * ratio))

        def make() -> QPixmap:
            small = im.scaled(w, h, Qt.AspectRatioMode.IgnoreAspectRatio,
                              Qt.TransformationMode.SmoothTransformation)
            out = QPixmap.fromImage(tinted(small, colour) if colour
                                    else small)
            out.setDevicePixelRatio(ratio)
            return out
        pm = self._keep((name, colour, w, h, ratio), make)
        was = p.opacity()
        p.setOpacity(was * opacity)
        p.drawPixmap(r.topLeft(), pm)
        p.setOpacity(was)
        return True

    def ground(self, p: QPainter, r: QRectF, colour: str,
               shape: str = "") -> None:
        """The empty slot. ``shape``: "" in the bag, "square" or "round" for
        worn gear."""
        ratio = p.device().devicePixelRatioF()
        side = max(1, round(r.width() * ratio))
        p.drawPixmap(r.topLeft(), self._keep(
            ("ground", colour, shape, side, ratio),
            lambda: self._ground(colour, shape, side, ratio)))

    def _ground(self, colour: str, shape: str, side: int, ratio: float
                ) -> QPixmap:
        base, stripes, strong = _GROUNDS[colour]
        whole = QRectF(0, 0, side, side)
        im = QImage(side, side, QImage.Format.Format_ARGB32_Premultiplied)
        im.fill(0)
        q = QPainter(im)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        q.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        back = self._images.get({"": _SQUARE, "square": _WORN}.get(
            shape, _ROUND))
        if back is not None:
            q.drawImage(whole, tinted(back, base))
        else:
            q.setPen(QPen(QColor(EDGE), ratio))
            q.setBrush(QColor(base))
            half = ratio / 2
            at = whole.adjusted(half, half, -half, -half)
            if shape == "round":
                q.drawEllipse(at)
            else:
                q.drawRoundedRect(at, 3 * ratio, 3 * ratio)
        if back is not None and shape != "round":
            # its own edge is lost when it is drawn this small
            q.setPen(QPen(QColor(255, 255, 255, 20), ratio))
            q.setBrush(Qt.BrushStyle.NoBrush)
            in_ = 2.5 * ratio
            q.drawRect(whole.adjusted(in_, in_, -in_, -in_))
        q.end()
        lines, end = self._images.get(_STRIPES), \
            self._images.get(_STRIPES_END)
        if stripes and lines is not None and end is not None:
            top = tinted(lines.scaled(
                round(side * 350 / SIDE), side,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation), stripes
                ).copy(0, 0, side, side)
            q = QPainter(top)
            q.setCompositionMode(
                QPainter.CompositionMode.CompositionMode_DestinationIn)
            q.drawImage(top.rect(), end)
            # only where the slot is
            q.drawImage(0, 0, im)
            q.end()
            q = QPainter(im)
            q.setOpacity(strong)
            q.drawImage(0, 0, top)
            q.end()
        if shape == "round" and back is not None:
            cut = QImage(im.size(), im.format())
            cut.fill(0)
            q = QPainter(cut)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            q.setPen(QPen(QColor(EDGE), ratio))
            q.setBrush(QBrush(im))
            q.drawEllipse(whole.adjusted(ratio, ratio, -ratio, -ratio))
            q.end()
            im = cut
        out = QPixmap.fromImage(im)
        out.setDevicePixelRatio(ratio)
        return out

    def picture(self, p: QPainter, pic: QPixmap, r: QRectF) -> None:
        """An item's picture in the middle of ``r``."""
        ratio = p.device().devicePixelRatioF()
        side = max(1, round(r.width()))
        out = self._keep(("pic", pic.cacheKey(), side, ratio),
                         lambda: scaled(pic, side, ratio))
        size = out.deviceIndependentSize()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        # on a whole pixel, or it gets blurred
        p.drawPixmap(QPointF(
            round((r.center().x() - size.width() / 2) * ratio) / ratio,
            round((r.center().y() - size.height() / 2) * ratio) / ratio),
            out)

    def stand_in(self, p: QPainter, name: str, r: QRectF) -> None:
        """For a thing without a picture: the game's picture ``name``, or a
        parcel. Not a '?', which says that it wasn't read yet."""
        side = min(r.width(), r.height()) * .8
        at = QRectF(0, 0, side, side)
        at.moveCenter(r.center())
        if not self.sprite(p, name, at, "#d0d0d0", .6):
            draw_stand_in(p, D.LOOT, r)

    def number(self, p: QPainter, r: QRectF, text: str, px: int,
               at: Qt.AlignmentFlag, colour: str = TEXT,
               edge: str = SHADE) -> None:
        """``text`` at ``at`` in ``r``, with an edge so it can be read on any
        picture, and no wider than ``r``."""
        ratio = p.device().devicePixelRatioF()

        def make() -> QPixmap:
            f = font(px, True)
            p.setFont(f)
            m = p.fontMetrics()
            wide = max(1, m.horizontalAdvance(text))
            fit = min(1.0, r.width() / wide)
            path = QPainterPath()
            path.addText(QPointF(0, m.ascent()), f, text)
            path = QTransform().translate(2, 2).scale(fit, fit).map(path)
            w, h = round(wide * fit) + 4, round(m.height() * fit) + 4
            out = QPixmap(round(w * ratio), round(h * ratio))
            out.setDevicePixelRatio(ratio)
            out.fill(Qt.GlobalColor.transparent)
            q = QPainter(out)
            q.setRenderHint(QPainter.RenderHint.Antialiasing)
            dark = QColor(edge)
            dark.setAlpha(185)
            q.strokePath(path, QPen(dark, 2.4, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap,
                                    Qt.PenJoinStyle.RoundJoin))
            q.fillPath(path, QColor(colour))
            q.end()
            return out
        pm = self._keep(("text", text, px, colour, edge, round(r.width()),
                         ratio), make)
        size = pm.deviceIndependentSize()
        x = r.right() + 2 - size.width() if at & Qt.AlignmentFlag.AlignRight \
            else r.center().x() - size.width() / 2 \
            if at & Qt.AlignmentFlag.AlignHCenter else r.x() - 2
        y = r.bottom() + 2 - size.height() \
            if at & Qt.AlignmentFlag.AlignBottom else r.y() - 2
        p.drawPixmap(QPointF(round(x * ratio) / ratio,
                             round(y * ratio) / ratio), pm)

    def refine(self, p: QPainter, shown: K.Shown, x: float, y: float,
               k: float) -> None:
        """The strokes of the refine level, or its number."""
        if shown.refine and not self.sprite(
                p, shown.tier, QRectF(x, y, 20 * k, 37 * k)):
            # U+200E: the plus stays in front in a right-to-left language
            self.number(p, QRectF(x, y, 40 * k, 20), f"\u200e+{shown.refine}",
                        12, Qt.AlignmentFlag.AlignLeft, GOLD)

    def thing(self, p: QPainter, r: QRectF, shown: K.Shown,
              pic: QPixmap | None) -> None:
        """All of one slot of the bag, as the game has it: also in a
        right-to-left language its signs stay in their corners."""
        k = r.width() / SIDE
        L, T = Qt.AlignmentFlag.AlignLeft, Qt.AlignmentFlag.AlignTop
        self.ground(p, r, shown.colour)

        def at(x: float, y: float, w: float, h: float) -> QRectF:
            return QRectF(r.x() + x * k, r.y() + y * k, w * k, h * k)
        if pic is not None:
            self.picture(p, pic, at(7, 7, 70, 70))
        else:
            self.stand_in(p, shown.stand_in, at(12, 12, 60, 60))
        if shown.cage:
            self.sprite(p, shown.cage, at(4.2, 4.2, 75.6, 75.6))
        self.refine(p, shown, r.x() + 6 * k, r.y() + 6 * k, k)
        if shown.sign:
            self.sprite(p, shown.sign, at(5, 55, 25, 25))
        if shown.unread and not self.sprite(p, _UNREAD, at(1, 1, 30, 30)):
            self.number(p, at(6, 4, 30, 20), "?", 15, L | T)
        if shown.new and not self.sprite(p, _NEW, at(70, 6, 7, 18), NEW):
            self.number(p, at(60, 4, 18, 20), "!", 15,
                        Qt.AlignmentFlag.AlignRight | T, NEW)
        if shown.count is not None:
            self.number(p, at(6, 40, 70, 39), f"{shown.count:,}",
                        max(12, round(15 * k)),
                        Qt.AlignmentFlag.AlignRight
                        | Qt.AlignmentFlag.AlignBottom)

    def worn(self, p: QPainter, r: QRectF, place: K.Place,
             shown: K.Shown | None, pictures: Pictures,
             item: int | None) -> None:
        """A slot of worn gear, an empty one when ``shown`` is None."""
        k = r.width() / place.side
        self.ground(p, r, shown.colour if shown is not None else K.PLAIN,
                    "round" if place.round else "square")
        if shown is None:
            side = 58 * k
            self.sprite(p, place.sprite, QRectF(
                r.center().x() - side / 2, r.center().y() - side / 2,
                side, side), "#b0b0b0", seen_opacity(.012))
            return
        pic = pictures.get(item)
        edge = 8 * k if place.round else 1
        inside = r.adjusted(edge, edge, -edge, -edge)
        if pic is not None:
            self.picture(p, pic, inside)
        else:
            self.stand_in(p, place.sprite or shown.stand_in, inside)
        corner = (8 if place.round else 5) * k
        self.refine(p, shown, r.x() + corner, r.y() + corner, k)
        self._sockets(p, r, k, shown.sockets, pictures)
        if shown.uses:
            y = r.y() + (57 if place.round else 38) * k
            self.number(p, QRectF(r.x(), y, r.width(), 20 * k),
                        f"{shown.uses:,}", max(11, round(15 * k)),
                        Qt.AlignmentFlag.AlignHCenter
                        | Qt.AlignmentFlag.AlignTop)

    def _sockets(self, p: QPainter, r: QRectF, k: float,
                 held: tuple[int, ...], pictures: Pictures) -> None:
        """What is in the sockets: small round pictures near the bottom."""
        side = min(17 * k, .94 * r.width() / max(1, len(held)))
        x = r.center().x() - side * len(held) / 2
        y = r.y() + r.height() * .67
        for item in held:
            at = QRectF(x, y, side, side)
            if not self.sprite(p, _SOCKET, at.adjusted(1, 1, -1, -1)):
                p.setPen(QPen(QColor(EDGE), 1))
                p.setBrush(QColor(SHADE))
                p.drawEllipse(at.adjusted(1, 1, -1, -1))
            pic = pictures.get(item) if item else None
            if pic is not None:
                self.picture(p, pic, at)
            x += side


def frame(p: QPainter, r: QRectF, round_: bool = False,
          colour: str = GOLD) -> None:
    """Around what is chosen."""
    wide = max(2., 3.4 * r.width() / SIDE)
    at = r.adjusted(wide / 2, wide / 2, -wide / 2, -wide / 2)
    p.setPen(QPen(QColor(colour), wide))
    p.setBrush(Qt.BrushStyle.NoBrush)
    if round_:
        p.drawEllipse(at)
    else:
        p.drawRoundedRect(at, 2, 2)


def shows_focus(w: QWidget) -> bool:
    """Whether ``w`` has to say itself that the keyboard is on it: CDUMM's
    other look has a frame for that everywhere."""
    return w.hasFocus() and not look.on() and w.window().testAttribute(
        Qt.WidgetAttribute.WA_KeyboardFocusChange)


def dotted(p: QPainter, r: QRectF, colour: str = GOLD) -> None:
    p.setPen(QPen(QColor(colour), 1, Qt.PenStyle.DotLine))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawRect(r)
