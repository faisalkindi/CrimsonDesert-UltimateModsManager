"""Records of game 2.06+ tables as trees, decoded and encoded back.

Game 2.06 frames every table as (``semantic.table_frame``)::

    .pabgh  [count][count x key, u32 name_len, name, u32 offset, u32 size]
    .pabgb  [key][u32 ordinal][payload] per record

and the per-build layouts (``schemas/layouts/<build>.json``, compiled by
``semantic.build_layouts``) describe each payload as a list of fields in
``pabgb_types`` descriptors. ``pabgb_types.consume_bytes`` only says how
many bytes a descriptor takes; this module walks the same descriptors
and keeps what it walked, so a record can be changed anywhere and
written back.

The walker here mirrors ``consume_bytes`` case for case (same bounds,
same caps, same refusals). Nothing in ``pabgb_types`` changes, and no
table is described by hand: every shape comes from the compiled layout.

The tree
--------

``decode_record`` returns a ``Node`` for the payload: a struct whose
children are the layout's fields, in order. Every node keeps its
descriptor (``desc``), its kind (``kind_name``) and where its bytes were
(``raw``). The kinds:

* ``int`` -- u8, u16, u32, u64 (unsigned) and i8 .. i64 (signed). The
  compiled 2.06+ layouts only ever say "n bytes" (``fixed n``), so a
  4-byte field is a u32 even where the game reads a float or a hash.
* ``float`` -- f32 / f64, only where a descriptor says so (no 2.06+
  layout does; a few of the older hand-written structs do).
* ``bytes`` -- ``[u8;N]``, a fixed-size blob (``fixed n`` with n not 1,
  2, 4 or 8). Its value is ``bytes`` of exactly N.
* ``cstring`` -- u32 length + bytes. Its value is the ``bytes``;
  ``Node.text`` decodes them.
* ``struct`` -- members in order: a layout ``parts``/``plist`` element
  (members ``m0``, ``m1``, ...), a named reader (one member ``v``), the
  condition model's structs, and ``LocalizableString`` (members
  ``category`` u8, ``index`` u64, ``text`` cstring).
* ``list`` -- ``CArray<T>``: u32 count, then the elements.
* ``array`` -- ``[T;N]`` with T not u8: N children.
* ``opt`` -- ``COptional<T>``: child ``flag`` (u8), then ``value`` when
  the flag is not 0.
* ``variant`` -- a tagged variant (layout ``union``, ``tagswitch``,
  ``nullflag``, the condition nodes): child ``tag`` (u8, u16 or u32),
  then the variant's fixed prefix (``pre`` in the compiled layouts),
  then ``value`` when the tag's case has a payload. A tag with no case
  is refused, as ``consume_bytes`` refuses it.
* ``opaque`` -- a descriptor this walker has no case for but
  ``consume_bytes`` walks: raw bytes, kept as they are, never changed.

Paths
-----

``get``/``set_value`` and the list helpers take paths like
``"_stockDataList[3].m5"``: names joined by ``.``, list or array indices
in ``[]`` (negative counts from the end). A name is a field name at the
top, a member name inside a struct (``m0``... for layout structs, whose
members the layout does not name; the readers' names for the older
hand-written structs), and ``flag``/``tag``/``pre``/``value`` inside an
``opt``/``variant``. ``#n`` picks the n-th child of anything by
position, so ``"_stockDataList[3].#5"`` is the same node as ``.m5``.
A top-level name that has a ``#2`` suffix (``_IgnoreScale#2``) is a name,
not a position: only a component that is ``#`` and digits alone is one.

Paths are read strictly: a name after the first needs its ``.``, and
white space is never part of a path.

Changing a leaf re-encodes that leaf only. The record's other bytes are
copied from the decoded buffer; a list writes its own count again, a
cstring its own length, so growing or shrinking either needs nothing
else. Setting an ``opt``'s ``flag`` adds a zeroed value or drops it;
setting a ``variant``'s ``tag`` keeps the payload when the new case has
the same shape and zeroes it otherwise. A change that is refused leaves
the tree as it was.

The module's ``set_value`` checks only that a number fits its width.
``Table.set_value`` adds ``format3_206``'s refusals for 4- and 8-byte
whole numbers whose game values are only 0/-1 or mostly read as floats
(the layouts give widths, not number types); writers use that one.

Tables
------

``decode_table`` reads a .pabgb/.pabgh pair (``parse_header_206``) and
decodes every record, refusing the table (``TableRefused``) unless every
record decodes to exactly its span. ``encode_table`` writes the records
back in their order: the header's offsets and sizes are patched in place
(``patch_header_206``) when the set of records is the one decoded, or the
header is rebuilt (``build_header_206``) in the old header order when a
record was added or deleted. Before returning, it checks that the header
re-parses against the body with every record where it put it, that every
record it didn't touch is byte for byte its old self, and that every
record it did touch decodes again to exactly its new bytes. A record
whose ``tree`` was replaced counts as touched; a record whose ``name``
was replaced has the header rebuilt. Where every record of the table has
a name of its own (``Table.names_unique``), a new, cloned or renamed
record must have one too.

Adding or deleting a record renumbers the u32 ordinals to record
positions, which is what the u32 is on every base table measured
(``table_frame``). On a table whose ordinals are not positions (the DLC
copies) adding and deleting are refused; changing a record is not.
"""
from __future__ import annotations

import re
import struct
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar

from cdumm.engine.apply_progress import tick
from cdumm.semantic import pabgb_types
from cdumm.semantic.record_header import IndexEntry
from cdumm.semantic.table_frame import (
    ORDINAL_SIZE,
    Frame206,
    build_header_206,
    ordinals_are_positions,
    parse_header_206,
    patch_header_206,
)

__all__ = [
    "CodecError",
    "DecodeError",
    "Node",
    "PathError",
    "Record",
    "Table",
    "TableRefused",
    "copy_node",
    "decode_record",
    "decode_table",
    "decode_value",
    "default_node",
    "encode_record",
    "encode_table",
    "frame_table",
    "get",
    "get_value",
    "layout_fields",
    "list_append",
    "list_insert",
    "list_remove",
    "replace",
    "set_node",
    "set_value",
    "to_py",
]


# ── errors ──────────────────────────────────────────────────────────────


class CodecError(ValueError):
    """Anything this codec refuses to do."""


class DecodeError(CodecError):
    """Bytes that don't decode under the layout (truncated, a tag with no
    case, a count or length over the walker's caps, or a record whose
    fields don't end exactly where it does)."""


class NotThisTable(DecodeError):
    """Bytes no record of the layout's table holds, however it goes on: a
    tag with no case, or a count or length over the walker's caps."""


class TextRunsPast(DecodeError):
    """A string whose length runs past the end of the bytes given. ``at``
    is where its text starts in them: text that isn't text there says the
    record isn't one of the layout's table, wherever it ends."""

    def __init__(self, message: str, at: int) -> None:
        super().__init__(message)
        self.at = at


class PathError(CodecError):
    """A path that doesn't name a node of the tree."""


class TableRefused(CodecError):
    """A table this codec won't decode or encode, with the reason.

    ``key`` is the first record that failed, when one did.
    """

    def __init__(self, table: str, reason: str, key: int | None = None):
        self.table = table
        self.reason = reason
        self.key = key
        where = f"{table}: " if table else ""
        rec = f"record {key}: " if key is not None else ""
        super().__init__(f"{where}{rec}{reason}")


# ── plans: what a descriptor is, worked out once ───────────────────────

