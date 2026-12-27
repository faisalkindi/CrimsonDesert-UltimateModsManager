"""The save editor's skill trees, drawn the way the game's own skill window
looks, with the game's own art and font read from the user's game files.

``cdumm.engine.skill_tree`` holds the rules; :class:`SkillTreeView` shows a
save's :class:`~cdumm.engine.skill_tree.Skills` and says ``changed`` after
an edit. Sizes, places and colours are the ones in the game's style sheet
for a 1920 x 1080 screen, in the tree's own 1280 x 780 area.

How a frame is put together, so that dragging stays smooth: the paper is a
tile, everything behind the nodes is one picture made once per character and
zoom, each look a node can have is a small picture kept for the next frame,
and the torn edge lies over it all in the colour around it.
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from itertools import pairwise

from PySide6.QtCore import (
    QPoint,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QImage,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
)
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSpinBox,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IndeterminateProgressBar, SmoothScrollArea

from cdumm.engine import skill_tree as T
from cdumm.engine.game_pictures import GamePictures, game_language
from cdumm.engine.mod_maker_data import BadValue, Catalog, stoppable
from cdumm.gui import look
from cdumm.gui.page_texts import Wrapped
from cdumm.gui.pages.mod_maker_widgets import Task
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["Art", "SkillTreeView", "load_art"]

# -- the game's numbers -------------------------------------------------

#: around everything, and the paper
DARK, PAPER = "#121316", "#232323"
TEXT, DIM, GOLD, PICKED = "#f6f0f0", "#acacac", "#ffd292", "#ffb305"
ICON, SHADOW, BLOCKED = "#e6e0db", "#181818", "#ff9b8f"
#: a branch's colour when learned, and behind the icon
_BRANCH = {0: ("#9dbfff", "#4c5f82"), 1: ("#ff7a7a", "#965858"),
           2: ("#a2f45a", "#5b7e3d"), 3: ("#c18bff", "#624781"),
           4: ("#eccc3b", "#776a32"), 5: ("#88fcdd", "#469984")}
_PLAIN = ("#f6f0f0", "#565554")
_NOT_YET, _EMPTY_PART = "#565554", "#7c7979"
#: the three big ones: behind, ring, and which ink
_BIG = {T.STAMINA: ("#92b8ff", "#9dbfff", "blue"),
        T.HEALTH: ("#ff9b9b", "#ff7a7a", "red"),
        T.SPIRIT: ("#c9ff9a", "#a2f45a", "green")}
_STRANDS = {T.STAMINA: "#659fff", T.HEALTH: "#ff6e57", T.SPIRIT: "#7cff94"}
#: node sizes, and how far around one anything of it is drawn
_NODE, _BIG_NODE, _CENTRE_NODE = 64, 120, 100
_AREA, _MIDDLE = QRectF(0, 0, 1280, 780), QPointF(640, 390)
#: what lies behind the nodes reaches this far
_SCENE = QRectF(-560, -560, 2400, 1900)
#: the biggest picture of it, in pixels; nearer than that it is stretched
_SCENE_PIXELS = 11_000_000
_NEAREST, _FARTHEST = 1.6, 0.4

_FIXED = [
    "cd_common_pattern_noise_01", "cd_skilltree_bg_grid_line",
    "cd_skilltree_bg_circle_deco_00_1336x215",
    "cd_skilltree_bg_image_deco_00_1024x1024",
    *(f"cd_skilltree_bg_deco_{k}_0{i}" for k in ("pattern", "square")
      for i in range(3)),
    *(f"cd_skilltree_line_deco_{s}0{i}" for s in ("", "short_")
      for i in range(3)),
    *(f"cd_icon_bg_skilltree_{k}_{c}" for k in ("ink_deco", "effect")
      for c in ("blue", "red", "green")),
    "cd_icon_bg_skilltree_circle_deco", "cd_skilltree_bg_frame_deco",
    "cd_skilltree_bg_frame_mask", "cd_icon_bg_skilltree_circle_center",
    "cd_icon_bg_skilltree_circle_center_bg",
    "cd_icon_bg_skilltree_category_circle_00",
    "cd_icon_bg_skilltree_gauge_category_circle_00",
    "cd_icon_bg_skilltree_circle_levelup",
    "cd_icon_bg_skilltree_circle_levelup_01",
    "cd_skilltree_icon_bg_deco_on_effect_00", "cd_skilltree_icon_bg_on_00",
    "cd_skilltree_icon_bg_off_00",
    *(f"cd_skilltree_icon_bg_on_gauge_0{i}" for i in range(9)),
    "cd_skilltree_icon_skill_mark_on_00",
    "cd_skilltree_icon_skill_mark_off_00",
    "cd_uitexture_skilltree_weapon_category_bg_00",
    "cd_uitexture_tab_icon_skilltree_All", "cd_common_tooltip_title_bg_08",
    "itemicon_prefab_cd_t0000_abyss_artifact_a_0001_active",
    "cd_icon_common_multiply",
]
_LINK = "itemicon_prefab_cd_t0000_abyss_artifact_a_0001_active"
_GAUGE = "cd_skilltree_icon_bg_on_gauge_0"
#: what has parts the Tab key needn't come to one by one
_WHOLE = QAbstractButton, QAbstractItemView, QAbstractSpinBox, QLineEdit
_SMOOTH = (QPainter.RenderHint.Antialiasing
           | QPainter.RenderHint.SmoothPixmapTransform
           | QPainter.RenderHint.TextAntialiasing)


def _seen(opacity: float) -> float:
    """The game mixes in linear light, where a faint line is far easier to
    see than the same number is here."""
    return opacity ** (1 / 2.2)


# ── the art ────────────────────────────────────────────────────────────


@dataclass
class Art:
    """The game's pictures and font. Without the pictures the skills are
    drawn as plain circles with letters."""

    pictures: dict[str, QImage] = field(default_factory=dict)
    font: bytes | None = None
    _made: dict[tuple, QImage] = field(default_factory=dict)

    @property
    def plain(self) -> bool:
        """Whether the pictures of the skills' circles are missing."""
        return any(n.lower() not in self.pictures for n in (
            "cd_skilltree_icon_bg_on_00", "cd_skilltree_icon_bg_off_00",
            f"{_GAUGE}0"))

    def icon(self, name: str) -> QImage | None:
        """A skill's icon."""
        return self.get(name, ICON) or self.get("cd_icon_Skill_Meditation",
                                                ICON)

    def get(self, name: str, tint: str = "", flip: tuple[bool, bool] = (
            False, False)) -> QImage | None:
        """A picture, multiplied with a colour, mirrored."""
        at = (name.lower(), tint, flip)
        if at in self._made:
            return self._made[at]
        im = self.pictures.get(at[0])
        if im is None:
            return None
        if tint:
            im = _tinted(im, tint)
        if any(flip):
            im = im.flipped(
                (Qt.Orientation.Horizontal if flip[0]
                 else Qt.Orientation(0))
                | (Qt.Orientation.Vertical if flip[1]
                   else Qt.Orientation(0)))
        self._made[at] = im
        return im

    def gauge(self, parts: int) -> str:
        """The ring with a gap between each of ``parts`` levels. The game
        has pictures for up to five; more are cut out of the whole one."""
        name = f"{_GAUGE}{max(1, parts) - 1}"
        whole = self.pictures.get(f"{_GAUGE}0")
        if name in self.pictures or whole is None:
            return name
        im = whole.copy()
        p = QPainter(im)
        p.setRenderHints(_SMOOTH)
        p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
        p.translate(im.width() / 2, im.height() / 2)
        gap = im.width() * 0.045
        for i in range(parts):
            p.save()
            p.rotate(360 * i / parts)
            p.fillRect(QRectF(-gap / 2, -im.height() / 2, gap,
                              im.height() * 0.2), Qt.GlobalColor.black)
            p.restore()
        p.end()
        self.pictures[name] = im
        return name


def _tinted(im: QImage, colour: str) -> QImage:
    out = im.copy()
    p = QPainter(out)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Multiply)
    p.fillRect(out.rect(), QColor(colour))
    p.setCompositionMode(
        QPainter.CompositionMode.CompositionMode_DestinationIn)
    p.drawImage(0, 0, im)
    p.end()
    return out


def load_art(catalog: Catalog, book: T.SkillBook) -> Art:
    """Read everything the trees are drawn with (a second or two: call it
    from a worker)."""
    pictures = GamePictures(catalog)
    names = [*_FIXED, *(w.icon for t in book.trees for w in t.weapons)]
    icons = [n for k in book.knows.values() for n in (
        k.icon, *(v.icon for lv in k.levels for v in lv.variants))]
    out = Art(font=pictures.font(game_language(catalog)))
    for got in (pictures.all(names), pictures.all(icons, 256)):
        for name, (w, h, data) in got.items():
            out.pictures[name.lower()] = QImage(
                data, w, h, w * 4, QImage.Format.Format_RGBA8888
            ).convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
    pictures.done()
    return out


def _draw(p: QPainter, im: QImage | None, x: float, y: float, w: float,
          h: float = 0, opacity: float = 1, turn: float = 0) -> None:
    """``im`` with its middle at x, y."""
    if im is None or w <= 0:
        return
    h = h or w
    t = p.worldTransform()
    s = math.hypot(t.m11(), t.m12()) * p.device().devicePixelRatioF()
    pw, ph = max(1, round(w * s)), max(1, round(h * s))
    if im.width() > 1.3 * pw or im.height() > 1.3 * ph:
        im = im.scaled(pw, ph, Qt.AspectRatioMode.IgnoreAspectRatio,
                       Qt.TransformationMode.SmoothTransformation)
    p.save()
    p.setOpacity(p.opacity() * opacity)
    p.translate(x, y)
    if turn:
        p.rotate(turn)
    p.drawImage(QRectF(-w / 2, -h / 2, w, h), im)
    p.restore()


