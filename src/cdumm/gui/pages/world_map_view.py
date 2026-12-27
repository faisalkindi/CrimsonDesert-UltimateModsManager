"""The save editor's world map: the map with its legend, and beside it what
can be done to it.

``cdumm.engine.save_map`` holds the rules, ``world_map_canvas`` draws the
map; :class:`WorldMapView` shows a save's
:class:`~cdumm.engine.save_map.MapEdits` and says ``changed`` after an edit.
It looks like the skill trees next to it (``skill_tree_view``).
"""
from __future__ import annotations

import logging
import math
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontDatabase,
    QFontMetricsF,
    QImage,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IndeterminateProgressBar

from cdumm.engine import map_tables as T
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as M
from cdumm.engine.mod_maker_data import BadValue, Catalog
from cdumm.engine.save_editor import OpenSave
from cdumm.gui import look
from cdumm.gui.page_texts import Wrapped
from cdumm.gui.pages.mod_maker_widgets import Task
from cdumm.gui.pages.skill_tree_view import (
    _SMOOTH,
    BLOCKED,
    DARK,
    DIM,
    GOLD,
    PICKED,
    TEXT,
    _draw,
    _end,
    _sheet,
    game_font,
    scrolling,
)
from cdumm.gui.pages.world_map_canvas import (
    COLOURS,
    FOG,
    GONE,
    SEA,
    SHUT,
    WANT,
    WORLD,
    MapArt,
    MapCanvas,
    Pin,
    Veil,
    load_art,
    paint_pin,
    title_of,
    veils,
)
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["WorldMapView"]

GREEN = "#9ed27a"
#: what is shown before anything is chosen
_FIRST = (*(c for c in COLOURS if c.startswith(M.TRAVEL)),
          f"{M.POINTS}chests")
_STATES = {M.HAVE: "save.map.state_have", WANT: "save.map.state_want",
           M.ADD: "save.map.state_add", M.HELD: "save.map.state_held",
           GONE: "save.map.state_gone"}
#: and for a fast travel point
_OPEN = {M.HAVE: "save.map.nexus_have", WANT: "save.map.nexus_want",
         M.ADD: "save.map.nexus_add", M.HELD: "save.map.nexus_held"}

#: a choice that has no pins of its own -> those it is about
_ABOUT = {M.UNMARK: M.HINTS}

_QSS = f"""
WorldMapView, #mapPanel, #mapPanelInner {{ background: {DARK}; }}
#mapFloat {{ background: rgba(18, 19, 22, 238);
    border: 1px solid #4a4b50; border-radius: 4px; }}
#mapFloatInner {{ background: transparent; }}
#mapNote {{ background: #232428; border: 1px solid #4a4b50;
    border-radius: 3px; }}
WorldMapView QLabel {{ background: transparent; color: {TEXT}; }}
WorldMapView QLabel[part="dim"] {{ color: {DIM}; }}
WorldMapView QLabel[part="gold"] {{ color: {GOLD}; }}
WorldMapView QLabel[part="good"] {{ color: {GREEN}; }}
WorldMapView QLabel[part="bad"] {{ color: {BLOCKED}; }}
WorldMapView QPushButton {{ background: #232428; color: {TEXT};
    border: 1px solid #5e5e5e; border-radius: 2px; padding: 0 12px; }}
WorldMapView QPushButton:hover {{ border-color: {GOLD}; color: {GOLD}; }}
WorldMapView QPushButton:focus {{ border: 1px solid {PICKED}; }}
WorldMapView QPushButton:disabled {{ color: #77726f;
    border-color: #3a3a3c; background: #18191c; }}
WorldMapView QPushButton[part="main"] {{ background: #3a3226;
    border-color: #b48f58; color: {GOLD}; }}
WorldMapView QPushButton[part="main"]:hover {{ background: #4a3f2e; }}
WorldMapView QPushButton[part="main"]:disabled {{ background: #18191c;
    color: #77726f; border-color: #3a3a3c; }}
WorldMapView QPushButton[part="flat"] {{ background: transparent;
    border: 1px solid transparent; padding: 0 6px; }}
WorldMapView QPushButton[part="flat"]:hover {{ color: {GOLD}; }}
WorldMapView QPushButton[part="flat"]:focus {{
    border: 1px solid {PICKED}; }}
WorldMapView QPushButton[part="zoom"] {{ padding: 0; }}
"""


# ── pieces ─────────────────────────────────────────────────────────────


