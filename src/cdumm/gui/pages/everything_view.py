"""The save editor's part "Everything": how far a save is, thing by thing,
what CDUMM can still complete now, what is left for the player and why, and
one button that puts all that can be completed into the changes.

``cdumm.engine.save_everything`` works it out, on a copy of the save.
"""
from __future__ import annotations

import logging
from collections.abc import Callable

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QSizePolicy,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    IndeterminateProgressBar,
    PrimaryPushButton,
    SmoothScrollArea,
)

from cdumm.engine import save_camp as C
from cdumm.engine import save_everything as E
from cdumm.engine import save_place as L
from cdumm.engine import save_supplies as U
from cdumm.engine.mod_maker_data import Catalog
from cdumm.engine.save_editor import OpenSave
from cdumm.engine.save_people import SAFE
from cdumm.gui.pages.bulk_dialogs import CRESSETS, _Bulk, cressets_too
from cdumm.gui.pages.mod_maker_widgets import Task, button, colours, label
from cdumm.gui.pages.quest_dialogs import _clear
from cdumm.gui.pages.skill_tree_view import _end
from cdumm.gui.pages.world_map_view import WAITS, _Check
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["EverythingDialog", "EverythingView"]

#: how wide it gets, so a button stays near what it is for
_WIDEST = 1100

#: how an area is called in "This completes 3 ..."
_IN_WORDS = {
    E.STORY: "save.all.completes_story",
    E.FACTION: "save.all.completes_faction",
    E.CHALLENGES: "save.all.completes_challenges",
    E.KNOWLEDGE: "save.all.completes_knowledge",
    E.MET: "save.all.completes_met",
    E.TRUST: "save.all.completes_trust",
    E.SKILLS: "save.all.completes_skills",
    E.NEXUSES: "save.all.completes_nexuses",
    E.MAP: "save.all.completes_map"}


def size_button(doc: OpenSave) -> str:
    """What the button for the size of the Private Storage says, or "" when
    there is nothing to press."""
    now = doc.camp_change
    if now is not None:
        return tr("save.all.size_keep", n=f"{doc.storage_size:,}")
    if doc.camp_is_mine:
        return tr("save.all.size_back", n=f"{doc.storage_before:,}")
    return "" if doc.why_not_full() else \
        tr("save.all.size_make", n=f"{C.FULL_SIZE:,}")


def size_text(doc: OpenSave) -> str:
    """What to know of the 1,000 slots on the way to everything, or "" when
    there is nothing to do about them."""
    size, fills = doc.storage_size, doc.storage_fills
    if doc.storage_note or doc.camp_change is False:
        return ""
    if doc.camp_change:
        return tr("save.all.size_in_changes")
    if fills < size and not doc.camp_doubt:
        return tr("save.all.size_first_only", n=f"{fills:,}")
    if size >= C.FULL_SIZE:
        return ""
    if why := doc.why_not_full():
        return tr("save.all.size_now_why", n=f"{size:,}", why=why)
    return tr("save.all.size_now", n=f"{size:,}", full=f"{C.FULL_SIZE:,}")


#: the title of the part about where the camp is
PLACE = "save.all.place_title"


def place_button(doc: OpenSave) -> str:
    """What the button that puts the character in the camp says."""
    return tr("save.all.place_stay" if doc.goes_to_camp else
              "save.all.place_go")


def place_texts(doc: OpenSave) -> tuple[str, ...]:
    """Where the camp is, and what putting the character there means."""
    camp = doc.camp_place
    if camp.spot is None:
        return (camp.why,)
    where = tr("save.all.place_moves" if camp.moves else
               "save.all.place_city" if camp.spot is L.CITY else
               "save.all.place_hill")
    if doc.goes_to_camp:
        return where, tr("save.all.place_will")
    return where, doc.why_not_go() or tr("save.all.place_can")


