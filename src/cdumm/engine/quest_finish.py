"""What it takes to complete quests, or to start one anew: which records of a
save change, what the player has to have for it, what is put in the bag, and
what doesn't work.

Qt-free, and nothing here is written: :func:`plan` answers for a save that is
described by its rows and its bag, and ``save_quests`` writes what it says.
``quest_work`` has what the quests consist of.

HOW THE GAME IS LEFT TO DO IT (read in the program of game 2.07.03, and seen
in a save the game wrote after it; see ``quest_edits``)
----------------------------------------------------------------------------
When a save is loaded, the game goes through the steps in the order of their
rows. First it pays the marked rewards of finished ones that weren't paid
yet, and gives the knowledge a finished one should have given. Then it
finishes every goal a finished step still needs, which takes and pays what
belongs to it, and with that the quest, and starts what comes after it.

* So a quest is completed by saying that it runs and that its steps are
  finished. Its goals, their marks and the quest's own end are the game's.
* A goal the step doesn't need is not finished by the game. Where one gives
  something it is written as finished, so its marked rewards and its
  knowledge are paid too. The few other things it would give are put in the
  bag here when CDUMM can make them, and named when it can't
  (:attr:`Finish.lost`).
* The same goes for a step the quest can do without: only one that gives
  something is finished.
* When a goal takes something that isn't there, the game gives nothing at
  all for it. So every goal is gone through here in the game's order, and
  what is missing is added. What can't be made has to come from the quest
  that gives it, or its step is left for the player.
* What the game does when a bag is full isn't known, so what doesn't fit
  isn't done. Where a reward goes is up to the game, which pays it when it
  loads the save. So when the bag is too full, other things in it move to the
  camp's Private Storage first (:class:`Space`), and only what CDUMM hands
  out itself can go straight there.
* Of a step that is finished already when the save is loaded, the game puts
  the marked rewards in the Private Storage. They are counted for both.
* A quest starts anew when it waits, names itself as what it waited for, and
  has no rows of steps, goals or scenes.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from heapq import heapify, heappop, heappush

from cdumm.engine import quest_work as W
from cdumm.engine import save_items as I
from cdumm.engine.quest_tables import QuestBook

__all__ = ["ANOTHER_STEP", "FINISHED", "HAD", "ITEM", "MADE", "OVER",
           "RUNS", "TRUST", "WAITS", "WORLD", "Bad", "Bag", "Finish", "Lost",
           "Rows", "Space", "after", "before", "fit", "order", "plan",
           "slots_with", "space"]

WAITS, RUNS, FINISHED = 1, 2, 5
#: the mark of a step the game itself finished
OVER = 1503472295
#: the item that is money
COPPER = 1
#: what isn't given: an item, contribution, a step that would finish along
#: with it, and a change in the world
ITEM, TRUST, ANOTHER_STEP, WORLD = "item", "trust", "step", "world"
#: why a quest can't be completed: an item is missing that nothing can give
#: now, or that is there but can't be made more
MADE, HAD = "made", "had"


@dataclass(frozen=True, slots=True)
class Lost:
    """A reward that nobody gives."""

    what: str
    item: int = 0
    name: str = ""
    count: int = 1
    #: the step or the goal it is of
    task: int = 0


@dataclass(frozen=True, slots=True)
class Bad:
    """Why a quest can't be completed."""

    why: str
    item: int
    #: the step that takes it, and the quest that gives it or 0
    step: int
    giver: int = 0


@dataclass
class Rows:
    """How the quests and their steps are in a save, the steps in the order
    of the save."""

    quests: Mapping[int, int | None] = field(default_factory=dict)
    steps: Mapping[int, int | None] = field(default_factory=dict)
    #: step or goal -> the marks of what the game has paid already. A
    #: finished one is only here when the game has yet to pay it.
    paid: Mapping[int, frozenset[int]] = field(default_factory=dict)