class _Check(QCheckBox):
    """A box to tick, with a picture and a text that wraps; ``one`` is for
    one of a few that are chosen between."""

    def __init__(self, px: int, one: bool = False):
        super().__init__()
        self.one = one
        self.px = px
        self.family = ""
        self.picture: QImage | None = None
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        policy.setHorizontalPolicy(policy.Policy.Expanding)
        policy.setVerticalPolicy(policy.Policy.Minimum)
        self.setSizePolicy(policy)

    def _left(self) -> int:
        return 26 + (28 if self.picture is not None else 0)

    def _face(self) -> QFont:
        """What is painted: what the font leaves open, like the space
        between two words, comes from the widget."""
        return game_font(self.family, self.px).resolve(self.font())

    def heightForWidth(self, w: int) -> int:
        m = QFontMetricsF(self._face())
        return max(24, math.ceil(m.boundingRect(
            QRectF(0, 0, max(20, w - self._left() - 2), 2000),
            Qt.TextFlag.TextWordWrap, self.text()).height()) + 4)

    def sizeHint(self) -> QSize:
        m = QFontMetricsF(self._face())
        w = math.ceil(m.horizontalAdvance(self.text())) + self._left() + 6
        return QSize(w, self.heightForWidth(w))

    def minimumSizeHint(self) -> QSize:
        return QSize(120, 24)

    def hitButton(self, at) -> bool:
        return self.rect().contains(at)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        on, can = self.isChecked(), self.isEnabled()
        rtl, wide = self.isRightToLeft(), self.width()
        f = self._face()
        y = max(12.0, 2 + QFontMetricsF(f).height() / 2)
        box = QRectF(wide - 17.5 if rtl else 1.5, y - 8, 16, 16)
        if look.on():
            from cdumm.gui.look import views
            views.tick(p, box, self, on, self.one)
        else:
            edge = PICKED if self.hasFocus() else "#4a4b50" if not can else \
                GOLD if on or self.underMouse() else "#8a8b90"
            p.setPen(QPen(QColor(edge), 2 if self.hasFocus() else 1.4))
            p.setBrush(QColor("#18191c" if not can else "#6b4c16" if on
                              else "#232428"))
            if self.one:
                p.drawEllipse(box)
                if on:
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(TEXT if can else DIM))
                    p.drawEllipse(box.center(), 3.6, 3.6)
            else:
                p.drawRoundedRect(box, 2, 2)
        if on and not self.one and not look.on():
            c = box.center()
            p.setPen(QPen(QColor(TEXT if can else DIM), 2.2,
                          Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap,
                          Qt.PenJoinStyle.RoundJoin))
            p.drawPolyline([c + QPointF(-4.5, .5), c + QPointF(-1.2, 4),
                            c + QPointF(4.8, -3.8)])
        if self.picture is not None:
            _draw(p, self.picture, wide - 38 if rtl else 38, y, 26, 0,
                  1 if can else .5)
        p.setFont(f)
        p.setPen(QColor(views.colours_for(self)["text" if can else "dim"]
                        if look.on() else TEXT if can else "#8d8a87"))
        one = self.heightForWidth(self.width()) <= 24
        p.drawText(QRectF(2 if rtl else self._left(), 0 if one else 2,
                          wide - self._left() - 2,
                          24 if one else self.height()),
                   (Qt.AlignmentFlag.AlignRight if rtl else
                    Qt.AlignmentFlag.AlignLeft)
                   | Qt.AlignmentFlag.AlignAbsolute
                   | (Qt.AlignmentFlag.AlignVCenter if one
                      else Qt.AlignmentFlag.AlignTop)
                   | Qt.TextFlag.TextWordWrap, self.text())
        p.end()


class _Float(QFrame):
    """Something that lies on the map: what is under it isn't clicked."""

    def __init__(self, parent: QWidget):
        super().__init__(parent)
        self.setObjectName("mapFloat")
        self.setCursor(Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event) -> None:
        event.accept()

    def wheelEvent(self, event) -> None:
        event.accept()


class _Swatch(QWidget):
    """A small sample for the legend."""

    def __init__(self, paint: Callable[[QPainter], None]):
        super().__init__()
        self._paint = paint
        self.setFixedSize(26, 24)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        p.translate(13, 12)
        self._paint(p)
        p.end()


@dataclass
class _Row:
    """What is on screen of one choice."""

    check: _Check
    tag: QLabel
    count: QLabel
    about: QLabel
    held: QLabel


def _are_there(n: int) -> str:
    return trn("save.map.there_already", n)


# ── the view ───────────────────────────────────────────────────────────


#: said while a part has to wait for another one
WAITS = "save.map.waits_for_part"


