"""Records a Format 3 mod gives as bytes (game 2.06+).

Some exports carry a record, or one large part of it, as the bytes the
game keeps it in instead of by its fields:

* ``{"key": 5416, "field": "_blob_b64", "new": "<base64>"}``: the whole
  record. The bytes are its name (u32 length and text), its key and then
  its fields, as DMM writes them;
* ``tail._b64`` (or a clone's ``{"path": "tail", "new": {"kind": "Raw",
  "_b64": ...}}``) on gimmickinfo: every field after ``_prefabPath``.

Written as they are they would undo every other mod's change to the
record, and hide what the mod does. So they stand for how they differ from
the game's own record, and only that is written (``Edit``): a number, a
text, an optional value that comes or goes, and for a list the elements
the mod adds, takes out, moves or changes. A list is never written whole:
the other elements, and what other mods do to them, stay, and so do the
ones only the DLC's copy of the record has.

The reading is exact or refused: the bytes have to be this record's by
name and key, decode under the layout without one byte left over, and
encode again to themselves. That doesn't tell which game they were taken
from. A record of an older version is refused only when its fields or
values don't fit this game's layout any more; where they still do, what
the game itself changed since looks like the mod's change, and is written.
Nothing in the bytes shows it, so the Apply's note says it may be so.
"""
from __future__ import annotations

import base64
import binascii
import struct
from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Hashable, Iterable, Iterator
from dataclasses import dataclass
from typing import Any

from cdumm.engine import table_codec_206 as C

WHOLE = "_blob_b64"
#: class -> the field its ``tail`` starts after
_TAIL_AFTER = {"GimmickInfo": "_prefabPath"}


class BlobRefused(Exception):
    """The bytes aren't a record of this game, or not this one."""


#: A child's position; into a variant, with the type the game has there.
Step = int | tuple[int, int]
#: What tells the elements of one list apart (``edits``).
KeyOf = Callable[[C.Node], tuple[Hashable, ...]]


@dataclass(frozen=True)
class Sure:
    """A ``KeyOf`` whose key is what an element is, whatever else it
    holds (a drop's item), and not only what it names."""
    key: KeyOf

    def __call__(self, e: C.Node) -> tuple[Hashable, ...]:
        return self.key(e)


@dataclass(frozen=True)
class Put:
    """Elements that go between two of the game's: before its element
    ``before`` (None: at the end) and after its element ``after`` (None:
    at the front). Each is a new one's bytes, or the place an element of
    the game's is moved from. ``over``: for each of them, the element of
    the game's taken out right there that it stands for, or None (there is
    none, or it isn't clear which); empty when none does."""

    before: int | None
    after: int | None
    items: tuple[bytes | int, ...]
    over: tuple[int | None, ...] = ()


@dataclass(frozen=True)
class Edit:
    """One difference: the field's index, the child positions from there
    to the value (an element's is its place in the game's own list), and
    either the value's bytes or, for a list (``data`` None), the elements
    taken out of it and the ones put into it."""

    top: int
    steps: tuple[Step, ...]
    data: bytes | None
    gone: tuple[int, ...] = ()
    put: tuple[Put, ...] = ()

    def to_json(self) -> list:
        steps = [list(s) if isinstance(s, tuple) else s for s in self.steps]
        if self.data is not None:
            return [self.top, steps, self.data.hex()]
        return [self.top, steps, list(self.gone), [
            [p.before, p.after,
             [x.hex() if isinstance(x, bytes) else x for x in p.items],
             list(p.over)] for p in self.put]]

    @classmethod
    def from_json(cls, js: Any) -> Edit:
        top, steps, *what = js
        at = tuple((int(s[0]), int(s[1])) if isinstance(s, (list, tuple))
                   else int(s) for s in steps)
        if len(what) == 1:
            return cls(int(top), at, bytes.fromhex(what[0]))
        gone, put = what
        return cls(int(top), at, None, tuple(int(i) for i in gone), tuple(
            Put(before, after, tuple(
                bytes.fromhex(x) if isinstance(x, str) else int(x)
                for x in items), tuple(over))
            for before, after, items, over in put))