def _ring(p: QPainter, x: float, y: float, d: float, width: float,
          opacity: float, colour: str = "#ffffff") -> None:
    p.save()
    p.setOpacity(p.opacity() * opacity)
    p.setPen(QPen(QColor(colour), width))
    p.setBrush(Qt.BrushStyle.NoBrush)
    p.drawEllipse(QPointF(x, y), d / 2, d / 2)
    p.restore()


def _sheet(w: float, h: float, ratio: float) -> QImage:
    im = QImage(max(1, math.ceil(w * ratio)), max(1, math.ceil(h * ratio)),
                QImage.Format.Format_ARGB32_Premultiplied)
    im.setDevicePixelRatio(ratio)
    im.fill(0)
    return im


# ── behind the nodes ───────────────────────────────────────────────────

#: owner -> the three small circles: across, down, turned; and where in
#: each the far seal lies
_CIRCLES = {
    1: ((.33, .33, 60), (.5, .843, 180), (.67, .33, -60)),
    0: ((.33, .70, 0), (.5, .157, 0), (.67, .70, 0))}
_SEALS = ((-396, 669, 240), (275, -494, 0), (943, 680, 120))
#: in fiftieths of a pixel per cent: across, down, size, strength
_BITS = (("pattern_00", 661, 50, 120, .1), ("pattern_01", -669, 50, 200, .3),
         ("pattern_02", -570, -479, 300, 1), ("square_00", -332, 634, 50, 1),
         ("square_01", 452, -564, 100, 1), ("square_02", 623, 738, 150, 1),
         ("pattern_00", -108, 761, 80, 1), ("pattern_01", 1159, -301, 150, 1),
         ("pattern_02", 855, 135, 270, 1), ("square_00", 387, -425, 30, 1),
         ("square_01", -225, 996, 70, 1), ("square_02", -84, 224, 190, 1))
#: how much each big one's ink is turned, by owner
_TURNED = {0: {T.STAMINA: 0, T.SPIRIT: 3.32, T.HEALTH: -3.65},
           1: {T.STAMINA: 60, T.SPIRIT: 64, T.HEALTH: 56.1},
           2: {T.STAMINA: 180, T.SPIRIT: -177.3, T.HEALTH: 177.58}}
_FAN = {T.STAMINA: 0, T.SPIRIT: -124, T.HEALTH: 124}
#: how far the middle of the strands is from the big one, and how much they
#: are stretched, by owner
_REACH = {0: {T.STAMINA: (285, 1), T.SPIRIT: (285, 1), T.HEALTH: (285, 1)},
          1: {T.STAMINA: (285, 1.28), T.SPIRIT: (285, 1.1),
              T.HEALTH: (285, 1.1)},
          2: {T.STAMINA: (200, .8), T.SPIRIT: (211, .8), T.HEALTH: (215, .8)}}
#: the five strands: picture, across, width, turned, mirrored
_LINES = (("02", -34, 36, -9, True), ("01", -6, 12, -1.4, True),
          ("00", 1, 8, 0, False), ("01", 8, 12, 1.4, False),
          ("02", 34, 35, 9, False))


