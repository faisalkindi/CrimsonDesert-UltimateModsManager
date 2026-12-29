"""Where a raw byte region of a skill goes in the game's record.

A mod made with a hex tool gives a run of a record's bytes (``old``) and
what it makes of it (``new``), and no place. Most such mods were made on an
older version of the game, so the region isn't in the record as it stands.
What a skill does per level is a list of buffs, though, and the levels'
buffs look alike: the bytes around a change can be on another level than the
one it was made for, because the game moved the numbers, or because two
levels held the same buff and one doesn't any more. Bytes alone therefore
never place a change here. A change counts as placed only when

* the whole region is in the record, once; or
* the region shows which buff of which level it is in (``_Region``: the
  head of the list, or all buffs up to the list's end; and the buff has
  that name there), and that buff
  of the record holds the bytes around the change; or
* it is in a cost the region and the record hold equally often, or
* it is outside those lists, with bytes around it that both hold once.

Anything else is refused (``Placed.unsure``, or not there at all).
"""
from __future__ import annotations

import struct
from collections.abc import Iterator
from dataclasses import dataclass, field

from cdumm.engine import table_codec_206 as C

__all__ = ["Placed", "Record", "place"]

#: how much of an element must be in the region before a change when the
#: region starts inside the element
PART_MIN = 40
#: more levels, or buffs on one, than any skill has
COUNT_MAX = 64
#: a shorter text may be a part of any number
TEXT_MIN = 2
#: how many bytes other than 0 must be around a change outside the lists
OTHER_MIN = 4


@dataclass(frozen=True)
class Placed:
    """Where a change is in the record (``at``), or why it isn't placed."""

    at: int | None = None
    #: the bytes are there, but not certainly those the mod means
    unsure: bool = False
    #: the cost is there with another number: (the mod's, the record's)
    stale: tuple[int, int] | None = None


@dataclass(frozen=True)
class _Form:
    """An element's bytes as a region may hold them."""

    data: bytes
    free: frozenset[int] = frozenset()      # bytes that may differ
    #: (where the older form of a value ends in ``data``, how many bytes
    #: longer it is there)
    longer: tuple[int, int] = (0, 0)


@dataclass(frozen=True)
class _Elem:
    """A buff of a level."""

    start: int                              # in the record
    end: int
    level: int
    no: int                                 # its place in the level
    label: bytes
    forms: tuple[_Form, ...]


@dataclass
class Record:
    """A record's bytes, with its buffs and its costs."""

    full: bytes
    elems: list[_Elem] = field(default_factory=list)
    #: (start, bytes, where the number is in them)
    costs: list[tuple[int, bytes, tuple[int, int]]] = field(
        default_factory=list)
    #: how many buffs each level has
    sizes: list[int] = field(default_factory=list)
    #: where a buff's text is in its bytes
    text_at: int = 0
    #: the list of levels, and every list a change is looked for in
    span: tuple[int, int] = (0, 0)
    lists: list[tuple[int, int]] = field(default_factory=list)

    @classmethod
    def of(cls, spec: dict, full: bytes, tops: list[C.Node],
           spans: list[tuple[int, int, C.Node]], names: list[str]) -> Record:
        """The record with the top-level fields ``tops`` and the values
        ``spans`` (start, end, node)."""
        at = {id(n): (a, b) for a, b, n in spans}
        rec = cls(full)
        starts, pos = [], 0
        for t in tops:
            starts.append(pos)
            pos += len(t.encode())
        for place, how in (spec.get("parts") or {}).items():
            top, *steps = place.replace("[]", ".[]").split(".")
            idx = names.index(top)
            whole = (starts[idx], starts[idx] + len(tops[idx].encode()))
            rec.lists.append(whole)
            groups: list[list[C.Node]] = [[tops[idx]]]
            for k, step in enumerate(steps):
                if step != "[]":
                    groups = [[n.child(step) for n in g] for g in groups]
                elif k == len(steps) - 1:
                    groups = [list(n.children) for g in groups for n in g]
                else:
                    groups = [[c] for g in groups for n in g
                              for c in n.children]
            if how.get("number"):
                a, w = how["number"]
                rec.costs += [(_first(at, n), n.encode(), (a, a + w))
                              for g in groups for n in g]
                continue
            rec.span = whole
            rec.sizes = [len(g) for g in groups]
            for level, g in enumerate(groups):
                for no, n in enumerate(g):
                    start, data = _first(at, n), n.encode()
                    text = at[id(_at(n, how["text"]))][0] - start
                    rec.text_at = text
                    rec.elems.append(_Elem(
                        start, start + len(data), level, no,
                        _text(data, 0, text) or b"",
                        tuple(_forms(n, how, start, data, at))))
        return rec


