"""Which records a Format 3 ``match`` picks on a game 2.06+ table.

A match is an object of conditions that all have to hold. A condition's
name is ``key``, ``string_key`` (the record's own), a field of the table or
a path into one (``list[2].item``); ``list[].item`` is any element of the
list. Its value is what the record must hold, a list of such values (for a
field that is a list: that very list), or an object of the operators ``$eq
$ne $in $nin $gt $gte $lt $lte $contains $ncontains`` (several all hold).
``$and`` and ``$or`` hold a list of condition objects, or under a field of
operator objects.

Records are read as the game ships them (``Matcher`` never sees a mod's
change), one top-level field at a time, so a match on a large table
decodes only the fields it names.

The layout gives most numbers a width only. What kind of number a field
holds is read off the game's values in the whole table: ``Matcher._unsure``
(whole or floating-point) and ``Matcher._sign`` (can it be negative).

A condition is true, false, or undecided: a name CDUMM can't place, or a
number whose kind isn't known, compared by size. A record another
condition rules out needs no answer from an undecided one; any other makes
the whole match a refusal (``MatchRefused``), so a mod is never told that
its match picked nothing when CDUMM couldn't tell.
"""
from __future__ import annotations

import dataclasses
import math
import re
import struct
from collections.abc import Callable, Iterator
from typing import Any

from cdumm.engine import condition_tree_207 as CT
from cdumm.engine import record_blob_207 as B
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N
from cdumm.engine.apply_progress import tick
from cdumm.engine.table_aliases_207 import aliases_for
from cdumm.engine.table_lazy_206 import LazyTable
from cdumm.semantic.pabgb_types import consume_bytes
from cdumm.semantic.table_frame import ORDINAL_SIZE

__all__ = ["MatchRefused", "Matcher", "compile_match", "fold_path",
           "is_nested", "list_paths"]


def shorten(v: Any, most: int = 200) -> str:
    """``v`` for a message: a match can hold a whole record's bytes."""
    said = str(v)
    return said if len(said) <= most else said[:most] + "..."


class MatchRefused(ValueError):
    """A match that can't be read or decided, with the reason."""


class _Undecided(Exception):
    """A value CDUMM can't read or compare, with the reason."""


class _NotNamed(_Undecided):
    """A name this value has nothing by. Another kind of the value (another
    case of a variant) may have it."""


class _Found(Exception):
    """A path leads somewhere (``Matcher._leads``)."""


#: How mods name the record's own key and name.
META = {"key": "_key", "_key": "_key", "string_key": "_name",
        "entry": "_name", "_name": "_name", "_entry_id": "_name"}
_NUMERIC = {"$gt": lambda a, b: a > b, "$gte": lambda a, b: a >= b,
            "$lt": lambda a, b: a < b, "$lte": lambda a, b: a <= b}
#: true where the plain test isn't
_NEGATED = {"$ne": "$eq", "$nin": "$in", "$ncontains": "$contains"}
OPERATORS = ("$eq", "$ne", "$in", "$nin", "$gt", "$gte", "$lt", "$lte",
             "$contains", "$ncontains", "$and", "$or")
_INT_FMT = {"u8": "<B", "i8": "<b", "u16": "<H", "i16": "<h", "u32": "<I",
            "i32": "<i", "u64": "<Q", "i64": "<q", "f32": "<f", "f64": "<d"}


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


# ── what a value is held against ────────────────────────────────────────


class Value:
    """What a condition reads in one record: ``got`` in the field's own
    number type, ``raw`` as the layout reads it.

    ``why()`` says why a number has no size to compare, '' when it has one.
    ``loose``: a 4-byte number the layout knows no type of. ``f32``: a
    4-byte floating-point one. ``width``: the bytes of a whole number the
    layout calls unsigned for want of knowing better, else 0; ``sign()``
    is then what the table says of it (``Matcher._sign``). ``items()`` are
    the elements of a list, ``members()`` the parts of a structure, and
    ``absent`` marks an element that is an optional without a value."""

    __slots__ = ("_got", "_make", "absent", "f32", "items", "loose",
                 "members", "raw", "sign", "why", "width")

    def __init__(self, got: Any = None, raw: Any = None, *,
                 make: Callable[[], Any] | None = None,
                 why: Callable[[], str] = str, loose: bool = False,
                 f32: bool = False, width: int = 0,
                 sign: Callable[[], str] = str,
                 items: Callable[[], list[Value]] | None = None,
                 members: Callable[[], dict[str, Value]] | None = None,
                 absent: bool = False):
        self._got, self._make = got, make
        self.raw = got if raw is None else raw
        self.why, self.loose, self.f32 = why, loose, f32
        self.width, self.sign = width, sign
        self.items, self.members, self.absent = items, members, absent

    @property
    def got(self) -> Any:
        if self._make is not None:
            self._got, self._make = self._make(), None
        return self._got

    def below_zero(self) -> int | None:
        """The negative number the same bytes are, when the layout doesn't
        know that they aren't one."""
        full = 1 << (8 * self.width)
        return self.got - full if self.width and self.got >= full // 2 \
            else None


