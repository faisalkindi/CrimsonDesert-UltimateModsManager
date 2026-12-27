"""Completing and resetting quests in one save: which can be, what it means
in words, and the records that are written.

Qt-free, and a part of ``save_quests.SaveQuests``, whose quests these are.
``quest_finish`` works out what completing takes. The changes live in the
save editor's own list of edits like everything else there: a card for each
quest, whose value says how it came to be there.

What the game then does with such a save was read in its program. ONE PLAYER
HAS TRIED IT IN THE RUNNING GAME (2.07.03). The first time he completed all
main and faction quests of an early save at once, Steam gave him
achievements, and the game logged him out with an error. ``quest_guard`` says
why, as far as that is known, and which quests are refused since. Without
those the save loaded, and in the one the game wrote then all 165 quests were
as planned here: 154 finished, the other 11 are ones the game always keeps
open, and every marked reward was paid. Everything that shows this still says
that it is experimental.

WHAT IS WRITTEN (measured on game 2.07.03 and ten saves)
--------------------------------------------------------
* A completed quest runs, and its steps are finished. Never its goals that
  are needed, the marks of their rewards, its scenes or its own end: those
  are the game's, which pays the rewards with them.
* The fights for places of a completed quest are over, and its places are
  held and free, as those of finished quests are in the saves.
* A quest that starts anew waits for itself, which the game takes as a
  start, and its steps, goals and scenes have no rows. What it takes that
  only another quest gives is gone when that one is finished, so that one
  starts anew with it.

A quest that was completed here still takes and gives when the game loads the
save. Until then no change may take away what it needs. The player hasn't met
it by that either: what was finished here is known by its goals, which are
still open, and by its marks: that of the end is missing, and a new row has
none at all.
"""
from __future__ import annotations

import logging
import struct
from collections import ChainMap, Counter
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property
from typing import TYPE_CHECKING

from cdumm.engine import quest_finish as Q
from cdumm.engine import quest_guard as G
from cdumm.engine import quest_work as W
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine.dlc_gate import DlcAccess
from cdumm.engine.mod_maker_data import BadValue
from cdumm.i18n import tr, trn

if TYPE_CHECKING:
    from cdumm.engine.save_quests import SaveQuests

logger = logging.getLogger(__name__)

__all__ = ["ALL", "DANGER", "FINISH", "FINISH_WITH", "NOT_READ", "RESTART",
           "RESTART_WITH", "UNSURE", "Preview", "QuestEdits", "RowList",
           "joined", "newest", "sentences"]

#: what comes before the key of a quest to complete, or to start anew
FINISH, RESTART = "journal/finish/", "journal/restart/"
#: all that were completed at once, and those that came with others
ALL, FINISH_WITH, RESTART_WITH = (
    f"{FINISH}all", f"{FINISH}with", f"{RESTART}with")
ON = "on"
#: how a card came to be there: it was picked by itself, it came with
#: another, all were picked, or it was picked together with the quests before
#: it, or after it
PICKED, CAME_WITH, WITH_ALL, WITH_MORE = 1, 2, 3, 4
#: from how many on they are together in the list of changes
_MANY = 10
#: more room than all quests together can need
_NO_END = 1 << 30

#: Texts that others use by these names (``__getattr__``): the quests couldn't
#: be read, a save may make the game want another character on load, and
#: nobody can tell whether it does.
_TEXTS = {"NOT_READ": "save.quests.not_read",
          "DANGER": "save.quests.danger",
          "UNSURE": "save.quests.unsure"}
NOT_READ: str
DANGER: str
UNSURE: str
#: where the story stops for the player, by how many of the two quests he does
#: himself have a name and how many are hidden: before a quest, and now
_STOPS_AT = {
    (1, 0): ("save.quests.story_stops_before",
             "save.quests.story_stops_now"),
    (0, 1): ("save.quests.story_stops_hidden_before",
             "save.quests.story_stops_hidden_now"),
    (2, 0): ("save.quests.story_stops_two_before",
             "save.quests.story_stops_two_now"),
    (1, 1): ("save.quests.story_stops_one_hidden_before",
             "save.quests.story_stops_one_hidden_now"),
    (0, 2): ("save.quests.story_stops_both_hidden_before",
             "save.quests.story_stops_both_hidden_now")}
#: a completed quest in the list of changes, by whether it ends: nothing is
#: added for it, some items are, more than those are, and only hidden ones are
_COMPLETED = {
    True: ("save.quests.line_done", "save.quests.line_done_with",
           "save.quests.line_done_with_more",
           "save.quests.line_done_with_hidden"),
    False: ("save.quests.line_steps", "save.quests.line_steps_with",
            "save.quests.line_steps_with_more",
            "save.quests.line_steps_with_hidden")}

_BLOCK, _PLACES = "QuestSaveData", "FactionSaveData"
_QUESTS, _STEPS, _SCENES, _FIGHTS, _NODES = (
    "_questStateList", "_missionStateList", "_stageStateData",
    "_questGaugeStateList", "_factionNodeElementSaveDataList")
#: whom the player played last
_PEOPLE, _LAST = "MercenaryClanSaveData", "_lastFocusCharacterKey"
_WAITS, _RUNS, _GIVEN_UP, _ENDED, _DONE = 1, 2, 3, 4, 5
#: (kind, size) of everything that is read or written
_SCHEMA = {
    _BLOCK: {_QUESTS: (6, 0), _STEPS: (6, 0), _SCENES: (6, 0),
             _FIGHTS: (6, 0)},
    "QuestStateData": {
        "_questKey": (0, 4), "_state": (2, 1),
        "_delayedFromQuestKey": (0, 4), "_delayTime": (0, 8),
        "_branchedTime": (0, 8), "_completedTime": (0, 8)},
    "MissionStateData": {
        "_key": (0, 4), "_state": (2, 1), "_uiState": (2, 1),
        "_branchedTime": (0, 8), "_completedTime": (0, 8),
        "_delayedTime": (0, 8), "_delayedFromMissionKey": (0, 4),
        "_usedTagList": (3, 4), "_newAlarm": (0, 1)},
    "StageStateData": {"_key": (0, 4), "_state": (2, 1),
                       "_branchedTime": (0, 8),
                       "_completedTime": (0, 8)},
    "QuestGaugeStateData": {"_key": (0, 4), "_state": (2, 1)},
    _PLACES: {_NODES: (6, 0)},
    "FactionNodeElementSaveData": {
        "_ownerFactionKey": (0, 4), "_factionState": (2, 1),
        "_blockadingFactionKey": (0, 4), "_isBlock": (0, 1)},
}
#: a place that nobody holds against the player: its state, and who blocks it
_FREE, _NOBODY = 2, 1000000
#: what a place has only while it is held
_HELD = ("_blockEventKey", "_isBlock", "_blockadingNodeKey",
         "_subBlockadingFactionKeyList", "_reviveQuestList",
         "_isSaveEnabled")


def __getattr__(name: str) -> str:
    """The texts in ``_TEXTS``, in the language of the moment."""
    if name in _TEXTS:
        return tr(_TEXTS[name])
    raise AttributeError(name)