def _at(n: C.Node, path: str) -> C.Node:
    for step in path.split("."):
        n = n.child(step)
    return n


def _first(at: dict, n: C.Node) -> int:
    while n.children:
        n = n.children[0]
    return at[id(n)][0]


def _forms(n: C.Node, how: dict, start: int, data: bytes, at: dict
           ) -> Iterator[_Form]:
    a, b = at[id(_at(n, how["free"]))]
    free = frozenset(range(a - start, b - start))
    yield _Form(data, free)
    path, now, was = how["was"]
    x, now_b, was_b = _at(n, path), bytes.fromhex(now), bytes.fromhex(was)
    if x.encode() == now_b:
        c = _first(at, x) - start
        yield _Form(data[:c] + was_b + data[c + len(now_b):], free,
                    (c + len(was_b), len(was_b) - len(now_b)))


def _text(data: bytes, q: int, text_at: int) -> bytes | None:
    """The text of the buff that starts at ``q``, None when none can."""
    a = q + text_at + 4
    if a > len(data) or data[q]:
        return None
    n = int.from_bytes(data[a - 4:a], "little")
    if not TEXT_MIN <= n < 256 or a + n > len(data):
        return None
    try:
        said = data[a:a + n].decode("utf-8")
    except UnicodeDecodeError:
        return None
    return data[a:a + n] if any(c.isalnum() for c in said) \
        and said.isprintable() else None


def _texts(data: bytes, text_at: int, start: int = 0
           ) -> list[tuple[int, bytes]]:
    """What reads as the start of a buff in ``data``: (start, text). A
    text of the record's own after the list may read as one too."""
    return [(q, got) for q in range(start, len(data) - text_at - 4)
            if (got := _text(data, q, text_at)) is not None]


def _u32(data: bytes, at: int) -> int:
    return struct.unpack_from("<I", data, at)[0] if at >= 0 else -1


def _found(data: bytes, what: bytes) -> list[int]:
    out, p = [], data.find(what)
    while p >= 0:
        out.append(p)
        p = data.find(what, p + 1)
    return out


def _ends_as(a: bytes, e: _Elem) -> bool:
    """Whether ``a`` ends as the buff ``e`` does, but for some numbers.
    (Compared up to the value that is longer in older versions.)"""
    b, (stop, more) = e.forms[0].data, e.forms[-1].longer
    n = min(len(a), len(b) - (stop - more))
    pairs = [(x, y) for x, y in zip(a[len(a) - n:], b[len(b) - n:],
                                    strict=True) if x or y]
    same = sum(x == y for x, y in pairs)
    return same >= OTHER_MIN and 2 * same >= len(pairs)


