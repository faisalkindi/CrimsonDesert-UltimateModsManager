"""The Save Editor page: pick a save, change its money, camp resources, item
counts, refine levels, skills, map, people's Trust and Journal, add items to
the bag or the Private Storage, move things there, give that its 1,000 slots,
set the size of the bag, save it, and put a backup back.

``cdumm.engine.save_editor`` holds the rules and does the reading and
writing; anything slow runs on one worker thread at a time. Items look and
work as in the mod maker, whose widgets these are.

A save sits in folders named after the user and the account: nothing here
shows or logs a path, or an error's own text.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from itertools import pairwise
from pathlib import Path

from PySide6.QtCore import QEvent, QRect, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QBoxLayout,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QPushButton,
    QSizePolicy,
    QStackedWidget,
    QStyle,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    CheckBox,
    IndeterminateProgressBar,
    MessageBox,
    PrimaryPushButton,
    PushButton,
    SearchLineEdit,
    SmoothScrollArea,
    TitleLabel,
    qconfig,
)
from qfluentwidgets.components.widgets.scroll_bar import ArrowButton

from cdumm.engine import dlc_gate
from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_bag as B
from cdumm.engine import save_camp as C
from cdumm.engine import save_editor as S
from cdumm.engine import save_items as I
from cdumm.engine import save_journal as N
from cdumm.engine import save_look as K
from cdumm.engine import save_map as M
from cdumm.engine import save_people as P
from cdumm.engine import save_place as L
from cdumm.engine import save_storage as R
from cdumm.engine import save_supplies as U
from cdumm.engine import skill_tree as T
from cdumm.engine.mod_maker import install_blocker
from cdumm.gui import accent, look
from cdumm.gui.file_dialogs import pick_directory
from cdumm.gui.look import parts
from cdumm.gui.pages.bag_dialog import BagDialog, bag_text
from cdumm.gui.pages.bulk_dialogs import CampDialog
from cdumm.gui.pages.everything_view import (
    PLACE,
    EverythingView,
    place_button,
    place_texts,
    size_button,
)
from cdumm.gui.pages.item_grid import GroupBar, Slot, SlotGrid
from cdumm.gui.pages.item_panel import ItemPanel
from cdumm.gui.pages.journal_view import JournalView
from cdumm.gui.pages.mod_maker_view import ChangeLine, end_threads, rule
from cdumm.gui.pages.mod_maker_widgets import (
    CardGrid,
    ItemPicker,
    NumberField,
    Pictures,
    Task,
    button,
    colours,
    label,
    mark,
    stylesheet,
)
from cdumm.gui.pages.people_view import PeopleView
from cdumm.gui.pages.skill_tree_view import SkillTreeView
from cdumm.gui.pages.slot_art import SlotArt
from cdumm.gui.pages.world_map_view import WorldMapView
from cdumm.gui.pages.worn_view import WornView
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

MONEY, BAG, STORAGE, WORN, SKILLS, MAP, PEOPLE, JOURNAL, EVERYTHING = (
    "money", "bag", "storage", "worn", "skills", "map", "people", "journal",
    "everything")
SILVER, COPPER = "silver", "copper"
#: the parts of a save, in the order of their buttons, and their names
_KINDS = {MONEY: "save.page.kind_money", BAG: "save.page.kind_bag",
          STORAGE: "save.page.kind_storage",
          WORN: "save.page.kind_worn", SKILLS: "save.page.kind_skills",
          MAP: "save.page.kind_map", PEOPLE: "save.page.kind_people",
          JOURNAL: "save.page.kind_journal",
          EVERYTHING: "save.page.kind_everything"}
#: the parts that things can be added to, and what the engine calls them
_PLACES = {BAG: I.BAG, STORAGE: R.STORAGE}
#: how those that read the game's files are called in a sentence
_WAITED = {MAP: "save.page.waiting_map",
           PEOPLE: "save.page.waiting_people",
           JOURNAL: "save.page.waiting_journal",
           EVERYTHING: "save.page.waiting_everything"}
#: the parts with a view of their own
_VIEWS = (SKILLS, MAP, PEOPLE, JOURNAL, EVERYTHING)
#: the money's row; the bag's items have their place in the save, from 0,
#: those of the storage theirs from this one, as do the special goods and the
#: key items, and added ones count down from -2
MONEY_ROW, STORE_ROW = -1, 1_000_000
SPECIAL_ROW, KEY_ROW = 2_000_000, 3_000_000
#: from this width on the worn gear is beside the bag
WIDE = 1150
#: the list of changes is at least this high
_ONE_LINE = 34
STATE, SLOTS, EDITOR, BACKUPS = range(4)
#: the card of the camp's resources, under the money
STOCK = "stock"

_STEAM = "save.page.steam_asks"
_HINTS = {S.COUNT: "save.page.count_hint",
          S.REFINE: "save.page.refine_hint"}
_MONTHS = ("save.page.month_1", "save.page.month_2", "save.page.month_3",
           "save.page.month_4", "save.page.month_5", "save.page.month_6",
           "save.page.month_7", "save.page.month_8", "save.page.month_9",
           "save.page.month_10", "save.page.month_11", "save.page.month_12")
#: the line under a thing's name: whether its count, its refine level and that
#: it can't be changed belong there
_LINES = {
    (False, False, False): "",
    (True, False, False): "save.page.line_count",
    (False, True, False): "save.page.line_refine",
    (False, False, True): "save.page.line_fixed",
    (True, True, False): "save.page.line_count_refine",
    (True, False, True): "save.page.line_count_fixed",
    (False, True, True): "save.page.line_refine_fixed",
    (True, True, True): "save.page.line_count_refine_fixed"}


class SaveEditorPage(QWidget):
    """The page. It looks for saves when it is shown."""

    #: a mod is being added to CDUMM's list, or that is over
    making = Signal(bool)
    #: there is a new one in it, and the list is wanted
    mod_made, open_mods = Signal(), Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("SaveEditorPage")
        #: CDUMM's database and its folder for mods, when there are any, and
        #: what else is going on with them, or ""
        self.mods: Callable[[], tuple[Path | None, Path | None]] = \
            lambda: (None, None)
        self.busy: Callable[[], str] = lambda: ""
        #: the game folder, CDUMM's folder for it, and the game's items when
        #: they were read already (``ModMakerView.context``)
        self.game: Callable[[], tuple[Path | None, Path | None,
                                      D.Catalog | None]] = \
            lambda: (None, None, None)
        self._catalog: D.Catalog | None = None
        self._folder: str | None = None         # None: the game's own place
        self._doc: S.OpenSave | None = None
        #: whether the player was told that the changes move the camp
        self._camp_said = False
        self._slot: S.Slot | None = None        # whose backups are shown
        self._no_items = False                  # the game's items weren't read
        self._kind = MONEY
        self._at: dict[str, int | None] = {}
        self._adding = I.BAG                    # where the next new one goes
        self._put_back: tuple | None = None     # what was discarded
        self._bag_mod = B.MOD_NAME              # what it is called in the list
        self._tasks: list[Task] = []            # the one at work, or none
        self._then: Callable[[Task], None] | None = None
        self._writing = self._closed = False
        self._drop = False                      # yes, close without saving
        self._old_language = False              # it changed during a task

        #: the parts that read the game's files, in the order they were shown
        self._reading: list[str] = []

        self._pictures = Pictures(self)
        self._art = SlotArt(self)
        self._group = K.ALL                     # the one that is looked at
        self._wide = False
        self._build()
        self._restyle()
        qconfig.themeChangedFinished.connect(self._restyle)
        accent.bus().changed.connect(self._restyle)
        # Qt aborts when a running QThread goes, and destroyed comes before
        # the children do
        self.destroyed.connect(
            lambda *_a, t=self._tasks, a=self._art.tasks, p=self._pictures:
            end_threads([*t, *a], p))

    # ── building ───────────────────────────────────────────────────────

    def _build(self) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 18, 0, 0)
        col.setSpacing(0)
        head = QHBoxLayout()
        head.setContentsMargins(36, 0, 22, 10)
        head.setSpacing(10)
        head.addWidget(TitleLabel(tr("save.page.title")))
        trial = label(tr("save.page.experimental"), "count", 13, bold=True)
        parts.badge(trial)
        head.addWidget(trial, 0,
                       Qt.AlignmentFlag.AlignVCenter)
        head.addStretch(1)
        self._own_folder = PushButton(tr("save.page.use_game_folder"))
        self._own_folder.clicked.connect(lambda: self._look_in(None))
        self._choose_folder = PushButton(tr("save.page.choose_folder"))
        self._choose_folder.clicked.connect(self.choose_folder)
        self._refresh = PushButton(tr("save.page.refresh"))
        self._refresh.clicked.connect(self.find_saves)
        for b in (self._own_folder, self._choose_folder, self._refresh):
            head.addWidget(b)
        col.addLayout(head)
        col.addWidget(rule())
        self._pages = _Pages()
        for page in (self._build_state(), self._build_slots(),
                     self._build_editor(), self._build_backups()):
            self._pages.addWidget(page)
        col.addWidget(self._pages, 1)
        col.addWidget(self._build_bar())
        #: what is off while the worker is at it
        self._idle = (self._pages, self._own_folder, self._choose_folder,
                      self._refresh, self._see, self._discard, self._save,
                      self._changes, self._said_button)
        for b in self.findChildren(ArrowButton):
            # a scroll bar's: they have no name, and there are other keys
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._go(STATE)

    def retranslate_ui(self) -> None:
        """The language changed: build the page anew. An open save stays open
        with its changes."""
        if self._tasks:
            self._old_language = True   # once that is over
            return
        self._old_language = False
        self._editor.settle()
        at, kind = self._pages.currentIndex(), self._kind
        why = self._notice_text.text()
        said = (self._said.text(), self._said.property("mm"),
                self._said_button.text(), self._said_do)
        for v in (self._skills, *self._readers.values()):
            v.stop()
        self._reading.clear()
        old = QWidget()
        old.setLayout(self.layout())        # and all that is in it
        self._kind_group.deleteLater()
        old.deleteLater()
        self._build()
        self._fit_tools()
        self._say(*said)
        if self._doc is not None:
            self._show_doc(why)
            self.show_kind(kind)
            self._after_edit()
        elif at == BACKUPS:
            self.show_backups(self._slot)
        elif self.isVisible():              # or once it is shown
            self.find_saves()

    def _build_state(self) -> QWidget:
        """What is going on, or why there is nothing to see."""
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(36, 24, 36, 24)
        col.setSpacing(12)
        col.addStretch(2)
        self._state_title = label("", "", 18, bold=True, wrap=True)
        self._state_text = label("", "dim", 14, wrap=True)
        for lb in (self._state_title, self._state_text):
            lb.setAlignment(Qt.AlignmentFlag.AlignCenter)
            col.addWidget(lb)
        parts.nothing(self._state_title)
        self._state_bar = IndeterminateProgressBar(start=False)
        self._state_bar.setFixedWidth(280)
        self._state_bar.setAccessibleName(tr("save.page.loading"))
        col.addWidget(self._state_bar, 0, Qt.AlignmentFlag.AlignCenter)
        col.addStretch(3)
        return page

    def _build_slots(self) -> QWidget:
        page, col = _scrolling()
        box = QFrame()
        box.setProperty("mm", "notice")
        inside = QVBoxLayout(box)
        inside.setContentsMargins(14, 10, 14, 11)
        inside.setSpacing(5)
        first = label(tr("save.page.before_you_start"), "", 13, bold=True)
        parts.headline(first)
        inside.addWidget(first)
        for text in (
                "save.page.start_experimental",
                "save.page.start_close_game", _STEAM,
                "save.page.start_no_cross_save"):
            line = QHBoxLayout()
            line.setSpacing(8)
            line.addWidget(label("\u2022", "label", 13), 0,
                           Qt.AlignmentFlag.AlignTop)
            line.addWidget(label(tr(text), "label", 13, wrap=True), 1)
            inside.addLayout(line)
        col.addWidget(box)
        col.addSpacing(16)
        self._slots_title = label("", "label", 14, bold=True)
        parts.headline(self._slots_title)
        col.addWidget(self._slots_title)
        col.addSpacing(2)
        col.addWidget(label(tr("save.page.open_to_change"),
                            "dim", 13, wrap=True))
        col.addSpacing(10)
        self._slots = CardGrid(card_min=280)
        col.addWidget(self._slots)
        col.addStretch(1)
        return page

    def _build_editor(self) -> QWidget:
        page = QWidget()
        col = QVBoxLayout(page)
        col.setContentsMargins(36, 10, 0, 0)
        col.setSpacing(0)
        top = QHBoxLayout()
        top.setContentsMargins(0, 0, 22, 7)
        top.setSpacing(12)
        top.addWidget(self._back_button(self.close_save))
        words = QVBoxLayout()
        words.setSpacing(0)
        self._doc_name = label("", "", 14, bold=True, wrap=True)
        self._doc_about = label("", "dim", 12, wrap=True)
        words.addWidget(self._doc_name)
        words.addWidget(self._doc_about)
        top.addLayout(words, 1)
        # a row of their own: there are too many for a narrow window
        kinds = QHBoxLayout()
        kinds.setContentsMargins(0, 0, 22, 8)
        kinds.setSpacing(8)
        self._kind_group = QButtonGroup(self)
        self._kind_buttons: dict[str, QPushButton] = {}
        for kind, name in _KINDS.items():
            if kind == STORAGE:
                continue                    # next to the bag, in the list
            b = button(tr(name), "pill", 32, 13)
            b.setCheckable(True)
            b.clicked.connect(lambda _c=False, k=kind: self.show_kind(k))
            self._kind_group.addButton(b)
            self._kind_buttons[kind] = b
            b.setHidden(kind == WORN and self._wide)
            # this one is about all the others, so it stands above them
            (top if kind == EVERYTHING else kinds).addWidget(b)
        kinds.addStretch(1)
        self._doc_backups = button(tr("save.page.backups"), "plain", 32, 13)
        self._doc_backups.clicked.connect(self._backups_of_open)
        top.addWidget(self._doc_backups)
        col.addLayout(top)
        col.addLayout(kinds)
        self._notice = QWidget()
        framed = QVBoxLayout(self._notice)
        framed.setContentsMargins(0, 0, 22, 10)
        box = QFrame()
        box.setProperty("mm", "notice")
        framed.addWidget(box)
        inside = QVBoxLayout(box)
        inside.setContentsMargins(12, 8, 12, 8)
        self._notice_text = label("", "label", 13, wrap=True)
        inside.addWidget(self._notice_text)
        col.addWidget(self._notice)
        col.addWidget(rule())

        col.addWidget(self._build_tools())
        middle = QHBoxLayout()
        middle.setSpacing(0)
        self._worn = WornView(self._art, self._pictures)
        self._worn.chosen.connect(self._choose_worn)
        self._worn.ammo.connect(self._go_to)
        self._details = self._build_details()
        self._side = self._build_side()
        #: the worn gear, the details and the slots, next to each other
        self._parts = _Parts(self._worn, self._details, self._side)
        middle.addWidget(self._parts, 1)
        self._skills = SkillTreeView()
        self._skills.changed.connect(self._after_edit)
        self._skills.said.connect(self._say)
        self._skills.hide()
        middle.addWidget(self._skills, 1)
        self._map = WorldMapView()
        self._map.changed.connect(self._after_edit)
        self._map.said.connect(lambda text: self._say(text, "bad"))
        self._map.hide()
        middle.addWidget(self._map, 1)
        self._people = PeopleView()
        self._people.changed.connect(self._after_edit)
        self._people.said.connect(lambda text: self._say(text, "bad"))
        self._people.told.connect(lambda text: self._say(text, "label"))
        self._people.hide()
        middle.addWidget(self._people, 1)
        self._journal = JournalView()
        self._journal.changed.connect(self._after_edit)
        self._journal.said.connect(lambda text: self._say(text, "bad"))
        self._journal.told.connect(self._on_told)
        self._journal.elsewhere.connect(self._go_to)
        self._journal.renamed.connect(self._on_renamed)
        self._map.elsewhere.connect(self._go_to)
        self._journal.hide()
        middle.addWidget(self._journal, 1)
        self._everything = EverythingView()
        self._everything.completed.connect(self._on_completed)
        self._everything.bigger.connect(self.change_size)
        self._everything.filled.connect(self.fill_camp)
        self._everything.placed.connect(self.go_to_camp)
        self._everything.hide()
        middle.addWidget(self._everything, 1)
        #: they read the game's files one after the other
        self._readers = {MAP: self._map, PEOPLE: self._people,
                         JOURNAL: self._journal,
                         EVERYTHING: self._everything}
        col.addLayout(middle, 1)
        return page

    def _build_tools(self) -> QWidget:
        """Above the slots: which ones, and what isn't about one thing."""
        self._tools = tools = QWidget()
        # one that was put next to each other must not keep the window wide
        tools.setSizePolicy(QSizePolicy.Policy.Ignored,
                            QSizePolicy.Policy.Fixed)
        self._places = QWidget()
        both = QHBoxLayout(self._places)
        both.setContentsMargins(0, 0, 0, 0)
        both.setSpacing(6)
        self._place_buttons: dict[str, QPushButton] = {}
        for kind in _PLACES:
            b = button(tr(_KINDS[kind]), "pill", 32, 13)
            b.setCheckable(True)
            b.setAutoExclusive(True)
            b.clicked.connect(lambda _c=False, k=kind: self.show_kind(k))
            both.addWidget(b)
            self._place_buttons[kind] = b
        both.addStretch(1)
        self._search = SearchLineEdit()
        self._search.setPlaceholderText(tr("save.page.search"))
        self._search.setAccessibleName(tr("save.page.search"))
        self._search.textChanged.connect(self._fill_list)
        self._search.returnPressed.connect(self._take_first)
        self._search.setMinimumWidth(140)
        self._search.setMaximumWidth(460)
        self._size = button("", "plain", 34)
        self._size.clicked.connect(
            lambda: self.change_bag() if self._kind == BAG
            else self.change_size())
        self._add = button(tr("save.page.add_an_item"), "plain", 34)
        self._add.clicked.connect(self.add_item)
        self._tool_buttons = QWidget()
        row = QHBoxLayout(self._tool_buttons)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        row.addStretch(1)
        for w in (self._add, self._size):
            row.addWidget(w)
        row.addWidget(self._search, 4)
        #: next to each other where there is room, else one under the other
        self._tool_row = QBoxLayout(QBoxLayout.Direction.TopToBottom, tools)
        self._tool_row.setContentsMargins(0, 8, 22, 2)
        self._tool_row.setSpacing(8)
        self._tool_row.addWidget(self._places)
        self._tool_row.addWidget(self._tool_buttons, 1)
        for w, then in ((self._add, self._size), (self._size, self._search)):
            QWidget.setTabOrder(w, then)
        return tools

    def _build_details(self) -> QWidget:
        """What is chosen, and what can be done with it."""
        details = QWidget()
        col = QVBoxLayout(details)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(0)
        self._editor = ed = ItemPanel(self._art, self._pictures)
        ed.set_text.connect(self._on_text)
        ed.stepped.connect(self._on_step)
        #: the title of the camp's section, in each language it was shown in
        self._camp_titles: set[str] = set()
        ed.pressed.connect(lambda title: self.go_to_camp()
                           if title in self._camp_titles else self.fill_camp())
        col.addWidget(ed, 1)
        self._move = button(tr("save.page.move_to_storage"), "plain", 34)
        self._move.clicked.connect(self.move_item)
        row = QHBoxLayout()
        row.setContentsMargins(22, 4, 22, 8)
        row.addWidget(self._move)
        col.addLayout(row)
        return details

    def _build_side(self) -> QWidget:
        """The slots, the groups above them and the numbers below."""
        out = QWidget()
        side = QVBoxLayout(out)
        side.setContentsMargins(0, 4, 0, 6)
        side.setSpacing(5)
        self._groups = GroupBar(self._art)
        self._groups.setAccessibleName(tr("save.page.groups"))
        self._groups.chosen.connect(self._choose_group)
        side.addWidget(self._groups)
        self._list = SlotGrid(self._pictures, tr("save.page.items"),
                              art=self._art)
        self._list.chosen.connect(self._choose)
        side.addWidget(self._list, 1)
        self._found = label("", "dim", 12, wrap=True)
        side.addWidget(self._found)
        foot = QHBoxLayout()
        foot.setSpacing(12)
        self._group_name = label("", "", 14, bold=True)
        self._keys = label("", "dim", 13)
        foot.addWidget(self._group_name)
        foot.addStretch(1)
        foot.addWidget(self._keys)
        side.addLayout(foot)
        self._room = _RoomText()
        side.addWidget(self._room)
        return out

    def _build_backups(self) -> QWidget:
        page, col = _scrolling()
        top = QHBoxLayout()
        top.setSpacing(12)
        top.addWidget(self._back_button(self.find_saves))
        self._kept_title = label("", "", 14, bold=True, wrap=True)
        parts.headline(self._kept_title)
        top.addWidget(self._kept_title, 1)
        col.addLayout(top)
        col.addSpacing(10)
        self._kept_text = label("", "dim", 13, wrap=True)
        col.addWidget(self._kept_text)
        col.addSpacing(12)
        self._kept = QVBoxLayout()
        self._kept.setSpacing(10)
        col.addLayout(self._kept)
        col.addStretch(1)
        return page

    @staticmethod
    def _back_button(do: Callable[[], None]) -> QPushButton:
        b = button(tr("save.page.all_saves"), "plain", 32, 13)
        b.setAccessibleName(tr("save.page.back_to_all_saves"))
        b.clicked.connect(lambda: do())
        return b

    def _build_bar(self) -> QWidget:
        """The bottom: the changes, and what just happened."""
        self._bar = QFrame()
        self._bar.setProperty("mm", "bar")
        col = QVBoxLayout(self._bar)
        col.setContentsMargins(36, 10, 22, 10)
        col.setSpacing(8)
        self._edits = QWidget()
        row = QHBoxLayout(self._edits)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(8)
        self._count = label("", "count", 14, bold=True)
        row.addWidget(self._count)
        self._see = PushButton(tr("save.page.show_changes"))
        self._see.clicked.connect(
            lambda: self._show_changes(self._changes.isHidden()))
        row.addWidget(self._see)
        row.addStretch(1)
        self._discard = PushButton(tr("save.page.discard"))
        self._discard.clicked.connect(self.discard)
        row.addWidget(self._discard)
        self._save = PrimaryPushButton(tr("save.page.save"))
        self._save.setMinimumWidth(110)
        self._save.clicked.connect(self.save)
        row.addWidget(self._save)
        for b in (self._see, self._discard, self._save):
            # a click leaves the focus, so what is typed is taken by
            # finish_typing(), which can say no
            b.setFocusPolicy(Qt.FocusPolicy.TabFocus)
        col.addWidget(self._edits)
        self._said_row = QWidget()
        said = QHBoxLayout(self._said_row)
        said.setContentsMargins(0, 0, 0, 0)
        said.setSpacing(10)
        self._said = label("", "good", 13, wrap=True)
        said.addWidget(self._said, 1)
        self._said_do: Callable[[], None] = lambda: None
        self._said_button = button("", "plain", 28, 12)
        self._said_button.clicked.connect(lambda: self._said_do())
        said.addWidget(self._said_button, 0, Qt.AlignmentFlag.AlignTop)
        said.addStretch()
        self._said_row.hide()
        col.addWidget(self._said_row)
        self._working = IndeterminateProgressBar(start=False)
        self._working.setAccessibleName(tr("save.page.working"))
        self._working.hide()
        col.addWidget(self._working)
        self._changes, inner = _scrolling((0, 0, 8, 0), _ChangeList())
        self._changes.setAccessibleName(tr("save.page.list_of_changes"))
        self._lines = QVBoxLayout()
        self._lines.setSpacing(4)
        inner.addLayout(self._lines)
        inner.addStretch(1)
        self._changes.set_high(_ONE_LINE)
        self._changes.hide()
        col.addWidget(self._changes)
        return self._bar

    def _restyle(self) -> None:
        self.setStyleSheet(stylesheet())
        self.update()

    def _go(self, page: int) -> None:
        """Show one of the four pages, and the buttons that go with it."""
        self._pages.setCurrentIndex(page)
        self._edits.setVisible(page == EDITOR)
        self._changes.hide()
        self._see.setText(tr("save.page.show_changes"))
        listing = page in (STATE, SLOTS)
        self._choose_folder.setVisible(listing)
        self._refresh.setVisible(listing)
        self._own_folder.setVisible(listing and self._folder is not None)
        self._fit_bar()

    def _fit_bar(self) -> None:
        self._bar.setVisible(not self._edits.isHidden()
                             or not self._said_row.isHidden())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit_wide()
        self._fit_tools()
        self._fit_changes()

    def _fit_wide(self) -> None:
        """Whether the worn gear has room beside the bag. Else it is a part
        of its own."""
        wide = self.width() >= WIDE
        if wide == self._wide:
            return
        of_worn = self._part() == WORN
        self._wide = wide
        self._kind_buttons[WORN].setHidden(wide)
        if self._doc is None:
            return
        if self._kind == WORN or of_worn:
            self.show_kind(WORN)
        elif self._kind == BAG:
            self._worn.setVisible(wide)

    def _fit_tools(self) -> None:
        room = self.width() - 36 - 22
        shown = [w for w in (self._places, self._add, self._size)
                 if not w.isHidden()]
        need = sum(w.sizeHint().width() + 8 for w in shown) + 200
        self._tool_row.setDirection(
            QBoxLayout.Direction.LeftToRight if need <= room
            else QBoxLayout.Direction.TopToBottom)

    def _show_free(self) -> None:
        """The free slots, behind what is in the bag or the storage. None
        when the game may show the bag as full."""
        doc, free = self._doc, 0
        if not self._search.text().strip() and self._group == K.ALL:
            if self._kind == BAG and not doc.bag_note:
                free = doc.bag_size - max(doc.bag_used, doc.fill().split)
            elif self._kind == STORAGE and not doc.storage_note:
                free = doc.storage_size - doc.storage_used
        self._list.set_free(max(0, free))

    def event(self, e: QEvent) -> bool:
        if e.type() == QEvent.Type.LayoutRequest:
            self._fit_changes()         # a part needs more room, or less
        return super().event(e)

    def focusNextPrevChild(self, on: bool) -> bool:
        self._order_stops()
        return super().focusNextPrevChild(on)

    def _order_stops(self) -> None:
        """Tab goes through the parts as they are on screen. The slots, the
        groups and the settings are made anew all the time, and Qt puts what
        is new at the end; so this is done when Tab is pressed."""
        if self._doc is None or self._kind in _VIEWS:
            return
        stops = [w for part in (self._search, self._worn, self._groups,
                                self._list, self._editor, self._move)
                 for w in (part, *part.findChildren(QWidget))
                 if w.focusPolicy() & Qt.FocusPolicy.TabFocus]
        for a, b in pairwise(stops):
            QWidget.setTabOrder(a, b)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # the game may have saved since
        if self._doc is None and self._pages.currentIndex() != BACKUPS:
            self.find_saves()

    # ── the worker ─────────────────────────────────────────────────────

    def _run(self, work: Callable[[Task], object],
             then: Callable[[Task], None]) -> None:
        """One call at a time: what starts one is off, or asks ``_tasks``,
        meanwhile."""
        if self._tasks:
            return
        task = Task(work, self)
        self._tasks.append(task)
        self._then = then
        for w in self._idle:
            w.setEnabled(False)
        # a slot of this object, so it runs on the UI thread
        task.finished.connect(self._ended)
        task.start()

    def _ended(self) -> None:
        if not self._tasks or not self._tasks[0].isFinished():
            return                          # may_close() was here already
        task = self._tasks.pop()
        self._writing = False
        for w in self._idle:
            w.setEnabled(True)
        self._working.stop()
        self._working.hide()
        self._state_bar.stop()
        if not self._closed:
            self._then(task)
            if self._old_language:
                self.retranslate_ui()
        task.deleteLater()

    def _wait_text(self, title: str, text: str = "") -> None:
        self._state(title, text)
        self._state_bar.show()
        self._state_bar.start()

    def _state(self, title: str, text: str = "") -> None:
        self._state_title.setText(title)
        self._state_text.setText(text)
        self._state_bar.hide()
        self._go(STATE)

    def _write(self, text: str, work: Callable[[Task], object],
               then: Callable[[Task], None]) -> None:
        """Something that writes files, with the page still there."""
        self._say(text, "label")
        self._working.show()
        self._working.start()
        self._writing = True
        self._run(work, then)

    def _failed(self, e: Exception, text: str, more: str = "",
                do: Callable[[], None] | None = None) -> None:
        if not isinstance(e, S.SaveProblem):
            _log("failed", e)
        self._say(str(e) if isinstance(e, S.SaveProblem) else text, "bad",
                  more, do)

    def may_close(self) -> bool:
        """Whether CDUMM may close now. A save being written is finished
        first; it stays open when that failed, and asks before changes are
        lost."""
        if self._writing:
            task = self._tasks[0]
            for v in self._readers.values():    # it waits for these
                if v.loading is not None:
                    v.loading.cancel()
            task.wait()
            failed = task.error is not None
            self._ended()
            if failed:
                return False
        self._editor.settle()
        # restarting asks before the window closes, which asks again
        if not self._drop:
            if not self._ask_drop(tr("save.page.close_ask"),
                                  tr("save.page.close_yes")):
                return False
            self._drop = self._doc is not None and bool(self._doc.changes())
        return True

    def in_use(self) -> bool:
        """Whether a save is being written, or has changes that aren't."""
        self._editor.settle()
        return self._writing or (
            self._doc is not None and bool(self._doc.changes()))

    def stay_open(self) -> None:
        """CDUMM isn't closing after all: ask again the next time."""
        self._drop = False

    def stop(self, timeout_ms: int = 60000) -> bool:
        """End the threads; the page is going away."""
        self._closed = True
        for t in self.findChildren(Task):   # all of them, then wait for each
            t.cancel()
        ok = self._skills.stop(timeout_ms) and self._art.stop(timeout_ms)
        for v in self._readers.values():
            ok &= v.stop(timeout_ms)
        return end_threads(self._tasks, self._pictures, timeout_ms) and ok

    # ── the saves ──────────────────────────────────────────────────────

    def choose_folder(self) -> None:
        got = pick_directory(self.window(),
                             tr("save.page.choose_folder_title"))
        if got:
            self._look_in(got)

    def _look_in(self, folder: str | None) -> None:
        self._folder = folder
        self.find_saves()

    def find_saves(self) -> None:
        """List the saves (again)."""
        if self._tasks or self._closed:
            return
        self._doc = self._slot = None
        folder = self._folder
        self._say("")
        if self._pages.currentIndex() != SLOTS:
            self._wait_text(tr("save.page.looking_for_saves"))
        self._run(lambda _t: [S.summary(s) for s in S.find_slots(folder)],
                  self._found_saves)

    def _found_saves(self, task: Task) -> None:
        if task.error is not None:
            _log("saves not listed", task.error)
            self._state(tr("save.page.saves_not_listed"),
                        tr("save.page.saves_not_listed_text"))
            return
        got: list[S.Summary] = task.result or []
        if not got:
            self._state(
                tr("save.page.no_saves"),
                tr("save.page.no_saves_in_folder")
                if self._folder is not None else
                tr("save.page.no_saves_unknown_place")
                if S.default_save_folder() is None else
                tr("save.page.no_saves_in_game_folder"))
            return
        for card in list(self._slots.cards):
            self._slots.drop(card)
        newest = max((s.saved for s in got if s.saved is not None),
                     default=None)
        for s in got:
            card = _SlotCard(s, len(got) > 1 and s.saved is not None
                             and s.saved == newest, self._slots)
            card.open.clicked.connect(
                lambda _c=False, slot=s.slot: self.open_save(slot))
            card.backups.clicked.connect(
                lambda _c=False, slot=s.slot: self.show_backups(slot))
            self._slots.add(card)
        self._slots.place()
        self._slots_title.setText(
            tr("save.page.pick_save") if self._folder is None else
            tr("save.page.pick_save_from_folder"))
        self._go(SLOTS)

    def open_save(self, slot: S.Slot) -> None:
        if self._tasks or self._closed:
            return
        game, cdmods, catalog = self.game()
        if catalog is None and self._catalog is not None \
                and self._catalog.game_dir == game:
            catalog = self._catalog

        def work(task: Task) -> tuple:
            cat, why = catalog, ""
            if cat is not None and (dlc_gate.changed(cat)
                                    or D.speaks_another(cat)):
                # the game was updated by now, or CDUMM's language changed
                cat = None
            if game is None:
                cat, why = None, tr("save.page.no_game_folder")
            elif cat is None:
                try:
                    cat = D.load_catalog(game, cdmods=cdmods,
                                         cancelled=task.cancelled)
                except D.LoadCancelled:
                    raise
                except Exception as e:  # noqa: BLE001 - money still works
                    _log("items not read", e)
                    why = tr("save.page.items_not_read")
                    if isinstance(e, D.MakerError):
                        why += f" {e}"
            doc = S.open_save(slot, cat)
            danger = ""
            try:
                danger = doc.danger(task.cancelled)
            except D.LoadCancelled:
                raise
            except Exception as e:  # noqa: BLE001 - the save opens without it
                _log("quests not looked at", e)
            return doc, cat, "\n".join(filter(None, (danger, why))), \
                S.game_running()

        self._say("")
        self._wait_text(tr("save.page.opening_save"),
                        "" if catalog or not game else
                        tr("save.page.opening_first_time"))
        self._run(work, self._opened)

    def _opened(self, task: Task) -> None:
        if task.error is not None:
            self._go(SLOTS)
            self._failed(task.error, tr("save.page.save_not_opened"))
            return
        doc, cat, why, running = task.result
        if cat is None or cat is not self._catalog:
            self._catalog = cat
            self._pictures.use(cat)
            self._art.use(cat)
        if running:
            why = "\n".join(filter(None, (
                tr("save.page.game_is_open"), why)))
        self._doc, self._no_items = doc, cat is None
        self._put_back = None
        self._at = dict.fromkeys(_KINDS)
        self._at[MONEY] = MONEY_ROW
        self._group = K.ALL
        self._search.clear()
        for v in self._readers.values():
            v.forget()
        # what is read for the save before goes on for a moment
        self._reading = [k for k in self._reading
                         if self._readers[k].loading is not None]
        self._show_doc(why)
        self.show_kind(MONEY)
        self._after_edit()

    def _show_doc(self, why: str) -> None:
        """The page of the open save, with what to know about it."""
        doc = self._doc
        self._groups.show_groups(K.groups(self._catalog))
        self._groups.choose(self._group)
        self._notice_text.setText(why)
        self._notice.setVisible(bool(why))
        self._doc_name.setText(doc.name or doc.slot.label)
        slot, when = doc.slot.label, _when(doc.saved)
        self._doc_about.setText(
            tr("save.page.slot_saved_on", slot=slot, when=when)
            if doc.name and doc.saved else slot if doc.name else
            tr("save.page.saved_on", when=when) if doc.saved else "")
        self._go(EDITOR)

    def close_save(self) -> None:
        """Back to the list of saves."""
        if self._may_leave():
            self.find_saves()

    def _may_leave(self) -> bool:
        self._editor.settle()
        return not self._tasks and self._ask_drop(
            tr("save.page.leave_ask"),
            tr("save.page.leave_yes"))

    def _ask_drop(self, title: str, yes: str) -> bool:
        n = len(self._doc.changes()) if self._doc is not None else 0
        if not n:
            return True
        window = self.window()
        if not window.isVisible() or window.isMinimized():
            # it hides or minimizes while the game runs
            window.show()
            window.setWindowState(
                window.windowState() & ~Qt.WindowState.WindowMinimized
                | Qt.WindowState.WindowActive)
            window.raise_()
            window.activateWindow()
        box = look.warn(MessageBox(
            title, trn("save.page.unsaved", n), window))
        box.yesButton.setText(yes)
        box.cancelButton.setText(tr("save.page.go_back"))
        try:
            return bool(box.exec())
        finally:
            box.deleteLater()

    # ── the items ──────────────────────────────────────────────────────

    def show_kind(self, kind: str) -> None:
        """One part of the save: the money, the bag, the storage, what is
        worn, the skills, the map, the people or the Journal."""
        self._editor.settle()
        if kind == WORN and self._wide:     # it is beside the bag
            kind = BAG
            if self._at[WORN] is not None:
                self._at[BAG] = None
        self._kind = kind
        # the storage is a part of the bag's
        of = self._kind_buttons[BAG if kind == STORAGE else kind]
        of.setChecked(True)
        self._tools.setVisible(kind in (*_PLACES, WORN))
        self._places.setVisible(kind in _PLACES)
        if kind in _PLACES:
            self._place_buttons[kind].setChecked(True)
        at = self.focusWidget()
        # what goes first: two of them side by side, even for a moment, would
        # push the window wider for good
        for part, on in sorted(((self._parts, kind not in _VIEWS),
                                (self._editor, kind not in _VIEWS),
                                (self._side, kind in _PLACES),
                                (self._worn, kind == WORN or
                                 kind == BAG and self._wide),
                                (self._skills, kind == SKILLS),
                                (self._map, kind == MAP),
                                (self._people, kind == PEOPLE),
                                (self._journal, kind == JOURNAL),
                                (self._everything, kind == EVERYTHING)),
                               key=lambda x: x[1]):
            if not on and at is not None and part.isAncestorOf(at):
                # or Qt gives it to the first button of the page
                of.setFocus()
            part.setVisible(on)
        self._reading = [k for k in self._reading
                         if self._readers[k].loading is not None]
        if kind in self._readers:
            if kind not in self._reading:
                self._reading.append(kind)
            self._readers[kind].waits = self._reading[0] != kind
        if kind == SKILLS:
            self._skills.show_skills(self._doc.skills, self._catalog)
        elif kind == MAP:
            self._map.show_map(self._doc, self._catalog)
        elif kind == PEOPLE:
            self._people.show_people(self._doc, self._catalog)
        elif kind == JOURNAL:
            self._journal.show_journal(self._doc, self._catalog)
        elif kind == EVERYTHING:
            self._everything.show_everything(self._doc, self._catalog)
        self._list.setAccessibleName(tr(_KINDS[kind]))
        self._add.setVisible(kind == BAG or kind == STORAGE
                             and not self._doc.storage_note)
        self._show_place()
        self._fill_list()
        self._show_item()

    def _entries(self) -> dict[str, list[D.Entry]]:
        """The rows of the lists that match the search."""
        doc, text = self._doc, self._search.text()
        leaves = {it.id for it in doc.making_room()}
        out: dict[str, list[D.Entry]] = {BAG: [], STORAGE: [], WORN: []}
        for it in doc.search(text, only_shown=True):
            can = {s.name for s in it.settings}
            shown = doc.shown(it)
            line = _LINES[(it.count > 1 or S.COUNT in can,
                           bool(it.refine or S.REFINE in can),
                           not can and not it.worn)]
            out[_kind_of(it)].append(Slot(
                D.ITEMS, _row(it.id), it.title, line and tr(
                    line, count=f"{it.count:,}", level=it.refine), it.key,
                tag=tr("save.page.tag_added") if it.added else
                tr("save.page.tag_moved") if it.moved else
                tr("save.page.tag_moves") if it.id in leaves else "",
                count=it.count, refine=it.refine, look=shown,
                said=", ".join(filter(None, (
                    shown.kind, shown.new and tr("save.page.slot_new"),
                    shown.unread and tr("save.page.slot_unread"))))))
        return out

    def _in_group(self, rows: list[D.Entry]) -> list[D.Entry]:
        """Those in the group that is looked at."""
        return rows if self._group == K.ALL else \
            [e for e in rows if self._group in e.look.tabs]

    def _choose_group(self, key: int) -> None:
        self._group = key
        self._groups.choose(key)
        self._group_name.setText(self._groups.name_of(key))
        self._fill_list()
        if self._list.current_key() is None:
            self._list.scrollToTop()

    def _part(self) -> str:
        """The part that the chosen thing is in: the worn gear can be beside
        the bag."""
        if self._wide and self._kind == BAG and self._at[BAG] is None \
                and self._at[WORN] is not None:
            return WORN
        return self._kind

    def _changed_rows(self) -> set[int]:
        """Worn things can't be changed, so only the others have any."""
        doc = self._doc
        if self._kind not in _PLACES:
            return set()
        return {_row(it.id) for it in (
            doc.bag if self._kind == BAG else doc.storage)
            if it.changed or it.moved}

    def _show_place(self) -> None:
        """How full the bag or the storage is, and what can move there."""
        doc, kind = self._doc, self._kind
        self._room.setVisible(kind in _PLACES)
        text = ""
        if kind == STORAGE:
            self._room.setText(_room_text(doc))
            text = size_button(doc)
        elif kind == BAG:
            self._room.setText(bag_text(doc))
            text = _bag_button(doc)
        self._size.setText(text)
        self._size.setVisible(bool(text))
        self._group_name.setText(self._groups.name_of(self._group))
        self._keys.setText(tr("save.page.key_items_number",
                              n=f"{len(doc.key_items):,}"))
        self._keys.setVisible(kind == BAG)
        row = self._at[kind]
        it = doc.item(_card_of(row)) if kind in _PLACES \
            and row is not None else None
        back = it is not None and it.moved
        self._move.setText(tr("save.page.move_back" if back
                              else "save.page.move_to_storage"))
        # not for what is worn or can only be looked at
        self._move.setVisible(back or self._part() == BAG and not (
            it is not None and it.only_shown))
        self._move.setEnabled(it is not None)
        self._show_free()
        self._fit_tools()                   # the buttons say something else

    def _fill_list(self) -> None:
        if self._doc is None:
            return
        lists = self._entries()
        looked = bool(self._search.text().strip())
        for kind, found in lists.items():
            n = len(found)
            if kind == BAG and not looked:      # as many as fill its slots
                n = sum(e.key < SPECIAL_ROW for e in found)
            for of in (self._kind_buttons, self._place_buttons):
                if kind in of:
                    of[kind].setText(tr(
                        "save.page.kind_with_number",
                        part=tr(_KINDS[kind]), n=f"{n:,}"))
        everywhere = lists.get(self._kind, [])
        rows = self._in_group(everywhere) if self._kind in _PLACES \
            else everywhere
        self._list.entries.show(rows, self._changed_rows())
        self._show_free()
        self._list.select(self._at[self._kind])
        if self._list.current_key() is None:
            self._list.scrollToTop()
        other = next((k for k in _PLACES if self._kind in _PLACES
                      and k != self._kind and lists[k]), "")
        arrows = self._doc.ammo
        lit = {e.key for e in lists[WORN]}
        if arrows is not None and _row(arrows.id) in {
                e.key for e in lists[BAG]}:
            lit.add(K.AMMO)
        text = "" if rows or self._kind == WORN and lit else (
            tr("save.page.nothing_here") if not looked else
            tr("save.page.no_such_name") if not other else
            tr("save.page.no_such_name_storage_has" if other == STORAGE
               else "save.page.no_such_name_bag_has",
               n=f"{len(lists[other]):,}"))
        if looked and len(everywhere) > len(rows):
            text = " ".join(filter(None, (
                "" if rows else tr("save.page.no_such_name"),
                tr("save.page.other_groups_have",
                   n=f"{len(everywhere) - len(rows):,}"))))
        if looked and self._wide and self._kind in _PLACES and lists[WORN]:
            # no button says it in a wide page
            text = " ".join(filter(None, (text, tr(
                "save.page.worn_has", n=f"{len(lists[WORN]):,}"))))
        self._found.setText(text)
        # the line below says it when there is no storage yet
        self._found.setVisible(bool(text) and not (
            self._kind == STORAGE and self._doc.storage_note))
        self._worn.title.setText(tr(_KINDS[WORN]))
        self._worn.show_gear(self._doc, self._catalog)
        self._worn.show_found(
            lit if looked else None,
            text if self._kind == WORN else "")

    def _take_first(self) -> None:
        if self._kind in _PLACES and self._list.entries.rowCount():
            self._list.setCurrentIndex(self._list.entries.index(0))
            self._list.setFocus()
        elif not self._worn.isHidden() and (self._search.text().strip()
                                            or self._kind == WORN):
            row = self._worn.first_found()
            if row is not None:
                self._choose_worn(row)
                self._worn.take_focus()

    def _choose(self, row: int) -> None:
        if self._at[self._kind] != row:
            self._editor.settle()
            self._at[self._kind] = row
            self._show_item()

    def _choose_worn(self, row: int | None) -> None:
        """Something worn, ``K.AMMO`` for the arrows, or None: the slot is
        empty."""
        self._editor.settle()
        if self._kind == BAG:
            self._at[BAG] = None
            self._list.select(None)
        self._at[WORN] = row
        if row is not None:
            self._show_item()
            return
        self._show_place()
        self._editor.dress(None)
        self._editor.show_hint(self._worn.said())

    def _card(self) -> str:
        """The engine's id of what is shown in the details."""
        part = self._part()
        row = self._at[part]
        if row is None:
            return ""
        if part == WORN and row == K.AMMO:  # they lie in the bag
            arrows = self._doc.ammo
            return arrows.id if arrows is not None else ""
        return f"{WORN}/{row}" if part == WORN else _card_of(row)

    def _model(self) -> D.RecordModel | None:
        """What is chosen, as the mod maker shows an item."""
        doc, card = self._doc, self._card()
        notes: tuple[str, ...] = ()
        more: tuple[D.Section, ...] = ()
        if not card:
            return None
        row = MONEY_ROW if card == S.MONEY else _row(card)
        if row == MONEY_ROW:
            title, key, settings = tr("save.page.kind_money"), S.COPPER, ()
            about, note = tr("save.page.in_bag"), doc.money_note
            if doc.money is not None:
                settings = _coins(doc.money)
                slots, stack = doc.money_slots()
                if slots > 1:
                    notes = (tr("save.page.money_slots", slots=f"{slots:,}",
                                silver=f"{stack // 100:,}"),)
            more = (place := _place_section(doc), _stock_section(
                doc, self._no_items and self.game()[0] is not None))
            self._camp_titles.add(place.title)
        else:
            it = doc.item(card)
            title, key, note = it.title, it.key, it.note
            if it.worn or it.only_shown:    # in the language of now
                note = tr("save.save.item_worn" if it.worn else
                          "save.save.item_only_shown")
            about = tr("save.page.wearing_this" if it.worn else
                       "save.page.in_storage" if it.stored else
                       "save.page.special_good"
                       if it.only_shown == K.SPECIAL_GOODS else
                       "save.page.key_item" if it.only_shown else
                       "save.page.in_bag")
            if it.moved:
                about = tr("save.page.moves_to_storage")
            elif it.id in {x.id for x in doc.making_room()}:
                about = tr("save.page.moves_for_rewards")
            if it.added:
                about = tr("save.page.new_in_storage" if it.stored else
                           "save.page.new_in_bag")
                note = "" if it.settings else \
                    tr("save.page.nothing_to_choose")
                notes = (it.about,) if it.about else ()
            shown = doc.shown(it)
            if shown.colour != K.KEY and not shown.unread \
                    and (told := K.describe(self._catalog, it.key)):
                notes = (*notes, told)
            settings = tuple(replace(s, hint=" ".join(filter(None, (tr(
                _HINTS[s.name], lowest=s.lo, highest=f"{s.hi:,}"),
                # the engine's own is about the slots it takes
                s.name == S.COUNT and shown.slots > 1
                and (s.changed or it.added) and s.hint))))
                for s in it.settings)
            if self._no_items and not it.worn:
                note = tr("save.page.only_money_now")
        shows = D.Card(D.ITEM_CARD, title, settings=settings)
        return D.RecordModel(
            D.ITEMS, row, title, about,
            (D.Section(note or tr("save.page.can_change"), (shows,)), *more),
            item_key=key, notes=notes)

    def _show_item(self) -> None:
        self._show_place()
        self._worn.select(self._at[WORN] if self._part() == WORN else None)
        m = self._model()
        self._dress()
        if m is None:
            self._editor.show_hint(tr("save.page.pick_something"))
        else:
            self._editor.show_record(m, {})

    def _dress(self) -> None:
        it = self._doc.item(self._card())
        self._editor.dress(self._doc.shown(it) if it is not None else None)

    # ── changing ───────────────────────────────────────────────────────

    def _on_text(self, card: str, name: str, text: str) -> None:
        s = self._model().setting(card, name)
        self._edit(s, lambda: D.parse_text(s, text))

    def _on_step(self, card: str, name: str, n: int) -> None:
        self._editor.settle()
        s = self._model().setting(card, name)
        self._edit(s, lambda: max(s.lo, min(s.hi, s.value + n * s.step)))

    def _edit(self, s: D.Setting, new: Callable[[], int]) -> None:
        self._say("")
        try:
            card, name, value = self._card(), s.name, new()
            if name in (SILVER, COPPER):
                silver, copper = divmod(self._doc.money.value, 100)
                value = value * 100 + copper if name == SILVER \
                    else silver * 100 + value
                name = S.MONEY
            elif name.startswith(U.CARD):
                card, name = name, S.COUNT
            self._doc.set(card, name, value)
        except (D.MakerError, S.SaveProblem) as e:
            self._say(str(e), "bad")
        self._after_edit()

    def _after_edit(self) -> None:
        """Bring everything on screen in step with the changes."""
        now = self._doc.changes()
        self._camp_said = self._camp_said and self._doc.moves_camp
        n = len(now)
        self._count.setText(_changes(n) if n else tr("save.page.no_changes"))
        mark(self._count, "mm", "count" if n else "dim")
        self._see.setEnabled(n > 0 or not self._changes.isHidden())
        self._discard.setEnabled(n > 0)
        self._save.setEnabled(n > 0)
        for kind in _PLACES:
            at = self._at[kind]
            it = self._doc.item(_card_of(at)) if at is not None else None
            if at is not None and (it is None or _kind_of(it) != kind):
                self._at[kind] = None       # it was undone, or moved
                self._show_item()
        if self._at[WORN] == K.AMMO and self._doc.ammo is None:
            self._at[WORN] = None
            self._show_item()
        self._show_place()
        rows = self._entries().get(self._kind, [])
        if self._kind in _PLACES:
            rows = self._in_group(rows)
        self._worn.show_gear(self._doc, self._catalog)  # its arrows
        if [e.key for e in rows] != self._list.entries.keys():
            self._fill_list()
        self._list.entries.renew(rows)
        self._list.entries.set_changed(self._changed_rows())
        m = self._model()
        shown = self._editor.model
        if m is not None and shown is not None and \
                (m.key, m.internal) != (shown.key, shown.internal):
            self._show_item()               # it moves now, or no more
        elif m is not None:
            self._dress()
            self._editor.refresh(m, {})
        if self._kind == SKILLS:
            self._skills.refresh()
        elif self._kind == MAP:
            self._map.refresh()
        elif self._kind == PEOPLE:
            self._people.refresh()
        elif self._kind == JOURNAL:
            self._journal.refresh()
        elif self._kind == EVERYTHING:
            self._everything.refresh()
        if not self._changes.isHidden():
            self._list_changes(now)
        if went := self._doc.went():
            self._say(went, "label")

    def _on_completed(self, before: tuple) -> None:
        """All that can be completed was put in the changes."""
        self._put_back = before
        self._kind_buttons[EVERYTHING].setFocus()   # its button is off now
        self._after_edit()
        said = tr("save.page.all_in_changes")
        self._say(f"{said} {self._new_place()}".rstrip(), "good",
                  tr("save.page.take_back"), self._take_back)

    def _take_back(self) -> None:
        self._doc.bring_back(self._put_back)
        self._after_edit()
        self._say(tr("save.page.changes_as_before"), "label")

    def go_to_camp(self) -> None:
        """Put the character in the camp, or take that back."""
        self._editor.settle()
        on = not self._doc.goes_to_camp
        try:
            self._doc.go_to_camp(on)
        except S.SaveProblem as e:
            self._say(str(e), "bad")
            return
        self._after_edit()
        if on:
            city = self._doc.camp_place.spot is L.CITY
            self._say(tr("save.page.goes_to_camp_city" if city else
                         "save.page.goes_to_camp_hill"),
                      "good", tr("save.page.take_back"), self.go_to_camp)
        else:
            self._say(tr("save.page.character_not_moved"), "label")

    def _on_told(self, text: str) -> None:
        """Something was done in the Journal."""
        moves = self._new_place()
        if moves and not self._doc.goes_to_camp \
                and not self._doc.why_not_go():
            self._say(f"{text} {moves}", "good",
                      tr("save.page.move_character"),
                      self.go_to_camp)
        else:
            self._say(f"{text} {moves}".rstrip())

    def _new_place(self) -> str:
        """That the changes move the camp, said once, or ""."""
        moves = self._doc.moves_camp
        said, self._camp_said = self._camp_said, moves
        if not moves or said:
            return ""
        return tr("save.page.camp_moves_city"
                  if self._doc.camp_place.spot is L.CITY else
                  "save.page.camp_moves_hill")

    def fill_camp(self) -> None:
        """Fill up the camp's resources."""
        self._editor.settle()
        was = {card: s.value for card, s in self._doc.stock.items()}
        self._doc.fill_stock()
        self._kind_buttons[self._kind].setFocus()   # the button is off now
        self._after_edit()
        self._say(tr("save.page.filled"), "good",
                  tr("save.page.take_back"), lambda: self._unfill(was))

    def _unfill(self, was: dict[str, int]) -> None:
        """Only these, as something else may have been changed since."""
        for card, n in was.items():
            self._doc.set(card, S.COUNT, n)
        self._after_edit()
        self._say(tr("save.page.resources_as_before"), "label")

    def _on_renamed(self) -> None:
        """The Journal's switch was turned."""
        if self._doc is not None and not self._changes.isHidden():
            self._list_changes(self._doc.changes())

    # ── adding an item ─────────────────────────────────────────────────

    def add_item(self) -> None:
        """Ask which one, after reading what can be added if need be."""
        doc, cat = self._doc, self._catalog
        if self._tasks or doc is None:
            return
        self._editor.settle()
        why = tr("save.page.cant_add_unread") if self._no_items \
            else doc.cant_add()
        if why:
            self._say(why, "bad")
            return
        self._say("")
        self._adding = _PLACES.get(self._kind, I.BAG)
        if I.known_offers(cat) is not None:
            self._pick_item()
            return
        self._say(tr("save.page.reading_offers"), "label")
        self._working.show()
        self._working.start()
        self._run(lambda _t: doc.read_offers(), self._offers_read)

    def _offers_read(self, task: Task) -> None:
        self._after_edit()                  # Save is off without changes
        if task.error is not None:
            if isinstance(task.error, D.MakerError):
                self._say(str(task.error), "bad")
            else:
                self._failed(task.error, tr("save.page.offers_not_read"))
            return
        self._say("")
        QTimer.singleShot(0, self, self._pick_item)

    def _pick_item(self) -> None:
        if self._doc is None or self._tasks or self._closed:
            return
        picker = AddPicker(self._doc, self._catalog, self._pictures,
                           self.window(), self._adding)
        try:
            picker.exec()
            card = picker.card
        finally:
            picker.deleteLater()            # the window would keep it
        # the button lost it while the worker was at it
        (self._list if card else self._add).setFocus()
        if card:
            self._go_to(card)
            self._after_edit()
            it = self._doc.item(card)
            self._say(tr("save.page.added_to_storage" if it.stored else
                         "save.page.added_to_bag", item=it.title))

    def move_item(self) -> None:
        """Move what is chosen to the storage, or take that back."""
        self._editor.settle()
        card = self._card()
        it = self._doc.item(card)
        if it is None:
            return
        try:
            if it.moved:
                self._doc.undo(f"{card}|{S.MOVED}")
            else:
                self._doc.move(card)
        except S.SaveProblem as e:
            self._say(str(e), "bad")
            return
        self._list.setFocus()
        self._after_edit()
        self._say(tr("save.page.stays_in_bag" if it.moved else
                     "save.page.goes_to_storage", item=it.title),
                  "label" if it.moved else "good")

    def change_size(self) -> None:
        """Give the storage all its slots, take that back, or only out of the
        changes."""
        doc = self._doc
        self._editor.settle()
        now = doc.camp_change
        full = not doc.camp_is_mine if now is None else not now
        if now is None:
            if why := doc.why_not_full() if full else doc.why_not_small():
                self._say(why, "bad")
                return
            box = CampDialog(doc, full, "", self.window())
            try:
                if not box.exec():
                    return
            finally:
                box.deleteLater()
        try:
            doc.set_camp(full)
        except S.SaveProblem as e:
            self._say(str(e), "bad")
            return
        self._after_edit()
        slots = f"{doc.storage_next:,}"
        if now is not None:
            self._say(tr("save.page.storage_stays", n=slots), "label")
        elif full:
            self._say(tr("save.page.storage_grows", n=slots))
        else:
            self._say(tr("save.page.storage_goes_back", n=slots))

    def change_bag(self) -> None:
        """Ask how big the bag is to be. For more than the game gives, CDUMM's
        list gets the mod that goes with it first."""
        doc = self._doc
        self._editor.settle()
        if self._tasks:
            return
        try:
            box = BagDialog(doc, self._no_mod(), self.window())
        except S.SaveProblem as e:
            self._say(str(e), "bad")
            return
        try:
            if not box.exec():
                return
            slots = box.slots
        finally:
            box.deleteLater()
        if slots <= doc.bag_most or slots == doc.bag_size:
            self._set_bag(slots)
            return
        if why := self._no_mod():       # it may be another moment by now
            self._say(why, "bad")
            return
        game, (db, deltas) = self.game()[0], self.mods()
        self.making.emit(True)
        self._write(
            tr("save.page.adding_mod", mod=B.MOD_NAME),
            lambda _t: B.make_mod_in_worker(game, db_path=db,
                                            deltas_dir=deltas),
            lambda task: self._mod_there(task, slots))

    def _no_mod(self) -> str:
        """Why CDUMM can't add a mod to its list right now, or ""."""
        game = self.game()[0]
        if game is None or not all(self.mods()):
            return tr("save.page.mod_needs_folder")
        if install_blocker(game):
            return tr("save.page.mod_not_on_mac")
        return self.busy()

    def _mod_there(self, task: Task, slots: int) -> None:
        self.making.emit(False)
        if task.error is not None:
            self._after_edit()          # Save is off without changes
            if isinstance(task.error, D.MakerError):
                self._say(str(task.error), "bad")
            else:
                self._failed(task.error, tr("save.page.mod_failed"))
            return
        got: B.BagMod = task.result
        self._bag_mod = got.name
        if got.new:
            self.mod_made.emit()
        self._set_bag(slots, got)

    def _set_bag(self, slots: int, mod: B.BagMod | None = None) -> None:
        doc, needed = self._doc, self._doc.bag_needs_mod
        try:
            doc.set_bag_size(slots)
        except (S.SaveProblem, D.MakerError) as e:
            self._after_edit()
            self._say(str(e), "bad")
            return
        self._after_edit()
        left, n = self._mod_left(needed), f"{slots:,}"
        if not doc.bag_change:
            self._say(tr("save.page.bag_stays", n=n) + left, "label")
        elif mod is None:
            self._say(tr("save.page.bag_grows", n=n) + left)
        else:
            self._say(
                tr("save.page.bag_grows_mod_on" if mod.enabled else
                   "save.page.bag_grows_mod_off", n=n, mod=mod.name),
                "good", tr("save.page.go_to_mods"), self.open_mods.emit)

    def _mod_left(self, needed: bool) -> str:
        """What to add when the bag was to need the mod (``needed``) and does
        no more: the mod is still in the list."""
        if not needed or self._doc.bag_needs_mod:
            return ""
        return " " + tr("save.page.mod_left", mod=self._bag_mod)

    # ── the list of changes ────────────────────────────────────────────

    def _show_changes(self, on: bool) -> None:
        self._editor.settle()
        self._changes.setVisible(on)
        self._see.setText(tr("save.page.hide_changes" if on else
                             "save.page.show_changes"))
        self._after_edit()

    def _list_changes(self, now: list[S.Change]) -> None:
        _clear(self._lines)
        for c in now:
            line = ChangeLine()
            line.show_change(c.text, "")
            line.undo.clicked.connect(
                lambda _x=False, i=c.id: self._undo(i))
            line.undo.setVisible(not c.follows)
            line.go.clicked.connect(
                lambda _x=False, card=c.card: self._go_to(card))
            self._lines.addWidget(line)
            line.show()                     # or it has no height yet, below
        self._fit_changes()

    def _fit_changes(self) -> None:
        if self._changes.isHidden():
            return
        w = max(200, self.width() - 70)
        h = sum(self._lines.itemAt(i).widget().height_at(w)
                + self._lines.spacing() for i in range(self._lines.count()))
        # what the rest of the page can spare
        self._bar.layout().activate()
        free = self.height() + self._changes.minimumHeight() \
            - self.layout().minimumSize().height()
        if not self._said_row.isHidden():   # the lines after its first
            free -= max(0, self._said_row.heightForWidth(
                self._edits.width()) - self._said_row.minimumSizeHint(
                ).height())
        # in a low window the lists above need some of it
        room = max(64, min(170, self.height() // 4,
                           (self.height() - 400) // 3))
        high = min(room, h + 2, max(_ONE_LINE, free))
        if high != self._changes.high:
            self._changes.set_high(high)

    def _undo(self, change: str) -> None:
        self._say("")
        def count() -> int:
            # what only follows from others needn't be told
            return sum(not c.follows for c in self._doc.changes())
        n, needed = count(), self._doc.bag_needs_mod
        try:
            self._doc.undo(change)
        except S.SaveProblem as e:
            self._say(str(e), "bad")
            return
        more = n - count() - 1
        said = trn("save.page.undone_too", more) if more > 0 else ""
        if said := " ".join(filter(None, (
                said, self._doc.went(), self._mod_left(needed).strip()))):
            self._say(said, "label")
        self._after_edit()

    def _go_to(self, card: str) -> None:
        """Show what a change is on: the money, the camp and its resources,
        the bag's size, a skill, the map, somebody, the Journal, or something
        in the bag or the storage."""
        if kind := {S.MONEY: MONEY, L.CARD: MONEY, C.CARD: STORAGE,
                    B.CARD: BAG}.get(card):
            self.show_kind(kind)
            if card == L.CARD:
                self._editor.go_to(tr(PLACE))
            return
        if card.startswith(U.CARD):
            self.show_kind(MONEY)
            self._editor.go_to(f"{D.ITEM_CARD}/{card}")
            return
        if card.startswith(T.CARD):
            self.show_kind(SKILLS)
            self._skills.show_change(card)
            return
        if card.startswith(M.CARD):
            self.show_kind(MAP)
            self._map.go_to(card)
            return
        if card.startswith(P.CARD):
            self.show_kind(PEOPLE)
            self._people.go_to(card)
            return
        if card.startswith(N.CARD):
            self.show_kind(JOURNAL)
            self._journal.go_to(card)
            return
        it = self._doc.item(card)
        kind = _kind_of(it) if it is not None else BAG
        if it is not None:
            self._at[kind] = _row(card)
            if self._group not in (K.ALL, *self._doc.shown(it).tabs):
                self._group = K.ALL
                self._groups.choose(K.ALL)
                self._show_place()
                self._fill_list()
        if self._kind != kind or it is not None and \
                self._list.entries.index_of(self._at[kind]).row() < 0:
            self._search.clear()
        self.show_kind(kind)

    def discard(self) -> None:
        self._editor.settle()
        needed = self._doc.bag_needs_mod
        self._put_back = self._doc.discard()
        self._after_edit()
        self._show_item()                   # a number that wasn't taken too
        said = tr("save.page.discarded")
        self._say(said + self._mod_left(needed), "label",
                  tr("save.page.bring_back"), self._bring_back)

    def _bring_back(self) -> None:
        self._doc.bring_back(self._put_back)
        self._say(tr("save.page.changes_back"))
        self._after_edit()

    # ── saving ─────────────────────────────────────────────────────────

    def save(self) -> None:
        doc = self._doc
        bad = self._editor.finish_typing()
        if bad:
            self._say(tr("save.page.fix_first", field=bad), "bad")
            return
        if not doc.changes():
            return
        names = self._journal.hold_names()  # nobody waits for those
        reading = {k: t for k, v in self._readers.items()
                   if (t := v.loading) is not None and t not in names}
        waits = [t.over for t in (*reading.values(), *names)]
        text = tr("save.page.saving")

        def work(task: Task) -> tuple[S.OpenSave, S.Backup]:
            # not two at the game's files
            for over in waits:
                over.wait()
            if reading:
                task.progress.emit(0, text)
            return S.save(doc)
        self._write(
            tr("save.page.saving_waits",
               what=_joined("save.page.and_joined",
                            [tr(_WAITED[k]) for k in reading]))
            if reading else text, work, self._saved)
        self._tasks[0].progress.connect(self._goes_on)

    def _goes_on(self, _n: int, text: str) -> None:
        if self._writing:
            self._say(text, "label")

    def _saved(self, task: Task) -> None:
        e = task.error
        if e is not None:
            self._journal.go_on_with_names()
        if isinstance(e, S.SaveChanged):
            self._failed(e, "", tr("save.page.open_again"), self._open_again)
            return
        if e is not None:
            self._failed(e, tr("save.page.save_failed"))
            return
        places = {kind: self._doc.place_of(_card_of(at)) for kind in _PLACES
                  if (at := self._at[kind]) is not None
                  and at < SPECIAL_ROW}     # those stay as they are
        self._map.saved(self._doc)
        mod = self._doc.bag_change and self._doc.bag_needs_mod
        self._doc, _backup = task.result
        self._put_back = None
        for kind, at in places.items():     # places move up for a new item
            card = self._doc.in_slot(*at) \
                if at is not None and at[1] == _PLACES[kind] else None
            self._at[kind] = _row(card) if card else None
        self.show_kind(self._kind)
        self._journal.go_on_with_names()
        self._show_changes(False)
        said = [tr("save.page.saved_in", slot=self._doc.slot.label),
                tr("save.page.find_it_in_game"), tr(_STEAM)]
        if mod:
            said.insert(1, tr("save.page.mod_must_be_on", mod=self._bag_mod))
        self._say(" ".join(said), "good", tr("save.page.show_backups"),
                  self._backups_of_open)

    def _open_again(self) -> None:
        if self._ask_drop(tr("save.page.open_again_ask"),
                          tr("save.page.open_again")):
            slot, self._doc = self._doc.slot, None
            self.open_save(slot)

    # ── backups ────────────────────────────────────────────────────────

    def _backups_of_open(self) -> None:
        if self._may_leave():
            self.show_backups(self._doc.slot)

    def show_backups(self, slot: S.Slot) -> None:
        if self._tasks or self._closed:
            return
        self._doc, self._slot = None, slot
        self._say("")
        self._wait_text(tr("save.page.looking_for_backups"))
        self._run(lambda _t: S.list_backups(slot), self._found_backups)

    def _found_backups(self, task: Task) -> None:
        if task.error is not None:
            _log("backups not listed", task.error)
            self._state(tr("save.page.backups_not_listed"),
                        tr("save.page.backups_not_listed_text"))
            return
        self._show_backups(task.result)

    def _show_backups(self, got: list[S.Backup]) -> None:
        self._kept_title.setText(
            tr("save.page.backups_of_slot", slot=self._slot.label))
        self._kept_text.setText(
            tr("save.page.backups_about" if got else
               "save.page.no_backups"))
        _clear(self._kept)
        for b in got:
            row = _BackupRow(b)
            row.restore.clicked.connect(
                lambda _c=False, b=b: self.restore(b))
            self._kept.addWidget(row)
        self._go(BACKUPS)

    def restore(self, backup: S.Backup) -> None:
        slot = self._slot

        def work(_t: Task) -> list[S.Backup]:
            S.restore(slot, backup)
            return S.list_backups(slot)
        self._write(tr("save.page.restoring"), work,
                    lambda task: self._restored(task, backup))

    def _restored(self, task: Task, backup: S.Backup) -> None:
        if task.error is not None:
            self._failed(task.error, tr("save.page.restore_failed"))
            return
        self._show_backups(task.result)
        slot = self._slot
        said = tr("save.page.restored", when=_when(backup.made))
        self._say(f"{said} {tr(_STEAM)}", "good",
                  tr("save.page.open_this_save"), lambda: self.open_save(slot))

    # ── messages ───────────────────────────────────────────────────────

    def _say(self, text: str, kind: str = "good", more: str = "",
             do: Callable[[], None] | None = None) -> None:
        self._said.setText(text)
        self._said.setAccessibleName(text)
        mark(self._said, "mm", kind)
        # no wider than its words, so the button is beside them
        self._said.setMaximumWidth(
            self._said.fontMetrics().horizontalAdvance(text) + 8)
        self._said_button.setText(more)
        self._said_button.setVisible(bool(more))
        self._said_do = do or (lambda: None)
        self._said_row.setVisible(bool(text))
        self._fit_bar()
        self._fit_changes()


# ── pieces ─────────────────────────────────────────────────────────────


def _when(d: datetime | None) -> str:
    return tr("save.page.date", day=d.day,
              month=tr(_MONTHS[d.month - 1]), year=f"{d:%Y}",
              time=f"{d:%H:%M}") if d is not None else ""


def _joined(joiner: str, texts: list[str]) -> str:
    """The texts as one, with the key of what goes between two of them."""
    out = texts[0] if texts else ""
    for text in texts[1:]:
        out = tr(joiner, first=out, last=text)
    return out


def _room_text(doc: S.OpenSave) -> str:
    """How full the storage is, and how big it can get."""
    if doc.storage_note:
        return doc.storage_note
    size, fills = doc.storage_size, doc.storage_fills
    used = {"used": f"{doc.storage_used:,}", "size": f"{size:,}"}
    n = len(doc.making_room())
    text = trn("save.page.room_used_moves", n, **used) if n else \
        tr("save.page.room_used", **used)
    more = ""
    if doc.camp_change is not None:
        more = tr("save.page.room_grows" if doc.camp_change else
                  "save.page.room_next", n=f"{doc.storage_next:,}")
    elif doc.camp_doubt:
        more = doc.camp_doubt
        if fills < size:
            more += " " + tr("save.page.room_until_then", n=f"{fills:,}")
    elif fills < size:
        more = tr("save.page.room_fills", n=f"{fills:,}")
    elif size < C.FULL_SIZE and (why := doc.why_not_full()):
        more = tr("save.page.room_can_have", n=f"{C.FULL_SIZE:,}") + f" {why}"
    return tr("save.page.room_and_more", room=text, more=more) if more else text


def _bag_button(doc: S.OpenSave) -> str:
    """What the button for the size of the bag says, or "" when there is
    nothing to choose."""
    try:
        doc.bag_setting()
    except S.SaveProblem:
        return ""
    return tr("save.page.change_bag_size")


def _changes(n: int) -> str:
    return trn("save.page.changes", n)


def _row(card: str) -> int:
    """The row of an item (``SavedItem.id``)."""
    kind, _, n = card.partition("/")
    return MONEY_ROW - int(n) if kind == "new" else int(n) + {
        "store": STORE_ROW, "special": SPECIAL_ROW, "key": KEY_ROW
        }.get(kind, 0)


def _card_of(row: int) -> str:
    """:func:`_row` the other way round for what isn't worn, and the money's
    own."""
    return S.MONEY if row == MONEY_ROW else \
        f"new/{MONEY_ROW - row}" if row < 0 else \
        f"bag/{row}" if row < STORE_ROW else \
        f"store/{row - STORE_ROW}" if row < SPECIAL_ROW else \
        f"special/{row - SPECIAL_ROW}" if row < KEY_ROW else \
        f"key/{row - KEY_ROW}"


def _kind_of(it: S.SavedItem) -> str:
    """The part of the page that something is in."""
    return WORN if it.worn else STORAGE if it.stored else BAG


def _log(what: str, e: Exception) -> None:
    """Where an error came from. Not its text, which can hold a path."""
    tb = e.__traceback__
    while tb is not None and tb.tb_next is not None:
        tb = tb.tb_next
    at = f"{Path(tb.tb_frame.f_code.co_filename).name}:{tb.tb_lineno}" \
        if tb is not None else "?"
    logger.warning("save editor: %s: %s at %s", what, type(e).__name__, at)


def _coins(money: D.Setting) -> tuple[D.Setting, D.Setting]:
    """The money as Silver, and the Copper left over."""
    silver, copper = divmod(money.value, 100)
    was_silver, was_copper = divmod(money.original, 100)
    most_silver, most_copper = (money.hi - copper) // 100, \
        min(99, money.hi - silver * 100)
    # each leaves less room for the other near the limit: say so
    most = S.money_text(money.hi)
    return (
        D.Setting(SILVER, tr("save.page.silver"), silver, was_silver, 0,
                  most_silver,
                  hint=tr("save.page.money_most", most=most)
                  if most_silver == money.hi // 100 else
                  tr("save.page.money_most_lower_copper", most=most,
                     copper=money.hi % 100)),
        D.Setting(COPPER, tr("save.page.copper"), copper, was_copper, 0,
                  most_copper,
                  hint=money.hint if most_copper == 99 else
                  tr("save.page.money_most_lower_silver", most=most)))


def _place_section(doc: S.OpenSave) -> D.Section:
    """Where the camp is, under the money."""
    there = doc.camp_place.spot is not None
    return D.Section(
        tr(PLACE), (), notes=place_texts(doc),
        button=place_button(doc) if there else "",
        button_on=doc.goes_to_camp or not doc.why_not_go())


def _stock_section(doc: S.OpenSave, unread: bool) -> D.Section:
    """The camp's resources under the money. ``unread``: there is a game, but
    its items couldn't be read."""
    title = tr("save.page.camp_resources")
    if doc.stock_note:
        return D.Section(title, (), notes=(
            tr("save.page.resources_unread") if unread
            else doc.stock_note,))
    card = D.Card(STOCK, title, settings=tuple(
        replace(s, name=of) for of, s in doc.stock.items()))
    return D.Section(title, (card,), notes=(
        tr("save.page.resources_not_crates"),
        *(tr("save.page.resource_missing", name=name, why=why)
          for name, why in doc.stock_missing)),
        button=tr("save.page.fill_all"), button_on=not doc.stock_full)


def _clear(col: QVBoxLayout) -> None:
    while col.count():
        w = col.takeAt(0).widget()
        w.hide()
        w.deleteLater()


class _Pages(QStackedWidget):
    """The pages have all that the bar below leaves. Its list of changes
    would get no more than one line if they said what they'd like."""

    def sizeHint(self) -> QSize:
        return self.minimumSizeHint()

    def hasHeightForWidth(self) -> bool:
        return False


class _Parts(QWidget):
    """The worn gear, the details and the slots, next to each other. It
    gives each its width itself: with widths of their own they would hold
    the window open while it gets narrower."""

    #: between two of them, where a line is
    _GAP = 25

    def __init__(self, worn: QWidget, details: QWidget, slots: QWidget):
        super().__init__()
        self._worn, self._details, self._slots = worn, details, slots
        self._lines: list[int] = []
        for w in (worn, details, slots):
            w.setParent(self)

    def _ends(self) -> tuple[int, int]:
        """What stays free before the first and after the last one. The page
        has a margin on the left in every language."""
        return (22, 0) if self.isRightToLeft() else (0, 14)

    def _widths(self) -> list[tuple[QWidget, int]]:
        room = self.width() - sum(self._ends())
        worn, slots = (not w.isHidden() for w in (self._worn, self._slots))
        out = [(self._details, 0)]
        if slots:
            # six of the game's slots, and the details get what they need
            wide = max(456, min(700, room * (39 if worn else 50) // 100))
            out.append((self._slots, max(230, min(wide, room - 310))))
        if worn:
            out.insert(0, (self._worn, max(230, min(
                room * (28 if slots else 48) // 100, 440, room - 310))))
        rest = room - sum(w for _p, w in out) - self._GAP * (len(out) - 1)
        return [(p, w or max(200, rest)) for p, w in out]

    def place(self) -> None:
        self._lines = []
        parts_, (x, _end) = self._widths(), self._ends()
        if len(parts_) == 1:                # its bar is at the edge
            x, parts_ = 0, [(self._details, self.width())]
        for n, (part, wide) in enumerate(parts_):
            if n:
                self._lines.append(x - self._GAP // 2 - 1)
            part.setGeometry(QStyle.visualRect(
                self.layoutDirection(), self.rect(),
                QRect(x, 0, wide, self.height())))
            x += wide + self._GAP
        self.update()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.place()

    def event(self, e: QEvent) -> bool:
        if e.type() in (QEvent.Type.LayoutRequest,
                        QEvent.Type.LayoutDirectionChange):
            self.updateGeometry()
            self.place()
        return super().event(e)

    def paintEvent(self, _e) -> None:
        p = QPainter(self)
        colour = QColor(colours()["line"])
        for x in self._lines:
            p.fillRect(QStyle.visualRect(
                self.layoutDirection(), self.rect(),
                QRect(x, 0, 1, self.height())), colour)
        p.end()

    def minimumSizeHint(self) -> QSize:
        return QSize(560, max((w.minimumSizeHint().height() for w in (
            self._worn, self._details, self._slots) if not w.isHidden()),
            default=0))

    def sizeHint(self) -> QSize:
        return self.minimumSizeHint()


class _ChangeList(SmoothScrollArea):
    """As high as it is told to be, but the window needn't grow for it."""

    high = 0

    def set_high(self, high: int) -> None:
        self.high = high
        self.setMinimumHeight(min(high, _ONE_LINE))
        self.setMaximumHeight(high)
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        return QSize(super().sizeHint().width(), self.high)


class _RoomText(SmoothScrollArea):
    """How full a place is: all of it when the window has the room, else its
    start, and the rest to scroll to."""

    def __init__(self):
        super().__init__()
        self._label = label("", "dim", 12, wrap=True)
        self._label.setAlignment(Qt.AlignmentFlag.AlignTop)
        _scrolling((0, 0, 0, 0), self)[1].addWidget(self._label)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def text(self) -> str:
        return self._label.text()

    def setText(self, text: str) -> None:
        if text != self.text():
            self._label.setText(text)
            self.verticalScrollBar().setValue(0)
        self._fit()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def _fit(self) -> None:
        high = self._label.heightForWidth(self.width())
        self.setMinimumHeight(min(
            high, 3 * self._label.fontMetrics().lineSpacing()))
        self.setMaximumHeight(high)
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        return QSize(0, self.maximumHeight())


def _scrolling(margins: tuple[int, int, int, int] = (36, 14, 22, 22),
               area: SmoothScrollArea | None = None
               ) -> tuple[SmoothScrollArea, QVBoxLayout]:
    area = area or SmoothScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(
        Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    inner = QWidget()
    inner.setObjectName("saveEditorInner")
    col = QVBoxLayout(inner)
    col.setContentsMargins(*margins)
    col.setSpacing(0)
    area.setWidget(inner)
    area.enableTransparentBackground()
    inner.setStyleSheet("#saveEditorInner { background: transparent; }")
    return area, col


class AddPicker(ItemPicker):
    """The mod maker's picker, with the count or refine level to choose.
    ``card`` is the engine's id of what was added, "" when nothing was.
    Add is off while the chosen item can't be added, and the reason shows."""

    _choice: QWidget | None = None          # until it is built

    def __init__(self, doc: S.OpenSave, catalog: D.Catalog,
                 pictures: Pictures, parent: QWidget, place: int = I.BAG):
        known = I.offers(catalog)
        whys = doc.read_offers(place)
        self._full = doc.no_room(place)
        self._place = place
        chest = place == R.STORAGE
        same: dict[str, list[int]] = {}
        for e in catalog.entries(D.ITEMS):
            if whys.get(e.key) == "":
                same.setdefault(e.title, []).append(e.key)

        def line(e: D.Entry) -> str:
            o = known.items[e.key]
            text = tr("save.page.add_stack", n=f"{o.stack:,}") \
                if o.stack > 1 else \
                tr("save.page.add_refine", level=o.level,
                   most=o.refine) if o.refine else \
                tr("save.page.add_single")
            if o.warning:
                text = tr("save.page.add_careful", why=o.careful,
                          line=text)
            elif o.origin:
                text = tr("save.page.add_origin", line=text,
                          origin=o.origin.rstrip(".\u3002"))
            twins = same[e.title]
            return text if len(twins) == 1 else \
                tr("save.page.add_twin", i=twins.index(e.key) + 1,
                   n=len(twins), line=text)

        def find(text: str) -> list[D.Entry]:
            """The ones that can be added, then the others, of both the
            item with just that name first."""
            wanted, words = text.strip().casefold(), text.casefold().split()
            # only by the name that shows, so also none without one
            got = [e for e in catalog.search(D.ITEMS, text)
                   if catalog.is_named(e.key)
                   and all(w in e.title.casefold() for w in words)]
            out = [replace(e, internal=line(e)) for e in got
                   if whys.get(e.key) == ""]
            out.sort(key=lambda e: bool(known.items[e.key].warning))
            if wanted and not self._only.isChecked():
                no = tr("save.page.cant_be_added")
                out += [replace(e, internal=f"{no} {whys[e.key]}")
                        for e in got if whys.get(e.key)]
                out.sort(key=lambda e: (bool(whys[e.key]),
                                        e.title.casefold() != wanted))
            return out
        self._doc = doc
        self.card = ""
        self._only = CheckBox(tr("save.page.only_addable"))
        super().__init__(
            catalog, pictures,
            tr("save.page.add_to_storage_about" if chest else
               "save.page.add_to_bag_about"),
            lambda key: self._put_in(key), parent, find)
        if self._full:
            more = tr("save.page.full_storage" if chest else
                      "save.page.full_bag")
            self.viewLayout.insertWidget(
                self.viewLayout.indexOf(self.search),
                label(f"{self._full} {more}", "bad", 13, wrap=True))
        self.list.setFixedHeight(max(150, min(
            380, parent.window().height() - (560 if self._full else 480)
            - 40 * look.on())))
        self.viewLayout.insertWidget(
            self.viewLayout.indexOf(self.list), self._only)
        self._only.toggled.connect(
            lambda _on: self._find(self.search.text()))
        self._setting: D.Setting | None = None
        self._field: NumberField | None = None
        self._choice = QWidget()
        # as high as with a number in it, so the window stays as it is
        self._choice.setMinimumHeight(86)
        col = QVBoxLayout(self._choice)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(6)
        self._warning = label("", "bad", 12, wrap=True)
        self._note = label("", "dim", 12, wrap=True)
        col.addWidget(self._warning)
        col.addWidget(self._note)
        col.addStretch(1)
        self.viewLayout.insertWidget(
            self.viewLayout.indexOf(self.message), self._choice)
        self.list.chosen.connect(self._show_choice)
        self._show_choice(None)

    def _find(self, text: str) -> None:
        super()._find(text)
        rows, wanted = self.list.entries, text.strip().casefold()
        if not rows.rowCount() and not wanted:
            self._say(tr("save.page.nothing_addable"))
        elif not rows.rowCount() and self._only.isChecked():
            self._say(tr("save.page.name_not_addable"))
        if self._choice is None:
            return
        if wanted:
            # a whole name is the one that is meant, also when it's refused
            for i in range(rows.rowCount()):
                if str(rows.index(i).data(Qt.ItemDataRole.DisplayRole)
                       ).casefold() == wanted:
                    self.list.setCurrentIndex(rows.index(i))
                    break
        self._show_choice(self.list.current_key())

    def accept(self) -> None:
        # Enter and a double click come here even when Add is off
        if self.item is not None or self.yesButton.isEnabled():
            super().accept()
        elif self.list.current_key() is None and not self.message.text():
            self._say(tr("save.page.click_item_first"))

    def _show_choice(self, key: int | None) -> None:
        """What there is to choose for the item, or why it can't be added."""
        if self._field is not None:
            self._field.hide()
            self._field.deleteLater()
        self._setting = self._field = None
        self._note.setText("")
        self._warning.hide()
        self._choice.show()
        self.yesButton.setEnabled(key is not None)
        if key is None:
            return
        try:
            p = self._doc.plan(key, self._place)
        except S.SaveProblem as e:
            self._choice.hide()
            self.yesButton.setEnabled(False)
            self._say(tr("save.page.not_added_see_top")
                      if str(e) == self._full else
                      tr("save.page.not_added") + f" {e}")
            return
        self._note.setText(p.note)
        self._warning.setText(p.warning)
        self._warning.setVisible(bool(p.warning))
        if look.on():                       # its lines are higher there
            self._warning.setMinimumHeight(max(
                0, self._warning.heightForWidth(max(
                    200, self._choice.width()))) if p.warning else 0)
        self._setting = s = p.setting
        if s is None:
            return
        self._field = f = NumberField(
            s, self.list.currentIndex().data(Qt.ItemDataRole.DisplayRole))
        f.typed.connect(lambda t: self._set(D.parse_text(self._setting, t)))
        f.stepped.connect(lambda n: self._set(max(s.lo, min(
            s.hi, self._setting.value + n))))
        self._choice.layout().insertWidget(0, f)

    def _set(self, value: int) -> None:
        self._setting = replace(self._setting, value=value)
        self._field.show_setting(self._setting)

    def _put_in(self, key: int) -> str:
        f, s = self._field, self._setting
        if f is not None and not f.finish():
            return f.bad
        try:
            self.card = self._doc.add(
                key, s.value if s is not None else None, self._place)
        except (S.SaveProblem, D.MakerError) as e:
            return str(e)
        return ""


class _SlotCard(QFrame):
    """A save to pick."""

    resized = Signal()

    def __init__(self, s: S.Summary, newest: bool, parent: QWidget):
        super().__init__(parent)
        self.setProperty("mm", "card")
        name = s.name or s.slot.label
        self.setAccessibleName(name)
        col = QVBoxLayout(self)
        col.setContentsMargins(14, 12, 14, 14)
        col.setSpacing(3)
        top = QHBoxLayout()
        top.addWidget(label(name, "", 15, bold=True, wrap=True), 1)
        if newest:
            last = label(tr("save.page.newest"), "good", 12)
            parts.badge(last)
            top.addWidget(last, 0,
                          Qt.AlignmentFlag.AlignTop)
        col.addLayout(top)
        for text in (s.slot.label if s.name else "",
                     tr("save.page.saved_on", when=_when(s.saved))
                     if s.saved else ""):
            if text:
                col.addWidget(label(text, "dim", 12, wrap=True))
        if s.money is not None:
            col.addWidget(label(S.money_text(s.money), "label", 13))
        if s.problem:
            col.addWidget(label(s.problem, "bad", 12, wrap=True))
        col.addStretch(1)
        col.addSpacing(8)
        row = QHBoxLayout()
        row.setSpacing(8)
        self.open = button(tr("save.page.open"), "plain", 32, 13)
        self.open.setAccessibleName(tr("save.page.open_named", name=name))
        self.open.setEnabled(not s.problem)
        self.backups = button(tr("save.page.backups"), "flat", 32, 13)
        self.backups.setAccessibleName(
            tr("save.page.backups_of", name=name))
        row.addWidget(self.open, 1)
        row.addWidget(self.backups, 1)
        col.addLayout(row)


class _BackupRow(QFrame):
    """A backup, and the button that puts it back."""

    def __init__(self, b: S.Backup):
        super().__init__()
        self.setProperty("mm", "card")
        row = QHBoxLayout(self)
        row.setContentsMargins(14, 10, 14, 11)
        row.setSpacing(12)
        words = QVBoxLayout()
        words.setSpacing(2)
        made = _when(b.made)
        words.addWidget(label(made, "", 14, bold=True, wrap=True))
        words.addWidget(label(b.why, "label", 12, wrap=True))
        about = _joined("save.page.comma_joined", list(filter(None, (
            b.about.name,
            S.money_text(b.about.money) if b.about.money is not None else "",
            tr("save.page.saved_in_game", when=_when(b.about.saved))
            if b.about.saved else ""))))
        if about:
            words.addWidget(label(about, "dim", 12, wrap=True))
        if b.about.problem:
            words.addWidget(label(b.about.problem, "bad", 12, wrap=True))
        row.addLayout(words, 1)
        self.restore = button(tr("save.page.restore"), "plain", 32, 13)
        self.restore.setAccessibleName(
            tr("save.page.restore_from", when=made))
        row.addWidget(self.restore, 0, Qt.AlignmentFlag.AlignVCenter)
