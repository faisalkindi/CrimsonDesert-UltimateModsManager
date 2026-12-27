"""Fields of a table's records as plain Python, without the codec's tree.

The save editor reads whole tables for a few fields of each record. A
:class:`table_codec_206.Node` for every number in them is only needed to
change a table, and took most of that time. Here a descriptor is worked out
once into a function that goes over its bytes, or that gives its value.

What :func:`reader` gives is what ``to_py`` makes of ``Table.vanilla_fields``,
and it refuses the same bytes.
"""
from __future__ import annotations

import struct
from collections.abc import Callable, Sequence
from functools import lru_cache
from threading import RLock
from typing import Any

from cdumm.engine import table_codec_206 as C

__all__ = ["reader"]

#: goes over a value: (bytes, where it begins, where the record ends) ->
#: where it ends. A plain number instead when it always takes as many bytes
_Skip = Callable[[bytes, int, int], int]
#: gives a value and where it ends
_Read = Callable[[bytes, int, int], tuple[Any, int]]


class _Bad(Exception):
    """The bytes aren't what the descriptor says."""


_u32 = struct.Struct("<I").unpack_from
_SKIPS: dict[str, int | _Skip] = {}
_READS: dict[str, _Read] = {}
#: two parts of the save editor can be read at the same time
_LOCK = RLock()


def _count(b: bytes, o: int, end: int) -> int:
    if o + 4 > end:
        raise _Bad
    n = _u32(b, o)[0]
    if n > C._COUNT_CAP:
        raise _Bad
    return n


# ── going over a value ─────────────────────────────────────────────────
# A step of a fixed width isn't checked: whatever comes after it is, and so
# is the end of every field.


def _skip(desc: str) -> int | _Skip:
    if desc not in _SKIPS:
        # one that holds itself finds this until it is worked out
        _SKIPS[desc] = lambda b, o, end: _SKIPS[desc](b, o, end)
        try:
            got = _make_skip(C._plan(desc))
        except BaseException:
            del _SKIPS[desc]
            raise
        if got is None:                     # it may be known later
            del _SKIPS[desc]
            return _refuse
        _SKIPS[desc] = got
    return _SKIPS[desc]


def _refuse(_b: bytes, _o: int, _end: int) -> int:
    raise _Bad


def _in_a_row(descs: Sequence[str]) -> int | _Skip:
    steps: list[int | _Skip] = []
    for s in map(_skip, descs):
        if isinstance(s, int) and steps and isinstance(steps[-1], int):
            steps[-1] += s
        else:
            steps.append(s)
    if len(steps) < 2:
        return steps[0] if steps else 0

    def go(b: bytes, o: int, end: int) -> int:
        for s in steps:
            o = o + s if s.__class__ is int else s(b, o, end)
        return o
    return go


def _make_skip(plan: tuple) -> int | _Skip | None:
    kind = plan[0]
    if kind in (C.INT, C.FLOAT):
        return plan[2]
    if kind == C.BYTES:
        return plan[1]
    if kind == C.STRUCT:
        return _in_a_row(plan[2])
    if kind == C.CSTRING:
        def text(b: bytes, o: int, end: int) -> int:
            return o + 4 + _count(b, o, end)
        return text
    if kind == C.LIST:
        one = _skip(plan[1])

        def many(b: bytes, o: int, end: int) -> int:
            n = _count(b, o, end)
            o += 4
            if one.__class__ is int:
                return o + n * one
            for _ in range(n):
                o = one(b, o, end)
            return o
        return many
    if kind == C.ARRAY:
        one, n = _skip(plan[1]), plan[2]
        if isinstance(one, int):
            return n * one

        def fixed(b: bytes, o: int, end: int) -> int:
            for _ in range(n):
                o = one(b, o, end)
            return o
        return fixed
    if kind == C.OPT:
        one = _skip(plan[2][1])

        def maybe(b: bytes, o: int, end: int) -> int:
            if o >= end:
                raise _Bad
            if not b[o]:
                return o + 1
            return o + 1 + one if one.__class__ is int \
                else one(b, o + 1, end)
        return maybe
    if kind == C.VARIANT:
        width, before = C._DISC[plan[2]], _in_a_row(plan[3])
        cases = {tag: _skip(d) if d else 0 for tag, d in plan[4].items()}

        def one_of(b: bytes, o: int, end: int) -> int:
            if o + width > end:
                raise _Bad
            case = cases.get(int.from_bytes(b[o:o + width], "little"))
            if case is None:
                raise _Bad
            o += width
            o = o + before if before.__class__ is int else before(b, o, end)
            return o + case if case.__class__ is int else case(b, o, end)
        return one_of
    return None