class _Region:
    """A region against a record: which of the record's buffs each of its
    buffs is."""

    def __init__(self, rec: Record, old: bytes):
        self.rec, self.old = rec, old
        self.texts = _texts(old, rec.text_at) if rec.elems else []
        #: the start of a buff in the region (None: the one it starts in)
        #: -> the record's buff; None when the region doesn't show it
        #: (or when the record's buff there has another name)
        self.buffs = self._pair()

    def _pair(self) -> dict[int | None, _Elem | None] | None:
        rec = self.rec
        if not rec.elems:
            return {}
        if not all(e.label for e in rec.elems):
            return None         # (what can't be seen in the region)
        head = self._by_head()
        rest = self._by_end(1)
        if head and rest and any(
                q is not None and e is not None and head.get(q) is not e
                for q, e in rest.items()):
            # (the end of a buff may read as a list's head. One way showing
            # less than the other is no contradiction: the DLC's copy may
            # have a buff more at the end.)
            return None
        if head is not None or rest is not None:
            return head or rest or None
        # Without the list's head, buffs of the levels below the first
        # could be read as those of the first.
        return None if len(rec.sizes) > 1 else \
            self._by_end(0) or self._by_text()

    def _by_head(self) -> dict | None:
        """The region starts with the list: how many levels, how many
        buffs on the first, its buffs, how many on the second, and so on.
        None without such a head, empty when it isn't this record's."""
        old, qs, sizes = self.old, self.texts, self.rec.sizes
        # (where the list starts: some skills have levels without a buff)
        at = qs[0][0] - 8 - 4 * self.rec.elems[0].level if qs else -1
        if at < 0:
            return None
        levels, first = _u32(old, at), _u32(old, qs[0][0] - 4)
        before = self.rec.full[:self.rec.span[0]]
        if not (0 < levels <= COUNT_MAX and 0 < first <= COUNT_MAX) \
                or not before.endswith(old[:at]) and (at < PART_MIN or any(
                    _ends_as(old[:at + 4], e) for e in self.rec.elems)):
            return None         # (or it is the end of a buff)
        if levels != len(sizes):
            return {}
        got: dict[int, list[tuple[int, bytes]]] = {}
        i = bare = 0
        for level, size in enumerate(sizes):
            if i == len(qs):
                break           # (the region ends in the list)
            if not size:
                bare += 1
                continue
            q = qs[i][0] - 4
            n = _u32(old, q)
            if not 0 < n <= COUNT_MAX or any(old[q - 4 * bare:q]) \
                    or i and not self._ends_at(i - 1, q - 4 * bare, bare):
                return {}
            got[level] = qs[i:i + n]
            i, bare = i + n, 0
        if 0 in sizes and not self._names(qs[i:], qs[:i]):
            return {}           # (a level may have had buffs then)
        out: dict[int | None, _Elem] = {}
        for level, mine in got.items():
            game = [e for e in self.rec.elems if e.level == level]
            if _u32(old, mine[0][0] - 4) == len(game) \
                    and _in_line(mine, game):
                # (one that reads as another of the level was moved since)
                out |= {q: e for (q, _t), e in zip(mine, game, strict=False)
                        if not self._other(q, e, game)}
            else:
                # the game has more or fewer buffs there now, or others
                out |= _same_text(mine, game)
        return out

    def _ends_at(self, i: int, end: int, bare: int) -> bool:
        """Whether the region's buff ``i`` can end at ``end``, where the
        game's next level starts. An older version may have had a level
        without a buff there, which is only a count of 0 more: four bytes
        a buff may end with too, so its own length has to say."""
        q, text = self.texts[i]
        sizes = {len(f.data) for e in self.rec.elems if e.label == text
                 for f in e.forms}
        n = end - q
        if n in sizes:
            return n - 4 not in sizes
        return not bare and any(self.old[end - 4:end])

    def _by_end(self, cut: int) -> dict | None:
        """The region holds all buffs of the list, the first one (``cut``)
        only from somewhere inside it."""
        old, qs, elems = self.old, self.texts, self.rec.elems
        sizes = self.rec.sizes
        n = len(elems) - cut
        if len(qs) < n or not self._names(qs[n:], qs[:n]):
            return None
        pairs = dict(zip([q for q, _t in qs[:n]], elems[cut:], strict=True))
        if any(e.no == 0 and len(sizes) > 1 and q
               and _u32(old, q - 4) != sizes[e.level]
               for q, e in pairs.items()):
            return None
        if len(sizes) == 1 and not _in_line(qs[:n], elems[cut:]):
            # (the one it starts in may be any)
            return ({None: None} if cut else {}) | _same_text(qs[:n], elems)
        if pairs and cut:
            q, e = next(iter(pairs.items()))
            if q == 0 or not _ends_as(
                    old[:max(0, q - 4 * (e.level - elems[0].level))],
                    elems[0]):
                return None
        # So far only the number of buffs fits. It also does when the older
        # version had one more and the region starts in a later one.
        if self._later(cut, n):
            return None
        out: dict[int | None, _Elem | None] = {None: elems[0]} if cut else {}
        for level in range(len(sizes)):
            mine = [(q, t) for q, t in qs[:n] if pairs[q].level == level]
            game = [e for e in elems if e.level == level]
            if _in_line(mine, game[len(game) - len(mine):]):
                out |= {q: pairs[q] for q, _t in mine}
                continue
            if None in out and level == elems[0].level:
                out[None] = None        # (nor is it known which that is)
            out |= _same_text(mine, game)
        return out

    def _reads(self, q: int, e: _Elem, part: bool = False) -> bool:
        """Whether the region has the buff ``e`` at ``q`` (``part``: or as
        much of it as the region goes on for)."""
        return any((part or q + len(f.data) <= len(self.old)) and all(
            x == y or k in f.free for k, (x, y) in enumerate(
                zip(f.data, self.old[q:], strict=False)))
            for f in e.forms)

    def _other(self, q: int, e: _Elem, game: list[_Elem]) -> bool:
        """Whether the buff at ``q`` reads as another of ``game`` with the
        name of ``e``, and not as ``e``."""
        return not self._reads(q, e) and any(
            x.label == e.label and self._reads(q, x) for x in game)

    def _later(self, cut: int, n: int) -> bool:
        """Whether the ``n`` buffs may be later ones of the record than
        their number says: one reads as another buff than its own, or all
        read as well as the buffs further on do."""
        qs, elems = self.texts[:n], self.rec.elems
        if any(e.label == t and self._other(q, e, elems)
               for (q, t), e in zip(qs, elems[cut:], strict=True)):
            return True
        for by in range(1, n):
            before, *there = elems[cut + by - 1:]
            head = self.old[:max(0, qs[0][0] - 4 * (
                there[0].level - before.level))]
            if all(self._reads(q, e, part=True) for (q, _t), e in zip(
                    qs, there, strict=False)) and any(
                    len(head) <= len(f.data) and all(
                        f.data[-k] == head[-k] or len(f.data) - k in f.free
                        for k in range(1, len(head) + 1))
                    for f in before.forms):
                return True
        return False

    def _names(self, after: list[tuple[int, bytes]],
               buffs: list[tuple[int, bytes]]) -> bool:
        """Whether ``after`` are the record's own texts that follow the
        list, and not more buffs."""
        full, n = self.rec.full, self.rec.text_at

        def around(data: bytes, q: int, t: bytes) -> bytes:
            return data[q:q + n + len(t) + 12]
        game = [around(full, q, t) for q, t in _texts(
            full, n, self.rec.span[1])]
        mine = [around(self.old, q, t) for q, t in after]
        return mine == game[:len(mine)] and not any(
            around(self.old, q, t) in mine for q, t in buffs)

    def _by_text(self) -> dict | None:
        """The region holds some buffs of a skill with one level, and
        nothing in it reads as the count of another one."""
        if any(0 < _u32(self.old, q - 4) <= COUNT_MAX
               for q, _t in self.texts[1:]):
            return None
        return _same_text(self.texts, self.rec.elems) or None

    def buff_at(self, i: int) -> tuple[int | None, int, _Elem | None]:
        """The buff the region has at ``i``: its start (None: before the
        region), the start of the next one, and which of the record's it
        is."""
        q, end = None, len(self.old)
        for p, _t in self.texts:
            if p > i:
                end = p
                break
            q = p
        return q, end, (self.buffs or {}).get(q)

    def lists_over(self, i: int) -> bool:
        """Whether ``i`` is after the last buff the region has: none starts
        after it, and it is past the end of the one before it, as long as
        that one can be."""
        rec, old = self.rec, self.old
        own = {t for _q, t in _texts(rec.full, rec.text_at, rec.span[1])} \
            if self.texts else set()
        own -= {e.label for e in rec.elems}
        buffs = [(q, t) for q, t in self.texts if t not in own]
        if not buffs:
            return True
        q, t = buffs[-1]
        forms = [f for e in rec.elems if e.label == t for f in e.forms]
        fits = [f for f in forms if q + len(f.data) <= len(old) and all(
            old[q + k] == x or k in f.free for k, x in enumerate(f.data))]
        return bool(forms) and i >= q + max(
            len(f.data) for f in fits or forms)


