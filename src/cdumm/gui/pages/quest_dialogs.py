"""What the save editor's Journal asks before it completes or resets quests:
what that does, what is lost, and which other quests come with it.

``cdumm.engine.quest_edits`` works all of it out. Quests the player hasn't
met are only counted, and their rewards aren't named, unless the Journal
shows what isn't found yet.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QLabel, QPushButton, QVBoxLayout, QWidget
from qfluentwidgets import MessageBoxBase

from cdumm.engine import save_place as L
from cdumm.engine.quest_edits import Preview, QuestEdits
from cdumm.engine.quest_finish import Space
from cdumm.gui import look
from cdumm.gui.look import parts
from cdumm.gui.page_texts import Wrapped
from cdumm.gui.pages.mod_maker_widgets import Task
from cdumm.gui.pages.skill_tree_view import (
    BLOCKED,
    DIM,
    GOLD,
    TEXT,
    _clear,
    game_font,
    scrolling,
)
from cdumm.gui.pages.world_map_view import _Check
from cdumm.i18n import tr, trn

__all__ = ["EXPERIMENT", "AllDialog", "FinishDialog", "ResetDialog"]

#: what is said about completing and resetting quests: the text's key
EXPERIMENT = "save.journalui.experiment"
#: the same for what has nothing to do with quests
UNTRIED = "save.journalui.experiment_untried"
#: what moves from the bag when that many things have to make room
Leaves = Callable[[int], list[str]]
#: at most this many names in one sentence
_NAMES = 6

_QSS = f"""
QFrame#centerWidget {{ background: #1f2023; border: 1px solid #4a4b50;
    border-radius: 6px; }}
QFrame#buttonGroup {{ background: #18191c; border: none;
    border-top: 1px solid #4a4b50; border-bottom-left-radius: 6px;
    border-bottom-right-radius: 6px; }}