def is_bytes(path: str) -> bool:
    return path in (WHOLE, "tail._b64")


def span_of(cls: str, names: list[str], path: Any, new: Any = None
            ) -> tuple[int, int] | None:
    """The fields ``path`` stands for as bytes, ``(first, end)`` by index,
    or None when it names a field like any other. ``new`` is what a mod
    puts there."""
    if path == WHOLE:
        return 0, len(names)
    after = _TAIL_AFTER.get(cls)
    if after in names and (path == "tail._b64" or path == "tail" and (
            isinstance(new, dict) and isinstance(new.get("_b64"), str))):
        return names.index(after) + 1, len(names)
    return None


def _bytes(new: Any) -> bytes:
    if isinstance(new, dict):
        if new.get("kind", "Raw") != "Raw":
            raise BlobRefused(f"a part of a record given as bytes is of kind "
                              f"'Raw', not {new['kind']!r}")
        new = new.get("_b64")
    if not isinstance(new, str):
        raise BlobRefused(f"a record given as bytes is a base64 text, not "
                          f"{type(new).__name__}")
    try:
        return base64.b64decode(new, validate=True)
    except (binascii.Error, ValueError):
        raise BlobRefused("the record's bytes aren't valid base64") from None


def read(fields: list[tuple[str, str]], span: tuple[int, int], new: Any, *,
         whole: bool, key: int, key_size: int, name: str, game: str
         ) -> list[C.Node]:
    """The fields in ``span`` the mod's bytes hold."""
    data = _bytes(new)
    if whole:
        n = struct.unpack_from("<I", data)[0] if len(data) >= 4 else None
        at = 4 + (n or 0) + key_size
        if n is None or at > len(data):
            raise BlobRefused("the record's bytes don't start with its name "
                              "and key")
        said = data[4:4 + n]
        k = int.from_bytes(data[4 + n:at], "little")
        if said != name.encode("utf-8") or k != key:
            raise BlobRefused(
                f"the bytes are of record {k} "
                f"({said[:80].decode('utf-8', 'replace')!r}), not of the "
                f"record they are given for, {key} ({name!r})")
        data = data[at:]
    try:
        root = C.decode_record(fields[span[0]:span[1]], data)
        same = root.encode(fresh=True) == data
    except C.CodecError:
        same = False
    if not same:
        raise BlobRefused(
            f"the mod carries this record as bytes, and they aren't a record "
            f"of {game}: it was made for another version of the game, and "
            f"written into this one it would break the record. The mod needs "
            f"an update by its author")
    for part, v in new.items() if isinstance(new, dict) else ():
        # an export may show a list of these fields beside the bytes; an
        # empty one is checked, another would say the same thing twice
        if part in ("kind", "_b64"):
            continue
        low = part.lower().replace("_", "")
        i = next((i for i, f in enumerate(fields[span[0]:span[1]])
                  if f[0].lower().replace("_", "") == low), None)
        held = root.children[i] if i is not None else None
        if held is not None and held.kind == C.OPT:
            held = held.children[1] if len(held.children) > 1 else None
        if i is None or v != [] or (held is not None and (
                held.kind != C.LIST or held.children)):
            raise BlobRefused(f"the mod gives {part!r} both as bytes and by "
                              f"its parts, and CDUMM can't tell that they "
                              f"say the same")
    return list(root.children)


def to_text(fields: bytes) -> str:
    """What a mod's ``tail._b64`` of these fields' bytes reads."""
    return base64.b64encode(fields).decode()


def edits(first: int, old: list[C.Node], new: list[C.Node],
          keys: Callable[[int, C.Node], KeyOf] | None = None) -> list[Edit]:
    """What turns the fields ``old`` (the first one is field ``first``)
    into ``new``, as few and as small as they come. ``keys(field, list)``
    gives what tells the elements of that list apart: the values that say
    which thing an element is about, the one that says it best first."""
    return [e for i, (a, b) in enumerate(zip(old, new, strict=True))
            for e in _diff(a, b, first + i, (), keys)]