def paint_scene(p: QPainter, art: Art, tree: T.Tree) -> None:
    """Grid, circles, seals, ink and strands, in the tree's own places."""
    p.save()
    p.setOpacity(_seen(.0002) * .7)
    p.setPen(QPen(QColor("#ffffff"), 1))
    for i in range(int(_SCENE.left()) // 40, int(_SCENE.right()) // 40 + 1):
        p.drawLine(QPointF(i * 40, _SCENE.top()),
                   QPointF(i * 40, _SCENE.bottom()))
    for i in range(int(_SCENE.top()) // 40, int(_SCENE.bottom()) // 40 + 1):
        p.drawLine(QPointF(_SCENE.left(), i * 40),
                   QPointF(_SCENE.right(), i * 40))
    p.restore()
    cx, cy = _MIDDLE.x(), _MIDDLE.y()
    dots = art.get("cd_skilltree_bg_circle_deco_00_1336x215")
    for k in range(12):
        p.save()
        p.translate(cx, cy)
        p.rotate(15 + 30 * k)
        p.scale(1.2, 1.2)
        _draw(p, dots, 0, -457.86 - 25 + 20.2, 251, 40.4, .22)
        p.restore()
    for d, w, o in ((1040, 1, .006), (1097, 2, .01), (1110, 1, .002),
                    (1500, 4, .005), (1480, 1, .0025)):
        _ring(p, cx, cy, d, w, _seen(o) * .9)
    seal = art.get("cd_skilltree_bg_image_deco_00_1024x1024")
    for (ax, ay, turn), (sx, sy, own) in zip(
            _CIRCLES.get(tree.owner, _CIRCLES[0]), _SEALS, strict=True):
        p.save()
        p.translate(1280 * ax, 780 * ay)
        p.rotate(turn)
        _ring(p, 0, 0, 545, 1, _seen(.01) * .8)
        x, y = sx - 272.5, sy - 272.5
        _ring(p, x, y, 750, 3, _seen(.005) * .8)
        _ring(p, x, y, 735, 1, _seen(.0025) * .8)
        _draw(p, seal, x, y, 1050, 0, .075, own)
        p.restore()
    for name, left, top, size, o in _BITS:
        _draw(p, art.get(f"cd_skilltree_bg_deco_{name}"),
              cx - 25 + left / 2, cy - 25 + top / 2, size, 0,
              _seen(.2 * o) * .62)
    _paint_ink(p, art, tree)


def _paint_ink(p: QPainter, art: Art, tree: T.Tree) -> None:
    big = [n for n in tree.nodes if n.kind in _BIG]
    short = "" if tree.owner == 0 else "short_"
    for n in big:
        ink = _BIG[n.kind][2]
        turned = _TURNED.get(tree.owner, _TURNED[0])[n.kind]
        middle, long = _REACH.get(tree.owner, _REACH[0])[n.kind]
        p.save()
        p.translate(n.x, n.y)
        p.rotate(_FAN[n.kind] + turned)
        p.translate(0, middle)
        p.scale(1, long)
        for name, x, w, turn, flip in _LINES:
            _draw(p, art.get(f"cd_skilltree_line_deco_{short}{name}",
                             _STRANDS[n.kind], (flip, False)),
                  x, 0, w, 540, .8, turn)
        p.restore()
        weak = .8 if n.kind == T.SPIRIT else 1
        _draw(p, art.get(f"cd_icon_bg_skilltree_ink_deco_{ink}"), n.x, n.y,
              200, 0, weak, turned)
        _draw(p, art.get(f"cd_icon_bg_skilltree_effect_{ink}"), n.x, n.y,
              300, 0, .7 if n.kind != T.SPIRIT else .4)
        _draw(p, art.get("cd_icon_bg_skilltree_circle_deco"), n.x, n.y, 250,
              0, .3)


# ── a node ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Look:
    """Everything that changes how a node is drawn."""

    icon: str
    kind: int
    level: int
    most: int
    #: its next level can be learned
    can: bool = False
    #: the knowledge that comes with it: there or not yet
    marks: tuple[bool, ...] = ()
    #: the weapon that is picked can't do it
    faint: bool = False
    #: it is something of its own with the weapon that is picked
    own: bool = False
    #: what is drawn when its icon is missing
    letters: str = ""

    @property
    def size(self) -> int:
        return _BIG_NODE if self.kind in _BIG else \
            _CENTRE_NODE if self.kind == T.CENTRE else _NODE

    @property
    def reach(self) -> int:
        """Half the side of the square it is drawn in."""
        return 84 if self.kind in _BIG else 62


def _share(p: QPainter, im: QImage | None, d: float, part: float) -> None:
    """The first ``part`` of a ring, clockwise from the top."""
    if part <= 0:
        return
    p.save()
    if part < 1:
        path = QPainterPath(QPointF(0, 0))
        path.arcTo(QRectF(-d, -d, 2 * d, 2 * d), 90, -360 * part)
        path.closeSubpath()
        p.setClipPath(path)
    _draw(p, im, 0, 0, d)
    p.restore()


def _letters(name: str) -> str:
    """Two letters that stand for a name."""
    words = name.split()
    return "".join(w[0] for w in words[:2]) if len(words) > 1 else name[:2]


def _plain_circle(p: QPainter, k: Look, d: float, colour: str, behind: str
                  ) -> None:
    """A node's circle without the game's pictures: dark, with a ring in
    as many parts as there are levels."""
    p.save()
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor(behind).darker(220 if k.level else 330))
    p.drawEllipse(QPointF(0, 0), d / 2, d / 2)
    p.setBrush(Qt.BrushStyle.NoBrush)
    r = d / 2 - 2
    part = 360 / max(1, k.most)
    gap = min(14, part * .3) if k.most > 1 else 0
    for i in range(max(1, k.most)):
        p.setPen(QPen(QColor(colour if i < k.level else _EMPTY_PART), 3.5,
                      Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
        p.drawArc(QRectF(-r, -r, 2 * r, 2 * r),
                  round(16 * (90 - part * i - gap / 2)),
                  -round(16 * (part - gap)))
    p.restore()


def _plain_icon(p: QPainter, k: Look, d: float) -> None:
    p.save()
    f = game_font("", round(d * .3))
    f.setBold(True)
    p.setFont(f)
    p.setPen(QColor(TEXT if k.level else DIM))
    p.drawText(QRectF(-d / 2, -d / 2, d, d), Qt.AlignmentFlag.AlignCenter,
               k.letters)
    p.restore()


def paint_node(p: QPainter, art: Art, k: Look) -> None:
    """A node around 0, 0."""
    part = k.level / k.most if k.most else 1
    known = k.level > 0
    icon = art.icon(k.icon)
    if k.faint:
        p.setOpacity(.28)
    if art.plain:
        d = 72 if k.size == _NODE else k.size
        _plain_circle(p, k, d, _BIG[k.kind][1] if k.kind in _BIG else
                      _BRANCH.get(k.kind, _PLAIN)[0],
                      _BRANCH.get(k.kind, _PLAIN)[1])
    if icon is None:
        _plain_icon(p, k, k.size)
    if k.kind in _BIG:
        back, ring, _ink = _BIG[k.kind]
        _draw(p, art.get("cd_icon_bg_skilltree_category_circle_00", back),
              0, 0, 120)
        _share(p, art.get("cd_icon_bg_skilltree_gauge_category_circle_00",
                          ring), 120, part)
        _draw(p, icon, 0, 0, 100, 0, 1 if known else .5)
        badge, off = 25, 46
    elif k.kind == T.CENTRE:
        _draw(p, art.get("cd_icon_bg_skilltree_circle_center_bg", "#5e5e5e"),
              0, 0, 100)
        if known:
            _draw(p, art.get("cd_icon_bg_skilltree_circle_center"), 0, 0, 100)
        _draw(p, icon, 0, 0, 72, 0, 1 if known else .5)
        badge, off = 20, 36
    else:
        colour, behind = _BRANCH.get(k.kind, _PLAIN)
        ring = art.gauge(k.most)
        if known:
            _draw(p, art.get("cd_skilltree_icon_bg_deco_on_effect_00",
                             colour), 0, 0, 77, 0, .5)
        _draw(p, art.get("cd_skilltree_icon_bg_on_00" if known else
                         "cd_skilltree_icon_bg_off_00", behind), 0, 0, 72)
        _draw(p, art.get(ring, _EMPTY_PART if known else _NOT_YET),
              0, 0, 72, 0, 1 if known else .8)
        _share(p, art.get(ring, colour), 72, part)
        _draw(p, icon, 0, 0, 40, 0, 1 if known else .42)
        for i, there in enumerate(k.marks):
            p.save()
            p.rotate(360 * i / len(k.marks))
            _draw(p, art.get("cd_skilltree_icon_skill_mark_on_00" if there
                             else "cd_skilltree_icon_skill_mark_off_00"),
                  0, 29.4, 18, 9)
            p.restore()
        badge, off = 17, 24
    if k.own:
        d = k.size * 1.22 + 14
        p.save()
        p.setPen(QPen(QColor(GOLD), 2.5, Qt.PenStyle.DashLine))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QPointF(0, 0), d / 2, d / 2)
        p.restore()
    if k.can:
        _draw(p, art.get("cd_icon_bg_skilltree_circle_levelup_01" if known
                         else "cd_icon_bg_skilltree_circle_levelup"),
              off, -off, badge)


# ── the tree ───────────────────────────────────────────────────────────


class TreeCanvas(QWidget):
    """A character's tree: drag to move, wheel to zoom, click to pick; the
    arrow keys pick the next node that way, + and - change its level."""

    picked = Signal(int)                    # the skill's knowledge
    stepped = Signal(int, int)              # the skill, levels up or down

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMinimumSize(260, 200)
        self.setAccessibleName(tr("save.map.skill_tree"))
        self.art = Art()
        self.family = ""
        self.tree: T.Tree | None = None
        self.nodes: list[T.Node] = []
        self.looks: dict[int, Look] = {}
        self.names: dict[int, str] = {}
        self.selected = 0
        self.hover = 0
        self.zoom = 0.75
        self.middle = QPointF(_MIDDLE)
        self._fitted = False                # nobody moved it yet
        self._drag: tuple[QPointF, QPointF] | None = None
        self._moved = False
        self._paper: tuple[tuple, QPixmap] | None = None
        self._scene: tuple[tuple, QPixmap] | None = None
        self._edge: tuple[tuple, QPixmap] | None = None
        self._sprites: dict[tuple, QPixmap] = {}
        self._drawn_at = 0.0                # the zoom the pictures are of
        self._sharpen = QTimer(self)
        self._sharpen.setSingleShot(True)
        self._sharpen.setInterval(140)
        self._sharpen.timeout.connect(self._draw_anew)
        self._beat = 0.0
        self._pulse = QTimer(self)
        self._pulse.setInterval(60)
        self._pulse.timeout.connect(self._on_pulse)

    # -- what is shown --------------------------------------------------

    def use(self, art: Art, family: str) -> None:
        self.art, self.family = art, family
        self._paper = self._scene = self._edge = None
        self._sprites.clear()
        self.update()

    def show_tree(self, tree: T.Tree, looks: dict[int, Look],
                  names: dict[int, str]) -> None:
        """A tree and how its nodes look now, by knowledge."""
        new = tree is not self.tree
        self.tree, self.looks, self.names = tree, looks, names
        self.nodes = [n for n in tree.nodes if n.know in looks]
        if new:
            self._scene = None
            self.hover = 0
            if self.selected not in looks:
                self.selected = 0
            self.fit()
        self._set_pulse()
        self.update()

    def bounds(self) -> QRectF:
        if not self.nodes:
            return QRectF(_AREA)
        xs = [n.x for n in self.nodes]
        ys = [n.y for n in self.nodes]
        return QRectF(QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys)))

    def fit(self, at_once: bool = True) -> None:
        """The view the game opens with; nearer or farther so that it
        shows about as much here. Not ``at_once`` leaves the pictures as
        they are for now."""
        self._fitted = True
        if self.tree is None or not self.width():
            return
        b = self.bounds().adjusted(-95, -95, 95, 95)
        whole = min(self.width() / b.width(), self.height() / b.height())
        self.zoom = max(0.45, min(1.15, whole))
        self.middle = b.center() if whole >= self.zoom else \
            QPointF(*self.tree.focus)
        self._keep_in()
        if at_once:
            self._draw_anew()
        self.update()

    def go_to(self, know: int) -> None:
        """Pick a node and bring it into view."""
        node = next((n for n in self.nodes if n.know == know), None)
        if node is None:
            return
        self.selected = know
        at = self.to_screen(node)
        if not self.rect().adjusted(60, 60, -60, -60).contains(at.toPoint()):
            self.middle = QPointF(node.x, node.y)
            self._fitted = False
            self._keep_in()
        self.setAccessibleDescription(self.names.get(know, ""))
        self.update()

    # -- places ---------------------------------------------------------

    def to_screen(self, n: T.Node | QPointF) -> QPointF:
        x, y = (n.x(), n.y()) if isinstance(n, QPointF) else (n.x, n.y)
        return QPointF((x - self.middle.x()) * self.zoom + self.width() / 2,
                       (y - self.middle.y()) * self.zoom + self.height() / 2)

    def to_tree(self, at: QPointF) -> QPointF:
        return QPointF(
            (at.x() - self.width() / 2) / self.zoom + self.middle.x(),
            (at.y() - self.height() / 2) / self.zoom + self.middle.y())

    def node_at(self, at: QPointF) -> int:
        """The skill under a point, or 0."""
        t = self.to_tree(at)
        for n in self.nodes:
            r = self.looks[n.know].size / 2 + 4
            if math.hypot(n.x - t.x(), n.y - t.y()) <= r:
                return n.know
        return 0

    def _keep_in(self) -> None:
        b = self.bounds()
        self.middle = QPointF(
            max(b.left(), min(b.right(), self.middle.x())),
            max(b.top(), min(b.bottom(), self.middle.y())))

    # -- moving ---------------------------------------------------------

    def zoom_by(self, factor: float, at: QPointF | None = None) -> None:
        at = at if at is not None else QPointF(self.rect().center())
        under = self.to_tree(at)
        self.zoom = max(_FARTHEST, min(_NEAREST, self.zoom * factor))
        now = self.to_tree(at)
        self.middle += under - now
        self._fitted = False
        self._keep_in()
        self._sharpen.start()
        self.update()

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
            self._fitted = False
            self.middle = self._drag[1] - by / self.zoom
            self._keep_in()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            self.update()
            return
        self._hover_on(self.node_at(event.position()))

    def _hover_on(self, know: int) -> None:
        if know != self.hover:
            self.hover = know
            self.setCursor(Qt.CursorShape.PointingHandCursor if know
                           else Qt.CursorShape.ArrowCursor)
            self.update()

    def mouseReleaseEvent(self, event) -> None:
        drag, self._drag = self._drag, None
        if drag is None:
            return
        know = self.node_at(event.position())
        self.setCursor(Qt.CursorShape.PointingHandCursor if know
                       else Qt.CursorShape.ArrowCursor)
        if know and not self._moved \
                and event.button() == Qt.MouseButton.LeftButton:
            self.pick(know)

    def leaveEvent(self, _event) -> None:
        self._hover_on(0)

    def pick(self, know: int) -> None:
        self.go_to(know)
        self.picked.emit(know)

    def keyPressEvent(self, event) -> None:
        ways = {Qt.Key.Key_Left: (-1, 0), Qt.Key.Key_Right: (1, 0),
                Qt.Key.Key_Up: (0, -1), Qt.Key.Key_Down: (0, 1)}
        key = event.key()
        if key in ways:
            self._pick_next(*ways[key])
        elif key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal) and self.selected:
            self.stepped.emit(self.selected, 1)
        elif key == Qt.Key.Key_Minus and self.selected:
            self.stepped.emit(self.selected, -1)
        elif key == Qt.Key.Key_Home:
            self.fit()
        else:
            super().keyPressEvent(event)

    def _pick_next(self, dx: int, dy: int) -> None:
        here = next((n for n in self.nodes if n.know == self.selected), None)
        if here is None:
            start = self.to_tree(QPointF(self.rect().center()))
            best = min(self.nodes, default=None, key=lambda n: math.hypot(
                n.x - start.x(), n.y - start.y()))
        else:
            def cost(n: T.Node) -> float:
                along = (n.x - here.x) * dx + (n.y - here.y) * dy
                aside = abs((n.x - here.x) * dy) + abs((n.y - here.y) * dx)
                return along + 2 * aside if along > 4 \
                    and aside <= 2 * along else math.inf
            best = min(self.nodes, key=cost)
            if cost(best) == math.inf:
                return
        if best is not None:
            self.pick(best.know)

    # -- the pulse ------------------------------------------------------

    def _set_pulse(self) -> None:
        on = self.isVisible() and any(k.can for k in self.looks.values())
        if on != self._pulse.isActive():
            if on:
                self._pulse.start()
            else:
                self._pulse.stop()

    def _on_pulse(self) -> None:
        window = self.window()
        if window.isMinimized() or self._drag is not None:
            return
        self._beat = (self._beat + self._pulse.interval() / 1600) % 1
        where = QRegion()
        for n in self.nodes:
            if self.looks[n.know].can:
                r = self.looks[n.know].size * .62 * self.zoom
                c = self.to_screen(n)
                box = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r
                             ).toAlignedRect()
                if box.intersects(self.rect()):
                    where += box
        if not where.isEmpty():
            self.update(where)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._set_pulse()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._pulse.stop()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fitted:
            self.fit(at_once=False)
        if self._drawn_at:
            # what is there is stretched until the size stays the same
            self._sharpen.start()

    # -- drawing --------------------------------------------------------

    def _draw_anew(self) -> None:
        """Make the pictures for this zoom and size."""
        self._sharpen.stop()
        if self._drawn_at != self.zoom:
            self._drawn_at = self.zoom
            self._sprites.clear()
            self._scene = None
        self.update()

    def _scene_picture(self) -> QPixmap:
        ratio = self.devicePixelRatioF()
        at = (self.tree.owner, self._drawn_at, ratio)
        if self._scene is None or self._scene[0] != at:
            s = self._drawn_at * ratio
            s *= min(1, math.sqrt(_SCENE_PIXELS / (
                _SCENE.width() * _SCENE.height() * s * s)))
            im = _sheet(_SCENE.width() * s, _SCENE.height() * s, 1)
            p = QPainter(im)
            p.setRenderHints(_SMOOTH)
            p.scale(s, s)
            p.translate(-_SCENE.topLeft())
            paint_scene(p, self.art, self.tree)
            p.end()
            self._scene = at, QPixmap.fromImage(im)
        return self._scene[1]

    def _paper_tile(self) -> QPixmap:
        ratio = self.devicePixelRatioF()
        if self._paper is None or self._paper[0] != (ratio,):
            side = 200
            im = _sheet(side, side, ratio)
            im.fill(QColor(PAPER))
            noise = self.art.get("cd_common_pattern_noise_01", PAPER)
            if noise is not None:
                p = QPainter(im)
                p.setRenderHints(_SMOOTH)
                _draw(p, noise, side / 2, side / 2, side)
                p.end()
            self._paper = (ratio,), QPixmap.fromImage(im)
        return self._paper[1]

    def _edge_picture(self) -> QPixmap:
        """The corners' pattern, and around it the torn edge of the paper,
        as what covers the tree there."""
        ratio = self.devicePixelRatioF()
        w, h = self.width(), self.height()
        at = (w, h, ratio)
        if self._edge is None or self._edge[0] != at \
                and not self._sharpen.isActive():
            im = _sheet(w, h, ratio)
            p = QPainter(im)
            p.setRenderHints(_SMOOTH)
            side = 405 * max(.55, min(1.15, w / 1267, h / 780))
            for right in (False, True):
                for down in (False, True):
                    _draw(p, self.art.get("cd_skilltree_bg_frame_deco", "",
                                          (right, down)),
                          w - side / 2 if right else side / 2,
                          h - side / 2 if down else side / 2, side, 0, .8)
            cover = _sheet(w, h, ratio)
            cover.fill(QColor(DARK))
            torn = self.art.get("cd_skilltree_bg_frame_mask")
            if torn is not None:
                q = QPainter(cover)
                q.setRenderHints(_SMOOTH)
                q.setCompositionMode(
                    QPainter.CompositionMode.CompositionMode_DestinationOut)
                q.drawImage(QRectF(0, 0, w, h), torn)
                q.end()
                p.drawImage(QPointF(0, 0), cover)
            p.end()
            self._edge = at, QPixmap.fromImage(im)
        return self._edge[1]

    def _sprite(self, k: Look) -> QPixmap:
        ratio = self.devicePixelRatioF()
        at = (k, self._drawn_at, ratio)
        if at not in self._sprites:
            r = k.reach
            im = _sheet(2 * r * self._drawn_at, 2 * r * self._drawn_at, ratio)
            p = QPainter(im)
            p.setRenderHints(_SMOOTH)
            p.scale(self._drawn_at, self._drawn_at)
            p.translate(r, r)
            paint_node(p, self.art, k)
            p.end()
            self._sprites[at] = QPixmap.fromImage(im)
        return self._sprites[at]

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        if self.tree is None:
            p.fillRect(event.rect(), QColor(DARK))
            return
        if not self._drawn_at:
            self._drawn_at = self.zoom
        p.setRenderHints(_SMOOTH)
        corner = self.to_screen(QPointF(0, 0))
        tile = self._paper_tile()
        side = tile.deviceIndependentSize().width()
        p.drawTiledPixmap(
            QRectF(event.rect()), tile,
            QPointF((event.rect().x() - corner.x()) % side,
                    (event.rect().y() - corner.y()) % side))
        self._paint_scene(p, event.rect())
        self._paint_lines(p)
        near = QRectF(event.rect())
        for n in self.nodes:
            k = self.looks[n.know]
            c = self.to_screen(n)
            r = k.reach * self.zoom
            box = QRectF(c.x() - r, c.y() - r, 2 * r, 2 * r)
            if box.intersects(near):
                if k.can:
                    self._paint_pulse(p, k, c)
                self._paint_sprite(p, k, c, box)
        self._paint_picked(p)
        p.drawPixmap(self.rect(), self._edge_picture())
        self._paint_name(p)
        if self.hasFocus() and not self.selected:
            p.setPen(QPen(QColor(PICKED), 1))
            p.drawRect(self.rect().adjusted(2, 2, -3, -3))
        p.end()

    def _paint_scene(self, p: QPainter, rect: QRect) -> None:
        scene = self._scene_picture()
        at = self.to_screen(_SCENE.topLeft())
        s = scene.width() / (_SCENE.width() * self.zoom)  # pixels a point
        want = QRectF(rect)
        if abs(s - self.devicePixelRatioF()) < 1e-6 \
                or self.zoom == self._drawn_at \
                and scene.width() >= int(_SCENE.width() * self.zoom
                                         * self.devicePixelRatioF()) - 1:
            # pixel for pixel, which costs no smoothing
            ratio = self.devicePixelRatioF()
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            dx, dy = round(at.x() * ratio), round(at.y() * ratio)
            x0, y0 = math.floor(want.x() * ratio), math.floor(
                want.y() * ratio)
            w, h = math.ceil(want.width() * ratio) + 1, math.ceil(
                want.height() * ratio) + 1
            source = QRect(x0 - dx, y0 - dy, w, h).intersected(scene.rect())
            if not source.isEmpty():
                p.drawPixmap(QRectF((source.x() + dx) / ratio,
                                    (source.y() + dy) / ratio,
                                    source.width() / ratio,
                                    source.height() / ratio),
                             scene, QRectF(source))
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            return
        source = QRectF((want.x() - at.x()) * s, (want.y() - at.y()) * s,
                        want.width() * s, want.height() * s)
        source = source.intersected(QRectF(scene.rect()))
        if not source.isEmpty():
            p.drawPixmap(QRectF(at.x() + source.x() / s,
                                at.y() + source.y() / s, source.width() / s,
                                source.height() / s), scene, source)

    def _paint_lines(self, p: QPainter) -> None:
        by_id = {n.id: n for n in self.nodes}
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        for n in self.nodes:
            known = self.looks[n.know].level > 0
            faint = self.looks[n.know].faint
            for parent, points in n.parents:
                above = by_id.get(parent)
                if above is None:
                    continue
                if not points and T.CENTRE in (above.kind, n.kind):
                    continue            # the game draws no line there
                on = known and self.looks[above.know].level > 0
                way = [above, *(QPointF(*x) for x in points), n]
                path = QPainterPath(self.to_screen(way[0]))
                for x in way[1:]:
                    path.lineTo(self.to_screen(x))
                p.setOpacity(.25 if faint else .8 if on else 1)
                p.setPen(QPen(QColor("#ffffff" if on else "#5e5e5e"),
                              2 * max(.6, self.zoom)))
                p.drawPath(path)
        p.restore()

    def _paint_sprite(self, p: QPainter, k: Look, c: QPointF, box: QRectF
                      ) -> None:
        sprite = self._sprite(k)
        if self.zoom == self._drawn_at:
            ratio = self.devicePixelRatioF()
            p.drawPixmap(QPointF(round(box.x() * ratio) / ratio,
                                 round(box.y() * ratio) / ratio), sprite)
        else:
            p.drawPixmap(box, sprite, QRectF(sprite.rect()))

    def _paint_pulse(self, p: QPainter, k: Look, c: QPointF) -> None:
        """A soft light around what can be learned."""
        if k.faint:
            return
        colour = _BIG[k.kind][1] if k.kind in _BIG else \
            _BRANCH.get(k.kind, _PLAIN)[0]
        r = k.size / 2 * self.zoom
        swing = .5 - .5 * math.cos(2 * math.pi * self._beat)
        p.save()
        p.setBrush(Qt.BrushStyle.NoBrush)
        for grow, strength in ((1.06, .42), (1.14, .2)):
            shade = QColor(colour)
            shade.setAlphaF(strength * swing)
            p.setPen(QPen(shade, 5 * self.zoom))
            p.drawEllipse(c, r * grow, r * grow)
        p.restore()

    def _paint_picked(self, p: QPainter) -> None:
        for know, strength in ((self.hover, .55), (self.selected, 1)):
            node = next((n for n in self.nodes if n.know == know), None)
            if node is None or (know == self.selected and strength < 1):
                continue
            c = self.to_screen(node)
            d = self.looks[know].size * 1.22 * self.zoom
            _ring(p, c.x(), c.y(), d, max(2, 3 * self.zoom), strength, PICKED)

    def _paint_name(self, p: QPainter) -> None:
        """The name of what the mouse is on, next to it."""
        node = next((n for n in self.nodes if n.know == self.hover), None)
        if node is None:
            return
        f = game_font(self.family, 15)
        m = QFontMetricsF(f)
        text = self.names.get(node.know, "")
        w, h = m.horizontalAdvance(text) + 22, m.height() + 10
        c = self.to_screen(node)
        off = self.looks[node.know].size * .68 * self.zoom + 4
        y = c.y() + off if c.y() + off + h < self.height() - 6 \
            else c.y() - off - h
        box = QRectF(max(6, min(self.width() - w - 6, c.x() - w / 2)), y,
                     w, h)
        p.setFont(f)
        p.setPen(QPen(QColor(255, 255, 255, 45), 1))
        p.setBrush(QColor(16, 17, 20, 235))
        p.drawRoundedRect(box, 3, 3)
        p.setPen(QColor(TEXT))
        p.drawText(box, Qt.AlignmentFlag.AlignCenter, text)


