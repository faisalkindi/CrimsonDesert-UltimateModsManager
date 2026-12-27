"""Where the cards of a family tree of quests go, and the lines between them.

Qt-free and pure: :func:`arrange` takes keys and links, and gives back places.
A quest can come after several others, so this isn't a tree but a graph
without circles, drawn in rows (Sugiyama's way):

1. links that a longer way round already shows are left out,
2. every quest goes in the row below the last quest it needs,
3. each row is ordered so that few lines cross,
4. each card moves as close to its neighbours as the order allows.

Groups without a line between them stand next to each other, and quests
without any line come last, in a plain grid.
"""
from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from itertools import pairwise

from cdumm.engine.quest_tables import PLACE, Link

__all__ = ["Places", "Wire", "arrange", "drawn"]

#: a bend of a line that passes a row: ``(before, row)``
_Bend = tuple[int, int]
_Node = int | _Bend


@dataclass(frozen=True, slots=True)
class Wire:
    link: Link
    #: from the earlier quest's middle to the later one's, a point a row
    points: tuple[tuple[float, float], ...]


@dataclass
class Places:
    #: quest -> the middle of its card
    at: dict[int, tuple[float, float]] = field(default_factory=dict)
    wires: list[Wire] = field(default_factory=list)
    width: float = 0
    height: float = 0
    #: where the quests without a line begin, or None
    loose: float | None = None


def drawn(links: Iterable[Link]) -> list[Link]:
    """The links worth a line. One that starts a whole quest only goes when
    a longer way round ends in such a link too: otherwise the picture would
    say less than is true."""
    links = [k for k in links if not (k.how == PLACE and k.part)]
    out: dict[int, list[Link]] = defaultdict(list)
    into: dict[int, list[Link]] = defaultdict(list)
    for k in links:
        out[k.before].append(k)
        into[k.after].append(k)
    below: dict[int, set[int]] = {}

    def under(key: int) -> set[int]:
        if key not in below:
            below[key] = set()          # stops a circle, which there isn't
            below[key] = {x for k in out[key]
                          for x in (k.after, *under(k.after))}
        return below[key]
    return [k for k in links if not any(
        other.before != k.before and other.before in under(k.before)
        and (other.whole or not k.whole) for other in into[k.after])]


def _rows(keys: Sequence[int], links: Sequence[Link]) -> dict[int, int]:
    """Each quest below all it needs; a first one just above what follows."""
    into, out = defaultdict(list), defaultdict(list)
    for k in links:
        into[k.after].append(k.before)
        out[k.before].append(k.after)
    row: dict[int, int] = {}

    def of(key: int) -> int:
        if key not in row:
            row[key] = 0
            row[key] = max((of(a) + 1 for a in into[key]), default=0)
        return row[key]
    for key in keys:
        of(key)
    for key in keys:
        if not into[key] and out[key]:
            row[key] = max(0, min(row[c] for c in out[key]) - 1)
    return row


def _closest(want: Sequence[float], weight: Sequence[float],
             gaps: Sequence[float]) -> list[float]:
    """The places nearest to the wanted ones that keep the order and the
    gaps."""
    offsets = [0.0]
    for g in gaps:
        offsets.append(offsets[-1] + g)
    blocks: list[list[float]] = []
    for w, t, o in zip(want, weight, offsets):
        blocks.append([(w - o) * t, t, 1])
        while len(blocks) > 1 and blocks[-2][0] / blocks[-2][1] \
                > blocks[-1][0] / blocks[-1][1]:
            last = blocks.pop()
            blocks[-1] = [a + b for a, b in zip(blocks[-1], last)]
    flat = [s / t for s, t, n in blocks for _ in range(int(n))]
    return [x + o for x, o in zip(flat, offsets)]