Test = Callable[[Value], bool]

# How far below 2^32 a 4-byte value lies when it is a mission's or quest's
# key; the
# negative numbers the game's tables hold are nearer (-15) or round (-20000)
_KEYS_FROM = 1000


def _as_float(w: float) -> int | None:
    """The 4 bytes that hold ``w`` as a float, as the number they read as;
    None when a float that size can't hold it."""
    try:
        return int.from_bytes(struct.pack("<f", w), "little")
    except (OverflowError, ValueError):
        return None


def _f32(w: Any) -> Any:
    """``w`` as a 4-byte float holds it (1.08 -> 1.0800000429...)."""
    try:
        return struct.unpack("<f", struct.pack("<f", w))[0]
    except OverflowError:
        return w


def _one_of(wants: list) -> Test:
    """Is the value one of ``wants``: a number also fits its text and any
    other number of its value (exactly: two 64-bit numbers a float can't
    tell apart are two numbers), and a negative one the bytes it is written
    as. A list among ``wants`` is, for a field that is a list, that very
    list, and for any other each of its values."""
    these = {w for w in wants if not isinstance(w, (list, tuple, dict))}
    rest = [_equals(w) for w in wants if isinstance(w, (list, tuple, dict))]
    nums = [w for w in these if _is_num(w)]
    f32 = {_f32(w) for w in nums}
    floats = {_as_float(w) for w in nums if isinstance(w, float)}
    whole = {_as_float(w): w for w in nums if isinstance(w, int) and w}
    whole.pop(None, None)

    def plain(v: Value) -> bool:
        got = v.got
        if got in these or not isinstance(got, str) and str(got) in these:
            return True
        if v.raw is not got and (v.raw in these or str(v.raw) in these):
            return True
        if v.f32 and got in f32:
            return True
        neg = v.below_zero()
        if neg is not None and (neg in these or str(neg) in these):
            return True
        # Against a 4-byte number the layout knows no type of, 1.0 is also
        # the float: the bits either are that or aren't. For a plain 1 the
        # mod may mean either, so where the game's values are floats or
        # can't be told, a record holding 1.0 leaves it open.
        if not v.loose:
            return False
        bits = got & 0xFFFFFFFF
        if bits in floats:
            return True
        if bits in whole and v.why():
            w = whole[bits]
            raise _Undecided(
                f"the game holds {float(w)} there as a floating-point "
                f"number, and the layout doesn't say what kind of number it "
                f"is, so CDUMM can't tell whether {w} means it; write "
                f"{float(w)}")
        return False

    def test(v: Value) -> bool:
        if these and v.items is None and v.members is None and plain(v):
            return True
        return bool(rest) and _settle([lambda t=t: t(v) for t in rest], True)
    return test


def _equals(want: Any) -> Test:
    """Is the value ``want``. A list is any of its values, or for a field
    that is a list, that very list."""
    if isinstance(want, (list, tuple)):
        any_of, same = _one_of(list(want)), _exactly(want)
        return lambda v: same(v) if v.items is not None else any_of(v)
    if isinstance(want, dict):
        same = _exactly(want)

        def test(v: Value) -> bool:
            if v.members is None:
                near = [k for k in want if f"${k}" in OPERATORS]
                raise _Undecided(
                    f"{want!r} is an object, and the game holds "
                    f"{_kind_of(v)} there"
                    + (f"; a test is written '${near[0]}'" if near else ""))
            return same(v)
        return test
    return _one_of([want])


def _exactly(want: Any) -> Test:
    """``_equals`` where a list is that list and nothing else, as it is
    inside another."""
    if isinstance(want, (list, tuple)):
        parts = [_exactly(w) for w in want]

        def listed(v: Value) -> bool:
            if v.items is None:
                return False
            if v.got == list(want):
                return True
            items = v.items()
            return len(items) == len(parts) and _settle(
                [lambda t=t, x=x: t(x) for t, x in
                 zip(parts, items, strict=True)], False)
        return listed
    if isinstance(want, dict):
        named = {k: _exactly(w) for k, w in want.items()}

        def shaped(v: Value) -> bool:
            if v.members is None:
                return False
            if v.got == want:
                return True
            has = v.members()
            return has.keys() == named.keys() and _settle(
                [lambda t=t, x=has[k]: t(x) for k, t in named.items()],
                False)
        return shaped
    return _one_of([want])