def camp_text(doc: OpenSave) -> str:
    """What the button for the camp's resources does, or why there is
    none."""
    if doc.stock_note:
        return doc.stock_note
    if not doc.stock:
        return tr("save.all.camp_none")
    left = {card: s for card, s in doc.stock.items() if s.value < s.hi}
    stay = [name for name, _why in doc.stock_missing]
    stays = trn("save.all.camp_stays", len(stay),
                names=E.listed(stay)) if stay else ""
    if not left:
        full = tr("save.all.camp_in_changes" if any(
            s.changed for s in doc.stock.values()) else
            "save.all.camp_full_others" if stay else "save.all.camp_full")
        return f"{full} {stays}".rstrip()
    # an amount that was above the limit before it was lowered here
    more = [left.pop(card) for card, s in list(left.items())
            if s.hi == s.original and (
                s.hi > U.MOST or card == f"{U.CARD}{U.CONTRIBUTION}")]
    points = left.pop(f"{U.CARD}{U.CONTRIBUTION}", None)
    return " ".join(filter(None, (
        tr("save.all.camp_free", most=f"{U.MOST:,}",
           names=E.listed(s.label for s in left.values())) if left else "",
        tr("save.all.camp_points", name=points.label) if points else "",
        *(tr("save.all.camp_as_it_was", name=s.label, n=f"{s.hi:,}")
          for s in more),
        stays, tr("save.all.camp_untried"))))


def steps_for(got: E.Everything, name: Callable[[int], str],
              changed: bool = False) -> list[str]:
    """What the player has to do, one after the other, for all there is.
    ``name`` gives a quest's title, "" when he hasn't come to it, and
    ``changed`` says whether there is something to save."""
    out = []
    if got.waiting and not got.unsaved:
        if changed:
            out.append(tr("save.all.step_save_first"))
        out.append(trn("save.all.step_waiting", got.waiting))
    elif got.new or got.unsaved:
        n = got.space.moves
        press = tr("save.all.step_complete" if got.new else
                   "save.all.step_save")
        out.append(f"{press} {trn('save.all.step_moves', n)}" if n
                   else press)
        out.append(tr("save.all.step_load"))
    n = got.quests.no_room + got.sealed.full + got.sealed.kept
    if n:
        first = got.space.first
        out.append(" ".join((
            tr("save.all.step_room_first", first=f"{first:,}") if first
            else tr("save.all.step_room"),
            trn("save.all.step_wait_one" if n == 1 else
                "save.all.step_wait_many", got.lacks, waiting=f"{n:,}"),
            tr("save.all.step_more_room"))))
    if got.quests.play:
        names = [name(k) for k in got.quests.play]
        # the first of two only starts the other one
        first, last = names[0], names[-1]
        out.append(" ".join((
            tr("save.all.play_unnamed") if not any(names) else
            tr("save.all.play_one", quest=last) if len(names) == 1 else
            tr("save.all.play_two", first=first, second=last)
            if first and last else
            tr("save.all.play_two_first", first=first) if first else
            tr("save.all.play_two_second", second=last),
            tr("save.all.play_then"))))
    if out and got.rounds:
        out.append(tr("save.all.step_again"))
    return out


class _Bar(QWidget):
    """How much is done, how much the changes add, and how much more can be."""

    def __init__(self, area: E.Area):
        super().__init__()
        self._area = area
        self.setFixedHeight(8)
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Policy.Expanding,
                           QSizePolicy.Policy.Fixed)

    def paintEvent(self, _event) -> None:
        a, c = self._area, colours()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        box = QRectF(self.rect())
        p.setBrush(QColor(c["line"]))
        p.drawRoundedRect(box, 4, 4)
        done, soon = a.have + max(0, a.chosen), max(0, a.adds)
        for n, colour, alpha in ((done + soon, "good", 90), (done, "good",
                                                             255)):
            if n and a.total:
                paint = QColor(c[colour])
                paint.setAlpha(alpha)
                p.setBrush(paint)
                w = max(8.0, box.width() * min(1.0, n / a.total))
                x = box.width() - w if self.isRightToLeft() else 0.0
                p.drawRoundedRect(QRectF(x, 0, w, box.height()), 4, 4)
        p.end()