# ── its value ──────────────────────────────────────────────────────────


def _leaf(desc: str) -> str:
    """How ``struct`` writes a number or some bytes, "" for the others."""
    plan = C._plan(desc)
    return plan[1][1:] if plan[0] in (C.INT, C.FLOAT) \
        else f"{plan[1]}s" if plan[0] == C.BYTES else ""


def _flat(desc: str) -> tuple[tuple[str, ...], struct.Struct] | None:
    """The names and the form of a struct of nothing but those."""
    plan = C._plan(desc)
    if plan[0] != C.STRUCT:
        return None
    leaves = [_leaf(d) for d in plan[2]]
    return (plan[1], struct.Struct("<" + "".join(leaves))) \
        if leaves and all(leaves) else None


def _read(desc: str) -> _Read:
    if desc not in _READS:
        _READS[desc] = lambda b, o, end: _READS[desc](b, o, end)
        try:
            got = _make_read(desc, C._plan(desc))
        except BaseException:
            del _READS[desc]
            raise
        if got is None:
            del _READS[desc]
            return _refuse
        _READS[desc] = got
    return _READS[desc]


def _make_read(desc: str, plan: tuple) -> _Read | None:
    kind = plan[0]
    if form := _leaf(desc):
        one = struct.Struct("<" + form)

        def leaf(b: bytes, o: int, end: int) -> tuple[Any, int]:
            if (e := o + one.size) > end:
                raise _Bad
            return one.unpack_from(b, o)[0], e
        return leaf
    if kind == C.CSTRING:
        def text(b: bytes, o: int, end: int) -> tuple[bytes, int]:
            e = o + 4 + _count(b, o, end)
            if e > end:
                raise _Bad
            return b[o + 4:e], e
        return text
    if kind == C.STRUCT:
        return _read_struct(desc, plan)
    if kind == C.LIST:
        some = _read_many(plan[1])
        return lambda b, o, end: some(b, o + 4, end, _count(b, o, end))
    if kind == C.ARRAY:
        some, n = _read_many(plan[1]), plan[2]
        return lambda b, o, end: some(b, o, end, n)
    if kind == C.OPT:
        value = _read(plan[2][1])

        def maybe(b: bytes, o: int, end: int) -> tuple[dict, int]:
            if o >= end:
                raise _Bad
            if not b[o]:
                return {"flag": 0}, o + 1
            v, e = value(b, o + 1, end)
            return {"flag": b[o], "value": v}, e
        return maybe
    if kind == C.VARIANT:
        width, before = C._DISC[plan[2]], [
            (n, _read(d)) for n, d in zip(plan[1][1:-1], plan[3])]
        cases = {tag: _read(d) if d else 0 for tag, d in plan[4].items()}

        def one_of(b: bytes, o: int, end: int) -> tuple[dict, int]:
            if o + width > end:
                raise _Bad
            tag = int.from_bytes(b[o:o + width], "little")
            case = cases.get(tag)
            if case is None:
                raise _Bad
            out, o = {"tag": tag}, o + width
            for name, read in before:
                out[name], o = read(b, o, end)
            if case:
                out["value"], o = case(b, o, end)
            return out, o
        return one_of
    return None