def joined(parts: Iterable[str]) -> str:
    """"a, b, c", the empty ones left out."""
    out = ""
    for x in filter(None, parts):
        out = tr("save.quests.list_joined", first=out, second=x) \
            if out else x
    return out


def sentences(*parts: str) -> str:
    """Whole sentences one after the other, the empty ones left out."""
    out = ""
    for x in filter(None, parts):
        out = tr("save.quests.sentences_joined", first=out, second=x) \
            if out else x
    return out


def only_first(bag: Q.Bag) -> str:
    """What to know about the room of a bag that has more slots than the
    game's own, or ""."""
    return tr("save.quests.only_first", n=f"{bag.first:,}") \
        if bag.first else ""


def not_enough(space: Q.Space) -> str:
    """That moving things to the Private Storage doesn't make enough room,
    or ""."""
    return trn("save.quests.moves_only", space.moves) \
        if space.moves and space.lacks else ""


class RowList:
    """The rows of one list of a save, and all that is done to them.
    ``differences`` gives what changed, as ``save_file.differences`` does."""

    def __init__(self, body: F.Body, block: str, name: str, row: str,
                 key: str):
        self._at = next(i for i, b in enumerate(body.blocks)
                        if b.type.name == block), name
        held = body.blocks[self._at[0]].raw(name)
        if held is None:
            raise F.UnknownSave(f"{block} has no {name}")
        self.items: list[F.Obj] = held.items
        self._type = next(t for t in body.types if t.name == row)
        self._key = key
        self.by_key = {x.int(key): x for x in self.items}
        self._was = [(x, list(x.values)) for x in self.items]

    def state(self, key: int) -> int | None:
        x = self.by_key.get(key)
        return x.int("_state") if x is not None else None

    def put(self, key: int, **values: int | bytes | None) -> None:
        """Change a row, or add one with these values."""
        x = self.by_key.get(key)
        if x is None:
            x = F.Obj(self._type, [None] * len(self._type.fields))
            x.values[self._type.index[self._key]] = x.bytes_for(
                self._key, key)
            self.items.append(x)
            self.by_key[key] = x
        for f, v in values.items():
            x.values[self._type.index[f]] = x.bytes_for(f, v) \
                if isinstance(v, int) else v

    def remove(self, keys: Iterable[int]) -> None:
        gone = {id(self.by_key.pop(k)) for k in set(keys)
                if k in self.by_key}
        self.items[:] = [x for x in self.items if id(x) not in gone]

    def differences(self) -> dict[tuple, tuple]:
        out: dict[tuple, tuple] = {}
        now = {id(x) for x in self.items}
        for i, (x, was) in enumerate(self._was):
            if id(x) not in now:
                # what the save has there, whatever was done before
                out[(*self._at, i, F.GONE)] = F.Obj(x.type, was, x.id), None
                continue
            for f, a, b in zip(x.type.fields, was, x.values):
                if a is not b and a != b:
                    out[(*self._at, i, f.name)] = a, b
        old = {id(x) for x, _was in self._was}
        return out | {(*self._at, i, F.NEW): (None, x)
                      for i, x in enumerate(self.items) if id(x) not in old}


def newest(block: F.Obj) -> int:
    """The newest time the quests' clock has shown."""
    return max((x.int(f, 0) for name in (_STEPS, _QUESTS, _SCENES)
                for x in block.list(name)
                for f in ("_branchedTime", "_completedTime")), default=0)


@dataclass(frozen=True)
class Preview:
    """What a choice would mean, before it is made."""

    #: the quests it completes, those that were chosen before left out
    quests: tuple[int, ...] = ()
    #: of these, the ones that have to come along
    needed: tuple[int, ...] = ()
    plan: Q.Finish = field(default_factory=Q.Finish)
    #: quest -> why it is left out
    out: Mapping[int, str] = field(default_factory=dict)
    #: how many slots of the bag it needs, those of other quests left out
    slots: int = 0
    #: how the bag gets room for all that is completed then
    space: Q.Space = field(default_factory=Q.Space)
    #: how many have no room in the bag
    no_room: int = 0
    #: how many free slots of the bag those need, when they come later
    later: int = 0
    #: whether that is because the save has no numbers for more new items
    no_numbers: bool = False
    #: how many only the DLC has, when it can't be used
    dlc: int = 0
    #: main quests that the player has to do himself first, because he plays
    #: another character in them, how many are left out for it, and the last
    #: main quest before them that is completed, or 0
    play: tuple[int, ...] = ()
    behind: int = 0
    up_to: int = 0
    #: whether there is another such place after it
    again: bool = False
    #: which those are that have no room, and that are left out for it
    waits: frozenset[int] = frozenset()
    past: frozenset[int] = frozenset()
    #: why it can't be done at all, or ""
    why: str = ""