class EverythingView(QWidget):
    """How far a save is, and the button for all that is left."""

    #: the changes were made: what there was before, to take them back
    completed = Signal(object)
    #: the size of the Private Storage is to change
    bigger = Signal()
    #: the camp's resources are to be filled up
    filled = Signal()
    #: the character is to be put in the camp, or not any more
    placed = Signal()

    def __init__(self, parent: QWidget | None = None):
        super().__init__(parent)
        self._doc: OpenSave | None = None
        self._catalog: Catalog | None = None
        #: what was worked out, for which changes
        self._got: E.Everything | None = None
        self._of: tuple | None = None
        self._tasks: list[Task] = []
        self._helpers: list[Task] = []
        self._open: set[str] = set()        # areas whose rest is shown
        self._closed = False
        self._family = ""
        #: another part of the save editor reads the game's files first
        self.waits = False
        self._build()
        self.destroyed.connect(
            lambda *_a, of=(self._tasks, self._helpers): [
                _end(t) for t in of])

    # -- building -------------------------------------------------------

    def _build(self) -> None:
        col = QVBoxLayout(self)
        col.setContentsMargins(0, 0, 0, 0)
        self._pages = QStackedWidget()
        col.addWidget(self._pages)
        wait = QWidget()
        inside = QVBoxLayout(wait)
        inside.setContentsMargins(0, 0, 22, 0)
        inside.addStretch(1)
        self._wait_text = label("", "dim", 14, wrap=True)
        self._wait_text.setAlignment(Qt.AlignmentFlag.AlignCenter)
        inside.addWidget(self._wait_text)
        inside.addSpacing(12)
        self._wait_bar = IndeterminateProgressBar(start=False)
        self._wait_bar.setFixedWidth(240)
        self._wait_bar.setAccessibleName(tr("save.all.loading"))
        inside.addWidget(self._wait_bar, 0, Qt.AlignmentFlag.AlignCenter)
        inside.addStretch(1)
        self._pages.addWidget(wait)
        area = SmoothScrollArea()
        area.setAccessibleName(tr("save.all.everything"))
        area.setWidgetResizable(True)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        inner.setObjectName("everythingInner")
        inner.setMaximumWidth(_WIDEST)
        rows = QVBoxLayout(inner)
        rows.setContentsMargins(0, 14, 22, 18)
        rows.setSpacing(12)
        rows.addWidget(self._build_top())
        self._table = QFrame()
        self._table.setProperty("mm", "card")
        self._grid = QGridLayout(self._table)
        self._grid.setContentsMargins(14, 8, 10, 8)
        self._grid.setHorizontalSpacing(14)
        self._grid.setVerticalSpacing(4)
        self._grid.setColumnStretch(1, 1)
        rows.addWidget(self._table)
        rows.addWidget(self._build_size())
        rows.addWidget(self._build_place())
        rows.addWidget(self._build_camp())
        self._steps_box = QFrame()
        self._steps_box.setProperty("mm", "notice")
        self._steps = QVBoxLayout(self._steps_box)
        self._steps.setContentsMargins(14, 10, 14, 11)
        self._steps.setSpacing(5)
        rows.addWidget(self._steps_box)
        self._locked = label("", "dim", 12, wrap=True)
        rows.addWidget(self._locked)
        rows.addWidget(label(tr("save.all.only_there"), "dim", 12,
                             wrap=True))
        rows.addStretch(1)
        area.setWidget(inner)
        area.enableTransparentBackground()
        inner.setStyleSheet("#everythingInner { background: transparent; }")
        self._pages.addWidget(area)

    def _build_top(self) -> QWidget:
        box = QFrame()
        box.setProperty("mm", "notice")
        row = QHBoxLayout(box)
        row.setContentsMargins(14, 10, 14, 11)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        self._title = label("", "", 15, bold=True, wrap=True)
        self._text = label("", "label", 13, wrap=True)
        words.addWidget(self._title)
        words.addWidget(self._text)
        row.addLayout(words, 1)
        self.button = PrimaryPushButton(
            tr("save.all.complete_button"))
        self.button.setMinimumWidth(180)
        self.button.clicked.connect(self._ask)
        row.addWidget(self.button, 0, Qt.AlignmentFlag.AlignVCenter)
        return box

    def _build_size(self) -> QWidget:
        """The offer to give the Private Storage all its slots."""
        self._size_box = QFrame()
        self._size_box.setProperty("mm", "notice")
        row = QHBoxLayout(self._size_box)
        row.setContentsMargins(14, 10, 14, 11)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(tr("save.all.size_title",
                                 n=f"{C.FULL_SIZE:,}"),
                              "", 13, bold=True, wrap=True))
        self._size_text = label("", "label", 13, wrap=True)
        words.addWidget(self._size_text)
        row.addLayout(words, 1)
        self.size_button = button("", "plain", 32, 13)
        self.size_button.setMinimumWidth(180)
        self.size_button.clicked.connect(lambda: self.bigger.emit())
        row.addWidget(self.size_button, 0, Qt.AlignmentFlag.AlignVCenter)
        return self._size_box

    def _show_size(self) -> None:
        doc = self._doc
        text = size_text(doc)
        self._size_text.setText(text)
        self._size_box.setVisible(bool(text))
        # to go back is for the storage's own list
        press = "" if doc.camp_change is None and doc.camp_is_mine \
            else size_button(doc)
        self.size_button.setText(press)
        self.size_button.setVisible(bool(press))

    def _build_camp(self) -> QWidget:
        """The offer to fill up the camp's resources."""
        self._camp_box = QFrame()
        self._camp_box.setProperty("mm", "notice")
        row = QHBoxLayout(self._camp_box)
        row.setContentsMargins(14, 10, 14, 11)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(tr("save.all.camp_title"), "", 13, bold=True,
                              wrap=True))
        self._camp_text = label("", "label", 13, wrap=True)
        words.addWidget(self._camp_text)
        row.addLayout(words, 1)
        self.camp_button = button(tr("save.all.camp_fill"), "plain", 32,
                                  13)
        self.camp_button.setMinimumWidth(180)
        self.camp_button.clicked.connect(lambda: self.filled.emit())
        row.addWidget(self.camp_button, 0, Qt.AlignmentFlag.AlignVCenter)
        return self._camp_box

    def _show_camp(self) -> None:
        self._camp_text.setText(camp_text(self._doc))
        self.camp_button.setVisible(not self._doc.stock_full)

    def _build_place(self) -> QWidget:
        """Where the camp is, and the offer to put the character there."""
        self._place_box = QFrame()
        self._place_box.setProperty("mm", "notice")
        row = QHBoxLayout(self._place_box)
        row.setContentsMargins(14, 10, 14, 11)
        row.setSpacing(16)
        words = QVBoxLayout()
        words.setSpacing(2)
        words.addWidget(label(tr(PLACE), "", 13, bold=True, wrap=True))
        self._place_text = label("", "label", 13, wrap=True)
        words.addWidget(self._place_text)
        row.addLayout(words, 1)
        self.place_button = button("", "plain", 32, 13)
        self.place_button.setMinimumWidth(180)
        self.place_button.clicked.connect(lambda: self.placed.emit())
        row.addWidget(self.place_button, 0, Qt.AlignmentFlag.AlignVCenter)
        return self._place_box

    def _show_place(self) -> None:
        doc = self._doc
        self._place_box.setVisible(doc.camp_place.spot is not None)
        self._place_text.setText(" ".join(place_texts(doc)))
        self.place_button.setText(place_button(doc))
        self.place_button.setVisible(doc.goes_to_camp or not doc.why_not_go())

    # -- a save ---------------------------------------------------------

    @property
    def loading(self) -> Task | None:
        """The worker, while it reads."""
        return next(iter(self._tasks), None)

    def show_everything(self, doc: OpenSave | None, catalog: Catalog | None
                        ) -> None:
        """How far a save is, or that this can't be told."""
        if doc is not self._doc:
            self._got = self._of = None
        self._doc, self._catalog = doc, catalog
        if doc is None or catalog is None:
            self._wait(tr("save.all.no_game"), False)
            return
        if self._got is not None and self._of == doc.changes_now():
            self._show()
            return
        if self._got is None:
            self._wait(tr("save.all.working_out")
                       + (tr(WAITS) if self.waits else ""), True)
        else:
            self._show_size()               # it needs no working out
            self._show_place()
            self._show_camp()
        self.button.setEnabled(False)       # until it is known anew
        if self._tasks or self._closed:
            return
        of = doc.changes_now()
        task = Task(lambda t: self._look(doc, of, E.Ways(), t), self)
        self._tasks.append(task)
        task.of = doc, of
        task.finished.connect(self._loaded)
        task.start()

    @staticmethod
    def _look(doc: OpenSave, changes: tuple, ways: E.Ways, task: Task
              ) -> E.Everything | None:
        """For a worker: what all of it means with these changes."""
        for read in (doc.open_map, doc.open_people, doc.open_journal):
            if read(task.cancelled) is None or task.cancelled():
                return None
        return E.look(doc.twin(changes), ways, task.cancelled)

    def _loaded(self) -> None:
        if not self._tasks or not self._tasks[0].isFinished():
            return
        task = self._tasks.pop()
        task.deleteLater()
        if self._closed:
            return
        if task.of[0] is not self._doc or task.cancelled():
            self.show_everything(self._doc, self._catalog)
            return
        if task.error is not None or task.result is None:
            # not its text, which can hold a path
            logger.warning("save editor: everything not worked out: %s",
                           type(task.error).__name__)
            self._wait(tr("save.all.unread"), False)
            return
        self._got, self._of = task.result, task.of[1]
        self._wait_bar.stop()
        # the changes may be others by now, which this asks for again
        self.show_everything(self._doc, self._catalog)

    def _wait(self, text: str, busy: bool) -> None:
        self._wait_text.setText(text)
        self._wait_bar.setVisible(busy)
        if busy:
            self._wait_bar.start()
        else:
            self._wait_bar.stop()
        self._pages.setCurrentIndex(0)

    def forget(self) -> None:
        """Another save is opened."""
        self._doc = self._got = self._of = None
        self._open.clear()

    def refresh(self) -> None:
        """Bring it in step with the changes."""
        if self._doc is not None:
            self.show_everything(self._doc, self._catalog)

    def stop(self, timeout_ms: int = 60000) -> bool:
        """End the threads; the view is going away."""
        self._closed = True
        over = [_end(t, timeout_ms) for t in (self._tasks, self._helpers)]
        return all(over)

    # -- showing it -----------------------------------------------------

    def _show(self) -> None:
        got = self._got
        self._pages.setCurrentIndex(1)
        self.button.setEnabled((got.new or got.more) and not got.why)
        self._locked.setText(got.locked)
        self._locked.setVisible(bool(got.locked))
        if got.why:
            title, text = tr("save.all.now_nothing"), got.why
        elif got.waiting and not got.unsaved:
            title, text = tr("save.all.now_load"), tr(
                "save.all.now_load_about")
            if got.new:
                text += " " + tr("save.all.now_load_more")
        elif got.new:
            title, text = tr("save.all.now_complete"), tr(
                "save.all.now_complete_about")
        elif any(a.chosen > 0 for a in got.areas):
            title, text = tr("save.all.now_chosen"), tr(
                "save.all.now_chosen_about")
        else:
            title, text = tr("save.all.now_done"), tr(
                "save.all.now_done_about")
        if got.more and not got.new and not got.why:
            text += " " + tr("save.all.now_choices")
        self._title.setText(title)
        self._text.setText(text)
        self._show_areas(got)
        self._show_size()
        self._show_place()
        self._show_camp()
        _clear(self._steps)
        steps = [] if got.why else steps_for(got, self._name,
                                              any(self._of))
        self._steps_box.setVisible(bool(steps))
        if steps:
            self._add_step(label(tr("save.all.steps"), "", 13, bold=True))
        for i, text in enumerate(steps, 1):
            line = QWidget()
            row = QHBoxLayout(line)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            row.addWidget(label(f"{i}.", "label", 13), 0,
                          Qt.AlignmentFlag.AlignTop)
            row.addWidget(label(text, "label", 13, wrap=True), 1)
            self._add_step(line)

    def _add_step(self, w: QWidget) -> None:
        self._steps.addWidget(w)
        w.show()

    def _name(self, quest: int) -> str:
        """A quest's title, "" while the player hasn't come to it."""
        quests = self._doc.journal.quests
        return quests.book.quests[quest].title \
            if quests.work.everything or quests.is_named(quest) else ""

    def _show_areas(self, got: E.Everything) -> None:
        at = self.focusWidget()
        focused = at.property("area") if at is not None else None
        _clear(self._grid)
        for i, text in enumerate(("", "", "save.all.col_done",
                                  "save.all.col_now", "save.all.col_left")):
            head = label(tr(text) if text else "", "dim", 12)
            if i == 2:
                head.setAlignment(Qt.AlignmentFlag.AlignRight)
            self._grid.addWidget(head, 0, i)
        row = 1
        for a in got.areas:
            self._grid.addWidget(label(a.title, "", 13, bold=True), row, 0)
            if a.why:
                self._grid.addWidget(label(a.why, "dim", 13, wrap=True),
                                     row, 1, 1, 4)
                row += 1
                continue
            bar = _Bar(a)
            done = {"n": f"{a.have + a.chosen:,}", "total": f"{a.total:,}"}
            bar.setAccessibleName(
                tr("save.all.area_done", area=a.title, **done))
            self._grid.addWidget(bar, row, 1, Qt.AlignmentFlag.AlignVCenter)
            much = label(tr("save.all.done_of", **done), "label", 13)
            much.setAlignment(Qt.AlignmentFlag.AlignRight
                              | Qt.AlignmentFlag.AlignVCenter)
            self._grid.addWidget(much, row, 2)
            now = label(
                f"+{a.adds:,}" if a.adds > 0 else
                tr("save.all.in_changes" if a.chosen > 0 else
                   "save.all.all_done" if not a.left else
                   "save.all.nothing_now"),
                "good" if a.adds > 0 or not a.left else
                "count" if a.chosen > 0 else "dim", 13)
            self._grid.addWidget(now, row, 3)
            n = sum(k for k, _why in a.left)
            if n and not got.why:
                shown = a.id in self._open
                b = button(tr("save.all.left_hide" if shown else
                              "save.all.left_why", n=f"{n:,}"),
                           "plain", 26, 12)
                b.setAccessibleName(
                    tr("save.all.left_of", area=a.title, n=f"{n:,}"))
                b.setProperty("area", a.id)
                b.clicked.connect(
                    lambda _on=False, i=a.id: self._toggle(i))
                self._grid.addWidget(b, row, 4)
                if focused == a.id:
                    b.setFocus()
                if shown:
                    row += 1
                    self._grid.addWidget(self._rest(a), row, 0, 1, 5)
            else:
                # the rows are as high as those with a button
                self._grid.setRowMinimumHeight(row, 26)
            row += 1
        for i in range(self._grid.count()):
            self._grid.itemAt(i).widget().show()

    def _rest(self, a: E.Area) -> QWidget:
        """What is left of an area, and why."""
        out = QWidget()
        rows = QGridLayout(out)
        rows.setContentsMargins(14, 0, 8, 8)
        rows.setHorizontalSpacing(10)
        rows.setVerticalSpacing(3)
        rows.setColumnStretch(1, 1)
        for i, (n, why) in enumerate(a.left):
            much = label(f"{n:,}", "label", 13)
            much.setAlignment(Qt.AlignmentFlag.AlignRight
                              | Qt.AlignmentFlag.AlignTop)
            rows.addWidget(much, i, 0)
            rows.addWidget(label(why, "dim", 13, wrap=True), i, 1)
        return out

    def _toggle(self, area: str) -> None:
        self._open ^= {area}
        self._show_areas(self._got)

    # -- doing it -------------------------------------------------------

    def _help_out(self, work: Callable[[Task], object]) -> Task:
        """A worker for the dialog. It ends by itself."""
        task = Task(work, self)
        self._helpers.append(task)

        def over() -> None:
            self._helpers.remove(task)
            task.deleteLater()
        task.finished.connect(over, Qt.ConnectionType.QueuedConnection)
        task.start()
        return task

    def _ask(self) -> None:
        doc, of = self._doc, self._of
        if self._got is None or self._tasks or of != doc.changes_now():
            return
        box = EverythingDialog(
            self._got, lambda ways: self._help_out(
                lambda t: self._look(doc, of, ways, t)),
            self._family, self.window())
        try:
            if box.exec() and box.got is not None and box.got.new \
                    and self._doc is doc and of == doc.changes_now():
                doc.take_over(box.got.changes)
                self.completed.emit(of)
        finally:
            box.deleteLater()


