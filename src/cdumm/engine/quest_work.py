"""What the quests of the game consist of, beyond what is shown of them: all
of their steps with what each takes and gives, the scenes they run and the
fights for places that belong to them. ``quest_finish`` works out from it
what completing a quest means.

Qt-free. ``quest_tables`` reads this together with the quests.

MEASURED ON GAME 2.07.03
------------------------
* The steps are the missions of a quest that are in no other one, and their
  goals the ``_subMissionList``; goals have none of their own. The first step
  of 29 quests, those that gather what a people ask for, has neither a name
  nor a goal: it only stands there so that the others can start.
* What happens when one is done is its ``_resultDataList``. A result has
  marks, and the game keeps with each step which of them were paid. Those
  without a mark are paid once, when it finishes.
* Of the kinds of result only 0 gives something: a record of ``dropsetinfo``
  whose text names it. 1 takes an item, and with ``m13`` it doesn't mind when
  there is none. The others finish another record or change the world.
* A scene is a ``stageinfo`` record that names its quest; the quests
  themselves don't list all of theirs. No scene of a quest that is shown
  gives anything.
"""
from __future__ import annotations

import re
import struct
from collections import defaultdict
from collections.abc import Collection, Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from cdumm.engine import save_items as I
from cdumm.engine.mod_maker_data import ITEMS
from cdumm.engine.quest_guard import Flow, read_flow

if TYPE_CHECKING:
    from cdumm.engine.quest_tables import _Quests

__all__ = ["ANOTHER", "GIVES", "TAKES", "Gauge", "Result", "Task", "Thing",
           "Work", "Works", "read_works"]

#: kinds of result: it gives, it takes, it finishes another record; all the
#: others change the world
GIVES, TAKES, ANOTHER = 0, 1, 2


@dataclass(frozen=True, slots=True)
class Result:
    """One thing that happens when a step or a goal is done."""

    kind: int
    #: its marks, which the game notes in the row when it has paid this
    tags: tuple[int, ...] = ()
    #: what it gives: (item, how many), knowledge, and (name, how much) of
    #: contribution
    items: tuple[tuple[int, int], ...] = ()
    knows: tuple[int, ...] = ()
    trust: tuple[tuple[str, int], ...] = ()
    #: it also gives something else, like a companion
    more: bool = False
    #: what it takes, and whether the game insists on it
    item: int = 0
    count: int = 0
    insists: bool = False

    @property
    def marked(self) -> bool:
        return bool(self.tags)

    def is_due(self, paid: Collection[int]) -> bool:
        """Whether the game pays this when it loads the save, though the row
        has the marks ``paid``: it wants one of its marks that isn't there."""
        return any(k not in paid for k in self.tags)

    @property
    def pays(self) -> bool:
        return bool(self.items or self.knows or self.trust or self.more)


@dataclass(frozen=True, slots=True)
class Task:
    """A step of a quest, or a goal of one."""

    key: int
    #: it has a name of its own, so the player can see it
    named: bool = True
    optional: bool = False
    results: tuple[Result, ...] = ()
    goals: tuple[Task, ...] = ()
    #: the steps of the same quest that start after it
    starts: tuple[int, ...] = ()

    @property
    def pays(self) -> bool:
        return any(r.pays for r in self.results)

    @property
    def insists(self) -> bool:
        """Whether it can't be done without giving something away."""
        return any(r.insists for r in self.results)


@dataclass(frozen=True, slots=True)
class Gauge:
    """A fight for a place."""

    key: int
    places: tuple[int, ...] = ()


@dataclass(frozen=True, slots=True)
class Work:
    #: the first one first, each after those that start it
    steps: tuple[Task, ...] = ()
    #: the scenes
    stages: frozenset[int] = frozenset()
    gauges: tuple[Gauge, ...] = ()

    def tasks(self) -> Iterator[Task]:
        """Every step, each followed by its goals."""
        for s in self.steps:
            yield s
            yield from s.goals


@dataclass(frozen=True, slots=True)
class Thing:
    """An item that a quest takes or gives."""

    key: int
    #: the bag it goes to by itself
    bag: int = I.BAG
    #: how many go on one stack
    stack: int = 1
    #: how a new one is stored, when CDUMM can make one
    offer: I.Offer | None = None
    #: it may be added in place of a reward the game doesn't give
    gift: bool = False
    dlc: bool = False


@dataclass
class Works:
    """The work of all quests of a book."""

    quests: dict[int, Work] = field(default_factory=dict)
    things: dict[int, Thing] = field(default_factory=dict)
    #: steps and goals that only the DLC has
    dlc: frozenset[int] = frozenset()
    #: what starts what, for ``quest_guard``
    flow: Flow = field(default_factory=Flow)

    def __post_init__(self) -> None:
        #: an item -> the quests that give it
        self.givers: dict[int, set[int]] = defaultdict(set)
        #: a place -> the quests that have a fight for it
        self.fights: dict[int, set[int]] = defaultdict(set)
        #: a step or a goal -> its quest
        self.quest_of: dict[int, int] = {}
        for q, w in self.quests.items():
            for t in w.tasks():
                self.quest_of[t.key] = q
                for r in t.results:
                    for item, _n in r.items:
                        self.givers[item].add(q)
            for g in w.gauges:
                for p in g.places:
                    self.fights[p].add(q)


# ── reading ────────────────────────────────────────────────────────────

#: what is read of a scene
_SCENE = ("_parentQuest", "_characterDesc", "_hierarchyDesc",
          "_sequencerStage", "_stageDataType")