class QuestEdits:
    """The quests that are completed or started anew. ``bag`` gives what the
    player has with the other changes, or None when it can't be told; the
    same one as long as nothing changed. ``bag(True)`` gives what the save
    has. ``item`` gives the title of an item. ``locked`` says of each quest
    that only the DLC has, while it can't be used, whether it is a main
    one, and ``more_flow`` what starts what with the DLC, which the game may
    go by all the same. ``tiles`` gives the challenges that the game finishes
    when it loads the save with the other changes, or as it was."""

    def __init__(self, quests: SaveQuests, body: F.Body, dlc: DlcAccess,
                 bag: Callable[..., Q.Bag | None],
                 item: Callable[[int], str], locked: Iterable[bool] = (),
                 more_flow: G.Flow | None = None,
                 tiles: Callable[[bool], Iterable[int]] = lambda _was: ()):
        self._quests, self.book = quests, quests.book
        self.dlc, self.locked = dlc, tuple(locked)
        self._bag, self._item, self._tiles = bag, item, tiles
        works = self.book.works
        #: what starts what, for ``quest_guard``
        self._flows = tuple(filter(None, (works and works.flow, more_flow)))
        self._edits = quests.edits
        #: name also what the player hasn't come to
        self.everything = False
        #: why nothing can be done with any quest, or ""
        self.shut = quests.note or (
            tr("save.quests.not_read") if self.book.works is None else "")
        self._rows = Q.Rows()
        self._own: set[int] = set()         # quests that wait for themselves
        self._held: tuple[tuple, Q.Finish] | None = None
        #: steps that may be left for the player
        self._hard: set[int] = set()
        #: the quests that were completed and saved here, which the game has
        #: yet to load, and what the player hasn't done of them himself
        self._waiting: frozenset[int] = frozenset()
        #: a step or a goal -> whether it had a row before
        self.unloaded: dict[int, bool] = {}
        #: the character last played, how the scenes are, and which quests
        #: can't be completed or start anew for it: ``quest_guard``
        self._played, self._scenes = G.KLIFF, {}
        self._away: dict[frozenset[int], dict[int, dict[int, int]]] = {}
        self._away_again: dict[int, bool] = {}
        self._missed: dict[int, Q.Bad] | None = None
        self._was_full = False
        #: a step or a goal -> its step
        self._step_of = {t.key: s.key for w in (
            self.book.works.quests.values() if self.book.works else ())
            for s in w.steps for t in (s, *s.goals)}
        self._steps = {s.key: s for q in self.book.quests.values()
                       for s in q.steps}
        if not self.shut:
            try:
                _check(body)
                self._read(body)
            except (F.UnknownSave, LookupError, AttributeError, TypeError
                    ) as e:
                logger.info("save quests: they can't be changed: %s", e)
                self.shut = tr("save.quests.not_read")

    def _read(self, body: F.Body) -> None:
        block = body.block(_BLOCK)
        quests, steps = block.list(_QUESTS), block.list(_STEPS)
        self._rows = Q.Rows(
            {x.int("_questKey"): x.int("_state") for x in quests},
            {x.int("_key"): x.int("_state") for x in steps},
            {x.int("_key"): frozenset(k for k, in struct.iter_unpack(
                "<I", x.raw("_usedTagList") or b"")) for x in steps
             if x.int("_state") != _DONE})
        if None in self._rows.quests or None in self._rows.steps \
                or len(self._rows.quests) != len(quests) \
                or len(self._rows.steps) != len(steps):
            raise F.UnknownSave("a quest or a step without a key or twice")
        fights = [x.int("_key") for x in block.list(_FIGHTS)]
        if None in fights or len(set(fights)) != len(fights):
            raise F.UnknownSave("a fight without a key or twice")
        self._scenes = {x.int("_key"): x.int("_state")
                        for x in block.list(_SCENES)}
        self._played = next((
            k for b in body.blocks if b.type.name == _PEOPLE
            and b.has(_LAST) and (k := b.int(_LAST))), G.KLIFF)
        self._own = {x.int("_questKey") for x in quests
                     if x.int("_state") == _WAITS
                     and x.int("_delayedFromQuestKey") == x.int("_questKey")}
        works = self.book.works
        self._hard = {s.key for w in works.quests.values() for s in w.steps
                      for t in (s, *s.goals) for r in t.results
                      if r.insists and works.things[r.item].offer is None}
        self._read_waiting(steps)

    def _read_waiting(self, rows: list[F.Obj]) -> None:
        """Find what was finished here and not by the game."""
        marks = {x.int("_key"): frozenset(k for k, in struct.iter_unpack(
            "<I", x.raw("_usedTagList") or b"")) for x in rows}
        steps, waiting, new = self._rows.steps, set(), {}
        paid = dict(self._rows.paid)
        for q, w in self.book.works.quests.items():
            if self._rows.quests.get(q) != _RUNS:
                continue
            for s in w.steps:
                if steps.get(s.key) != _DONE:
                    continue
                needed = [g for g in s.goals if not g.optional]
                if any(steps.get(g.key) != _DONE for g in needed) \
                        or s.named and not needed \
                        and Q.OVER not in marks[s.key]:
                    waiting.add(q)
                    extra = {g.key for g in s.goals if g.optional
                             and steps.get(g.key) == _DONE}
                    new |= {k: bool(marks[k]) for k in (s.key, *extra)
                            if Q.OVER not in marks[k]}
                    paid |= {k: marks[k] for k in (s.key, *extra)}
        self._waiting, self.unloaded = frozenset(waiting), new
        self._rows.paid = paid

    # -- how it stands --------------------------------------------------

    def _chosen(self, kind: str) -> dict[int, int]:
        """The quests with a change of this kind, and how each came."""
        return {int(c.removeprefix(kind)): how
                for (c, _on), how in self._edits.items()
                if c.startswith(kind)}

    @property
    def finishing(self) -> dict[int, int]:
        return self._chosen(FINISH)

    @property
    def restarting(self) -> dict[int, int]:
        return self._chosen(RESTART)

    def card(self, key: int) -> str:
        """The card of the change to a quest, or ""."""
        return next((f"{c}{key}" for c in (FINISH, RESTART)
                     if (f"{c}{key}", ON) in self._edits), "")

    def will_finish(self, key: int) -> bool:
        """Whether the save says already that steps of a quest are finished,
        and the game has yet to do its part."""
        return key in self._waiting

    def keeps_open(self, key: int) -> bool:
        """Whether a quest stays open in the game with all its steps done:
        one that only gathers others has a first step that never ends."""
        return any(not (s.optional or s.named or s.goals)
                   and self._rows.steps.get(s.key) != _DONE
                   for s in self.book.works.quests[key].steps)

    def ends(self, key: int, plan: Q.Finish | None = None) -> bool:
        """Whether a completed quest is over when the game has loaded the
        save, and not only its steps. ``plan`` is for one that isn't chosen
        yet."""
        return not self.keeps_open(key) and self.all_done(key, plan)

    def all_done(self, key: int, plan: Q.Finish | None = None) -> bool:
        """The same for its steps alone, also of a quest that stays open."""
        if key in self._waiting:
            return all(s.optional or not (s.named or s.goals)
                       or self._rows.steps.get(s.key) == _DONE
                       for s in self.book.works.quests[key].steps)
        return key not in (plan or self.plan()).left

    def will_restart(self, key: int) -> bool:
        """The same for one that is to start anew."""
        w = self.book.works and self.book.works.quests.get(key)
        return bool(w) and key in self._own and not any(
            t.key in self._rows.steps for t in w.tasks())

    def still_moves(self) -> tuple[set[int], set[int]]:
        """The items that quests which aren't over take, and those they
        give."""
        takes: set[int] = set()
        gives: set[int] = set()
        rows, again = self._rows.quests, self.restarting
        for q, w in self.book.works.quests.items():
            if rows.get(q) == _DONE and q not in again:
                continue
            for r in (r for t in w.tasks() for r in t.results):
                if r.kind == W.TAKES:
                    takes.add(r.item)
                gives.update(i for i, _n in r.items)
        return takes, gives

    def _rows_now(self) -> Q.Rows:
        """The rows of the save without those of the quests that start
        anew."""
        return self._rows_without(self.restarting)

    def _rows_without(self, again: Collection[int]) -> Q.Rows:
        if not again:
            return self._rows
        gone = {t.key for k in again
                for t in self.book.works.quests[k].tasks()}
        return Q.Rows(
            {k: s for k, s in self._rows.quests.items() if k not in again},
            {k: s for k, s in self._rows.steps.items() if k not in gone},
            {k: s for k, s in self._rows.paid.items() if k not in gone})

    def plan(self) -> Q.Finish:
        """What the chosen quests mean now, with those that wait for the
        game."""
        chosen = self.finishing
        if self.shut or not chosen and not self._waiting:
            return Q.Finish()
        bag = self._bag()
        if bag is None and not chosen:
            return Q.Finish()
        now = bag, frozenset(chosen), frozenset(self.restarting)
        if self._held is None or self._held[0][0] is not bag \
                or self._held[0][1:] != now[1:]:
            self._held = now, Q.plan(
                self.book, self._rows_now(), bag or Q.Bag(), chosen,
                lambda _k: False)
        return self._held[1]

    def planned(self, key: int, state: int | None) -> int | None:
        """How a step or a goal will be once the game has loaded the save;
        ``state`` is how it is now."""
        works = self.book.works
        q = works.quest_of.get(key) if works is not None else None
        if q is None or self.shut:
            return state
        if (f"{RESTART}{q}", ON) in self._edits:
            return None
        if (f"{FINISH}{q}", ON) not in self._edits:
            # an extra goal of a finished quest can't be done any more
            return _DONE if state == _ENDED \
                and self._rows.quests.get(q) == _DONE else state
        for s in works.quests[q].steps:
            if s.key in self._hard and (
                    s.key == key or any(g.key == key for g in s.goals)) \
                    and any(s.key == left for left, _item
                            in self.plan().left.get(q, ())):
                return state
        return _DONE

    def brings(self, know: int) -> bool:
        """Whether a chosen quest teaches this."""
        return bool(self.finishing) and know in self.plan().knows

    # -- who is played --------------------------------------------------

    def _sent_away(self, finish: Iterable[int], again: Collection[int] = (),
                   tiles: Iterable[int] | None = None) -> dict[int, int]:
        """The scenes for which the game may want another character when it
        loads the save with these changes -> the quest or the challenge that
        starts them. The quests that wait for the game already count too,
        and the challenges that are to be finished, or only ``tiles``."""
        works = self.book.works
        quests, steps, scenes = (
            ChainMap(dict.fromkeys(gone), of) if again else of
            for gone, of in (
                (again, self._rows.quests),
                ((t.key for k in again for t in works.quests[k].tasks()),
                 self._rows.steps),
                ((s for k in again for s in works.quests[k].stages),
                 self._scenes)))
        waits = [k for k in self._waiting if k not in again]
        finish = [k for k in dict.fromkeys((*waits, *finish))
                  if k not in again]
        starts = dict.fromkeys((*(k for k in self._own
                                  if self.will_restart(k)), *again))
        tiles = list(self._tiles(False) if tiles is None else tiles)
        out: dict[int, int] = {}
        for flow in self._flows:
            out |= G.sent_away(flow, quests, steps, scenes, finish, starts,
                               self._played, self.unloaded.keys(), tiles)
        return out

    def why_tiles(self, tiles: Iterable[int]) -> str:
        """Why these challenges can't be left to the game besides what is
        chosen, or ""."""
        return self.shut or self.danger or (
            tr("save.quests.other_character") if self._sent_away(
                self.finishing, self.restarting,
                {*self._tiles(False), *tiles}) else "")

    @property
    def danger(self) -> str:
        """Why the save as it is may not be loaded, or "": quests that were
        completed or reset here before, and that the game hasn't seen."""
        return tr("save.quests.danger") if self._is_dangerous else ""

    @cached_property
    def _is_dangerous(self) -> bool:
        return not self.shut and bool(self._sent_away(
            (), tiles=self._tiles(True)))

    def _stops(self) -> dict[int, dict[int, int]]:
        """The unfinished quests that can't be completed, because the game
        would want another character for them or for the next one."""
        again = frozenset(self.restarting)
        if again not in self._away:
            rows = self._rows_without(again).quests
            self._away[again] = {} if self.danger else G.blocked(
                (k for k in Q.order(self.book) if rows.get(k) != _DONE),
                lambda some: self._sent_away(some, again, self._tiles(True)))
        return self._away[again]

    def _plays_another(self, key: int) -> int:
        """The quest with another character that completing this one skips or
        starts, or 0."""
        of = self._stops().get(key, ())
        quests = {f.rules[k].quest for f in self._flows for k in of
                  if k in f.rules}
        return key if key in quests else min(quests, default=0)

    def another(self, key: int) -> int:
        """The quest with another character for which this one can't be
        completed: itself, or the one it starts. 0 when it isn't for
        that."""
        return (self._plays_another(key) or key) if key in self._stops() \
            else 0

    def _first_stop(self, key: int) -> int:
        """The first quest before this one that isn't finished and can't be
        completed here, or 0."""
        stops = self._stops()
        if not stops:
            return 0
        got = Q.before(self.book, (key,)) & stops.keys()
        return next((k for k in Q.order(self.book) if k in got), 0)

    def _to_play(self, key: int) -> tuple[int, ...]:
        """What the player does himself instead of completing this one."""
        return tuple(dict.fromkeys((key, self._plays_another(key))))

    def _has_name(self, key: int) -> bool:
        """Whether a quest may be called by its name."""
        return self.everything or self._quests.is_named(key)

    def _why_away(self, key: int) -> str:
        """Why a quest can't be completed without another character, or ""."""
        if self.danger:
            return self.danger
        if of := self._plays_another(key):
            if of == key:
                return tr("save.quests.play_this")
            return tr("save.quests.play_next", quest=self._name(of)) \
                if self._has_name(of) else tr("save.quests.play_next_hidden")
        if self.book.quests[key].story and (k := self._first_stop(key)):
            return self._why_behind(k)
        return ""

    def _why_behind(self, first: int, now: bool = False) -> str:
        n = self._to_play(first)
        known = [self._name(k) for k in n if self._has_name(k)]
        # the first of two only starts the other one
        return sentences(
            tr(_STOPS_AT[len(known), len(n) - len(known)][now],
               **dict(zip(("quest", "second"), known))),
            tr("save.quests.play_there") if len(n) == 1 else
            tr("save.quests.play_both", quest=self._name(n[1]))
            if self._has_name(n[1]) else tr("save.quests.play_both_hidden"))

    def _is_away_again(self, key: int) -> bool:
        """Whether the game would want another character at the start of a
        quest."""
        if key not in self._away_again:
            self._away_again[key] = bool(self._sent_away(
                (), {key}, self._tiles(True)))
        return self._away_again[key]

    def stays_done(self, key: int) -> list[int]:
        """The finished quests after one that can't start anew with it,
        because the game would want another character for them."""
        return [k for k in Q.order(self.book)
                if k in Q.after(self.book, (key,))
                and self._rows.quests.get(k) == _DONE
                and self._is_away_again(k)]

    # -- whether it can be ----------------------------------------------

    def why_finish(self, key: int) -> str:
        """Why a quest can't be completed, or ""."""
        return self._why_never(key) or self.preview_finish(key).why

    def _why_never(self, key: int) -> str:
        if self.shut:
            return self.shut
        if key not in self.book.works.quests:
            return tr("save.quests.no_such_quest")
        if self._rows.quests.get(key) == _DONE:
            return tr("save.quests.finished")
        if self.will_finish(key):
            return tr("save.quests.finishes_on_load") if self.ends(key) \
                else tr("save.quests.steps_finish_on_load")
        if self.dlc.why and self.book.quests[key].dlc:
            return self.dlc.why
        if self._is_through(key):
            return tr("save.quests.steps_done_stays_open") \
                if self.keeps_open(key) else tr("save.quests.steps_done")
        return self._why_away(key)

    def _is_through(self, key: int) -> bool:
        """Whether a quest runs on with all its steps done."""
        steps = self._rows.steps
        return self._rows.quests.get(key) == _RUNS and all(
            steps.get(s.key) == _DONE or s.optional
            or not s.named and not s.goals
            and steps.get(s.key) == _RUNS
            for s in self.book.works.quests[key].steps)

    def is_done(self, key: int) -> bool:
        """Whether nothing is left to do in a quest, with the changes: it is
        finished, or will be when the game has loaded the save. One that the
        game always keeps open counts when all its steps are done."""
        if self.shut or key not in self.book.works.quests \
                or key in self.restarting:
            return False
        if self._rows.quests.get(key) == _DONE or self._is_through(key):
            return True
        return (key in self.finishing or self.will_finish(key)) \
            and self.all_done(key)

    def why_restart(self, key: int) -> str:
        """Why a quest can't be started anew, or ""."""
        if why := self._why_not_again(key):
            return why
        givers, lost = self._givers_again({key})
        if lost:
            return tr("save.quests.giver_cant_reset",
                      quest=self._name(lost[0])) \
                if self._has_name(lost[0]) else \
                tr("save.quests.giver_cant_reset_hidden")
        for k in self._starved({key, *givers}):
            return tr("save.quests.gives_on_load", quest=self._name(k)) \
                if self._has_name(k) else \
                tr("save.quests.gives_on_load_hidden")
        return ""

    def _why_not_again(self, key: int) -> str:
        """The same, other quests left out."""
        if self.shut:
            return self.shut
        x = self.book.quests.get(key)
        if x is None:
            return tr("save.quests.no_such_quest")
        if self.will_restart(key):
            return tr("save.quests.starts_again_on_load")
        if self._rows.quests.get(key) not in (_GIVEN_UP, _ENDED, _DONE) \
                and not self._quests.is_met(key):
            return tr("save.quests.not_started_completed") \
                if self.will_finish(key) else tr("save.quests.not_started")
        if x.dlc and self.dlc.why:
            return self.dlc.why
        if self.danger:
            return self.danger
        return tr("save.quests.play_start") if self._is_away_again(key) \
            else ""

    def _givers_again(self, keys: Collection[int]
                      ) -> tuple[list[int], list[int]]:
        """The finished quests that have to start anew with these, because
        they give what these take and CDUMM can't make it, and those of them
        that can't."""
        works, bag = self.book.works, self._bag_was or Q.Bag()
        again = {*keys, *self.restarting}
        out: list[int] = []
        lost: list[int] = []
        todo = list(keys)
        while todo:
            for r in self._takes_given(todo.pop()):
                givers = works.givers.get(r.item, set())
                if bag.count.get(r.item, 0) >= r.count or not givers or any(
                        g in again or self._still_gives(g, r.item)
                        for g in givers):
                    continue
                g = next((g for g in sorted(givers)
                          if not self._why_not_again(g)), 0)
                if g:
                    again.add(g)
                    out.append(g)
                    todo.append(g)
                else:
                    lost.append(min(givers))
        return out, lost

    @cached_property
    def _bag_was(self) -> Q.Bag | None:
        """What the save has, without any change."""
        return self._bag(True)

    def _takes_given(self, key: int) -> Iterator[W.Result]:
        """What a quest takes that only quests give. A creature or arrows
        are found in the world too."""
        works = self.book.works
        for t in works.quests[key].tasks():
            for r in t.results:
                if r.insists and (x := works.things[r.item]).offer is None \
                        and x.bag == I.QUEST_BAG:
                    yield r

    def _still_gives(self, key: int, item: int) -> bool:
        """Whether a quest has yet to give an item."""
        return any(i == item and (
            self._rows.steps.get(t.key) != _DONE or t.key in self.unloaded)
            for t in self.book.works.quests[key].tasks()
            for r in t.results for i, _n in r.items)

    def _starved(self, again: Collection[int]) -> dict[int, Q.Bad]:
        """The quests that wait for the game and miss something then, if
        these start anew too."""
        works = self.book.works
        mine = self._waiting.intersection(again)
        if not mine or (bag := self._bag()) is None:
            return {}
        gives = {i for k in mine for t in works.quests[k].tasks()
                 for r in t.results for i, _n in r.items}
        again = {*again, *self.restarting}
        if not any(r.insists and r.item in gives
                   for k in self._waiting - again
                   for t in works.quests[k].tasks() for r in t.results):
            return {}
        return self._newly_short(Q.plan(
            self.book, self._rows_without(again), bag,
            self.finishing.keys() - again, lambda _k: False))

    def _newly_short(self, p: Q.Finish) -> dict[int, Q.Bad]:
        """What the quests that wait for the game miss because of the
        changes."""
        if self._missed is None:
            self._missed = {}
            if p.short or self._waiting:
                bag = self._bag_was
                if bag is not None:
                    was = Q.plan(self.book, self._rows, bag, ())
                    self._missed, self._was_full = \
                        was.short, not was.fits(bag)
        return {k: b for k, b in p.short.items() if k not in self._missed}

    def knows_task(self, task: int) -> bool:
        """Whether the player has come to a step, or to a goal of one."""
        step = self._steps.get(self._step_of.get(task, 0))
        if self.everything or step is None:
            return self.everything
        state = self._quests.step_state(step)
        return state == "done" or state != "unmet" and (
            task == step.key or self._quests.line_state(task) != "unmet")

    def _words_for(self, bad: Q.Bad) -> str:
        """Why something that is missing stops a quest. What the player
        hasn't come to isn't named."""
        known = self.knows_task(bad.step)
        if not known and bad.why != Q.HAD:
            return tr("save.quests.step_needs_hidden")
        what = self._item(bad.item)
        if bad.why == Q.HAD:
            return tr("save.quests.takes_more", item=what)
        if bad.giver:
            of = self._name(bad.giver)
            return tr("save.quests.get_it_in_first", item=what, quest=of) \
                if self._rows.quests.get(bad.giver) != _DONE \
                else tr("save.quests.get_it_in", item=what, quest=of)
        step = self.book.names.get(bad.step, "")
        return sentences(
            tr("save.quests.step_needs", step=step, item=what) if step
            else tr("save.quests.a_step_needs", item=what),
            self.how_to_get(bad.item))

    def how_to_get(self, item: int) -> str:
        """What to do about a step that needs something CDUMM can't add."""
        return tr("save.quests.do_step_or_get") \
            if self.book.works.things[item].bag == I.BAG \
            else tr("save.quests.do_step")

    def _why_bag(self, p: Q.Finish, bag: Q.Bag | None, others: bool = False
                 ) -> str:
        """Why the bag can't take what a plan puts in it, or "". ``others``
        says that it has more in it than was asked about."""
        if bag is None:
            return tr("save.quests.bag_not_read")
        if p.new_things and p.new_things > bag.numbers:
            return bag.closed
        if p.fits(bag):
            return ""
        if why := self._why_waiting(bag):
            return why
        if p.slots > bag.room and (now := p.space(bag)).lacks:
            return sentences(
                trn("save.quests.bag_needs_others" if others
                    else "save.quests.bag_needs", p.slots,
                    free=f"{max(0, bag.room):,}"),
                not_enough(now), only_first(bag))
        return trn("save.quests.quest_items_need_others" if others
                   else "save.quests.quest_items_need", p.quest_slots,
                   free=f"{max(0, bag.quest_room):,}")

    def _why_waiting(self, bag: Q.Bag) -> str:
        """That quests which wait for the game keep the bag full, and what to
        do, or ""."""
        n = Q.plan(self.book, self._rows_now(), bag, ()).slots \
            if self._waiting else 0
        if not n:
            return ""
        # the game pays them into the bag, so only then can they move on
        return sentences(
            tr("save.quests.before_need", n=f"{n:,}",
               free=f"{max(0, bag.room):,}"), only_first(bag),
            tr("save.quests.before_need_move") if bag.chest
            else tr("save.quests.before_need_make_room"))

    def problem(self) -> str:
        """Why the changes can't be saved as they are, or "": what is in the
        bag may have changed since a quest was chosen, or completed and
        saved."""
        if self.shut:
            return ""
        chosen, again = self.finishing, self.restarting
        if self._sent_away(chosen, again):
            return self.danger or tr("save.quests.together_take_back")
        bag = self._bag()
        if not chosen and (not self._waiting or bag is None):
            return ""
        p = self.plan()
        for k, bad in p.bad.items():
            return sentences(tr("save.quests.not_any_more",
                                quest=self._name(k)), self._words_for(bad))
        for k, bad in self._newly_short(p).items():
            item = self._item(bad.item)
            return tr("save.quests.takes_on_load", quest=self._name(k),
                      item=item) if self._has_name(k) else \
                tr("save.quests.takes_on_load_hidden", item=item)
        if not chosen:
            return "" if self._was_full or p.fits(bag) else \
                tr("save.quests.before_no_room_reset") if again else \
                tr("save.quests.before_no_room_added")
        why = self._why_bag(p, bag)
        return tr("save.quests.no_room", why=why) if why else ""

    # -- what it would mean ---------------------------------------------

    def before(self, key: int) -> list[int]:
        """The unfinished quests before one, in the order to do them. One
        that is to start anew stays that way."""
        got, again = Q.before(self.book, (key,)), self.restarting
        return [k for k in Q.order(self.book) if k in got
                and k not in again and not self._why_never(k)]

    def after(self, key: int) -> list[int]:
        """The quests after one that can start anew too, the last first."""
        got = {k for k in Q.after(self.book, (key,))
               if not self._why_not_again(k)
               and not self._givers_again({k})[1]}
        givers = self.book.works.givers
        # not one that still gives something to a quest that stays
        while short := self._starved({key, *got}):
            less = {g for b in short.values()
                    for g in givers.get(b.item, ())} & got
            if not less:
                break
            got -= less
        return [k for k in reversed(Q.order(self.book)) if k in got]

    def needed_again(self, key: int, more: bool = False) -> list[int]:
        """The finished quests that start anew with one, and with ``more``
        with those after it, because they give what these need."""
        return self._givers_again(
            {key, *(self.after(key) if more else ())})[0]

    def _may(self, key: int) -> bool:
        return not self._why_never(key) and key not in self.restarting

    def preview_finish(self, key: int, more: bool = False) -> Preview:
        """What completing a quest means, and with ``more`` also those
        before it."""
        if why := self._why_never(key):
            return Preview(why=why)
        if (f"{RESTART}{key}", ON) in self._edits:
            return Preview(why=tr("save.quests.reset_first"))
        if more and (k := self._first_stop(key)):
            return Preview(why=self._why_behind(k))
        mine, bag = self.finishing, self._bag()
        chosen = {*mine, key, *(self.before(key) if more else ())}
        p = Q.plan(self.book, self._rows_now(), bag or Q.Bag(), chosen,
                   self._may)
        if key in p.bad:
            return Preview(plan=p, why=self._words_for(p.bad[key]))
        if self._sent_away(p.quests, self.restarting):
            return Preview(plan=p, why=tr("save.quests.together"))
        return Preview(
            tuple(k for k in p.quests if k not in mine),
            tuple(k for k in p.quests if k not in chosen), p,
            {k: self._words_for(b) for k, b in p.bad.items()},
            max(0, p.slots - self.plan().slots), p.space(bag or Q.Bag()),
            why=self._why_bag(p, bag, bool(mine)))

    def preview_all(self, story: bool, faction: bool) -> Preview:
        """What completing all the main, all the faction quests or both
        means: as many as the bag has room for."""
        return self.ahead()(story, faction)

    def ahead(self) -> Callable[[bool, bool], Preview]:
        """:meth:`preview_all` with the changes as they are now, for a
        worker: it doesn't mind what is changed after that."""
        if why := self.shut or self.danger:
            return lambda _story, _faction: Preview(why=why)
        mine, again = self.finishing, frozenset(self.restarting)
        bag, rows, slots = self._bag(), self._rows_now(), self.plan().slots
        full = self._why_waiting(bag) if bag is not None else ""
        self._stops()                       # known before the worker asks
        return lambda story, faction: self._all(
            story, faction, mine, again, bag, rows, slots, full)

    def _all(self, story: bool, faction: bool, mine: Mapping[int, int],
             again: Collection[int], bag: Q.Bag | None, rows: Q.Rows,
             slots: int, full: str) -> Preview:
        if bag is None:
            return Preview(why=tr("save.quests.bag_not_read"))

        play, past = self._stopped() if story else ((), frozenset())

        def wanted(k: int) -> bool:
            return (story if self.book.quests[k].story else faction) \
                and k not in again and k not in past \
                and not self._why_never(k)
        todo = [k for k in Q.order(self.book) if k not in mine and wanted(k)]
        away: set[int] = set()
        while True:
            p, late = Q.fit(self.book, rows, bag, [
                k for k in todo if k not in away], mine, lambda k, away=away: (
                    k not in away and wanted(k)))
            bad = set(self._sent_away(p.quests, again).values()) - away
            if not bad:
                break
            away |= bad                     # only some together do it
        got = tuple(k for k in p.quests if k not in mine)
        few = bool(late) and p.new_things >= bag.numbers
        # all that is left at once, as if the bag had no end
        later = max(0, Q.plan(self.book, rows, replace(
            bag, room=_NO_END, quest_room=_NO_END, numbers=_NO_END),
            {*p.quests, *late}, lambda k: k not in away and wanted(k)
            ).slots - p.slots) if late else 0
        why = "" if got else (
            tr("save.quests.all_done_or_chosen")
            if not todo and not play else self._why_behind(play[0], True)
            if not todo else (full or few and bag.closed or sentences(
                tr("save.quests.make_room"),
                trn("save.quests.all_need", later) if later else "",
                only_first(bag)))
            if late else tr("save.quests.none_possible"))
        return Preview(
            got, plan=p, slots=max(0, p.slots - slots), space=p.space(bag),
            why=why,
            no_room=len(late), later=later, no_numbers=few,
            out={k: self._words_for(b) for k, b in p.bad.items()} | {
                k: tr("save.quests.too_few_numbers") if few
                else tr("save.quests.no_room_for_it")
                for k in late if k not in p.bad},
            dlc=sum(story if x else faction for x in self.locked),
            play=play, behind=len(past), up_to=next(
                (k for k in reversed(self._story[:self._story.index(play[0])])
                 if k in got), 0) if play else 0, again=not past.isdisjoint(
                self._stops().keys() - set(play)),
            waits=frozenset(late), past=past)

    @cached_property
    def _story(self) -> tuple[int, ...]:
        """The main quests in their order."""
        return tuple(k for k in Q.order(self.book)
                     if self.book.quests[k].story)

    def _stopped(self) -> tuple[tuple[int, ...], frozenset[int]]:
        """Where all main quests at once stop, because the player is another
        character then: what he does himself, and the quests that are left
        out for it. One that needs nothing of that isn't."""
        stops = self._stops()
        first = next((k for k in self._story if k in stops), 0)
        if not first:
            return (), frozenset()
        return self._to_play(first), frozenset(
            k for k in self._story[self._story.index(first):]
            if self._rows.quests.get(k) != _DONE and self._why_away(k))

    def comes_before(self, key: int, other: int) -> bool:
        """Whether one main quest comes before another in the story."""
        return self._story.index(key) < self._story.index(other)

    # -- choosing -------------------------------------------------------

    def finish(self, key: int, more: bool = False) -> None:
        """Complete a quest, with ``more`` also those before it. Raises
        :class:`BadValue` with the reason when that can't be."""
        got = self.preview_finish(key, more)
        if got.why:
            raise BadValue(got.why)
        for k in got.quests:
            self._edits[f"{FINISH}{k}", ON] = CAME_WITH
        self._edits[f"{FINISH}{key}", ON] = WITH_MORE if more else PICKED
        self._untrack()

    def finish_all(self, got: Preview) -> None:
        """Complete what :meth:`preview_all` said."""
        for k in got.quests:
            self._edits[f"{FINISH}{k}", ON] = WITH_ALL
        self._untrack()

    def restart(self, key: int, more: bool = False) -> None:
        """Start a quest anew, with ``more`` also those after it, and those
        that give what they need."""
        if why := self.why_restart(key):
            raise BadValue(why)
        after = self.after(key) if more else []
        if self._sent_away(self.finishing, {
                *self.restarting, key, *after,
                *self._givers_again({key, *after})[0]}):
            raise BadValue(tr("save.quests.together"))
        for k in (*after, *self._givers_again({key, *after})[0], key):
            self._edits.pop((f"{FINISH}{k}", ON), None)
            self._edits.setdefault((f"{RESTART}{k}", ON), CAME_WITH)
        # only now: what came along goes when nothing it came with is there
        self._edits[f"{RESTART}{key}", ON] = WITH_MORE if more else PICKED
        self.settle()
        self._untrack()

    def _untrack(self) -> None:
        """A quest that ends or starts anew has nothing to follow."""
        got = self._quests.line(self._quests.chosen())
        if got is not None and self.card(got[0].key):
            self._quests.untrack()

    def take_back(self, card: str) -> None:
        """Take back one change, or one of the lines for many, and with it
        what only came along."""
        if card in (ALL, FINISH_WITH, RESTART_WITH):
            kind = RESTART if card == RESTART_WITH else FINISH
            how = WITH_ALL if card == ALL else CAME_WITH
            for k, of in self._chosen(kind).items():
                if of == how:
                    del self._edits[f"{kind}{k}", ON]
                elif of == WITH_MORE and how == CAME_WITH:
                    self._edits[f"{kind}{k}", ON] = PICKED
        elif self._edits.pop((card, ON), None) is None:
            return
        self.settle()

    def settle(self) -> None:
        """Take out what can't be there without something that is gone."""
        if self.shut:
            return
        while True:
            for kind, reach in ((FINISH, Q.before), (RESTART, Q.after)):
                of = self._chosen(kind)
                more = [k for k, how in of.items() if how == WITH_MORE]
                kept = {k for k, how in of.items() if how != CAME_WITH} | (
                    reach(self.book, more) if more else set())
                kept |= self._givers(kept & of.keys())
                for k in of:
                    if k not in kept:
                        del self._edits[f"{kind}{k}", ON]
            # one that can't start anew or be completed without another that
            # is gone
            again = self.restarting
            if self._givers_again(again)[0]:
                for k in again:
                    if self._givers_again({k})[0]:
                        del self._edits[f"{RESTART}{k}", ON]
                continue
            of = self.finishing
            lost = [k for k, b in self.plan().bad.items()
                    if k in of and b.giver and b.giver not in of]
            if not lost:
                return
            for k in lost:
                del self._edits[f"{FINISH}{k}", ON]

    def _givers(self, keys: Iterable[int]) -> set[int]:
        """The quests that give what these take and CDUMM can't make, also
        what those take."""
        works, out, todo = self.book.works, set(), list(keys)
        while todo:
            for r in self._takes_given(todo.pop()):
                more = works.givers.get(r.item, set()) - out
                out |= more
                todo += more
        return out

    # -- in words -------------------------------------------------------

    def _name(self, key: int) -> str:
        return self.book.quests[key].title \
            if self._has_name(key) else tr("save.quests.hidden_quest")

    def items_text(self, items: Mapping[int, int]) -> str:
        """"3 Iron Ore, 200 Copper"."""
        return joined(tr(
            "save.quests.number_of", n=f"{n:,}",
            item=tr("save.quests.copper") if k == Q.COPPER
            else self._item(k)) for k, n in items.items())

    def lost_texts(self, plan: Q.Finish, quests: Collection[int]
                   ) -> tuple[list[str], int]:
        """The rewards of these quests that nobody gives, each named once
        with how many there are, and how many more there are that the player
        hasn't come to."""
        got: Counter[tuple[str, int, str, int]] = Counter()
        hidden = 0
        for q in quests:
            for x in plan.lost.get(q, ()):
                if not self.knows_task(x.task):
                    hidden += 1
                    continue
                # which one it is, where the words don't tell
                of = q if x.what in (Q.ANOTHER_STEP, Q.WORLD) \
                    and len(quests) > 1 else 0
                got[x.what, x.item, x.name, of] += x.count
        out = []
        for (what, item, name, of), n in got.items():
            if what == Q.ITEM:
                text = tr("save.quests.number_of", n=f"{n:,}",
                          item=self._item(item)) if n > 1 \
                    else self._item(item)
            elif what == Q.TRUST:
                text = tr("save.quests.lost_contribution", n=f"{n:,}",
                          faction=name.rpartition("_")[2])
            elif what == Q.ANOTHER_STEP:
                text = tr("save.quests.lost_step") if n == 1 \
                    else tr("save.quests.lost_steps", n=f"{n:,}")
            else:
                text = tr("save.quests.lost_world_change") if n == 1 \
                    else tr("save.quests.lost_world_changes", n=f"{n:,}")
            out.append(tr("save.quests.lost_of", what=text,
                          quest=self._name(of)) if of else text)
        return out, hidden

    def added_texts(self, plan: Q.Finish, quests: Iterable[int]
                    ) -> tuple[str, bool]:
        """What is added for these quests, and whether there is more for
        steps the player hasn't come to."""
        items: Counter[int] = Counter()
        hidden = False
        for q in quests:
            for t in self.book.works.quests[q].tasks() \
                    if q in plan.added_for else ():
                got = plan.added_task.get(t.key)
                if got and self.knows_task(t.key):
                    items.update(got)
                elif got:
                    hidden = True
        return self.items_text(items), hidden

    def changes(self) -> Iterator[tuple[str, str]]:
        """The changes, a card and a sentence each."""
        p = self.plan()
        for kind, of, together in ((FINISH, self.finishing, FINISH_WITH),
                                   (RESTART, self.restarting, RESTART_WITH)):
            by = {how: [k for k, x in of.items() if x == how]
                  for how in (WITH_ALL, CAME_WITH)}
            said = set()
            for k, how in of.items():
                if len(by.get(how, ())) >= _MANY:
                    if how not in said:
                        said.add(how)
                        many = self._how_many(kind, by[how])
                        yield (ALL, tr("save.quests.lines", what=many)) \
                            if how == WITH_ALL else (together, tr(
                                "save.quests.lines_with", what=many))
                    continue
                yield f"{kind}{k}", tr(
                    "save.quests.line_reset", quest=self._name(k)) \
                    if kind == RESTART else self._completed_text(k, p)

    def _completed_text(self, key: int, plan: Q.Finish) -> str:
        """The line of one completed quest."""
        plain, some, more, unseen = _COMPLETED[self.ends(key)]
        name = self._name(key)
        if not plan.added_for.get(key):
            return tr(plain, quest=name)
        items, hidden = self.added_texts(plan, (key,))
        return tr(more if hidden else some, quest=name, items=items) \
            if items else tr(unseen, quest=name)

    def _how_many(self, kind: str, keys: list[int]) -> str:
        if kind == RESTART:
            return tr("save.quests.count_reset", n=f"{len(keys):,}")
        n = sum(map(self.ends, keys))
        rest = len(keys) - n
        if n and rest:
            return tr("save.quests.count_done_and_steps", done=f"{n:,}",
                      steps=f"{rest:,}")
        return trn("save.quests.count_done", n) if n \
            else trn("save.quests.count_steps", rest)

    def uses_dlc(self) -> bool:
        """Whether a change needs the DLC."""
        of = {*self.finishing, *self.restarting}
        if self.shut or not of:
            return False
        works, p = self.book.works, self.plan()
        return any(self.book.quests[k].dlc for k in of) \
            or not works.dlc.isdisjoint(p.steps) \
            or any(works.things[k].dlc for k in p.added)

    # -- writing --------------------------------------------------------

    def write(self, body: F.Body, steps: RowList, plan: Q.Finish
              ) -> dict[tuple, tuple]:
        """Put the changes in; ``steps`` are the rows of the steps, whose
        differences are the caller's to give. What comes back are all the
        others."""
        again, works = self.restarting, self.book.works
        if set(plan.quests) != set(self.finishing):
            raise F.UnknownSave("the quests can't be completed like this")
        now = newest(body.block(_BLOCK))
        quests = RowList(body, _BLOCK, _QUESTS, "QuestStateData",
                         "_questKey")
        out: dict[tuple, tuple] = {}
        for k in again:
            quests.put(k, _state=_WAITS, _delayedFromQuestKey=k,
                       _delayTime=None, _branchedTime=None,
                       _completedTime=None)
        if again:
            steps.remove(t.key for k in again
                         for t in works.quests[k].tasks())
            out |= _without_scenes(body, {
                s for k in again for s in works.quests[k].stages})
        for k in plan.quests:
            if quests.state(k) != _RUNS:
                now += 1
                quests.put(k, _state=_RUNS, _branchedTime=now,
                           _delayedFromQuestKey=None, _delayTime=None,
                           _completedTime=None)
        for k, state in plan.steps.items():
            now += 1
            new = {} if k in steps.by_key else {
                "_uiState": 1, "_branchedTime": now, "_newAlarm": 0}
            if state == _DONE:
                new["_completedTime"] = now
            steps.put(k, _state=state, _delayedTime=None,
                      _delayedFromMissionKey=None, **new)
        return out | quests.differences() | self._free_places(body, plan)

    def _free_places(self, body: F.Body, plan: Q.Finish
                     ) -> dict[tuple, tuple]:
        """End the fights of the completed quests."""
        gauges = [g for k in plan.quests
                  for g in self.book.works.quests[k].gauges]
        if not gauges:
            return {}
        fights = RowList(body, _BLOCK, _FIGHTS, "QuestGaugeStateData",
                         "_key")
        for g in gauges:
            if fights.state(g.key) not in (_ENDED, _DONE):
                fights.put(g.key, _state=_DONE)
        nodes = RowList(body, _PLACES, _NODES, "FactionNodeElementSaveData",
                        "_ownerFactionKey")
        for p in sorted({p for g in gauges for p in g.places}):
            x = nodes.by_key.get(p)
            if x is not None and x.int("_isBlock") \
                    and not self._is_fought_for(p, plan):
                nodes.put(p, _factionState=_FREE,
                          _blockadingFactionKey=_NOBODY, **{
                              f: None for f in _HELD if f in x.type.index})
        return fights.differences() | nodes.differences()

    def _is_fought_for(self, place: int, plan: Q.Finish) -> bool:
        """Whether a quest that isn't over also fights for a place."""
        return any(q not in plan.quests
                   and (self._rows.quests.get(q) != _DONE
                        or (f"{RESTART}{q}", ON) in self._edits)
                   for q in self.book.works.fights.get(place, ()))

    def came_out(self, body: F.Body) -> bool:
        """Whether a written save read again has these quests as they were
        asked for."""
        block, plan = body.block(_BLOCK), self.plan()
        quests = {x.int("_questKey"): x for x in block.list(_QUESTS)}
        steps = {x.int("_key"): x.int("_state") for x in block.list(_STEPS)}
        scenes = {x.int("_key") for x in block.list(_SCENES)}
        works = self.book.works
        return set(plan.quests) == set(self.finishing) \
            and all(quests[k].int("_state") == _RUNS for k in plan.quests) \
            and all(steps.get(k) == s for k, s in plan.steps.items()) \
            and all(quests[k].int("_state") == _WAITS
                    and quests[k].int("_delayedFromQuestKey") == k
                    and not any(t.key in steps
                                for t in works.quests[k].tasks())
                    and scenes.isdisjoint(works.quests[k].stages)
                    for k in self.restarting)


# ── a body ─────────────────────────────────────────────────────────────


def _check(body: F.Body) -> None:
    """That what is read and written is stored the way it is known."""
    for name, wanted in _SCHEMA.items():
        got = [t for t in body.types if t.name == name]
        if len(got) != 1:
            raise F.UnknownSave(f"{len(got)} types named {name}")
        has = {f.name: (f.kind, f.size) for f in got[0].fields}
        if any(has.get(n) != w for n, w in wanted.items()):
            raise F.UnknownSave(f"{name} is stored differently")


def _without_scenes(body: F.Body, scenes: set[int]) -> dict[tuple, tuple]:
    """Take out the rows of these scenes."""
    nth = next(i for i, b in enumerate(body.blocks)
               if b.type.name == _BLOCK)
    held = body.blocks[nth].raw(_SCENES)
    if held is None:
        return {}
    gone = {i: x for i, x in enumerate(held.items)
            if x.int("_key") in scenes}
    held.items[:] = [x for i, x in enumerate(held.items) if i not in gone]
    return {(nth, _SCENES, i, F.GONE): (x, None) for i, x in gone.items()}