def _diff(a: C.Node, b: C.Node, top: int, at: tuple[Step, ...], keys: Any
          ) -> Iterator[Edit]:
    now = b.encode()
    if a.encode() == now:
        return
    ca, cb = a.children, b.children
    if a.kind == C.LIST:
        yield from _list_diff(a, b, top, at, keys)
        return
    if ca is None or len(ca) != len(cb) or (
            a.kind in (C.OPT, C.VARIANT)
            and ca[0].encode() != cb[0].encode()):
        # a value, or one whose parts can't be told apart one by one
        yield Edit(top, at, now)
        return
    tag = int(ca[0].value) if a.kind == C.VARIANT else None
    for i, (x, y) in enumerate(zip(ca, cb, strict=True)):
        yield from _diff(x, y, top, (*at, i if tag is None else (i, tag)),
                         keys)


def _list_diff(a: C.Node, b: C.Node, top: int, at: tuple[Step, ...],
               keys: Any) -> Iterator[Edit]:
    old, new = a.children, b.children
    pairs = align(old, new, keys(top, a) if keys else lambda _e: ())
    for j, i in sorted(pairs.items()):
        yield from _diff(old[i], new[j], top, (*at, i), keys)
    stay = _rising(pairs)
    kept = set(pairs.values())
    gone = tuple(i for i in range(len(old)) if i not in kept)
    put: list[Put] = []
    run: list[int] = []
    last: int | None = None

    def close(end: int | None) -> None:
        # As many new ones as were taken out there: each for one of them.
        # Else each for the one it is most like, if it is like one.
        out = [i for i in gone if (last is None or i > last)
               and (end is None or i < end)]
        fresh = [j for j in run if j not in pairs]
        if len(out) == len(fresh):
            of = dict(zip(fresh, out, strict=True))
        else:
            of = {j: i for j, i in _alike(old, new, out, fresh, {}).items()
                  if 2 * _apart(old[i], new[j]) < _size(old[i])}
            if list(of.values()) != sorted(of.values()):
                of = {}
        put.append(Put(end, last, tuple(
            pairs[j] if j in pairs else new[j].encode() for j in run),
            tuple(of.get(j) for j in run) if of else ()))
        run.clear()
    for j in range(len(new)):
        if j not in stay:
            run.append(j)
            continue
        if run:
            close(pairs[j])
        last = pairs[j]
    if run:
        close(None)
    if gone or put:
        yield Edit(top, at, None, gone, tuple(put))


#: The longest two lists (their lengths multiplied) compared for the
#: longest run of elements in common; longer ones pair equal elements in
#: the order they come.
_LCS_CAP = 1_000_000