@dataclass
class Bag:
    """What the player has, with the other changes in it."""

    #: item -> how many, in the bag and with the quest items
    count: dict[int, int] = field(default_factory=dict)
    #: item -> how many slots it takes
    slots: dict[int, int] = field(default_factory=dict)
    #: free slots of the bag, and for quest items
    room: int = 0
    quest_room: int = 0
    #: items whose number can't be changed
    fixed: frozenset[int] = frozenset()
    #: how many new things it can take, for which each needs a number, and
    #: why no more
    numbers: int = 999
    closed: str = ""
    #: the same when it can't take anything at all, whatever is left
    shut: str = ""
    #: how many slots at the start of the bag count, when it has more or
    #: things past those, or 0
    first: int = 0
    #: what challenges pay on the same load: item -> how many, and how many
    #: go on a stack. The slots that takes by itself aren't in ``room``. It
    #: may come after the quests, so nothing can be taken from it
    coming: Mapping[int, tuple[int, int]] = field(default_factory=dict)
    #: how many things in it can move to the Private Storage, how many slots
    #: there may be used, and which items can be handed out there
    movable: int = 0
    chest: int = 0
    stores: frozenset[int] = frozenset()


@dataclass(frozen=True, slots=True)
class Space:
    """How the bag gets the slots that rewards need."""

    #: how many they need, and how many are free
    needed: int = 0
    free: int = 0
    #: how many things that CDUMM hands out go straight to the Private
    #: Storage, and how many of those in the bag move there
    gifts: int = 0
    moves: int = 0
    #: how many slots are missing even so
    lacks: int = 0
    #: ``Bag.first``
    first: int = 0


@dataclass
class Finish:
    """What completing some quests means."""

    #: the quests, in the order in which their rows are written
    quests: tuple[int, ...] = ()
    #: step or goal -> its new state, in the order they are written
    steps: dict[int, int] = field(default_factory=dict)
    #: item -> how many are put in the bag
    added: dict[int, int] = field(default_factory=dict)
    #: quest -> what of that is for it
    added_for: dict[int, dict[int, int]] = field(default_factory=dict)
    #: step or goal -> the same
    added_task: dict[int, dict[int, int]] = field(default_factory=dict)
    #: item -> how many the quests take
    taken: dict[int, int] = field(default_factory=dict)
    #: quest -> the rewards nobody gives
    lost: dict[int, list[Lost]] = field(default_factory=dict)
    #: quest -> (step, item) that stay for the player to do
    left: dict[int, list[tuple[int, int]]] = field(default_factory=dict)
    #: quest -> why it isn't completed
    bad: dict[int, Bad] = field(default_factory=dict)
    #: a quest that was finished in the save before, and that the game has
    #: yet to do its part of -> what it will miss then
    short: dict[int, Bad] = field(default_factory=dict)
    #: quest -> those that have to be completed with it
    needs: dict[int, set[int]] = field(default_factory=dict)
    #: how many of what is added are new things and not more on a stack
    new_things: int = 0
    #: new slots it takes in the bag, besides those of ``Bag.coming``, and
    #: of the quest items
    slots: int = 0
    quest_slots: int = 0
    #: (item, how many there are then, how many go on a stack), each time one
    #: in the bag changes, in the game's order
    moves: tuple[tuple[int, int, int], ...] = ()
    #: knowledge the game gives for it
    knows: frozenset[int] = frozenset()
    #: the items among ``added`` that no quest takes and that may be put in
    #: the Private Storage instead of the bag, once for each slot
    stray: tuple[int, ...] = ()
    #: how many slots of the Private Storage the game may fill itself
    sent: int = 0

    def fits(self, bag: Bag) -> bool:
        return (not self.new_things or self.new_things <= bag.numbers) \
            and (not self.slots or self.slots <= bag.room
                 or not self.space(bag).lacks) \
            and (not self.quest_slots
                 or self.quest_slots <= bag.quest_room)

    def space(self, bag: Bag) -> Space:
        """What the bag needs for this and for ``Bag.coming`` together."""
        pay = slots_with(bag, bag.coming) if bag.coming else 0
        return space(replace(bag, room=bag.room + pay), self.slots + pay,
                     self, pay)

    def is_finished(self, task: int) -> bool:
        """Whether a step or an extra goal is written as finished."""
        return self.steps.get(task) == FINISHED


# ── which quests ───────────────────────────────────────────────────────


def _reach(start: Iterable[int], next_: Callable[[int], Iterable[int]]
           ) -> set[int]:
    seen, todo = set(), list(start)
    first = set(todo)
    while todo:
        for k in next_(todo.pop()):
            if k not in seen and k not in first:
                seen.add(k)
                todo.append(k)
    return seen