#questAsk {{ background: transparent; }}
QLabel {{ background: transparent; color: {TEXT}; }}
QLabel[part="dim"] {{ color: {DIM}; }}
QLabel[part="gold"] {{ color: {GOLD}; }}
QLabel[part="bad"] {{ color: {BLOCKED}; }}
QPushButton {{ background: #232428; color: {TEXT};
    border: 1px solid #5e5e5e; border-radius: 3px; padding: 0 12px; }}
QPushButton:hover {{ border-color: {GOLD}; color: {GOLD}; }}
QPushButton[part="main"] {{ background: #3a3226; border-color: #b48f58;
    color: {GOLD}; }}
QPushButton:focus {{ border: 2px solid {GOLD}; }}
QPushButton:disabled {{ background: #232428; color: #8d8a87;
    border-color: #4a4b50; }}
"""


def _sheet() -> str:
    """The dialog's style; in the game's look it is one like the others."""
    if not look.on():
        return _QSS
    t = look.c()
    return (
        "#questAsk, QLabel { background: transparent; }"
        "QPushButton[part=\"\"] { background: transparent; border: none; "
        f"color: {t['text']}; padding: 0 12px; }}") + "".join(
        f'QLabel[part="{part}"] {{ color: {t[name]}; }}' for part, name in (
            ("", "text"), ("dim", "dim"), ("gold", "gold"), ("bad", "bad")))


def comma_list(parts: Iterable[str]) -> str:
    """"a, b, c"."""
    return tr("save.journalui.list_comma").join(parts)


class _Ask(MessageBoxBase):
    """A question on the Journal's dark ground. What it says scrolls when
    the window is small."""

    #: what is said last of all: a text, or its key
    _LAST = EXPERIMENT

    def __init__(self, title: str, yes: str, work: QuestEdits,
                 name: Callable[[int], str], named: Callable[[int], bool],
                 family: str, parent: QWidget):
        super().__init__(parent)
        self._work, self._name, self._named = work, name, named
        self._family = family
        # the band of the look needs more room around it
        self._fits = max(150, parent.height() - (290 if look.on() else 230))
        self._wide = max(300, min(520, parent.width() - 110))
        self.setAccessibleName(title)
        self.widget.setStyleSheet(_sheet())
        head = self._label(title, 20, "gold")
        if look.on():
            parts.title(head, "dialog")
            head.setAlignment(Qt.AlignmentFlag.AlignCenter)
        head.setFixedWidth(self._wide)
        self.viewLayout.addWidget(head)
        self._inner = QWidget()
        self._inner.setObjectName("questAsk")
        self._col = QVBoxLayout(self._inner)
        self._col.setContentsMargins(0, 0, 14, 0)
        self._col.setSpacing(7)
        self._scroll = scrolling(title, self._inner)
        self._scroll.setStyleSheet("QScrollArea { background: transparent; "
                                   "border: none; }")
        self._scroll.setFixedWidth(self._wide)
        self.viewLayout.addWidget(self._scroll)
        #: what is said anew after each tick
        self._said = QVBoxLayout()
        self._said.setSpacing(7)
        if not look.on():
            self.yesButton.setProperty("part", "main")
        for b, text in (self.yesButton, yes), (
                self.cancelButton, tr("save.journalui.ask_cancel")):
            b.setText(text)
            if look.on():
                continue
            b.setFont(game_font(family, 14))
            # the style of the dialog, not that of the program's theme
            b.setStyleSheet(_QSS)
            b.setFixedHeight(34)
        if not look.on():
            self.buttonGroup.setStyleSheet(_QSS)
        #: whether all that moves out of the bag is shown, and the button
        self._see_moves = False
        self._moves_button: QPushButton | None = None
        #: what has the keyboard first
        self._first: QWidget = self.cancelButton

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._fit()
        self._first.setFocus()

    def focusNextPrevChild(self, on: bool) -> bool:
        """Tab stays in the question. It is no window of its own, so it
        would go on to the page behind it."""
        of = [w for w in (*self._inner.findChildren(QWidget), self.yesButton,
                          self.cancelButton)
              if w.focusPolicy() & Qt.FocusPolicy.TabFocus and w.isEnabled()
              and w.isVisibleTo(self)]
        at = self.focusWidget()
        i = of.index(at) + (1 if on else -1) if at in of else 0 if on else -1
        of[i % len(of)].setFocus(Qt.FocusReason.TabFocusReason if on
                                 else Qt.FocusReason.BacktabFocusReason)
        return True

    def _label(self, text: str, px: int = 14, part: str = "") -> QLabel:
        out = Wrapped(text)
        out.setTextFormat(Qt.TextFormat.PlainText)
        out.setWordWrap(True)
        out.setProperty("part", part)
        out.setFont(game_font(self._family, px))
        return out

    def _say(self, text: str, part: str = "", px: int = 14) -> None:
        w = self._label(text, px, part)
        self._said.addWidget(w)
        w.show()                            # or it counts only later

    def _point(self, text: str) -> None:
        self._say(f"\u2022  {text}")

    def _tick(self, text: str, on: bool,
              do: Callable[[], None] = lambda: None) -> _Check:
        out = _Check(14)
        out.family = self._family
        out.setText(text)
        out.setChecked(on)
        out.toggled.connect(lambda _on: do())
        return out

    def _fit(self) -> None:
        """As high as the words are, if the window has the room."""
        self._col.activate()
        high = self._col.totalHeightForWidth(self._wide)
        self._inner.setMinimumHeight(high)
        self._scroll.setFixedHeight(min(high + 4, self._fits))

    def _end_with(self, why: str) -> None:
        """Say why it can't be done, or let it."""
        if why:
            self._say(why, "bad")
        self._say(tr(self._LAST), "dim", 12)
        self.yesButton.setEnabled(not why)
        self.yesButton.setAccessibleDescription(why)
        self._fit()

    def _camp_moves(self, got: Preview) -> None:
        """Say so when the camp isn't where it was after this."""
        if L.QUEST in got.quests:
            self._point(tr("save.journalui.camp_moves_to_city")
                        if self._named(L.QUEST) else
                        tr("save.journalui.camp_moves_somewhere"))

    def _names(self, keys: Iterable[int]) -> str:
        """The quests by name, those that are hidden only counted."""
        keys = list(keys)
        known = [self._name(k) for k in keys if self._named(k)]
        hidden = len(keys) - len(known)
        out = known if len(known) <= _NAMES else [
            *known[:_NAMES - 1], tr("save.journalui.names_more",
                                    n=f"{len(known) - _NAMES + 1:,}")]
        if hidden:
            out = [*out, trn("save.journalui.names_hidden", hidden)]
        return tr("save.journalui.names_and", first=comma_list(out[:-1]),
                  last=out[-1]) if len(out) > 1 else "".join(out)

    def _list_button(self, text: str, do: Callable[[], None]) -> QPushButton:
        b = QPushButton(text)
        if look.on():
            b.setProperty("part", "")       # drawn like the look's others
        b.setFont(game_font(self._family, 13))
        b.setFixedHeight(28)
        b.setCursor(Qt.CursorShape.PointingHandCursor)
        b.clicked.connect(do)
        self._said.addWidget(b, 0, Qt.AlignmentFlag.AlignLeft)
        b.show()
        return b

    def _room_from(self, space: Space, leaves: Iterable[str]) -> bool:
        """How a bag that is too full gets room for the rewards, and all that
        moves out of it. False when it has the room."""
        self._moves_button = None
        n = space.moves
        if not n and not space.gifts:
            return False
        text = [trn("save.journalui.room_needed", space.needed),
                trn("save.journalui.room_free_first", space.free,
                    first=f"{space.first:,}") if space.first else
                tr("save.journalui.room_free", n=f"{space.free:,}")]
        if n:
            text.append(trn("save.journalui.room_moves", n))
        if space.gifts:
            text.append(trn("save.journalui.room_gifts", space.gifts))
        self._say(" ".join(text), "gold")
        names = Counter(leaves)
        if names:
            of = comma_list(k if m == 1 else f"{k} ({m:,})"
                            for k, m in names.items())
            if len(names) <= _NAMES:
                self._point(tr("save.journalui.moves_these", things=of))
            else:
                self._moves_button = self._list_button(
                    tr("save.journalui.moves_hide") if self._see_moves
                    else tr("save.journalui.moves_show"), self._toggle_moves)
                if self._see_moves:
                    self._say(tr("save.journalui.moves_all", things=of),
                              "dim", 13)
            self._point(tr("save.journalui.moves_how"))
        self._point(tr("save.journalui.game_may_store"))
        return True

    def _toggle_moves(self) -> None:
        self._see_moves = not self._see_moves
        self._show()
        if self._moves_button is not None:
            self._moves_button.setFocus()   # it was made anew

    def _show(self) -> None:
        """Say anew what the choice means."""

    def _wont_get(self, got: Preview) -> None:
        """Every reward nobody gives, those the player hasn't come to
        counted."""
        said, hidden = self._work.lost_texts(got.plan, got.quests)
        if hidden:
            said.append(trn("save.journalui.lost_hidden", hidden))
        if said:
            text = tr("save.journalui.lost", rewards=comma_list(said))
            if hidden:
                text += " " + trn("save.journalui.lost_switch", hidden)
            self._point(text)


class FinishDialog(_Ask):
    """Whether to complete a quest, and those before it."""

    def __init__(self, work: QuestEdits, key: int,
                 name: Callable[[int], str], named: Callable[[int], bool],
                 family: str, parent: QWidget,
                 leaves: Leaves = lambda _n: []):
        super().__init__(
            tr("save.journalui.finish_title", quest=name(key)) if named(key)
            else tr("save.journalui.finish_title_hidden"),
            tr("save.journalui.finish_yes"), work, name, named, family,
            parent)
        self._key, self._leaves = key, leaves
        self._got: dict[bool, Preview] = {}
        self._box: _Check | None = None
        self._col.addLayout(self._said)
        before = work.before(key)
        if before:
            self._box = self._first = self._tick(
                trn("save.journalui.finish_before", len(before),
                    quests=self._names(before)),
                not self._preview(True).why, self._show)
            self._col.addWidget(self._box)
        self._col.addStretch(1)
        self._show()

    @property
    def more(self) -> bool:
        """Whether those before it are to be completed too."""
        return self._box is not None and self._box.isChecked()

    def _preview(self, more: bool) -> Preview:
        if more not in self._got:
            self._got[more] = self._work.preview_finish(self._key, more)
        return self._got[more]

    def _show(self) -> None:
        _clear(self._said)
        w, got = self._work, self._preview(self.more)
        p, works = got.plan, w.book.works
        many = len(got.quests) > 1
        open_ = [k for k in got.quests if w.keeps_open(k)]
        self._say(tr("save.journalui.finish_steps") if open_ and not many
                  else tr("save.journalui.finish_later_these") if many
                  else tr("save.journalui.finish_later_this"))
        if open_ and many:
            self._point(tr("save.journalui.finish_kept_open",
                           quests=self._names(open_)))
        self._point(tr("save.journalui.finish_skips_these") if many
                    else tr("save.journalui.finish_skips_this"))
        if p.taken:
            self._point(tr("save.journalui.finish_takes_these") if many
                        else tr("save.journalui.finish_takes_this"))
        self._added(got)
        if not got.why:
            self._room_from(got.space, self._leaves(got.space.moves))
        self._wont_get(got)
        if not got.why and any(w.ends(k, p) for k in got.quests):
            self._point(tr("save.all.achievements"))
        for k in got.quests:
            for step, item in p.left.get(k, ()):
                self._point(self._stays_open(k, step, item))
        if any(g.places for k in got.quests
               for g in works.quests[k].gauges):
            self._point(tr("save.journalui.finish_places"))
        self._camp_moves(got)
        if got.needed:
            self._point(tr("save.journalui.finish_needed",
                           quests=self._names(got.needed)))
        out = [k for k in got.out if k != self._key]
        if out:
            self._point(tr("save.journalui.finish_cant",
                           quests=self._names(out)))
        if any(w.book.quests[k].story for k in got.quests or (self._key,)):
            self._say(tr("save.journalui.finish_story"), "gold")
        if self._box is not None and not self.more:
            self._say(tr("save.journalui.finish_order"), "gold")
        self._end_with(got.why)

    def _stays_open(self, key: int, step: int, item: int) -> str:
        title = self._work.book.names.get(step, "")
        if not title or not self._work.knows_task(step):
            return tr("save.journalui.step_open_hidden")
        return " ".join((
            tr("save.journalui.step_open", step=title, quest=self._name(key),
               items=self._work.items_text({item: 1})),
            self._work.how_to_get(item)))

    def _added(self, got: Preview) -> None:
        known, hidden = self._work.added_texts(got.plan, got.quests)
        if known or hidden:
            self._point(
                tr("save.journalui.adds_and_more", items=known)
                if known and hidden else
                tr("save.journalui.adds_these", items=known) if known else
                tr("save.journalui.adds_missing"))


class ResetDialog(_Ask):
    """Whether to start a quest anew, and those after it."""

    def __init__(self, work: QuestEdits, key: int,
                 name: Callable[[int], str], named: Callable[[int], bool],
                 family: str, parent: QWidget):
        super().__init__(
            tr("save.journalui.reset_title", quest=name(key)) if named(key)
            else tr("save.journalui.reset_title_hidden"),
            tr("save.journalui.reset_yes"), work, name, named, family, parent)
        self._key = key
        self._box: _Check | None = None
        self._col.addLayout(self._said)
        self._after = work.after(key)
        self._show()
        after = self._after
        if after:
            self._box = self._first = self._tick(
                trn("save.journalui.reset_after", len(after),
                    quests=self._names(after)), False, self._show)
            self._col.addWidget(self._box)
        self._col.addWidget(self._label(tr(EXPERIMENT), 12, "dim"))
        self._col.addStretch(1)
        self._fit()

    def _show(self) -> None:
        _clear(self._said)
        work = self._work
        self._say(tr("save.journalui.reset_starts"))
        stay = work.stays_done(self._key) if self.more else []
        if stay:
            self._say(trn("save.journalui.reset_stays", len(stay),
                          quests=self._names(stay)), "gold")
        # those it can't be done again without
        too = work.needed_again(self._key, self.more)
        if too:
            self._say(trn("save.journalui.reset_too", len(too),
                          quests=self._names(too)), "gold")
        for text in ("save.journalui.reset_rewards",
                     "save.journalui.reset_handed_in",
                     "save.journalui.reset_places",
                     "save.journalui.reset_by_itself"):
            self._point(tr(text))
        if any(work.book.quests[k].story for k in (self._key, *too)):
            self._say(tr("save.journalui.reset_story"), "gold")
        self._fit()

    @property
    def more(self) -> bool:
        """Whether those after it start anew too."""
        return self._box is not None and self._box.isChecked()


class AllDialog(_Ask):
    """Which quests to complete at once. A worker finds out what each choice
    means, which takes up to a second: ``start`` gives it to one, which
    outlives this if need be."""

    _CHOICES = ((False, True), (True, False), (True, True))

    def __init__(self, work: QuestEdits, name: Callable[[int], str],
                 named: Callable[[int], bool], family: str,
                 parent: QWidget,
                 start: Callable[[Callable[[Task], object]], Task],
                 leaves: Leaves = lambda _n: []):
        super().__init__(tr("save.journalui.all_title"),
                         tr("save.journalui.all_yes"), work, name, named,
                         family, parent)
        self._leaves = leaves
        self._got: dict[tuple[bool, bool], Preview] = {}
        self._listed = False
        self._list: QPushButton | None = None
        self._col.addWidget(self._label(
            tr("save.journalui.all_which"), 15))
        self._main = self._tick(tr("save.journalui.all_main"), False,
                                self._show)
        self._faction = self._tick(tr("save.journalui.all_faction"), True,
                                   self._show)
        for w in (self._main, self._faction):
            self._col.addWidget(w)
        self._col.addLayout(self._said)
        self._col.addStretch(1)
        self._first = self._main
        self._show()
        ahead = work.ahead()
        self._task = start(lambda t: {
            c: ahead(*c) for c in self._CHOICES if not t.cancelled()})
        self._task.finished.connect(self._ready)

    @property
    def got(self) -> Preview | None:
        """What was chosen, or None while that isn't known."""
        return self._got.get((self._main.isChecked(),
                              self._faction.isChecked()))

    def done(self, code: int) -> None:
        self._task.cancel()
        super().done(code)

    def _ready(self) -> None:
        if self._task.cancelled():
            return
        self._got = self._task.result or dict.fromkeys(
            self._CHOICES,
            Preview(why=tr("save.journalui.all_failed")))
        self._show()

    def _show(self) -> None:
        _clear(self._said)
        self._list = None
        got = self.got
        if not self._main.isChecked() and not self._faction.isChecked():
            self._end_with(tr("save.journalui.all_choose"))
            return
        if got is None:
            self._say(tr("save.journalui.all_working"))
            self._end_with("")
            self.yesButton.setEnabled(False)
            return
        w, p = self._work, got.plan
        if got.quests:
            n = sum(w.ends(k, p) for k in got.quests)
            stay = sum(w.keeps_open(k) for k in got.quests)
            if n:
                self._say(trn("save.journalui.all_completed", n), "gold", 16)
            if stay:
                self._say(trn("save.journalui.all_kept_open", stay), "gold",
                          14 if n else 16)
            self._say(tr("save.journalui.all_skips"))
            if not self._room_from(got.space, self._leaves(got.space.moves)) \
                    and got.slots:
                self._point(trn("save.journalui.all_slots", got.slots))
            if p.taken:
                self._point(tr("save.journalui.all_takes"))
            self._wont_get(got)
            if n:
                self._point(tr("save.all.achievements"))
            self._camp_moves(got)
            if any(w.book.quests[k].story for k in got.quests):
                self._say(tr("save.journalui.all_story"), "gold")
        self._stops_at(got)
        self._left_out(got)
        self._end_with(got.why)

    def _stops_at(self, got: Preview) -> None:
        """Where the main story has to be played."""
        if not got.play or not got.quests:
            return
        up_to = tr("save.journalui.main_up_to",
                   quest=self._names((got.up_to,))) \
            if got.up_to and self._named(got.up_to) else ""
        story = [k for k in got.quests if self._work.book.quests[k].story]
        if any(self._work.book.quests[k].story and k not in got.plan.bad
               and self._work.comes_before(k, got.play[0]) for k in got.out):
            # those that come next have no room; the rest is said with them
            if up_to:
                self._say(f"{up_to} " + (
                    tr("save.journalui.main_after_no_numbers")
                    if got.no_numbers else
                    tr("save.journalui.main_after_no_room")), "gold")
            else:
                self._say(tr("save.journalui.main_next_no_numbers")
                          if got.no_numbers else
                          tr("save.journalui.main_next_no_room"), "gold")
            return
        play = self._names(got.play)
        n = len(got.play)
        # the first of two only starts the other one
        where = tr("save.journalui.main_other_there") if n == 1 else \
            tr("save.journalui.main_other_in",
               quest=self._names(got.play[1:])) \
            if self._named(got.play[1]) else \
            tr("save.journalui.main_other_second")
        self._say(" ".join(filter(None, (
            up_to or (tr("save.journalui.main_stops") if got.up_to else
                      "" if story else tr("save.journalui.main_none")),
            tr("save.journalui.main_comes_to", quests=play)
            if story and not got.up_to else
            trn("save.journalui.main_after_that", n, quests=play),
            where))), "gold")
        text = trn("save.journalui.main_do_again", got.behind, quests=play)
        if got.again:
            text += " " + tr("save.journalui.main_more_like_this")
        self._say(text)

    def _left_out(self, got: Preview) -> None:
        p, w = got.plan, self._work
        steps = [(k, s, item) for k in got.quests
                 for s, item in p.left.get(k, ())]
        cant = len(got.out) - got.no_room
        parts = [text for n, text in (
            (got.dlc, trn("save.journalui.left_dlc", got.dlc)),
            (got.no_room, trn("save.journalui.left_no_numbers", got.no_room)
             if got.no_numbers else
             trn("save.journalui.left_no_room", got.no_room)),
            (cant, trn("save.journalui.left_cant", cant)),
            (len(steps), trn("save.journalui.left_steps", len(steps))))
            if n > 0]
        if not parts:
            return
        self._say(tr("save.journalui.left_out", what=comma_list(parts)))
        if got.no_room and got.quests:
            first = got.space.first
            self._say(tr("save.journalui.again_numbers")
                      if got.no_numbers else " ".join(filter(None, (
                          tr("save.journalui.again_room_first",
                             first=f"{first:,}") if first else
                          tr("save.journalui.again_room"),
                          trn("save.journalui.again_slots", got.later)
                          if got.later else "",
                          tr("save.journalui.again_no_moves")
                          if got.space.moves else ""))))
        if not got.out and not steps:
            return
        self._list = self._list_button(
            tr("save.journalui.list_hide") if self._listed
            else tr("save.journalui.list_show"),
            self._toggle)
        if not self._listed:
            return
        hidden = Counter(why for k, why in got.out.items()
                         if not self._named(k))
        rows = [(self._name(k), why) for k, why in got.out.items()
                if self._named(k)]
        rows += [(trn("save.journalui.list_unmet", n), why)
                 for why, n in hidden.items()]
        for of, why in rows:
            self._say(tr("save.journalui.list_row", quest=of, why=why), "dim",
                      13)
        for k, s, item in steps:
            title = w.book.names.get(s, "")
            why = " ".join((
                tr("save.journalui.list_step", step=title,
                   items=w.items_text({item: 1})), w.how_to_get(item))) \
                if title and w.knows_task(s) else \
                tr("save.journalui.list_step_hidden")
            self._say(tr("save.journalui.list_row", quest=self._name(k),
                         why=why), "dim", 13)

    def _toggle(self) -> None:
        self._listed = not self._listed
        self._show()
        if self._list is not None:
            self._list.setFocus()           # it was made anew
