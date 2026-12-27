"""The save editor's Journal: the quests, the challenges, the knowledge and
the notifications of a save, drawn like the game's own Journal with the
game's own art, and what CDUMM can do to them.

``cdumm.engine.save_journal`` holds the rules, ``journal_board`` draws the
cards of the challenges and the knowledge, ``quest_view`` shows the quests
and ``alert_view`` the notifications; :class:`JournalView` shows a save's
:class:`~cdumm.engine.save_journal.JournalEdits` and says ``changed`` after
an edit.

What the player hasn't found isn't named: not on a card, not for a screen
reader and not by the search. A switch shows it. What tells the story or what
a quest wants has a card then too, but only gets its name once it is unlocked.
"""
from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtGui import QFontDatabase, QFontMetrics, QImage
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import IndeterminateProgressBar, MessageBox

from cdumm.engine import journal_tables as J
from cdumm.engine import quest_edits as E
from cdumm.engine import save_items as I
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as M
from cdumm.engine import skill_tree as T
from cdumm.engine.game_pictures import GamePictures, game_language
from cdumm.engine.mod_maker_data import BadValue, Catalog, stoppable
from cdumm.engine.save_editor import OpenSave
from cdumm.gui import look
from cdumm.gui.page_texts import Wrapped
from cdumm.gui.pages.alert_view import AlertPage
from cdumm.gui.pages.journal_board import (
    CARD,
    CATEGORY,
    ENTRY,
    FIXED,
    GROUP,
    SUB,
    TILE,
    Board,
    Look,
    Photo,
    Section,
)
from cdumm.gui.pages.mod_maker_widgets import Task
from cdumm.gui.pages.quest_dialogs import (
    AllDialog,
    FinishDialog,
    ResetDialog,
    comma_list,
)
from cdumm.gui.pages.quest_view import QuestPage
from cdumm.gui.pages.skill_tree_view import (
    BLOCKED,
    DARK,
    DIM,
    GOLD,
    PICKED,
    TEXT,
    Art,
    _clear,
    _end,
    game_font,
    put_in_tab_order,
    scrolling,
)
from cdumm.gui.pages.world_map_view import GREEN, _Check
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["JournalView"]

MAIN, FACTION, CHALLENGES, KNOWLEDGE, ALERTS = (
    "main", "faction", "challenges", "knowledge", "alerts")
#: in the order of the game's own Journal, and the keys of their names
_TABS = {MAIN: "save.journalui.tab_main",
         FACTION: "save.journalui.tab_faction",
         CHALLENGES: "save.journalui.tab_challenges",
         KNOWLEDGE: "save.journalui.tab_knowledge",
         ALERTS: "save.journalui.tab_alerts"}
_QUESTS = (MAIN, FACTION)
#: from this width on the switch and the search are beside the tabs
_WIDE = 1130
#: at most this many cards at once; the rest comes with a button
_MOST = 240
#: from how many pictures on those of other pages are let go of
_PICTURES = 700

# These are the keys of the texts.
HIDDEN = "save.journalui.hidden"
_NEW = "save.journalui.untried"
#: the same for what one player has tried
_TRIED = "save.journalui.tried_sealed"
#: and for an Abyss Cresset
_CRESSET = "save.journalui.untried_cresset"
#: a challenge's state in words
_STATES = {N.ABSENT: "save.journalui.state_absent",
           N.LOCKED: "save.journalui.state_locked",
           N.RUNNING: "save.journalui.state_open",
           N.WAITING: "save.journalui.state_ready",
           N.COMING: "save.journalui.state_coming",
           N.DONE: "save.journalui.state_finished"}
#: what belongs to another part: the button that goes there
_MAP = "save.journalui.to_map"
_LINKS = {J.SKILL: "save.journalui.to_skills", J.NEXUS: _MAP}
#: what can be done to a challenge: the button, that to take it back, and
#: what it does
_DOES = {
    N.END: ("save.journalui.do_complete", "save.journalui.undo_complete", ""),
    N.READY: ("save.journalui.do_ready", "save.journalui.undo_ready",
              "save.journalui.about_ready"),
    N.OPEN: ("save.journalui.do_open", "save.journalui.undo_open",
             "save.journalui.about_open"),
}
#: how many challenges have no room for their rewards. By whether others can
#: be completed, only the first slots of the bag count, they can be made
#: ready instead, and one slot is all they lack
_NO_ROOM = {
    (False, False, False, True):
        "save.journalui.no_room_slot",
    (False, False, False, False):
        "save.journalui.no_room_slots",
    (False, False, True, True):
        "save.journalui.no_room_ready_slot",
    (False, False, True, False):
        "save.journalui.no_room_ready_slots",
    (False, True, False, True):
        "save.journalui.no_room_first_slot",
    (False, True, False, False):
        "save.journalui.no_room_first_slots",
    (False, True, True, True):
        "save.journalui.no_room_first_ready_slot",
    (False, True, True, False):
        "save.journalui.no_room_first_ready_slots",
    (True, False, False, True):
        "save.journalui.no_room_more_slot",
    (True, False, False, False):
        "save.journalui.no_room_more_slots",
    (True, False, True, True):
        "save.journalui.no_room_more_ready_slot",
    (True, False, True, False):
        "save.journalui.no_room_more_ready_slots",
    (True, True, False, True):
        "save.journalui.no_room_more_first_slot",
    (True, True, False, False):
        "save.journalui.no_room_more_first_slots",
    (True, True, True, True):
        "save.journalui.no_room_more_first_ready_slot",
    (True, True, True, False):
        "save.journalui.no_room_more_first_ready_slots",
}

_QSS = f"""
JournalView, #journalPanel, #journalPanelInner, #journalBoard
    {{ background: {DARK}; }}
#journalBox {{ background: #232428; border: 1px solid #4a4b50;
    border-radius: 3px; }}
JournalView QLabel {{ background: transparent; color: {TEXT}; }}
JournalView QLabel[part="dim"] {{ color: {DIM}; }}
JournalView QLabel[part="gold"] {{ color: {GOLD}; }}
JournalView QLabel[part="good"] {{ color: {GREEN}; }}
JournalView QLabel[part="bad"] {{ color: {BLOCKED}; }}
JournalView QLineEdit {{ background: #232428; color: {TEXT};
    border: 1px solid #5e5e5e; border-radius: 2px; padding: 0 8px;
    selection-background-color: #6b4c16; }}
JournalView QLineEdit:focus {{ border-color: {PICKED}; }}
JournalView QPushButton {{ background: #232428; color: {TEXT};
    border: 1px solid #5e5e5e; border-radius: 2px; padding: 0 12px; }}
JournalView QPushButton:hover {{ border-color: {GOLD}; color: {GOLD}; }}
JournalView QPushButton:focus {{ border: 1px solid {PICKED}; }}
JournalView QPushButton[part="main"] {{ background: #3a3226;
    border-color: #b48f58; color: {GOLD}; }}
JournalView QPushButton[part="main"]:hover {{ background: #4a3f2e; }}
JournalView QPushButton[part="main"]:focus {{
    border: 1px solid {PICKED}; }}
JournalView QPushButton:disabled, JournalView QPushButton[part="main"]:disabled
    {{ background: #18191c; color: #7d7a77; border-color: #3a3b40; }}
JournalView QPushButton[part="small"] {{ padding: 0; }}
JournalView QPushButton[part="chip"] {{ background: transparent;
    color: {DIM}; border-color: #4a4b50; border-radius: 14px; }}
JournalView QPushButton[part="chip"]:hover {{ color: {GOLD}; }}
JournalView QPushButton[part="chip"]:checked {{ background: #3a3226;
    color: {GOLD}; border-color: #b48f58; }}
JournalView QPushButton[part="chip"]:focus {{
    border: 1px solid {PICKED}; }}
JournalView QPushButton[part="tab"] {{ background: transparent;
    color: #8a8683; border: none; border-bottom: 2px solid transparent;
    border-radius: 0; padding: 0 18px; }}
JournalView QPushButton[part="tab"]:hover {{ color: {TEXT}; }}
JournalView QPushButton[part="tab"]:checked {{ color: {TEXT};
    border-bottom-color: {GOLD}; }}
JournalView QPushButton[part="tab"]:disabled {{ color: #55524f; }}
JournalView QPushButton[part="tab"]:focus {{ background: #26272b; }}
"""