def game_font(family: str, px: int) -> QFont:
    """The game's font; without it the application's own."""
    f = QFont(family) if family and not look.too_small(family, px) \
        else QFont()
    f.setPixelSize(px)
    return f


# ── around the tree ────────────────────────────────────────────────────

_QSS = f"""
SkillTreeView, #skillPanel, #skillPanelInner {{ background: {DARK}; }}
SkillTreeView QLabel {{ background: transparent; color: {TEXT}; }}
SkillTreeView QLabel[part="dim"] {{ color: {DIM}; }}
SkillTreeView QLabel[part="gold"] {{ color: {GOLD}; }}
SkillTreeView QLabel[part="bad"] {{ color: {BLOCKED}; }}
SkillTreeView QPushButton {{ background: #232428; color: {TEXT};
    border: 1px solid #5e5e5e; border-radius: 2px; padding: 0 12px; }}
SkillTreeView QPushButton:hover {{ border-color: {GOLD}; color: {GOLD}; }}
SkillTreeView QPushButton:focus {{ border: 1px solid {PICKED}; }}
SkillTreeView QPushButton:disabled {{ color: #77726f;
    border-color: #3a3a3c; background: #18191c; }}
SkillTreeView QPushButton[part="main"] {{ background: #3a3226;
    border-color: #b48f58; color: {GOLD}; }}
SkillTreeView QPushButton[part="main"]:hover {{ background: #4a3f2e; }}
SkillTreeView QPushButton[part="main"]:disabled {{ background: #18191c;
    color: #77726f; border-color: #3a3a3c; }}
SkillTreeView QPushButton[part="wide"] {{ padding: 0 5px; }}
SkillTreeView QPushButton[part="tab"] {{ background: transparent;
    color: #8a8683; border: none; border-bottom: 2px solid transparent;
    border-radius: 0; padding: 0 18px; }}
SkillTreeView QPushButton[part="tab"]:hover {{ color: {TEXT}; }}
SkillTreeView QPushButton[part="tab"]:checked {{ color: {TEXT};
    border-bottom-color: {GOLD}; }}
SkillTreeView QPushButton[part="tab"]:disabled {{ color: #55524f; }}
SkillTreeView QPushButton[part="tab"]:focus {{ background: #26272b; }}
"""