def _readable(want: Any, where: str, inside: bool = False) -> None:
    """Refuse a value nothing in a record can be."""
    if want is None:
        raise MatchRefused(f"match on {where!r}: null is no value a record "
                           f"holds")
    if isinstance(want, float) and math.isnan(want):
        raise MatchRefused(f"match on {where!r}: {want!r} isn't a number")
    if isinstance(want, dict):
        if not want:
            raise MatchRefused(f"match on {where!r}: {{}} says nothing the "
                               f"field has to hold")
        ops = [k for k in want if str(k).startswith("$")]
        if ops:
            raise MatchRefused(
                f"match on {where!r}: {ops[0]!r} is a test, and here it "
                f"stands {'in a list' if inside else 'as a value'}; put "
                f"tests in a list under '$or' or '$and'")
        for w in want.values():
            _readable(w, where, inside)
    elif isinstance(want, (list, tuple)):
        for w in want:
            _readable(w, where, True)


def _sized(op: str, want: Any, where: str) -> Test:
    if not _is_num(want):
        raise MatchRefused(f"match on {where!r}: {op} compares numbers, and "
                           f"{want!r} isn't one")
    cmp = _NUMERIC[op]
    if math.isnan(want):
        raise MatchRefused(f"match on {where!r}: {want!r} isn't a number")

    def test(v: Value) -> bool:
        if v.items is not None or v.members is not None \
                or not _is_num(v.got):
            raise _Undecided(f"{op} compares numbers, and the game holds "
                             f"{_kind_of(v)} there")
        why = v.why()
        if why:
            raise _Undecided(why)
        said = cmp(v.got, _f32(want) if v.f32 else want)
        neg = v.below_zero()
        if neg is None or cmp(neg, want) == said:
            return said
        if want >= 1 << (8 * v.width - 1):
            return said         # a number only the unsigned reading reaches
        sign = v.sign()
        if not sign:
            raise _Undecided(
                f"the game holds {v.got} there, which is also how it holds "
                f"{neg}, and neither the layout nor the table's other values "
                f"say which it is, so CDUMM can't compare it with {want} by "
                f"size")
        return said if sign == "unsigned" else not said
    return test


def _holds(want: Any, where: str) -> Test:
    if not isinstance(want, str) and not _is_num(want):
        raise MatchRefused(f"match on {where!r}: $contains looks for a text "
                           f"or a number, not {want!r}")
    _readable(want, where)
    eq = _one_of([want])

    def one(v: Value) -> bool:
        if v.absent:
            return False
        if v.items is not None or v.members is not None:
            raise _Undecided(f"the list there holds {_kind_of(v)} per "
                             f"element, not texts or numbers; name the part "
                             f"that is meant after '[]'")
        return eq(v)

    def test(v: Value) -> bool:
        if v.items is not None:
            return _settle([lambda x=x: one(x) for x in v.items()], True)
        if v.members is None and isinstance(v.got, str):
            if not isinstance(want, str):
                raise _Undecided(f"the game holds a text there, and "
                                 f"{want!r} isn't one")
            return want in v.got
        raise _Undecided(f"$contains looks in a text or a list, and the "
                         f"game holds {_kind_of(v)} there")
    return test


def _kind_of(v: Value) -> str:
    return ("a list" if v.items is not None else
            "a structure" if v.members is not None else
            "a text" if isinstance(v.got, str) else
            "a number" if _is_num(v.got) else "bytes")


def _compile_test(want: Any, where: str) -> tuple[Test, bool]:
    """``(test, whether it is of the "isn't" kind)`` for the value
    ``want`` of a condition."""
    if not isinstance(want, dict) or not any(
            str(k).startswith("$") for k in want):
        _readable(want, where)
        return _equals(want), False
    tests: list[Test] = []
    negated = False
    for op, w in want.items():
        if op not in OPERATORS:
            raise MatchRefused(
                f"match on {where!r}: CDUMM doesn't know {op!r}; it knows "
                f"{', '.join(OPERATORS)}")
        plain = _NEGATED.get(op, op)
        if plain in ("$and", "$or"):
            if not isinstance(w, list) or not w \
                    or not all(isinstance(x, dict) for x in w):
                raise MatchRefused(f"match on {where!r}: {op} takes a list "
                                   f"of conditions")
            subs = [_compile_test(x, where) for x in w]
            negated |= any(n for _t, n in subs)
            t = _all_of([s for s, _n in subs]) if plain == "$and" \
                else _any_of([s for s, _n in subs])
        elif plain in _NUMERIC:
            t = _sized(plain, w, where)
        elif plain == "$contains":
            t = _holds(w, where)
        else:
            _readable(w, where)
            # $eq reads a list as a plain value does; $in is each value
            # of its list, held against the field on its own
            t = _equals(w) if plain == "$eq" else \
                _one_of(w if isinstance(w, list) else [w])
            if op in _NEGATED:
                t = _not_whole(op, w, t)
        if op in _NEGATED:
            negated = True
            t = _not(t)
        tests.append(t)
    return _all_of(tests), negated


