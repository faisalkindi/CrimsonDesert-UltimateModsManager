"""The main and the faction quests of one save: how far each one is, and
which line of a quest the game shows on screen, which can be changed. So can
whether a quest is completed or starts anew: that is ``quest_edits``, in
:attr:`SaveQuests.work`.

Qt-free. ``quest_tables`` says what the game's files hold. A
:class:`SaveQuests` is a part of ``save_journal.JournalEdits``, whose list of
edits it shares.

MEASURED ON GAME 2.07.03 AND TEN SAVES
--------------------------------------
* Quests are rows of ``_questStateList``; their steps and the lines of those
  are rows of ``_missionStateList``. State 5 is finished.
* State 2 is running, but the game runs hundreds of steps the player never
  heard of. What has ``_uiState`` 1 as well was on show.
* Quests that gather what a people ask for stay at state 2 when all their
  steps are finished. They are called done here.
* What the game shows on screen is ``_savedTraceMissionKey``: in each save a
  line that runs and is on show, of a step that runs.

Nothing here says that a quest *can* start: the links between quests don't
tell all it needs.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping

from cdumm.engine import save_file as F
from cdumm.engine.quest_edits import FINISH, QuestEdits
from cdumm.engine.quest_tables import (
    Objective,
    Quest,
    QuestBook,
    QuestStep,
)
from cdumm.i18n import tr

__all__ = ["DONE", "NOW", "TRACE", "TRACK", "UNMET", "SaveQuests"]

#: what comes before the key of the line to show on screen
TRACK = "journal/track/"
#: how a quest, a step or a line is: finished, going on, or neither yet
DONE, NOW, UNMET = "done", "now", "unmet"
#: the block's own fields that are needed to change what is shown
TRACE = "_savedTraceMissionKey"
_SPOT = "_savedTraceSelfDestinationData"

_RUNS, _FINISHED = 2, 5


class SaveQuests:
    """The quests of an open save. ``rows`` are its steps by key and
    ``states`` the states of its quests, as ``save_journal`` read them."""

    def __init__(self, book: QuestBook, block: F.Obj | None,
                 states: Mapping[int, int | None],
                 rows: Mapping[int, F.Obj],
                 edits: dict[tuple[str, str], int]):
        self.book = book
        #: why nothing is known about them, or ""
        self.note = "" if block is not None else (
            tr("save.quests.quests_unknown"))
        self._states, self._rows, self.edits = states, rows, edits
        #: the quests to complete or to start anew, None when nobody can
        self.work: QuestEdits | None = None
        #: a line -> its quest, its step and itself
        self._lines = {o.key: (q, s, o) for q in book.quests.values()
                       for s in q.steps for o in s.objectives}
        self._was, self._shut = 0, self.note
        if block is not None:
            has = {f.name: (f.kind, f.size) for f in block.type.fields}
            if has.get(TRACE) != (0, 4) or _SPOT not in has:
                self._shut = tr("save.quests.tracking_unknown")
            else:
                self._was = block.int(TRACE, 0)
                if block.raw(_SPOT) is not None:
                    self._shut = tr("save.quests.tracks_own_spot")

    # -- how it stands --------------------------------------------------

    def _row(self, key: int) -> tuple[int | None, bool]:
        """The state of a step or a line, and whether it was on show."""
        x = self._rows.get(key)
        return (None, False) if x is None else (
            x.int("_state"), x.int("_uiState") == 1)

    def _unloaded(self, key: int) -> bool | None:
        """Whether the player had come to a step or a goal that CDUMM
        finished and the game hasn't loaded since: he hasn't done it. None
        for all others."""
        return self.work.unloaded.get(key) if self.work is not None else None

    def line_state(self, key: int) -> str:
        state, shown = self._row(key)
        if (was_there := self._unloaded(key)) is not None:
            return NOW if was_there and shown else UNMET
        return DONE if state == _FINISHED \
            else NOW if state == _RUNS and shown else UNMET

    def step_state(self, step: QuestStep) -> str:
        state, _shown = self._row(step.key)
        unloaded = self._unloaded(step.key) is not None
        if state == _FINISHED and not unloaded:
            return DONE
        return NOW if (unloaded or state == _RUNS) and any(
            self.line_state(o.key) != UNMET for o in step.objectives) \
            else UNMET

    def is_finished(self, quest: Quest) -> bool:
        """Whether the game itself calls a quest finished."""
        return self._states.get(quest.key) == _FINISHED

    def state(self, quest: Quest) -> str:
        """``DONE`` also when only all of its steps are."""
        of = {self.step_state(s) for s in quest.steps}
        return DONE if self.is_finished(quest) or of == {DONE} \
            else NOW if of - {UNMET} else UNMET

    def steps(self, quest: Quest) -> tuple[int, int]:
        """How many steps are finished, and how many there are."""
        done = sum(self.step_state(s) == DONE for s in quest.steps)
        return done, len(quest.steps)

    def is_met(self, key: int) -> bool:
        """Whether the player knows a quest, also one that was reset."""
        return self.state(self.book.quests[key]) != UNMET \
            or self.work is not None and self.work.will_restart(key)

    def is_named(self, key: int) -> bool:
        """Whether a quest is called by its name: the player knows it, or
        completed it here, also when the game hasn't loaded that yet."""
        return self.is_met(key) \
            or self.work is not None and self.work.will_finish(key)

    def shown(self, quest: Quest, everything: bool) -> tuple[str, str]:
        """The text and the picture for a quest: its own, or those of its
        first step that has one. Without ``everything`` only of a step the
        player has come to, or of any when he completed the quest here."""
        everything = everything or self.work is not None \
            and self.work.will_finish(quest.key)
        steps = [s for s in quest.steps
                 if everything or self.step_state(s) != UNMET]
        return (quest.about or next((s.about for s in steps if s.about), ""),
                quest.picture or next(
                    (s.picture for s in steps if s.picture), ""))

    # -- what the game shows on screen ----------------------------------

    @property
    def track_note(self) -> str:
        """Why no line can be chosen, or ""."""
        return self._shut

    def chosen(self, edits: Mapping[tuple[str, str], int] | None = None
               ) -> int:
        """The line these edits put on screen, or 0."""
        return next((int(card.removeprefix(TRACK)) for card, _on in (
            self.edits if edits is None else edits)
            if card.startswith(TRACK)), 0)

    def untrack(self) -> None:
        """Take back the change to the line on screen."""
        for c in [c for c in self.edits if c[0].startswith(TRACK)]:
            del self.edits[c]

    @property
    def tracked(self) -> int:
        """The line on screen, with the change to it."""
        return self.chosen() or self._was

    @property
    def was_tracked(self) -> int:
        return self._was

    @property
    def follows_unknown(self) -> bool:
        """Whether the line on screen is of no quest in this book."""
        return bool(self.tracked) and self.tracked not in self._lines

    def line(self, key: int
             ) -> tuple[Quest, QuestStep, Objective] | None:
        return self._lines.get(key)

    def why_track(self, key: int) -> str:
        """Why a line can't be put on screen, or ""."""
        if self._shut:
            return self._shut
        got = self._lines.get(key)
        if got is None:
            return tr("save.quests.no_such_step")
        quest, step, _line = got
        card = self.work.card(quest.key) if self.work is not None else ""
        if card:
            return tr("save.quests.track_completed") \
                if card.startswith(FINISH) else tr("save.quests.track_reset")
        if self.line_state(key) == DONE:
            return tr("save.quests.track_done")
        if key != self._was and (self._row(step.key)[0] != _RUNS
                                 or self.line_state(key) != NOW):
            return tr("save.quests.track_not_given")
        return ""

    def trackable(self, quest: Quest) -> list[Objective]:
        return [o for s in quest.steps for o in s.objectives
                if not self.why_track(o.key)]

    def current(self, keys: Iterable[int]) -> int:
        """The quest to look at first of these: the one followed, or the
        last one going on, one with a step to do before others, or the last
        one done, or the first."""
        keys = list(keys)
        got = self._lines.get(self.tracked)
        if got and got[0].key in keys:
            return got[0].key
        state = {k: self.state(self.book.quests[k]) for k in keys}
        busy = [k for k in keys if state[k] == NOW and any(
            self.step_state(s) == NOW for s in self.book.quests[k].steps)]
        for of in (busy, *([k for k in keys if state[k] == wanted]
                           for wanted in (NOW, DONE))):
            if of:
                return max(of, key=self._newest)
        return keys[0] if keys else 0

    def _newest(self, key: int) -> int:
        """When the newest step of a quest began."""
        return max((x.int("_branchedTime", 0)
                    for s in self.book.quests[key].steps
                    if self.step_state(s) != UNMET
                    and (x := self._rows.get(s.key)) is not None),
                   default=0)

    def track_text(self, key: int) -> str:
        quest, _step, line = self._lines[key]
        return tr("save.quests.now_tracked", step=line.title,
                  quest=quest.title)

    def uses_dlc(self) -> bool:
        got = self._lines.get(self.chosen())
        return got is not None and (got[0].dlc or got[2].dlc)

    # -- writing --------------------------------------------------------

    def write(self, body: F.Body, edits: Mapping[tuple[str, str], int]
              ) -> dict[tuple, tuple]:
        """Put the chosen line in; back come the differences."""
        key = self.chosen(edits)
        nth = next(i for i, b in enumerate(body.blocks)
                   if b.type.name == "QuestSaveData")
        x = body.blocks[nth]
        at = x.type.index[TRACE]
        old, new = x.values[at], x.bytes_for(TRACE, key)
        x.values[at] = new
        return {(nth, TRACE): (old, new)} if old != new else {}