def _in_line(mine: list[tuple[int, bytes]], game: list[_Elem]) -> bool:
    """Whether the buffs ``mine`` have the texts of ``game``, one after the
    other. If not, the game moved or replaced some since."""
    return all(t == e.label for (_q, t), e in zip(mine, game, strict=False))


def _same_text(mine: list[tuple[int, bytes]], game: list[_Elem]
               ) -> dict[int | None, _Elem]:
    """The buffs with a text that only one of ``mine`` and one of
    ``game`` have."""
    ours = [t for _q, t in mine]
    theirs = [e.label for e in game]
    return {q: game[theirs.index(t)] for q, t in mine
            if ours.count(t) == 1 and theirs.count(t) == 1}


def _in_buff(reg: _Region, e: _Elem, q: int | None, end: int, i: int,
             j: int, ctx: int) -> int | None:
    """Where the change is in the buff ``e`` of the record, which the
    region has at ``q`` (None: it starts inside it) up to ``end``."""
    old, full = reg.old, reg.rec.full
    # the buff as the record has it, but for what is known to have moved
    for f in e.forms:
        size = len(f.data)
        starts = [q] if q is not None else \
            range(j - size, 0) if i >= PART_MIN else []
        for p in starts:
            if p + size > len(old) or any(
                    old[p + k] != f.data[k] and k not in f.free
                    for k in range(max(0, -p), size)):
                continue
            if j - p > size:
                return None     # (it is after the buff, not in it)
            stop, more = f.longer
            if i - p >= stop:
                return e.start + (i - p) - more
            if j - p <= stop - more:
                return e.start + (i - p)
    # (the region starts inside it, and goes on after it until the change)
    if q is None and any(
            f.data[-k:] == old[:k] for f in e.forms
            for k in range(PART_MIN, min(i, len(f.data)) + 1)):
        return None
    # or the bytes around the change are, and nowhere else in it
    c = ctx
    while True:
        a, b = max(0, i - c), min(len(old), j + c)
        what = old[a:b]
        there = [p + i - a for p in _found(full, what)
                 if e.start <= p + i - a and p + j - a <= e.end]
        here = [p for p in _found(old, what) if (q or 0) <= p + i - a < end]
        if len(there) == len(here) == 1:
            break
        if not there or (a == 0 and b == len(old)):
            return None
        c += 4
    moved = {0, *(f.longer[1] for f in e.forms)}
    if q is not None:
        return there[0] if (i - q) - (there[0] - e.start) in moved else None
    after = next((x for x in reg.rec.elems if x.start >= e.end), None)
    if end < len(old) and after is not None \
            and (end - i) - (after.start - there[0]) not in moved:
        return None
    return there[0]