@dataclass
class _Ready:
    """What a worker brings."""

    doc: OpenSave
    catalog: Catalog
    edits: N.JournalEdits | None = None
    pictures: dict[str, QImage] = field(default_factory=dict)
    font: bytes | None = None


def _images(got: dict[str, tuple[int, int, bytes]]) -> dict[str, QImage]:
    return {n.lower(): QImage(
        data, w, h, w * 4, QImage.Format.Format_RGBA8888).convertToFormat(
        QImage.Format.Format_ARGB32_Premultiplied)
        for n, (w, h, data) in got.items()}


class JournalView(QWidget):
    """The Journal of a save, and what can be done to it."""

    #: a change was made: whoever hears it calls :meth:`refresh`
    changed = Signal()
    #: why something can't be done, or "" once something could
    said = Signal(str)
    #: what comes next after something was done
    told = Signal(str)
    #: the switch: the list of changes may name more now, or less
    renamed = Signal()
    #: a card of another part of the save editor to show
    elsewhere = Signal(str)

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self.setStyleSheet(_QSS)
        self._doc: OpenSave | None = None
        self._edits: N.JournalEdits | None = None
        self._catalog: Catalog | None = None
        self._read: GamePictures | None = None
        self._art = Art()
        self._art_of: Catalog | None = None
        self._asked: set[str] = set()       # pictures, there or not
        self._tasks: list[Task] = []
        #: the one that reads the names for the notifications, or none
        self._namer: list[Task] = []
        #: those that work something out for a dialog
        self._helpers: list[Task] = []
        self._named: OpenSave | None = None     # whose names were read
        self._held = False                  # no names are read for now
        self._closed = False
        #: another part of the save editor reads the game's files first
        self.waits = False
        self._family = ""
        self._labels: list[tuple[QLabel, int]] = []
        self._goal = ""                     # to be shown once it is loaded
        self._tab = MAIN
        #: the card or the groups that are open, and what is picked
        self._card = 0
        self._path: list[int] = []
        self._picked: tuple[str, int] | None = None
        self._all = False
        self._most = _MOST
        self._build()
        self.destroyed.connect(
            lambda *_a, of=(self._tasks, self._namer, self._helpers): [
                _end(t) for t in of])

    # -- building -------------------------------------------------------

    def _build(self) -> None:
        # with all its tools in one row it would keep a wide window wide
        self.setMinimumWidth(600)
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
        self._wait_bar.setAccessibleName(tr("save.journalui.loading"))
        inside.addWidget(self._wait_bar, 0, Qt.AlignmentFlag.AlignCenter)
        inside.addStretch(1)
        self._pages.addWidget(wait)
        main = QWidget()
        self._pages.addWidget(main)
        col = QVBoxLayout(main)
        col.setContentsMargins(0, 4, 0, 0)
        col.setSpacing(6)
        col.addLayout(self._build_top())
        self._second = QHBoxLayout()
        self._second.setContentsMargins(12, 0, 16, 0)
        col.addLayout(self._second)
        col.addWidget(self._build_locked())
        self._parts = QStackedWidget()
        cards = QWidget()
        middle = QHBoxLayout(cards)
        middle.setContentsMargins(0, 0, 0, 0)
        middle.setSpacing(0)
        middle.addLayout(self._build_left(), 1)
        middle.addWidget(self._build_panel())
        make = self._label, self._button, scrolling
        self.quests, self.alerts = QuestPage(*make), AlertPage(*make)
        self.quests.track.connect(self._on_track)
        self.quests.complete.connect(self._on_complete)
        self.quests.restart.connect(self._on_restart)
        self.quests.complete_all.connect(self._on_complete_all)
        self.quests.take_back.connect(self._on_take_back)
        self.quests.turned.connect(self._on_turned)
        self.quests.moved.connect(self._need)
        for w in (cards, self.quests, self.alerts):
            self._parts.addWidget(w)
        col.addWidget(self._parts, 1)

    def _build_top(self) -> QHBoxLayout:
        """The tabs, the switch and the search."""
        self._top = top = QHBoxLayout()
        top.setContentsMargins(4, 0, 16, 0)
        top.setSpacing(6)
        group = QButtonGroup(self)
        self._tabs: dict[str, QPushButton] = {}
        for tab, name in _TABS.items():
            b = self._button(tr(name), "tab", 18, 40)
            b.setCheckable(True)
            b.clicked.connect(lambda _on=False, t=tab: self.show_tab(t))
            group.addButton(b)
            self._tabs[tab] = b
            top.addWidget(b)
        self._tools = QWidget()
        tools = QHBoxLayout(self._tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(16)
        tools.addStretch(1)
        self._switch = _Check(14)
        self._switch.setText(tr("save.journalui.show_hidden"))
        self._switch.setSizePolicy(QSizePolicy.Policy.Preferred,
                                   QSizePolicy.Policy.Preferred)
        self._switch.toggled.connect(self._on_all)
        tools.addWidget(self._switch, 0, Qt.AlignmentFlag.AlignVCenter)
        self._search = QLineEdit()
        self._search.setPlaceholderText(tr("save.journalui.search"))
        self._search.setAccessibleName(tr("save.journalui.search"))
        self._search.setClearButtonEnabled(True)
        self._search.setFixedHeight(30)
        self._fit_search()
        self._search.setMaximumWidth(240)
        self._search.textChanged.connect(self._on_search)
        self._search.returnPressed.connect(self._on_enter)
        tools.addWidget(self._search, 1)
        top.addWidget(self._tools, 1)
        return top

    def _build_locked(self) -> QWidget:
        """What says that the DLC's part isn't here."""
        self._locked = QWidget()
        out = QHBoxLayout(self._locked)
        out.setContentsMargins(12, 0, 16, 0)
        box = QFrame()
        box.setObjectName("journalBox")
        out.addWidget(box)
        row = QHBoxLayout(box)
        row.setContentsMargins(12, 6, 12, 7)
        row.setSpacing(14)
        self._locked_title = self._label("", 14, "gold")
        self._locked_title.setWordWrap(False)
        self._locked_text = self._label("", 13)
        row.addWidget(self._locked_title, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self._locked_text, 1)
        return self._locked

    def _build_left(self) -> QVBoxLayout:
        """Where one is, what can be done to all of it, and the cards."""
        left = QVBoxLayout()
        left.setContentsMargins(12, 0, 8, 0)
        left.setSpacing(6)
        self._crumb = QWidget()
        crumb = QHBoxLayout(self._crumb)
        crumb.setContentsMargins(0, 0, 12, 0)
        crumb.setSpacing(12)
        self._back = self._button(tr("save.journalui.back"), "", 14, 30)
        self._back.clicked.connect(self.go_back)
        crumb.addWidget(self._back)
        self._where = self._label("", 19, "gold")
        crumb.addWidget(self._where, 1)
        self._much = self._label("", 15, "dim")
        self._much.setWordWrap(False)
        crumb.addWidget(self._much)
        left.addWidget(self._crumb)
        self._about = self._label("", 13, "dim")
        self._box, self._box_title, self._box_text, self._box_do = \
            self._build_box(self._on_box)
        self._box_is = ""
        #: the same for completing challenges, of all cards or of one
        self._all_box, self._all_title, self._all_text, self._all_do = \
            self._build_box(self._on_sealed)
        self.board = Board()
        self.board.chosen.connect(self._on_card)
        self.board.act.connect(self._on_act)
        self.board.at.connect(
            lambda w: self._scroll.ensureWidgetVisible(w, 0, 20))
        inner = QWidget()
        inner.setObjectName("journalBoard")
        rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 0, 8, 12)
        # they scroll with the cards, or a low window has no room for these.
        # What can be done to all comes first, so that nobody misses it
        rows.addWidget(self._all_box)
        rows.addWidget(self._box)
        rows.addWidget(self._about)
        rows.addWidget(self.board)
        self._rest = self._label("", 13, "dim")
        rows.addWidget(self._rest)
        self._more = self._button(tr("save.journalui.show_more"), "", 14,
                                  32)
        self._more.clicked.connect(self._on_more)
        rows.addWidget(self._more, 0, Qt.AlignmentFlag.AlignLeft)
        rows.addStretch(1)
        self._scroll = scrolling(tr("save.journalui.journal"), inner)
        left.addWidget(self._scroll, 1)
        return left

    def _build_box(self, do: Callable[[], None]
                   ) -> tuple[QFrame, QLabel, QLabel, QPushButton]:
        """A box above the cards: what can be done to many of them."""
        box = QFrame()
        box.setObjectName("journalBox")
        inside = QHBoxLayout(box)
        inside.setContentsMargins(12, 8, 12, 9)
        inside.setSpacing(14)
        words = QVBoxLayout()
        words.setSpacing(2)
        title, text = self._label("", 15, "gold"), self._label("", 13)
        words.addWidget(title)
        words.addWidget(text)
        inside.addLayout(words, 1)
        button = self._button("", "main", 14, 34)
        button.clicked.connect(lambda: do())
        inside.addWidget(button)
        return box, title, text, button

    def _build_panel(self) -> QWidget:
        """What is picked, and what can be done to it."""
        self._panel = panel = QFrame()
        panel.setObjectName("journalPanel")
        col = QVBoxLayout(panel)
        col.setContentsMargins(10, 0, 6, 0)
        inner = QWidget()
        inner.setObjectName("journalPanelInner")
        self._panel_col = rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 0, 12, 14)
        rows.setSpacing(5)
        self._photo = Photo()
        rows.addWidget(self._photo)
        self._title = self._label("", 20)
        self._under = self._label("", 13, "dim")
        self._state = self._label("", 14, "gold")
        self._text = self._label("", 14)
        self._why = self._label("", 13)
        for w in (self._title, self._under, self._state):
            rows.addWidget(w)
        #: what a button does, "" to go to another part -> it and its text
        self._do: dict[str, tuple[QPushButton, QLabel]] = {}
        for card in (N.END, N.READY, N.OPEN, N.KNOW, ""):
            b = self._button("", "main" if card else "", 15, 34)
            b.clicked.connect(lambda _on=False, c=card: self._on_do(c))
            about = self._label("", 13, "dim")
            rows.addSpacing(2)
            rows.addWidget(b)
            rows.addWidget(about)
            b.hide()
            about.hide()
            self._do[card] = b, about
            if card == N.END:               # before the text, to be seen
                rows.addWidget(self._why)
                rows.addWidget(self._text)
        self._untried = self._label(tr(_NEW), 12, "dim")
        rows.addWidget(self._untried)
        self._steps_title = self._label(tr("save.journalui.steps"), 16,
                                        "gold")
        rows.addSpacing(4)
        rows.addWidget(self._steps_title)
        self._steps = QVBoxLayout()
        self._steps.setSpacing(3)
        rows.addLayout(self._steps)
        self._pays_title = self._label(tr("save.journalui.reward"), 16,
                                       "gold")
        self._pays = self._label("", 14)
        rows.addSpacing(4)
        rows.addWidget(self._pays_title)
        rows.addWidget(self._pays)
        rows.addStretch(1)
        self._panel_scroll = scrolling(tr("save.journalui.picked"), inner)
        col.addWidget(self._panel_scroll, 1)
        return panel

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

    # -- sizes ----------------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        row = self._top if self.width() >= _WIDE else self._second
        if row.indexOf(self._tools) < 0:
            other = self._second if row is self._top else self._top
            other.removeWidget(self._tools)
            row.addWidget(self._tools, 1)
            # the tabs stay at the left
            self._top.setAlignment(Qt.AlignmentFlag.AlignLeft)
        if look.on():                       # its letters are wider
            self._fit_tabs()
        self._panel.setFixedWidth(max(250, min(400, self.width() * 27 // 100)))
        self._panel.parentWidget().layout().activate()
        self._panel.layout().activate()
        self._fit()

    def _fit_tabs(self) -> None:
        """Less room around the tabs' names where all of them don't fit."""
        names = {b: b.fontMetrics().horizontalAdvance(b.text())
                 for b in self._tabs.values()}
        gaps = self._top.spacing() * (len(names) - 1)
        m = self._top.contentsMargins()
        room = (self.width() - m.left() - m.right() - gaps
                - sum(names.values()) - 2 * len(names)) // (2 * len(names))
        side = max(2, min(18, room))
        for b, wide in names.items():
            # they never hold the window open
            b.setMinimumWidth(wide + 2 * side + 2 if room >= 2 else 0)
            sheet = f"padding: 0 {side}px;" if side < 18 else ""
            if b.styleSheet() != sheet:
                b.setStyleSheet(sheet)

    def _fit(self) -> None:
        """Labels that wrap say how high they are only for a width."""
        self._panel_scroll.widget().setMinimumHeight(
            self._panel_col.totalHeightForWidth(
                self._panel_scroll.viewport().width()))

    # -- loading --------------------------------------------------------

    @property
    def loading(self) -> Task | None:
        """The worker, while it reads."""
        return next(iter((*self._tasks, *self._namer)), None)

    def show_journal(self, doc: OpenSave | None, catalog: Catalog | None
                     ) -> None:
        """A save's Journal, or that there is none to show."""
        if doc is not self._doc:
            self._edits = None
        self._doc, self._catalog = doc, catalog
        if catalog is None or doc is None:
            self._wait(tr("save.journalui.no_game"), False)
            return
        if self._edits is not None and self._art_of is catalog:
            self._show_all()
            return
        dressed = self._art_of is catalog
        self._wait(tr("save.journalui.reading") if dressed else
                   "\n\n".join((
                       tr("save.journalui.reading_first"),
                       *([tr("save.journalui.waits")] * self.waits))), True)
        if self._tasks or self._closed:
            return

        def work(task: Task) -> _Ready:
            out = _Ready(doc, catalog, doc.open_journal(task.cancelled))
            if out.edits is not None and not dressed:
                self._read = None
                try:
                    with stoppable(task.cancelled):
                        self._read = GamePictures(catalog)
                        out.pictures = _images(self._read.all(FIXED))
                        out.font = self._read.font(game_language(catalog))
                except Exception as e:  # noqa: BLE001 - plain cards do too
                    logger.info("save journal: no pictures: %s",
                                type(e).__name__)
            return out
        self._start(work, self._loaded)

    def forget(self) -> None:
        """Another save is opened: begin at the first page, with what the
        player hasn't found hidden again. Not for the same save after it was
        written: that one keeps its place."""
        self._doc = self._edits = self._named = None
        self._goal = ""
        self._switch.setChecked(False)
        self.quests.forget()
        self._start_page(MAIN)

    def _start(self, work: Callable[[Task], object],
               then: Callable[[], None]) -> None:
        task = Task(work, self)
        self._tasks.append(task)
        task.finished.connect(then)
        task.start()

    def _take(self) -> Task | None:
        """The worker that finished."""
        if not self._tasks or not self._tasks[0].isFinished():
            return None
        task = self._tasks.pop()
        if task.error is not None:
            # not its text, which can hold a path
            logger.warning("save journal: not shown: %s",
                           type(task.error).__name__)
        task.deleteLater()
        return None if self._closed else task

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
        task = self._take()
        if task is None:
            return
        if task.cancelled():            # CDUMM stays open after all
            self.show_journal(self._doc, self._catalog)
            return
        self._wait_bar.stop()
        got = task.result if task.error is None else None
        if got is not None and got.edits is not None \
                and got.catalog is self._catalog \
                and self._art_of is not got.catalog:
            self._use_art(got)
        if got is not None and (got.doc is not self._doc
                                or got.catalog is not self._catalog):
            self.show_journal(self._doc, self._catalog)     # another by now
            return
        e = got.edits if got is not None else None
        if e is None or e.categories is None and e.book.entries is None \
                and e.quests is None:
            self._wait(tr("save.journalui.unreadable"), False)
            return
        self._edits = e
        self._show_all()

    def _use_art(self, got: _Ready) -> None:
        """Dress everything in the game's art and font."""
        self._art, self._art_of = Art(got.pictures), got.catalog
        self._asked = set()
        if got.font:
            number = QFontDatabase.addApplicationFontFromData(got.font)
            families = QFontDatabase.applicationFontFamilies(number) \
                if number >= 0 else []
            self._family = families[0] if families else ""
        self.board.art = self._photo.art = self._art
        self.board.family = self.alerts.family = self._family
        self.quests.dress(self._art, self._family)
        for b in self.findChildren(QPushButton):
            b.setFont(game_font(self._family, b.property("px") or 15))
        for lb, px in self._labels:
            lb.setFont(game_font(self._family, px))
        self._search.setFont(game_font(self._family, 14))
        self._fit_search()
        self._switch.family = self._family
        self._switch.updateGeometry()

    def _fit_search(self) -> None:
        """Never narrower than what it says while it is empty."""
        hint = QFontMetrics(self._search.font()).horizontalAdvance(
            self._search.placeholderText())
        self._search.setMinimumWidth(max(130, min(240, hint + 24)))

    def _need(self) -> None:
        """Read the pictures of this page that aren't there yet."""
        names = {n.strip().lower() for n in (
            self.quests.pictures() if self._tab in _QUESTS else
            () if self._tab == ALERTS else
            (*self.board.pictures(), self._photo.name))} - {""}
        want = names - self._asked
        if not want or self._tasks or self._closed or self._read is None:
            return
        if len(self._asked) > _PICTURES:    # let go of other pages'
            keep = names | set(FIXED)
            for d in (self._art.pictures, self._art._made):
                for at in list(d):
                    if (at if isinstance(at, str) else at[0]) not in keep:
                        del d[at]
            self._asked &= names
        self._asked |= want
        read, order = self._read, sorted(want)

        def work(task: Task) -> dict[str, QImage]:
            out: dict[str, QImage] = {}
            for n in order:
                if task.cancelled():
                    break
                out |= _images(read.all((n,), 320))
            read.done()
            return out

        def then() -> None:
            task = self._take()
            if task is None:
                return
            if self._read is read:
                self._art.pictures |= task.result or {}
                self.board.renew()
                self.quests.renew()
                self._photo.update()
            if self._edits is None:
                self.show_journal(self._doc, self._catalog)
            else:
                self._need()
        self._start(work, then)

    def stop(self, timeout_ms: int = 60000) -> bool:
        """End the thread; the view is going away."""
        self._closed = True
        over = [_end(t, timeout_ms) for t in (
            self._tasks, self._namer, self._helpers)]
        return all(over)

    def _lacks_names(self) -> bool:
        """Whether who and where the notifications are about is still to be
        read."""
        doc = self._doc
        return not (self._closed or self._edits is None
                    or not self._edits.alerts or doc is self._named
                    or None not in (doc.people, doc.map))

    def _read_names(self) -> None:
        """Read them: the People and the Map parts do that."""
        doc = self._doc
        if self._tab != ALERTS or self._namer or self._held \
                or not self._lacks_names():
            return
        task = Task(lambda t: doc.open_names(t.cancelled), self)
        self._namer.append(task)
        task.finished.connect(lambda: self._names_read(doc))
        task.start()

    def hold_names(self) -> list[Task]:
        """Stop reading names, for something that can't wait that long.
        What still has to end."""
        self._held = True
        for t in self._namer:
            t.cancel()
        return list(self._namer)

    def go_on_with_names(self) -> None:
        self._held = False
        if self._tab == ALERTS and not self._closed and not self.isHidden():
            self.refresh()

    def _names_read(self, doc: OpenSave) -> None:
        if not self._namer or not self._namer[0].isFinished():
            return
        task = self._namer.pop()
        if task.error is not None:
            logger.warning("save journal: names not read: %s",
                           type(task.error).__name__)
        if not task.cancelled():
            # once is enough, also when a part couldn't be read
            self._named = doc
        task.deleteLater()
        if not self._closed and self._tab == ALERTS:
            self.refresh()

    # -- what is found --------------------------------------------------

    def _hidden(self, t: J.Tile) -> bool:
        """Whether a challenge isn't named: the player hasn't found it, nor
        chosen it by itself."""
        e = self._edits
        return not self._all and (
            e.was(t) if e.came_with_many(t) else e.tile_state(t)) in (
            N.ABSENT, N.LOCKED)

    def _seen(self, key: int) -> bool:
        """Whether an entry is named."""
        e = self._edits
        return e.in_game(key) and (e.is_known(key) or self._all)

    def _shown(self, key: int) -> bool:
        """Whether an entry has a card, be it one without a name."""
        return self._edits.in_game(key) if self._all else self._seen(key)

    def _group_shut(self, key: int) -> bool:
        """Whether nothing in a group is found."""
        return not self._all and not self._edits.learned_of(key)[0]

    def _group_name(self, key: int) -> str:
        g = self._edits.book.groups[key]
        return (g.unknown or tr(HIDDEN)) if self._group_shut(key) else g.name

    # -- going about ----------------------------------------------------

    def _show_all(self) -> None:
        e = self._edits
        there = {MAIN: e.quests is not None, FACTION: e.quests is not None,
                 CHALLENGES: e.categories is not None,
                 KNOWLEDGE: e.book.entries is not None, ALERTS: True}
        for tab, is_there in there.items():
            self._tabs[tab].setEnabled(is_there)
        if not there[self._tab]:
            self._start_page(next(t for t in _TABS if there[t]))
        self._pages.setCurrentIndex(1)
        self.refresh()
        goal, self._goal = self._goal, ""
        if goal:
            self.go_to(goal)

    def _start_page(self, tab: str) -> None:
        self._tab, self._card, self._path = tab, 0, []
        self._picked, self._most = None, _MOST
        self._search.blockSignals(True)
        self._search.clear()
        self._search.blockSignals(False)

    def show_tab(self, tab: str) -> None:
        self._start_page(tab)
        self.refresh()
        self._scroll.verticalScrollBar().setValue(0)

    def go_back(self) -> None:
        """One page up."""
        if self._search.text():
            self._search.clear()
            return
        if self._card:
            back, self._card = (CARD, self._card), 0
        elif self._path:
            key = self._path.pop()
            back = SUB if self._path else GROUP, key
        else:
            return
        self._picked, self._most = None, _MOST
        self.refresh()
        self._focus(self.board.find(*back))

    def _focus(self, card: QWidget | None) -> None:
        if card is not None:
            self._scroll.widget().layout().activate()
            card.setFocus()
            self._scroll.ensureWidgetVisible(card, 0, 20)

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape and not self._crumb.isHidden():
            self.go_back()
        else:
            super().keyPressEvent(event)

    def _on_all(self, on: bool) -> None:
        self._all = on
        if self._edits is not None:
            self.refresh()
            self.renamed.emit()

    def _on_search(self) -> None:
        self._picked, self._most = None, _MOST
        if self._edits is not None:
            self.refresh()

    def _on_enter(self) -> None:
        if self._tab in _QUESTS and self._edits is not None:
            self.quests.step(1)

    def _on_turned(self, story: bool) -> None:
        """A link led to a quest of the other tab."""
        self._start_page(MAIN if story else FACTION)
        self.refresh()

    def _on_track(self, key: int, on: bool) -> None:
        self._do_it(lambda: self._edits.set(f"{N.TRACK}{key}", on))

    def _on_complete(self, key: int) -> None:
        w, page = self._edits.work, self.quests
        self._ask_quests(
            FinishDialog(w, key, page.name, page.named, self._family,
                         self.window(), self._leaves),
            lambda box: w.finish(key, box.more))

    def _on_restart(self, key: int) -> None:
        w, page = self._edits.work, self.quests
        self._ask_quests(
            ResetDialog(w, key, page.name, page.named, self._family,
                        self.window()),
            lambda box: w.restart(key, box.more))

    def _on_complete_all(self) -> None:
        w, page = self._edits.work, self.quests
        self._ask_quests(
            AllDialog(w, page.name, page.named, self._family, self.window(),
                      self._help_out, self._leaves),
            lambda box: w.finish_all(box.got))

    def _leaves(self, n: int) -> list[str]:
        """What moves out of the bag when ``n`` things have to make room."""
        return [it.title for it in self._doc.first_to_move(n)]

    def _help_out(self, work: Callable[[Task], object]) -> Task:
        """A worker for a dialog. It ends by itself."""
        task = Task(work, self)
        self._helpers.append(task)

        def over() -> None:
            self._helpers.remove(task)
            task.deleteLater()
        task.finished.connect(over, Qt.ConnectionType.QueuedConnection)
        task.start()
        return task

    def _on_take_back(self, key: int) -> None:
        w = self._edits.work
        self._do_it(lambda: w.take_back(w.card(key)))

    def _ask_quests(self, box: QWidget, do: Callable[[QWidget], None]
                    ) -> None:
        """Ask, and do it when the player wants that."""
        try:
            if box.exec() and self._do_it(lambda: do(box)):
                self.told.emit(tr("save.journalui.added"))
        finally:
            box.deleteLater()

    def _on_more(self) -> None:
        n = len(self.board.cards)
        self._most += _MOST
        self.refresh()
        self._focus(self.board.cards[n])

    def _on_card(self, kind: str, key: int) -> None:
        if kind in (TILE, ENTRY):
            self._picked = kind, key
            self.board.pick(kind, key)
            self._show_picked()
            self._need()
            return
        if kind == CARD:
            self._card = key
        else:
            self._path.append(key)
        self._picked, self._most = None, _MOST
        self.refresh()
        self._focus(next(iter(self.board.cards), self._back))
        # what is above the first card belongs to all of them
        self._scroll.verticalScrollBar().setValue(0)

    # -- showing --------------------------------------------------------

    def refresh(self) -> None:
        """Bring everything in step with the changes."""
        if self._edits is None:
            return
        if self._edits.work is not None:
            self._edits.work.everything = self._all
        self._tabs[self._tab].setChecked(True)
        text = " ".join(self._search.text().split()).casefold()
        self._show_locked()
        if self._tab in _QUESTS:
            self._parts.setCurrentWidget(self.quests)
            self.quests.show_quests(self._edits.quests, self._tab == MAIN,
                                    self._all, text)
            self._need()
            return
        if self._tab == ALERTS:
            self._parts.setCurrentWidget(self.alerts)
            self.alerts.show_alerts(
                self._edits.alerts, text, self._doc.names(self._all),
                self._all, self._lacks_names())
            # after that: the reader would take turns with making the rows
            QTimer.singleShot(0, self, self._read_names)
            put_in_tab_order(self)
            return
        self._parts.setCurrentIndex(0)
        self._where_text = self._much_text = self._rest_text = ""
        self._cut = 0                       # how many cards are left out
        sections = self._found(text) if text else \
            self._challenges() if self._tab == CHALLENGES else \
            self._knowledge()
        at = self.focusWidget()
        if self.board.is_at(at) and not self.board.has(sections):
            self._tabs[self._tab].setFocus()
        self.board.show_sections(sections)
        inside = bool(text or self._card or self._path)
        if self._back.hasFocus() and not inside:
            self._tabs[self._tab].setFocus()
        self._crumb.setVisible(inside)
        self._where.setText(self._where_text)
        self._much.setText(self._much_text)
        self._rest.setText(self._rest_text)
        self._rest.setVisible(bool(self._rest_text))
        self._more.setVisible(bool(self._cut))
        self._more.setText(tr("save.journalui.show_more_left",
                              n=f"{self._cut:,}"))
        self._about.setText("" if inside else self._help())
        self._about.setVisible(not inside)
        self._show_sealed(bool(text))
        self._show_box(bool(text))
        if self._picked and self.board.find(*self._picked) is None:
            self._picked = None
        if self._picked is None and inside:
            can = [b.look for b in self.board.cards if b.isCheckable()]
            k = next((k for k in can if not k.shut), can[0] if can else None)
            self._picked = k and (k.kind, k.key)
        self.board.pick(*(self._picked or ("", 0)))
        self._show_picked()
        self._need()
        put_in_tab_order(self)

    def _show_locked(self) -> None:
        """Say when the DLC's part is left out, or it only looks as if
        something were missing."""
        dlc, book = self._edits.dlc, self._edits.book
        self._locked.setVisible(not dlc.open and self._tab != ALERTS)
        self._locked_title.setText(tr("save.journalui.dlc_locked",
                                      dlc=dlc.name))
        q, more, base = self._edits.quests, book.quests_dlc, book.quests_base
        self._locked_text.setText(" ".join(filter(None, (
            dlc.why, tr("save.journalui.dlc_goal")
            if self._tab in _QUESTS and q.follows_unknown and more
            and q.tracked in more.names
            and not (base and q.tracked in base.names) else ""))))

    def _help(self) -> str:
        e = self._edits
        if self._tab == CHALLENGES:
            return "\n".join(filter(None, (
                e.quests_note, tr("save.journalui.help_challenges"),
                tr("save.journalui.help_quests"),
                tr("save.journalui.help_challenges_new"))))
        return "\n".join(filter(None, (
            e.knowledge_note, tr("save.journalui.help_knowledge"),
            tr("save.journalui.help_knowledge_new"))))

    def _challenges(self) -> list[Section]:
        e = self._edits
        card = next((c for g in e.categories for c in g.cards
                     if c.key == self._card), None)
        if card is None:
            self._card = 0
            return [Section([self._card_look(c) for c in g.cards], Look(
                CATEGORY, g.key, g.title, picture=g.picture,
                part=e.finished(t for c in g.cards for t in c.tiles)))
                for g in e.categories]
        self._where_text = self._card_look(card).title
        done, n = e.finished(card.tiles)
        self._much_text = tr("save.journalui.finished_of",
                             done=f"{done:,}", n=f"{n:,}")
        return [Section([self._tile_look(t) for t in card.tiles])]

    def _card_look(self, c: J.Card) -> Look:
        e = self._edits
        states = [e.tile_state(t) for t in c.tiles]
        shut = not self._all and all(s == N.ABSENT for s in states)
        done, n = e.finished(c.tiles)
        now = sum(s in (N.RUNNING, N.WAITING, N.COMING) for s in states)
        new = sum(bool(e.chosen(t)) for t in c.tiles) + (
            c.name == J.ABYSS and e.is_on(N.CATCH_UP))
        if shut:
            return Look(CARD, c.key, tr(HIDDEN), shut=True,
                        note=tr(_STATES[N.ABSENT]), why=e.why_not(
                            f"{N.END}{c.tiles[0].key}") if c.tiles else "")
        act, note, why = self._card_act(c)
        return Look(
            CARD, c.key, c.title, c.line, c.picture, done=0 < n == done,
            tag=trn("save.journalui.card_changes", new) if new else "",
            part=(done, n), open=now,
            state=tr("save.journalui.card_state", done=done, n=n, open=now),
            act=act, note=note, why=why)

    @staticmethod
    def _only_plain(tiles: Iterable[J.Tile]) -> bool:
        """Whether some of these can be completed, and none is sealed."""
        return any(t.plain for t in tiles) \
            and not any(t.sealed for t in tiles)

    def _with(self, tiles: Iterable[J.Tile]) -> dict[str, bool]:
        """Which kinds are completed without asking for them, because there
        is nothing else on their card."""
        tiles = list(tiles)
        return {"more": self._only_plain(tiles),
                "cressets": bool(tiles) and all(t.cresset for t in tiles)}

    def _card_act(self, c: J.Card) -> tuple[str, str, str]:
        """The button below a card, or why it has none: a few words, and all
        of it."""
        e = self._edits
        if e.quests_note:
            return "", "", ""
        if e.has_sealed(c.key):
            return tr("save.journalui.take_back"), "", ""
        left = [t for t in c.tiles
                if e.tile_state(t) not in (N.DONE, N.COMING)]
        can = sum(t.sealed or t.plain for t in left)
        if not left:
            return "", "", ""
        if not can:
            return "", tr("save.journalui.do_in_game"), e.why_played(left)
        got = e.look_ahead(c.key, **self._with(c.tiles))
        if got.ended:
            return (tr("save.journalui.card_complete_all", n=f"{can:,}")
                    if got.ended == can > 1 else
                    tr("save.journalui.card_complete", n=f"{got.ended:,}")
                    ), "", ""
        if got.ready:
            return tr("save.journalui.card_make_ready",
                      n=f"{got.ready:,}"), "", ""
        if got.full or got.kept:
            return "", tr("save.journalui.card_no_room"), self._can_seal(
                got, not self._only_plain(c.tiles))
        if got.early:
            return "", tr(_STATES[N.ABSENT]), \
                tr("save.journalui.card_early")
        return "", tr("save.journalui.card_cant"), next(
            (why for _n, why in got.other), "")

    def _tile_act(self, t: J.Tile) -> tuple[str, str, str]:
        """The same for a challenge."""
        e, chosen = self._edits, self._edits.chosen(t)
        state = e.tile_state(t)
        if state == N.DONE or e.quests_note:
            return "", "", ""
        if chosen.startswith(N.END):
            return tr("save.journalui.take_back"), "", ""
        if state == N.COMING:
            return "", tr("save.journalui.tile_coming"), tr(_STATES[state])
        note = e.short_why(t)
        if not note:
            return tr("save.journalui.do_complete"), "", ""
        return tr("save.journalui.take_back") if chosen else "", note, \
            e.why_not(f"{N.END}{t.key}")

    def _tile_look(self, t: J.Tile) -> Look:
        e = self._edits
        state, hidden, part = e.tile_state(t), self._hidden(t), None
        chosen = e.chosen(t)
        if state == N.RUNNING and not chosen:
            of = [s for s in t.steps if s.goal > 1
                  and e.step_state(t, s) == N.RUNNING]
            if of:
                part = sum(map(e.count, of)), sum(s.goal for s in of)
        tag = ""
        if chosen:
            tag = tr("save.journalui.opens_on_save") \
                if chosen.startswith(N.OPEN) \
                else tr("save.journalui.tile_ready") \
                if chosen.startswith(N.READY) \
                else tr("save.journalui.tile_completed")
        elif e.is_on(N.CATCH_UP) \
                and e.catch_up_steps() & {s.key for s in t.steps}:
            tag = tr("save.journalui.tile_catches_up")
        act, note, why = self._tile_act(t)
        return Look(TILE, t.key, tr(HIDDEN) if hidden else t.title,
                    picture="" if hidden else t.picture,
                    shut=state in (N.ABSENT, N.LOCKED), done=state == N.DONE,
                    tag=tag, part=part, state=tr(_STATES[state]), act=act,
                    note=note, why=why)

    def _knowledge(self) -> list[Section]:
        e = self._edits
        if not self._path:
            return [Section([self._group_look(k, GROUP)
                             for k in e.book.tops])]
        g = e.book.groups[self._path[-1]]
        self._where_text = "  \u203a  ".join(map(self._group_name,
                                                 self._path))
        known, n = e.learned_of(g.key)
        self._much_text = tr("save.journalui.known_of",
                             known=f"{known:,}", n=f"{n:,}")
        inside = [k for k in g.groups if k in e.book.groups
                  and e.learned_of(k)[1]]
        keys = [k for k in g.entries if e.in_game(k)]
        shown = [k for k in keys if self._shown(k)]
        if left := len(keys) - len(shown):
            self._rest_text = trn("save.journalui.more_hidden", left)
        self._cut = max(0, len(shown) - self._most)
        return [s for s in (
            Section([self._group_look(k, SUB) for k in inside]),
            Section([self._entry_look(k) for k in shown[:self._most]]))
            if s.looks]

    def _group_look(self, key: int, kind: str) -> Look:
        e = self._edits
        known, n = e.learned_of(key)
        new = len(e.new_in(key))
        return Look(kind, key, self._group_name(key),
                    picture=e.book.groups[key].icon,
                    shut=self._group_shut(key), done=0 < n == known,
                    tag=trn("save.journalui.group_unlocked", new)
                    if new else "", part=(known, n),
                    state=tr("save.journalui.known_of", known=known, n=n))

    def _entry_look(self, key: int) -> Look:
        e, x = self._edits, self._edits.book.entries[key]
        known, new = e.is_known(key), e.is_new(key)
        named = self._seen(key)
        return Look(ENTRY, key, x.name if named else tr(HIDDEN),
                    picture=x.picture if named else "", dim=not known,
                    shut=not named, tag=tr("save.journalui.unlocked_on_save")
                    if new or e.is_elsewhere(key) else "",
                    state=tr("save.journalui.entry_known") if known
                    else tr("save.journalui.entry_unknown"))

    def _found(self, text: str) -> list[Section]:
        """What has the text in its name. Nothing that is hidden."""
        e, words = self._edits, text.split()

        def fits(name: str) -> bool:
            return all(w in name.casefold() for w in words)
        out = []
        if self._tab == CHALLENGES:
            for c in (c for g in e.categories for c in g.cards):
                got = [self._tile_look(t) for t in c.tiles
                       if not self._hidden(t) and fits(t.title)]
                out.append(Section(got, title=c.title))
        else:
            for top in e.book.tops:
                got = [self._entry_look(k) for k in e.entries_in(top)
                       if self._seen(k) and fits(e.book.entries[k].name)]
                out.append(Section(got, title=self._group_name(top)))
        n = sum(len(s.looks) for s in out)
        self._where_text = tr("save.journalui.search_for",
                              text=self._search.text().strip())
        self._much_text = trn("save.journalui.cards_found", n)
        if not n:
            self._rest_text = tr("save.journalui.none_named") if self._all \
                else tr("save.journalui.none_found_named")
        room = self._most
        for s in out:
            here = len(s.looks)
            s.looks, room = s.looks[:max(0, room)], room - here
        self._cut = max(0, -room)
        return [s for s in out if s.looks]

    # -- the box above the cards ----------------------------------------

    def _show_sealed(self, searching: bool) -> None:
        """The box for completing all challenges, or those of the open
        card."""
        e, card = self._edits, self._card
        tiles = [] if searching or self._tab != CHALLENGES \
            or e.quests_note else [
                t for g in e.categories for c in g.cards
                if card in (0, c.key) for t in c.tiles
                if e.was(t) != N.DONE]
        self._all_box.setVisible(bool(tiles))
        if not tiles:
            return
        can, do = [t for t in tiles if t.sealed or t.plain], ""
        if e.has_sealed(card):
            title = tr("save.journalui.chosen_card" if card else
                       "save.journalui.chosen_all")
            text = self._chosen_text(card)
            do = tr("save.journalui.take_it_back")
        elif not can:
            title = tr("save.journalui.do_in_game")
            text = e.why_played(tiles)
        else:
            only = self._only_plain(can)    # they can't be made ready
            got = e.look_ahead(card, **(
                self._with(can) if card else {"more": only}))
            title = tr("save.journalui.complete_card" if card else
                       "save.journalui.complete_all")
            if got.ended or got.ready or got.full or got.more or got.unlit:
                some = got.ended or got.more or got.unlit and not got.full
                do = tr("save.journalui.complete_card_do" if card else
                        "save.journalui.complete_all_do") if some else \
                    "" if only else \
                    tr("save.journalui.ready_card_do" if card else
                       "save.journalui.ready_all_do")
                text = self._can_seal(got, not only)
                if do:
                    text += " " + tr("save.journalui.asks_first")
            else:
                text = tr("save.journalui.chosen_already") \
                    if any(e.chosen(t) for t in can) else \
                    tr("save.journalui.nothing_left")
                if got.early:
                    text += " " + trn("save.journalui.left_early", got.early)
        self._all_title.setText(title)
        self._all_text.setText(text)
        self._all_do.setText(do)
        if not do and self._all_do.hasFocus():
            self._tabs[self._tab].setFocus()
        self._all_do.setVisible(bool(do))

    def _chosen_text(self, card: int) -> str:
        """What happens to the challenges that were chosen together."""
        ends, ready = self._edits.sealed_counts(card)
        return " ".join(filter(None, (
            tr("save.journalui.chosen_both", ended=f"{ends:,}",
               ready=f"{ready:,}") if ends and ready else
            trn("save.journalui.chosen_ended", ends) if ends else
            trn("save.journalui.chosen_ready", ready),
            trn("save.journalui.chosen_finishes", ends) if ends else "",
            tr("save.journalui.chosen_use") if not ends else
            tr("save.journalui.chosen_use_ready") if ready else "")))

    @staticmethod
    def _can_seal(got: N.Sealed, sealed: bool = True) -> str:
        """How many challenges can be completed now, and what about the
        others, which can be made ready if they are ``sealed``."""
        some = bool(got.ended)
        said = [trn("save.journalui.can_now", got.ended) if some
                else tr("save.journalui.can_none")]
        if got.full:
            of = {"first": f"{got.first:,}"} if got.first else {}
            if got.lacks != 1:
                of["lacks"] = f"{got.lacks:,}"
            said.append(trn(_NO_ROOM[some, bool(got.first), sealed,
                                     got.lacks == 1], got.full, **of))
        if got.ready:
            said.append(trn("save.journalui.can_ready", got.ready))
        if got.more:
            said.append(trn("save.journalui.can_unsealed_more" if some else
                            "save.journalui.can_unsealed", got.more))
        if got.unlit:
            said.append(trn("save.journalui.can_cressets_more" if some else
                            "save.journalui.can_cressets", got.unlit))
        return " ".join(said)

    def _on_sealed(self) -> None:
        self._complete_card(self._card)

    def _on_act(self, kind: str, key: int) -> None:
        """The button below a card or a challenge."""
        if kind == CARD:
            self._complete_card(key)
            return
        e = self._edits
        self._picked = kind, key
        chosen, end = e.chosen(e.tile(key)), f"{N.END}{key}"
        back = chosen and (chosen == end or e.why_not(end))
        self._set_tile(chosen if back else end, key, not back)

    def _set_tile(self, card: str, key: int, on: bool) -> None:
        """Choose something for a challenge, or take that back. Every button
        for it comes here, so what has to move is always asked."""
        if not on or card != f"{N.END}{key}" or self._may_move(key):
            self._do_it(lambda: self._edits.set(card, on))

    def _may_move(self, key: int) -> bool:
        """Ask when more things have to leave the bag for the reward of this
        challenge."""
        e = self._edits
        if e.why_not(f"{N.END}{key}"):
            return True                     # to say why not needs no question
        space = e.space_with(key)
        if space.moves <= e.space().moves:
            return True
        from cdumm.gui.pages.bulk_dialogs import RoomDialog
        t = e.tile(key)
        box = RoomDialog(
            "" if self._hidden(t) else t.title, space,
            self._leaves(space.moves), self._family, self.window())
        try:
            return bool(box.exec())
        finally:
            box.deleteLater()

    def _complete_card(self, card: int) -> None:
        """Complete all challenges of a card, or 0 for all there are, or take
        that back."""
        e = self._edits
        if e.has_sealed(card):
            self._do_it(lambda: e.set(f"{N.SEALED}{card}", False))
            return
        from cdumm.gui.pages.bulk_dialogs import SealedDialog
        title = next((c.title for c in e.card_of.values() if c.key == card),
                     "")
        box = SealedDialog(e, card, title, self._family, self.window(),
                           self._leaves)
        try:
            if box.exec() and self._do_it(
                    lambda: e.finish_sealed(
                        card, box.end, box.more, cressets=box.cressets)):
                self.told.emit(tr("save.journalui.added") if box.end else
                               tr("save.journalui.added_ready"))
        finally:
            box.deleteLater()

    def _show_box(self, searching: bool) -> None:
        """What can be done to more than one of them."""
        e, title, text, do = self._edits, "", "", ""
        self._box_is = ""
        if searching:
            pass
        elif self._tab == CHALLENGES:
            on, n = e.is_on(N.CATCH_UP), len(e.catch_up_steps())
            here = not self._card or any(
                c.name == J.ABYSS and c.key == self._card
                for g in e.categories for c in g.cards)
            if here and (on or n):
                self._box_is = N.CATCH_UP
                title = tr("save.journalui.catch_up")
                text = trn("save.journalui.catch_up_chosen", n) if on else \
                    " ".join((tr("save.journalui.catch_up_about",
                                 n=f"{n:,}"), tr(_NEW)))
                do = tr("save.journalui.take_it_back") if on else title
        elif not e.knowledge_note:
            key = self._path[-1] if self._path else 0
            can, new = len(e.can_add(key)), len(e.new_in(key))
            left = self._left_text(key)
            if can:
                self._box_is = "add"
                title = trn("save.journalui.can_unlock_group" if key else
                            "save.journalui.can_unlock", can)
                text = tr("save.journalui.unlock_about")
                do = tr("save.journalui.unlock_group" if key else
                        "save.journalui.unlock_everything")
            elif new:
                self._box_is = "back"
                do = tr("save.journalui.take_it_back")
                title = trn("save.journalui.unlocked_many", new)
                text = left
            elif left:
                title, text = tr("save.journalui.unlock_none"), left
        self._box_title.setText(title)
        self._box_text.setText(text)
        self._box_do.setText(do)
        if not do and self._box_do.hasFocus():
            self._back.setFocus()
        self._box_do.setVisible(bool(do))
        self._box.setVisible(bool(title))

    def _on_box(self) -> None:
        if self._box_is == N.CATCH_UP:
            self._do_it(lambda: self._edits.set(
                N.CATCH_UP, not self._edits.is_on(N.CATCH_UP)))
        elif self._box_is:
            key = self._path[-1] if self._path else 0
            if self._box_is == "back":
                self._do_it(lambda: self._edits.take_back(key))
            elif self._ask_all(key):
                self._do_it(lambda: self._edits.add_all(key))
                self._scroll.verticalScrollBar().setValue(0)

    def _left_text(self, group: int) -> str:
        """What stays locked when all of a group is unlocked, and why."""
        left = self._edits.left(group)
        return "\n".join(tr(say, what=comma_list(got)) for say, got in (
            (key, [tr("save.journalui.left_row", n=f"{n:,}", why=why)
                   for n, why, one in left if one == alone])
            for key, alone in (("save.journalui.left_alone", False),
                               ("save.journalui.left_one_by_one", True)))
            if got)

    def _ask_all(self, group: int) -> bool:
        """Say what unlocking all of a group does, and ask whether to."""
        e = self._edits
        can = e.can_add(group)
        return self._ask(
            tr("save.journalui.unlock_group_title" if group else
               "save.journalui.unlock_everything_title"),
            " ".join(filter(None, (
                trn("save.journalui.unlock_what", len(can)),
                e.group_note(can), tr("save.journalui.unlock_back"))))
            + "\n\n" + tr(_NEW),
            trn("save.journalui.unlock_yes", len(can)))

    def _ask(self, title: str, text: str, yes: str) -> bool:
        box = MessageBox(title, text, self.window())
        box.yesButton.setText(yes)
        box.cancelButton.setText(tr("save.journalui.go_back"))
        try:
            return bool(box.exec())
        finally:
            box.deleteLater()

    # -- what is picked -------------------------------------------------

    @staticmethod
    def _tell(label: QLabel, text: str, part: str | None = None) -> None:
        label.setText(text)
        label.setVisible(bool(text))
        if part is not None and label.property("part") != part:
            label.setProperty("part", part)
            label.style().unpolish(label)
            label.style().polish(label)

    def _offer(self, card: str, do: str = "", about: str = "") -> None:
        b, words = self._do[card]
        if not do and b.hasFocus():
            at = self._picked and self.board.find(*self._picked)
            (at or self._tabs[self._tab]).setFocus()
        b.setText(do)
        b.setVisible(bool(do))
        self._tell(words, about if do else "")

    def _show_picked(self) -> None:
        self._panel.setVisible(self._picked is not None)
        self._photo.name = ""
        old = {self._steps.itemAt(i).widget()
               for i in range(self._steps.count())}
        self._labels = [x for x in self._labels if x[0] not in old]
        _clear(self._steps)
        if self._picked is None:
            return
        kind, key = self._picked
        if kind == TILE:
            why, new = self._show_tile(self._edits.tile(key))
        else:
            why, new = self._show_entry(self._edits.book.entries[key])
        self._photo.setVisible(bool(self._photo.name))
        self._photo.update()
        self._tell(self._why, why)
        self._untried.setVisible(new)
        self._steps_title.setVisible(self._steps.count() > 0)
        self._pays_title.setVisible(bool(self._pays.text()))
        self._pays.setVisible(bool(self._pays.text()))
        self._fit()

    def _show_tile(self, t: J.Tile) -> tuple[str, bool]:
        """Show a challenge. Says why something can't be done to it, and
        whether something can."""
        e, card = self._edits, self._edits.card_of[t.key]
        state, hidden, chosen = e.tile_state(t), self._hidden(t), e.chosen(t)
        self._photo.name = "" if hidden else t.picture
        self._title.setText(tr(HIDDEN) if hidden else t.title)
        look = self._card_look(card)
        self._tell(self._under, "" if look.shut else card.title)
        # steps that were caught up show nowhere else on a locked one
        ticked = sum(e.step_state(t, s) == N.DONE for s in t.steps) \
            if state == N.LOCKED else 0
        self._tell(self._state, tr("save.journalui.opens_on_save")
                   if chosen.startswith(N.OPEN) else
                   tr("save.journalui.ready_on_save")
                   if chosen.startswith(N.READY) else
                   tr("save.journalui.locked_ticked", done=f"{ticked:,}",
                      n=f"{len(t.steps):,}") if ticked else
                   tr(_STATES[state]),
                   "good" if state == N.DONE else "gold" if chosen
                   or state in (N.RUNNING, N.WAITING, N.COMING) else "dim")
        self._tell(self._text, tr("save.journalui.challenge_tick") if hidden
                   else t.about, "dim" if hidden else "")
        whys, new = [], False
        ends = chosen.startswith(N.END) or not e.why_not(f"{N.END}{t.key}")
        self._untried.setText(tr(_CRESSET if t.cresset else
                                 _TRIED if t.sealed and ends else _NEW))
        for do, (name, back, about) in _DOES.items():
            if do != N.END and not t.sealed:
                self._offer(do)
                continue
            about = tr(about) if about else self._what_ends(t)
            on = chosen == f"{do}{t.key}"
            why = "" if on else e.why_not(f"{do}{t.key}")
            self._offer(do, "" if why else tr(back if on else name), about)
            new |= not why
            # the line above says that it is open, ready or finished, and
            # who can complete it has no need to open it
            if why and state not in (N.DONE, N.COMING) and not (
                    do == N.OPEN and t.sealed and (
                        state == N.RUNNING or new)):
                whys.append(why)
        self._offer(N.KNOW)
        self._offer("")
        if not hidden:
            self._show_steps(t, bool(chosen))
        self._pays.setText("" if hidden else "\n".join(t.rewards))
        return "\n".join(dict.fromkeys(whys)), new

    @staticmethod
    def _what_ends(t: J.Tile) -> str:
        """What completing a challenge does."""
        return " ".join((
            tr("save.journalui.ends_in_bag") if t.gifts and all(
                x.bag == I.BAG for x, _n in t.gifts) else
            tr("save.journalui.ends_reward") if t.rewards else
            tr("save.journalui.ends_no_reward"),
            tr("save.journalui.ends_achievement")))

    def _show_steps(self, t: J.Tile, chosen: bool) -> None:
        e, later = self._edits, 0
        for s in t.steps:
            how = e.step_state(t, s)
            if how == N.LOCKED and not self._all and not t.sealed:
                later += 1
                continue
            text = s.title
            if s.goal > 1:
                text += f"  {e.count(s):,} / {s.goal:,}" \
                    if how == N.RUNNING and not chosen else f"  ({s.goal:,})"
            if s.optional:
                text = tr("save.journalui.step_optional", step=text)
            row = QWidget()
            col = QHBoxLayout(row)
            col.setContentsMargins(0, 0, 0, 0)
            col.setSpacing(8)
            part = {N.DONE: "good", N.RUNNING: ""}.get(how, "dim")
            mark = self._label({N.DONE: "\u2713", N.RUNNING: "\u2022"}.get(
                how, "\u2013"), 14, part)
            mark.setFixedWidth(14)
            words = self._label(text, 14, part)
            words.setAccessibleName(tr({
                N.DONE: "save.journalui.read_done",
                N.RUNNING: "save.journalui.read_to_do"}.get(
                    how, "save.journalui.read_later"), step=text))
            col.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
            col.addWidget(words, 1)
            self._steps.addWidget(row)
            row.show()                      # or it counts only later
        if later:
            row = self._label(
                trn("save.journalui.steps_later", later), 13, "dim")
            self._steps.addWidget(row)
            row.show()

    def _show_entry(self, x: J.Entry) -> tuple[str, bool]:
        """The same for a piece of knowledge."""
        e, named = self._edits, self._seen(x.key)
        self._photo.name = x.picture if named else ""
        self._title.setText(x.name if named else tr(HIDDEN))
        self._tell(self._under, "  \u203a  ".join(
            map(self._group_name, self._groups_of(x.group))))
        known, new = e.is_known(x.key), e.is_new(x.key)
        soon = new or e.is_elsewhere(x.key)
        self._tell(self._state,
                   tr("save.journalui.unlocked_on_save") if soon else
                   tr("save.journalui.you_know_this") if known else
                   tr("save.journalui.entry_unknown"),
                   "gold" if soon else "good" if known else "dim")
        self._tell(self._text, "\n\n".join(dict.fromkeys(filter(
            None, x.levels[:max(1, e.level(x.key))]))) if named else
            tr("save.journalui.entry_tick"), "" if named else "dim")
        why = "" if known and (new or not soon) \
            else e.why_not(f"{N.KNOW}{x.key}")
        self._offer(N.OPEN)
        self._offer(N.READY)
        with_it = [e.book.entries[p].name if self._seen(p)
                   else tr("save.journalui.something_else") for p in x.partners
            if new or not e.is_known(p)]
        self._offer(
            N.KNOW, tr("save.journalui.take_it_back") if new else
            "" if known or why else tr("save.journalui.unlock"),
            " ".join(filter(None, (
                tr("save.journalui.comes_with", names=comma_list(with_it))
                if with_it else "", e.note(x.key)))))
        there = _LINKS.get(x.kind, _MAP if e.is_elsewhere(x.key) else "")
        self._offer("", tr(there) if there else "")
        self._pays.setText("")
        return why, new or not known and not why

    def _groups_of(self, key: int) -> list[int]:
        """A group and those it is in, the outermost first."""
        out: list[int] = []
        while key in self._edits.book.groups and key not in out:
            out.insert(0, key)
            key = self._edits.book.groups[key].parent
        return out

    def _on_do(self, card: str) -> None:
        if self._picked is None:
            return
        _kind, key = self._picked
        if not card:
            kind = self._edits.book.entries[key].kind
            self.elsewhere.emit({
                J.SKILL: f"{T.CARD}{key}", J.NEXUS: f"{M.ONE}{key}"}.get(
                kind, M.AREAS))
            return
        at, e = f"{card}{key}", self._edits
        # a tile can be chosen by itself or with many
        if card in _DOES:
            self._set_tile(at, key, e.chosen(e.tile(key)) != at)
        else:
            self._do_it(lambda: e.set(at, not e.is_on(at)))

    def _do_it(self, what: Callable[[], object]) -> bool:
        """Make a change, and say whether it could be made."""
        try:
            what()
        except BadValue as e:
            self.said.emit(str(e))
            self.refresh()
            return False
        self.said.emit("")
        self.changed.emit()
        return True

    def go_to(self, card: str) -> None:
        """Show what a change is on."""
        e = self._edits
        if e is None or self._art_of is not self._catalog:
            self._goal = card
            return
        last = card.rpartition("/")[2]
        key = int(last) if last.isdigit() else 0
        if card == N.CATCH_UP:
            at = next((c for g in e.categories or () for c in g.cards
                       if c.name == J.ABYSS), None)
            if at is None:
                return
            self._start_page(CHALLENGES)
            self._card = at.key
        elif card.startswith(N.SEALED):
            self._start_page(CHALLENGES)
            self._card = key
            self.refresh()
            if self._all_do.isVisible():
                self._all_do.setFocus()
            return
        elif card.startswith(tuple(_DOES)) and key in e.card_of:
            self._start_page(CHALLENGES)
            self._card, self._picked = e.card_of[key].key, (TILE, key)
        elif card.startswith(N.MANY) and e.book.entries:
            self._start_page(KNOWLEDGE)
            self._path = self._groups_of(key) if card != N.ALL else []
        elif card.startswith(N.KNOW) and key in (e.book.entries or {}):
            self._start_page(KNOWLEDGE)
            self._path = self._groups_of(e.book.entries[key].group)
            self._picked, self._most = (ENTRY, key), len(e.book.entries)
        elif card.startswith(N.TRACK) and e.quests is not None \
                and (line := e.quests.line(key)) is not None:
            self._start_page(MAIN if line[0].story else FACTION)
            self.refresh()
            self.quests.go(line[0].key)
            return
        elif card.startswith((E.FINISH, E.RESTART)) and e.work is not None:
            if not key:                     # one line for many: the first
                how = E.WITH_ALL if card == E.ALL else E.CAME_WITH
                of = e.work.restarting if card.startswith(E.RESTART) \
                    else e.work.finishing
                key = next((k for k, x in of.items() if x == how), 0)
            x = e.quests.book.quests.get(key)
            if x is None:
                return
            self._start_page(MAIN if x.story else FACTION)
            self.refresh()
            self.quests.go(key)
            return
        else:
            return
        self.refresh()
        if card == N.CATCH_UP:
            if self._box_do.isHidden():
                self.said.emit(e.why_not(card))
            else:
                self._box_do.setFocus()
        elif self._picked:
            self._focus(self.board.find(*self._picked))