class _Diamond(QAbstractButton):
    """One of the weapon filters."""

    def __init__(self, icon: str, title: str, parent: QWidget):
        super().__init__(parent)
        self.icon_name = icon
        self.art = Art()
        self.setCheckable(True)
        self.setAccessibleName(title)
        self.setToolTip(title)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    @property
    def plain(self) -> bool:
        """Whether it is a word, because its picture is missing."""
        return self.art.get(self.icon_name) is None

    def sizeHint(self) -> QSize:
        return QSize(90, 90)

    def _paint_plain(self) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        on = self.isChecked()
        p.setPen(QPen(QColor(PICKED if self.hasFocus() else GOLD if on
                             else "#5e5e5e"), 1.5 if self.hasFocus() else 1))
        p.setBrush(QColor("#3a3226" if on else "#232428"))
        p.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 3, 3)
        box = self.rect().adjusted(5, 3, -5, -3)
        words = self.accessibleName().split()
        for px in range(11, 7, -1):         # a long word cannot wrap
            p.setFont(game_font("", px))
            if all(p.fontMetrics().horizontalAdvance(w) <= box.width()
                   for w in words):
                break
        p.setPen(QColor(GOLD if on else TEXT))
        p.drawText(box,
                   Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                   self.accessibleName())
        p.end()

    def paintEvent(self, _event) -> None:
        if self.plain:
            self._paint_plain()
            return
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        side = min(self.width(), self.height())
        c = QPointF(self.rect().center()) + QPointF(.5, .5)
        _draw(p, self.art.get("cd_uitexture_skilltree_weapon_category_bg_00"),
              c.x(), c.y(), side)
        on = self.isChecked()
        icon = self.art.get(self.icon_name, GOLD if on else "#ffffff")
        _draw(p, icon, c.x(), c.y(), side * .75, 0,
              1 if on or self.underMouse() else .72)
        if self.hasFocus():
            p.setPen(QPen(QColor(PICKED), 1.5))
            r = side / 2 - 3
            p.drawPolygon([c + QPointF(0, -r), c + QPointF(r, 0),
                           c + QPointF(0, r), c + QPointF(-r, 0)])
        p.end()

    def hitButton(self, at: QPoint) -> bool:
        if self.plain:
            return self.rect().contains(at)
        c = self.rect().center()
        return abs(at.x() - c.x()) + abs(at.y() - c.y()) \
            <= min(self.width(), self.height()) / 2


class _Filters(QWidget):
    """Where the weapon filters are, in a column."""

    resized = Signal()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.resized.emit()


class _Picture(QLabel):
    """A picture of the game at a fixed size."""

    def __init__(self, side: int):
        super().__init__()
        self.side = side
        self.setFixedSize(side, side)

    def show_image(self, im: QImage | None, opacity: float = 1) -> None:
        self._what = im, opacity
        self.update()

    def paintEvent(self, _event) -> None:
        im, opacity = getattr(self, "_what", (None, 1))
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        _draw(p, im, self.side / 2, self.side / 2, self.side, 0, opacity)
        p.end()


class _Title(QWidget):
    """The bar with the skill's icon and name."""

    def __init__(self) -> None:
        super().__init__()
        self.art = Art()
        row = QHBoxLayout(self)
        row.setContentsMargins(6, 4, 8, 4)
        row.setSpacing(10)
        self.icon = _Picture(52)
        row.addWidget(self.icon)
        self.name = Wrapped()
        self.name.setWordWrap(True)
        row.addWidget(self.name, 1)
        self.setMinimumHeight(62)

    def paintEvent(self, _event) -> None:
        im = self.art.get("cd_common_tooltip_title_bg_08")
        if im is not None:
            p = QPainter(self)
            p.setRenderHints(_SMOOTH)
            p.drawImage(QRectF(self.rect()), im)
            p.end()