def align(old: list[C.Node], new: list[C.Node], key_of: KeyOf,
          guess: bool = True) -> dict[int, int]:
    """Which element of ``old`` each one of ``new`` is (new place -> old
    place): the ones with the same bytes, then the ones about the same
    thing (``key_of``), then, where nothing says what an element is about,
    the ones left in the same place between two that stay. Any other is
    a new element, and an old one nothing is paired with is taken out.
    Without ``guess``, the place alone pairs none.

    Several elements may be about the same thing: the levels of a skill,
    or two drops of one item. Which is which is told by where they lie and
    how much they differ, and only when the two agree (``_alike``). A
    wrong pair would give another mod's change to one level to the next;
    an element without one counts as replaced, and then the change that
    goes with it is said. For the same reason no element is paired that
    is more like one nothing else speaks for (``rival``), and in a list
    with the same things in the same places all through, one with the
    bytes of another place isn't told to be that one: a mod may have
    given one level the values of the next."""
    ids: dict[bytes, int] = {}
    a, b = ([ids.setdefault(e.encode(), len(ids)) for e in x]
            for x in (old, new))
    pairs: dict[int, int] = {}
    lo, na, nb = 0, len(a), len(b)
    while lo < min(na, nb) and a[lo] == b[lo]:
        pairs[lo] = lo
        lo += 1
    while na > lo and nb > lo and a[na - 1] == b[nb - 1]:
        na, nb = na - 1, nb - 1
        pairs[nb] = na
    keys: dict[tuple[bool, int], tuple] = {}

    def key(new_one: bool, i: int) -> tuple:
        if (new_one, i) not in keys:
            keys[new_one, i] = tuple(key_of((new if new_one else old)[i]))
        return keys[new_one, i]
    if (na - lo) * (nb - lo) <= _LCS_CAP:
        pairs.update((j + lo, i + lo)
                     for i, j in _common(a[lo:na], b[lo:nb]))

    def rest() -> tuple[list[int], list[int]]:
        used = set(pairs.values())
        return ([i for i in range(lo, na) if i not in used],
                [j for j in range(lo, nb) if j not in pairs])

    def stretches() -> Callable[[int, int], int]:
        """What stays in order cuts both lists into the same stretches:
        the one a place of the old (0) or the new (1) list is in."""
        stay = sorted((pairs[j], j) for j in _rising(pairs))
        marks = [p[0] for p in stay], [p[1] for p in stay]
        return lambda side, i: bisect_left(marks[side], i)

    def gather(places: Iterable[tuple[int, int]], by: Callable[
            [int, int], Any]) -> dict[Any, tuple[list[int], list[int]]]:
        out: dict[Any, tuple[list[int], list[int]]] = {}
        for side, i in places:
            k = by(side, i)
            if k is not None and k != ():
                out.setdefault(k, ([], []))[side].append(i)
        return out

    def both() -> list[tuple[int, int]]:
        left, more = rest()
        return [*((0, i) for i in left), *((1, j) for j in more)]

    def pair(n: int | None) -> None:
        """Pair the places left whose keys are the same, or (``n``) the
        first ``n`` parts of them; what the whole keys left open stays
        so."""
        at = stretches()
        places = both()
        same = gather(places, lambda side, i: key(bool(side), i)[:n])
        lone = gather((x for x in places if not key(bool(x[0]), x[1])[:n] or
                       not same[key(bool(x[0]), x[1])[:n]][1 - x[0]]), at)

        def rival(i: int, j: int) -> bool:
            """Whether one that nothing else has the key of is more like
            ``i`` or ``j`` than they are like each other."""
            js, its = lone.get(at(0, i), ([], []))[1], \
                lone.get(at(1, j), ([], []))[0]
            if isinstance(key_of, Sure) or not (js or its) \
                    or len(js) + len(its) > _ALIKE_CAP // len(places):
                return False
            low = _apart(old[i], new[j])
            return any(_apart(old[i], new[x]) < low for x in js) or any(
                _apart(old[x], new[j]) < low for x in its)
        late = []
        for k, (ii, jj) in same.items():
            if len(ii) == len(jj) == 1 and (at(0, ii[0]) == at(1, jj[0])
                                            or alone(k, n, ii[0], jj[0])) \
                    and (n is None or key(False, ii[0]) != key(True, jj[0])) \
                    and not rival(ii[0], jj[0]):
                pairs[jj[0]] = ii[0]
            elif ii and jj and n is None:
                late.append((set(ii), set(jj)))
        if not late:
            return
        cut = stretches()
        for ii, jj in gather(both(), cut).values():
            facing = dict(zip(jj, ii, strict=True)) \
                if len(ii) == len(jj) else {}
            for all_i, all_j in late:
                pairs.update((j, i) for j, i in _alike(
                    old, new, [i for i in ii if i in all_i],
                    [j for j in jj if j in all_j], facing).items()
                    if not rival(i, j))

    def alone(k: tuple, n: int | None, i: int, j: int) -> bool:
        """Whether no other element of either list has the key ``k``."""
        return not any(key(False, x)[:n] == k for x in range(len(old))
                       if x != i) and not any(
            key(True, x)[:n] == k for x in range(len(new)) if x != j)
    for ii, jj in gather(both(), lambda side, i: (a, b)[side][i]).values():
        pairs.update(zip(jj, ii, strict=False))
    pair(None)
    pair(1)
    if guess:
        for ii, jj in gather(both(), stretches()).values():
            if len(ii) == len(jj) and not any(key(False, i) for i in ii) \
                    and not any(key(True, j) for j in jj):
                pairs.update(_alike(old, new, ii, jj,
                                    dict(zip(jj, ii, strict=True))))
        span = range(lo, na)
        if na == nb and any(pairs.get(i, i) != i for i in span) \
                and sorted(a[lo:na]) != sorted(b[lo:nb]) \
                and all((k := key(False, i)) and k == key(True, i)
                        for i in span) \
                and len({key(False, i) for i in span}) < len(span):
            pairs = {j: i for j, i in pairs.items() if i == j}
    return pairs