def _not_whole(op: str, want: Any, t: Test) -> Test:
    """``t``, undecided for a text or number held against a whole list or
    structure: it is never that, so "isn't" would pick every record, also
    those the mod means to leave out."""
    one = [w for w in (want if isinstance(want, list) else [want])
           if not isinstance(w, (list, tuple, dict))]

    def test(v: Value) -> bool:
        if one and not v.absent and not (
                op == "$ne" and isinstance(want, list)) and (
                v.items is not None or v.members is not None):
            raise _Undecided(
                f"the game holds {_kind_of(v)} there, which is never "
                f"{one[0]!r}, so {op} would pick every record; "
                + ("use $ncontains, or write the whole list"
                   if v.items is not None else "name the part that is meant"))
        return t(v)
    return test


def _not(t: Test) -> Test:
    return lambda v: not t(v)


def _all_of(tests: list[Test]) -> Test:
    return tests[0] if len(tests) == 1 else \
        lambda v: _settle([lambda t=t: t(v) for t in tests], False)


def _any_of(tests: list[Test]) -> Test:
    return lambda v: _settle([lambda t=t: t(v) for t in tests], True)


def _settle(parts: list[Callable[[], bool]], stop: bool) -> bool:
    """All of ``parts`` (``stop`` False) or any (True); undecided only
    when no other part settles it."""
    unsure: _Undecided | None = None
    for p in parts:
        try:
            if p() is stop:
                return stop
        except _Undecided as exc:
            unsure = unsure or exc
    if unsure is not None:
        raise unsure
    return not stop


# ── conditions ──────────────────────────────────────────────────────────


_INDEX = re.compile(r"\[(-?\d+|\*?)\]")


def _split(path: str) -> list[str | int | None]:
    """``a.b[3].c`` -> ``["a.b", 3, "c"]``; ``[]`` and ``[*]`` give None."""
    out: list[str | int | None] = []
    pos = 0
    for m in _INDEX.finditer(path):
        name = path[pos:m.start()].strip(".")
        if name:
            out.append(name)
        out.append(int(m.group(1)) if m.group(1) not in ("", "*") else None)
        pos = m.end()
    if path[pos:].strip("."):
        out.append(path[pos:].strip("."))
    return out


class _Leaf:
    def __init__(self, path: str, want: Any):
        self.path = path
        self.meta = META.get(path)
        self.steps = _split(path)
        if not self.meta and not (self.steps
                                  and isinstance(self.steps[0], str)):
            raise MatchRefused(f"match on {path!r}: it doesn't start with a "
                               f"field name")
        self.test, negated = _compile_test(want, path)
        if negated and None in self.steps:
            raise MatchRefused(
                f"match on {path!r}: '[]' is any element of the list, and "
                f"with $ne, $nin or $ncontains that could mean one element "
                f"or every one; name the element by its number")
        #: read the cheap ones first
        self.cost = 0 if self.meta else len(self.steps)
        if B.is_bytes(path):
            self.cost = 9       # a large part of the record is read for it


class _Group:
    def __init__(self, parts: list, every: bool):
        self.parts = sorted(parts, key=lambda p: p.cost)
        self.every = every
        self.cost = max((p.cost for p in parts), default=0)


def compile_match(match: Any) -> _Group:
    """``match`` read once, or ``MatchRefused``."""
    if not isinstance(match, dict):
        raise MatchRefused(f"a match is an object of conditions, not "
                           f"{match!r}")
    parts: list = []
    for name, want in match.items():
        if name in ("$and", "$or"):
            if not isinstance(want, list) or not want:
                raise MatchRefused(f"{name} takes a list of match objects")
            parts.append(_Group([compile_match(m) for m in want],
                                name == "$and"))
        elif str(name).startswith("$"):
            raise MatchRefused(
                f"CDUMM doesn't know {name!r} as a condition of its own; it "
                f"knows '$and' and '$or' there")
        else:
            parts.append(_Leaf(str(name), want))
    return _Group(parts, True)