def _read_struct(desc: str, plan: tuple) -> _Read:
    if flat := _flat(desc):
        names, form = flat

        def all_of_it(b: bytes, o: int, end: int) -> tuple[dict, int]:
            if (e := o + form.size) > end:
                raise _Bad
            return dict(zip(names, form.unpack_from(b, o))), e
        return all_of_it
    #: (names, form) for some leaves in a row, or (name, reader)
    steps: list[tuple] = []
    row: list[tuple[str, str]] = []

    def close() -> None:
        if row:
            steps.append((tuple(n for n, _f in row), struct.Struct(
                "<" + "".join(f for _n, f in row))))
            row.clear()
    for name, d in zip(plan[1], plan[2]):
        if form := _leaf(d):
            row.append((name, form))
        else:
            close()
            steps.append((name, _read(d)))
    close()

    def parts(b: bytes, o: int, end: int) -> tuple[dict, int]:
        out: dict[str, Any] = {}
        for name, how in steps:
            if name.__class__ is str:
                out[name], o = how(b, o, end)
            else:
                if (e := o + how.size) > end:
                    raise _Bad
                out.update(zip(name, how.unpack_from(b, o)))
                o = e
        return out, o
    return parts


def _read_many(desc: str) -> Callable[[bytes, int, int, int],
                                      tuple[list, int]]:
    """Reads this many of them."""
    if form := _leaf(desc):
        size = struct.calcsize("<" + form)
        if not form.endswith("s"):
            def numbers(b: bytes, o: int, end: int, n: int
                        ) -> tuple[list, int]:
                if (e := o + n * size) > end:
                    raise _Bad
                return list(struct.unpack_from(f"<{n}{form}", b, o)), e
            return numbers
    if (flat := _flat(desc)) and flat[1].size:
        names, all_of_it = flat

        def rows(b: bytes, o: int, end: int, n: int) -> tuple[list, int]:
            if (e := o + n * all_of_it.size) > end:
                raise _Bad
            return [dict(zip(names, t))
                    for t in all_of_it.iter_unpack(b[o:e])], e
        return rows
    one = _read(desc)

    def many(b: bytes, o: int, end: int, n: int) -> tuple[list, int]:
        out = []
        for _ in range(n):
            v, o = one(b, o, end)
            out.append(v)
        return out, o
    return many


# ── a record ───────────────────────────────────────────────────────────


@lru_cache(maxsize=512)
def _steps(descs: tuple[str, ...], wanted: tuple[int, ...]
           ) -> tuple[tuple[int, int | _Skip | None, _Read | None], ...]:
    """What to do for these fields, one after the other: (number of the
    field, None) to read one, or (-1, how) to go over all up to the next."""
    out, at = [], 0
    for i in sorted(set(wanted)):
        if i > at:
            out.append((-1, _in_a_row(descs[at:i]), None))
        out.append((i, None, _read(descs[i])))
        at = i + 1
    return tuple(out)


def reader(table: C.Table, wanted: Sequence[int]
           ) -> Callable[[C.Record], list[Any]]:
    """What gives these fields (by their number) of a record of ``table`` as
    it was opened: None for one that can't be read, and for all after
    it."""
    with _LOCK:
        steps = _steps(tuple(d for _n, d in table.fields), tuple(wanted))
    body, first = table.body, table.frame.key_size + C.ORDINAL_SIZE

    def read(rec: C.Record) -> list[Any]:
        got: dict[int, Any] = {}
        if rec.span is not None:
            at, size = rec.span
            o, end = at + first, min(at + size, len(body))
            try:
                for i, skip, value in steps:
                    if value is not None:
                        got[i], o = value(body, o, end)
                    else:
                        o = o + skip if skip.__class__ is int \
                            else skip(body, o, end)
            except (_Bad, struct.error, RecursionError):
                pass
        return [got.get(i) for i in wanted]
    return read
