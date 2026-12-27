"""The main and the faction quests of a save as family trees, a part of the
save editor's Journal.

``journal_view`` holds it and gives it the game's font and pictures. What
can be changed is which goal the game shows on screen
(``cdumm.engine.save_quests``), and which quests are completed or start anew
(``cdumm.engine.quest_edits``); ``quest_dialogs`` asks before that. A quest
the player hasn't met isn't named anywhere: not on its card, in a list of
links, by the search, in a tooltip or for a screen reader, unless the switch
shows it.
"""
from __future__ import annotations

import math
from collections.abc import Callable, Iterable

from PySide6.QtCore import QRect, QSize, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import FlowLayout, SmoothScrollArea

from cdumm.engine import quest_edits as E
from cdumm.engine import quest_layout as L
from cdumm.engine.quest_tables import PLACE, STARTS, Link, Quest
from cdumm.engine.save_quests import DONE, NOW, UNMET, SaveQuests
from cdumm.gui.page_texts import Wrapped
from cdumm.gui.pages.journal_board import Photo
from cdumm.gui.pages.quest_dialogs import EXPERIMENT
from cdumm.gui.pages.quest_tree_view import (
    COLUMN,
    ENDS,
    ROW,
    STARTS_ANEW,
    Node,
    QuestTree,
    paint_sign,
)
from cdumm.gui.pages.skill_tree_view import (
    _SMOOTH,
    GOLD,
    PICKED,
    TEXT,
    Art,
    _clear,
    game_font,
    put_in_tab_order,
)
from cdumm.i18n import tr, trn

__all__ = ["Chips", "QuestPage"]

# These are the keys of the texts.
HIDDEN = "save.journalui.quest_unmet"
_STATES = {DONE: "save.journalui.quest_done", NOW: "save.journalui.quest_now",
           UNMET: HIDDEN}
#: a step or a goal and how it stands, for a screen reader
_READ = {DONE: "save.journalui.read_done", NOW: "save.journalui.read_now",
         UNMET: "save.journalui.read_unmet"}
#: only the steps of a quest are finished, not the quest itself
_STEPS = "steps"
#: what is to happen to a quest: in the list of changes, or in the save
#: already, where only the game has to load it, and that on a small card
_SOON = {E.FINISH: "save.journalui.soon_finish",
         _STEPS: "save.journalui.soon_steps",
         E.RESTART: "save.journalui.soon_reset"}
_LOAD = {E.FINISH: "save.journalui.load_finish",
         _STEPS: "save.journalui.load_steps",
         E.RESTART: "save.journalui.load_reset"}
_CARD = {E.FINISH: "save.journalui.card_finish",
         _STEPS: "save.journalui.card_steps",
         E.RESTART: "save.journalui.card_reset"}
#: at most this many links of a kind before a button shows the rest
_LINKS = 8

#: makes a label (text, size, part), a button (text, part, size, height)
#: and something that scrolls (name, what is in it), like the Journal's
_Label = Callable[..., QLabel]
_Button = Callable[..., QPushButton]
_Scrolling = Callable[[str, QWidget], SmoothScrollArea]


class _Sign(QWidget):
    """How a quest stands, as a small picture."""

    def __init__(self, state: str, size: int = 16):
        super().__init__()
        self.state = state
        self.setFixedSize(size, size + 4)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(_SMOOTH)
        paint_sign(p, self.state, self.width() / 2, self.height() / 2 + 1,
                   self.width() * .36)
        p.end()


class Chips(QWidget):
    """Choices beside each other, in more rows where there is no room."""

    chosen = Signal(str)

    def __init__(self, name: str, button: _Button):
        super().__init__()
        self.setAccessibleName(name)
        self._button = button
        self._group = QButtonGroup(self)
        self._flow = FlowLayout(self)
        self._flow.setContentsMargins(0, 0, 0, 0)
        self._flow.setHorizontalSpacing(6)
        self._flow.setVerticalSpacing(6)
        self.of: dict[str, QPushButton] = {}
        self._names: dict[str, str] = {}

    def show_names(self, names: dict[str, str], picked: str) -> None:
        """What can be chosen, and what each is called. ``chosen`` says the
        first."""
        if list(names.items()) != list(self._names.items()):
            for b in self.of.values():
                self._flow.removeWidget(b)
                b.hide()
                b.deleteLater()
            self.of, self._names = {}, dict(names)
            for i, n in names.items():
                b = self.of[n] = self._button(n, "chip", 13, 28)
                b.setCheckable(True)
                b.clicked.connect(lambda _on=False, i=i: self.chosen.emit(i))
                self._group.addButton(b)
                self._flow.addWidget(b)
                b.show()
            self._fit()
        if picked in names:
            self.of[names[picked]].setChecked(True)

    def _fit(self) -> None:
        self.setFixedHeight(max(28, self._flow.heightForWidth(
            max(120, self.width()))))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()