def _leaves(g: _Group) -> Iterator[_Leaf]:
    for p in g.parts:
        if isinstance(p, _Group):
            yield from _leaves(p)
        else:
            yield p


def list_paths(cond: _Group) -> set[str]:
    """The lists a match looks into (``a.b`` for ``a.b[3].c``), as
    ``fold_path`` gives them."""
    return {fold_path(x.steps[0]) for x in _leaves(cond) if len(x.steps) > 1}


def fold_path(path: str) -> str:
    """The list a path goes into, whichever way a mod spells it."""
    return path.split("[", 1)[0].replace("_", "").lower()


def is_nested(cond: _Group) -> bool:
    return any(len(x.steps) > 1 for x in _leaves(cond))


# ── records ─────────────────────────────────────────────────────────────


class _Fields:
    """A record's top-level fields for ``N.resolve``, each decoded when it
    is asked for."""

    def __init__(self, m: Matcher, rec: C.Record):
        self._m, self._rec = m, rec

    @property
    def children(self) -> _Fields:
        return self

    def __getitem__(self, i: int) -> C.Node:
        return self._m.field(self._rec, i)


class Matcher:
    """Matches on one table (the base one or a DLC copy), as the game
    ships it. What it read of a record is kept for the next match."""

    def __init__(self, lazy: LazyTable, game: str):
        self.lazy = lazy
        self.game = game
        self.names = lazy.field_names()
        self._spans: dict[int, list[int]] = {}
        self._fields: dict[tuple[int, int], C.Node] = {}
        self._tops: dict[str, int | None] = {}
        self._heads: dict[tuple[int, str], tuple | None | str] = {}
        self._kinds: dict[tuple, str] = {}
        self._signs: dict[tuple, str] = {}
        #: path -> whether it leads somewhere in any record
        self._known: dict[str, bool] = {}
        #: (record key, a condition's name) -> its values there, and why
        #: the rest can't be read: a mod names the same few in all its matches
        self._values: dict[tuple[int, str], tuple[tuple[Value, ...], str]] = {}
        #: id of a field's node -> the field's index
        self._root: dict[int, int] = {}

    # -- reading --------------------------------------------------------

    def field(self, rec: C.Record, idx: int) -> C.Node:
        """Top-level field ``idx`` of ``rec``, decoded on its own."""
        got = self._fields.get((rec.key, idx))
        if got is not None:
            return got
        tick()
        T = self.lazy.table
        at = self._starts(rec, idx + 1)
        got = C._decode_exact(T.fields[idx][1], None, T.body, at[idx],
                              at[idx + 1])
        self._fields[(rec.key, idx)] = got
        self._root[id(got)] = idx
        return got

    def _starts(self, rec: C.Record, upto: int) -> list[int]:
        """Where the top-level fields of ``rec`` start in the table's
        body, at least to field ``upto``, found without decoding them."""
        T = self.lazy.table
        so, ss = rec.span
        at = self._spans.setdefault(
            rec.key, [so + T.frame.key_size + ORDINAL_SIZE])
        while len(at) <= upto:
            n = consume_bytes(T.fields[len(at) - 1][1], T.body, at[-1],
                              so + ss)
            if n is None:
                raise _Undecided(f"record {rec.key} doesn't read under the "
                                 f"layout")
            at.append(at[-1] + n)
        return at

    def _tail(self, rec: C.Record, leaf: _Leaf) -> str | None:
        """What ``tail._b64`` reads in ``rec``, None when ``leaf`` is
        another path. It is most of the record, and without a key every
        record is asked: so it is the table's own bytes, neither decoded
        nor kept."""
        if leaf.path == B.WHOLE:
            return None
        span = B.span_of(self.lazy.cls, self.names, leaf.path)
        if span is None:
            return None
        so, ss = rec.span
        return B.to_text(self.lazy.table.body[
            self._starts(rec, span[0])[span[0]]:so + ss])

    def _top(self, path: str) -> int | None:
        """The index of the field ``path`` is, or None for a path into
        one (or an alias of one)."""
        if path not in self._tops:
            if path in aliases_for(self.lazy.layout).get(
                    self.lazy.cls, {}).get("fields", {}) or "." in path:
                self._tops[path] = None
            else:
                try:
                    self._tops[path] = N.resolve_top(
                        self.lazy.cls, self.names, path, self.lazy.layout,
                        self.game, self.lazy.stem)
                except N.NameRefused as exc:
                    raise _Undecided(str(exc)) from None
        return self._tops[path]

    def _head(self, rec: C.Record, path: str) -> N.Resolved | None:
        """What ``path`` (names only) is in ``rec``, None when it holds no
        value there."""
        k = (rec.key, path)
        if k not in self._heads:
            try:
                self._heads[k] = _named(lambda: N.resolve(
                    cls=self.lazy.cls, build=self.lazy.layout, game=self.game,
                    stem=self.lazy.stem, field_names=self.names,
                    tree=_Fields(self, rec), path=path))
            except _Undecided as exc:
                self._heads[k] = exc
        got = self._heads[k]
        if isinstance(got, _Undecided):
            raise type(got)(str(got))
        return got

    def values(self, rec: C.Record, leaf: _Leaf
               ) -> tuple[tuple[Value, ...], str]:
        """What ``leaf`` reads in ``rec`` (``_read``), and why the rest
        can't be read, or ''."""
        tail = self._tail(rec, leaf)
        if tail is not None:
            return (Value(tail),), ""
        k = (rec.key, leaf.path)
        got = self._values.get(k)
        if got is None:
            vals, why = [], ""
            try:
                for v in self._read(rec, leaf):
                    vals.append(v)
            except _Undecided as exc:
                why = str(exc)
            got = self._values[k] = (tuple(vals), why)
        return got

    def _read(self, rec: C.Record, leaf: _Leaf, *, looking: bool = False
              ) -> Iterator[Value]:
        """What ``leaf`` reads in ``rec``: nothing where an optional is
        absent, a list is shorter, or this kind of value has no part of
        that name and another kind has. ``looking``: only whether the path
        leads somewhere here (``_Found``)."""
        ask = None if looking else leaf
        if leaf.meta == "_key":
            yield Value(rec.key)
            return
        if leaf.meta:
            yield Value(rec.name.decode("utf-8", "replace"))
            return
        first, steps = leaf.steps[0], leaf.steps[1:]
        top = self._top(first)
        if steps and top is not None:
            al = aliases_for(self.lazy.layout).get(self.lazy.cls, {})
            if al.get("moved"):
                try:
                    to = N.moved_to(al, self.names[top], leaf.steps,
                                    self.field(rec, top), self.game,
                                    leaf.path)
                except N.NameRefused as exc:
                    raise _Undecided(str(exc)) from None
                first = to or first
        if not steps and top is not None:
            node = self.field(rec, top)
            if node.children is None or node.kind in (C.LIST, C.ARRAY):
                fmap = aliases_for(self.lazy.layout).get(
                    self.lazy.cls, {}).get("fields", {})
                ent = fmap.get(self.names[top])
                nt = ent.get("type") if isinstance(ent, dict) \
                    and ent.get("path") == self.names[top] else None
                yield from self._value(rec, node, nt)
                return
        try:
            r = self._head(rec, first)
        except _NotNamed as exc:
            self._elsewhere(ask, exc)
            return
        if r is not None:
            yield from self._below(rec, r, steps, ask)

    def _elsewhere(self, ask: _Leaf | None, exc: _NotNamed) -> None:
        """Nothing here has the name ``ask`` goes by. That is a record that
        doesn't match when another kind of the value has it, and a name
        CDUMM can't place when none in the table has."""
        if ask is not None and not self._leads(ask):
            raise _Undecided(str(exc)) from None

    def _leads(self, leaf: _Leaf) -> bool:
        """Whether the path of ``leaf`` names something in any record of
        the table."""
        got = self._known.get(leaf.path)
        if got is None:
            got = False
            for rec in self.lazy.table.records:
                if rec.span is None:
                    continue
                try:
                    for _v in self._read(rec, leaf, looking=True):
                        pass
                except _Found:
                    got = True
                    break
                except _Undecided:
                    continue
            self._known[leaf.path] = got
        return got

    def _below(self, rec: C.Record, r: N.Resolved, steps: list,
               ask: _Leaf | None) -> Iterator[Value]:
        if not steps:
            if ask is None:
                raise _Found
            yield from self._resolved(rec, r)
            return
        try:
            if isinstance(steps[0], str):
                r2 = _named(lambda: N.resolve_in(
                    cls=self.lazy.cls, build=self.lazy.layout, node=r.node,
                    shape=r.shape, path=steps[0]))
            else:
                inner = N.level_list(self.lazy.layout, self.lazy.cls,
                                     r.shape)
                if inner and r.node.kind == C.STRUCT \
                        and r.node.names == (inner,):
                    # (a level is a struct holding only its list)
                    r = dataclasses.replace(r, node=r.node.children[0],
                                            shape=f"{r.shape}.{inner}")
                lst = _list_in(r)
        except _NotNamed as exc:
            self._elsewhere(ask, exc)
            return
        if isinstance(steps[0], str):
            if r2 is not None:
                yield from self._below(rec, r2, steps[1:], ask)
            return
        if lst is None:
            return
        if ask is None and len(steps) == 1:
            raise _Found
        kids = lst.children
        i = steps[0]
        if i is not None:
            i = i + len(kids) if i < 0 else i
            if not 0 <= i < len(kids):
                return
        for el in (kids if i is None else (kids[i],)):
            yield from self._below(rec, N.Resolved(
                el, r.path, r.top, r.top_name, r.shape + "[]"), steps[1:],
                ask)

    def _resolved(self, rec: C.Record, r: N.Resolved) -> Iterator[Value]:
        if r.parts:
            raise _Undecided("a condition can't be matched")
        if r.spread:
            raise _Undecided(f"CDUMM can't read {r.display} for a match")
        n = r.node
        if r.view is not None:
            raw = struct.pack(n.plan[1], n.value) if n.kind == C.INT \
                else n.value
            yield Value(struct.unpack_from(_INT_FMT[r.view.ntype], raw,
                                           r.view.offset)[0],
                        f32=r.view.ntype == "f32")
            return
        if r.transform == "zero_flag":
            yield Value(int(not n.value))
            return
        if r.transform and r.transform != "fixed24":
            raise _Undecided(f"CDUMM can't read {r.display} for a match")
        if r.transform == "fixed24":
            yield Value(int(n.value) >> 24, n.value)
        else:
            yield from self._value(rec, n, r.ntype)

    def _value(self, rec: C.Record, n: C.Node, ntype: str | None
               ) -> Iterator[Value]:
        while n.kind == C.OPT or n.kind == C.STRUCT and n.names == ("v",):
            if n.kind == C.OPT and len(n.children) < 2:
                return
            n = n.children[-1]
        if CT.is_node(n):
            raise _Undecided("a condition can't be matched")
        if n.kind == C.CSTRING:
            yield Value(n.text)
            return
        if n.kind in (C.LIST, C.ARRAY):
            yield Value(make=lambda: _py(n), items=lambda: [
                self._part(rec, c) for c in n.children])
            return
        if n.children is not None:
            yield Value(make=lambda: _py(n), members=lambda: {
                k: self._part(rec, c)
                for k, c in zip(n.names, n.children, strict=True)})
            return
        if n.kind != C.INT:
            yield Value(n.value, f32=n.plan[1] == "<f")
            return
        w = n.plan[2]
        if ntype in _INT_FMT and struct.calcsize(_INT_FMT[ntype]) == w:
            yield Value(struct.unpack(_INT_FMT[ntype], struct.pack(
                n.plan[1], n.value))[0], n.value, f32=ntype == "f32")
        else:
            yield Value(n.value, why=lambda: self._unsure(rec, n),
                        loose=w == 4, width=0 if n.plan[3] else w,
                        sign=lambda: self._sign(n))

    def _part(self, rec: C.Record, n: C.Node) -> Value:
        """An element of a list, or a part of a structure, as a value of
        its own (an optional that is absent, as the layout spells it)."""
        got = next(self._value(rec, n, None), None)
        return Value(_py(n), members=dict, absent=True) if got is None \
            else got

    def _place(self, n: C.Node) -> tuple[tuple, C.Node]:
        """Where ``n`` is in its record, list positions left out, and the
        node of its top-level field."""
        root = n
        while root.parent is not None:
            root = root.parent
        return (self._root[id(root)], *C._shape_of(n, root)), root

    def _sign(self, n: C.Node) -> str:
        """What the table's values at the place of ``n`` say of a whole
        number the layout knows only the width of: "signed" when those
        that could be negative are all small negative numbers and the rest
        are small too, "unsigned" when the values lie on both sides of the
        middle of the range, else '' (one odd value, only -1 or its other
        reading "none", or too few bytes to tell). The game numbers many
        missions down from 2^32 (4294964237), so 4-byte values that far
        below it that aren't round are keys, not negative numbers."""
        steps, _root = self._place(n)
        got = self._signs.get(steps)
        if got is None:
            T = self.lazy.table
            half = 1 << (8 * n.plan[2] - 1)
            low, high = 0, set()        # the largest below half; the rest
            for rec in T.records:
                field = None if rec.span is None else \
                    T.vanilla_field(rec, steps[0])
                if field is None:
                    continue
                for leaf in C._walk_shape(field, steps[1:]):
                    if leaf.kind != C.INT:
                        continue
                    v = leaf.value
                    if v < half:
                        low = max(low, v)
                    else:
                        high.add(v)
            least = 2 * half - min(high, default=2 * half)
            got = ""
            if n.plan[2] == 4 and any(
                    2 * half - v > _KEYS_FROM and (2 * half - v) % 100
                    for v in high if 2 * half - v < half // 1024):
                got = "unsigned"        # record keys, counted from the top
            elif n.plan[2] > 1 and least > 1 and max(least, low) < half // (
                    16 if n.plan[2] == 2 else 1024):
                got = "signed"
            elif low >= half // 2 and least > half // 2:
                got = "unsigned"
            self._signs[steps] = got
        return got

    def _unsure(self, rec: C.Record, n: C.Node) -> str:
        """Why the size of ``n``, a number the layout knows only the width
        of, says nothing (the game's values there read as floats, or this
        one could be -1), else ''."""
        if n.plan[2] not in (4, 8):
            return ""
        steps, root = self._place(n)
        kind = self._kinds.get(steps)
        if kind is None:
            had = rec.tree
            kind = self._kinds[steps] = self.lazy.table.number_kind(
                rec.key, _codec_path(n, root, self.names[steps[0]]))
            if had is None:         # leave the table as it was
                rec.tree = rec._tree0 = None
        if kind == "float":
            return ("the game's values there read as floating-point "
                    "numbers, and the layout doesn't say, so CDUMM can't "
                    "compare them by size")
        if kind == "blind" and n.value:
            return ("the game's values there are only 0 and -1 (or a very "
                    "large number), so CDUMM can't compare them by size")
        return ""

    # -- deciding -------------------------------------------------------

    def _decide(self, rec: C.Record, p: Any) -> bool:
        if isinstance(p, _Group):
            return _settle([lambda q=q: self._decide(rec, q)
                            for q in p.parts], not p.every)
        got, why = self.values(rec, p)
        found = [lambda v=v: p.test(v) for v in got]
        if why:
            found.append(lambda: _raise(_Undecided(why)))
        try:
            return _settle(found, True)
        except _Undecided as exc:
            raise _Undecided(f"match on {p.path!r}: {exc}") from None

    def select(self, cond: _Group) -> list[C.Record]:
        """The records of the game's table that ``cond`` picks, in table
        order, or ``MatchRefused``."""
        out = []
        tick()
        for rec in self.lazy.table.records:
            if rec.span is None:
                continue
            try:
                if self._decide(rec, cond):
                    out.append(rec)
            except _Undecided as exc:
                raise MatchRefused(str(exc)) from None
            except C.CodecError as exc:
                raise MatchRefused(f"record {rec.key}: {exc}") from None
        return out