def before(book: QuestBook, keys: Iterable[int],
           stop: Callable[[int], bool] = lambda _key: False) -> set[int]:
    """The quests before these, also those before them. ``stop`` says for
    which one there is no need to look further."""
    return {k for k in _reach(keys, lambda k: (
        x.before for x in book.before(k) if not stop(x.before)))}


def after(book: QuestBook, keys: Iterable[int]) -> set[int]:
    """The quests after these, also those after them."""
    return _reach(keys, lambda k: (x.after for x in book.after(k)))


def order(book: QuestBook) -> list[int]:
    """All quests, each after those it needs and those that give what it
    takes; besides that as the book has them."""
    works, held = book.works, book.__dict__.get("_order")
    if held is not None:
        return held
    needs = {k: {x.before for x in book.before(k)} - {k}
             for k in book.quests}
    if works is not None:
        more = {k: set(v) for k, v in needs.items()}
        for k, w in works.quests.items():
            for t in w.tasks():
                for r in t.results:
                    if r.insists and works.things[r.item].offer is None:
                        more[k] |= works.givers.get(r.item, set()) - {k}
        got = _sorted(more)
        if len(got) == len(needs):
            needs = more
    got = _sorted(needs)
    book.__dict__["_order"] = got = got + [
        k for k in book.quests if k not in set(got)]
    return got


def _sorted(needs: Mapping[int, set[int]]) -> list[int]:
    """The keys, each after those it needs; those in a circle are left
    out."""
    at = {k: i for i, k in enumerate(needs)}
    wait = {k: {x for x in of if x in at} for k, of in needs.items()}
    then: dict[int, list[int]] = defaultdict(list)
    for k, of in wait.items():
        for x in of:
            then[x].append(k)
    ready = [at[k] for k, of in wait.items() if not of]
    heapify(ready)
    keys, out = list(at), []
    while ready:
        k = keys[heappop(ready)]
        out.append(k)
        for x in then[k]:
            wait[x].discard(k)
            if not wait[x]:
                heappush(ready, at[x])
    return out


# ── what it means ──────────────────────────────────────────────────────


def _todo(step: W.Task, rows: Rows) -> dict[int, int]:
    """What is written of a step that isn't finished: it and its extra
    goals."""
    if step.optional and not step.pays and not any(
            g.pays for g in step.goals):
        return {}
    if not step.named and not step.goals:
        # it stays open in the game too
        return {} if rows.steps.get(step.key) == RUNS else {step.key: RUNS}
    # goals before the step: the game goes by the rows, and a step that is
    # looked at finds them finished
    return {g.key: FINISHED for g in step.goals
            if g.optional and g.pays and not g.insists
            and rows.steps.get(g.key) != FINISHED} | {step.key: FINISHED}