class _Drawing:
    """One group of quests that hang together."""

    def __init__(self, keys: Sequence[int], links: Sequence[Link],
                 card: float, bend: float):
        self.card, self.bend, self.links = card, bend, links
        self.row = _rows(keys, links)
        self.rows: list[list[_Node]] = [
            [] for _ in range(max(self.row.values()) + 1)]
        for key in keys:
            self.rows[self.row[key]].append(key)
        self.up: dict[_Node, list[_Node]] = defaultdict(list)
        self.down: dict[_Node, list[_Node]] = defaultdict(list)
        after = defaultdict(list)
        for k in links:
            after[k.before].append(k.after)
        for a in keys:                  # long lines of one quest share a stem
            stem: _Node = a
            last = max((self.row[c] for c in after[a]), default=0)
            for r in range(self.row[a] + 1, last + 1):
                here = [c for c in after[a] if self.row[c] == r]
                if r < last:
                    here.append((a, r))
                    self.rows[r].append((a, r))
                for c in here:
                    self.up[c].append(stem)
                    self.down[stem].append(c)
                stem = (a, r)
        self._order()
        self.x: dict[_Node, float] = {}
        self._spread()
        self._straighten()
        low = min(self.x[n] - self._wide(n) / 2 for n in self.x)
        self.x = {n: x - low for n, x in self.x.items()}
        self.width = max(x + self._wide(n) / 2 for n, x in self.x.items())

    def _wide(self, n: _Node) -> float:
        return self.bend if isinstance(n, tuple) else self.card

    def _crossings(self) -> int:
        n = 0
        for above, row in pairwise(self.rows):
            at = {x: i for i, x in enumerate(above)}
            ends = sorted((at[u], i) for i, x in enumerate(row)
                          for u in self.up[x])
            n += sum(ends[k][1] > e[1] and ends[k][0] < e[0]
                     for i, e in enumerate(ends) for k in range(i))
        return n

    def _order(self) -> None:
        best = self._crossings(), [r[:] for r in self.rows]
        for turn in range(16):
            if not best[0]:
                break
            step = 1 if turn % 2 == 0 else -1
            near = self.up if step == 1 else self.down
            count = len(self.rows)
            for r in range(1, count) if step == 1 \
                    else range(count - 2, -1, -1):
                other = {n: i for i, n in enumerate(self.rows[r - step])}
                row = self.rows[r]
                now = {n: i for i, n in enumerate(row)}

                def score(n: _Node, near=near, other=other,
                          now=now) -> tuple[float, int]:
                    at = [other[x] for x in near[n]]
                    return (sum(at) / len(at) if at else
                            now[n] * len(other) / len(now)), now[n]
                row.sort(key=score)
            got = self._crossings()
            if got < best[0]:
                best = got, [r[:] for r in self.rows]
        self.rows = best[1]
        for _ in range(12 if best[0] else 0):
            if not self._swap():
                break

    def _swap(self) -> bool:
        """Swap neighbours where that saves a crossing."""
        better = False
        for r, row in enumerate(self.rows):
            above = {n: i for i, n in enumerate(self.rows[r - 1])} \
                if r else {}
            under = {n: i for i, n in enumerate(self.rows[r + 1])} \
                if r + 1 < len(self.rows) else {}

            def cost(a: _Node, b: _Node, above=above, under=under) -> int:
                return sum(above[x] > above[y] for x in self.up[a]
                           for y in self.up[b]) \
                    + sum(under[x] > under[y] for x in self.down[a]
                          for y in self.down[b])
            for i in range(len(row) - 1):
                if cost(row[i], row[i + 1]) > cost(row[i + 1], row[i]):
                    row[i], row[i + 1] = row[i + 1], row[i]
                    better = True
        return better

    def _spread(self) -> None:
        for row in self.rows:
            x = 0.0
            for n in row:
                self.x[n] = x + self._wide(n) / 2
                x += self._wide(n)
        for turn in range(40):
            down = turn % 2 == 0
            for row in self.rows if down else self.rows[::-1]:
                want, weight = [], []
                for n in row:
                    both = self.up[n] + self.down[n]
                    near = both if turn >= 30 else (
                        self.up[n] if down else self.down[n]) or both
                    want.append(sum(self.x[k] for k in near) / len(near)
                                if near else self.x[n])
                    weight.append((6 if isinstance(n, tuple) else 1)
                                  * max(.2, len(near)))
                for n, x in zip(row, _closest(want, weight, [
                        (self._wide(a) + self._wide(b)) / 2
                        for a, b in pairwise(row)])):
                    self.x[n] = x

    def _straighten(self) -> None:
        """A run of quests that only follow each other moves as one."""
        head: dict[_Node, _Node] = {}
        left: dict[_Node, _Node] = {}
        right: dict[_Node, _Node] = {}
        for row in self.rows:
            for n in row:
                up = self.up[n]
                head[n] = head[up[0]] if len(up) == 1 \
                    and len(self.down[up[0]]) == 1 else n
            for a, b in pairwise(row):
                right[a], left[b] = b, a
        runs: dict[_Node, list[_Node]] = defaultdict(list)
        for n in self.x:
            runs[head[n]].append(n)
        order = list(runs.items())
        x = self.x
        for turn in range(120):
            for h, run in order if turn % 2 else order[::-1]:
                ends = [x[k] for n in run for k in self.up[n] + self.down[n]
                        if head[k] != h]
                want = sum(ends) / len(ends) if ends else x[run[0]]
                low = max((x[left[n]] + (self._wide(left[n])
                                         + self._wide(n)) / 2
                           for n in run if n in left), default=-1e9)
                high = min((x[right[n]] - (self._wide(right[n])
                                           + self._wide(n)) / 2
                            for n in run if n in right), default=1e9)
                if low <= high + 1e-6:
                    for n in run:
                        x[n] = min(max(want, low), high)

    def way(self, link: Link) -> list[_Node]:
        first, last = self.row[link.before], self.row[link.after]
        return [link.before, *((link.before, r)
                               for r in range(first + 1, last)), link.after]


