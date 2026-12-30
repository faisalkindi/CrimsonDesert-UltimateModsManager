"""What of one mod's change to a field a later mod took away.

``format3_207`` writes every mod's changes to a table in turn, the mod
applied last winning. ``compare`` is given one top-level field of a record
as it was before a mod's changes, after them, and as the mods after it left
it, and lists what the mod changed there and which of that is gone.

It judges what the field holds in the end, not the changes on the way: a
mod that gives a list whole and then puts another mod's element back took
nothing away.

Which element of a list is which is told by the nodes of the table being
built (``tokens``): one a mod changes by its path stays the same element,
even when it is about another item afterwards. Only the elements of a list
given whole are told by what they hold.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import combinations, pairwise
from typing import Any

from cdumm.engine import record_blob_207 as B
from cdumm.engine import table_codec_206 as C

#: What an element is: its place in the game's bytes, or the node a mod
#: put in (kept, so that no other gets its ``id``)
Token = Any


def _elements(node: C.Node) -> Iterator[C.Node]:
    """The elements of all lists in ``node``, always in the same order."""
    todo = [node]
    while todo:
        n = todo.pop()
        if n.children:
            if n.kind == C.LIST:
                yield from n.children
            todo.extend(n.children)


def tokens(node: C.Node, game: bytes) -> list[Token]:
    """What each element of the lists in ``node`` is. ``game``: the bytes
    the record was opened from."""
    return [token(e, game) for e in _elements(node)]


def token(elem: C.Node, game: bytes) -> Token:
    return elem.start if elem.buf is game else elem


@dataclass(frozen=True)
class State:
    """A field at one time, and what the elements of its lists are (by the
    ``id`` of their nodes)."""
    node: C.Node
    what: dict[int, Token]

    @classmethod
    def of(cls, node: C.Node, what: list[Token]) -> State:
        return cls(node, {id(e): t for e, t in zip(
            _elements(node), what, strict=True)})


@dataclass
class Rules:
    """How the parts of a field are told apart."""
    #: for a list: what an element is about (``record_blob_207.align``)
    key_of: Callable[[C.Node], B.KeyOf]
    #: descriptor -> the parts (from, to) of such a value mods give alone
    parts: dict[str, set[tuple[int, int]]] = field(default_factory=dict)
    #: for the field's own list, where CDUMM works out some of an element's
    #: values itself: what tells an element, and the names of those values
    ident: Callable[[C.Node], Any] | None = None
    own: frozenset[str] = frozenset()
    #: whether a part (its bytes, from, to) of the value at a place of the
    #: field in the end came to be the other one because a later mod added
    #: to the number or scaled it
    built: Callable[[tuple, bytes, bytes, int, int], bool] = \
        lambda _at, _now, _end, _a, _b: False
    #: whether a value is a whole condition, and whether a condition (its
    #: bytes) holds the mod's change beside another mod's
    condition: Callable[[C.Node], bool] = lambda _node: False
    merged: Callable[[bytes], bool] = lambda _raw: False


@dataclass(frozen=True)
class Change:
    """One thing a mod changed in a field, and whether it is gone."""
    #: where it is in the field as the mod left it: the steps down, a
    #: ``Token`` for an element of a list
    at: tuple
    lost: bool


def gone(change: Change, then: list[Change]) -> bool:
    """Whether ``change`` was gone at another time, for which ``compare``
    gave ``then``."""
    at, inside = change.at, []
    for c in then:
        if at[:len(c.at)] == c.at:
            return c.lost
        if c.at[:len(at)] == at:
            inside.append(c.lost)
    return bool(inside) and all(inside)


@dataclass
class _Lists:
    """One list before the mod, after it and in the end."""
    was: list[C.Node]
    now: list[C.Node]
    end: list[C.Node]
    #: place after the mod -> place before it
    from_was: dict[int, int] = field(default_factory=dict)
    #: place after the mod -> place in the end
    to_end: dict[int, int] = field(default_factory=dict)


def compare(was: State, now: State, end: State, game: State, rules: Rules
            ) -> list[Change]:
    """What the change from ``was`` to ``now`` changed, and which of it
    ``end`` lacks. ``game``: the field as the game has it."""
    run = _Compare(was.what, now.what, end.what, rules)
    run.node(was.node, now.node, end.node, game.node, (), (), True)
    return run.changes


class _Compare:
    def __init__(self, was: dict[int, Token], now: dict[int, Token],
                 end: dict[int, Token], rules: Rules):
        self.was, self.now, self.end, self.rules = was, now, end, rules
        self.changes: list[Change] = []
        self.in_condition = False

    def add(self, at: tuple, lost: bool) -> None:
        self.changes.append(Change(at, lost))

    def node(self, was: C.Node | None, now: C.Node, end: C.Node,
             game: C.Node | None, at: tuple, to: tuple, top: bool = False
             ) -> None:
        """``at``: where ``now`` is in the field, ``to``: where ``end``
        is."""
        raw = now.encode()
        if was is not None and was.encode() == raw:
            return
        if (its := end.encode()) == raw:
            self.add(at, False)
            return
        if not self.in_condition and self.rules.condition(now):
            if self.rules.merged(its):
                self.add(at, False)
                return
            self.in_condition = True
            self.node(was, now, end, game, at, to)
            self.in_condition = False
            return
        if now.kind != end.kind:
            self.add(at, True)
            return
        if now.kind == C.LIST:
            self.list(was if was is not None and was.kind == C.LIST else None,
                      now, end, game if game is not None
                      and game.kind == C.LIST else None, at, to, top)
            return
        if now.children is None:
            self.leaf(was, now, end, at, to)
            return
        kids, others = now.children, end.children or []
        if len(kids) != len(others) or now.kind == C.VARIANT and (
                kids[0].encode() != others[0].encode()):
            # a part that was filled or emptied, or made another kind
            self.add(at, True)
            return
        old = was.children if was is not None and was.kind == now.kind \
            and len(was.children or ()) == len(kids) and not (
                now.kind == C.VARIANT
                and was.children[0].encode() != kids[0].encode()) else None
        has = game.children if game is not None and game.kind == now.kind \
            and len(game.children or ()) == len(kids) else None
        for i, (a, b) in enumerate(zip(kids, others, strict=True)):
            if top and now.names and now.names[i] in self.rules.own:
                continue
            self.node(old[i] if old else None, a, b, has[i] if has else None,
                      (*at, i), (*to, i))

    def leaf(self, was: C.Node | None, now: C.Node, end: C.Node, at: tuple,
             to: tuple) -> None:
        """A value: each part mods give alone, and what is between them."""
        a, z = now.encode(), end.encode()
        parts = self.rules.parts.get(now.desc)
        if not parts or len(a) != len(z):
            self.add(at, not self.rules.built(to, a, z, 0, len(a)))
            return
        w = was.encode() if was is not None else None
        cuts = sorted({0, len(a), *(min(x, len(a)) for p in parts
                                    for x in p)})
        for x, y in pairwise(cuts):
            if w is None or len(w) != len(a) or w[x:y] != a[x:y]:
                self.add((*at, "part", x), a[x:y] != z[x:y]
                         and not self.rules.built(to, a, z, x, y))

    def pair(self, old: list[C.Node], new: list[C.Node],
             olds: dict[int, Token], news: dict[int, Token], lst: C.Node,
             top: bool) -> dict[int, int]:
        """Which of ``old`` each of ``new`` is (new place -> old place)."""
        by: dict[Token, list[int]] = {}
        for i, e in enumerate(old):
            by.setdefault(olds[id(e)], []).append(i)
        out = {j: got.pop(0) for j, e in enumerate(new)
               if (got := by.get(news[id(e)]))}
        used = set(out.values())
        left = [i for i in range(len(old)) if i not in used]
        more = [j for j in range(len(new)) if j not in out]
        if not left or not more:
            return out
        if top and self.rules.ident is not None:
            whose: dict[Any, list[int]] = {}
            for i in left:
                whose.setdefault(self.rules.ident(old[i]), []).append(i)
            out.update((j, got.pop(0)) for j in more
                       if (got := whose.get(self.rules.ident(new[j]))))
            return out
        key_of = self.rules.key_of(lst)
        found = B.align([old[i] for i in left], [new[j] for j in more],
                        key_of)
        out.update((more[j], left[i]) for j, i in found.items())
        if len(old) == len(new):
            # nothing else tells what became of these
            used = set(out.values())
            out.update((i, i) for i in range(len(new))
                       if i not in out and i not in used
                       and not _others(old[i], new[i], key_of))
        return out

    def list(self, was: C.Node | None, now: C.Node, end: C.Node,
             game: C.Node | None, at: tuple, to: tuple, top: bool) -> None:
        ls = _Lists(list(was.children) if was is not None else [],
                    list(now.children), list(end.children))
        ls.from_was = self.pair(ls.was, ls.now, self.was, self.now, now, top)
        ls.to_end = {i: j for j, i in self.pair(
            ls.now, ls.end, self.now, self.end, now, top).items()}
        has: dict[int, int] | None = None
        seen: Counter[Token] = Counter()
        for j, e in enumerate(ls.now):
            what = self.now[id(e)]
            seen[what] += 1
            here = (*at, what) if seen[what] == 1 else (*at, what, seen[what])
            i, k = ls.from_was.get(j), ls.to_end.get(j)
            before = ls.was[i] if i is not None else None
            if before is not None and before.encode() == e.encode():
                continue
            if k is None:
                self.add(here, True)
                continue
            if has is None and game is not None and ls.was:
                has = B.align(game.children, ls.was, self.rules.key_of(now))
            self.node(before, e, ls.end[k],
                      game.children[has[i]] if has and i in has else None,
                      here, (*to, self.end[id(ls.end[k])]), top)
        if game is not None:
            self.taken_out(ls, game, now, at, top)
        _moved(ls, self, at)

    def taken_out(self, ls: _Lists, game: C.Node, lst: C.Node, at: tuple,
                  top: bool) -> None:
        """The game's elements the mod took out, with a lower mod's changes
        to them or without: lost when they are back, with the same values
        or with others. (Where nothing says what an element is, but only
        what it names, its bytes tell it: others may name the same.)"""
        stay = set(ls.from_was.values())
        left = [i for i in range(len(ls.was)) if i not in stay]
        if not left:
            return
        key_of = self.rules.key_of(lst)
        tells: list[Callable[[C.Node], Any]] = [C.Node.encode]
        if top and self.rules.ident is not None:
            tells = [self.rules.ident]
        elif isinstance(key_of, B.Sure):
            tells.append(lambda e: tuple(key_of(e)))
        for tell in tells:
            theirs = {tell(e) for e in game.children} - {()}
            back = Counter(map(tell, ls.end))
            back.subtract(map(tell, ls.now))
            rest = []
            for i in left:
                what = tell(ls.was[i])
                if what in theirs and back[what] > 0:
                    back[what] -= 1
                    self.add((*at, "out", i), True)
                else:
                    rest.append(i)
            left = rest


def _others(a: C.Node, b: C.Node, key_of: B.KeyOf) -> bool:
    """Whether two elements say they are about different things."""
    x, y = tuple(key_of(a)), tuple(key_of(b))
    return bool(x and y) and x != y


#: The most elements of a list compared each with each
_PAIRS = 300


def _moved(ls: _Lists, out: _Compare, at: tuple) -> None:
    """The order the mod gave the elements that were there: lost when some
    it put before others are behind them again, as they were."""
    here = [(i, ls.to_end[j]) for j, i in sorted(ls.from_was.items())
            if j in ls.to_end]
    if all(a[0] < b[0] for a, b in pairwise(here)):
        return
    out.add((*at, "order"), any(a[0] > b[0] and a[1] > b[1] for a, b in (
        combinations(here, 2) if len(here) <= _PAIRS else pairwise(here))))


def within(change: Change, then: list[Change]) -> list[Change]:
    """``change``, or what it is made of at the time of ``then``."""
    n = len(change.at)
    return [c for c in then if c.at[:n] == change.at] or [change]


def told(change: Change, place: tuple, a: int, b: int) -> bool:
    """Whether a note about bytes ``a..b`` of the value at ``place``, or
    about something ``change`` is in, tells of ``change``."""
    at, n = change.at, len(place)
    if at[:n] != place:
        return False
    return at[n:n + 1] != ("part",) or a <= at[n + 1] < b


def note(winner: str, loser: str, name: str, records: Iterable[str],
         table: str = "", *, added: bool = False) -> str:
    """The message for the records in which ``winner`` took away what
    ``loser`` changed in the field ``name``. ``table``: a DLC's copy.
    ``added``: ``loser`` adds the record, so the changes to it come after,
    whatever the priority."""
    got = list(records)
    more = f" and {len(got) - 3} more" if len(got) > 3 else ""
    why = f"'{loser}' adds, and '{winner}' changes, the record" if added \
        else f"'{winner}' has the higher priority"
    return (f"'{winner}' and '{loser}' both change {name} of {len(got)} "
            f"record(s){table} ({', '.join(got[:3])}{more}). {why}, so at "
            f"least part of what '{loser}' changes there is lost")