INT, FLOAT, BYTES, CSTRING, STRUCT, LIST, ARRAY, OPT, VARIANT, OPAQUE = \
    range(10)
KIND_NAMES = ("int", "float", "bytes", "cstring", "struct", "list",
              "array", "opt", "variant", "opaque")

_INTS = {"u8": ("<B", 1, False), "i8": ("<b", 1, True),
         "u16": ("<H", 2, False), "i16": ("<h", 2, True),
         "u32": ("<I", 4, False), "i32": ("<i", 4, True),
         "u64": ("<Q", 8, False), "i64": ("<q", 8, True)}
_FLOATS = {"f32": ("<f", 4), "f64": ("<d", 8)}
_DISC = {"u8": 1, "u16": 2, "u32": 4}

#: The caps ``consume_bytes`` puts on a string length and a list count.
_STR_CAP = 10_000_000
_COUNT_CAP = 10_000_000

_LOC_NAMES = ("category", "index", "text")
_LOC_DESCS = ("u8", "u64", "CString")

# A plan is a tuple, kind first:
#   (INT, fmt, width, signed)        (FLOAT, fmt, width)
#   (BYTES, n)                        (CSTRING,)
#   (STRUCT, names, descs, index)     (LIST, inner)
#   (ARRAY, inner, n)                 (OPT, names, ("u8", inner), index)
#   (VARIANT, names, disc, prefix_descs, cases, index)   (OPAQUE,)
# ``index`` maps a child name to its position.
_PLANS: dict[str, tuple] = {}


def clear_plan_cache() -> None:
    """Forget every worked-out descriptor (for tests that redefine a
    struct under a name already used)."""
    _PLANS.clear()
    _ZEROS.clear()