def _in_cost(rec: Record, old: bytes, i: int, j: int) -> Placed | None:
    """The change in a cost, or None when it isn't in one."""
    for data, (a, b) in dict.fromkeys(
            (d[:n[0]] + bytes(n[1] - n[0]) + d[n[1]:], n)
            for _s, d, n in rec.costs):
        size = len(data)
        mine = [p for p in _found(old, data[:a]) if p + size <= len(old)
                and old[p + b:p + size] == data[b:]]
        own = [p for p in mine if p <= i and j <= p + size]
        if not own:
            continue
        game = [(s, d) for s, d, _n in rec.costs
                if d[:a] + d[b:] == data[:a] + data[b:]]
        if len(own) > 1 or len(mine) != len(game):
            return Placed(unsure=True)
        p = own[0]
        start, now = sorted(game)[mine.index(p)]
        was = old[p:p + size]
        if was == now:
            return Placed(start + i - p)
        if p + a <= i and j <= p + b:
            return Placed(stale=tuple(int.from_bytes(
                x[a:b], "little", signed=True) for x in (was, now)))
        return Placed(unsure=True)
    return None


def _in_lists(rec: Record, a: int, b: int) -> bool:
    return any(s < b and a < e for s, e in rec.lists)


def _in_the_rest(rec: Record, old: bytes, i: int, j: int) -> int | None:
    """Where the change is when the region starts with all the record has
    before the list of levels, or ends with all it has after it."""
    s, e = rec.span
    head, tail = rec.full[:s], rec.full[e:]
    if j <= s and old.startswith(head) \
            and sum(map(bool, head)) >= OTHER_MIN:
        return i
    if i >= len(old) - len(tail) and old.endswith(tail) \
            and sum(map(bool, tail)) >= OTHER_MIN:
        return i + len(rec.full) - len(old)
    return None