#: The most pairs of elements about one thing compared value by value.
_ALIKE_CAP = 10_000


def _alike(old: list[C.Node], new: list[C.Node], ii: list[int],
           jj: list[int], facing: dict[int, int]) -> dict[int, int]:
    """Which of the elements ``ii`` of ``old`` those of ``new`` at ``jj``
    are (new place -> old place); all are about the same thing, or about
    none that is known, and in one stretch. ``facing``: the ones at the
    same place in it, where it has as many on both sides. Two belong together when neither differs less from
    another one, and they face each other or no other differs as little."""
    if not ii or not jj:
        return {}
    if len(ii) * len(jj) > _ALIKE_CAP:
        return {j: facing[j] for j in jj if facing.get(j) in ii}
    apart = {(i, j): _apart(old[i], new[j]) for i in ii for j in jj}
    out: dict[int, int] = {}
    for j in jj:
        low = min(apart[i, j] for i in ii)
        near = [i for i in ii if apart[i, j] == low]
        i = facing.get(j) if facing.get(j) in ii else \
            near[0] if len(near) == 1 else None
        if i not in near:
            continue
        back = [apart[i, x] for x in jj]
        if min(back) == low and (facing.get(j) == i or back.count(low) == 1):
            out[j] = i
    return out


def _apart(a: C.Node, b: C.Node) -> int:
    """How many values ``a`` and ``b`` differ in."""
    if a.encode() == b.encode():
        return 0
    if a.children is None or b.children is None or a.kind != b.kind:
        return max(_size(a), _size(b))
    ca, cb = list(a.children), list(b.children)
    if a.kind == C.LIST:
        # (what is in both, wherever, isn't a difference)
        there = Counter(x.encode() for x in ca) & Counter(
            x.encode() for x in cb)
        for its in ca, cb:
            left = Counter(there)
            for i in range(len(its) - 1, -1, -1):
                raw = its[i].encode()
                if left[raw]:
                    left[raw] -= 1
                    del its[i]
        n = min(len(ca), len(cb))
        # (the same ones in another order differ too)
        return max(1, sum(map(_apart, ca, cb)) + sum(
            map(_size, ca[n:] + cb[n:])))
    if len(ca) != len(cb):
        return max(_size(a), _size(b))
    return sum(map(_apart, ca, cb))


def _size(n: C.Node) -> int:
    """How many values ``n`` holds."""
    return 1 if n.children is None else max(1, sum(map(_size, n.children)))


def _common(a: list[int], b: list[int]) -> list[tuple[int, int]]:
    """The places of the longest run of values both hold in order."""
    n = len(b)
    best = [[0] * (n + 1)]
    for x in reversed(a):
        below, row = best[-1], [0] * (n + 1)
        for j in range(n - 1, -1, -1):
            row[j] = below[j + 1] + 1 if x == b[j] else \
                max(below[j], row[j + 1])
        best.append(row)
    best.reverse()
    out, i, j = [], 0, 0
    while i < len(a) and j < n:
        if a[i] == b[j]:
            out.append((i, j))
            i, j = i + 1, j + 1
        elif best[i + 1][j] >= best[i][j + 1]:
            i += 1
        else:
            j += 1
    return out


def _rising(pairs: dict[int, int]) -> set[int]:
    """The most of the new places ``pairs`` holds whose old places come in
    the same order: the elements that stay, the others being moved."""
    tails: list[int] = []
    ends: list[int] = []
    before: dict[int, int | None] = {}
    for j in sorted(pairs):
        k = bisect_left(tails, pairs[j])
        before[j] = ends[k - 1] if k else None
        tails[k:k + 1] = [pairs[j]]
        ends[k:k + 1] = [j]
    out: set[int] = set()
    at = ends[-1] if ends else None
    while at is not None:
        out.add(at)
        at = before[at]
    return out