def _new_slots(n: int, stack: int, had: int) -> int:
    """How many more slots than it ``had`` so many of an item take. One that
    is all gone leaves its slots."""
    return max(0, -(-n // stack) - had) if n > 0 else -had


def space(bag: Bag, slots: int, plan: Finish, pay: int = 0) -> Space:
    """How the bag gets that many slots for what is in ``plan`` and what
    challenges pay, which by itself takes ``pay`` of them. The game may put
    any of that in the Private Storage too."""
    short = max(0, slots - bag.room)
    there = max(0, bag.chest - plan.sent - pay)
    gifts = min(short, len(plan.stray), there)
    moves = min(short - gifts, bag.movable, there - gifts)
    return Space(slots, max(0, bag.room), gifts, moves, short - gifts - moves,
                 bag.first)


def slots_with(bag: Bag, coming: Mapping[int, tuple[int, int]],
               moves: Iterable[tuple[int, int, int]] = ()) -> int:
    """How many new slots of the bag it takes at the most when these rewards
    of challenges come (as in ``Bag.coming``) while quests move things. Both
    go on the same stacks."""
    over = {k: _new_slots(bag.count.get(k, 0) + n, stack,
                          bag.slots.get(k, 0))
            for k, (n, stack) in coming.items()}
    now = most = sum(over.values())
    for k, n, stack in moves:
        more = _new_slots(n + coming.get(k, (0,))[0], stack,
                          bag.slots.get(k, 0))
        now += more - over.get(k, 0)
        over[k] = more
        most = max(most, now)
    return most


class _Slots:
    """How many new slots the things in ``count`` take, at the most."""

    def __init__(self, things: Mapping[int, W.Thing], bag: Bag,
                 count: Mapping[int, int]):
        self._things, self._had, self._count = things, bag.slots, count
        self._coming = bag.coming
        self._over = Counter({
            k: _new_slots(bag.count.get(k, 0) + n, stack,
                          bag.slots.get(k, 0))
            for k, (n, stack) in bag.coming.items()})
        self.moves: list[tuple[int, int, int]] = []
        #: of the bag, and of the quest items
        self._now, self.most = [0, 0], [0, 0]

    def look(self, item: int) -> None:
        """The number of this item changed."""
        t = self._things[item]
        if t.bag not in (I.BAG, I.QUEST_BAG) or item == COPPER:
            return
        which, n = int(t.bag == I.QUEST_BAG), self._count[item]
        if not which:
            self.moves.append((item, n, t.stack))
        more = _new_slots(n + self._coming.get(item, (0,))[0], t.stack,
                          self._had.get(item, 0))
        self._now[which] += more - self._over[item]
        self._over[item] = more
        self.most[which] = max(self.most[which], self._now[which])


class _Try:
    """The quests ``chosen`` gone through as the game does it on load."""

    def __init__(self, book: QuestBook, rows: Rows, bag: Bag,
                 chosen: Iterable[int], skip: set[int]):
        self.works, self.rows, self.bag = book.works, rows, bag
        chosen = set(chosen)
        self.quests = [k for k in order(book) if k in chosen]
        self.steps: dict[int, int] = {}
        self.gifts: Counter[int] = Counter()
        #: quest -> what is added for it
        self.for_quest: dict[int, Counter[int]] = defaultdict(Counter)
        self.for_task: dict[int, Counter[int]] = defaultdict(Counter)
        #: what those miss that were finished before
        self.short: dict[int, Bad] = {}
        self.lost: dict[int, list[Lost]] = defaultdict(list)
        self.knows: set[int] = set()
        #: slots of the Private Storage that the game may fill
        self.sent = 0
        for q in self.quests:
            for s in self.works.quests[q].steps:
                if rows.steps.get(s.key) == FINISHED or s.key in skip:
                    continue
                todo = _todo(s, rows)
                self.steps |= todo
                if todo.get(s.key) == FINISHED:
                    self._extras(q, s)

    def _extras(self, quest: int, step: W.Task) -> None:
        """What the game doesn't give of a step and its extra goals."""
        for t in (step, *(g for g in step.goals if g.optional)):
            if self.rows.steps.get(t.key) == FINISHED:
                continue
            for r in t.results:
                if r.kind == W.TAKES or r.kind == W.GIVES and not r.pays:
                    continue
                if t.key in self.steps:
                    # of a finished one, the game pays these on load
                    self.knows.update(r.knows)
                    if r.marked:
                        continue
                self._lose(quest, t.key, r)

    def _add_for(self, quest: int, task: int, item: int, n: int) -> None:
        self.for_quest[quest][item] += n
        self.for_task[task][item] += n

    def _lose(self, quest: int, task: int, r: W.Result) -> None:
        lost = self.lost[quest]
        if r.kind == W.ANOTHER:
            lost.append(Lost(ANOTHER_STEP, task=task))
        elif r.kind != W.GIVES or r.more:
            lost.append(Lost(WORLD, task=task))
        for item, n in r.items:
            if self.works.things[item].gift:
                self.gifts[item] += n
                self._add_for(quest, task, item, n)
            else:
                lost.append(Lost(ITEM, item, count=n, task=task))
        lost += [Lost(TRUST, name=name, count=n, task=task)
                 for name, n in r.trust]

    def results(self) -> Iterable[tuple[int, int, W.Result]]:
        """(quest, step, result) in the order in which the game comes to
        them."""
        rows, known = self.rows.steps, _index(self.works)
        row_order = [k for k in rows if k in known] + [
            k for k in self.steps if k not in rows]
        for k in row_order:
            if self.steps.get(k) == FINISHED or rows.get(k) == FINISHED \
                    and k in self.rows.paid:
                q, _top, t = known[k]
                for r in t.results:
                    if r.is_due(self.rows.paid.get(k, ())):
                        yield q, k, r
        for k in row_order:
            q, top, step = known[k]
            # also one that was finished here before and not yet loaded
            if not top or self.steps.get(k, rows.get(k)) != FINISHED:
                continue
            for g in step.goals:
                if not g.optional and rows.get(g.key) != FINISHED:
                    for r in g.results:
                        yield q, k, r

    def run(self) -> tuple[Counter, Counter, dict, _Slots]:
        """What has to be added, what is taken, the first thing each quest
        lacks that can't be made, and the slots it all takes."""
        things, bag = self.works.things, self.bag
        added = Counter(self.gifts)
        while True:
            count = Counter(bag.count)
            count.update(added)
            taken: Counter[int] = Counter()
            short: Counter[int] = Counter()
            lacks: dict[int, Bad] = {}
            self.short, self.sent = {}, 0
            slots = _Slots(things, bag, count)
            for item in added:
                slots.look(item)
            for q, step, r in self.results():
                if r.kind == W.TAKES:
                    n = r.count
                    if count[r.item] < n:
                        if not r.insists:
                            n = count[r.item]
                        elif step not in self.steps:
                            # it isn't done here
                            self.short.setdefault(q, Bad(MADE, r.item, step))
                            continue
                        else:
                            if r.item != COPPER \
                                    and things[r.item].offer is None:
                                lacks.setdefault(step, Bad(
                                    MADE, r.item, step))
                            elif r.item in bag.fixed:
                                lacks.setdefault(step, Bad(
                                    HAD, r.item, step))
                            short[r.item] += n - count[r.item]
                            self._add_for(q, step, r.item,
                                          n - count[r.item])
                            count[r.item] = n
                    if step in self.steps:
                        taken[r.item] += n
                    count[r.item] -= n
                    slots.look(r.item)
                for item, n in r.items:
                    count[item] += n
                    slots.look(item)
                    if r.marked and things[item].bag == I.BAG \
                            and item != COPPER:
                        self.sent += -(-n // things[item].stack)
                if step in self.steps:
                    self.knows.update(r.knows)
            if lacks or not short:
                return added, taken, lacks, slots
            added.update(short)

    def stray(self) -> tuple[int, ...]:
        """What is handed out for a reward and could go to the Private
        Storage: the bag has none of it, and nothing takes or gives more."""
        moved = {i for _q, _k, r in self.results()
                 for i in (r.item, *(i for i, _n in r.items))}
        things = self.works.things
        return tuple(k for k, n in self.gifts.items()
                     if k in self.bag.stores and k not in moved
                     and k not in self.bag.coming
                     and not self.bag.count.get(k)
                     and (things[k].stack == 1 or n <= things[k].stack)
                     for _i in range(-(-n // things[k].stack)))


def _index(works: W.Works) -> dict[int, tuple[int, bool, W.Task]]:
    """Step or extra goal -> its quest, whether it is a step, and itself."""
    got = works.__dict__.get("_index")
    if got is None:
        got = works.__dict__["_index"] = {
            t.key: (q, t is s, t) for q, w in works.quests.items()
            for s in w.steps for t in (s, *(
                g for g in s.goals if g.optional))}
    return got


def plan(book: QuestBook, rows: Rows, bag: Bag, chosen: Iterable[int],
         may: Callable[[int], bool] = lambda _quest: True) -> Finish:
    """What completing the quests ``chosen`` means; those that are finished
    are left out. A quest that gives what another one takes is completed with
    it when it ``may`` be."""
    works = book.works
    if works is None:
        raise ValueError("the work of the quests couldn't be read")
    chosen = {k for k in chosen if k in works.quests
              and rows.quests.get(k) != FINISHED}
    asked = frozenset(chosen)
    out = Finish()
    skip: set[int] = set()
    while True:
        t = _Try(book, rows, bag, chosen, skip)
        added, taken, lacks, slots = t.run()
        if not lacks:
            break
        # one at a time: what helps one often helps the next
        step, bad = next(iter(lacks.items()))
        _settle(works, rows, out, chosen, skip, works.quest_of[step], bad,
                may)
        # what only one needed that isn't completed isn't either
        while more := chosen - asked.union(*(
                of for q, of in out.needs.items() if q in chosen)):
            chosen -= more
    out.quests, out.steps = tuple(t.quests), t.steps
    out.added = {k: n for k, n in added.items() if n}
    out.new_things = sum(max(0, -(
        -(bag.count.get(k, 0) + n) // works.things[k].stack)
        - bag.slots.get(k, 0)) for k, n in out.added.items() if k != COPPER)
    out.added_for = {q: dict(x) for q, x in t.for_quest.items()}
    out.added_task = {k: dict(x) for k, x in t.for_task.items()}
    out.short = t.short
    out.taken = dict(taken)
    out.lost = {q: x for q, x in t.lost.items() if x}
    out.slots, out.quest_slots = slots.most
    out.moves = tuple(slots.moves)
    out.knows = frozenset(t.knows)
    out.stray, out.sent = t.stray(), t.sent
    out.needs = {q: of for q, of in out.needs.items() if q in chosen}
    out.left = {q: x for q, x in out.left.items() if q in chosen}
    return out


def _settle(works: W.Works, rows: Rows, out: Finish, chosen: set[int],
            skip: set[int], quest: int, bad: Bad,
            may: Callable[[int], bool]) -> None:
    """Find a way around something that is missing."""
    if bad.why == MADE:
        givers = sorted(works.givers.get(bad.item, set()) - {quest})
        # what goes in the bag is also found in the world: a creature, arrows
        found = works.things[bad.item].bag == I.BAG
        for g in () if found else givers:
            if g not in chosen and g not in out.bad and may(g) \
                    and rows.quests.get(g) != FINISHED:
                chosen.add(g)
                out.needs.setdefault(quest, set()).add(g)
                return
        step = next(s for s in works.quests[quest].steps
                    if s.key == bad.step)
        others = [s for s in works.quests[quest].steps if s is not step
                  and s.key not in skip and s.named and not s.optional]
        if (found or not givers) and not step.starts and others:
            skip.add(step.key)
            out.left.setdefault(quest, []).append((step.key, bad.item))
            return
        bad = Bad(MADE, bad.item, bad.step, givers[0] if givers else 0)
    out.bad[quest] = bad
    gone = {quest}
    while gone:
        chosen -= gone
        for q in gone:
            out.needs.pop(q, None)
        gone = {q for q, of in out.needs.items() if of & out.bad.keys()}
        for q in gone:
            out.bad[q] = Bad(bad.why, bad.item, bad.step, quest)


def fit(book: QuestBook, rows: Rows, bag: Bag, chosen: Iterable[int],
        keep: Iterable[int] = (),
        may: Callable[[int], bool] = lambda _quest: True
        ) -> tuple[Finish, list[int]]:
    """:func:`plan` for as many of ``chosen`` as the bag has room for, in
    their order, with ``keep`` whatever happens. The second are those that
    are left for another time."""
    keep = set(keep)
    got = plan(book, rows, bag, keep | set(chosen), may)
    if got.fits(bag):
        return got, []
    todo = [k for k in got.quests if k not in keep]
    # as many of the first as there is room for, then single ones
    lo, hi = 0, len(todo)
    best = plan(book, rows, bag, keep, may)
    while lo < hi - 1:
        mid = (lo + hi) // 2
        now = plan(book, rows, bag, keep | set(todo[:mid]), may)
        if now.fits(bag):
            lo, best = mid, now
        else:
            hi = mid
    out: list[int] = []
    has = _items(book.works, rows, best.quests) | bag.slots.keys()
    for k in todo[lo:]:
        if k in best.quests:
            continue
        new = {book.works.things[i].bag
               for i in _items(book.works, rows, (k,)) - has}
        if I.BAG in new and replace(
                best, slots=best.slots + 1).space(bag).lacks \
                or best.quest_slots >= bag.quest_room \
                and I.QUEST_BAG in new \
                or any(x.before in out for x in book.before(k) if x.whole):
            out.append(k)
            continue
        now = plan(book, rows, bag, {*best.quests, k}, may)
        if now.fits(bag) and k in now.quests:
            best = now
            has |= _items(book.works, rows, (k,))
        else:
            out.append(k)
    return best, out


def _items(works: W.Works, rows: Rows, quests: Iterable[int]) -> set[int]:
    """What these quests still give."""
    return {i for q in quests for s in works.quests[q].steps
            if rows.steps.get(s.key) != FINISHED and _todo(s, rows)
            for t in (s, *s.goals) if rows.steps.get(t.key) != FINISHED
            for r in t.results for i, _n in r.items if i != COPPER}