class _Rule(QWidget):
    """The thin line with a dot, between parts of the panel."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedHeight(13)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        y = self.height() / 2
        p.fillRect(QRectF(0, y - .5, self.width(), 1),
                   QColor(255, 255, 255, 38))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor("#cecece"))
        p.drawEllipse(QPointF(3, y), 1.8, 1.8)
        p.end()


class _Linked(QWidget):
    """A skill that comes with a level."""

    def __init__(self, art: Art, know: T.Know, level: int, there: bool,
                 make: Callable[..., QLabel]):
        super().__init__()
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(9)
        pic = _Picture(35)
        colour = TEXT if there else DIM
        pic.show_image(art.icon(know.icon), 1 if there else .35)
        row.addWidget(pic, 0, Qt.AlignmentFlag.AlignTop)
        pic.setVisible(art.icon(know.icon) is not None)
        words = QVBoxLayout()
        words.setSpacing(0)
        name = make(know.name, 15)
        name.setProperty("lookKeep", True)     # the same in both themes
        name.setStyleSheet(f"color: {colour};")
        words.addWidget(name)
        words.addWidget(make(
            tr("save.map.with_level" if there
               else "save.map.with_level_not_yet", level=level), 12, "dim"))
        row.addLayout(words, 1)
        about = know.at(1).text
        if about:
            self.setToolTip(about)
            self.setAccessibleDescription(about)


# ── the view ───────────────────────────────────────────────────────────


class SkillTreeView(QWidget):
    """Tabs, filters, the tree, and what is picked."""

    #: a change was made: whoever hears it calls :meth:`refresh`
    changed = Signal()
    #: something to tell, or "" once it is past, and which kind of label it
    #: is for: "bad" for why something can't be done, "label" for the rest
    said = Signal(str, str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_QSS)
        self._skills: T.Skills | None = None
        self._catalog: Catalog | None = None
        self._art: Art | None = None
        self._art_of: Catalog | None = None
        self._tasks: list[Task] = []
        self._closed = False
        self._family = ""
        self._owner = 0
        self._weapon: T.Weapon | None = None
        self._picked: dict[int, int] = {}
        self._goal = 0                      # to be shown once the art is here
        #: whose text the panel shows, to know when it is another's
        self._shown: tuple[T.Skills, int] | None = None
        self._labels: list[tuple[QLabel, int]] = []
        self._build()
        self.destroyed.connect(lambda *_a, t=self._tasks: _end(t))

    # -- building -------------------------------------------------------

    def _build(self) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        self._pages = QStackedWidget()
        col.addWidget(self._pages)
        wait = QWidget()
        inside = QVBoxLayout(wait)
        inside.addStretch(1)
        self._wait_text = Wrapped()
        self._wait_text.setWordWrap(True)
        self._wait_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        inside.addWidget(self._wait_text)
        self._wait_bar = IndeterminateProgressBar(start=False)
        self._wait_bar.setFixedWidth(240)
        self._wait_bar.setAccessibleName(tr("save.map.loading"))
        inside.addWidget(self._wait_bar, 0, Qt.AlignmentFlag.AlignCenter)
        inside.addStretch(1)
        self._pages.addWidget(wait)
        main = QWidget()
        self._pages.addWidget(main)
        row = QHBoxLayout(main)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        left = QVBoxLayout()
        left.setContentsMargins(0, 4, 0, 0)
        left.setSpacing(0)
        row.addLayout(left, 1)
        self._top = QWidget()
        # until the buttons in it have their place it asks for no room
        self._top.setMinimumWidth(1)
        self._tabs = QHBoxLayout(self._top)
        self._tabs.setContentsMargins(0, 0, 0, 0)
        self._tabs.setSpacing(6)
        self._tabs.addStretch(1)
        self._tab_group = QButtonGroup(self)
        self._tab_buttons: dict[int, QPushButton] = {}
        for owner, (_key, name) in T.CHARACTERS.items():
            b = self._button(name, "tab", 18, 36)
            b.setCheckable(True)
            b.clicked.connect(lambda _c=False, o=owner: self.show_owner(o))
            self._tab_group.addButton(b)
            self._tab_buttons[owner] = b
            self._tabs.addWidget(b)
        self._tabs.addStretch(1)
        self._acts = QWidget()
        acts = QHBoxLayout(self._acts)
        acts.setContentsMargins(0, 0, 0, 0)
        acts.setSpacing(6)
        self._max = self._button(tr("save.map.max_all"), "tab", 15, 36)
        self._max.clicked.connect(lambda: self._on_max(self._owner))
        self._max_everyone = self._button(tr("save.map.max_everyone"), "tab",
                                          15, 36)
        self._max_everyone.clicked.connect(lambda: self._on_max(None))
        self._reset_all = self._button("", "tab", 15, 36)
        self._reset_all.clicked.connect(self._on_reset_all)
        for b in (self._max, self._max_everyone, self._reset_all):
            acts.addWidget(b)
        self._tabs.addWidget(self._acts)
        self._left = left
        left.addWidget(self._top)
        middle = QHBoxLayout()
        middle.setSpacing(0)
        self._filters = _Filters()
        self._filters.setFixedWidth(86)
        self._filters.resized.connect(self._place_filters)
        self._filter_group = QButtonGroup(self)
        self._diamonds: list[_Diamond] = []
        middle.addWidget(self._filters)
        self.canvas = TreeCanvas()
        self.canvas.picked.connect(self._pick)
        self.canvas.stepped.connect(self._step)
        middle.addWidget(self.canvas, 1)
        left.addLayout(middle, 1)
        row.addWidget(self._build_panel())

    def _build_panel(self) -> QWidget:
        self._panel = panel = QFrame()
        panel.setObjectName("skillPanel")
        col = QVBoxLayout(panel)
        col.setContentsMargins(14, 8, 18, 12)
        col.setSpacing(8)
        count = QHBoxLayout()
        count.setSpacing(6)
        count.addStretch(1)
        self._count_icon = _Picture(38)
        count.addWidget(self._count_icon)
        self._count = self._label("", 17)
        count.addWidget(self._count)
        col.addLayout(count)
        self._title = _Title()
        self._labels.append((self._title.name, 24))
        col.addWidget(self._title)
        inner = QWidget()
        inner.setObjectName("skillPanelInner")
        self._about = QVBoxLayout(inner)
        self._about.setContentsMargins(2, 0, 10, 0)
        self._about.setSpacing(6)
        self._scroll = scrolling(tr("save.map.about_skill"), inner)
        col.addWidget(self._scroll, 1)
        self._up = self._button(tr("save.map.learn"), "main", 16, 38)
        self._up.clicked.connect(lambda: self._step(self.canvas.selected, 1))
        self._down = self._button(tr("save.map.level_down"), "wide", 15, 34)
        self._down.clicked.connect(
            lambda: self._step(self.canvas.selected, -1))
        self._reset = self._button(tr("save.map.reset_skill"), "wide", 15, 34)
        self._reset.clicked.connect(self._on_reset)
        self._why = self._label("", 13, "dim")
        col.addWidget(self._why)
        col.addWidget(self._up)
        pair = QHBoxLayout()
        pair.setSpacing(8)
        pair.addWidget(self._down, 1)
        pair.addWidget(self._reset, 1)
        col.addLayout(pair)
        return panel

    def _label(self, text: str, px: int, part: str = "") -> QLabel:
        out = Wrapped(text)
        out.setTextFormat(Qt.TextFormat.PlainText)
        out.setWordWrap(True)
        out.setProperty("part", part)
        out.setFont(game_font(self._family, px))
        return out

    def _button(self, text: str, part: str, px: int, height: int
                ) -> QPushButton:
        out = QPushButton(text)
        out.setProperty("part", part)
        out.setProperty("px", px)
        out.setFont(game_font(self._family, px))
        out.setFixedHeight(height)
        out.setCursor(Qt.CursorShape.PointingHandCursor)
        return out

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._panel.setFixedWidth(max(270, min(430, self.width() * 27 // 100)))
        self._panel.layout().activate()
        self._fit_about()
        self._place_acts()

    def _place_acts(self) -> None:
        """The buttons for all skills go beside the characters, or under
        them when there is no room for both."""
        room = self.width() - self._panel.width()
        tabs = sum(b.sizeHint().width() + 6
                   for b in self._tab_buttons.values())
        need = tabs + self._acts.sizeHint().width() + 12
        # or the row would keep the page from getting that narrow
        self._top.setMinimumWidth(tabs)
        under = self._left.indexOf(self._acts) >= 0
        if (need > room) == under:
            return
        if under:
            self._left.removeWidget(self._acts)
            self._tabs.addWidget(self._acts)
        else:
            self._tabs.removeWidget(self._acts)
            self._left.insertWidget(1, self._acts, 0,
                                    Qt.AlignmentFlag.AlignHCenter)

    def _place_filters(self) -> None:
        n = len(self._diamonds)
        if not n:
            return
        # half over each other, as in the game
        high = self._filters.height()
        side = max(36, min(86, (high - 8) // n))
        top = max(0, (high - side * n) // 2)
        for i, d in enumerate(self._diamonds):
            wide = 84 if d.plain else side
            d.setGeometry((86 - wide) // 2, top + i * side, wide, side)

    # -- loading --------------------------------------------------------

    def show_skills(self, skills: T.Skills | None, catalog: Catalog | None
                    ) -> None:
        """A save's skills, or that there are none to show."""
        if self._skills is None or skills is None \
                or skills.book is not self._skills.book:
            self._picked = {}
        self._skills, self._catalog = skills, catalog
        if skills is None or catalog is None:
            self._wait(tr("save.map.skills_unread" if catalog
                          else "save.map.skills_no_game"), False)
            return
        if self._art is not None and self._art_of is catalog:
            self._show_all()
            return
        self._wait(tr("save.map.skills_loading"), True)
        if not self._tasks and not self._closed:
            book = skills.book

            def work(task: Task) -> Art:
                with stoppable(task.cancelled):
                    return load_art(catalog, book)
            task = Task(work, self)
            task.setProperty("of", id(catalog))
            self._tasks.append(task)
            task.finished.connect(self._loaded)
            task.start()

    def _wait(self, text: str, busy: bool) -> None:
        self._wait_text.setText(text)
        self._wait_text.setFont(game_font(self._family, 17))
        self._wait_bar.setVisible(busy)
        if busy:
            self._wait_bar.start()
        else:
            self._wait_bar.stop()
        self._pages.setCurrentIndex(0)

    def _loaded(self) -> None:
        if not self._tasks or not self._tasks[0].isFinished():
            return
        task = self._tasks.pop()
        if self._closed:
            return
        self._wait_bar.stop()
        if task.error is not None:
            logger.warning("skill tree: art not read: %s: %s",
                           type(task.error).__name__, task.error)
        if self._catalog is not None \
                and task.property("of") == id(self._catalog):
            self._use_art(task.result or Art(), self._catalog)
            if self._art.plain:
                self.said.emit(tr("save.map.skills_no_pictures"), "bad")
        task.deleteLater()
        if self._catalog is not None:
            self.show_skills(self._skills, self._catalog)

    def _use_art(self, art: Art, catalog: Catalog | None) -> None:
        """Dress everything in the game's art and font."""
        self._art, self._art_of = art, catalog
        if art.font:
            number = QFontDatabase.addApplicationFontFromData(art.font)
            families = QFontDatabase.applicationFontFamilies(number) \
                if number >= 0 else []
            self._family = families[0] if families else ""
        art.font = None
        self.canvas.use(art, self._family)
        self._title.art = art
        self._count_icon.show_image(art.get(_LINK))
        for b in self.findChildren(QPushButton):
            b.setFont(game_font(self._family, b.property("px") or 15))
        self._why.setFont(game_font(self._family, 13))
        self._count.setFont(game_font(self._family, 17))
        self._title.name.setFont(game_font(self._family, 23))

    def stop(self, timeout_ms: int = 60000) -> bool:
        """End the thread; the view is going away."""
        self._closed = True
        return _end(self._tasks, timeout_ms)

    # -- showing --------------------------------------------------------

    def _show_all(self) -> None:
        self._pages.setCurrentIndex(1)
        goal, self._goal = self._goal, 0
        if goal:
            self.go_to(goal)
        else:
            self.show_owner(self._owner)

    def show_owner(self, owner: int) -> None:
        """One character's tree."""
        if self._skills is None or self._art is None:
            self._owner = owner
            return
        new = owner != self._owner or not self._diamonds
        self._owner = owner
        self._tab_buttons[owner].setChecked(True)
        if new:
            self._weapon = None
            self._fill_filters(self._skills.book.tree(owner))
        tree = self._skills.book.tree(owner)
        if owner not in self._picked:
            near = [n for n in tree.nodes if n.kind != T.UNSEEN]
            self._picked[owner] = min(near, key=lambda n: math.dist(
                (n.x, n.y), tree.focus)).know
        self.canvas.selected = self._picked[owner]
        self.refresh()

    def _fill_filters(self, tree: T.Tree) -> None:
        for d in self._diamonds:
            self._filter_group.removeButton(d)
            d.hide()
            d.deleteLater()
        self._diamonds = []
        for w in (None, *tree.weapons):
            d = _Diamond("cd_uitexture_tab_icon_skilltree_All" if w is None
                         else w.icon,
                         tr("save.map.all_weapons") if w is None else w.title,
                         self._filters)
            d.art = self._art
            d.setChecked(w is None)
            d.clicked.connect(lambda _c=False, w=w: self._filter(w))
            self._filter_group.addButton(d)
            self._diamonds.append(d)
            d.show()
        self._place_filters()

    def _filter(self, weapon: T.Weapon | None) -> None:
        self._weapon = weapon
        self.refresh()

    @staticmethod
    def _is_own(know: T.Know, level: int, v: T.Variant | None) -> bool:
        """Whether a skill is another one with a weapon than it is said to
        be without."""
        lv = know.at(level)
        return v is not None and (
            v.name not in ("", lv.name) or v.text not in ("", lv.text)
            or v.icon not in ("", know.icon))

    def _variant(self, know: T.Know, level: int) -> tuple[
            T.Variant | None, bool]:
        """What a skill is with the picked weapon, and whether it can be
        done with it at all."""
        if self._weapon is None:
            return None, True
        mine = {w.key for w in self._skills.book.tree(self._owner).weapons}
        has = [v for v in know.at(level).variants if v.weapon in mine]
        got = next((v for v in has if v.weapon == self._weapon.key), None)
        # without a word for this weapon it is one of the first weapon only,
        # when there is a word for another
        return got, got is not None or not has or self._weapon.first

    def refresh(self) -> None:
        """Bring everything in step with the changes."""
        if self._skills is None or self._art is None:
            return
        s, book = self._skills, self._skills.book
        tree = book.tree(self._owner)
        levels, can = s.levels(), s.can_learn()
        looks, names = {}, {}
        for n in tree.nodes:
            if n.kind == T.UNSEEN:
                continue
            k = book.knows[n.know]
            level = levels[n.know]
            v, able = self._variant(k, level)
            looks[n.know] = Look(
                v.icon if v is not None and v.icon else k.icon, n.kind, level,
                len(k.levels), n.know in can,
                tuple(levels[x] > 0 for lv in k.levels for x in lv.links),
                not able, self._is_own(k, level, v))
            if self._art.icon(looks[n.know].icon) is None:
                looks[n.know] = replace(looks[n.know],
                                        letters=_letters(k.name))
            name = v.name if v is not None and v.name else k.at(level).name \
                or k.name
            names[n.know] = tr(
                "save.map.node_level", skill=name, level=level,
                most=len(k.levels)) if level and len(k.levels) > 1 else tr(
                "save.map.node_learned" if level
                else "save.map.node_not_learned", skill=name)
        self.canvas.show_tree(tree, looks, names)
        own = sum(k.own for k in looks.values())
        for d in self._diamonds:
            title = d.accessibleName()
            d.setToolTip(
                title if not d.isChecked() or not own else
                trn("save.map.weapon_own", own, weapon=title))
        p = s.points(self._owner)
        pictured = self._art.get(_LINK) is not None
        self._count_icon.setVisible(p is not None and pictured)
        self._count.setVisible(p is not None)
        if p is not None:
            self._count.setText(f"\u00d7 {p.left}" if pictured
                                else tr("save.map.links_left", n=p.left))
        said = tr("save.map.links_left_of", name=tree.name,
                  left=f"{p.left:,}", total=f"{p.total:,}") \
            if p is not None else tr("save.map.links_not_said")
        self._count.setAccessibleName(said)
        self._count.setToolTip(said)
        self._count_icon.setToolTip(said)
        self._reset_all.setText(tr("save.map.reset_character",
                                   name=tree.name))
        self._reset_all.setToolTip(tr("save.map.reset_character_about",
                                      name=tree.name))
        self._switch(self._reset_all, bool(
            p is not None and not s.shut(self._owner) and (
                p.spent or any(levels[k] > s.was_level(k)
                               for k in s.changed(self._owner)))))
        also = s.also_learn(self._owner)
        about = " ".join(filter(None, (
            tr("save.map.max_about", name=tree.name),
            trn("save.map.max_about_others", len(also), names=T._and(also))
            if also else "")))
        self._max.setAccessibleName(tr("save.map.max_character",
                                       name=tree.name))
        for b, owner, does in (
                (self._max, self._owner, about),
                (self._max_everyone, None,
                 tr("save.map.max_everyone_about"))):
            why = s.why_not_max(owner)
            b.setToolTip(why or does)
            b.setAccessibleDescription(why)
            self._switch(b, not why)
        self._place_acts()
        self._show_picked(levels)

    def _switch(self, button: QPushButton, on: bool) -> None:
        """Switch a button on or off. Qt gives the focus of one that goes
        off to the next button, and a key pressed again would do something
        else there: the tree takes it, where + and - go on working."""
        if not on and button.hasFocus():
            self.canvas.setFocus()
        button.setEnabled(on)

    def _show_picked(self, levels: dict[int, int]) -> None:
        s, know = self._skills, self._picked[self._owner]
        k, level = s.book.knows[know], levels[know]
        most = len(k.levels)
        v, able = self._variant(k, level)
        self.canvas.selected = know
        self.canvas.setAccessibleDescription(self.canvas.names.get(know, ""))
        self._title.name.setText(v.name if v is not None and v.name
                                 else k.at(level).name or k.name)
        icon = self._art.icon(v.icon if v is not None and v.icon else k.icon)
        self._title.icon.show_image(icon, 1 if level else .5)
        self._title.icon.setVisible(icon is not None)
        self._title.update()
        _clear(self._about)
        add = self._about.addWidget
        was = s.was_level(know)
        line = (tr("save.map.level_of", level=level, most=most)
                if most > 1 else tr("save.map.learned")) \
            if level else tr("save.map.not_learned")
        add(self._label(line, 21, "gold" if level else "dim"))
        if was != level:
            add(self._label(tr("save.map.was_level", level=was) if was else
                            tr("save.map.was_not_learned"), 13, "dim"))
        if not able:
            add(self._label(tr("save.map.not_with_weapon",
                               weapon=self._weapon.within), 14, "bad"))
        if self._is_own(k, level, v):
            add(self._label(tr("save.map.with_weapon",
                               weapon=self._weapon.within), 14, "gold"))
        text = v.text if v is not None and v.text else k.at(level).text
        if text:
            add(self._label(text, 16))
        if level < most:
            self._show_next(s, k, level + 1, text)
        if bare := "" if s.lock(know) else s.lacks([know]):
            add(self._label(bare, 14, "bad"))
        links = [(n, x) for n, lv in enumerate(k.levels, 1)
                 for x in lv.links]
        if links:
            add(_Rule())
            for n, x in links:
                add(_Linked(self._art, s.book.knows[x], n, levels[x] > 0,
                            self._label))
        for i in range(self._about.count()):
            self._about.itemAt(i).widget().show()   # or it has no height yet
        self._about.addStretch(1)
        self._fit_about()
        if self._shown != (s, know):
            self._shown = s, know
            self._scroll.delegate.vScrollBar.scrollTo(0, useAni=False)
            self._scroll.verticalScrollBar().setValue(0)
        up = s.why_not(know, level + 1)
        down = s.why_not(know, level - 1)
        self._up.setText(tr("save.map.highest_level" if level >= most else
                            "save.map.level_up" if level else
                            "save.map.learn"))
        lowest = s.lowest(know)
        self._switch(self._up, not up)
        self._switch(self._down, not down)
        self._switch(self._reset, lowest < level)
        self._down.setText(tr("save.map.unlearn" if level == 1
                              else "save.map.level_down"))
        lacks = level < most and any(
            not there for _name, there in s.needs(know, level + 1))
        lock = s.lock(know)
        # what it needs is in the list above already
        self._why.setText("\n".join(filter(None, (
            lock or (up if up and level < most and not lacks
                     else down if down and level else ""),
            tr("save.map.taught_once")
            if level == 1 and not down and s.was_taught(know) else "",
            *(tr("save.map.may_lose", level=n, skill=s.book.name(x))
              for n, x in s.may_lose(know, lowest) if n <= level),
            self._used_up([know], lowest) if not lock else ""))))
        self._why.setVisible(bool(self._why.text()))

    def _used_up(self, knows: Iterable[int], to: int | None = None) -> str:
        """That the other items some levels of the save cost don't come back
        when these skills go to level ``to``, by default the one they are
        at."""
        s = self._skills
        gone = [x for k in knows for x in s.used_up(
            k, s.level(k) if to is None else to)]
        return tr("save.map.items_used_up", items=T._and(gone)) \
            if gone else ""

    def _fit_about(self) -> None:
        """Labels that wrap say how high they are only for a width."""
        inner = self._scroll.widget()
        w = self._scroll.viewport().width()
        inner.setMinimumHeight(self._about.totalHeightForWidth(w))

    def _show_next(self, s: T.Skills, k: T.Know, n: int, text: str) -> None:
        lv = k.levels[n - 1]
        add = self._about.addWidget
        if n > 1 and lv.text and lv.text != text:
            add(_Rule())
            add(self._label(tr("save.map.level", level=n), 17, "gold"))
            add(self._label(lv.text, 15, "dim"))
        if lv.price and not s.lock(k.key):
            who = s.gives(k.key)
            add(self._label(tr("save.map.free"), 16, "gold"))
            add(self._label(" ".join(filter(None, (
                tr("save.map.free_takes_nothing",
                   name=s.book.nodes[k.key][1].name),
                trn("save.map.free_gets" if len(who) == 1
                    else "save.map.free_gets_each", lv.cost,
                    names=T._and(who)) if who else "",
                tr("save.map.free_untried")))), 13, "dim"))
        elif not s.why_not(k.key, n):
            more = [tr("save.map.whose_skill",
                       name=s.book.nodes[x][1].name, skill=s.book.name(x))
                    for x in s.learned_with(k.key)]
            add(self._label(tr("save.map.free"), 16, "gold"))
            add(self._label(" ".join(filter(None, (
                tr("save.map.free_without_links"),
                tr("save.map.free_brings", skills=T._and(more))
                if more else "",
                tr("save.map.free_untried")))), 13, "dim"))
        if lv.price:
            add(self._label(tr("save.map.game_price", price=lv.price), 13,
                            "dim"))
        if not s.lock(k.key):
            found = s.book.research
            if not s.why_not(k.key, n) and s.research_for(k.key, n):
                add(self._label(tr("save.map.waits_for_research"), 13,
                                "gold"))
            for x in s.comes_with(k.key, n):
                if x in found:
                    continue
                add(self._label(tr("save.map.quest_gives",
                                   skill=s.book.name(x)), 13, "dim"))
        for name, there in s.needs(k.key, n):
            add(self._label(tr("save.map.needs_there" if there
                               else "save.map.needs", skill=name), 14,
                            "dim" if there else "bad"))

    def _pick(self, know: int) -> None:
        self._picked[self._owner] = know
        self._show_picked(self._skills.levels())

    def show_change(self, card: str) -> None:
        """Show what a line of the list of changes is about."""
        s = self._skills
        self.go_to(s.skill_of(card) if s is not None else 0)

    def go_to(self, know: int) -> None:
        """Show a skill, whoever's it is."""
        if self._skills is None or self._art is None:
            self._goal = know
            return
        got = self._skills.book.nodes.get(know)
        if got is not None:
            self._picked[got[1].owner] = know
            self.show_owner(got[1].owner)
            self.canvas.go_to(know)

    # -- changing -------------------------------------------------------

    def _do(self, what: Callable[[], object]) -> None:
        try:
            what()
        except BadValue as e:
            self.said.emit(str(e), "bad")
            return
        self.said.emit("", "label")
        self.changed.emit()

    def _step(self, know: int, by: int) -> None:
        s = self._skills
        if s is None or not know:
            return
        to = s.level(know) + by
        if by > 0 and not s.why_not(know, to) \
                and (new := s.research_for(know, to)) \
                and self._ask_research(new, s._called(know, to)) is None:
            return
        self._do(lambda: s.set_level(know, to))

    def _ask_research(self, results: list[int], skill: str = "",
                      owner: int | None = None) -> bool | None:
        """Whether to finish the research some levels wait for; None when
        nothing is to be done at all."""
        from cdumm.gui.pages.bulk_dialogs import ResearchDialog
        box = ResearchDialog(self._skills, results, skill, owner,
                             self._family, self.window())
        try:
            return box.research if box.exec() else None
        finally:
            box.deleteLater()

    def _on_reset(self) -> None:
        self._do(lambda: self._skills.reset(self.canvas.selected))

    def _on_max(self, owner: int | None) -> None:
        s, got, research = self._skills, [], True
        if not s.why_not_max(owner) and (new := s.research_for_max(owner)):
            research = self._ask_research(new, owner=owner)
            if research is None:
                return
        self._do(lambda: got.append(s.max_all(owner, research)))
        if got:
            self.said.emit(got[0].text, "label")

    def _on_reset_all(self) -> None:
        s, owner = self._skills, self._owner
        left, before = [], s.levels()
        self._do(lambda: left.append(s.reset_all(owner)))
        if left:
            now = s.levels()
            others = list(dict.fromkeys(
                name for o, (_key, name) in T.CHARACTERS.items()
                if o != owner and any(now[n.know] < before[n.know]
                                      for n in s.book.tree(o).nodes)))
            self.said.emit(" ".join(filter(None, (
                tr("save.map.reset_others_too", names=T._and(others))
                if others else "",
                trn("save.map.links_stay", left[0]) if left[0] else "",
                self._used_up(sorted(s.changed(owner)))))), "label")