def _outside(reg: _Region, i: int, j: int, ctx: int) -> int | None:
    """Where the change is outside the lists: the bytes around it are in
    the region and in the record once, and on the same side of the list of
    levels. Or the region has all the record has before that list, or all
    it has after it, as the record has it."""
    rec, old = reg.rec, reg.old
    at = _in_the_rest(rec, old, i, j)
    if at is not None:
        return None if _in_lists(rec, at, at + j - i) else at
    c = ctx
    while True:
        a, b = max(0, i - c), min(len(old), j + c)
        what = old[a:b]
        there, here = _found(rec.full, what), _found(old, what)
        if len(there) == len(here) == 1:
            break
        if not there or (a == 0 and b == len(old)):
            return None
        c += 4
    at = there[0] + i - a
    # (what is there once may be nearly all 0: on, as far as both go on
    # reading the same)
    more = at - i
    while a > 0 and a + more > 0 and old[a - 1] == rec.full[a + more - 1]:
        a -= 1
    while b < len(old) and b + more < len(rec.full) \
            and old[b] == rec.full[b + more]:
        b += 1
    if _in_lists(rec, at, at + j - i) \
            or sum(map(bool, old[a:i] + old[j:b])) < OTHER_MIN:
        return None
    if at < rec.span[0]:
        return at if reg.buff_at(i)[0] is None \
            and None not in (reg.buffs or {}) else None
    return at if reg.lists_over(i) else None


def place(rec: Record, old: bytes, i: int, j: int, ctx: int,
          reg: list[_Region]) -> Placed:
    """Where the changed run ``old[i:j]`` goes in ``rec``. ``reg`` keeps
    the region's buffs between the runs of one region."""
    whole = _found(rec.full, old)
    if whole:
        return Placed(whole[0] + i) if len(whole) == 1 else \
            Placed(unsure=True)
    got = _in_cost(rec, old, i, j)
    if got is not None:
        return got
    if not reg:
        reg.append(_Region(rec, old))
    q, end, e = reg[0].buff_at(i)
    # (the DLC adds buffs to some skills with one level: a region without
    # the start of any is in the one that reads like it)
    could = [e] if e is not None else rec.elems \
        if len(rec.sizes) == 1 and not reg[0].texts else []
    ats = {_in_buff(reg[0], x, q, end, i, j, ctx) for x in could} - {None}
    at = ats.pop() if len(ats) == 1 else None
    if at is None:
        at = _outside(reg[0], i, j, ctx)
    if at is not None:
        return Placed(at)
    # not placed: is it there at all?
    a, b = max(0, i - ctx), min(len(old), j + ctx)
    return Placed(unsure=old[a:b] in rec.full or any(
        _holds(old, f, i, j) for x in rec.elems for f in x.forms))


def _holds(old: bytes, f: _Form, i: int, j: int) -> bool:
    """Whether the region has the change in a buff that reads ``f``."""
    size = len(f.data)
    for p in range(j - size, min(i, len(old) - size) + 1):
        if p < 0 and i < PART_MIN:
            continue
        if all(old[p + k] == f.data[k] or k in f.free
               for k in range(max(0, -p), size)):
            return True
    return False