def _groups(keys: Sequence[int], links: Sequence[Link]
            ) -> list[list[int]]:
    """The quests that hang together, in the order of ``keys``."""
    near = defaultdict(list)
    for k in links:
        near[k.before].append(k.after)
        near[k.after].append(k.before)
    seen: set[int] = set()
    out = []
    for key in keys:
        if key in seen:
            continue
        found = [key]
        seen.add(key)
        for n in found:
            for x in near[n]:
                if x not in seen:
                    seen.add(x)
                    found.append(x)
        rank = set(found)
        out.append([k for k in keys if k in rank])
    return out


def arrange(keys: Iterable[int], links: Iterable[Link], *,
            card: float, row: float, bend: float = 28,
            gap: float = 60, columns: int = 6) -> Places:
    """Places for these quests. ``card`` and ``row`` are how much room a card
    takes with the space around it, ``columns`` how many quests without a
    line go next to each other."""
    keys = list(dict.fromkeys(keys))
    have = set(keys)
    links = drawn(k for k in links if {k.before, k.after} <= have)
    out = Places()
    x = y = tall = 0.0
    room = max(columns * card, 1)
    groups = _groups(keys, links)
    lone = [g[0] for g in groups if len(g) == 1]
    for g in sorted((g for g in groups if len(g) > 1),
                    key=len, reverse=True):
        mine = set(g)
        d = _Drawing(g, [k for k in links if k.before in mine], card, bend)
        if x and x + d.width > room:
            x, y, tall = 0.0, y + tall + gap, 0.0
        room = max(room, d.width)

        def spot(n: _Node, x=x, y=y, d=d) -> tuple[float, float]:
            r = n[1] if isinstance(n, tuple) else d.row[n]
            return x + d.x[n], y + (r + .5) * row
        out.at.update((n, spot(n)) for n in g)
        out.wires += [Wire(k, tuple(map(spot, d.way(k)))) for k in d.links]
        tall = max(tall, len(d.rows) * row)
        x += d.width + gap
        out.width = max(out.width, x - gap)
    y += tall
    if lone:
        if y:
            y += gap
        out.loose = y
        for i, key in enumerate(lone):
            out.at[key] = ((i % columns + .5) * card,
                           y + (i // columns + .5) * row)
        y += -(-len(lone) // columns) * row
        out.width = max(out.width, min(len(lone), columns) * card)
    out.height = y
    return out