def _with_tab(w: QWidget) -> Iterator[QWidget]:
    """What the keyboard can go to in ``w``, as it is laid out."""
    if w.focusPolicy() != Qt.FocusPolicy.NoFocus:
        yield w
    if isinstance(w, _WHOLE):
        return
    if isinstance(w, QScrollArea):
        inside = [w.widget()]           # not its bars
    elif w.layout() is not None:
        inside = _laid_out(w.layout())
    else:
        inside = [x for x in w.children()
                  if isinstance(x, QWidget) and not x.isWindow()]
    for x in inside:
        if x is not None:
            yield from _with_tab(x)


def _laid_out(at: QLayout) -> Iterator[QWidget]:
    for i in range(at.count()):
        item = at.itemAt(i)
        if item.widget() is not None:
            yield item.widget()
        elif item.layout() is not None:
            yield from _laid_out(item.layout())


def put_in_tab_order(w: QWidget) -> None:
    """Qt puts what is made anew at the end of the whole window: let the Tab
    key go through ``w`` as one reads it."""
    for a, b in pairwise(_with_tab(w)):
        QWidget.setTabOrder(a, b)


def scrolling(name: str, inner: QWidget) -> SmoothScrollArea:
    """Something that scrolls on the parts' dark ground, which stays dark in
    the light theme: so does its bar."""
    out = SmoothScrollArea()
    out.setWidgetResizable(True)
    out.setFrameShape(QFrame.Shape.NoFrame)
    out.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    out.setAccessibleName(name)
    out.setWidget(inner)
    bar = out.delegate.vScrollBar
    bar.handle.setLightColor(bar.handle.darkColor)
    bar.groove.setLightBackgroundColor(bar.groove.darkBackgroundColor)
    for b in (bar.groove.upButton, bar.groove.downButton):
        b.setLightColor(b.darkColor)
    return out


def _clear(col: QVBoxLayout) -> None:
    while col.count():
        w = col.takeAt(0).widget()
        if w is not None:
            w.hide()
            w.deleteLater()


def _end(tasks: Iterable[Task], timeout_ms: int = 60000) -> bool:
    ok, tasks = True, list(tasks)
    try:
        for t in tasks:
            t.cancel()
        for t in tasks:
            ok &= t.wait(timeout_ms)
    except RuntimeError:
        pass                    # already deleted by Qt
    return ok