class _LinkButton(QPushButton):
    """A button that looks like a line of text, and wraps like one."""

    def __init__(self, text: str, font):
        super().__init__(text)
        self.setFont(font)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        policy = self.sizePolicy()
        policy.setHeightForWidth(True)
        policy.setHorizontalPolicy(policy.Policy.Ignored)
        self.setSizePolicy(policy)

    def heightForWidth(self, w: int) -> int:
        return math.ceil(self.fontMetrics().boundingRect(
            QRect(0, 0, max(40, w), 4000), Qt.TextFlag.TextWordWrap,
            self.text()).height()) + 2

    def sizeHint(self) -> QSize:
        return QSize(120, self.heightForWidth(max(120, self.width())))

    def minimumSizeHint(self) -> QSize:
        return QSize(40, 20)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setPen(QColor(GOLD if self.underMouse() or self.hasFocus()
                        else TEXT))
        p.drawText(self.rect(), Qt.TextFlag.TextWordWrap, self.text())
        if self.hasFocus():
            p.setPen(QColor(PICKED))
            p.drawRect(self.rect().adjusted(0, 0, -1, -1))
        p.end()


class QuestPage(QWidget):
    """The trees, and what is known of the quest that is chosen."""

    #: choose this line for the screen, or with False take that back
    track = Signal(int, bool)
    #: ask whether to complete a quest, to start it anew, or to complete all
    #: of them; and take back what was chosen for one
    complete = Signal(int)
    restart = Signal(int)
    complete_all = Signal()
    take_back = Signal(int)
    #: whether it shows the main quests now: a link led to the other tab
    turned = Signal(bool)
    #: other pictures may be needed
    moved = Signal()

    def __init__(self, label: _Label, button: _Button,
                 scrolling: _Scrolling):
        super().__init__()
        self._label, self._button = label, button
        self._quests: SaveQuests | None = None
        self.family = ""
        self.story = True
        self._all = False                   # name what isn't met
        self._region = ""
        #: the quest that is chosen on the main tab (True) and per region,
        #: and where the cards of each are
        self._last: dict[object, int] = {}
        self._laid: dict[object, L.Places] = {}
        self._text = ""
        self._hits: list[int] = []
        self._full: set[str] = set()        # link lists shown to the end
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addLayout(self._build_left(), 1)
        row.addWidget(self._build_panel(scrolling))

    # -- building -------------------------------------------------------

    def _build_left(self) -> QVBoxLayout:
        left = QVBoxLayout()
        left.setContentsMargins(12, 0, 8, 10)
        left.setSpacing(6)
        line = QHBoxLayout()
        line.setSpacing(10)
        line.addWidget(self._label(tr("save.journalui.quest_help"), 13,
                                   "dim"), 1)
        self.all = self._button(tr("save.journalui.quest_complete_all"), "", 13,
                                28)
        self.all.clicked.connect(lambda: self.complete_all.emit())
        line.addWidget(self.all)
        left.addLayout(line)
        self._why_all = self._label("", 12, "dim")
        left.addWidget(self._why_all)
        self._note = self._label("", 13, "bad")
        left.addWidget(self._note)
        self.chips = Chips(tr("save.journalui.quest_region"), self._button)
        self.chips.chosen.connect(self._on_region)
        left.addWidget(self.chips)
        line = QHBoxLayout()
        line.setSpacing(6)
        self.much = self._label("", 14, "gold")
        line.addWidget(self.much, 1)
        self.back = self._button(tr("save.journalui.quest_previous"), "", 13,
                                 28)
        self.on = self._button(tr("save.journalui.quest_next"), "", 13, 28)
        self.home = self._button(tr("save.journalui.quest_current"), "main",
                                 13, 28)
        whole = self._button(tr("save.journalui.quest_whole_tree"), "", 13,
                             28)
        far = self._button("\u2212", "small", 16, 28)
        near = self._button("+", "small", 16, 28)
        for b, name in ((far, tr("save.journalui.zoom_out")),
                        (near, tr("save.journalui.zoom_in"))):
            b.setAccessibleName(name)
            b.setToolTip(name)
            b.setFixedWidth(30)
        for b in (self.back, self.on, self.home, whole, far, near):
            line.addWidget(b)
        left.addLayout(line)
        self.tree = QuestTree()
        self.tree.picked.connect(self._on_card)
        self.tree.moved.connect(self.moved)
        left.addWidget(self.tree, 1)
        self.back.clicked.connect(lambda: self.step(-1))
        self.on.clicked.connect(lambda: self.step(1))
        self.home.clicked.connect(self.go_home)
        whole.clicked.connect(self.tree.fit)
        near.clicked.connect(lambda: self.tree.zoom_by(1.25))
        far.clicked.connect(lambda: self.tree.zoom_by(1 / 1.25))
        return left

    def _build_panel(self, scrolling: _Scrolling) -> QWidget:
        self.panel = QFrame()
        self.panel.setObjectName("journalPanel")
        col = QVBoxLayout(self.panel)
        col.setContentsMargins(10, 0, 6, 0)
        inner = QWidget()
        inner.setObjectName("journalPanelInner")
        self._col = rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 0, 12, 14)
        rows.setSpacing(5)
        self.photo = Photo()
        self._title = self._label("", 20)
        self._under = self._label("", 13, "dim")
        self._state = self._label("", 14, "gold")
        self._about = self._label("", 14)
        for w in (self.photo, self._title, self._under, self._state,
                  self._build_acts(), self._about):
            rows.addWidget(w)
        #: steps, what it needs and what it opens, made anew each time
        self._rows = QVBoxLayout()
        self._rows.setSpacing(4)
        rows.addLayout(self._rows)
        rows.addStretch(1)
        self._scroll = scrolling(tr("save.journalui.quest_chosen"), inner)
        col.addWidget(self._scroll, 1)
        return self.panel

    def _build_acts(self) -> QWidget:
        """The buttons to complete and to reset the chosen quest, each with
        why it can't be under it, and the one to take that back."""
        acts = QWidget()
        col = QVBoxLayout(acts)
        col.setContentsMargins(0, 3, 0, 5)
        col.setSpacing(4)
        self._soon = self._label("", 12, "gold")
        self.undo = self._button(tr("save.journalui.take_it_back"), "main", 14,
                                 32)
        self.finish = self._button(tr("save.journalui.quest_complete"), "main",
                                   14, 32)
        self._why_finish = self._label("", 12, "dim")
        self.reset = self._button(tr("save.journalui.quest_reset"), "", 14, 32)
        self._why_reset = self._label("", 12, "dim")
        for w in (self._soon, self.undo, self.finish, self._why_finish,
                  self.reset, self._why_reset,
                  self._label(tr(EXPERIMENT), 12, "dim")):
            col.addWidget(w)
        self.undo.clicked.connect(lambda: self.take_back.emit(self.chosen))
        self.finish.clicked.connect(lambda: self.complete.emit(self.chosen))
        self.reset.clicked.connect(lambda: self.restart.emit(self.chosen))
        return acts

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.panel.setFixedWidth(max(250, min(400, self.width() * 27 // 100)))
        self.layout().activate()
        self.panel.layout().activate()
        self._fit()

    def _fit(self) -> None:
        """Labels that wrap say how high they are only for a width."""
        self._scroll.widget().setMinimumHeight(max(
            0, self._col.totalHeightForWidth(
                self._scroll.viewport().width())))

    # -- what it shows --------------------------------------------------

    def dress(self, art: Art, family: str) -> None:
        self.family = self.tree.family = family
        self.tree.art = self.photo.art = art
        self.tree.renew()

    def renew(self) -> None:
        """There are more pictures."""
        self.tree.renew()
        self.photo.update()

    def pictures(self) -> set[str]:
        return self.tree.pictures() | {self.photo.name}

    def show_quests(self, quests: SaveQuests, story: bool, everything: bool,
                    text: str) -> None:
        """Bring it in step with the save, the tab, the switch and the
        search."""
        if quests is not self._quests:
            if self._quests is None or quests.book is not self._quests.book:
                self._laid = {}
                self._region = ""
                self._last = {}
            self._quests = quests
            self._full = set()
        self.story, self._all = story, everything
        if not self._region and not story:
            of = [k for k, q in quests.book.quests.items() if not q.story]
            self._region = quests.book.quests[quests.current(of)].region \
                if of else ""
        typed, self._text = text != self._text, text
        self._search()
        self._show()
        if typed and self._hits:
            # one that is near, if there is one
            here = set(self._keys())
            self._go(next((k for k in self._hits if k in here),
                          self._hits[0]))

    def forget(self) -> None:
        """Another save comes: nothing of this one's place stays."""
        self._last, self._region, self._text = {}, "", ""
        self._full = set()
        self.tree.show_nodes((), L.Places())    # or it stays where it was

    @property
    def _place(self) -> object:
        """What is on the canvas now: the main quests or a region."""
        return True if self.story else self._region

    @property
    def chosen(self) -> int:
        return self._last.get(self._place, 0)

    def _keys(self) -> list[int]:
        return [k for k, q in self._quests.book.quests.items()
                if q.story == self.story
                and (self.story or q.region == self._region)]

    def named(self, key: int) -> bool:
        """Whether a quest is called by its name."""
        return self._all or self._quests.is_named(key)

    def _coming(self, key: int) -> tuple[str, str, str]:
        """What is to happen to a whole quest: a sign, the words and those
        for its card, or nothing."""
        work = self._quests.work
        card = work.card(key)
        for kind, sign, will in ((E.FINISH, ENDS, work.will_finish),
                                 (E.RESTART, STARTS_ANEW, work.will_restart)):
            soon = card.startswith(kind)
            if soon or not card and will(key):
                if kind == E.FINISH and not work.ends(key):
                    kind = _STEPS
                return (sign, tr(_SOON[kind]), tr(_SOON[kind])) if soon \
                    else (sign, tr(_LOAD[kind]), tr(_CARD[kind]))
        return "", "", ""

    def state_text(self, quest: Quest) -> str:
        if text := self._coming(quest.key)[1]:
            return text
        q, state = self._quests, self._quests.state(quest)
        return tr("save.journalui.quest_all_done") \
            if state == DONE and not q.is_finished(quest) \
            else tr(_STATES[state])

    def name(self, key: int) -> str:
        return self._quests.book.quests[key].title if self.named(key) \
            else tr(HIDDEN)

    def _show(self) -> None:
        q, place, keys = self._quests, self._place, self._keys()
        self._note.setText(q.note or q.track_note)
        self._note.setVisible(bool(self._note.text()))
        self.chips.setVisible(not self.story)
        if not self.story:
            self.chips.show_names({x: x for x in q.book.regions},
                                  self._region)
        if place not in self._laid:
            self._laid[place] = L.arrange(
                keys, q.book.links, card=COLUMN, row=ROW)
        is_new = self.tree.places is not self._laid[place]
        if self.chosen not in keys:
            self._last[place] = q.current(keys)
        self.tree.chosen = self.chosen
        self.tree.found = frozenset(self._hits)
        self.tree.show_nodes(map(self._node, keys), self._laid[place])
        self._show_line(keys)
        shut = q.work.shut or q.work.danger
        self.all.setEnabled(not shut)
        self.all.setAccessibleDescription(shut)
        self._why_all.setText(shut)
        self._why_all.setVisible(bool(shut))
        self._show_chosen()
        if is_new:
            self.tree.go(self.chosen, glide=False)

    def _show_line(self, keys: list[int]) -> None:
        """What is above the canvas."""
        q, hits = self._quests, self._hits
        if not self._text:
            done = sum(q.state(q.book.quests[k]) == DONE for k in keys)
            many = {"done": f"{done:,}", "n": f"{len(keys):,}"}
            # the game counts these once it has loaded the save
            here = sum(q.state(q.book.quests[k]) != DONE
                       and q.work.will_finish(k) for k in keys)
            text = tr("save.journalui.quests_done_more", here=f"{here:,}",
                      **many) if here else \
                tr("save.journalui.quests_done", **many)
        elif not hits:
            text = tr("save.journalui.none_named") if self._all else \
                tr("save.journalui.none_met_named")
        elif self.chosen in hits:
            text = tr("save.journalui.quests_found_at",
                      i=f"{hits.index(self.chosen) + 1:,}",
                      n=f"{len(hits):,}")
        else:
            text = trn("save.journalui.quests_found", len(hits))
        self.much.setText(text)
        for b in (self.back, self.on):
            b.setVisible(len(hits) > 1)

    def _node(self, key: int) -> Node:
        q = self._quests
        x = q.book.quests[key]
        state, named = q.state(x), self.named(key)
        done, n = q.steps(x)
        sign, _text, soon = self._coming(key)
        words = soon or (self.state_text(x) if named else "")
        part = tr("save.journalui.card_part", done=done, n=n) \
            if state == NOW and not sign else ""
        if part and words and x.chapter:
            # a card has no room for all three, and its sign says the state
            words, part = tr("save.journalui.card_part_done", done=done,
                             n=n), ""
        followed = q.line(q.tracked)
        above = below = ""
        # links to the other tab have no line here
        if named and self.story:
            others = sum(not q.book.quests[k.after].story
                         for k in q.book.after(key))
            if others:
                below = trn("save.journalui.card_faction_quests", others)
        elif named:
            main = {k.before for k in q.book.before(key)
                    if k.whole and q.book.quests[k.before].story}
            # the last of them in the story, which the book is in order of
            last = next((k for k in reversed(q.book.quests) if k in main), 0)
            if last:
                above = tr("save.journalui.card_after",
                           quest=self.name(last)) if self.named(last) \
                    else tr("save.journalui.card_after_hidden")
        return Node(
            key, x.title if named else tr(HIDDEN), "  \u00b7  ".join(filter(
                None, (x.chapter.replace(
                    tr("save.journalui.chapter_word"),
                    tr("save.journalui.chapter_short")), words, part))),
            sign or state, q.shown(x, self._all)[1] if named else "", x.dlc,
            followed is not None and followed[0].key == key, above, below)

    # -- going about ----------------------------------------------------

    def _on_card(self, key: int) -> None:
        self._last[self._place] = key
        self._full = set()
        self._show_line(self._keys())
        self._show_chosen()
        self.moved.emit()

    def _go(self, key: int, glide: bool = True) -> None:
        """Show a quest, wherever it is."""
        x = self._quests.book.quests[key]
        turn = x.story != self.story
        was, self.story = self._place, x.story
        if not x.story:
            self._region = x.region
        self._last[self._place] = key
        self._full = set()
        self._show()
        self.tree.go(key, glide and was == self._place)
        if turn:
            self.turned.emit(self.story)
        self.moved.emit()

    def go(self, key: int) -> None:
        if key in self._quests.book.quests:
            self._go(key)

    def go_home(self) -> None:
        """To the quest that goes on now."""
        q = self._quests
        self.go(q.current(k for k, x in q.book.quests.items()
                          if x.story == self.story))

    def _on_region(self, region: str) -> None:
        self._region = region
        self._full = set()
        self._show()
        self.moved.emit()

    def _search(self) -> None:
        """Quests with the text in a name that is shown."""
        q, words = self._quests, self._text.split()

        def names(x: Quest) -> Iterable[str]:
            yield x.title
            yield from (s.title for s in x.steps
                        if self._all or q.step_state(s) != UNMET)
        self._hits = [
            k for k, x in q.book.quests.items()
            if x.story == self.story and self.named(k) and any(
                all(w in n.casefold() for w in words) for n in names(x))
        ] if words else []
        if not self.story:
            # one region after the other, or it jumps to and fro
            at = list(q.book.regions).index
            self._hits.sort(key=lambda k: at(q.book.quests[k].region))

    def step(self, by: int) -> None:
        """To the next hit."""
        if self._hits:
            at = self._hits.index(self.chosen) + by \
                if self.chosen in self._hits else 0
            self._go(self._hits[at % len(self._hits)])

    # -- the chosen quest -----------------------------------------------

    def _words(self, text: str, px: int = 14, part: str = "") -> QLabel:
        """A label that doesn't stay."""
        out = Wrapped(text)
        out.setTextFormat(Qt.TextFormat.PlainText)
        out.setWordWrap(True)
        out.setProperty("part", part)
        out.setFont(game_font(self.family, px))
        return out

    def _add(self, w: QWidget) -> None:
        self._rows.addWidget(w)
        w.show()                            # or it counts only later

    def _head(self, text: str) -> None:
        self._add(self._words(text, 16, "gold"))

    @staticmethod
    def _tell(label: QLabel, text: str, part: str) -> None:
        label.setText(text)
        label.setVisible(bool(text))
        label.setProperty("part", part)
        label.style().unpolish(label)
        label.style().polish(label)

    def _show_chosen(self) -> None:
        q, key = self._quests, self.chosen
        at = self.focusWidget()
        acts = self.undo, self.finish, self.reset
        if at is not None and at not in acts \
                and self._scroll.widget().isAncestorOf(at):
            self.tree.setFocus()            # what has it goes away
        _clear(self._rows)
        x = q.book.quests.get(key)
        self.panel.setVisible(x is not None)
        about, picture = q.shown(x, self._all) \
            if x and self.named(key) else ("", "")
        self.photo.name = picture
        self.photo.setVisible(bool(self.photo.name))
        self.photo.update()
        if x is None:
            return
        state, named = q.state(x), self.named(key)
        self._title.setText(self.name(key))
        self._tell(self._under, "  \u00b7  ".join(filter(None, (
            x.chapter, x.chapter_title if named else "", x.region,
            x.faction if named else "",
            tr("save.journalui.dlc") if x.dlc else ""))), "dim")
        coming = self._coming(key)[0]
        self._tell(self._state, self.state_text(x) if named or coming else "",
                   "gold" if coming else
                   {DONE: "good", NOW: "gold"}.get(state, "dim"))
        self._show_acts(key)
        if at in acts and (at.isHidden() or not at.isEnabled()):
            next((b for b in acts if not b.isHidden() and b.isEnabled()),
                 self.tree).setFocus()
        self._tell(self._about, about if named else
                   tr("save.journalui.quest_tick"), "" if named else "dim")
        if named:
            self._show_steps(x)
        self._show_links("save.journalui.links_needs", q.book.before(key), True)
        for text in self._also(x) if named else ():
            self._add(self._words(text, 13, "dim"))
        self._show_links("save.journalui.links_opens", q.book.after(key), False)
        self._fit()
        put_in_tab_order(self)

    def _show_acts(self, key: int) -> None:
        """What can be done to the whole quest, or why it can't."""
        work, name = self._quests.work, self.name(key)
        changed = bool(work.card(key))
        self.undo.setVisible(changed)
        self.undo.setAccessibleName(tr(
            "save.journalui.button_for", button=self.undo.text(), name=name))
        self._tell(self._soon, tr("save.journalui.quest_save_next")
                   if changed else "", "gold")
        for b, label, why in (
                (self.finish, self._why_finish, work.why_finish),
                (self.reset, self._why_reset, work.why_restart)):
            b.setVisible(not changed)
            text = "" if changed else why(key)
            b.setEnabled(not text)
            b.setAccessibleName(tr("save.journalui.button_for",
                                   button=b.text(), name=name))
            b.setAccessibleDescription(text)
            self._tell(label, text, "dim")

    def _also(self, x: Quest) -> Iterable[str]:
        """What it needs besides other quests."""
        for title in x.challenges:
            yield tr("save.journalui.needs_challenge", challenge=title)
        if x.untraced:
            yield tr("save.journalui.needs_untraced")
        q = self._quests
        if x.bit_by_bit and not any(k.whole for k in q.book.before(x.key)):
            now = sum(q.step_state(s) != UNMET for s in x.steps)
            yield tr("save.journalui.needs_bit_by_bit", open=f"{now:,}",
                     n=f"{len(x.steps):,}")

    def _show_steps(self, x: Quest) -> None:
        q, later, offered = self._quests, 0, False
        self._head(tr("save.journalui.steps"))
        for s in x.steps:
            state = q.step_state(s)
            if state == UNMET and not self._all:
                later += 1
                continue
            self._line(state, tr("save.journalui.step_optional", step=s.title)
                       if s.optional else s.title)
            for o in s.objectives if state == NOW else ():
                offered |= self._goal(o.key, o.title)
        if later:
            self._add(self._words(
                trn("save.journalui.steps_later", later), 13, "dim"))
        if offered:
            self._add(self._words(tr("save.journalui.untried"), 12, "dim"))

    def _line(self, state: str, text: str, inset: int = 0, px: int = 14
              ) -> None:
        row = QWidget()
        col = QHBoxLayout(row)
        col.setContentsMargins(inset, 0, 0, 0)
        col.setSpacing(7)
        col.addWidget(_Sign(state, px + 1), 0, Qt.AlignmentFlag.AlignTop)
        words = self._words(text, px, {DONE: "good", UNMET: "dim"}.get(
            state, ""))
        words.setAccessibleName(tr(_READ[state], step=text))
        col.addWidget(words, 1)
        self._add(row)

    def _goal(self, key: int, title: str) -> bool:
        """A line of a step that goes on, with the button to follow it.
        Says whether there is one."""
        q = self._quests
        state = q.line_state(key)
        if state == UNMET and not self._all:
            return False
        self._line(state, title, 20, 13)
        mine = key == q.chosen()
        if q.why_track(key):
            return False
        if key == q.tracked and not mine:
            self._inset(self._words(tr("save.journalui.goal_shown"), 12,
                                    "gold"))
            return False
        b = self._button(tr("save.journalui.take_it_back") if mine else
                         tr("save.journalui.goal_track"), "main", 13, 28)
        b.setFont(game_font(self.family, 13))
        b.setAccessibleName(tr("save.journalui.button_for", button=b.text(),
                               name=title))
        b.clicked.connect(lambda: self.track.emit(key, not mine))
        if mine:
            self._inset(self._words(tr("save.journalui.goal_soon"), 12,
                                    "gold"))
        self._inset(b)
        return True

    def _inset(self, w: QWidget) -> None:
        row = QWidget()
        col = QHBoxLayout(row)
        col.setContentsMargins(42, 0, 0, 3)
        col.addWidget(w)
        if isinstance(w, QPushButton):
            col.addStretch(1)
        self._add(row)

    def _show_links(self, title: str, links: list[Link], needs: bool
                    ) -> None:
        """``title`` is the key of the text above them."""
        if not links:
            return
        q = self._quests
        self._rows.addSpacing(6)
        self._head(tr(title))
        rank = {NOW: 0, DONE: 1, UNMET: 2}

        def other(k: Link) -> int:
            return k.before if needs else k.after
        links = sorted(links, key=lambda k: (rank[q.state(
            q.book.quests[other(k)])], not k.whole))
        for k in links if title in self._full else links[:_LINKS]:
            self._link(other(k), self._how(k, needs))
        if len(links) > _LINKS and title not in self._full:
            b = self._button(tr("save.journalui.links_all",
                                n=f"{len(links):,}"), "", 13, 28)
            b.setFont(game_font(self.family, 13))

            def more() -> None:
                self._full.add(title)
                self._show_chosen()
            b.clicked.connect(more)
            self._add(b)

    @staticmethod
    def _how(k: Link, needs: bool) -> str:
        if k.how == PLACE:
            return tr("save.journalui.link_place")
        if not k.whole:
            return tr("save.journalui.link_for_steps") if needs \
                else tr("save.journalui.link_opens_steps")
        if k.how == STARTS:
            return tr("save.journalui.link_this_starts") if needs \
                else tr("save.journalui.link_starts")
        if needs:
            return tr("save.journalui.link_must_step") if k.part \
                else tr("save.journalui.link_must")
        return tr("save.journalui.link_needs_step") if k.part \
            else tr("save.journalui.link_needs_this")

    def _link(self, key: int, how: str) -> None:
        q = self._quests
        x, name = q.book.quests[key], self.name(key)
        state = q.state(x)
        if x.story != self.story:
            how = tr("save.journalui.link_main", how=how) if x.story \
                else tr("save.journalui.link_faction", how=how)
        elif x.region != self._region and not x.story:
            how = tr("save.journalui.link_region", region=x.region, how=how)
        row = QWidget()
        col = QHBoxLayout(row)
        col.setContentsMargins(0, 0, 0, 0)
        col.setSpacing(7)
        col.addWidget(_Sign(state), 0, Qt.AlignmentFlag.AlignTop)
        words = QVBoxLayout()
        words.setSpacing(0)
        b = _LinkButton(name, game_font(self.family, 14))
        b.clicked.connect(lambda: self._follow(key))
        b.setAccessibleName(", ".join(dict.fromkeys(
            (name, self.state_text(x), how))))
        words.addWidget(b)
        words.addWidget(self._words(how, 12, "dim"))
        col.addLayout(words, 1)
        self._add(row)

    def _follow(self, key: int) -> None:
        self._go(key)
        self.tree.setFocus()