def _raise(exc: Exception) -> bool:
    raise exc


def _py(n: C.Node) -> Any:
    """``C.to_py`` with every text as one."""
    if n.kind == C.CSTRING:
        return n.text
    if n.children is None:
        return n.value
    if n.kind in (C.LIST, C.ARRAY):
        return [_py(c) for c in n.children]
    return {k: _py(c) for k, c in zip(n.names, n.children, strict=True)}


def _named(resolve: Callable[[], N.Resolved]) -> N.Resolved | None:
    """``resolve()``; None where an optional on the way holds no value or
    the name is one of another case of the variant there, undecided for a
    name CDUMM can't place."""
    try:
        r = resolve()
    except N.OtherCase:
        return None
    except N.UnknownMember as exc:
        raise _NotNamed(str(exc)) from None
    except N.NameRefused as exc:
        said = str(exc)
        if "holds no value" in said:
            return None
        raise _Undecided(said) from None
    unproven = r.positional + r.keep
    if unproven:
        raise _Undecided(f"{', '.join(map(repr, unproven))} is known only by "
                         f"its position, which hasn't been checked, so it "
                         f"can't be matched")
    return r


def _list_in(r: N.Resolved) -> C.Node | None:
    """The list ``r`` is or wraps, None for an absent optional one."""
    n = r.node
    while True:
        if n.kind in (C.LIST, C.ARRAY):
            return n
        if n.kind == C.OPT:
            if len(n.children) < 2:
                return None
            n = n.children[1]
        elif n.kind == C.STRUCT and n.names == ("v",):
            n = n.children[0]
        elif n.kind == C.VARIANT and len(n.children) == len(n.plan[1]):
            n = n.children[-1]
        else:
            raise _NotNamed(f"{r.display or r.top_name} is a "
                            f"{n.kind_name}, not a list")


def _codec_path(n: C.Node, root: C.Node, top: str) -> str:
    """The codec path of ``n`` under ``root``, the field ``top``."""
    out: list[str] = []
    while n is not root:
        p = n.parent
        i = next(j for j, c in enumerate(p.children) if c is n)
        out.append(f"[{i}]" if p.kind in (C.LIST, C.ARRAY) else f".#{i}")
        n = p
    return top + "".join(reversed(out))