def _index(names: Sequence[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for i, n in enumerate(names):
        out.setdefault(n, i)
    return out


def _plan(desc: str) -> tuple:
    pl = _PLANS.get(desc)
    if pl is not None:
        return pl
    td = desc.strip()
    if td in _INTS:
        fmt, w, signed = _INTS[td]
        pl = (INT, fmt, w, signed)
    elif td in _FLOATS:
        fmt, w = _FLOATS[td]
        pl = (FLOAT, fmt, w)
    elif td == "CString":
        pl = (CSTRING,)
    elif td == "LocalizableString":
        pl = (STRUCT, _LOC_NAMES, _LOC_DESCS, _index(_LOC_NAMES))
    elif td.startswith("COptional<") and td.endswith(">"):
        names = ("flag", "value")
        pl = (OPT, names, ("u8", td[len("COptional<"):-1]), _index(names))
    elif td.startswith("CArray<") and td.endswith(">"):
        pl = (LIST, td[len("CArray<"):-1])
    elif td.startswith("[") and td.endswith("]") and ";" in td:
        inner, n = td[1:-1].split(";", 1)
        try:
            count = int(n.strip())
        except ValueError:
            pl = (OPAQUE,)
        else:
            inner = inner.strip()
            pl = (BYTES, count) if inner == "u8" else (ARRAY, inner, count)
    elif td in pabgb_types.SUBSTRUCT_DEFS:
        members = pabgb_types.SUBSTRUCT_DEFS[td]
        names = tuple(n for n, _d in members)
        pl = (STRUCT, names, tuple(d for _n, d in members), _index(names))
    elif td in pabgb_types.TAGGED_VARIANT_DEFS:
        v = pabgb_types.TAGGED_VARIANT_DEFS[td]
        disc = v["discriminator"]
        if disc not in _DISC:
            pl = (OPAQUE,)
        else:
            pre = list(v.get("fixed_prefix", ()))
            names = ("tag", *(n for n, _d in pre), "value")
            pl = (VARIANT, names, disc, tuple(d for _n, d in pre),
                  dict(v["variants"]), _index(names))
    else:
        pl = (OPAQUE,)
    if pl[0] != OPAQUE:
        # An opaque answer isn't kept: a compiled name (``2.07/s1068``)
        # asked about before ``build_layouts.builds()`` registers it
        # would otherwise stay opaque after it is registered.
        _PLANS[desc] = pl
    return pl


def _record_plan(fields: Sequence[tuple[str, str]]) -> tuple:
    names = tuple(n for n, _d in fields)
    return (STRUCT, names, tuple(d for _n, d in fields), _index(names))


RECORD_DESC = "<record>"


# ── nodes ───────────────────────────────────────────────────────────────

_UNSET = object()


class Node:
    """One decoded value. See the module docstring for the kinds.

    ``buf[start:end]`` are the bytes it was decoded from. ``dirty`` means
    it or something under it was changed since, so those bytes are no
    longer what it encodes to.
    """

    __slots__ = (
        "_val",
        "buf",
        "children",
        "desc",
        "dirty",
        "end",
        "parent",
        "plan",
        "start",
    )

    def __init__(self, desc: str, plan: tuple, buf: bytes, start: int,
                 parent: Node | None):
        self.desc = desc
        self.plan = plan
        self.buf = buf
        self.start = start
        self.end = start
        self.children: list[Node] | None = None
        self.parent = parent
        self.dirty = False
        self._val: Any = _UNSET

    # -- reading --------------------------------------------------------

    @property
    def kind(self) -> int:
        return self.plan[0]

    @property
    def kind_name(self) -> str:
        return KIND_NAMES[self.plan[0]]

    @property
    def names(self) -> tuple[str, ...]:
        """Child names of a struct, opt or variant (the ones present for
        opt and variant), else ``()``."""
        k = self.plan[0]
        if k == STRUCT:
            return self.plan[1]
        if k in (OPT, VARIANT):
            return self.plan[1][:len(self.children or ())]
        return ()

    @property
    def raw(self) -> bytes:
        """What this node encodes to now."""
        return self.encode()

    @property
    def value(self) -> Any:
        """A leaf's value: int, float, or bytes (``bytes`` and ``cstring``
        kinds). Composite nodes have none; see ``to_py``."""
        if self._val is not _UNSET:
            return self._val
        pl, b, s = self.plan, self.buf, self.start
        k = pl[0]
        if k == INT or k == FLOAT:
            v = struct.unpack_from(pl[1], b, s)[0]
        elif k == BYTES:
            v = bytes(b[s:self.end])
        elif k == CSTRING:
            v = bytes(b[s + 4:self.end])
        elif k == OPAQUE:
            v = bytes(b[s:self.end])
        else:
            raise CodecError(f"a {self.kind_name} node has no single "
                             f"value; use to_py()")
        self._val = v
        return v

    @property
    def text(self) -> str:
        """A cstring's bytes as UTF-8 (undecodable bytes replaced)."""
        if self.plan[0] != CSTRING:
            raise CodecError(f"a {self.kind_name} node isn't a string")
        return self.value.decode("utf-8", "replace")

    def child(self, name: str | int) -> Node:
        """The child called ``name``, or at position ``name`` (an int)."""
        ch = self.children
        if ch is None:
            raise PathError(f"a {self.kind_name} node has no children")
        if isinstance(name, int):
            try:
                return ch[name]
            except IndexError:
                raise PathError(f"no child {name} (it has {len(ch)})") \
                    from None
        k = self.plan[0]
        if k in (STRUCT, OPT, VARIANT):
            if name == "value" and k != STRUCT:
                if len(ch) == len(self.plan[1]):
                    return ch[-1]
                raise PathError(f"this {self.kind_name} holds no value")
            i = self.plan[-1].get(name)
            if i is not None and i < len(ch):
                return ch[i]
        raise PathError(f"no child named {name!r} in a {self.kind_name} "
                        f"({', '.join(self.names) or 'unnamed'})")

    def __len__(self) -> int:
        return len(self.children or ())

    def __repr__(self) -> str:
        if self.children is None:
            return f"<Node {self.kind_name} {self.desc} {self.value!r}>"
        return (f"<Node {self.kind_name} {self.desc} "
                f"{len(self.children)} children>")

    # -- writing --------------------------------------------------------

    def encode(self, *, fresh: bool = False) -> bytes:
        """This node's bytes. ``fresh`` rebuilds every node from its
        children and values instead of copying the bytes of nodes that
        didn't change (a full round trip of the encoder)."""
        out = bytearray()
        _enc(self, out, fresh)
        return bytes(out)

    def _touch(self) -> None:
        n: Node | None = self
        while n is not None and not n.dirty:
            n.dirty = True
            n = n.parent


# ── decoding ────────────────────────────────────────────────────────────


def _dec(desc: str, pl: tuple | None, buf: bytes, off: int, end: int,
         parent: Node | None) -> Node:
    if pl is None:
        pl = _PLANS.get(desc) or _plan(desc)
    n = Node(desc, pl, buf, off, parent)
    k = pl[0]
    if k == INT or k == FLOAT:
        e = off + pl[2]
        if e > end:
            raise DecodeError(f"{desc} at {off} runs past {end}")
        n.end = e
        return n
    if k == STRUCT:
        ch = []
        p = off
        for d in pl[2]:
            c = _dec(d, None, buf, p, end, n)
            ch.append(c)
            p = c.end
        n.children = ch
        n.end = p
        return n
    if k == CSTRING:
        if off + 4 > end:
            raise DecodeError(f"CString length at {off} runs past {end}")
        slen = struct.unpack_from("<I", buf, off)[0]
        if slen > _STR_CAP:
            raise NotThisTable(f"CString at {off} of {slen} bytes runs past "
                               f"{end}")
        if off + 4 + slen > end:
            raise TextRunsPast(f"CString at {off} of {slen} bytes runs past "
                               f"{end}", off + 4)
        n.end = off + 4 + slen
        return n
    if k == LIST:
        if off + 4 > end:
            raise DecodeError(f"{desc} count at {off} runs past {end}")
        count = struct.unpack_from("<I", buf, off)[0]
        if count > _COUNT_CAP:
            raise NotThisTable(f"{desc} at {off} counts {count}")
        inner = pl[1]
        ipl = _PLANS.get(inner) or _plan(inner)
        ch = []
        p = off + 4
        for _ in range(count):
            c = _dec(inner, ipl, buf, p, end, n)
            ch.append(c)
            p = c.end
        n.children = ch
        n.end = p
        return n
    if k == BYTES:
        e = off + pl[1]
        if e > end:
            raise DecodeError(f"{desc} at {off} runs past {end}")
        n.end = e
        return n
    if k == OPT:
        if off + 1 > end:
            raise DecodeError(f"{desc} flag at {off} runs past {end}")
        flag = _dec("u8", None, buf, off, end, n)
        ch = [flag]
        if buf[off] != 0:
            ch.append(_dec(pl[2][1], None, buf, off + 1, end, n))
        n.children = ch
        n.end = ch[-1].end
        return n
    if k == VARIANT:
        disc = pl[2]
        w = _DISC[disc]
        if off + w > end:
            raise DecodeError(f"{desc} tag at {off} runs past {end}")
        tag = _dec(disc, None, buf, off, end, n)
        ch = [tag]
        p = tag.end
        for d in pl[3]:
            c = _dec(d, None, buf, p, end, n)
            ch.append(c)
            p = c.end
        tv = int.from_bytes(buf[off:off + w], "little")
        case = pl[4].get(tv)
        if case is None:
            raise NotThisTable(f"{desc} at {off}: tag {tv} has no case")
        if case != "":
            c = _dec(case, None, buf, p, end, n)
            ch.append(c)
            p = c.end
        n.children = ch
        n.end = p
        return n
    if k == ARRAY:
        inner, count = pl[1], pl[2]
        ch = []
        p = off
        for _ in range(count):
            c = _dec(inner, None, buf, p, end, n)
            ch.append(c)
            p = c.end
        n.children = ch
        n.end = p
        return n
    # OPAQUE: whatever consume_bytes makes of it.
    used = pabgb_types.consume_bytes(desc, buf, off, end)
    if used is None:
        raise DecodeError(f"{desc} at {off}: the walker refuses it")
    n.end = off + used
    return n


def _decode_exact(desc: str, pl: tuple | None, buf: bytes, start: int,
                  end: int) -> Node:
    """Decode ``buf[start:end]`` as one ``desc`` that must use it all."""
    end = min(end, len(buf))
    try:
        n = _dec(desc, pl, buf, start, end, None)
    except RecursionError:
        raise DecodeError("nested deeper than Python's recursion limit "
                          "allows") from None
    if n.end != end:
        raise DecodeError(f"the fields end at {n.end - start} of "
                          f"{end - start} bytes")
    return n


def decode_record(fields: Any, payload: bytes) -> Node:
    """The payload of one record (the bytes after its key and u32) as a
    tree. ``fields`` is a ``TableSchema`` (its fields' names and
    ``type_descriptor``) or ``[(name, descriptor), ...]``. The fields must
    use the payload exactly, else ``DecodeError``."""
    return _decode_exact(RECORD_DESC, _record_plan(_fields_of(fields)),
                         bytes(payload), 0, len(payload))


def decode_value(desc: str, data: bytes) -> Node:
    """``data`` as one value of descriptor ``desc``, which must use it
    all."""
    return _decode_exact(desc, None, bytes(data), 0, len(data))


def _fields_of(fields: Any) -> list[tuple[str, str]]:
    got = getattr(fields, "fields", None)
    if got is not None:
        out = []
        for f in got:
            d = f.type_descriptor
            if not d:
                raise CodecError(f"field {f.name!r} has no type descriptor")
            out.append((f.name, d))
        return out
    return [(str(n), str(d)) for n, d in fields]


# ── encoding ────────────────────────────────────────────────────────────


def _enc(n: Node, out: bytearray, fresh: bool) -> None:
    pl = n.plan
    k = pl[0]
    if not (fresh or n.dirty) or k == OPAQUE:
        out += n.buf[n.start:n.end]
        return
    if k == INT:
        out += struct.pack(pl[1], n.value)
    elif k == FLOAT:
        if n._val is _UNSET:
            # A float that wasn't set keeps its bytes: packing a NaN
            # read back from a double could change its payload bits.
            out += n.buf[n.start:n.end]
        else:
            out += struct.pack(pl[1], n._val)
    elif k == BYTES:
        out += n.value
    elif k == CSTRING:
        v = n.value
        out += struct.pack("<I", len(v))
        out += v
    else:
        if k == LIST:
            out += struct.pack("<I", len(n.children))
        for c in n.children:
            _enc(c, out, fresh)


def encode_record(tree: Node, *, fresh: bool = False) -> bytes:
    """The payload bytes ``tree`` stands for now. Byte-exact for a tree
    nothing was changed in; ``fresh`` re-encodes every node (see
    ``Node.encode``)."""
    try:
        return tree.encode(fresh=fresh)
    except RecursionError:
        raise CodecError("nested deeper than Python's recursion limit "
                         "allows") from None


def to_py(n: Node) -> Any:
    """Plain Python for a node: leaves as their value, a struct as a dict
    by member name, a list or array as a list, an opt or variant as a
    dict of its children by name."""
    if n.children is None:
        return n.value
    if n.kind in (LIST, ARRAY):
        return [to_py(c) for c in n.children]
    return {name: to_py(c) for name, c in zip(n.names, n.children)}


# ── new values ──────────────────────────────────────────────────────────


#: descriptor -> its zero value's bytes (only ones that have one).
_ZEROS: dict[str, bytes] = {}


class _NoZero(CodecError):
    pass


def _zero(desc: str, busy: set[str]) -> bytes:
    got = _ZEROS.get(desc)
    if got is not None:
        return got
    if desc in busy:
        # A value of ``desc`` would have to hold another one: not this
        # way (a variant tries its next case).
        raise _NoZero(f"{desc}: no finite zero value")
    pl = _plan(desc)
    k = pl[0]
    if k in (INT, FLOAT):
        return bytes(pl[2])
    if k == BYTES:
        return bytes(pl[1])
    if k in (CSTRING, LIST):
        return bytes(4)
    if k == OPT:
        return b"\x00"
    if k == OPAQUE:
        raise _NoZero(f"{desc}: no zero value for a descriptor the codec "
                      f"can't read")
    busy.add(desc)
    try:
        if k == STRUCT:
            out = b"".join(_zero(d, busy) for d in pl[2])
        elif k == ARRAY:
            out = _zero(pl[1], busy) * pl[2]
        else:  # VARIANT
            cases = pl[4]
            if not cases:
                raise _NoZero(f"{desc} has no case to make a value of")
            pre = b"".join(_zero(d, busy) for d in pl[3])
            w = _DISC[pl[2]]
            out = None
            why = None
            # Tag 0 when it has a finite value, else the lowest tag that
            # has one (a condition node's tag 0 is a pair of nodes).
            for tag in sorted(cases, key=lambda t: (t != 0, t)):
                case = cases[tag]
                try:
                    tail = _zero(case, busy) if case else b""
                except _NoZero as exc:
                    why = exc
                    continue
                out = tag.to_bytes(w, "little") + pre + tail
                break
            if out is None:
                raise _NoZero(f"{desc}: no case has a finite zero value"
                              f" ({why})")
    finally:
        busy.discard(desc)
    if not busy:
        # Only a value worked out with nothing above it in progress is
        # the descriptor's own answer.
        _ZEROS[desc] = out
    return out


def _default_bytes(desc: str) -> bytes:
    try:
        return _zero(desc, set())
    except _NoZero as exc:
        raise CodecError(str(exc)) from None


def default_node(desc: str) -> Node:
    """A zero value of ``desc``: 0, empty strings and lists, absent
    optionals, and each variant at tag 0, or at its lowest tag whose case
    has a finite zero value when tag 0's doesn't (a value that would
    have to hold itself)."""
    return decode_value(desc, _default_bytes(desc))


def copy_node(n: Node) -> Node:
    """A detached copy of ``n`` (decoded again from its current bytes)."""
    data = n.encode()
    return _decode_exact(n.desc, n.plan, data, 0, len(data))


def _coerce(desc: str, plan: tuple, v: Any) -> Node:
    """``v`` as a detached node of ``desc``: a node of the same
    descriptor (copied), bytes of a whole value, or None for a zero
    value."""
    if v is None:
        return default_node(desc)
    if isinstance(v, Node):
        if v.desc != desc and v.plan != plan:
            raise CodecError(f"a {v.desc} node can't go where a {desc} is")
        data = v.encode()
        return _decode_exact(desc, plan, data, 0, len(data))
    if isinstance(v, (bytes, bytearray)):
        return _decode_exact(desc, plan, bytes(v), 0, len(v))
    raise CodecError(f"a {type(v).__name__} isn't a {desc} value; pass a "
                     f"Node, its bytes, or None")


# ── paths ───────────────────────────────────────────────────────────────

#: ``[i]``, or a name: ``.`` before it except at the very start. A name
#: is anything but ``.``, ``[``, ``]`` and white space.
_TOKEN = re.compile(r"\[(-?\d+)\]|(\.)?([^.\[\]\s]+)")
_POS = re.compile(r"#(\d+)")


def _parse_path(path: str) -> list[str | int]:
    out: list[str | int] = []
    pos = 0
    while pos < len(path):
        m = _TOKEN.match(path, pos)
        if m is None or (m.group(3) is not None
                         and (m.group(2) is None) != (pos == 0)):
            raise PathError(f"can't read path {path!r} at {pos}")
        if m.group(1) is not None:
            out.append(int(m.group(1)))
        else:
            name = m.group(3)
            pm = _POS.fullmatch(name)
            out.append(int(pm.group(1)) if pm else name)
        pos = m.end()
    if not out:
        raise PathError("empty path")
    return out


def get(tree: Node, path: str) -> Node:
    """The node ``path`` names under ``tree``."""
    n = tree
    for step in _parse_path(path):
        n = n.child(step)
    return n


def get_value(tree: Node, path: str) -> Any:
    """``to_py`` of the node ``path`` names."""
    return to_py(get(tree, path))


def _check_int(n: Node, v: Any) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise CodecError(f"{n.desc} takes a whole number, not "
                         f"{type(v).__name__}")
    w, signed = n.plan[2], n.plan[3]
    lo, hi = (-(1 << (8 * w - 1)), (1 << (8 * w - 1)) - 1) if signed \
        else (0, (1 << (8 * w)) - 1)
    if not lo <= v <= hi:
        raise CodecError(f"{v} doesn't fit a {n.desc}")
    return v


def set_value(tree: Node, path: str, value: Any) -> Node:
    """Set the node ``path`` names and return it.

    A leaf takes a value of its kind: an int in range, a float, ``bytes``
    of the same size for a blob, ``str`` (UTF-8) or ``bytes`` of any size
    for a cstring. A composite node is replaced (see ``replace``). An
    opt's ``flag`` and a variant's ``tag`` reshape their parent (see the
    module docstring)."""
    n = get(tree, path)
    k = n.kind
    if n.children is not None or k == OPAQUE:
        if k == OPAQUE:
            raise CodecError(f"{path}: an opaque {n.desc} can't be changed")
        return replace(tree, path, value)
    return set_node(n, value)


def set_node(n: Node, value: Any) -> Node:
    """``set_value`` on the leaf ``n`` itself (no path)."""
    k = n.kind
    if n.children is not None or k == OPAQUE:
        raise CodecError(f"a {n.kind_name} {n.desc} isn't a leaf")
    if k == INT:
        v = _check_int(n, value)
    elif k == FLOAT:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise CodecError(f"{n.desc} takes a number")
        v = float(value)
        struct.pack(n.plan[1], v)
    elif k == BYTES:
        if not isinstance(value, (bytes, bytearray)) \
                or len(value) != n.plan[1]:
            raise CodecError(f"{n.desc} takes exactly {n.plan[1]} bytes")
        v = bytes(value)
    else:  # CSTRING
        if isinstance(value, str):
            v = value.encode("utf-8")
        elif isinstance(value, (bytes, bytearray)):
            v = bytes(value)
        else:
            raise CodecError("a CString takes str or bytes")
        if len(v) > _STR_CAP:
            raise CodecError("string longer than the walker's cap")
    p = n.parent
    if p is not None and p.children and p.children[0] is n \
            and p.kind in (OPT, VARIANT):
        _reshape(p, n, v)
    n._val = v
    n._touch()
    return n


def _reshape(p: Node, head: Node, v: int) -> None:
    """``head`` (an opt's flag or a variant's tag) is about to become
    ``v``: add, keep or drop the payload to match."""
    # Everything that can fail happens before the tree is touched, so a
    # refused change leaves it exactly as it was.
    pl = p.plan
    if pl[0] == OPT:
        if v == 0:
            del p.children[1:]
        elif len(p.children) == 1:
            c = default_node(pl[2][1])
            c.parent = p
            p.children.append(c)
        return
    cases = pl[4]
    new = cases.get(v)
    if new is None:
        raise CodecError(f"{p.desc}: tag {v} has no case")
    old = cases.get(int(head.value))
    has_payload = len(p.children) == len(pl[1])
    if new == old:
        return
    c = default_node(new) if new != "" else None
    if has_payload:
        p.children.pop().parent = None
    if c is not None:
        c.parent = p
        p.children.append(c)


def _parent_slot(tree: Node, path: str) -> tuple[Node, int]:
    steps = _parse_path(path)
    n = tree
    for step in steps[:-1]:
        n = n.child(step)
    target = n.child(steps[-1])
    return n, next(i for i, c in enumerate(n.children) if c is target)


def replace(tree: Node, path: str, value: Any) -> Node:
    """Put ``value`` (a node of the same descriptor, its bytes, or None
    for a zero value) where ``path`` points, and return the new node.
    A variant's tag or an opt's flag can't be replaced this way: set
    their value."""
    parent, i = _parent_slot(tree, path)
    old = parent.children[i]
    if i == 0 and parent.kind in (OPT, VARIANT):
        raise CodecError(f"{path}: set the {parent.names[0]} instead")
    new = _coerce(old.desc, old.plan, value)
    new.parent = parent
    parent.children[i] = new
    parent._touch()
    return new


def _list_at(tree: Node, path: str) -> Node:
    n = get(tree, path)
    if n.kind != LIST:
        raise CodecError(f"{path} is a {n.kind_name}, not a list")
    return n


def list_insert(tree: Node, path: str, index: int, elem: Any = None
                ) -> Node:
    """Insert ``elem`` (a node of the element descriptor, its bytes, or
    None for a zero element) at ``index`` of the list at ``path``; the
    count is written again on encode. ``index`` goes from ``-len`` to
    ``len`` (the end), as for ``list.insert``; anything past that is
    refused, not clamped."""
    lst = _list_at(tree, path)
    inner = lst.plan[1]
    size = len(lst.children)
    if isinstance(index, bool) or not isinstance(index, int) \
            or not -size <= index <= size:
        raise PathError(f"{path} has no place {index!r} to insert at "
                        f"(it has {size})")
    if size >= _COUNT_CAP:
        raise CodecError("list at the walker's count cap")
    new = _coerce(inner, _plan(inner), elem)
    new.parent = lst
    lst.children.insert(index, new)
    lst._touch()
    return new


def list_append(tree: Node, path: str, elem: Any = None) -> Node:
    """``list_insert`` at the end."""
    lst = _list_at(tree, path)
    return list_insert(tree, path, len(lst.children), elem)


def list_remove(tree: Node, path: str, index: int) -> Node:
    """Remove and return element ``index`` of the list at ``path``."""
    lst = _list_at(tree, path)
    try:
        old = lst.children.pop(index)
    except IndexError:
        raise PathError(f"{path} has no element {index} "
                        f"(it has {len(lst.children)})") from None
    old.parent = None
    lst._touch()
    return old


# ── tables ──────────────────────────────────────────────────────────────


@dataclass(eq=False)
class Record:
    """One record of a ``Table``: its header entry, its u32, and its
    payload as a tree. ``span`` is ``(offset, size)`` of the record in the
    body it was decoded from (None for an added record).

    ``tree`` may be changed in place or replaced by another record tree
    (``decode_record`` of new bytes); ``name`` may be replaced too (the
    header is then rebuilt). In a table opened with ``frame_table`` a
    record's ``tree`` is None until ``Table.tree`` decodes it; such a
    record is unchanged and is written back from its span."""

    key: int
    name: bytes
    ordinal: int
    tree: Node | None
    span: tuple[int, int] | None = None
    _tree0: Node | None = field(default=None, init=False, repr=False)
    _name0: bytes | None = field(default=None, init=False, repr=False)
    #: how often any record got another name; a table's index of its names
    #: (``Table._check_name``) is made anew when this has moved
    renames: ClassVar[int] = 0

    def __post_init__(self) -> None:
        self._tree0 = self.tree
        self._name0 = self.name

    def __setattr__(self, name: str, value: Any) -> None:
        if name == "name" and "_name0" in self.__dict__:
            Record.renames += 1
        object.__setattr__(self, name, value)

    @property
    def changed(self) -> bool:
        """True when the payload has to be encoded from the tree: an
        added record, a replaced tree, or a change anywhere in it."""
        if self.span is None:
            return True
        if self.tree is None:
            return False
        return self.tree is not self._tree0 or self.tree.dirty

    @property
    def renamed(self) -> bool:
        return self.span is not None and self.name != self._name0


class Table:
    """A decoded 2.06+ table: ``records`` in body (offset) order."""

    def __init__(self, name: str, body: bytes, header: bytes,
                 frame: Frame206, fields: list[tuple[str, str]],
                 records: list[Record], header_order: list[int]):
        self.name = name
        self.body = body
        self.header = header
        self.frame = frame
        self.fields = fields
        self.records = records
        self.header_order = header_order
        self.ordinals_are_positions = ordinals_are_positions(body, frame)
        names = [r.name for r in records]
        #: Every record has a name of its own (true of 127 of the 133
        #: base tables of 2.07.03); then no two records may share one.
        self.names_unique = all(names) and len(set(names)) == len(names)
        self._plan = _record_plan(fields)
        self._reshaped = False
        #: records added to a DLC copy (``add_merged``)
        self.placed: dict[int, int] = {}
        #: ``number_kind`` answers by shape. They depend on the body the
        #: table was opened with only, so a caller may share one dict
        #: between tables opened on the same bytes.
        self._kinds: dict[tuple, str] = {}
        self._shares: dict[tuple, tuple[int, int]] = {}
        self._by_key: dict[int, Record] | None = None
        #: each record ``add_record`` and ``delete_record`` added or took
        #: out: (added, place in ``records``, place in ``header_order``,
        #: record), for ``undo_records``
        self.journal: list[tuple[bool, int, int, Record]] = []
        #: name -> record, and ``Record.renames`` when it was made
        self._by_name: dict[bytes, Record] | None = None
        self._names_at = -1
        #: How many records ``tree`` decoded (a lazy table's cost).
        self.decoded = 0

    def forget_index(self) -> None:
        """Make the indexes anew: ``records`` lost or moved a record."""
        self._by_key = self._by_name = None

    def undo_records(self, mark: int, reshaped: bool) -> None:
        """Take back the records added and deleted since ``journal`` was
        ``mark`` long, and set ``_reshaped`` back to ``reshaped``."""
        while len(self.journal) > mark:
            added, i, at, rec = self.journal.pop()
            if added:
                del self.records[i], self.header_order[at]
            else:
                self.records.insert(i, rec)
                self.header_order.insert(at, rec.key)
            self.forget_index()
        self._reshaped = reshaped

    def _index_added(self, rec: Record) -> None:
        """Keep both indexes right after ``rec`` went into ``records``:
        a mod that adds thousands of records would else have them made
        anew for each."""
        n = len(self.records) - 1
        if self._by_key is not None:
            if len(self._by_key) == n:
                self._by_key[rec.key] = rec
            else:
                self._by_key = None
        if self._by_name is not None:
            if len(self._by_name) == n:
                self._by_name[rec.name] = rec
            else:
                self._by_name = None

    def record(self, key: int) -> Record:
        idx = self._by_key
        if idx is None or len(idx) != len(self.records):
            idx = self._by_key = {r.key: r for r in self.records}
        r = idx.get(key)
        if r is None:
            raise KeyError(key)
        return r

    def has(self, key: int) -> bool:
        try:
            self.record(key)
        except KeyError:
            return False
        return True

    def tree(self, key: int) -> Node:
        """Record ``key``'s tree, decoded from the body on first use."""
        r = self.record(key)
        if r.tree is None:
            tick()
            so, ss = r.span
            ks = self.frame.key_size
            try:
                tree = _decode_exact(RECORD_DESC, self._plan, self.body,
                                     so + ks + ORDINAL_SIZE, so + ss)
            except DecodeError as exc:
                raise TableRefused(self.name, f"the layout doesn't read it: "
                                              f"{exc}", key) from None
            r.tree = tree
            r._tree0 = tree
            self.decoded += 1
        return r.tree

    def field_span(self, rec: Record, idx: int) -> tuple[int, int] | None:
        """``(offset, length)`` in ``body`` of top-level field ``idx`` of
        the record as it was opened, walking only the fields before it,
        or None when the walk fails."""
        if rec.span is None:
            return None
        so, ss = rec.span
        ks = self.frame.key_size
        p, end = so + ks + ORDINAL_SIZE, so + ss
        consume = pabgb_types.consume_bytes
        try:
            for i, (_n, d) in enumerate(self.fields):
                n = consume(d, self.body, p, end)
                if n is None:
                    return None
                if i == idx:
                    return p, n
                p += n
        except RecursionError:
            return None
        return None

    def vanilla_field(self, rec: Record, idx: int) -> Node | None:
        """Top-level field ``idx`` of ``rec`` as it was opened, decoded on
        its own (the record's other fields aren't), or None."""
        tick()
        loc = self.field_span(rec, idx)
        if loc is None:
            return None
        off, n = loc
        try:
            return _decode_exact(self.fields[idx][1], None, self.body, off,
                                 off + n)
        except DecodeError:
            return None

    def __iter__(self):
        return iter(self.records)

    def __len__(self) -> int:
        return len(self.records)

    # -- record ops -----------------------------------------------------

    def _may_reshape(self, what: str) -> None:
        if not self.ordinals_are_positions:
            raise TableRefused(
                self.name, f"can't {what} a record: the u32 after each key "
                           f"isn't the record's position in this table, and "
                           f"what it is instead isn't known")

    def add_record(self, key: int, name: bytes | str, payload: Any = None,
                   after: int | None = None) -> Record:
        """Add a record (``payload``: a tree, its bytes, or None for a zero
        record) after record ``after`` (body and header), or at the end."""
        self._may_reshape("add")
        if self.has(key):
            raise CodecError(f"{self.name}: key {key} is already in the "
                             f"table")
        if key < 0 or key >= 1 << (8 * self.frame.key_size):
            raise CodecError(f"key {key} doesn't fit "
                             f"{self.frame.key_size} bytes")
        if isinstance(name, str):
            name = name.encode("utf-8")
        self._check_name(bytes(name))
        if payload is None:
            tree = _decode_exact(RECORD_DESC, self._plan,
                                 b"".join(_default_bytes(d)
                                          for _n, d in self.fields), 0,
                                 10 ** 12)
        else:
            data = payload.encode() if isinstance(payload, Node) \
                else bytes(payload)
            tree = _decode_exact(RECORD_DESC, self._plan, data, 0, len(data))
        rec = Record(key, bytes(name), 0, tree, None)
        if after is None:
            i, at = len(self.records), len(self.header_order)
        else:
            src = self.record(after)
            i = at = self.header_order.index(after) + 1
            if i > len(self.records) or self.records[i - 1] is not src:
                # the header lists the records in another order
                i = self.records.index(src) + 1
        self.records.insert(i, rec)
        self.header_order.insert(at, key)
        self.journal.append((True, i, at, rec))
        self._index_added(rec)
        self._reshaped = True
        return rec

    def add_merged(self, src: Record, payload: bytes, ordinal: int
                   ) -> Record:
        """Add the base table's record ``src`` (``payload``: its fields'
        bytes) to this DLC copy, as number ``ordinal`` of the merged table
        (``merged_ordinal``), where the copy's records are in that order."""
        if self._reshaped or any(r.key == src.key or r.ordinal == ordinal
                                 for r in self.records) \
                or self.header_order != [r.key for r in self.records]:
            raise CodecError(f"{self.name}: record {src.key} can't be added")
        tree = _decode_exact(RECORD_DESC, self._plan, payload, 0,
                             len(payload))
        rec = Record(src.key, src.name, ordinal, tree, None)
        at = next((i for i, r in enumerate(self.records)
                   if r.ordinal > ordinal), len(self.records))
        self.records.insert(at, rec)
        self.header_order.insert(at, rec.key)
        self.forget_index()
        self.placed[rec.key] = ordinal
        return rec

    def _check_name(self, name: bytes, skip: Record | None = None) -> None:
        """Refuse ``name`` where every record's name is its own and
        ``name`` is empty or another record's."""
        if not self.names_unique:
            return
        if not name:
            raise CodecError(f"{self.name}: every record of this table has "
                             f"a name; give the record one")
        idx = self._by_name
        if idx is None or self._names_at != Record.renames \
                or len(idx) != len(self.records):
            idx = self._by_name = {r.name: r for r in self.records}
            self._names_at = Record.renames
        if len(idx) == len(self.records):
            got = idx.get(name)
            same = [got] if got is not None else []
        else:                           # two share a name already
            same = [r for r in self.records if r.name == name]
        for r in same:
            if r is not skip:
                raise CodecError(
                    f"{self.name}: record {r.key} is already called "
                    f"{name.decode('utf-8', 'replace')!r}, and no two "
                    f"records of this table share a name")

    def clone_record(self, src: int, key: int, name: bytes | str | None = None
                     ) -> Record:
        """A copy of record ``src`` as ``key``, right after it. ``name``
        is needed where every record has a name of its own
        (``names_unique``); elsewhere it defaults to the source's."""
        s = self.record(src)
        if name is None:
            if self.names_unique:
                raise CodecError(
                    f"{self.name}: every record of this table has a name of "
                    f"its own; give the copy of record {src} a new one")
            name = s.name
        return self.add_record(key, name, self.tree(src).encode(),
                               after=src)

    def number_kind(self, key: int, path: str) -> str:
        """What the game's own values say a 4- or 8-byte whole number at
        ``path`` (in record ``key``) is: ``"float"``, ``"blind"`` or
        ``"int"``, by ``format3_206``'s rule over every value at the same
        place (any list index, the same variant case) in every record the
        table was decoded with, 0 and all ones left out. ``"int"`` for
        any other node."""
        tree = self.tree(key)
        n = get(tree, path)
        if n.kind != INT or n.plan[2] not in (4, 8):
            return "int"
        steps = _shape_of(n, tree)
        got = self._kinds.get(steps)
        if got is None:
            from cdumm.engine.format3_206 import _kind
            seen, look = self.float_share(key, path)
            got = _kind(seen, look)
            self._kinds[steps] = got
        return got

    def float_share(self, key: int, path: str) -> tuple[int, int]:
        """``(seen, look)``: how many of the game's values at the place of
        ``path`` aren't 0 or all ones, and how many of those read as
        floats (``number_kind``'s count). ``(0, 0)`` for a node that
        isn't a 4- or 8-byte whole number."""
        tree = self.tree(key)
        n = get(tree, path)
        if n.kind != INT or n.plan[2] not in (4, 8):
            return 0, 0
        steps = _shape_of(n, tree)
        got = self._shares.get(steps)
        if got is None:
            from cdumm.engine.format3_206 import _value_looks_float
            w = n.plan[2]
            zero, ones = bytes(w), b"\xff" * w
            seen = look = 0
            for rec in self.records:
                if rec.span is None:
                    continue
                if rec.tree is not None and not rec.changed:
                    roots, rest = (rec.tree,), steps
                else:
                    # Only the one top-level field is decoded, from the
                    # bytes the table was opened with.
                    fnode = self.vanilla_field(rec, steps[0])
                    roots, rest = ((fnode,) if fnode is not None else ()), \
                        steps[1:]
                for root in roots:
                    for leaf in _walk_shape(root, rest):
                        if leaf.kind != INT or leaf.plan[2] != w:
                            continue
                        raw = leaf.buf[leaf.start:leaf.end]
                        if raw == zero or raw == ones:
                            continue
                        seen += 1
                        look += _value_looks_float(raw)
            got = self._shares[steps] = (seen, look)
        return got

    def set_value(self, key: int, path: str, value: Any) -> Node:
        """``set_value`` on record ``key``, with ``format3_206``'s
        refusals for whole numbers: a 4- or 8-byte field the game only
        ever holds 0 or -1 in (``"blind"``), or one whose values mostly
        read as floats, is not written, since the layout gives a width
        and not a number type. Writers go through this one; the module's
        ``set_value`` checks only that the number fits."""
        n = get(self.tree(key), path)
        if n.kind == INT and n.plan[2] in (4, 8):
            kind = self.number_kind(key, path)
            if kind == "blind":
                raise CodecError(
                    f"{self.name}: {path}: every record of the game's table "
                    f"holds 0 or all ones (-1) here, which read the same as "
                    f"whole numbers and as floating-point numbers, so the "
                    f"field's number type is unknown and a whole number "
                    f"written there could be the wrong encoding")
            if kind == "float":
                raise CodecError(
                    f"{self.name}: {path}: at least half of the game's "
                    f"values here read as floating-point numbers, and the "
                    f"layout gives only the width, so a whole number "
                    f"written there could be the wrong encoding")
        return set_value(self.tree(key), path, value)

    def delete_record(self, key: int) -> Record:
        self._may_reshape("delete")
        r = self.record(key)
        if len(self.records) == 1:
            raise CodecError(f"{self.name}: a table can't lose its last "
                             f"record")
        i, at = self.records.index(r), self.header_order.index(key)
        del self.records[i], self.header_order[at]
        self.journal.append((False, i, at, r))
        self.forget_index()
        self._reshaped = True
        return r

    def encode(self) -> tuple[bytes, bytes]:
        return encode_table(self)


def _shape_of(n: Node, root: Node) -> tuple:
    """Where ``n`` is under ``root``, with list indices left out: per
    step None (any element of a list or array), ``("v", tag)`` (a
    variant's value under that tag), or the child's position."""
    steps: list = []
    while n is not root:
        p = n.parent
        if p is None:
            raise CodecError("the node isn't in this tree")
        ch = p.children
        if p.kind in (LIST, ARRAY):
            steps.append(None)
            n = p
            continue
        i = next(j for j, c in enumerate(ch) if c is n)
        if p.kind == VARIANT and len(ch) == len(p.plan[1]) \
                and i == len(ch) - 1:
            steps.append(("v", int(ch[0].value)))
        else:
            steps.append(i)
        n = p
    return tuple(reversed(steps))


def _walk_shape(n: Node, steps: tuple, i: int = 0) -> Iterable[Node]:
    """Every node at ``steps`` (``_shape_of``) under ``n``."""
    if i == len(steps):
        yield n
        return
    ch = n.children
    if ch is None:
        return
    s = steps[i]
    if s is None:
        if n.kind in (LIST, ARRAY):
            for c in ch:
                yield from _walk_shape(c, steps, i + 1)
    elif isinstance(s, tuple):
        if n.kind == VARIANT and len(ch) == len(n.plan[1]) \
                and int(ch[0].value) == s[1]:
            yield from _walk_shape(ch[-1], steps, i + 1)
    elif n.kind not in (LIST, ARRAY) and s < len(ch) \
            and not (n.kind == VARIANT and s == len(n.plan[1]) - 1):
        yield from _walk_shape(ch[s], steps, i + 1)


def _header_order(header: bytes, frame: Frame206) -> list[int]:
    """The keys in the order the header lists them."""
    out, ks, p = [], frame.key_size, frame.count_width
    for _ in range(len(frame.entries)):
        out.append(int.from_bytes(header[p:p + ks], "little"))
        nlen = struct.unpack_from("<I", header, p + ks)[0]
        p += ks + 4 + nlen + 8
    return out


def decode_table(body: bytes, header: bytes, fields: Any,
                 key_size: int | None = None, *, table: str = "") -> Table:
    """Every record of a 2.06+ table, decoded. Refuses the table
    (``TableRefused``) when the pair doesn't frame as a 2.06 table or any
    record's payload doesn't decode to exactly its span."""
    body, header = bytes(body), bytes(header)
    flds = _fields_of(fields)
    frame = parse_header_206(header, body, key_size)
    if frame is None:
        raise TableRefused(table, "the .pabgh and .pabgb don't frame as a "
                                  "table of this game version"
                           + (f" with {key_size}-byte keys"
                              if key_size else ""))
    plan = _record_plan(flds)
    ks = frame.key_size
    records = []
    for e in frame.entries:
        start = e.offset + ks + ORDINAL_SIZE
        end = e.offset + e.size
        try:
            tree = _decode_exact(RECORD_DESC, plan, body, start, end)
        except DecodeError as exc:
            raise TableRefused(table, f"the layout doesn't read it: {exc}",
                               e.key) from None
        ordinal = struct.unpack_from("<I", body, e.offset + ks)[0]
        records.append(Record(e.key, e.name, ordinal, tree,
                              (e.offset, e.size)))
    return Table(table, body, header, frame, flds, records,
                 _header_order(header, frame))


def frame_table(body: bytes, header: bytes, fields: Any,
                key_size: int | None = None, *, table: str = "") -> Table:
    """A 2.06+ table framed but not decoded: every record's ``tree`` is
    None until ``Table.tree`` decodes it, so a change to a few records of
    a large table decodes only those. ``encode_table`` writes the records
    nobody decoded back from their spans and checks them like any other
    unchanged record. Refuses (``TableRefused``) a pair that doesn't frame
    as a 2.06 table; whether every record decodes is the caller's to
    check (``format3_206.open_table`` tiles every record)."""
    body, header = bytes(body), bytes(header)
    flds = _fields_of(fields)
    frame = parse_header_206(header, body, key_size)
    if frame is None:
        raise TableRefused(table, "the .pabgh and .pabgb don't frame as a "
                                  "table of this game version"
                           + (f" with {key_size}-byte keys"
                              if key_size else ""))
    ks = frame.key_size
    records = [Record(e.key, e.name,
                      struct.unpack_from("<I", body, e.offset + ks)[0], None,
                      (e.offset, e.size))
               for e in frame.entries]
    return Table(table, body, header, frame, flds, records,
                 _header_order(header, frame))


def merged_ordinal(base: Table, copy: Table, key: int) -> int:
    """The number the base table's record ``key`` has in the table the
    game makes of ``base`` and its DLC copy, for a copy that doesn't hold
    it.

    A base table's u32s count its records up. A DLC copy's don't: they
    are the places in both together. On game 2.07.03's ten copies measured
    (storeinfo, skill, iteminfo, characterinfo, gimmickinfo,
    interactioninfo, itemgroupinfo, missioninfo, uimaptextureinfo and
    dropsetinfo) they rise from record to record, and the numbers they
    leave out are exactly as many as the records only the base has; giving
    those to them in the base's order keeps the base's order, but for one
    run of 105 drop sets. So a record's number is known where the merged
    table then has the same base records before it as the base table; any
    other is refused."""
    nums = [r.ordinal for r in copy.records]
    held = {r.key for r in copy.records}
    mine = [r.key for r in base.records]
    only = [k for k in mine if k not in held]
    total = len(only) + len(nums)
    used = set(nums)
    free = [i for i in range(total) if i not in used]
    if key not in only or not base.ordinals_are_positions \
            or nums != sorted(used) or len(free) != len(only):
        raise CodecError(f"{copy.name}: the place of record {key} isn't "
                         f"known")
    at = dict(zip(only, free, strict=True))
    order = sorted([(r.ordinal, r.key) for r in copy.records]
                   + [(n, k) for k, n in at.items()])
    known = set(mine)
    before = [k for n, k in order if k in known and n < at[key]]
    if set(before) != set(mine[:mine.index(key)]):
        raise CodecError(f"{copy.name}: the copy has the records around "
                         f"{key} in another order, so its place isn't known")
    return at[key]


def encode_table(t: Table) -> tuple[bytes, bytes]:
    """``(body, header)`` of ``t`` as it is now. See the module docstring
    for what is checked before anything is returned."""
    ks = t.frame.key_size
    renumber = t._reshaped
    for r in t.records:
        if r.tree is None and r.span is not None:
            pass  # never decoded: written back from its span
        elif not isinstance(r.tree, Node) or r.tree.parent is not None \
                or r.tree.plan[1:3] != t._plan[1:3]:
            raise TableRefused(t.name, "the record's tree isn't a whole "
                                       "record of this table", r.key)
        if isinstance(r.name, str):
            r.name = r.name.encode("utf-8")
        if not isinstance(r.name, (bytes, bytearray)):
            raise TableRefused(t.name, "the record's name isn't bytes or "
                                       "str", r.key)
        r.name = bytes(r.name)
        if r.renamed:
            try:
                t._check_name(r.name, skip=r)
            except CodecError as exc:
                raise TableRefused(t.name, str(exc), r.key) from None
    rebuild = t._reshaped or bool(t.placed) or any(r.renamed for r in t.records)
    out = bytearray()
    entries: list[IndexEntry] = []
    payloads: dict[int, bytes] = {}
    for i, r in enumerate(t.records):
        if renumber:
            r.ordinal = i
        off = len(out)
        out += r.key.to_bytes(ks, "little")
        out += struct.pack("<I", r.ordinal)
        if r.changed:
            tick()
            payload = encode_record(r.tree)
            payloads[r.key] = payload
            out += payload
        else:
            so, ss = r.span
            out += t.body[so + ks + ORDINAL_SIZE:so + ss]
        entries.append(IndexEntry(r.key, r.name, off, len(out) - off))
    body = bytes(out)
    new_pos = {e.key: (e.offset, e.size) for e in entries}
    if not rebuild:
        header = patch_header_206(t.header, t.frame, new_pos)
        if header is None:
            raise TableRefused(t.name, "the .pabgh couldn't be patched")
    else:
        try:
            header = build_header_206(
                Frame206(t.frame.count_width, ks, tuple(entries)),
                header_order=tuple(t.header_order))
        except OverflowError:
            raise TableRefused(
                t.name, f"{len(entries)} records don't fit the header's "
                        f"{t.frame.count_width}-byte count") from None
    _check_encoded(t, body, header, entries, payloads)
    return body, header


def _check_encoded(t: Table, body: bytes, header: bytes,
                   entries: list[IndexEntry],
                   payloads: dict[int, bytes]) -> None:
    ks = t.frame.key_size
    fr = parse_header_206(header, body, ks)
    if fr is None or fr.count_width != t.frame.count_width \
            or fr.entries != tuple(entries):
        raise TableRefused(t.name, "the new .pabgh doesn't read back as the "
                                   "records just written")
    if _header_order(header, fr) != t.header_order:
        raise TableRefused(t.name, "the new .pabgh lists the records in a "
                                   "different order")
    for r, e in zip(t.records, entries):
        start, end = e.offset + ks + ORDINAL_SIZE, e.offset + e.size
        if struct.unpack_from("<I", body, e.offset + ks)[0] != r.ordinal:
            raise TableRefused(t.name, "ordinal not written", r.key)
        if not r.changed:
            so, ss = r.span
            if body[start:end] != t.body[so + ks + ORDINAL_SIZE:so + ss]:
                raise TableRefused(t.name, "an unchanged record changed",
                                   r.key)
            continue
        # A field nothing was changed in is written back as the bytes it was
        # decoded from, so only the others are decoded again.
        p = start
        for c in r.tree.children:
            if not c.dirty:
                p += c.end - c.start
                continue
            raw = c.encode()
            if body[p:p + len(raw)] != raw:
                raise TableRefused(t.name, "a changed field isn't where the "
                                           "record has it", r.key)
            try:
                again = _decode_exact(c.desc, None, body, p, p + len(raw))
            except DecodeError as exc:
                raise TableRefused(
                    t.name, f"the changed record doesn't decode again: {exc}",
                    r.key) from None
            if again.encode(fresh=True) != raw:
                raise TableRefused(t.name, "the changed record doesn't encode "
                                           "again to the same bytes", r.key)
            p += len(raw)
        if p != end or body[start:end] != payloads[r.key]:
            raise TableRefused(t.name, "the changed record isn't the bytes "
                                       "its fields make", r.key)


# ── layouts ─────────────────────────────────────────────────────────────


def layout_fields(table: str, build: str = "2.07", *, dlc: str | None = None
                  ) -> tuple[list[tuple[str, str]], int]:
    """``(fields, key_size)`` of ``table`` in the shipped ``build`` layout
    (``schemas/layouts/<build>.json``): the class's fields as
    ``(name, descriptor)``, as ``build_layouts`` compiles them. ``dlc``
    (``"dlc_01"``) takes the class from the build's ``dlc_tables``."""
    from cdumm.semantic.build_layouts import builds
    stem = table.lower()
    for b in builds():
        if b.build != build:
            continue
        pins = b.dlc_tables if dlc else b.tables
        t = pins.get(stem)
        if t is None:
            raise CodecError(f"the {build} layout has no "
                             f"{'DLC ' if dlc else ''}table {stem!r}")
        return list(b.fields[t.cls]), t.key_size
    raise CodecError(f"no shipped layout for build {build!r}")


def iter_paths(n: Node, prefix: str = "") -> Iterable[tuple[str, Node]]:
    """Every ``(path, node)`` under ``n``, depth first (for display and
    tests)."""
    if n.children is None:
        return
    if n.kind in (LIST, ARRAY):
        for i, c in enumerate(n.children):
            p = f"{prefix}[{i}]"
            yield p, c
            yield from iter_paths(c, p)
        return
    for name, c in zip(n.names, n.children):
        p = f"{prefix}.{name}" if prefix else name
        yield p, c
        yield from iter_paths(c, p)