class EverythingDialog(_Bulk):
    """The one question before everything goes into the changes. ``first`` is
    what was worked out already, and ``start`` gives a worker for another
    choice."""

    _LAST = "save.all.experimental"

    def __init__(self, first: E.Everything,
                 start: Callable[[E.Ways], Task], family: str,
                 parent: QWidget):
        super().__init__(tr("save.all.ask_title"), tr("save.all.ask_yes"),
                         family, parent)
        self._start = start
        self._all: dict[E.Ways, E.Everything | None] = {E.Ways(): first}
        self._tasks: dict[E.Ways, Task] = {}
        story = next(a for a in first.areas if a.id == E.STORY)
        self._story = self._plain = self._lit = self._gifts = None
        if story.adds > 0:
            self._story = self._add_tick(tr("save.all.tick_story"), True)
        if first.sealed.more:
            self._plain = self._add_tick(
                trn("save.all.tick_plain", first.sealed.more), False)
        #: how many Abyss Cressets could be completed
        self._unlit = first.sealed.unlit
        if self._unlit:
            self._lit = self._add_tick(cressets_too(self._unlit), False)
        if first.owed:
            self._gifts = self._add_tick(
                trn("save.all.tick_gifts", first.owed), False)
        self._col.addLayout(self._said)
        self._col.addStretch(1)
        self._first = self._story or self._plain or self._lit \
            or self._gifts or self.cancelButton
        self._show()

    def _add_tick(self, text: str, on: bool) -> _Check:
        out = self._tick(text, on, self._show)
        self._col.addWidget(out)
        return out

    @property
    def ways(self) -> E.Ways:
        """What is chosen."""
        def on(c: _Check | None, else_: bool) -> bool:
            return else_ if c is None else c.isChecked()
        return E.Ways(on(self._story, True), on(self._plain, False),
                      on(self._lit, False), on(self._gifts, False))

    @property
    def got(self) -> E.Everything | None:
        """What that means, None while it isn't known."""
        return self._all.get(self.ways)

    def done(self, code: int) -> None:
        for t in self._tasks.values():
            t.cancel()
        self._tasks.clear()
        super().done(code)

    def _ready(self) -> None:
        for ways, task in list(self._tasks.items()):
            if task.isFinished():
                self._all[ways] = task.result
                del self._tasks[ways]
        self._show()

    def _show(self) -> None:
        _clear(self._said)
        ways = self.ways
        if ways not in self._all:
            if ways not in self._tasks:
                task = self._tasks[ways] = self._start(ways)
                # a slot of this object, so it runs on the UI thread
                task.finished.connect(self._ready)
            self._say(tr("save.all.ask_working_out"))
            self._end_with("")
            self.yesButton.setEnabled(False)
            return
        got = self._all[ways]
        if got is None:
            self._end_with(tr("save.all.ask_unread"))
            return
        self._explain(got)
        self._end_with("" if got.new else tr(
            "save.all.ask_nothing_more" if got.more else
            "save.all.ask_nothing"))

    def _explain(self, got: E.Everything) -> None:
        many = [trn(_IN_WORDS[a.id], a.adds) for a in got.areas
                if a.adds > 0]
        if many:
            self._say(tr("save.all.completes", what=E.listed(many)),
                      "gold", 15)
        lost = list(got.lost)
        if got.hidden:
            lost.append(trn("save.all.lost_hidden", got.hidden))
        if lost:
            text = tr("save.all.lost", what=E.commas(lost))
            if got.hidden:
                text += " " + tr("save.all.lost_see")
            self._say(text, "gold")
        if got.trust.full:
            self._say(trn("save.all.gifts_lost", got.trust.full), "gold")
        quests = got.quests
        story = next(a for a in got.areas if a.id == E.STORY).adds > 0
        if quests.quests:
            text = tr("save.all.skip_scenes")
            if story:
                text += " " + tr("save.all.skip_story")
            self._point(text)
        if quests.quests or got.sealed.ended:
            slots = quests.slots + got.sealed.slots
            if got.space.moves or got.space.gifts:
                slots = 0                   # said below
            text = tr("save.all.on_load")
            if slots:
                text += " " + trn("save.all.on_load_slots", slots)
            self._point(text)
            self._room_from(got.space, got.moved)
        if got.sealed.cressets:
            self._point(tr(CRESSETS))
        if left := got.sealed.full_cressets:
            self._point(trn("save.all.cressets_no_room", left))
        for n, why in got.sealed.other:
            self._say(trn("save.all.challenges_left_out", n, why=why),
                      "dim", 13)
        if quests.plan.taken:
            self._point(tr("save.all.quests_take"))
        if got.trust.held and not got.trust.full:
            self._point(trn("save.all.gifts_held", got.trust.held,
                            safe=SAFE))
        if got.marks:
            self._point(tr("save.all.marks", what=E.commas(
                tr("save.all.mark", what=title, n=f"{n:,}")
                for title, n in got.marks)))
        if got.ticked:
            self._point(trn("save.all.ticks_steps", got.ticked))
        if got.skills.raised:
            self._point(tr("save.all.skills_free"))
        for text in got.notes:
            self._point(text)
        if n := got.skills.research:
            self._point(trn("save.all.research_gone", n))
        if got.research:
            self._point(tr("save.all.research_over",
                           names=E.commas(got.research)))
        self._point(tr("save.all.names_ahead"))
        self._point(tr("save.all.achievements"))
        if got.rounds:
            self._point(tr("save.all.one_round"))
        for text in got.failed:
            self._say(tr("save.all.left_out", why=text), "bad", 13)
        text = tr("save.all.until_you_save")
        if quests.quests:
            text += " " + tr("save.all.until_quests")
        self._point(text)