_CALL = re.compile(r"(\w+)\s*\(([^()]*)\)")


def _u32(v: bytes | str) -> int:
    return struct.unpack_from(
        "<I", v if isinstance(v, bytes) else bytes.fromhex(v))[0]


class _Works:
    def __init__(self, quests: _Quests):
        self.load, self.dlc = quests.load, quests.dlc
        self.base = quests.base["missioninfo"]
        self.quests, self.rows = quests.quests, quests.missions
        self.items = {e.internal.lower(): e for e in
                      self.load.catalog.entries(ITEMS)}
        self.used: set[int] = set()

    def read(self, shown: Iterable[int]) -> Works:
        shown = set(shown)
        stages: dict[int, set[int]] = defaultdict(set)
        scenes: dict[int, dict] = {}
        rows = self.load.rows("stageinfo")
        for t in (rows.base, rows.dlc if self.dlc else None):
            for i, (key, r) in enumerate(self.load.read(
                    t, _SCENE) if t is not None else ()):
                if not i % 500:
                    self.load.go_on()
                if r["_parentQuest"] in shown:
                    stages[r["_parentQuest"]].add(key)
                scenes[key] = r             # the DLC's wins
        gauges: dict[int, list[Gauge]] = defaultdict(list)
        rows = self.load.rows("questgaugeinfo")
        for t in (rows.dlc if self.dlc else None, rows.base):
            for key, r in self.load.read(
                    t, ("_parentQuest", "_factionNodeInfoList")) \
                    if t is not None else ():
                q = r["_parentQuest"]
                if q in shown and all(g.key != key for g in gauges[q]):
                    gauges[q].append(Gauge(
                        key, tuple(r["_factionNodeInfoList"])))
        works = {q: Work(self._steps(q), frozenset(stages[q]),
                         tuple(sorted(gauges[q], key=lambda g: g.key)))
                 for q in sorted(shown)}
        return Works(works, {k: self._thing(k) for k in sorted(self.used)},
                     frozenset(t.key for w in works.values()
                               for t in w.tasks() if t.key not in self.base),
                     read_flow(self.quests, self.rows, scenes))

    def _steps(self, quest: int) -> tuple[Task, ...]:
        """The steps, each after those that start it."""
        tops = [m for m in self.quests[quest]["_missionList"]
                if m in self.rows
                and not self.rows[m]["_parentMissionInfo"]]
        starts: dict[int, dict[int, None]] = {}
        for m in tops:
            to: dict[int, None] = {}
            for x in (m, *self._goals(m)):
                for b in self.rows[x]["_branchMissionList"]:
                    t = _u32(b)
                    if t in self.rows:
                        t = self.rows[t]["_parentMissionInfo"] or t
                    if t in tops and t != m:
                        to[t] = None
            starts[m] = to
        waits = {m: sum(m in to for to in starts.values()) for m in tops}
        ready, order = [m for m in tops if not waits[m]], []
        while ready:
            m = ready.pop(0)
            order.append(m)
            for t in starts[m]:
                waits[t] -= 1
                if not waits[t]:
                    ready.append(t)
        # those that start each other keep the game's order
        order += [m for m in tops if m not in order]
        return tuple(self._task(m, tuple(starts[m]), tuple(
            self._task(g) for g in self._goals(m))) for m in order)

    def _goals(self, step: int) -> list[int]:
        return [m for m in self.rows[step]["_subMissionList"]
                if m in self.rows]

    def _task(self, key: int, starts: tuple[int, ...] = (),
              goals: tuple[Task, ...] = ()) -> Task:
        r = self.rows[key]
        return Task(key, bool(self.load.title(r["_name#2"])),
                    bool(r["_optional"]), tuple(
                        self._result(x["m0"]) for x in r["_resultDataList"]),
                    goals, starts)

    def _result(self, x: dict) -> Result:
        kind, tags = x["m0"], tuple(x["m1"])
        if kind == TAKES:
            self.used.add(x["m3"])
            return Result(kind, tags, item=x["m3"], count=x["m4"],
                          insists=not x["m13"])
        if kind != GIVES:
            return Result(kind, tags)
        rows, items, knows, trust = \
            self.load.rows("dropsetinfo"), [], [], []
        more = False
        r = self.dlc and rows._of(rows.dlc, x["m2"], ("_originalString",)) \
            or rows._of(rows.base, x["m2"], ("_originalString",))
        text = r["_originalString"] if r else ""
        if isinstance(text, bytes):
            text = text.decode("utf-8", "replace")
        for what, said in _CALL.findall(text):
            name, *n = (s.strip() for s in said.split(","))
            n = int(n[0]) if n and n[0].isdigit() else 1
            if what == "Item":
                key = self.items[name.lower()].key
                self.used.add(key)
                items.append((key, n))
            elif what == "Knowledge" \
                    and name.lower() in self.load.key_of:
                knows.append(self.load.key_of[name.lower()])
            elif what == "SubLevelExp":
                trust.append((name, n))
            else:
                more = True
        return Result(kind, tags, tuple(items), tuple(knows),
                      tuple(trust), more)

    def _thing(self, key: int) -> Thing:
        catalog = self.load.catalog
        ours = I.comes_with_dlc(catalog, key)
        bag, stack, offer, gift = I.handed(catalog, key, ours)
        return Thing(key, bag, stack, offer, gift, ours)


def read_works(quests: _Quests, shown: Iterable[int]) -> Works:
    """The work of the quests ``shown``. Raises what reading a table
    raises, and :class:`KeyError` for a reward that isn't there."""
    return _Works(quests).read(shown)