class WorldMapView(QWidget):
    """The map with its legend, and what can be done to it."""

    #: a change was made: whoever hears it calls :meth:`refresh`
    changed = Signal()
    #: why something can't be done, or "" once something could
    said = Signal(str)
    #: a card of another part of the save editor to show
    elsewhere = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_QSS)
        self._doc: OpenSave | None = None
        self._edits: M.MapEdits | None = None
        self._chosen: set[str] = set()
        self._opened: set[int] = set()      # what is chosen opens these
        #: and takes out the marks of these
        self._gone: set[tuple[int, bytes]] = set()
        self._veils = Veil(), Veil()
        self._catalog: Catalog | None = None
        self._art: MapArt | None = None
        self._art_of: Catalog | None = None
        self._tasks: list[Task] = []
        self._closed = False
        #: another part of the save editor reads the game's files first
        self.waits = False
        self._family = ""
        self._shown = set(_FIRST)
        self._goal = ""                     # to be shown once it is loaded
        self._folded: bool | None = None    # the legend, once someone did
        self._sample = 0                    # the type of the legend's pins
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
        self.canvas = MapCanvas()
        self.canvas.picked.connect(self._show_picked)
        self.canvas.pressed.connect(self._on_one)
        self.canvas.regrouped.connect(
            lambda: self._show_picked(self.canvas.selected))
        self.canvas.name = self._pin_text
        row.addWidget(self.canvas, 1)
        self._build_legend()
        self._build_zoom()
        self._build_card()
        row.addWidget(self._build_panel())

    def _label(self, text: str, px: int, part: str = "") -> QLabel:
        out = Wrapped(text)
        out.setTextFormat(Qt.TextFormat.PlainText)
        out.setWordWrap(True)
        out.setProperty("part", part)
        out.setFont(game_font(self._family, px))
        self._labels.append((out, px))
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

    def _build_legend(self) -> None:
        """Which kinds are shown, and what the marks mean."""
        self._legend = _Float(self.canvas)
        col = QVBoxLayout(self._legend)
        col.setContentsMargins(8, 5, 4, 6)
        col.setSpacing(4)
        self._fold = self._button("", "flat", 15, 28)
        self._fold.clicked.connect(lambda: self._fold_legend(
            not self._legend_body.isHidden()))
        col.addWidget(self._fold, 0, Qt.AlignmentFlag.AlignLeft)
        inner = QWidget()
        inner.setObjectName("mapFloatInner")
        rows = QVBoxLayout(inner)
        rows.setContentsMargins(4, 0, 10, 0)
        rows.setSpacing(1)
        self._filters: dict[str, _Check] = {}
        for card in COLOURS:
            c = _Check(13)
            c.clicked.connect(lambda on, k=card: self._filter(k, on))
            self._filters[card] = c
            rows.addWidget(c)
        rows.addSpacing(6)
        rows.addWidget(self._label(tr("save.map.marks_mean"), 13, "gold"))
        for state, text in _STATES.items():
            self._gone_row = self._key_row(     # the last one's
                rows, tr(text), lambda p, s=state: paint_pin(
                    p, self._art or MapArt(), f"{M.POINTS}chests",
                    self._sample, s, 19))
        self._key_row(rows, tr("save.map.legend_covered"),
                      lambda p: self._fog_sample(p, FOG))
        self._gain_row = self._key_row(
            rows, tr("save.map.legend_uncovered"),
            lambda p: self._fog_sample(p, "#dfcf9d"))
        self._shut_row = self._key_row(rows, tr("save.map.legend_locked"),
                                       self._shut_sample)
        rows.addStretch(1)
        self._legend_body = scrolling(tr("save.map.legend"), inner)
        self._legend_body.enableTransparentBackground()
        col.addWidget(self._legend_body)

    def _key_row(self, rows: QVBoxLayout, text: str,
                 paint: Callable[[QPainter], None]) -> QWidget:
        w = QWidget()
        line = QHBoxLayout(w)
        line.setContentsMargins(0, 0, 0, 0)
        line.setSpacing(8)
        line.addWidget(_Swatch(paint))
        line.addWidget(self._label(text, 12, "dim"), 1)
        rows.addWidget(w)
        return w

    @staticmethod
    def _fog_sample(p: QPainter, colour: str) -> None:
        p.setPen(QPen(QColor("#6d6f75"), 1))
        p.setBrush(QColor(colour))
        p.drawRect(QRectF(-10, -7, 20, 14))

    @staticmethod
    def _shut_sample(p: QPainter) -> None:
        WorldMapView._fog_sample(p, SEA)
        p.setClipRect(QRectF(-10, -7, 20, 14))
        p.setPen(QPen(QColor(SHUT), 1.6))
        for i in range(-20, 24, 7):
            p.drawLine(QPointF(i + 7, -7), QPointF(i - 7, 7))

    def _fold_legend(self, folded: bool, by_hand: bool = True) -> None:
        if by_hand:
            self._folded = folded
        self._legend_body.setVisible(not folded)
        self._fold.setText(tr("save.map.legend_show" if folded
                              else "save.map.legend_hide"))
        self._place_floats()

    def _build_zoom(self) -> None:
        self._zoom = _Float(self.canvas)
        col = QVBoxLayout(self._zoom)
        col.setContentsMargins(4, 4, 4, 4)
        col.setSpacing(4)
        wide = 32
        for text, name, do in (
                ("+", tr("save.map.zoom_in"),
                 lambda: self.canvas.zoom_by(1.4)),
                ("\u2212", tr("save.map.zoom_out"),
                 lambda: self.canvas.zoom_by(1 / 1.4)),
                (tr("save.map.zoom_fit"), tr("save.map.zoom_fit_about"),
                 self.canvas.fit)):
            b = self._button(text, "zoom", 13 if len(text) > 1 else 18, 30)
            b.setAccessibleName(name)
            b.setToolTip(name)
            b.clicked.connect(lambda _c=False, do=do: do())
            col.addWidget(b)
            wide = max(wide, b.fontMetrics().horizontalAdvance(text) + 12)
        for b in self._zoom.findChildren(QPushButton):
            b.setFixedWidth(wide)

    def _build_card(self) -> None:
        """What is picked on the map."""
        self._card = _Float(self.canvas)
        col = QVBoxLayout(self._card)
        col.setContentsMargins(12, 8, 10, 11)
        col.setSpacing(4)
        top = QHBoxLayout()
        top.setSpacing(6)
        self._card_name = self._label("", 17)
        top.addWidget(self._card_name, 1)
        close = self._button("\u00d7", "flat", 18, 26)
        close.setAccessibleName(tr("save.map.card_close"))
        close.clicked.connect(self._put_away)
        top.addWidget(close, 0, Qt.AlignmentFlag.AlignTop)
        col.addLayout(top)
        self._card_where = self._label("", 13, "dim")
        col.addWidget(self._card_where)
        self._card_text = self._label("", 13)
        col.addWidget(self._card_text)
        self._one = self._button("", "main", 15, 32)
        self._one.clicked.connect(self._on_one)
        col.addWidget(self._one)
        self._card.hide()

    def _put_away(self) -> None:
        self.canvas.setFocus()
        self.canvas.pick(None)

    def _build_panel(self) -> QWidget:
        self._panel = panel = QFrame()
        panel.setObjectName("mapPanel")
        col = QVBoxLayout(panel)
        col.setContentsMargins(14, 10, 6, 0)
        inner = QWidget()
        inner.setObjectName("mapPanelInner")
        self._rows_col = rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 0, 12, 14)
        rows.setSpacing(3)
        rows.addWidget(self._label(tr("save.map.intro"), 13, "dim"))
        rows.addSpacing(4)
        self._good = self._button("", "main", 15, 34)
        self._good.clicked.connect(self._recommend)
        self._good.setSizePolicy(QSizePolicy.Policy.Ignored,
                                 QSizePolicy.Policy.Fixed)
        rows.addWidget(self._good)
        self._note = QFrame()
        self._note.setObjectName("mapNote")
        inside = QVBoxLayout(self._note)
        inside.setContentsMargins(10, 7, 10, 8)
        inside.setSpacing(2)
        self._note_title = self._label("", 14, "gold")
        self._note_text = self._label("", 13)
        inside.addWidget(self._note_title)
        inside.addWidget(self._note_text)
        rows.addSpacing(5)
        rows.addWidget(self._note)
        self._rows: dict[str, _Row] = {}
        self._section(tr("save.map.section_fog"))
        self._option(M.FOG)
        self._section(tr("save.map.section_travel"),
                      tr("save.map.section_travel_about"))
        for k in T.TRAVEL:
            self._option(M.TRAVEL + k.id)
            if k.id == "sky":
                rows.addWidget(self._build_abyss())
        self._section(tr("save.map.section_points"),
                      tr("save.map.section_points_about"))
        for k in T.KINDS:
            self._option(M.POINTS + k.id)
        self._option(M.UNMARK)
        self._section(tr("save.map.section_shops"))
        self._option(M.SHOPS)
        self._section(tr("save.map.section_names"))
        self._option(M.LORE)
        self._section(tr("save.map.section_areas"))
        self._option(M.AREAS)
        rows.addSpacing(8)
        rows.addWidget(self._label(tr("save.map.minimap_note"), 12, "dim"))
        self._section(tr("save.map.section_left"))
        self._left_out = self._label("", 13, "dim")
        rows.addWidget(self._left_out)
        rows.addStretch(1)
        self._scroll = scrolling(tr("save.map.panel"), inner)
        col.addWidget(self._scroll, 1)
        return panel

    def _build_abyss(self) -> QWidget:
        """What to do for the challenges after nexuses were opened."""
        #: the folder of the save whose nexuses were opened here and saved
        self._caught: object = None
        self._abyss = box = QFrame()
        box.setObjectName("mapNote")
        col = QVBoxLayout(box)
        col.setContentsMargins(10, 7, 10, 9)
        col.setSpacing(5)
        self._abyss_text = self._label("", 13)
        col.addWidget(self._abyss_text)
        go = self._button(tr("save.map.abyss_catch_up"), "main", 14, 32)
        go.clicked.connect(lambda: self.elsewhere.emit(N.CATCH_UP))
        col.addWidget(go)
        return box

    @staticmethod
    def _in_abyss(edits: M.MapEdits) -> bool:
        """Whether a nexus that a challenge of The Abyss may wait for is
        opened: those are all on the sky islands."""
        opened = edits.opened()
        return any(p.point.know in opened
                   for p in edits.places(f"{M.TRAVEL}sky"))

    def saved(self, doc: OpenSave) -> None:
        """The changes to this save were written."""
        if doc.map is not None and self._in_abyss(doc.map):
            self._caught = doc.slot.folder

    def _show_abyss(self) -> None:
        journal, new = self._doc.journal, self._in_abyss(self._edits)
        on = journal is not None and journal.is_on(N.CATCH_UP)
        # the Journal knows, once it was read
        waits = bool(journal.catch_up_steps()) if journal is not None \
            else new or self._caught == self._doc.slot.folder
        self._abyss.setVisible(waits)
        self._abyss_text.setText(tr(
            "save.map.abyss_catches_up" if on else
            ("save.map.abyss_waits_before_save" if new
             else "save.map.abyss_waits") if journal is not None else
            "save.map.abyss_may_wait_before_save" if new
            else "save.map.abyss_may_wait"))

    def _section(self, title: str, about: str = "") -> None:
        self._rows_col.addSpacing(12)
        self._rows_col.addWidget(self._label(title, 17, "gold"))
        if about:
            self._rows_col.addWidget(self._label(about, 12, "dim"))

    def _option(self, card: str) -> None:
        w = QWidget()
        col = QVBoxLayout(w)
        col.setContentsMargins(0, 5, 0, 3)
        col.setSpacing(1)
        check = _Check(15)
        check.clicked.connect(lambda on, c=card: self._set(c, on))
        col.addWidget(check)
        words = QVBoxLayout()
        words.setContentsMargins(26, 0, 0, 0)
        words.setSpacing(1)
        r = _Row(check, self._label("", 12, "gold"), self._label("", 13),
                 self._label("", 12, "dim"), self._label("", 12, "dim"))
        for lb in (r.tag, r.count, r.about, r.held):
            words.addWidget(lb)
        col.addLayout(words)
        self._rows[card] = r
        self._rows_col.addWidget(w)

    # -- sizes ----------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._panel.setFixedWidth(max(270, min(430, self.width() * 27 // 100)))
        self._panel.parentWidget().layout().activate()
        self._panel.layout().activate()
        self._fit()
        if self._folded is None:
            self._fold_legend(self.width() - self._panel.width() < 900
                              or self.height() < 470, False)
        self._place_floats()

    def _fit(self) -> None:
        """Labels that wrap say how high they are only for a width."""
        self._scroll.widget().setMinimumHeight(
            self._rows_col.totalHeightForWidth(self._scroll.viewport().width()))

    def _place_floats(self) -> None:
        c = self.canvas.rect()
        if self._legend_body.isHidden():
            self._legend.setGeometry(QRect(
                10, 10, self._fold.sizeHint().width() + 14, 40))
        else:
            w = max(190, min(300, c.width() - 80))
            inner = self._legend_body.widget()
            high = inner.layout().totalHeightForWidth(w - 26)
            inner.setMinimumHeight(high)
            self._legend.setGeometry(10, 10, w, max(60, min(
                c.height() - 20, high + 44)))
        z = self._zoom.sizeHint()
        self._zoom.setGeometry(c.right() - z.width() - 10,
                               c.bottom() - z.height() - 10, z.width(),
                               z.height())
        if not self._card.isHidden():
            self._place_card(c, z)
        # a folded legend is only a button
        left = 0 if self._legend_body.isHidden() \
            else self._legend.geometry().right() + 8
        bottom = c.height() if self._card.isHidden() \
            else self._card.y() - 6
        self.canvas.lie_on(
            [QRectF(w.geometry()) for w in (self._legend, self._zoom,
                                            self._card) if not w.isHidden()],
            QRectF(left, 0, c.width() - left, bottom))

    def _place_card(self, c: QRect, z: QSize) -> None:
        w = max(200, min(330, c.width() - z.width() - 40))
        h = self._card.layout().totalHeightForWidth(w)
        widest = c.width() - z.width() - 40
        while h > c.height() - 20 and w < widest:   # all of a long reason
            w = min(widest, w + 40)
            h = self._card.layout().totalHeightForWidth(w)
        legend = self._legend.geometry()
        # beside the open legend when there is room
        free = legend.bottom() < c.bottom() - h - 16 \
            or c.width() < legend.right() + w + z.width() + 30
        self._card.setGeometry(10 if free else legend.right() + 10,
                               c.bottom() - h - 10, w, h)
        self._card.raise_()

    # -- loading --------------------------------------------------------

    @property
    def loading(self) -> Task | None:
        """The worker, while it reads."""
        return self._tasks[0] if self._tasks else None

    def show_map(self, doc: OpenSave | None, catalog: Catalog | None) -> None:
        """A save's map, or that there is none to show."""
        if doc is not self._doc:
            self._edits = None
            self.canvas.selected = self.canvas.hover = None
            self._card.hide()
        self._doc, self._catalog = doc, catalog
        if catalog is None or doc is None:
            self._wait(tr("save.map.no_game"), False)
            return
        if self._edits is not None and self._art_of is catalog:
            self._show_all()
            return
        art = self._art if self._art_of is catalog else None
        self._wait(tr("save.map.reading_save") if art is not None else
                   tr("save.map.reading_game")
                   + (tr(WAITS) if self.waits else ""), True)
        if self._tasks or self._closed:
            return

        def work(task: Task) -> tuple:
            edits = doc.open_map(task.cancelled)
            if edits is None:
                return doc, catalog, None, None, None
            return doc, catalog, edits, veils(edits), \
                art or load_art(catalog, edits.book, task.cancelled)
        task = Task(work, self)
        self._tasks.append(task)
        task.finished.connect(self._loaded)
        task.start()

    def forget(self) -> None:
        """Another save is opened."""
        self._doc = self._edits = None
        self._goal = ""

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
        if task.cancelled():            # CDUMM stays open after all
            self.show_map(self._doc, self._catalog)
            return
        self._wait_bar.stop()
        doc, catalog, edits = self._doc, self._catalog, None
        if task.error is not None:
            # not its text, which can hold a path
            logger.warning("save map: not shown: %s",
                           type(task.error).__name__)
        else:
            doc, catalog, edits, over, art = task.result
            if edits is not None and catalog is self._catalog:
                self._use_art(art, catalog)
        task.deleteLater()
        if doc is not self._doc or catalog is not self._catalog:
            self.show_map(self._doc, self._catalog)     # another one by now
            return
        if edits is None:
            self._wait(tr("save.map.unread"), False)
            return
        self._edits, self._veils = edits, over
        self._show_all()

    def _use_art(self, art: MapArt, catalog: Catalog) -> None:
        """Dress everything in the game's art and font."""
        if art is self._art:
            return
        self._art, self._art_of = art, catalog
        if art.font:
            number = QFontDatabase.addApplicationFontFromData(art.font)
            families = QFontDatabase.applicationFontFamilies(number) \
                if number >= 0 else []
            self._family = families[0] if families else ""
        art.font = None
        self.canvas.use(art, self._family)
        for b in self.findChildren(QPushButton):
            if b.property("part") != "zoom":    # signs, not words
                b.setFont(game_font(self._family, b.property("px") or 15))
        for lb, px in self._labels:
            lb.setFont(game_font(self._family, px))
        for c in self.findChildren(_Check):
            c.family = self._family
            c.updateGeometry()
        if not art.painted:
            self.said.emit(tr("save.map.no_painted_map"))

    def stop(self, timeout_ms: int = 60000) -> bool:
        """End the thread; the view is going away."""
        self._closed = True
        return _end(self._tasks, timeout_ms)

    # -- showing --------------------------------------------------------

    def _show_all(self) -> None:
        book = self._edits.book
        self.canvas.region = book.region_at
        first: dict[str, int] = {}
        for p in book.points:
            first.setdefault(M.TRAVEL + p.travel if p.travel
                             else M.POINTS + p.kind, p.type)
        self._sample = first.get(f"{M.POINTS}chests", 0)
        for card, c in self._filters.items():
            im = _sheet(26, 26, 2)
            q = QPainter(im)
            q.setRenderHints(_SMOOTH)
            q.translate(13, 13)
            paint_pin(q, self._art, card, first.get(card, 0), M.ADD, 20)
            q.end()
            c.picture = im
        spots = [p.pixel for p in book.points if not p.dlc] \
            or [(WORLD.center().x(), WORLD.center().y())]
        xs, ys = [x for x, _y in spots], [y for _x, y in spots]
        home = QRectF(QPointF(min(xs), min(ys)), QPointF(max(xs), max(ys))
                      ).adjusted(-60, -60, 60, 60)
        self._pages.setCurrentIndex(1)
        if home != self.canvas.home:
            self.canvas.home = home
            self.canvas.fit()
        self._left_out.setText("\n".join(filter(None, (
            tr("save.map.left_out_title") if book.left_out else "",
            *(tr("save.map.left_out_line", n=f"{n:,}", what=text)
              for n, text in book.left_out),
            tr("save.map.left_out_sea_chests"),
            tr("save.map.left_out_hidden"),
            tr("save.map.left_out_quests")))))
        self.refresh()
        goal, self._goal = self._goal, ""
        if goal:
            self.go_to(goal)

    def _state(self, card: str, p: M.Place) -> str:
        """The state of a place, or that it is chosen or taken out."""
        if card == M.HINTS and self._is_gone(p):
            return GONE
        want = p.point.know in self._opened if card.startswith(M.TRAVEL) \
            else card in self._chosen
        return WANT if want and p.state == M.ADD else p.state

    def _is_gone(self, p: M.Place) -> bool:
        return (p.point.type, p.point.uuid) in self._gone

    def refresh(self) -> None:
        """Bring everything in step with the changes."""
        e = self._edits
        if e is None:
            return
        self._chosen, self._opened = set(e.chosen()), e.opened()
        self._gone = e.removed()
        self._gone_row.setVisible(M.UNMARK in self._chosen)
        choices = {c.id: c for c in e.choices()}
        for card, r in self._rows.items():
            self._show_choice(r, choices[card])
        good = [c for c in choices.values() if c.good and not c.why]
        self._good.setEnabled(any(not c.on for c in good))
        self._good.setText(tr(
            "save.map.good_none" if not good else
            "save.map.good_tick" if self._good.isEnabled() else
            "save.map.good_ticked"))
        shut = not e.dlc.open
        self._note.setVisible(shut)
        self._note_title.setText(tr("save.map.dlc_locked", dlc=e.dlc.name))
        self._note_text.setText(e.dlc.why)
        self._shut_row.setVisible(shut and self._veils[0].shut is not None)
        self._show_abyss()
        fog = M.FOG in self._chosen
        self._gain_row.setVisible(fog)
        self.canvas.show_veil(self._veils[fog])
        self._show_pins()
        self._show_picked(self.canvas.selected)
        self._fit()
        self._place_floats()

    def _show_pins(self) -> None:
        layers = []
        for card in reversed(COLOURS):      # fast travel points on top
            places = [p for p in self._edits.places(card)
                      if p.state != M.NEAR]
            c = self._filters[card]
            c.setText(tr("save.map.filter_locked", kind=title_of(card))
                      if not places and card == f"{M.TRAVEL}sea"
                      and self._edits.dlc.why
                      else tr("save.map.filter", kind=title_of(card),
                              n=f"{len(places):,}"))
            c.setChecked(card in self._shown)
            c.setEnabled(bool(places))
            c.updateGeometry()
            if card in self._shown:
                layers.append((card, [(p, self._state(card, p))
                                      for p in places]))
        self.canvas.show_layers(layers)

    def _show_choice(self, r: _Row, c: M.Choice) -> None:
        e, fog, shut = self._edits, c.id == M.FOG, self._edits.dlc.why
        # only for a save that has such marks
        r.check.parentWidget().setVisible(
            c.id != M.UNMARK or bool(e.places(c.id)))
        r.check.setText(c.title)
        r.check.setChecked(c.on)
        can = c.on or not c.why             # to take it back, always
        if not can and r.check.hasFocus():
            self.canvas.setFocus()
        r.check.setEnabled(can)
        r.check.setAccessibleDescription(c.why or c.about)
        r.check.updateGeometry()
        r.tag.setText(tr("save.map.recommended") if c.good and not c.why
                      else "")
        r.tag.setVisible(bool(r.tag.text()))
        kind = ""
        if fog:
            text = c.why or tr("save.map.fog_some")
            kind = "good" if c.done else "bad" if c.why else ""
        elif c.adds:
            text = trn("save.map.opens" if c.id.startswith(M.TRAVEL)
                       else "save.map.removes" if c.id == M.UNMARK
                       else "save.map.adds", c.adds)
            if c.have:
                text += f" {_are_there(c.have)}"
        elif c.why == shut and shut:
            text, kind = tr("save.map.locked", dlc=e.dlc.name), "bad"
        elif c.have:
            text, kind = _are_there(c.have) + " " + tr(
                "save.map.rest_held" if c.held else
                "save.map.nothing_left"), "good"
        else:
            text, kind = c.why, "" if c.on else "bad"
        r.count.setText(text)
        if r.count.property("part") != kind:
            r.count.setProperty("part", kind)
            r.count.style().unpolish(r.count)
            r.count.style().polish(r.count)
        r.about.setText(c.about)
        # A quest's name is only said for the point that is picked: it can
        # tell of the story.
        left: dict[str, int] = {}
        for n, why in c.held:
            short = tr("save.map.why_unfinished_quest") \
                if e.for_quest(why) else why
            left[short] = left.get(short, 0) + n
        lines = []
        for why, n in left.items():
            if why != shut:
                lines.append(trn("save.map.held", n, why=why))
            elif fog and self._veils[0].cover is None:
                continue                    # it has been seen by now
            elif fog:
                lines.append(tr("save.map.fog_dlc_stays", dlc=e.dlc.name))
            elif c.why != shut:
                lines.append(trn("save.map.held_dlc", n, dlc=e.dlc.name))
        if c.note:
            lines.append(c.note)
        r.held.setText("\n".join(lines))
        r.held.setVisible(bool(lines))

    # -- what is picked -------------------------------------------------

    def _name_of(self, pin: Pin) -> str:
        name = self._edits.book.looks.get(pin.place.point.type, ("", ""))[0]
        return name or title_of(pin.card)

    def _pin_text(self, pin: Pin) -> str:
        """The name, how many, and what is with it."""
        if self._edits is None:
            return ""
        name = self._name_of(pin)
        if pin.many > 1:
            name = trn("save.map.pin_and_more", pin.many - 1, name=name)
        states = _OPEN if pin.card.startswith(M.TRAVEL) else _STATES
        return f"{name}\n{tr(states[pin.state])}"

    def _show_picked(self, pin: Pin | None) -> None:
        self._card.setVisible(pin is not None)
        if pin is None:
            return
        p, e, title = pin.place, self._edits, title_of(pin.card)
        self._card_name.setText(self._name_of(pin))
        where = e.book.region_at(*p.point.pixel)
        if p.point.travel == "sky":
            where = tr("save.map.on_sky_island_in", region=where) if where \
                else tr("save.map.on_sky_island")
        self._card_where.setText(where)
        self._card_where.setVisible(bool(where))
        travel, does = pin.card.startswith(M.TRAVEL), ""
        if pin.state == M.HAVE:
            text = tr("save.map.open_already" if travel
                      else "save.map.card_have")
        elif pin.state == GONE:
            text = tr("save.map.card_gone")
        elif pin.state == M.HELD:
            text = p.why if p.why == e.dlc.why else \
                tr("save.map.card_held", why=p.why) if not travel else \
                tr("save.map.card_nexus_held_quest" if e.for_quest(p.why)
                   else "save.map.card_nexus_held", why=p.why)
        elif not travel:
            text = tr("save.map.card_want") if pin.state == WANT else \
                tr("save.map.card_add", kind=title)
        elif pin.card in self._chosen:
            text = tr("save.map.card_opens_with_all", kind=title)
        elif pin.state == WANT:
            text = tr("save.map.card_opens")
            does = tr("save.map.card_close_it")
        else:
            text = tr("save.map.card_open_it" if p.point.travel == "ground"
                      else "save.map.card_open_it_early")
            does = tr("save.map.card_open_this")
        if travel and self._is_gone(p):
            text += " " + tr("save.map.card_mark_goes")
        if pin.many > 1:
            text += " " + trn("save.map.card_more", pin.many - 1)
        self._card_text.setText(text)
        if not does and self._one.hasFocus():
            self.canvas.setFocus()
        self._one.setText(does)
        self._one.setVisible(bool(does))
        self._place_floats()

    def go_to(self, card: str) -> None:
        """Show what a change is on."""
        if self._edits is None or self._art is None:
            self._goal = card
            return
        if card.startswith(M.ONE):
            know = int(card.removeprefix(M.ONE))
            for c in (x for x in COLOURS if x.startswith(M.TRAVEL)):
                for p in self._edits.places(c):
                    if p.point.know == know:
                        self._filter(c, True)
                        self.canvas.pick(Pin(c, p, self._state(c, p),
                                             *p.point.pixel))
                        self.canvas.setFocus()
                        return
        r = self._rows.get(card)
        if r is not None:
            if (shows := _ABOUT.get(card, card)) in COLOURS:
                self._filter(shows, True)
            if r.check.isEnabled():
                r.check.setFocus()
            self._scroll.ensureWidgetVisible(r.check.parentWidget())

    # -- changing -------------------------------------------------------

    def _filter(self, card: str, on: bool) -> None:
        """Show a kind on the map, or not."""
        (self._shown.add if on else self._shown.discard)(card)
        pin = self.canvas.selected
        if not on and pin is not None and pin.card == card:
            self.canvas.pick(None)
        self._show_pins()

    def _do(self, what: Callable[[], object]) -> None:
        try:
            what()
        except BadValue as e:
            self.said.emit(str(e))
            self.refresh()
            return
        self.said.emit("")
        self.changed.emit()

    def _set(self, card: str, on: bool) -> None:
        if on and (shows := _ABOUT.get(card, card)) in COLOURS:
            self._shown.add(shows)          # to see what it does
        self._do(lambda: self._edits.set(card, on))

    def _recommend(self) -> None:
        self._shown |= {c.id for c in self._edits.choices()
                        if c.good and not c.why and c.id in COLOURS}
        self.canvas.setFocus()              # the button goes off
        self._do(self._edits.recommended)

    def _on_one(self) -> None:
        """Open the fast travel point that is picked, or leave it."""
        pin = self.canvas.selected
        if pin is not None and self._one.text():
            self._do(lambda: self._edits.set(
                f"{M.ONE}{pin.place.point.know}", pin.state != WANT))
            self.canvas.show_picked()       # the card may have grown
