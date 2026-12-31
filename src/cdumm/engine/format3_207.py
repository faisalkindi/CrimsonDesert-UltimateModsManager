"""Format 3 intents on game 2.06+ tables, through the record codec.

Every intent of every mod on one listed table goes through
``build_table_207`` once, in mod order (``format3_apply`` reads mods
``ORDER BY priority DESC, id ASC``; the mod applied last wins a
conflicting set, as with the pre-2.06 whole-table writers).

The table is opened with ``table_lazy_206.open_lazy`` (the write
policy's pins, layout spec, framing and full tile), and only the records
an intent touches are decoded. A mod's path is resolved by
``table_names_207`` (layout names, DMM's snake_case, the old writers'
names, codec spellings). Ops:

* ``set`` at any depth, any width, strings of any length; ``null`` on an
  optional clears it; a dict sets the named members of a struct; a list
  replaces a list (kept elements keep their bytes, see ``_set_list``);
  ``{"$raw": "<hex>"}`` writes exactly those bytes into a whole
  fixed-width value named by its codec path (the byte-patch translator's
  form, ``_Run._apply_raw``: no alias, no record a mod added); a record
  given as bytes (``record_blob_207``) stands for how it differs from the
  game's own, element by element in a list (``_expand_blob``);
* ``add`` and ``scale`` on whole numbers;
* ``array_append``/``list_append``, ``list_extend``, ``list_union``,
  ``list_insert``, ``list_remove``, ``list_set``, ``list_merge``;
* ``clone_record``/``new_record`` (from a template) and
  ``delete_record`` on base tables (ordinals are positions);
* ``match`` selectors (top-level fields; ``$in`` and any-of lists);
* a numeric ``old`` is a precondition on the value being replaced, or,
  where a mod before this one changed that, on the game's own.

DLC copies (``<table>.dlc_01``): the game merges a DLC copy into its
table record by record when the DLC loads (a DLC record replaces the base
record of the same key, a DLC-only key is added; ``mergeKeyWithDLC`` in
the 2.07.03 executable, and every DLC copy's u32 after the key is the
record's position in that merged table). Given ``dlc_copies``,
``build_table_207`` routes an intent on a record only a DLC copy holds,
a store row or a new drop naming an item only a DLC copy of iteminfo
holds (of a list with others, those rows alone; a store or drop set the
copy doesn't hold goes into it with them), and a ``list_set``
or ``list_remove`` whose ``where`` has ``"dlc": true`` (a row only the
DLC copy of a record both hold has; an ``index`` there is a place in the
copy's list) to the DLC copy only (``routed``): the base build leaves it
out, the op log carries it (``"dlc": true``), and the DLC replay
(``replay_on``) applies it, checked there first.

A mod's ``[N]`` means element N of the list as vanilla plus that mod's
own earlier ops left it (the ledger), so one mod's inserts don't move
another mod's rows. Each intent is applied whole or not at all (an undo
log restores what it changed), and a refused intent is reported with
its reason; the rest still apply. A table hook (``table_hooks_207``)
keeps a table's own rules (storeinfo's buy/sell counts and row numbers).

The result is verified before it is returned: ``encode_table``'s checks
(the header re-parses, untouched records byte-identical, touched records
decode again to exactly their bytes), then ``verify_rebuild`` again over
the new bytes (keys, names, header order and ordinals, every touched
record tiling under the layout). Its shape:

* ``same_size``: nothing changed size and the header is unchanged.
  Changes are same-size replaces tagged ``F3_206_TAG``, exactly what
  ``format3_206.intents_to_changes_206`` gave for the intents it took
  (a whole top-level field per change), so the in-place route and every
  existing gate take them unchanged;
* ``rebuild``: one change per touched record in vanilla coordinates
  (or one whole-body change when records were added or deleted), plus
  the new header, tagged ``F3_206_REBUILD_TAG``. Only the runtime plugin
  route serves those; its gate derives the same bytes again
  (``runtime_apply.table_write_refusals``).

Every change carries ``_f3_206_ops``: the intents applied to that record
with the identities of the list elements they addressed, so the DLC
copy of the table can replay them (``replay_on``).
"""
from __future__ import annotations

import contextlib
import dataclasses
import functools
import gc
import logging
import math
import operator
import re
import struct
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

from cdumm.engine import condition_tree_207 as CT
from cdumm.engine import format3_206 as F
from cdumm.engine import format3_207_catalog as CAT
from cdumm.engine import lost_changes_207 as L
from cdumm.engine import match_207 as M
from cdumm.engine import raw_region_207 as RR
from cdumm.engine import record_blob_207 as B
from cdumm.engine import record_fields_207 as RF
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N
from cdumm.engine.apply_progress import tick
from cdumm.engine.format3_207_refs import REFS, Ref
from cdumm.engine.format3_handler import Format3Intent, Format3Validation
from cdumm.engine.table_lazy_206 import LazyTable, open_lazy
from cdumm.semantic.table_frame import (
    ORDINAL_SIZE,
    ordinals_are_positions,
    parse_header_206,
)

logger = logging.getLogger(__name__)

__all__ = ["F3_206_REBUILD_TAG", "REFS", "BatchIntent", "Ref",
           "TableResult", "build_table_207", "dry_run", "intent_from_json",
           "intent_to_json", "replay_on", "texts_of",
           "verify_rebuild"]

#: Changes that resize a game 2.06+ table carry this tag (CDUMM sets it;
#: the Apply strips it from every mod's own JSON).
F3_206_REBUILD_TAG = "_f3_206_rebuild"
OPS_KEY = "_f3_206_ops"
TABLE_KEY = "_f3_206_table"
#: ``{"$raw": "<hex>"}`` as a ``set`` value writes exactly those bytes into
#: a whole fixed-width value (``_Run._set_raw``).
RAW_KEY = "$raw"

#: ``{"$edits": [...]}``: what a record a mod gives as bytes changes
#: (``record_blob_207``), as the op log keeps it.
EDITS_KEY = "$edits"
#: What an op of the log adds to the string tables: ``[category, index,
#: text]`` each.
TEXTS_KEY = "texts"
#: In a logged clone block: the places in ``_list`` of the new drop set's
#: drops made ones of an item (``_Run._item_drops``). The parser never
#: takes it from a mod.
ITEM_DROPS_KEY = "item_drops"
#: The key of a ``clone`` block in the op log that holds the record a copy
#: was made from when only a DLC has it: ``{"dlc": name, "name": hex,
#: "record": hex}``, so a build again from the log needs no DLC. The parser
#: never sets it.
DLC_RECORD_KEY = "dlc_record"
#: In a logged clone block: the record kept the name the mod gave it, as
#: another had or asked for its mesh file's (``_by_mesh``). The log doesn't
#: hold an add that was refused or a name that was put right, so a build
#: again from it can't tell. The parser never sets it.
OWN_NAME_KEY = "own_name"
#: ``{"$types": {"2": [...]}}``: per slot of the record, the whole list of
#: its types as it was written (``EquipSlotHook.list_value``), as the op log
#: keeps it.
TYPES_KEY = "$types"


def is_raw(v: Any) -> bool:
    """``v`` is ``{"$raw": ...}`` and nothing else."""
    return isinstance(v, dict) and set(v) == {RAW_KEY}


def uses_raw(it: Format3Intent) -> bool:
    """True when ``it`` carries ``{"$raw": ...}`` (or ``{"$edits": ...}``
    or ``{"$types": ...}``, which only CDUMM writes in its own log)
    anywhere in ``new``, ``old``, or a clone's, match's or where's values:
    only CDUMM's byte-patch translator writes that form, so the Apply
    refuses it in a mod's own JSON."""
    def has(v: Any) -> bool:
        if isinstance(v, dict):
            return bool(v.keys() & {RAW_KEY, EDITS_KEY, TYPES_KEY}) \
                or any(has(x) for x in v.values())
        if isinstance(v, list):
            return any(has(x) for x in v)
        return False
    return any(has(v) for v in (it.new, it.old, it.clone, it.match,
                                it.where))


_APPEND_OPS = {"array_append", "list_append", "append"}
#: the ops that add elements and leave the others alone
_ADD_OPS = _APPEND_OPS | {"list_extend", "list_union", "list_insert",
                          "list_merge", "merge"}
_LIST_OPS = _APPEND_OPS | {"list_extend", "list_union", "list_insert",
                           "list_remove", "remove", "list_set",
                           "list_merge", "merge"}
_RECORD_OPS = {"clone_record", "new_record", "delete_record"}
#: a copy of the key of one drop of a set, in DMM's exports
_DROP_KEY = re.compile(r"_?list\[(\d+)\]\.(raw_at_120|variant\.lookup)")
#: one of an effect's six names in DMM's exports, and the number the game
#: holds there for none
_EFFECT_NAME = re.compile(r"\blookups_c\[\d+\]$")
_NO_NAME = 0xEAC5E173
_KNOWN_OPS = {"set", "add", "scale"} | _LIST_OPS | _RECORD_OPS


def _unverified(r: N.Resolved, game: str) -> str:
    """Why a name whose alias isn't verified isn't written."""
    told = [p for p in r.positional if p in r.why]
    if told:
        return "; ".join(f"{p!r} isn't written on {game}: {r.why[p]}"
                         for p in told)
    return (f"{', '.join(repr(p) for p in r.positional)} is known only by "
            f"its position, which hasn't been checked on {game} yet, so it "
            f"isn't written")


@dataclass(frozen=True)
class BatchIntent:
    mod_id: int
    mod_name: str
    seq: int
    intent: Format3Intent
    #: the DLC copies this change is for (None: every one that holds the
    #: record), for a ``match`` that picks a record in some copies only
    copies: tuple[str, ...] | None = None
    #: why the base table doesn't take it (a ``match`` that picks the
    #: record in a DLC copy only), else ''
    routed: str = ""
    #: the list a ``match`` looks into and the intent changes
    chain: str = ""

    @property
    def part(self) -> tuple[int, int, int, bool]:
        """Which part of a ``match`` this is: one record, in the base
        table (and its mirror) or in the DLC copies only."""
        return self.mod_id, self.seq, self.intent.key, bool(self.routed)
    #: from a table the mod ships whole (``whole_tables``)
    whole: bool = False
    #: one element of a ``[*]``: its index was counted here, not by the mod
    counted: bool = False
    #: a change worked out from the record's bytes a mod gives
    #: (``_expand_blob``), not one it gives by name
    from_bytes: bool = False


@dataclass
class TableResult:
    stem: str
    shape: str = "none"               # "same_size" | "rebuild" | "none"
    changes: list[dict] = field(default_factory=list)
    header_change: dict | None = None
    refused: list[tuple[BatchIntent, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    written: dict[int, int] = field(default_factory=dict)
    new_body: bytes = b""
    new_header: bytes = b""
    touched: set[int] = field(default_factory=set)
    record_ops: bool = False
    body_delta: int = 0
    #: keys of the records this build added (clone_record / new_record)
    added: set[int] = field(default_factory=set)
    #: (mod id, seq) -> (record key, why): intents written to the DLC
    #: copies only (``_Route``)
    routed: dict[tuple[int, int], tuple[int, str]] = field(
        default_factory=dict)
    #: the same for every record: (mod id, seq, record key, why); one
    #: ``match`` can be written to many of the DLC copies' records
    routes: list[tuple[int, int, int, str]] = field(default_factory=list)
    #: (mod name, place, entry, checks): the game's checks a mod's
    #: condition no longer has (``_Run.left_out_checks``)
    left_out: list[tuple[str, tuple, str, list[str]]] = \
        field(default_factory=list)
    #: the op log per record key (routed intents marked ``"dlc"``)
    ops: dict[int, list[dict]] = field(default_factory=dict)
    #: (mod id, seq) -> (target stem, key): intents refused for naming a
    #: record whose add was refused (the reference catalog)
    ref_hits: dict[tuple[int, int], tuple[str, int]] = \
        field(default_factory=dict)
    #: (mod id, seq) -> the member (catalog context) a ``ref_hits``
    #: refusal was judged at
    ref_ctx: dict[tuple[int, int], str] = field(default_factory=dict)
    #: value -> the members (catalog contexts) applied intents left it at
    #: that may name a record (``capture=True`` only): judged again when
    #: the value fails later
    ref_seen: dict[int, set[str]] = field(default_factory=dict)
    #: (record key, member, value, table): what the final-state audit
    #: (``AUDIT``) found naming a refused add
    audit_hits: list[tuple[int, str, int, str]] = \
        field(default_factory=list)
    #: the write policy whose catalog the build was checked with
    layouts: str | None = None
    #: (mod id, seq, record key) -> what a ``[*]`` came to on the base
    #: table, and on the DLC copies
    stars: dict[tuple[int, int, int], _Star] = field(default_factory=dict)
    #: The changes of a mod another mod took away (``lost_changes``)
    lost_told: set[tuple[int, int, int, int]] = field(default_factory=set)
    dlc_stars: dict[tuple[int, int, int], _Star] = \
        field(default_factory=dict)


#: Tests set this: every build walks the final tree of every record it
#: touched or added and keeps in ``TableResult.audit_hits`` each value
#: the reference check would refuse (there should be none).
AUDIT = False


@dataclass
class _CondLog:
    """A condition mods changed: where it is, the game's own nodes, and
    each change still in it (mod id, mod name, part, nodes), in order."""
    key: int
    holder: C.Node
    pos: int
    vanilla: bytes
    changes: list[tuple[int, str, tuple[str, ...], bytes]]


#: A shared field after a mod's changes: the mod, the field's bytes, and
#: what each element of its lists is (``lost_changes_207.tokens``)
_Step = tuple[int, bytes, list[L.Token]]


def _notes_only(work: Callable[..., Any]) -> Callable[..., Any]:
    """For what ``_Run`` does only to tell which mod's changes are lost: an
    error there costs these notes, never the mods' changes."""
    @functools.wraps(work)
    def safe(self: _Run, *args: Any, **kw: Any) -> Any:
        if self.no_losses:
            return []
        try:
            return work(self, *args, **kw)
        except Exception:
            logger.exception("%s: which mod's changes are lost can't be "
                             "told", self.lazy.stem)
            self.no_losses = True
            self.said_lost.clear()
            return []
    return safe


class _Refuse(Exception):
    """An intent that can't be applied, with the reason (shown to the
    user after ``<mod>: <entry>.<path>: ``)."""


class _NoneHere(_Refuse):
    """A ``[*]`` whose every element isn't the mod's to change."""


@dataclass
class _Star:
    """What a mod's ``[*]`` came to on one record: how many elements it
    picked, and how many of another mod's it left alone."""
    mod: str
    field: str
    where: dict | None
    name: str
    picked: int
    others: int
    table: str

    @property
    def what(self) -> str:
        return f"{self.field} where {M.shorten(self.where)}" if self.where \
            else self.field


class _Route(Exception):
    """An intent that belongs in the DLC copies of the table only (a
    record or a row only they hold, a store row or drop naming an item
    only the DLC has): the base build leaves it out and logs it for the
    replay."""

    def __init__(self, key: int, why: str, adds: bool = False):
        self.key = key
        self.why = why
        #: the copy doesn't hold the record, and gets it (``_Run.dlc_only``)
        self.adds = adds
        #: the elements a ``list_insert`` goes by (``_Run._identity``)
        self.ids: list = []
        #: the list the mod's change was for and the place its element has
        #: there in the mod's own numbering (``_Run._miss``)
        self.miss: tuple[C.Node, int] | None = None
        #: what to tell the user about it
        self.said = ""
        super().__init__(why)


class _NoCopy(_Refuse):
    """An element that belongs in the DLC's copy only, which can't get the
    record it is for (an in-place install writes no copy)."""


class _Split(Exception):
    """A list whose elements don't all belong in the base table: ``late``
    (place in the mod's list -> why) are the ones for the DLC's copy only,
    or, where that can't get them, for none. The change is made again
    without them (``_Run.apply``)."""

    def __init__(self, late: dict[int, _Route | _NoCopy]):
        self.late = late
        super().__init__()


# ── values ──────────────────────────────────────────────────────────────


_INT_FMT = {"u8": "<B", "i8": "<b", "u16": "<H", "i16": "<h", "u32": "<I",
            "i32": "<i", "u64": "<Q", "i64": "<q", "f32": "<f", "f64": "<d"}


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _fold(name: str) -> str:
    """A field name without case or underscores: a mod's
    ``drop_roll_count`` and the layout's ``_dropRollCount`` fold alike."""
    return name.replace("_", "").lower()


def _int_range(v: int, ntype: str) -> None:
    """Refuse ``v`` unless it is a value of the whole-number type
    ``ntype`` (``u32``, ``i8``, ...): a value out of range is never
    wrapped (200 in an i8 would be read back as -56)."""
    bits = int(ntype[1:])
    lo, hi = ((-(1 << (bits - 1)), (1 << (bits - 1)) - 1)
              if ntype.startswith("i") else (0, (1 << bits) - 1))
    if not lo <= v <= hi:
        raise _Refuse(f"{v} doesn't fit a {ntype} ({lo} to {hi})")


def _as_type(v: int, ntype: str | None, width: int) -> int | float:
    """The stored whole number ``v`` (as the codec reads it, unsigned
    for an unsigned layout type) read as ``ntype`` when that is a
    declared signed or floating-point type of the same width."""
    if ntype in ("f32", "f64") and int(ntype[1:]) == 8 * width:
        return struct.unpack(_INT_FMT[ntype], (v % (1 << 8 * width)).to_bytes(
            width, "little"))[0]
    if ntype and ntype.startswith("i") and ntype[1:].isdigit() \
            and int(ntype[1:]) == 8 * width and v >= 1 << (8 * width - 1):
        return v - (1 << (8 * width))
    return v


def _held(r: N.Resolved, old: Any) -> tuple[Any, str | None]:
    """What the game holds at ``r`` in the form a mod gives it in, so its
    ``old`` can be compared: a name's part of a fixed value (``view``), and
    the numbers of a ``transform``. With it ``f32`` when it is floats of
    4 bytes, which ``old`` is rounded to."""
    n = r.node
    if n.children is not None:
        return C.to_py(n), None
    got: Any = n.value
    nt = r.ntype
    if r.view is not None:
        raw = struct.pack(n.plan[1], got) if n.kind == C.INT else got
        nt = r.view.ntype
        got = struct.unpack_from(_INT_FMT[nt], raw, r.view.offset)[0]
    elif n.kind == C.CSTRING:
        got = got.decode("utf-8", "replace")
    elif n.kind == C.BYTES and isinstance(old, (list, tuple)) \
            and r.transform in ("f32list", "u32list"):
        nt = r.transform[:3]
        got = list(struct.unpack(f"<{len(got) // 4}{_INT_FMT[nt][-1]}", got))
        return got, nt
    elif n.kind == C.INT and nt in ("f32", "f64"):
        got = _as_type(got, nt, n.plan[2])
    elif n.kind == C.INT and r.transform == "f32bits" \
            and isinstance(old, float):
        got, nt = _as_type(got, "f32", n.plan[2]), "f32"
    if r.transform == "fixed24" and _is_int(got):
        got >>= 24
    if r.transform == "zero_flag":
        got = int(not got)
    return got, nt if isinstance(got, float) else None


def _other_sign(r: N.Resolved, v: int) -> int:
    """The whole number ``v`` of ``r`` as its bytes read with a sign when
    ``v`` has none, and without one when it is below 0."""
    if r.transform or r.view is None and r.node.kind != C.INT:
        return v
    bits = 8 * (r.view.width if r.view is not None else r.node.plan[2])
    return v + (1 << bits) if v < 0 else \
        v - (1 << bits) if v >> (bits - 1) else v


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _pack_float(v: Any, fmt: str) -> bytes:
    """``v`` as a float32 (``<f``) or float64 (``<d``). Refuses what
    isn't a number, NaN and infinity (no game value is one), and a number
    past the type's largest."""
    if not _num(v):
        raise _Refuse(f"{v!r} isn't a number")
    try:
        raw = struct.pack(fmt, float(v))
    except OverflowError:
        raise _Refuse(f"{v!r} is too large for a "
                      f"{8 * struct.calcsize(fmt)}-bit floating-point "
                      f"number") from None
    if not math.isfinite(float(v)):
        raise _Refuse(f"{v!r} isn't a number a field can hold")
    return raw


def _as_stored(v: Any, ntype: str | None) -> Any:
    """``v`` as a field of ``ntype`` reads it back: a number for a float32
    is rounded to one, so a mod's 1.08 is the stored 1.08. In a list or a
    ``{"$in": ...}`` each value is."""
    if ntype != "f32":
        return v
    if isinstance(v, dict):
        return {k: _as_stored(x, ntype) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_as_stored(x, ntype) for x in v]
    try:
        if isinstance(v, str) or _num(v):
            return struct.unpack("<f", struct.pack("<f", float(v)))[0]
    except (OverflowError, ValueError):
        pass                    # no float32 is that value
    return v


def _no_nan(v: Any) -> Any:
    """``v`` with None for each float that is no number, as JSON gives it:
    such a float isn't equal to itself."""
    if isinstance(v, (list, tuple)):
        return [_no_nan(x) for x in v]
    return None if isinstance(v, float) and math.isnan(v) else v


def _shown(v: Any, ntype: str | None) -> Any:
    """``v`` as a message gives it: a float32 as the shortest decimal
    that is stored as it (1.08, not 1.0800000429153442)."""
    if ntype != "f32" or not isinstance(v, float):
        return v
    got = _as_stored(v, ntype)
    return next((x for x in (float(f"{got:.{n}g}") for n in range(6, 10))
                 if _as_stored(x, ntype) == got), got)


def _zero_like(v: Any) -> bool:
    return v is None or v == 0 or v == [] or v == "" or v == {} \
        or v is False


#: the value every 2.07 record holds where a text hash has no text (see
#: table_aliases_207: ``_dropConditionString``, PrefabData's m5, ...)
EMPTY_HASH = 0xEAC5E173


def _bases(tree: C.Node):
    """A record's top-level fields with their byte offsets (filled in by
    ``_leaf_spans`` as it goes)."""
    off = 0
    for c in tree.children:
        yield c, off
        off += len(c.encode())


def _leaf_spans(node: C.Node, off: int, out: list, base: int | None = None
                ) -> bytes:
    """``node``'s bytes; appends ``(start, end, leaf)`` of every value
    without children below it, offsets from the record's payload start
    (``base``, or ``off`` when nested)."""
    if base is not None:
        off = base
    data = node.encode()
    if node.children is None:
        out.append((off, off + len(data), node))
        return data
    # a list's count (and any other head a node has) comes first
    pos = off + len(data) - sum(len(c.encode()) for c in node.children)
    for c in node.children:
        pos += len(_leaf_spans(c, pos, out))
    return data


def _derived_ok(js: dict, v: Any, spec: list) -> bool:
    """Whether ``v`` is ``js[src] / div`` exactly (``spec = [src, div]``)."""
    src, div = spec
    s = js.get(src)
    return _is_int(v) and _is_int(s) and v * div == s


def _flat_names(d: dict, pre: str = "") -> list[str]:
    out = []
    for k, v in d.items():
        if isinstance(v, dict):
            out += _flat_names(v, f"{pre}{k}.")
        else:
            out.append(f"{pre}{k}")
    return out


def _hexbytes(v: Any, size: int | None) -> bytes:
    if isinstance(v, (bytes, bytearray)):
        b = bytes(v)
    elif isinstance(v, str):
        try:
            b = bytes.fromhex(v.replace(" ", ""))
        except ValueError:
            raise _Refuse(f"{v!r} isn't hex bytes") from None
    elif isinstance(v, list) and all(_is_int(x) and 0 <= x < 256 for x in v):
        b = bytes(v)
    else:
        raise _Refuse(f"{v!r} isn't a byte string (give hex)")
    if size is not None and len(b) != size:
        raise _Refuse(f"the value is {len(b)} bytes and the field takes "
                      f"exactly {size}")
    return b


# ── the run ─────────────────────────────────────────────────────────────


@dataclass
class _Said:
    """What a mod gave one value, by name or in its record's bytes
    (``_Run._agree``)."""
    node: C.Node
    #: what it gave there, as the game keeps it, and the ``(offset,
    #: width)`` of the parts of it that it gave (None: all of it)
    data: bytes
    parts: frozenset[tuple[int, int]] | None
    by_bytes: bool
    name: str
    shown: str
    who: tuple[int, int]
    #: judged in this build (a replay is given what the base build judged)
    fresh: bool
    #: a list whose elements the bytes add, take out or move: held only
    #: against a set of the whole list
    order: bool = False

    def _same(self, now: bytes) -> bool:
        return now == self.data if self.parts is None else all(
            now[o:o + w] == self.data[o:o + w] for o, w in self.parts)

    def holds(self, now: bytes) -> bool:
        """Whether the bytes ``now`` are the value given here."""
        return self._same(now)

    def is_games(self) -> bool:
        """Whether that is only what the game itself has there."""
        n = self.node
        return self._same(n.buf[n.start:n.end])


@dataclass
class _Hand:
    """What one accepted change did at one place (``_Run._sign``)."""
    node: C.Node
    mod_id: int
    who: tuple[int, int]
    by_bytes: bool
    #: the change as a player reads it: ``list_remove of drops``
    what: str
    #: the bytes the game has there (None: the change put ``node`` there)
    base: bytes | None
    #: the ``(offset, width)`` of the parts it gave (None: all of it)
    parts: frozenset[tuple[int, int]] | None = None

    def stands(self) -> bool:
        """Whether what it gave is another value than the game's."""
        now = self.node.encode()
        if self.base is None or len(now) != len(self.base):
            return True
        return any(now[o:o + w] != self.base[o:o + w]
                   for o, w in self.parts or ((0, len(now)),))


@dataclass
class _Made:
    """A record as a mod's bytes give it (``_expand_blob``)."""
    who: tuple[int, int]
    #: field index -> (the game's own value, the bytes')
    fields: dict[int, tuple[C.Node, C.Node]]
    edits: list[B.Edit]
    #: id of a list of the bytes' -> (it, place of the game's element ->
    #: its place there)
    places: dict[int, tuple[C.Node, dict[int, int]]] = \
        dataclasses.field(default_factory=dict)


class _ListState:
    """The ledger of one list: its vanilla elements and each mod's view
    (vanilla plus that mod's own inserts and removes)."""

    __slots__ = ("added_by", "lst", "missing", "removed_by", "vanilla",
                 "views")

    def __init__(self, lst: C.Node):
        self.lst = lst
        self.vanilla = list(lst.children)
        self.views: dict[int, list[C.Node]] = {}
        self.removed_by: dict[int, str] = {}
        #: id(element) -> (mod_id, seq, n) for elements this batch added.
        self.added_by: dict[int, tuple[int, int, int]] = {}
        #: mod id -> the first place in its view where the mod has an
        #: element only the DLC's copy gets: from there on its numbers
        #: aren't this list's
        self.missing: dict[int, int] = {}

    def view(self, mod_id: int) -> list[C.Node]:
        v = self.views.get(mod_id)
        if v is None:
            v = self.views[mod_id] = list(self.vanilla)
        return v


def _wrapper(node: C.Node) -> C.Node | None:
    """The one scalar member of a one-member struct (the layout's
    ``{v: ...}`` wrappers), or None."""
    if node.kind == C.STRUCT and node.children is not None \
            and len(node.children) == 1 \
            and node.children[0].kind in (C.INT, C.FLOAT, C.BYTES,
                                          C.CSTRING):
        return node.children[0]
    return None


def _ones(node: C.Node) -> int:
    """All ones of whole number ``node``'s width."""
    return (1 << (8 * node.plan[2])) - 1


def _pos_of(lst: C.Node, elem: C.Node) -> int | None:
    for i, c in enumerate(lst.children):
        if c is elem:
            return i
    return None


def _index(nodes: list[C.Node], node: C.Node) -> int | None:
    return next((i for i, c in enumerate(nodes) if c is node), None)


def _nth(lst: C.Node, i: int) -> C.Node | None:
    """Element ``i`` of a list, None at its end."""
    return lst.children[i] if i < len(lst.children) else None


def _place(lst: C.Node, before: C.Node | None) -> int:
    """The place to put an element at so that it comes before ``before``
    (None: at the end)."""
    return len(lst.children) if before is None else _pos_of(lst, before)


def _was(node: C.Node) -> bytes:
    """The bytes the game (or the mod that added it) has for ``node``."""
    return bytes(node.buf[node.start:node.end])


def _down(node: C.Node, way: list[int]) -> C.Node | None:
    """What is at the child positions ``way`` under ``node``."""
    for i in way:
        if not 0 <= i < len(node.children or ()):
            return None
        node = node.children[i]
    return node


def _inside(node: C.Node | None, holder: C.Node) -> bool:
    while node is not None and node is not holder:
        node = node.parent
    return node is not None


def _up(node: C.Node) -> Iterable[C.Node]:
    """``node`` and what it is in, from the inside out."""
    n: C.Node | None = node
    while n is not None:
        yield n
        n = n.parent


def _is_flag(node: C.Node) -> bool:
    """Whether ``node`` says that, or which, value is beside it."""
    p = node.parent
    return p is not None and p.kind in (C.OPT, C.VARIANT) \
        and bool(p.children) and p.children[0] is node


def _in_bytes(bi: BatchIntent) -> bool:
    """Whether an intent is what a record given as bytes changes."""
    new = bi.intent.new
    return bi.from_bytes or isinstance(new, dict) and set(new) == {EDITS_KEY}


def _unexpected(exc: Exception) -> str:
    """Why a change that failed in a way CDUMM didn't foresee is left out.
    The other changes to the table stay."""
    logger.error("a table change failed", exc_info=exc)
    return (f"CDUMM couldn't make this change, because of a fault of its own "
            f"({type(exc).__name__}: {exc}). Please report it")


def _names(node: C.Node, way: list[int]) -> list[str]:
    """What the child positions ``way`` under ``node`` are called."""
    out = []
    for i in way:
        out.append(f"[{i}]" if node.kind in (C.LIST, C.ARRAY)
                   else node.names[i])
        node = node.children[i]
    return out


def _path_of(node: C.Node, root: C.Node) -> str:
    """The codec path of ``node`` under ``root`` (current positions)."""
    parts: list[str] = []
    n = node
    while n is not root:
        p = n.parent
        if p is None:
            raise C.CodecError("the node isn't in this record")
        i = next(j for j, c in enumerate(p.children) if c is n)
        if p.kind in (C.LIST, C.ARRAY):
            parts.append(f"[{i}]")
        else:
            parts.append(f".{p.names[i]}")
        n = p
    return "".join(reversed(parts)).lstrip(".")


#: more bytes than any value has: a change of the whole value
_WHOLE = 1 << 40

#: ``_around``: what new elements go before, where they go to the front
_FRONT = C.Node("", (), b"", 0, None)

#: what a no is written as where a yes is 0 (``zero_flag``) and the game's
#: record holds 0: what all but one of its other records hold
_FLAG_NO = 2


class _Flag:
    """The yes or no a mod gives by a ``zero_flag`` name, beside the
    number its place holds (``claim``): a yes is 0 there, a no any other."""

    def __init__(self, v: Any) -> None:
        self.v = v

    def __eq__(self, other: object) -> bool:
        return bool(self.v) == (bool(other.v) if isinstance(other, _Flag)
                                else other == 0)

    __hash__ = None  # type: ignore[assignment]

    def __repr__(self) -> str:
        return repr(self.v)


#: ``_check_refs``: a scope with no old value (judge every view)
_NEW = object()


def _one_name(a: str, b: str) -> bool:
    """Whether ``a`` and ``b`` are one name of one place: a list element's
    member is called ``DropSetInfo._list[].raw_40`` where the element is
    added and ``list[4].raw_40`` where it is changed later."""
    if a == b:
        return True
    ta, tb = (re.split(r"\[\d*\]", s) for s in (a, b))
    return len(ta) > 1 and ta[1:] == tb[1:]


def _leaf_as(leaf: C.Node, value: Any) -> C.Node:
    """A detached stand-in of ``leaf`` holding ``value`` (for its views)."""
    n = C.Node(leaf.desc, leaf.plan, b"", 0, None)
    n._val = value
    return n


def _covers(path: str, lname: str, member: str) -> bool:
    """Whether a write of codec ``path`` writes ``member`` of an element
    of list ``lname``: the whole list, a whole element, or a part of the
    element that holds the member."""
    m = re.fullmatch(re.escape(lname) + r"(?:\[\d+\])?(.*)", path)
    if m is None:
        return False
    rest = m.group(1)
    return rest == "" or f".{member}.".startswith(rest + ".")


def _raw_place(node: C.Node, top: C.Node, top_name: str) -> str:
    """Where ``node`` is under its top-level field ``top``, indices left
    out and each variant's case as ``@tag`` (a blob's layout depends on
    the cases above it): ``_buffLevelList[].m0[].m0@0@12``."""
    parts: list[str] = []
    n = node
    while n is not top:
        p = n.parent
        i = next(j for j, c in enumerate(p.children) if c is n)
        if p.kind in (C.LIST, C.ARRAY):
            parts.append("[]")
        elif p.kind == C.VARIANT:
            parts.append(f"@{int(p.children[0].value)}")
        else:
            parts.append(f".{p.names[i]}")
        n = p
    return top_name + "".join(reversed(parts))


class _Run:
    """One build of one table from a batch (or a replay on a DLC copy)."""

    def __init__(self, lazy: LazyTable, game: str, *,
                 item_keys: Callable[[], set[int] | None] | None = None,
                 dlc_keys: Callable[[], set[int]] | None = None,
                 replay: bool = False, dlc_route: bool = False,
                 failed: dict[str, dict[int, FailedAdd]] | None = None,
                 capture: bool = False,
                 live_in: Callable[[str, int], bool] | None = None,
                 live_any: Callable[[int], bool] | None = None,
                 add_keys: set[int] | None = None,
                 layouts: str | None = None,
                 new_in: Callable[[str, int], bool] | None = None):
        from cdumm.engine.table_hooks_207 import hook_for
        self.lazy = lazy
        self.T = lazy.table
        self.game = game
        self.hook = hook_for(lazy.stem.split(".", 1)[0])
        self.item_keys = item_keys or (lambda: None)
        #: items only a DLC copy of iteminfo holds (``item_keys.dlc_only``,
        #: when the caller gives it)
        self.dlc_items = getattr(item_keys, "dlc_only", None) \
            or (lambda: set())
        #: keys a DLC copy of the table also holds (records the base can't
        #: delete: the copy would keep them in play)
        self.dlc_keys = dlc_keys or (lambda: set())
        self.replay = replay
        #: route what belongs in the DLC copies only to them (``_Route``)
        self.dlc_route = dlc_route and not replay
        #: the names of the records of the table's DLC copies
        self.names_elsewhere: Callable[[], set[str]] = set
        #: the record a DLC copy of the table holds under a key, as
        #: ``DLC_RECORD_KEY`` logs it, or why there is none
        self.dlc_record: Callable[[int], dict | str] = \
            lambda key: f"no record has the source key {key}"
        #: why a record of the base table can't be added to the table's DLC
        #: copy, or None when it can
        self.dlc_place: Callable[[int], str | None] = \
            lambda key: "there is no DLC copy"
        #: (mod id, seq) -> what was put right of the new record it adds
        self.by_mesh: dict[tuple[int, int], list[tuple[str, str]]] = {}
        #: (mod id, seq) of new records that keep a name of their own, as
        #: another record has their mesh file's
        self.own_name: set[tuple[int, int]] = set()
        #: records a replay added to the DLC copy, copied from the base
        self.seeded: set[int] = set()
        #: (mod id, seq) -> (record key, why) of the routed intents
        self.routed: dict[tuple[int, int], tuple[int, str]] = {}
        self.routes: list[tuple[int, int, int, str]] = []
        self.later: list[tuple[BatchIntent, _Route]] = []
        #: which members of this table may name records of which table
        #: (the reference catalog of the write policy, None when no
        #: check was asked for), and the keys of every table whose every
        #: add in this Apply was refused: a value naming one is refused
        base = lazy.stem.split(".", 1)[0]
        self._base = base
        self.layouts = layouts if layouts is not None else (
            lazy.policy.game if lazy.policy is not None else None)
        self.cat = CAT.catalog_for(base, self.layouts) \
            if failed is not None else None
        self.failed = {t: d for t, d in (failed or {}).items() if d}
        self._failed_any: set[int] = set().union(*self.failed.values())
        #: is ``v`` a key of table ``T`` / of any table (its game table, a
        #: DLC copy, or added in this Apply); None: never (strict)
        self.live_in = live_in
        #: whether the player is known not to have the DLC
        #: (``live_in.no_dlc``, when the caller gives it)
        self.no_dlc = getattr(live_in, "no_dlc", False)
        self.live_any = live_any
        #: does a mod of this Apply add record ``v`` to table ``T``, which
        #: may be built after this one (the caller judges the table again
        #: when that add is refused)
        self.new_in = new_in or (lambda _t, _v: False)
        #: the keys this Apply's adds name (None: any value may fail)
        self.add_keys = add_keys
        self.capture = capture and self.cat is not None
        self.ref_hits: dict[tuple[int, int], tuple[str, int]] = {}
        self.ref_ctx: dict[tuple[int, int], str] = {}
        self.ref_seen: dict[int, set[str]] = {}
        self.audit_hits: list[tuple[int, str, int, str]] = []
        self.lists: dict[int, _ListState] = {}
        self.writers: dict[int, tuple[int, str, Any]] = {}
        #: the same by the bytes of the value each change wrote: (first,
        #: end, mod id, mod name, value), the last change last
        self.parts: dict[int, tuple[tuple[
            int, int, int, str, Any, bytes], ...]] = {}
        #: id of a value -> (it, the numbers in it that names wrote): each
        #: the (first, end) bytes that hold it, more than one where the
        #: value holds the number more than once
        self._numbers: dict[int, tuple[
            C.Node, set[frozenset[tuple[int, int]]]]] = {}
        #: (record key, mod id) -> what the mod changed there: id of a value
        #: or list -> (it, the bytes of it, or None for all of it)
        self._mine: dict[tuple[int, int], dict[int, tuple[
            C.Node, set[tuple[int, int]] | None]]] = {}
        self.notes: list[str] = []
        self.ops: dict[int, list[dict]] = {}
        self.touched: set[int] = set()
        self.record_ops = False
        self.deleted: dict[int, str] = {}
        self.added: dict[int, str] = {}
        #: top-level fields a top-level ``set`` named (key, field index):
        #: written as whole-field changes even when the value is the same,
        #: as ``intents_to_changes_206`` does.
        self.forced: dict[tuple[int, int], str] = {}
        self.labels: dict[tuple[int, int], str] = {}
        self.sources: dict[int, list[int]] = {}
        self.row_keys: set[int] = set()
        self.bis_by_key: dict[int, list[tuple[int, int]]] = {}
        self.hook_keys: set[int] = set()
        #: (slot, mod id) -> (name, value, (mod id, seq)): a value a mod
        #: wrote where two names or two copies meet (a view group, a
        #: drop's item key held twice, two names of one slot)
        self._claims: dict[tuple, tuple[str, Any, tuple[int, int]]] = {}
        #: the current intent's claims: slot -> [(name, value, (mod id, seq))]
        self._pending: dict[tuple, list[tuple]] = {}
        self._pending_text: list[tuple] = []
        #: why the words of a string (mod id, category, index, text) can't
        #: go to the string tables, or None when they can; not set: words
        #: aren't taken
        self.words: Callable[[int, int, int, str], str | None] | None = None
        #: the words taken, per intent
        #: (mod id, seq, record key): [category, index, text] each
        self.texts: dict[tuple[int, int, int | None], list[list]] = {}
        #: (mod id, seq) -> why: intents left out and built again without
        #: (two of a mod's intents give one value two values, ...)
        self.conflicts: dict[tuple[int, int], str] = {}
        #: LocalizableStrings whose text a name proven only as the text
        #: of the string's own index set: (node, (mod id, seq))
        self._text_is_index: list[tuple[C.Node, tuple[int, int], str]] = []
        #: id of a LocalizableString -> (the string, the last to write its
        #: index, the last to write its text, the mods that wrote its
        #: index)
        self._string_by: dict[int, list] = {}
        self._string_now: list[tuple[C.Node, int]] = []
        #: id of a record's tree -> its entries of ``_text_is_index``, of
        #: which the first ``_strings_seen`` are in it
        self._strings_in: dict[int, list[tuple[C.Node, str]]] = {}
        self._strings_seen = 0
        self._undo: list[tuple] = []
        #: the table's records as they were before the current intent, when
        #: it adds or deletes one (``_log_records``)
        self._undo_records: tuple | None = None
        # per intent
        self._bi: BatchIntent | None = None
        self._ids: list = []
        self._replay_ids: list | None = None
        self._added_n = 0
        self._created: dict[tuple, C.Node] = {}
        #: (a replay on the DLC's copy) id -> an element a whole list built
        #: there that is the base game's own in the base table
        self._games_like: dict[int, C.Node] = {}
        #: values an absent optional got in the current intent
        self._fresh: set[int] = set()
        #: struct the current intent made -> (it, its members given, the
        #: ``whole_only`` names given: shape, names)
        self._made_now: dict[int, tuple[C.Node, set[str], list]] = {}
        #: (mod id, seq, record key) -> why, for other mods' changes that go because
        #: the current intent takes the same place with a higher priority
        #: (``EquipSlotHook.after_op``)
        self.outdone: dict[tuple[int, int, int], str] = {}
        #: a list of types the current intent gives -> what is logged for it
        self._types_now: dict[int, dict] = {}
        #: a list being set whole -> how many elements it had: the new ones
        #: are built after those
        self._setting: dict[int, int] = {}
        #: of those, the structs a mod's object is being written into whole
        self._whole: set[int] = set()
        #: mod id -> the top-level names its intents use (``note_mods``)
        self._mod_fields: dict[int, set[str]] = {}
        #: building a record from its field list alone: nothing is left
        #: out, defaulted or given the benefit of the doubt
        self._strict = False
        #: what the op log records for the current intent when it isn't
        #: the intent as given (``log_new``)
        self._log_intent: Format3Intent | None = None
        self._notes_mark = 0
        #: mod id -> name, of the mods whose intents ran
        self._mod_names: dict[int, str] = {}
        #: (id of the holder, position) of a whole condition a mod
        #: changed, all or part of it
        self._trees: dict[tuple[int, int], _CondLog] = {}
        #: the notes about conditions two mods change
        self.cond_said: set[str] = set()
        #: mods with intents that aren't from a table shipped whole
        self._not_whole: set[int] = set()
        #: (record key, field name folded) -> [((mod id, seq), value)] of
        #: the batch's top-level number sets, in order (``note_sets``)
        self._later: dict[tuple[int, str], list[tuple[tuple[int, int],
                                                      Any]]] = {}
        self._pos: dict[tuple[int, int], int] = {}
        #: (mod name, kind, record key, detail) of what a build summarises
        #: in one note per mod and kind (``summaries``)
        self._sums: list[tuple[str, str, int, str, int]] = []
        #: (a replay on the DLC's copy) ids of the values the mods gave by
        #: name in the base table too, whose build has spoken about them
        self.base_named: set[int] = set()
        self._sums_mark = 0
        #: id of an entry of ``_sums`` -> (it, the new element it is about)
        self._sum_of: dict[int, tuple[tuple, C.Node]] = {}
        #: (mod id, seq, record key) -> what a ``[*]`` came to
        self.stars: dict[tuple[int, int, int], _Star] = {}
        #: for a ``where`` on a ``[*]``, which reads the elements as the
        #: mod sees them: id of a value -> (it, mod id -> the bytes that
        #: mod wrote in it by offset, or its whole text)
        self._own: dict[int, tuple[C.Node, dict[int, dict[int, int]
                                                | bytes]]] = {}
        self.keep_own = False
        #: (value, offset, width) of the parts the current intent wrote
        self._parts_now: list[tuple[C.Node, int, int]] = []
        #: ... and the same by number (``_numbers``)
        self._numbers_now: dict[int, set[frozenset[tuple[int, int]]]] = {}
        #: the two values that hold the item key it sets
        self._twin_now: tuple[C.Node, ...] = ()
        #: (record key, mod id) -> what the mod gave there, by name and in
        #: its record's bytes (``_agree``): (id of the value, by bytes) ->
        #: it. Kept for the mods in ``bytes_mods``, which give bytes
        self._said: dict[tuple[int, int],
                         dict[tuple[int, bool], _Said]] = {}
        self.bytes_mods: set[int] = set()
        #: The records more than one mod changes (``share``). Of each:
        #: (key, field index) -> the field after each mod's changes to it,
        #: the fields the mod now applied changed, and the parts (from, to)
        #: of the values that hold several, by descriptor
        self.shared: set[int] = set()
        #: working that out failed (``_notes_only``)
        self.no_losses = False
        self._steps: dict[tuple[int, int], list[_Step]] = {}
        self._pend: dict[tuple[int, int], None] = {}
        self._pend_mod: int | None = None
        self._views: dict[str, set[tuple[int, int]]] = {}
        #: the mod that adds a record, whose changes come after it whatever
        #: the priority, and the changes (key, mod id) whose losses the
        #: notes made now aren't shown for
        self._adder: dict[int, int] = {}
        self.unheard: set[tuple[int, int]] = set()
        #: (key, a condition's bytes) -> the mods that changed parts of it
        self._merged: dict[tuple[int, bytes], set[int]] = {}
        #: (key, field index) -> (mod id, place, the bytes before, after) of each
        #: number of it a mod adds to or scales
        self._built: dict[tuple[int, int],
                          tuple[tuple[int, tuple, bytes, bytes], ...]] = {}
        #: (key, field index, the winning mod or None: any, the losing one)
        #: -> the places (steps down, from, to) of the losses another note
        #: tells, and those of which one tells all
        self._told: dict[tuple[int, int, int | None, int],
                         tuple[tuple[tuple, int, int], ...]] = {}
        self._told_all: dict[tuple[int, int, int, int], bool] = {}
        self._key_of: Callable[[int, C.Node], B.KeyOf] | None = None
        #: (mod name, key) of the losses ``lost_changes`` found
        self.said_lost: set[tuple[str, int]] = set()
        #: the same for the current intent: what its bytes, or a row given
        #: whole, set, and the lists it sets whole
        self._said_now: list[_Said] = []
        self._whole_now: list[C.Node] = []
        #: id -> an element the current change's bytes put in another place
        self._lifted: dict[int, C.Node] = {}
        #: id of what the current intent took out -> (it, where it was,
        #: what stands in its place now)
        self._swaps: dict[int, tuple[C.Node, str, list[C.Node]]] = {}
        #: id of an element of the game's that a mod's bytes took out ->
        #: the one they put in its place, and what the current intent adds
        self._stands: dict[int, C.Node] = {}
        self._stands_now: dict[int, C.Node] = {}
        #: the other way round: id of the new element -> (it, id of the
        #: game's it stands for; None in a replay, which is told)
        self._stands_for: dict[int, tuple[C.Node, int | None]] = {}
        self._stands_for_now: dict[int, tuple[C.Node, int | None]] = {}
        #: Whose each change is, for a table a mod gives records of as
        #: bytes (``_sign``): id of a value -> the changes it holds now;
        #: of a list -> the elements taken out of it; of an element ->
        #: the change that took it out, and the one that moved it
        self._hands: dict[int, list[_Hand]] = {}
        self._cuts: dict[int, list[_Hand]] = {}
        self._takers: dict[int, _Hand] = {}
        self._movers: dict[int, _Hand] = {}
        #: id of an element a whole list built anew -> the one that is that
        #: element now, and the other way round (``_link``)
        self._now_is: dict[int, C.Node] = {}
        self._was_it: dict[int, C.Node] = {}
        #: id of a part that can be missing -> the change that emptied it
        self._emptied: dict[int, _Hand] = {}
        #: (record key, mod id) -> [(place in the game's record, the bytes
        #: there before or None for an element's place in its list, a
        #: change of another mod's there)] the mod's changes by name took
        #: away without a note (``_quiet_losses``)
        self._quiet: dict[tuple[int, int], list[
            tuple[tuple[int, ...], bytes | None, _Hand]]] = {}
        #: the records a mod gives as bytes -> [(mod id, its fields after
        #: the last change of that mod's in a row)] (``_unsay``)
        self._stood: dict[int, list[tuple[int, list[bytes]]]] = {}
        #: the notes of a loss: (note, record key, which of the record's
        #: ``_stood`` is after it, the fields changed)
        self._losses: list[tuple[str, int, int, set[int]]] = []
        #: (mod id, list, element, path) of each element a mod's own bytes
        #: keep, where a change of its own by name takes it out
        self._kept: list[tuple[int, C.Node, C.Node, str]] = []
        #: (an element, the one the current intent built from it)
        self._copied_now: list[tuple[C.Node, C.Node]] = []
        #: (record key, mod id) -> the bytes it gave for the record
        self._made: dict[tuple[int, int], list[_Made]] = {}
        #: the places of the current intent's list whose elements don't
        #: belong in the base table (``_Split``)
        self._late: dict[int, _Route | _NoCopy] = {}
        #: elements of a build that was made again: kept, so that no new
        #: one gets the ``id`` the ledgers know them by
        self._gone: list[C.Node] = []
        #: a replay's: store key -> the items its restore rows name in the
        #: finished base table, where that isn't what the game's do
        self.base_marks: dict[int, list[int]] = {}
        #: id -> element a mod's bytes put into a list
        self._bytes_put: dict[int, C.Node] = {}
        #: (mod id, seq, record key) -> elements added so far: a record
        #: given as bytes is several intents of one number
        self._added_by_now: dict[tuple, int] = {}
        #: a replay's: the base game's own table (``_held_already``)
        self._base_games: C.Table | None = None
        #: a replay of a change the base build didn't check on this copy
        self.first_look = False
        #: (record key, top-level field index) -> [(batch position, mod
        #: id, codec path)] of the intents that wrote it, in order
        self.top_touch: dict[tuple[int, int],
                             list[tuple[int, int, str]]] = {}
        self._touch_now: list[tuple[int, int, str]] = []
        #: (list field, count field, path, value) of each list whose
        #: elements hold one value once it has several of them or a count
        #: (``fill`` of ``new_elements`` in table_aliases_207)
        self._fills: list[tuple[int, int, str, int]] = []
        #: shape of a plain list's elements -> their number type
        #: (``elements`` in table_aliases_207)
        self._elem_types: dict[str, str] = N._class_aliases(
            lazy.layout, lazy.cls).get("elements", {})
        names = lazy.field_names()
        for shape, spec in N.new_element_specs(lazy.layout,
                                               lazy.cls).items():
            lname = shape.split(".", 1)[-1]
            if "fill" in spec and "count_field" in spec \
                    and lname.endswith("[]") and lname[:-2] in names:
                self._fills.append((names.index(lname[:-2]),
                                    names.index(spec["count_field"]),
                                    *spec["fill"]))
        #: id -> (number, the mod's name for it) the current intent wrote
        #: by name, and id -> (number, mod id) of the applied ones; both
        #: only on a table with ``_fills``
        self._named_now: dict[int, tuple[C.Node, str]] = {}
        self._named: dict[int, tuple[C.Node, int]] = {}

    def log_new(self, given: Any, applied: Any) -> None:
        """Log ``applied`` as the current intent's value in place of
        ``given`` (the value as the mod gave it), so a build again from
        the op log gives the same result without the checks that left
        part of ``given`` out. Refused when ``given`` isn't the intent's
        own value."""
        it = self._log_intent or self._bi.intent
        if it.new is not given:
            raise _Refuse("part of the value was left out, and CDUMM can't "
                          "record which part for this intent")
        self._log_intent = dataclasses.replace(it, new=applied)

    def log_inside(self, given: Any, applied: dict) -> None:
        """``log_new`` for a value anywhere in what the intent gives, a
        clone's patches included: ``applied`` is logged in its place."""
        def swap(v: Any) -> Any:
            if v is given:
                return applied
            if isinstance(v, list):
                new: Any = [swap(x) for x in v]
                same = all(map(operator.is_, new, v))
            elif isinstance(v, dict) and TYPES_KEY not in v:
                new = {k: swap(x) for k, x in v.items()}
                same = all(new[k] is x for k, x in v.items())
            else:
                return v
            return v if same else new   # (another call finds its own value)
        was = self._log_intent or self._bi.intent
        it = dataclasses.replace(was, new=swap(was.new),
                                 clone=swap(was.clone))
        if it.new is was.new and it.clone is was.clone:
            raise _Refuse("the value was written with more than the mod "
                          "gives, and CDUMM can't record that for this "
                          "intent")
        self._log_intent = it

    def log_part(self, given: Any, applied: Any) -> None:
        """``log_new`` for one element of the intent's value: ``applied``
        is logged where the value holds ``given``."""
        def swap(v: Any) -> Any:
            if v is given:
                return applied
            if isinstance(v, list):
                return [swap(x) for x in v]
            return v
        it = self._log_intent or self._bi.intent
        self._log_intent = dataclasses.replace(it, new=swap(it.new))

    # -- undo -----------------------------------------------------------

    def _log_kids(self, n: C.Node) -> None:
        self._undo.append(("kids", n, list(n.children)))

    def _log_val(self, n: C.Node) -> None:
        self._undo.append(("val", n, n.value))

    def _log_view(self, view: list) -> None:
        self._undo.append(("view", view, list(view)))

    def _put(self, into: dict, k: Any, v: Any) -> None:
        """``into[k] = v`` for a ledger a refused change leaves as it was."""
        self._undo.append(("put", into, (k, into.get(k))))
        into[k] = v

    def _miss(self, lst: C.Node, at: int | None) -> None:
        """The current mod has an element at place ``at`` of its view of
        ``lst`` that only the DLC's copy gets (None: none any more)."""
        st, me = self._state(lst), self._bi.mod_id
        if at is None and me not in st.missing:
            return
        self._undo.append(("miss", st, dict(st.missing)))
        if at is None:
            del st.missing[me]
        else:
            st.missing[me] = min(at, st.missing.get(me, at))

    def _known_place(self, st: _ListState, i: int, end: int | None = None,
                     bi: BatchIntent | None = None) -> None:
        """Refuse index ``i`` of the current mod (``bi``'s) when the element it counts
        to isn't told by this list: at or after one only the DLC's copy
        gets (``end``: a place to insert at, which may be right before
        it)."""
        bi = bi or self._bi
        at = st.missing.get(bi.mod_id)
        if at is None or bi.counted or 0 <= i < at \
                or end is not None and i == at:
            return
        raise _Refuse(
            f"element {i} can't be told in the base game's list: this mod "
            f"also gives the list elements that go into the DLC's copy only, "
            f"from place {at} on. Pick the element by its values ('where'), "
            f"or change it before those are added")

    def _log_records(self) -> None:
        T = self.T
        self._undo_records = (len(T.journal), T._reshaped, self.record_ops,
                              len(self.added))

    def _rollback(self) -> None:
        if self._undo_records is not None:
            # an add refused at any point leaves no record behind: neither
            # in the table nor among the added keys other tables may name
            T = self.T
            mark, reshaped, self.record_ops, n_added = self._undo_records
            T.undo_records(mark, reshaped)
            while len(self.added) > n_added:
                self.added.popitem()
            self._undo_records = None
        del self.notes[self._notes_mark:]
        del self._sums[self._sums_mark:]
        while self._undo:
            kind, n, old = self._undo.pop()
            if kind == "val":
                n._val = old
                n._touch()
            elif kind == "view":
                n[:] = old
            elif kind == "miss":
                n.missing = old
            elif kind == "put":
                k, v = old
                if v is None:
                    del n[k]
                else:
                    n[k] = v
            elif kind == "tree":
                if old is None:
                    del self._trees[n]
                else:
                    self._trees[n] = old
            else:
                n.children[:] = old
                for c in old:
                    c.parent = n
                n._touch()

    def settle_texts(self, routed: Iterable[tuple[int, int]] | None = None
                     ) -> None:
        """What the batch left as the text of a string (``default``).

        A record holds a string as a category, an index and the index
        once more as text; the words are in the string tables, under the
        index. That holds on every item name and description, all 478
        interaction names and all 360 pattern texts of 2.07.03. Mods write
        the words into the record, as DMM shows them there. So the record
        gets the index, and the words go to the string table of the
        category (``texts``), if ``words`` says they can: the one without
        the other would show a number. A record without a string has index
        0 and no text.

        ``routed``: on a DLC copy, the changes made there only. The base
        build judged the others: their words are taken as they are."""
        todo = list(self._text_is_index)
        if routed is not None:
            routed = set(routed)
            todo.sort(key=lambda t: t[1] in routed)
        #: (mod id, index) -> its text
        said = {(m[0], i): t for m, got in self.texts.items()
                for _c, i, t in got}
        keys = {id(r.tree): r.key for r in self.T.records
                if r.tree is not None} if todo else {}
        for loc, me, name in todo:
            _loc, by_index, by_text, gave = self._string_by.get(
                id(loc), (loc, None, None, ()))
            if by_text not in (None, me):
                continue            # the last to write it answers for it
            text = loc.children[2].value
            text = text.decode("utf-8", "replace") \
                if isinstance(text, (bytes, bytearray)) else str(text)
            cat, idx = (int(c.value) for c in loc.children[:2])
            judged = routed is None or me in routed
            if idx == 0:
                # no string: category 0, index 0 and an empty text, on all
                # 67,272 of game 2.07.03's that have no index
                if text or cat:
                    self.conflicts.setdefault(me, (
                        f"{name}: a string with index 0 is how {self.game} "
                        f"says \"no text\", and it has category 0 and the "
                        f"text '' then, not category {cat} and {text!r}"))
                continue
            if text == str(idx):
                continue
            if by_index is not None and by_index[0] != me[0]:
                # The words were for another index than the one that is
                # there now, which another mod gives.
                if me[0] not in gave and judged:
                    self.conflicts.setdefault(me, (
                        f"{name}: the words {text!r} need an index of their "
                        f"own, and the index {idx} is another mod's "
                        f"('{self._mod_names.get(by_index[0], '')}')"))
                else:
                    self.set_leaf(loc.children[2], str(idx).encode())
                continue
            if judged and (not text.strip() or text.strip().isdigit()
                           or not (self.replay or self.words)):
                self.conflicts.setdefault(me, (
                    f"{name} is proven only as the text of the string's own "
                    f"index (on {self.game} every item's name and "
                    f"description text is str(index), and the shown words "
                    f"come from the string table), and {text!r} isn't "
                    f"str({idx})"))
                continue
            why = self.words(me[0], cat, idx, text) \
                if judged and self.words else None
            had = said.get((me[0], idx), text)
            if had != text and judged:
                why = why or (f"the mod gives the string {idx} two texts, "
                              f"{had!r} and {text!r}")
            if why:
                self.conflicts.setdefault(me, f"{name}: {why}")
                continue
            said[(me[0], idx)] = text
            self.set_leaf(loc.children[2], str(idx).encode())
            got = self.texts.setdefault((*me, keys.get(id(_root(loc)))), [])
            if [cat, idx, text] not in got:
                got.append([cat, idx, text])

    def _words_of_copy(self, src: int, key: int) -> None:
        """Record ``key`` was just copied from ``src``: the words a mod
        gave ``src`` are in the copy too, so the copy answers for its
        own (``settle_texts``)."""
        if src not in self.added:
            return
        top = self.T.tree(src)
        for loc, _me, name in self._text_is_index[self._strings_seen:]:
            self._strings_in.setdefault(id(_root(loc)), []).append(
                (loc, name))
        self._strings_seen = len(self._text_is_index)
        for loc, name in self._strings_in.get(id(top), ()):
            steps, n = [], loc
            while n.parent is not None:
                steps.append(next((i for i, c in enumerate(n.parent.children)
                                   if c is n), None))
                n = n.parent
            if n is not top or None in steps:
                continue
            for i in reversed(steps):
                n = self.T.tree(key) if n is top else n
                n = n.children[i]
            self._pending_text.append(
                (n, (self._bi.mod_id, self._bi.seq), name))
            self._string_now += [(n, 1), (n, 2)]

    def _before_named_write(self, r: N.Resolved, v: Any) -> None:
        """What every write through a resolved name does first: refuse a
        name proven only for other values of another member, note a
        value that is checked once the batch is applied, and claim the
        slot for the mod (two names of one slot given two values)."""
        if r.write_refusal:
            raise _Refuse(r.write_refusal)
        if r.check == "text_is_index" and r.node.parent is not None:
            self._pending_text.append(
                (r.node.parent, (self._bi.mod_id, self._bi.seq)
                 if self._bi else (-1, -1), r.display))
        if r.transform == "zero_flag":
            v = _Flag(v)
        if r.display and r.node.children is None and not r.group:
            self.claim((id(r.node), "name",
                        r.view.offset if r.view else -1),
                       r.display, v, "one place")

    def claim(self, slot: tuple, name: str, value: Any, what: str) -> None:
        """Record that the current intent writes ``value`` to ``slot`` by
        ``name``. When an earlier intent of the same mod wrote another
        value there by another name (or into another view of one value),
        both are refused, whatever their order: the mod gives one value
        two values, and which it meant isn't known."""
        bi = self._bi
        if bi is None:
            return
        me = (bi.mod_id, bi.seq)
        for n2, v2, _me in self._pending.get(slot, ()):
            if not _one_name(n2, name) and v2 != value:
                raise _Refuse(
                    f"this intent gives {what} two values, {v2!r} ({n2}) "
                    f"and {value!r} ({name}); on {self.game} they are one "
                    f"value")
        prev = self._claims.get((slot, bi.mod_id))
        if prev is not None and prev[2] != me and prev[1] != value \
                and not _one_name(prev[0], name):
            self._two_values(what, (repr(prev[1]), prev[0], prev[2]),
                             (repr(value), name, me))
        self._pending.setdefault(slot, []).append((name, value, me))

    def _two_values(self, what: str, one: tuple, two: tuple) -> None:
        """Refuse both of a mod's intents that give one value two values
        (each ``(value as shown, name, (mod id, seq))``)."""
        why = (f"this mod gives {what} two values, {one[0]} "
               f"({one[1]}) and {two[0]} ({two[1]}); on {self.game} "
               f"they are one value, so neither is written")
        self.conflicts.setdefault(one[2], why)
        self.conflicts.setdefault(two[2], why)
        raise _Refuse(why)

    def _attached(self, key: int) -> Callable[[C.Node], bool]:
        """Tells whether a value is still in record ``key``."""
        root = self.T.tree(key)
        kids: dict[int, set[int]] = {}
        known: dict[int, bool] = {id(root): True}

        def at(node: C.Node) -> bool:
            got = known.get(id(node))
            if got is None:
                up = node.parent
                if up is not None and id(up) not in kids:
                    kids[id(up)] = {id(c) for c in up.children or ()}
                got = known[id(node)] = up is not None \
                    and id(node) in kids[id(up)] and at(up)
            return got
        return at

    def give(self, node: C.Node, data: bytes, name: str, value: Any = None,
             order: bool = False) -> None:
        """Say that the current intent gives ``node`` the bytes ``data``,
        where the undo log doesn't tell: a value its bytes set, or one of a
        row given whole (it may have that value already)."""
        bi = self._bi
        by_bytes = _in_bytes(bi)
        self._said_now.append(_Said(
            node, data, None, by_bytes, name, f"the bytes {data.hex()[:80]}"
            if by_bytes else repr(value), (bi.mod_id, bi.seq),
            self._replay_ids is None, order))

    def _given_now(self, attached: Callable[[C.Node], bool]
                   ) -> dict[tuple[int, bool], _Said]:
        """Every value the current intent gave that is in the record."""
        bi = self._bi
        out = {(id(s.node), s.by_bytes): s for s in self._said_now}
        if not _in_bytes(bi):
            names = {slot[0]: c[-1] for slot, c in self._pending.items()}
            parts: dict[int, set[tuple[int, int]]] = {}
            for n, o, w in self._parts_now:
                parts.setdefault(id(n), set()).add((o, w))
            wrote = list(self._whole_now)
            for kind, n, _old in self._undo:
                if kind == "val":
                    wrote.append(n)
                elif kind == "tree":
                    log = self._trees[n]
                    wrote.append(log.holder.children[log.pos])
            # (the value as the mod gave it, where that is the change)
            own = {id(n) for n in wrote if _is_flag(n)
                   or len(self._whole_now) == 1 and n is self._whole_now[0]
                   and isinstance(bi.intent.new, list)} \
                if bi.intent.op == "set" else set()
            for n in wrote:
                name, v, _me = names.get(id(n)) or (
                    bi.intent.field, bi.intent.new if id(n) in own
                    else C.to_py(n), None)
                out.setdefault((id(n), False), _Said(
                    n, n.encode(), frozenset(parts[id(n)])
                    if id(n) in parts else None, False, str(name),
                    M.shorten(repr(v)), (bi.mod_id, bi.seq),
                    self._replay_ids is None))
        return {k: s for k, s in out.items() if attached(s.node)}

    def _own_list(self, lst: C.Node) -> bytes:
        """The bytes of ``lst`` as the current mod has it, whatever other
        mods put in it or took out."""
        view = self._state(lst).view(self._bi.mod_id)
        return len(view).to_bytes(4, "little") + b"".join(
            x.encode() for x in view)

    # -- what one mod takes from another --------------------------------

    @_notes_only
    def share(self, bis: Iterable[BatchIntent]) -> None:
        """Find the records more than one mod of ``bis`` changes."""
        bis = list(bis)
        if len({bi.mod_id for bi in bis}) < 2:
            return
        first: dict[int, int] = {}
        for bi in bis:
            it = bi.intent
            if it.op == "delete_record":
                continue
            try:
                key = (it.clone or {}).get("new_key") \
                    if it.op in _RECORD_OPS else self.record_key(it)
            except (_Refuse, _Route, C.CodecError):
                key = it.key    # (of a record a mod adds, or none)
            if first.setdefault(key, bi.mod_id) != bi.mod_id:
                self.shared.add(key)

    @_notes_only
    def _changed(self, key: int, bi: BatchIntent) -> None:
        """Keep which fields of a shared record the change just made
        changed."""
        if bi.intent.op in _RECORD_OPS:
            if self.T.has(key):
                self._adder[key] = bi.mod_id
                self._pend.update(((key, i), None)
                                  for i in range(len(self.T.fields)))
            return
        tops = {top for k, top, _path in self._touch_now if k == key}
        if not tops:                    # (a raw byte region)
            root = self.T.tree(key).children
            tops = {i for kind, n, _old in self._undo if kind == "val"
                    for x in _up(n) if (i := _index(root, x)) is not None}
        for top in tops:
            self._pend[key, top] = None
        for n, o, w in self._parts_now:
            if n.kind == C.BYTES:
                self._views.setdefault(n.desc, set()).add((o, o + w))

    @_notes_only
    def settle(self, mod_id: int | None) -> None:
        """Before a change of ``mod_id`` (None: at the end): keep the
        shared fields as the mod before it left them."""
        if mod_id == self._pend_mod:
            return
        keys = {key for key, _top in self._pend}
        for log in self._trees.values():
            if log.key in keys and len(mods := {
                    c[0] for c in log.changes}) > 1:
                self._merged.setdefault((log.key, log.holder.children[
                    log.pos].encode()), set()).update(mods)
        for key, top in self._pend:
            if self.T.has(key):
                now = self.T.tree(key).children[top]
                self._steps.setdefault((key, top), []).append((
                    self._pend_mod, now.encode(),
                    L.tokens(now, self._opened(key))))
        self._pend = {}
        self._pend_mod = mod_id

    def _opened(self, key: int) -> bytes:
        """The bytes record ``key`` was opened from, or added with."""
        if self.T.record(key).span is not None:
            return self.T.body
        return self.T.tree(key).buf

    @_notes_only
    def lost_changes(self, told: set[tuple[int, int, int, int]],
                     of: set[tuple[int, int]] | None = None) -> list[str]:
        """The notes on which mod's changes are gone because another mod
        applied after it changed the same field, one for each two mods and
        field (``lost_changes_207``). ``told`` gets each: (winner, loser,
        field index, key); one that is there isn't told again. ``of``:
        only those where one of the two is (key, mod id) of these."""
        self.settle(None)
        names = self.lazy.field_names()
        got: dict[tuple[int, int, int, bool], list[int]] = {}
        for (key, top), steps in self._steps.items():
            if len({s[0] for s in steps}) < 2:
                continue
            for by, mod in self._lost_to(key, top, steps):
                if of is not None and not of & {(key, by), (key, mod)} \
                        or (by, mod, top, key) in told:
                    continue
                told.add((by, mod, top, key))
                got.setdefault((by, mod, top, self._adder.get(key) == mod),
                               []).append(key)
        out = []
        for (by, mod, top, added), keys in got.items():
            lose = self._mod_names.get(mod, str(mod))
            self.said_lost.update((lose, k) for k in keys)
            out.append(L.note(
                self._mod_names.get(by, str(by)), lose, names[top],
                [self.lazy.entry_name(k) or str(k) for k in keys],
                f" of {self.lazy.stem}" if self.lazy.dlc else "",
                added=added))
        return out

    def _lost_to(self, key: int, top: int, steps: list[_Step]
                 ) -> Iterator[tuple[int, int]]:
        """(winner, loser) of the changes to field ``top`` of record
        ``key`` that are gone and have no note of their own."""
        desc = self.T.fields[top][1]
        states: dict[int, L.State] = {}
        first: list[tuple[C.Node, bytes]] = []

        def state(i: int) -> L.State:
            """The field after step ``i``; -1: as the game has it."""
            if i not in states:
                if i < 0:
                    node = self._games_field(key, top)
                    states[i] = L.State.of(node, L.tokens(
                        node, self._opened(key)))
                else:
                    states[i] = L.State.of(C.decode_value(
                        desc, steps[i][1]), steps[i][2])
            return states[i]
        end = len(steps) - 1
        for i, (mod, now, _what) in enumerate(steps[:-1]):
            if now == steps[-1][1] or all(
                    s[0] == mod for s in steps[i + 1:]):
                continue
            if not first:
                first.append((state(-1).node, state(-1).node.encode()))
            if now == (steps[i - 1][1] if i else first[0][1]):
                continue
            rules = L.Rules(
                lambda lst: self._keys_in(top, lst), parts=self._views,
                built=self._built_from(key, top, {
                    s[0] for s in steps[i + 1:]} - {mod}),
                condition=CT.is_node,
                merged=lambda raw, mod=mod: mod in self._merged.get(
                    (key, raw), ()))
            if self.hook is not None and self.hook.owns(
                    f"{self.lazy.cls}.{self.lazy.field_names()[top]}[]"):
                rules.ident = self.hook.ident
                rules.own = self.hook.OWN_VALUES

            def then(j: int, i: int = i, rules: L.Rules = rules
                     ) -> list[L.Change]:
                return L.compare(state(i - 1), state(i), state(j),
                                 state(-1), rules)
            lost = [c for c in then(end) if c.lost]
            if not lost:
                continue
            said: dict[int, None] = {}
            for c, j in self._takers_of(lost, i, end, then).items():
                by = steps[j][0]
                if by == mod or by in said \
                        or (key, top, by, mod) in self._told_all:
                    continue
                places = [p for who in (by, None) for p in self._told.get(
                    (key, top, who, mod), ())]
                # (what is gone whole now went value by value before)
                if not all(any(L.told(x, *p) for p in places)
                           for x in L.within(c, then(j) if places else [])):
                    said[by] = None
            yield from ((by, mod) for by in said)

    #: With more mods than this after another, what the next one took isn't
    #: looked for again after the others
    _ASK = 8

    def _takers_of(self, lost: list[L.Change], i: int, end: int,
                   then: Callable[[int], list[L.Change]]
                   ) -> dict[L.Change, int]:
        """The step that took each of the changes ``lost`` of step ``i``
        away: the first from which on, up to the last (``end``), it is
        gone."""
        by = dict.fromkeys(lost, end)
        open_ = lost
        if end - i > self._ASK:
            # (the next one took most of it)
            its = then(i + 1)
            by.update((c, i + 1) for c in lost if L.gone(c, its))
            open_ = [c for c in lost if not L.gone(c, its)]
        for j in range(end - 1, i, -1):
            if not open_:
                break
            its = then(j)
            open_ = [c for c in open_ if L.gone(c, its)]
            by.update((c, j) for c in open_)
        return by

    def _built_from(self, key: int, top: int, mods: set[int]
                    ) -> Callable[[tuple, bytes, bytes, int, int], bool]:
        """Whether part ``a..b`` of a number (its place, its bytes) became
        another by what ``mods`` add to it or scale it by."""
        steps = [s for s in self._built.get((key, top)) or ()
                 if s[0] in mods]

        def built(at: tuple, now: bytes, end: bytes, a: int, b: int
                  ) -> bool:
            its = now[a:b]
            for _mod, place, was, to in steps:
                if place == at and len(was) == len(now) and was[a:b] == its:
                    its = to[a:b]
                    if its == end[a:b]:
                        return True
            return False
        return built

    def _keys_in(self, top: int, lst: C.Node) -> B.KeyOf:
        if self._key_of is None:
            self._key_of = _elem_keys(self)
        return self._key_of(top, lst)

    def _place(self, key: int, node: C.Node) -> tuple[int, tuple] | None:
        """Where ``node`` is in record ``key``: the field's index, and the
        steps down from it (``lost_changes_207.Change.at``)."""
        root, game = self.T.tree(key), self._opened(key)
        at: list[Any] = []
        for x in _up(node):
            up = x.parent
            if up is None or (i := _index(up.children or [], x)) is None:
                return None
            if up is root:
                return i, tuple(reversed(at))
            at.append(L.token(x, game) if up.kind == C.LIST else i)
        return None

    @_notes_only
    def _tell(self, key: int, node: C.Node, mod_id: int,
              part: tuple[int, int] | None = None) -> None:
        """A note of its own says the current mod took ``part`` of the
        value ``node`` from mod ``mod_id``, or (None) the condition
        ``node`` is."""
        if key not in self.shared or (key, mod_id) in self.unheard:
            return
        if (got := self._place(key, node)) is not None:
            # (a mod a condition was taken from has no say in it later)
            who = (key, got[0], self._bi.mod_id if part else None, mod_id)
            self._put(self._told, who, (
                *self._told.get(who, ()), (got[1], *(part or (0, 0)))))

    @_notes_only
    def _tell_all(self, key: int, tops: Iterable[int], mods: Iterable[int]
                  ) -> None:
        """A note says what the current mod takes from ``mods`` in the
        fields ``tops`` of record ``key`` (each place has a note)."""
        for i in tops:
            for m in mods:
                if (key, m) not in self.unheard:
                    self._put(self._told_all, (key, i, self._bi.mod_id, m),
                              True)

    @_notes_only
    def _build_on(self, key: int, node: C.Node, was: bytes) -> None:
        """The current mod added to the number ``node`` or scaled it."""
        if key in self.shared and (got := self._place(key, node)):
            who = key, got[0]
            self._put(self._built, who, (
                *(self._built.get(who) or ()),
                (self._bi.mod_id, got[1], was, node.encode())))

    # -- whose a change is ----------------------------------------------

    def _sign(self, key: int) -> None:
        """Note what the change just made did, value by value, whichever
        operation it was: the undo log has all of it. ``changed_by`` and
        ``_one_change`` read it. And say which values another mod gave in
        its bytes it wrote over or took out."""
        if not self.bytes_mods:
            return
        bi = self._bi
        self._stand(key)
        parts: dict[int, set[tuple[int, int]]] = {}
        for n, o, w in self._parts_now:
            parts.setdefault(id(n), set()).add((o, w))
        vals: dict[int, tuple[C.Node, Any]] = {}
        kids: dict[int, tuple[C.Node, list[C.Node]]] = {}
        trees: list[_CondLog] = []
        for kind, n, old in self._undo:
            if kind == "val":
                vals.setdefault(id(n), (n, old))
            elif kind == "kids":
                kids.setdefault(id(n), (n, old))
            elif kind == "tree":
                trees.append(self._trees[n])

        def hand(n: C.Node, base: bytes | None = None, **k: Any) -> _Hand:
            return _Hand(n, bi.mod_id, (bi.mod_id, bi.seq), _in_bytes(bi),
                         f"{bi.intent.op} of {bi.intent.field}", base, **k)
        attached = self._attached(key)
        buf = self.T.tree(key).buf
        linked = self._rebuilt(key, kids)
        twins = {id(a): b for a, b in linked}
        made = {id(b) for _a, b in linked}
        for old, new in linked:
            self._link(old, new, hand)
        lost: list[_Hand] = []
        #: an element whose place among the others went back or is another
        #: -> the change that had put it where it was
        turned: list[tuple[C.Node, _Hand]] = []
        for n, was in kids.values():
            had, has = ({id(c) for c in x} for x in (was, n.children))
            new = [c for c in n.children
                   if id(c) not in had and id(c) not in made]
            for c in new:
                self._hands[id(c)] = [hand(c)]
            for i, c in enumerate(was):
                if id(c) in has:
                    continue
                lost += self._lost_in(c, twins.get(id(c)))
                if n.kind == C.LIST:
                    self._takers[id(c)] = out = hand(c)
                    if id(c) not in twins:
                        self._cuts.setdefault(id(n), []).append(out)
                elif n.kind in (C.OPT, C.VARIANT) and c.buf is buf and not (
                        i < len(n.children)
                        and n.children[i].desc == c.desc):
                    self._emptied[id(n)] = hand(n)
            if n.kind == C.LIST and attached(n):
                turned += self._turned(n, was, twins, hand)
                if new and not _in_bytes(bi):
                    lost += self._put_back(key, n, new, hand)
                    self._own_copies(key, n, new)
        for n, was in vals.values():
            if any(id(x) in made for x in _up(n)):
                continue                # (``_link`` has compared them)
            before = self._hands.get(id(n), [])
            own = frozenset(parts[id(n)]) if id(n) in parts else None
            keep = before
            if n.value != was and bi.intent.op not in ("add", "scale"):
                keep = [h for h in before if own is not None and (
                    h.parts is None or not h.parts <= own)]
                lost += [h for h in before if h not in keep and (
                    h.base is None or _leaf_as(n, was).encode(fresh=True)
                    != h.base)]
                if not before and attached(n):
                    # (a value in what a mod put there whole)
                    lost += next((got for x in _up(n) if (got := [
                        h for h in self._hands.get(id(x), ())
                        if h.base is None])), [])
            base = next((h.base for h in before if h.base is not None),
                        _was(n))
            self._hands[id(n)] = [
                *(h for h in keep if h.mod_id != bi.mod_id or h.parts != own),
                hand(n, base, parts=own)]
            seen = self.writers.get(id(n))
            if seen is not None and seen[0] != bi.mod_id and n.value != was:
                self.writers[id(n)] = (bi.mod_id, bi.mod_name, n.value)
                self.parts[id(n)] = ((0, _WHOLE, bi.mod_id, bi.mod_name,
                                      n.value, n.encode()),)
        for lst in self._whole_now:
            # (a number another mod put there that this one's list has too)
            for c in lst.children if self._plain(lst) else ():
                its = self._hands.get(id(c), [])
                if its and all(h.mod_id != bi.mod_id for h in its):
                    self._hands[id(c)] = [*its, hand(c, its[0].base)]
        for log in trees:
            root = log.holder.children[log.pos]
            self._hands[id(root)] = [
                dataclasses.replace(hand(root), mod_id=mid)
                for mid, _name, _parts, _raw in log.changes]
        if self._replay_ids is not None:
            return                      # (the base build says it)
        # (how to get up from what this change took out)
        up = {id(c): (n, was) for n, was in kids.values() for c in was}
        places = [(self._games_place(key, n, up), h) for n, h in turned]
        if _in_bytes(bi):
            # (the rest is said where it is done)
            for at, h in places:
                if at is not None and h.mod_id != bi.mod_id:
                    self._say_lost(key, self._shown_place(key, at),
                                   "puts it in another place", [h.mod_id])
            return
        said = "\n".join(self.notes[self._notes_mark:])
        names = sorted({self._mod_names.get(h.mod_id, str(h.mod_id))
                        for h in (*lost, *(h for _n, h in turned))
                        if h.by_bytes and h.mod_id != bi.mod_id})
        names = [w for w in names if f"'{w}'" not in said]
        if names:
            self.notes.append(
                f"'{bi.mod_name}': {self.lazy.entry_name(key) or key}."
                f"{bi.intent.field}: this change ({bi.intent.op}) puts its "
                f"own there or takes it out, so what "
                f"{' and '.join(map(repr, names))} changed there is lost")
            root = self.T.tree(key).children
            tops = {i for n, _was in (*kids.values(), *vals.values())
                    for x in _up(n) if (i := _index(root, x)) is not None}
            self._said_lost(key, tops)
            for h in (*lost, *(h for _n, h in turned)):
                if h.by_bytes:
                    self._tell_all(key, tops, [h.mod_id])
        if bi.mod_id in self.bytes_mods:
            def had(n: C.Node) -> bytes:
                return n.encode() if id(n) not in vals else \
                    _leaf_as(n, vals[id(n)][1]).encode(fresh=True)
            self._quiet.setdefault((key, bi.mod_id), []).extend(
                (at, was, h) for at, was, h in (
                    *((self._games_place(key, h.node, up), had(h.node), h)
                      for h in lost if h.mod_id != bi.mod_id),
                    *((at, None, h) for at, h in places))
                if at is not None and h.mod_id != bi.mod_id
                and not h.by_bytes)

    # -- which element is which -----------------------------------------

    def _now(self, elem: C.Node) -> C.Node:
        """What stands for the element ``elem`` now: the one whole lists
        built from it since, or itself."""
        while id(elem) in self._now_is:
            elem = self._now_is[id(elem)]
        return elem

    def _origins(self, elem: C.Node) -> list[C.Node]:
        """``elem`` and the ones it was built from, the first one last."""
        out = [elem]
        while id(out[-1]) in self._was_it:
            out.append(self._was_it[id(out[-1])])
        return out

    def _is_added(self, st: _ListState, elem: C.Node) -> bool:
        """Whether a mod added ``elem``: it isn't the game's, nor one that
        stands for one of the game's."""
        return id(self._origins(elem)[-1]) in st.added_by

    def _instead_of(self, elem: C.Node) -> tuple[C.Node, int | None] | None:
        """What says that a mod's bytes put ``elem`` in the place of one of
        the game's (``_stands_for``), or None: it was only added."""
        return next((got for x in self._origins(elem) if (
            got := self._stands_for.get(id(x))) is not None), None)

    def _games_index(self, lst: C.Node, elem: C.Node) -> int | None:
        """The place of ``elem`` in ``lst`` as the game has it."""
        return _index(self._state(lst).vanilla, self._origins(elem)[-1])

    def _games_place(self, key: int, node: C.Node,
                     up: dict[int, tuple[C.Node, list[C.Node]]]
                     ) -> tuple[int, ...] | None:
        """The child positions from record ``key`` of the game's to
        ``node``, None for what isn't the game's. ``up``: id of what the
        current change took out -> what it was in, with its values then."""
        root = self.T.tree(key)
        way: list[int] = []
        while node is not root:
            holder, was = up.get(id(node), (node.parent, ()))
            if holder is None:
                return None
            if holder.kind == C.LIST:
                i = self._games_index(holder, node)
                if i is not None and \
                        self._state(holder).vanilla[i].buf is not root.buf:
                    return None
            else:
                i = _index(holder.children, node)
                if i is None:
                    i = _index(was, node)
            if i is None:
                return None
            way.append(i)
            node = holder
        return tuple(way[::-1])

    def _games_field(self, key: int, top: int) -> C.Node:
        """Field ``top`` of record ``key`` as the game has it, or as it was
        added."""
        rec = self.T.record(key)
        if rec.span is not None:
            return self.T.vanilla_field(rec, top)
        t = self.T.tree(key)
        got = C._decode_exact(t.desc, t.plan, t.buf, t.start,
                              t.end).children[top]
        got.parent = None
        return got

    def _shown_place(self, key: int, at: tuple[int, ...]) -> str:
        """``at`` (``_games_place``) as a path."""
        node = self._games_field(key, at[0])
        path = self.lazy.field_names()[at[0]]
        for i in at[1:]:
            if i >= len(node.children or ()):
                break
            path += f"[{i}]" if node.kind in (C.LIST, C.ARRAY) else \
                f".{node.names[i]}"
            node = node.children[i]
        return path

    def _same_things(self, key: int, lst: C.Node, old: list[C.Node],
                     new: list[C.Node], guess: bool = False,
                     up: dict[int, tuple[C.Node, list[C.Node]]] | None = None
                     ) -> dict[int, int]:
        """Which of ``old`` each of ``new``, elements of ``lst``, is, told
        as for a record given as bytes (``record_blob_207.align``). ``up``:
        as for ``_games_place``."""
        at = self._games_place(key, lst, up or {})
        if at is None:
            return {}
        there = self._games_field(key, at[0])
        for i in at[1:]:
            there = (there.children or ())[i]

        def twin(e: C.Node) -> C.Node:
            got = C.decode_value(e.desc, e.encode())
            got.parent = there
            return got
        return B.align([twin(e) for e in old], [twin(e) for e in new],
                       _elem_keys(self)(at[0], there), guess=guess)

    def _rebuilt(self, key: int, kids: dict[int, tuple[C.Node, list[C.Node]]]
                 ) -> list[tuple[C.Node, C.Node]]:
        """The elements a whole list of the current change holds anew:
        (the one that was there, the one that is it now). By what the new
        one was built from, else as bytes tell elements apart."""
        out: list[tuple[C.Node, C.Node]] = []
        for lst in self._whole_now:
            if id(lst) not in kids or self._is_hooks(key, lst):
                continue
            was = kids[id(lst)][1]
            had, has = ({id(c): c for c in x} for x in (was, lst.children))
            gone = {i for i in had if i not in has}
            new = {i for i in has if i not in had}
            for a, b in self._copied_now:
                if id(a) in gone and id(b) in new:
                    out.append((a, b))
                    gone.discard(id(a))
                    new.discard(id(b))
            if gone and new:
                for j, i in self._same_things(key, lst, was, lst.children,
                                              True).items():
                    a, b = was[i], lst.children[j]
                    if id(a) in gone and id(b) in new:
                        out.append((a, b))
        return out

    def _link(self, old: C.Node, new: C.Node, hand: Callable[..., _Hand]
              ) -> None:
        """``new`` is the element ``old`` from here on: what mods changed
        in that and is still so is theirs in ``new`` too, and what differs
        is the current change's."""
        self._now_is[id(old)] = new
        self._was_it[id(new)] = old
        if id(old) in self._movers:
            self._movers[id(new)] = self._movers[id(old)]

        def walk(a: C.Node, b: C.Node) -> None:
            if a.encode() == b.encode():
                self._inherit(a, b)
                return
            its = self._hands.get(id(a), [])
            if a.kind == b.kind and a.children and b.children and len(
                    a.children) == len(b.children) and not (
                    a.kind == C.VARIANT and a.children[0].encode()
                    != b.children[0].encode()):
                self._hands[id(b)] = [dataclasses.replace(h, node=b)
                                      for h in its if h.base is None]
                for x, y in zip(a.children, b.children, strict=True):
                    walk(x, y)
                return
            self._hands[id(b)] = [hand(b, next(
                (h.base for h in its if h.base is not None), _was(a)))]
        walk(old, new)

    def _turned(self, lst: C.Node, was: list[C.Node],
                twins: dict[int, C.Node], hand: Callable[..., _Hand]
                ) -> list[tuple[C.Node, _Hand]]:
        """The elements of ``lst`` an earlier change had moved, with that
        change, whose place among the others the current one changed: it
        moved them itself, or they are back where the game has them. Notes
        whose move each one is now."""
        at = {id(twins.get(id(c), c)): i for i, c in enumerate(was)}
        pairs = {j: at[id(c)] for j, c in enumerate(lst.children)
                 if id(c) in at}
        if list(pairs.values()) == sorted(pairs.values()):
            return []
        game = {id(self._now(c)): i
                for i, c in enumerate(self._state(lst).vanilla)}
        if _in_bytes(self._bi):
            moved = {j for j in pairs if id(lst.children[j]) in self._lifted}
        else:
            # Of two that changed places either may be the one that moved:
            # the one that isn't where the game has it did.
            order = {j: g for j, c in enumerate(lst.children)
                     if (g := game.get(id(c))) is not None}
            moved = pairs.keys() - (B._rising(pairs) & (
                B._rising(order) | (pairs.keys() - order.keys())))
        # (one others were moved around, back to where it was, didn't move)
        moved = {j for j in moved if any(
            (y < j) != (x < pairs[j]) for y, x in pairs.items())}
        # (place now, place before, place in the game's list)
        rows = [(j, i, g) for j, i in pairs.items()
                if (g := game.get(id(lst.children[j]))) is not None]
        out: list[tuple[C.Node, _Hand]] = []
        for j, i in pairs.items():
            c = lst.children[j]
            by, g = self._movers.get(id(c)), game.get(id(c))
            if j not in moved and by is None:
                continue
            undone = [(y < j) == (z < g) for y, x, z in rows
                      if (x < i) != (z < g)] if g is not None else []
            back = bool(undone) and all(undone)
            if by is not None and (j in moved or back):
                out.append((c, by))
            if g is None or any((y < j) != (z < g) for y, _x, z in rows):
                if j in moved:
                    self._movers[id(c)] = hand(c)
            else:
                self._movers.pop(id(c), None)
        return out

    def _put_back(self, key: int, lst: C.Node, new: list[C.Node],
                  hand: Callable[..., _Hand]) -> list[_Hand]:
        """The changes that had taken out what ``new``, elements the
        current change puts into ``lst``, are again. In a list given whole
        each is that element from here on."""
        cuts = self._cuts.get(id(lst))
        if not cuts:
            return []
        back = self._same_things(key, lst, [h.node for h in cuts], new)
        if any(lst is x for x in self._whole_now) \
                and not self._is_hooks(key, lst):
            for j, i in back.items():
                old = self._now(cuts[i].node)
                if old is not new[j]:
                    self._link(old, new[j], hand)
        gone = set(back.values())
        self._cuts[id(lst)] = [h for i, h in enumerate(cuts)
                               if i not in gone]
        return [cuts[i] for i in sorted(gone)]

    def _stand(self, key: int) -> None:
        """Keep how the record is after the current change."""
        me, stood = self._bi.mod_id, self._stood.get(key)
        if stood is None:
            return
        if stood and stood[-1][0] == me:
            stood.pop()
        stood.append((me, [c.encode() for c in self.T.tree(key).children]))

    def _said_lost(self, key: int, tops: set[int]) -> None:
        """The last note says something in the fields ``tops`` is lost."""
        stood = self._stood.get(key, [])
        n = len(stood) + (not stood or stood[-1][0] != self._bi.mod_id)
        self._losses.append((self.notes[-1], key, n, tops))

    def _unsay(self) -> None:
        """Take back the notes of a loss a mod made good itself: it undid
        another's change and then made it again, so that the fields are as
        they were before its first change."""
        for note, key, n, tops in self._losses:
            stood = self._stood.get(key, [])
            if 2 <= n <= len(stood) and note in self.notes and tops \
                    and all(stood[n - 1][1][i] == stood[n - 2][1][i]
                            for i in tops):
                self.notes.remove(note)

    def _own_copies(self, key: int, lst: C.Node, new: list[C.Node]) -> None:
        """Refuse the elements of ``new`` the current mod puts in for one
        it takes out by name, when its own bytes of the record keep that
        one: the list would have it twice."""
        me = self._bi
        for mod, holder, elem, path in self._kept:
            if mod != me.mod_id or holder is not lst:
                continue
            for c in new:
                if not self._same_things(key, lst, [elem], [c]):
                    continue
                who = self._state(lst).added_by.get(id(c), ())[:2]
                if id(c) not in self._bytes_put and who[:1] == (mod,):
                    self.conflicts.setdefault(who, (
                        f"this mod takes an element out of {path} by name and "
                        f"puts its own in for it, and its bytes of the "
                        f"record change the one that goes, so none of this "
                        f"is written"))

    def _keep_one(self, key: int, elem: C.Node, path: str,
                  by: tuple[int, int]) -> None:
        """The current mod's bytes and its change by name ``by`` that takes
        ``elem`` out are both refused, so ``elem`` stays: the mod's own copy
        of it, there already or put in later, goes with them."""
        lst = elem.parent
        self._kept.append((self._bi.mod_id, lst, elem, path))
        added = self._state(lst).added_by
        self._own_copies(key, lst, [
            c for c in lst.children if id(c) in added
            and added[id(c)][0] == by[0] and added[id(c)][:2] != by])

    def _quiet_losses(self, key: int, edits: list[B.Edit]) -> None:
        """Say which mods' changes the current mod's own changes by name
        took away where its bytes, ``edits``, make the same change: there
        is nothing left of them to be told by when the bytes are written."""
        me = self._bi.mod_id
        got: dict[tuple[str, str], list[int]] = {}
        rest = []
        for at, was, h in self._quiet.get((key, me), ()):
            how = None
            for e in edits:
                to = (e.top, *(x[0] if isinstance(x, tuple) else x
                               for x in e.steps))
                n = len(to)
                if e.data is not None:
                    if was is not None and at[:n] == to[:len(at)] \
                            and (at != to or was != e.data):
                        how = "sets it"
                elif at[:n] == to and len(at) > n:
                    new = [x for p in e.put for x in p.items]
                    if at[n] in e.gone:
                        how = None if was in new else "leaves it out"
                    elif was is None and at[n] in new:
                        how = "puts it in another place"
                if how:
                    break
            if how is None:
                rest.append((at, was, h))
                continue
            got.setdefault((self._shown_place(key, at), how),
                           []).append(h.mod_id)
        self._quiet[(key, me)] = rest
        for (path, how), mods in got.items():
            self._say_lost(key, path, how, dict.fromkeys(mods))

    def _lost_in(self, gone: C.Node, new: C.Node | None) -> list[_Hand]:
        """The changes in ``gone`` that go with it: all but those ``new``,
        the one that is that element now, still has."""
        out: list[_Hand] = []

        def walk(n: C.Node, twin: C.Node | None) -> None:
            if twin is not None and twin.encode() == n.encode():
                return
            out.extend(h for h in self._hands.get(id(n), ()) if h.stands())
            if n.kind == C.LIST and twin is None:
                out.extend(self._movers[id(c)] for c in n.children
                           if id(c) in self._movers)
            for i, c in enumerate(n.children or ()):
                walk(c, None if twin is None else _down(twin, [i]))
        walk(gone, new)
        return out

    def _inherit(self, old: C.Node, new: C.Node) -> None:
        """``new`` was built from ``old``: what mods changed in that and
        is still so in ``new`` is theirs there too."""
        for h in self._hands.get(id(old), ()):
            if h.base is None or old.encode() == new.encode():
                self._hands.setdefault(id(new), []).append(
                    dataclasses.replace(h, node=new))
        if old.kind != new.kind:
            return
        if id(old) in self._cuts:
            self._cuts[id(new)] = list(self._cuts[id(old)])
        for a, b in zip(old.children or (), new.children or (),
                        strict=False):
            self._inherit(a, b)

    def _cut_from(self, lst: C.Node) -> list[_Hand]:
        """The changes that took out an element of the game's that ``lst``
        lacks still."""
        cuts = self._cuts.get(id(lst), [])
        if not cuts:
            return []
        now: dict[bytes, int] = {}
        for c in lst.children:
            now[c.encode()] = now.get(c.encode(), 0) + 1
        had: dict[bytes, int] = {}
        for c in self._state(lst).vanilla:
            had[_was(c)] = had.get(_was(c), 0) + 1
        return [h for h in cuts if now.get(_was(h.node), 0)
                < had.get(_was(h.node), 0)]

    def _reach(self, key: int, e: B.Edit) -> tuple[C.Node, int, str] | None:
        """Where the edit ``e`` of a mod's bytes can't get to what it
        changes: (the value it still gets to, the place in it, its path),
        or None."""
        buf = self.T.tree(key).buf
        node = self.T.tree(key).children[e.top]
        path = self.lazy.field_names()[e.top]

        def lacks(i: int) -> bool:
            van = self._state(node).vanilla
            if i >= len(van) or van[i].buf is not buf:
                return True
            # (one the mod took out itself and put back counts as gone)
            by = self._takers.get(id(van[i]))
            return _index(node.children, van[i]) is None and (
                by is not None and by.mod_id == self._bi.mod_id
                and not by.by_bytes
                or _index(node.children, self._now(van[i])) is None)
        for step in e.steps:
            i, tag = step if isinstance(step, tuple) else (step, None)
            if node.kind == C.LIST:
                if lacks(i):
                    return node, i, f"{path}[{i}]"
                node = self._now(self._state(node).vanilla[i])
                path += f"[{i}]"
                continue
            if i >= len(node.children or ()) or tag is not None and (
                    node.kind != C.VARIANT
                    or int(node.children[0].value) != tag) \
                    or self._made_anew(key, node, i):
                return node, i, path
            path += f"[{i}]" if node.kind == C.ARRAY else f".{node.names[i]}"
            node = node.children[i]
        for i in (x for p in e.put for x in p.items if isinstance(x, int)):
            if lacks(i):
                return node, i, f"{path}[{i}]"
        return None

    def _made_anew(self, key: int, node: C.Node, i: int) -> _Hand | None:
        """The change that emptied ``node``, a part that can be missing,
        when a later one filled it again: child ``i`` isn't the game's."""
        by = self._emptied.get(id(node))
        return by if by is not None and i < len(node.children) and \
            node.children[i].buf is not self.T.tree(key).buf else None

    def _cause(self, node: C.Node, i: int) -> _Hand | None:
        """The change by name of the current mod's own that took what
        stood at ``i`` in ``node`` out, or gave ``node`` anew."""
        got: list[_Hand] = []
        if node.kind == C.LIST:
            van = self._state(node).vanilla
            if i < len(van) and id(van[i]) in self._takers:
                got.append(self._takers[id(van[i])])
        elif id(node) in self._emptied:
            got.append(self._emptied[id(node)])
        elif node.children:
            got += self._hands.get(id(node.children[0]), [])
        n: C.Node | None = node
        while n is not None and not got:
            got += [h for h in self._hands.get(id(n), ()) if h.base is None]
            n = n.parent
        return next((h for h in reversed(got) if not h.by_bytes
                     and h.mod_id == self._bi.mod_id), None)

    def _pairs(self, made: _Made, top: int, old: C.Node, new: C.Node
               ) -> dict[int, int]:
        """The place in ``new``, a list of the mod's bytes, of each element
        of ``old``, the game's."""
        if id(new) not in made.places:
            made.places[id(new)] = new, {i: j for j, i in B.align(
                old.children, new.children,
                _elem_keys(self)(top, old)).items()}
        return made.places[id(new)][1]

    def _in_made(self, key: int, node: C.Node, made: _Made
                 ) -> tuple[C.Node, C.Node] | None:
        """What stands for ``node`` in the game's record and in the mod's
        bytes, or None when one of them has no such value."""
        way: list[C.Node] = [node]
        root = self.T.tree(key)
        while way[-1].parent is not root:
            if way[-1].parent is None:
                return None
            way.append(way[-1].parent)
        top = _index(root.children, way[-1])
        if top not in made.fields:
            return None
        old, new = made.fields[top]
        for up, n in zip(way[::-1], way[-2::-1], strict=False):
            if up.kind == C.LIST:
                i = self._games_index(up, n)
                j = None if i is None or i >= len(old.children) else \
                    self._pairs(made, top, old, new).get(i)
            else:
                i = j = _index(up.children, n)
            if i is None or j is None or i >= len(old.children) \
                    or j >= len(new.children):
                return None
            old, new = old.children[i], new.children[j]
            if not old.desc == new.desc == n.desc:
                return None
        return old, new

    def _as_given(self, node: C.Node, given: C.Node) -> bool:
        """Whether ``node``, as the current mod has it, is ``given``:
        what other mods did to it doesn't count."""
        me = self._bi.mod_id
        if node.kind != given.kind:
            return False
        if node.kind == C.LIST:
            its = self._state(node).view(me)
            return len(its) == len(given.children) and all(
                map(self._as_given, its, given.children))
        if node.encode() == given.encode():
            return True
        if node.children is None:
            hands = self._hands.get(id(node), [])
            return bool(hands) and all(h.mod_id != me for h in hands) \
                and hands[0].base == given.encode()
        return len(node.children) == len(given.children) and all(
            map(self._as_given, node.children, given.children))

    def _one_change(self, key: int, made: _Made) -> list[B.Edit]:
        """The edits of a mod's bytes that are to be made after what the
        mod did by name. A list it gave whole, and a value something of
        its own took out, aren't there to be edited any more: what stands
        there now is held against what the bytes make of it. Where it is
        the same, the mod says it twice and it is done; else neither is
        written. (``_agree`` judges all the rest.)"""
        me = self._bi
        tree = self.T.tree(key)
        attached = self._attached(key)
        held: dict[int, tuple[C.Node, _Said | tuple[str, _Hand]]] = {
            id(s.node): (s.node, s)
            for s in self._said.get((key, me.mod_id), {}).values()
            if not s.by_bytes and s.node.kind == C.LIST and attached(s.node)}
        for e in made.edits:
            got = self._reach(key, e)
            hand = self._cause(got[0], got[1]) if got else None
            if hand is not None:
                held.setdefault(id(got[0]), (got[0], (got[2], hand)))
        rest: list[B.Edit] = []
        its: dict[int, list[B.Edit]] = {}
        for e in made.edits if held else ():
            at = next((id(n) for n in self._way(key, e) if id(n) in held),
                      None)
            (rest if at is None else its.setdefault(at, [])).append(e)
        for nid, edits in its.items():
            node, by = held[nid]
            got = self._in_made(key, node, made)
            if got is not None and self._as_given(node, got[1]):
                self._restate(key, made, edits, node)
                continue
            if isinstance(by, _Said):
                self._two_values("one place", (by.shown, by.name, by.who), (
                    self._shown_bytes(got and got[1]),
                    _path_of(node, tree), made.who))
            path, hand = by
            if node.kind == C.LIST:
                van = self._state(node).vanilla
                for i in sorted({x for e in edits
                                 for x in self._at(key, e, node)
                                 if x < len(van)}):
                    if (h := self._takers.get(id(van[i]))) is not None \
                            and h.who == hand.who:
                        self._keep_one(key, van[i],
                                       self._shown_place(key, at)
                                       if (at := self._games_place(
                                           key, node, {})) else path,
                                       hand.who)
            self._taken_out(path, hand, made.who)
        for e in rest if held else made.edits:
            # (one the bytes change so much that it is a new one to them)
            *_way, node = self._way(key, e)
            cuts = self._own_cuts(node) if e.data is None else []
            got = self._in_made(key, node, made) if cuts else None
            if got is None:
                continue
            path = self._shown_place(key, self._games_place(key, node, {})
                                     or (e.top,))
            pairs = {j: i for i, j in self._pairs(made, e.top, *got).items()}
            for h in self._cut_and_changed(key, node, cuts, got[0].children,
                                           got[1].children, pairs, {}):
                self._keep_one(key, h.node, path, h.who)
                self._taken_out(f"an element of {path}", h, made.who)
        return rest if held else made.edits

    def _at(self, key: int, e: B.Edit, lst: C.Node) -> list[int]:
        """The places of the elements of ``lst`` the edit ``e`` keeps: the
        one it goes into, or the ones it moves."""
        way = list(self._way(key, e))
        for step, n in zip(e.steps, way, strict=False):
            if n is lst:
                return [step[0] if isinstance(step, tuple) else step]
        return [x for p in e.put for x in p.items if isinstance(x, int)] \
            if e.data is None and way[-1] is lst else []

    def _way(self, key: int, e: B.Edit) -> Iterable[C.Node]:
        """What the edit ``e`` of a mod's bytes goes through, as far as it
        gets."""
        node = self.T.tree(key).children[e.top]
        yield node
        for step in e.steps:
            i = step[0] if isinstance(step, tuple) else step
            kids = (self._state(node).vanilla if node.kind == C.LIST
                    else node.children) or ()
            if i >= len(kids):
                return
            node = self._now(kids[i])
            yield node

    def _taken_out(self, path: str, hand: _Hand, who: tuple[int, int]
                   ) -> None:
        """Refuse a mod's bytes that change ``path`` and its change by
        name that took that out."""
        why = (f"this mod's bytes of the record change {path}, and its "
               f"{hand.what} takes that out, so neither is written")
        self.conflicts.setdefault(hand.who, why)
        self.conflicts.setdefault(who, why)
        raise _Refuse(why)

    @staticmethod
    def _shown_bytes(node: C.Node | None) -> str:
        if node is None:
            return "bytes that leave it out"
        if node.kind in (C.INT, C.FLOAT):
            return f"the bytes' {node.value}"
        if node.kind == C.LIST and node.children and all(
                c.children is None for c in node.children):
            shown = repr(C.to_py(node))
            return "the bytes' " + (
                shown if len(shown) <= 200 else shown[:200] + "...")
        return "the bytes " + node.encode().hex()[:80]

    def _restate(self, key: int, made: _Made, edits: list[B.Edit],
                 inside: C.Node) -> None:
        """The values ``edits`` give in ``inside``, which has them already
        by name, are the bytes' too from here on."""
        me = self._bi.mod_id
        said = self._said.setdefault((key, me), {})
        root = self.T.tree(key)
        for e in edits:
            node, within = root.children[e.top], False
            old, new = made.fields[e.top]
            path = self.lazy.field_names()[e.top]
            for step in e.steps if e.data is not None else ():
                within = within or node is inside
                i = step[0] if isinstance(step, tuple) else step
                if node.kind != C.LIST:
                    path += f"[{i}]" if node.kind == C.ARRAY else \
                        f".{node.names[i]}"
                    node, old, new = (x.children[i] for x in (node, old, new))
                    continue
                path += f"[{i}]"
                j = self._pairs(made, e.top, old, new)[i]
                st = self._state(node)
                node = st.view(me)[j] if within else \
                    self._now(st.vanilla[i])
                old, new = old.children[i], new.children[j]
            if e.data is not None:
                said[(id(node), True)] = _Said(
                    node, e.data, None, True, path, self._shown_bytes(new),
                    made.who, True)

    def forget(self, bi: BatchIntent) -> None:
        """The record ``bi`` gives as bytes wasn't taken."""
        who = (bi.mod_id, bi.seq)
        for (_key, mod), got in self._made.items():
            if mod == bi.mod_id:
                got[:] = [m for m in got if m.who != who]
        for (_key, mod), said in self._said.items():
            if mod == bi.mod_id:
                for slot in [k for k, s in said.items() if s.who == who]:
                    del said[slot]

    def _speaker(self, now: dict[tuple[int, bool], _Said], node: C.Node,
                 by_bytes: bool) -> _Said | None:
        """What the current intent gave ``node``, or gave in it: the value
        it names, not the sign that there is one."""
        named = {slot[0]: n for n, slot in enumerate(self._pending)}
        return now.get((id(node), by_bytes)) or max(
            (x for x in now.values() if _inside(x.node, node)),
            key=lambda x: (named.get(id(x.node), -1), not _is_flag(x.node)),
            default=None)

    def whole_rows(self, key: int, lst: C.Node, given: C.Node) -> None:
        """Refuse a mod's bytes and the list of a shop's rows it gave whole
        by name when the two aren't the same."""
        me = self._bi
        s = self._said.get((key, me.mod_id), {}).get((id(lst), False))
        two = None if s is None else \
            self.hook.rows_differ(self, key, lst, given)
        if two is not None:
            path = _path_of(lst, self.T.tree(key))
            self._two_values("one place", (two[0], s.name, s.who), (
                two[1], path, (me.mod_id, me.seq)))

    def _is_hooks(self, key: int, lst: C.Node) -> bool:
        """Whether the table's hook has the rules of ``lst``."""
        root = self.T.tree(key)
        if self.hook is None or lst.parent is not root:
            return False
        name = self.lazy.field_names()[_index(root.children, lst)]
        return self.hook.owns(f"{self.lazy.cls}.{name}[]")

    def _whole_lists(self, key: int, attached: Callable[[C.Node], bool]
                     ) -> tuple[list[tuple[C.Node, _Made]],
                                list[tuple[C.Node, C.Node, _Made]]]:
        """The lists the current intent gives whole by name that the same
        mod's bytes change too: the ones that are what the bytes make of
        them, and the others, each with the bytes' own."""
        same, other = [], []
        if self._replay_ids is not None or _in_bytes(self._bi):
            return same, other
        for lst in self._whole_now:
            for made in self._made.get((key, self._bi.mod_id), ()):
                got = self._in_made(key, lst, made) if attached(lst) else None
                if got is None or got[0].encode() == got[1].encode():
                    continue
                if self._is_hooks(key, lst):
                    ok = self.hook.rows_differ(self, key, lst, got[1]) is None
                else:
                    ok = self._as_given(lst, got[1])
                if ok:
                    same.append((lst, made))
                else:
                    other.append((lst, got[1], made))
        return same, other

    def _agree(self, key: int) -> None:
        """Hold what the current intent gives by name against what the same
        mod gives in its bytes of the record, or the other way round. This
        one place judges it, after the change is made, by what became of
        each value the mod gave the other way:

        * it is there and has the value given: the mod says it twice;
        * it is there with another value: neither is written;
        * what it is in went out. If what the intent put in that place has
          the same values there, it is one change. Else neither is written,
          unless the value was only the game's own. The same goes for an
          element the mod took out by name of a list in there
          (``_agree_cuts``).

        A list given whole by name is held against the one the bytes make
        of the game's, whatever became of it (``_whole_lists``; when it was
        there before the bytes, ``_one_change``).

        A replay isn't asked what the base build judged already, nor is a
        base table built again from the op log, which has a mod's bytes as
        their edits only."""
        bi = self._bi
        if bi.mod_id not in self.bytes_mods:
            return
        attached = self._attached(key)
        by_bytes = _in_bytes(bi)
        me = (bi.mod_id, bi.seq)
        now = self._given_now(attached)
        said = self._said.get((key, bi.mod_id), {})
        changed = [s.node for s in self._said_now]
        for kind, n, _old in self._undo:
            if kind == "tree":
                changed.append(self._trees[n].holder)
            elif kind in ("val", "kids"):
                changed.append(n)
        #: ids of what changed, and of what that is in
        touched: set[int] = set()
        for n in changed:
            while n is not None and id(n) not in touched:
                touched.add(id(n))
                n = n.parent
        whole = {id(n) for n in self._whole_now}
        fresh = self._replay_ids is None
        keep: dict[tuple[int, bool], _Said] = {}
        given = {m.who for m in self._made.get((key, bi.mod_id), ())}
        same, differ = self._whole_lists(key, attached)
        judged = {id(x[0]) for x in (*same, *differ)}
        if by_bytes and fresh and (self.replay or me in given):
            self._agree_cuts(key)
        #: id of what went out -> the values the mod gave in it
        gone: dict[int, list[tuple[_Said, list[int]]]] = {}
        #: id of an element -> the one a list given whole now has for it
        anew = {id(a): b for a, b in self._rebuilt(key, {
            id(n): (n, old) for kind, n, old in reversed(self._undo)
            if kind == "kids"})}
        for slot, s in said.items():
            has = self._own_list(s.node) if s.order else s.node.encode()
            other = s.by_bytes != by_bytes and s.who != me \
                and (fresh or s.fresh) and (
                    self.replay or (s.who if s.by_bytes else me) in given)
            if other and any(m.who == s.who and _inside(s.node, x)
                             for x, m in same):
                continue
            if attached(s.node):
                if id(s.node) not in touched:
                    keep[slot] = s
                    continue
                if other and not s.holds(has) and (
                        not s.order or id(s.node) in whole
                        and id(s.node) not in judged):
                    mine = self._speaker(now, s.node, by_bytes)
                    self._two_values("one place", (s.shown, s.name, s.who), (
                        mine.shown if mine else
                        M.shorten(repr(C.to_py(s.node))),
                        mine.name if mine else str(bi.intent.field), me))
                keep[slot] = s if s.parts is not None else \
                    dataclasses.replace(s, data=has)
                new = now.get(slot)
                if new is not None and new.parts is not None:
                    new.parts = None if s.parts is None else \
                        new.parts | s.parts
            elif other and not s.is_games():
                root, way = s.node, []
                while id(root) not in self._swaps and id(root) not in anew \
                        and root.parent is not None:
                    way.append(next((i for i, c in enumerate(
                        root.parent.children or ()) if c is root), -1))
                    root = root.parent
                gone.setdefault(id(root), []).append((s, way[::-1]))
        for at, inside in gone.items():
            _old, path, new = self._swaps.get(
                at, (None, str(bi.intent.field), []))
            twins = next((t for t in (
                [self._down_new(key, _old, w, n) if by_bytes and _old
                 is not None else _down(n, w) for _s, w in inside]
                for n in new) if all(
                x is not None and s.holds(x.encode())
                for (s, _w), x in zip(inside, t, strict=True))), None)
            if twins is None and (at in anew or not (
                    _old is not None and _old.parent is not None
                    and _old.parent.kind == C.LIST)):
                # what it is in is there, with another value at that place
                for s, w in inside:
                    x = next((x for n in ([anew[at]] if at in anew else new)
                              if (x := _down(n, w))
                              is not None and x.desc == s.node.desc), None)
                    if x is None or _is_flag(x) or s.holds(x.encode()):
                        continue
                    name = f"{path}." + ".".join(
                        _names(_old, w)) if w and _old is not None else path
                    self._two_values("one place", (s.shown, s.name, s.who), (
                        self._shown_bytes(x) if by_bytes
                        else M.shorten(repr(C.to_py(x))), name, me))
            if twins is None:
                s = inside[0][0]
                for x in dict.fromkeys(
                        next((x for x in _up(s.node) if x.parent is not None
                              and x.parent.kind == C.LIST and _index(
                                  x.parent.children, x) is None), None)
                        for s, _w in inside) if not by_bytes else ():
                    at = x and self._games_place(key, x, {})
                    if at:
                        self._keep_one(key, x,
                                       self._shown_place(key, at[:-1]), me)
                why = (f"this mod gives {s.name} the value {s.shown}, and "
                       f"its bytes of the record leave out what that is in "
                       f"({path})") if by_bytes else (
                    f"this mod's bytes of the record change {s.name}, and "
                    f"its {bi.intent.op} of {path} takes that out")
                why += ", so neither is written"
                self.conflicts.setdefault(s.who, why)
                self.conflicts.setdefault(me, why)
                raise _Refuse(why)
            for (s, _w), x in zip(inside, twins, strict=True):
                keep[(id(x), s.by_bytes)] = dataclasses.replace(s, node=x)
        for lst, its, made in differ:
            by = self._speaker(now, lst, False)
            self._two_values("one place", (
                self._shown_bytes(its), _path_of(lst, self.T.tree(key)),
                made.who), (by.shown, by.name, me))
        self._said[(key, bi.mod_id)] = {**keep, **now}
        for lst, made in same:
            self._restate(key, made, [
                e for e in made.edits
                if any(n is lst for n in self._way(key, e))], lst)

    def _down_new(self, key: int, old: C.Node, way: list[int], new: C.Node
                  ) -> C.Node | None:
        """What is in ``new``, which the current mod's bytes put in the
        place of ``old``, for what ``old`` has at the child positions
        ``way``. An element of a list is the one it is by its values, and
        only else the one at its place: the bytes may have moved it."""
        up = {id(c): (n, was) for kind, n, was in reversed(self._undo)
              if kind == "kids" for c in was}
        for i in way:
            if not 0 <= i < len(old.children or ()) or old.desc != new.desc:
                return None
            at = i
            if old.kind == C.LIST:
                pairs = self._same_things(key, old, old.children,
                                          new.children, True, up)
                at = next((j for j, x in pairs.items() if x == i), i)
                if pairs.get(at, i) != i:
                    return None
            if at >= len(new.children or ()):
                return None
            old, new = old.children[i], new.children[at]
        return new

    def _agree_cuts(self, key: int) -> None:
        """The same for what the mod took out by name of a list in
        something its bytes take out or put in anew (``_swaps``): there is
        no value left there to hold against them. What the bytes put there
        lacks it too (one change), or neither is written."""
        up: dict[int, tuple[C.Node, list[C.Node]]] = {}
        for kind, n, was in self._undo:
            for c in was if kind == "kids" else ():
                up.setdefault(id(c), (n, was))
        for old, path, new in self._swaps.values():
            if not self._cuts_in(old):
                continue
            holder, was = up.get(id(old), (old.parent, []))
            if not new and holder is not None and holder.kind == C.LIST:
                # (it may be any of the ones the bytes put elsewhere)
                had = {id(c) for c in was}
                new = [c for c in holder.children if id(c) not in had]
            for h, lst in self._still_there(key, old, new, up):
                at = self._games_place(key, lst, up)
                self._keep_one(key, h.node, self._shown_place(key, at)
                               if at else path, h.who)
                why = (f"this mod's {h.what} takes an element out, and its "
                       f"bytes of the record put {path} in anew with that "
                       f"element in it, so neither is written")
                self.conflicts.setdefault(h.who, why)
                self.conflicts.setdefault((self._bi.mod_id, self._bi.seq),
                                          why)
                raise _Refuse(why)

    def _own_cuts(self, lst: C.Node) -> list[_Hand]:
        """The changes by name of the current mod's own that took an
        element out of ``lst``."""
        return [h for h in self._cuts.get(id(lst), ())
                if h.mod_id == self._bi.mod_id and not h.by_bytes]

    def _cuts_in(self, node: C.Node) -> bool:
        return bool(self._own_cuts(node)) or any(
            map(self._cuts_in, node.children or ()))

    def _cut_and_changed(self, key: int, lst: C.Node, cuts: list[_Hand],
                         was: list[C.Node], new: list[C.Node],
                         pairs: dict[int, int],
                         up: dict[int, tuple[C.Node, list[C.Node]]]
                         ) -> Iterator[_Hand]:
        """Those of ``cuts`` whose element a mod's bytes seem to have with
        other values: one of ``new`` that is none of the game's (``was``,
        ``pairs``: new place -> old place) is like it, and like no other
        that went as much. (A drop of another item is another drop.)"""
        at = self._games_place(key, lst, up)
        if at is not None and len(at) == 1 and isinstance(_elem_keys(self)(
                at[0], self._games_field(key, at[0])), B.Sure):
            return
        fresh = [x for j, x in enumerate(new) if j not in pairs]
        kept = set(pairs.values())
        gone = [e for i, e in enumerate(was) if i not in kept]
        for h in cuts:
            if self._games_index(lst, h.node) in (None, *kept):
                continue
            e = C.decode_value(h.node.desc, _was(h.node))
            for x in fresh:
                n = B._apart(e, x)
                if 2 * n < B._size(e) and all(B._apart(y, x) >= n
                                             for y in gone):
                    yield h
                    break

    def _still_there(self, key: int, old: C.Node, new: list[C.Node],
                     up: dict[int, tuple[C.Node, list[C.Node]]]
                     ) -> Iterator[tuple[_Hand, C.Node]]:
        """What the current mod took out by name of the lists in ``old``
        that one of ``new``, any of which may be ``old`` now, still has,
        as it was or with other values: (the change, its list)."""
        new = [n for n in new if n.desc == old.desc]
        if not new or not self._cuts_in(old):
            return
        if old.kind != C.LIST:
            for i, c in enumerate(old.children):
                yield from self._still_there(key, c, [
                    n.children[i] for n in new if i < len(n.children)], up)
            return
        van = self._state(old).vanilla
        raw = [_was(e) for e in van]
        cuts = self._own_cuts(old)
        was = [C.decode_value(e.desc, x)
               for e, x in zip(van, raw, strict=True)]
        for n in new:
            pairs = self._same_things(key, old, was, n.children, True, up)
            left = [raw[i] for i in pairs.values()]
            for h in cuts:
                # (of several alike it doesn't matter which is gone)
                its = _was(h.node)
                if left.count(its) > raw.count(its) - sum(
                        _was(x.node) == its for x in cuts):
                    yield h, old
            yield from ((h, old) for h in self._cut_and_changed(
                key, old, cuts, was, n.children, pairs, up))
            at = {i: j for j, i in pairs.items()}
            for c in old.children:
                j = at.get(_index(van, self._origins(c)[-1]))
                yield from self._still_there(
                    key, c, [n.children[j]] if j is not None else [
                        x for k, x in enumerate(n.children)
                        if k not in pairs], up)

    def set_leaf(self, n: C.Node, v: Any) -> None:
        p = n.parent
        if p is not None and p.kind == C.VARIANT and p.children[0] is n \
                and n.value != 0 and v != n.value:
            self._keep_condition(p)
        if p is not None and p.children and p.children[0] is n \
                and p.kind in (C.OPT, C.VARIANT):
            self._log_kids(p)
        self._log_val(n)
        C.set_node(n, v)
        if p is not None and p.desc == "LocalizableString":
            self._string_now += [(p, i) for i in (1, 2) if p.children[i] is n]

    def insert(self, lst: C.Node, pos: int, elem: Any) -> C.Node:
        self._log_kids(lst)
        st = self._state(lst)
        node = self._list_insert(lst, pos, elem)
        st.added_by[id(node)] = (self._bi.mod_id if self._bi else -1,
                                 self._bi.seq if self._bi else -1,
                                 self._added_n)
        self._created[(self._bi.mod_id if self._bi else -1,
                       self._bi.seq if self._bi else -1,
                       self._added_n)] = node
        self._added_n += 1
        return node

    @staticmethod
    def _list_insert(lst: C.Node, pos: int, elem: Any) -> C.Node:
        inner = lst.plan[1]
        new = C._coerce(inner, C._plan(inner), elem)
        new.parent = lst
        lst.children.insert(pos, new)
        lst._touch()
        return new

    def remove(self, lst: C.Node, elem: C.Node) -> None:
        pos = _pos_of(lst, elem)
        if pos is None:
            return
        self._log_kids(lst)
        lst.children.pop(pos)
        lst._touch()

    def _check_refs(self) -> None:
        """Refuse the current intent when, after it, a value it could
        have changed names a record whose every add in this Apply was
        refused, at a member the reference catalog says may name that
        table (``CAT.judge``). What it could have changed comes from its
        undo log: each leaf it set (only the views of it that changed),
        each element it added, and everything under the struct holding a
        VARIANT tag or OPT flag it set (the tag decides what the members
        there mean), all read as they are now. With ``capture``, also
        keep the values it left at members that may name a record of a
        table this Apply adds to (``ref_seen``). When it names several
        refused records, the reason names the most direct one
        (``_first_cause``)."""
        if self.cat is None or (not self._failed_any and not self.capture):
            return
        scopes: list[tuple[C.Node, Any]] = []
        first: dict[int, Any] = {}
        #: list -> its elements that every state of it so far has (a list
        #: an intent adds hundreds of elements to is in the undo log as
        #: often), and the context path of its elements
        rest: dict[int, list[C.Node]] = {}
        paths: dict[int, str | None] = {}
        for kind, n, old in self._undo:
            if kind == "val":
                first.setdefault(id(n), old)
            elif kind == "kids" and n.children is not None \
                    and n.plan[0] not in (C.VARIANT, C.OPT):
                left = rest.get(id(n), n.children)
                if all(map(operator.is_, left, old)) \
                        and len(left) <= len(old):
                    rest[id(n)] = left
                    continue
                was = {id(o) for o in old}
                scopes.extend((c, _NEW) for c in left if id(c) not in was)
                rest[id(n)] = [c for c in left if id(c) in was]
        n_kids = len(scopes)
        for kind, n, old in self._undo:
            if kind == "val":
                sc = CAT.scope_of(n)
                scopes.append((n, first[id(n)]) if sc is n else (sc, _NEW))
            elif kind == "kids" and n.children is not None \
                    and n.plan[0] in (C.VARIANT, C.OPT):
                scopes.append((CAT.scope_of_holder(n), _NEW))
        cat, add_keys = self.cat, self.add_keys
        seen: set[int] = set()
        keep: list[tuple[int, str]] = []
        hits: list[tuple[str, int, str]] = []
        for i, (sc, old) in enumerate(scopes):
            if id(sc) in seen:
                continue
            seen.add(id(sc))
            p = sc.parent
            if i < n_kids and p is not None \
                    and p.plan[0] in (C.LIST, C.ARRAY):
                # an element its list holds now: one path for them all
                if id(p) not in paths:
                    up = CAT.ctx_of(p)
                    paths[id(p)] = None if up is None else up + "[]"
                ctx = paths[id(p)]
            else:
                ctx = CAT.ctx_of(sc)
            if ctx is None:
                continue
            was: dict[str, int] = {}
            if old is not _NEW and sc.children is None:
                # a leaf it set: only the views whose value changed
                try:
                    was = {suf: v for suf, v, _o in
                           CAT.views(_leaf_as(sc, old))}
                except Exception:  # noqa: BLE001  (judge every view)
                    was = {}
            out: list = []
            CAT.walk(sc, ctx, out)
            for c, leaf in out:
                for suf, v, ones in CAT.views(leaf):
                    if v == 0 or v == ones or was.get(suf) == v:
                        continue
                    bad = v in self._failed_any
                    if not bad and (not self.capture or (
                            add_keys is not None and v not in add_keys)):
                        continue
                    m = c + suf
                    e = cat.get(m, CAT.UNKNOWN)
                    if e is not CAT.UNKNOWN and not e:
                        continue            # proven not a reference
                    if self.capture:
                        keep.append((v, m))
                    if not bad:
                        continue
                    t = CAT.judge(e, v, self.failed, self.live_in,
                                  self.live_any)
                    if t is not None:
                        hits.append((t, v, m))
        if hits:
            t, v, m = self._first_cause(hits)
            bi = self._bi
            if bi is not None:
                self.ref_hits[(bi.mod_id, bi.seq)] = (t, v)
                self.ref_ctx[(bi.mod_id, bi.seq)] = m
            raise _Refuse(ref_why(t, v, self.failed[t][v],
                                  bi.mod_id if bi else -1))
        for v, m in keep:
            self.ref_seen.setdefault(v, set()).add(m)

    def _first_cause(self, hits: list[tuple[str, int, str]]
                     ) -> tuple[str, int, str]:
        """Of the refused records an intent names (``(table, key,
        member)``, in the order met), the one its reason names: one whose
        add didn't fail through the record this intent changes, then the
        one with the shortest chain to the add refused for its own
        reason, then the first met."""
        it = self._bi.intent if self._bi is not None else None
        own: set[tuple[str, int]] = set()
        if it is not None:
            k = add_key(it)
            if k is None and _is_int(it.key):
                k = it.key
            if k is not None:
                own.add((self._base, k))

        def rank(ih: tuple[int, tuple[str, int, str]]) -> tuple:
            i, (t, v, _m) = ih
            node: tuple[str, int] | None = (t, v)
            back, n, seen = False, 0, set()
            while node is not None and node not in seen:
                seen.add(node)
                back = back or node in own
                fa = self.failed.get(node[0], {}).get(node[1])
                node = fa.via if fa is not None else None
                n += 1
            return (back, n, i)
        return min(enumerate(hits), key=rank)[1]

    def audit(self, keys: Iterable[int]) -> None:
        """Walk the final tree of every record in ``keys`` and keep in
        ``audit_hits`` each value the reference check would refuse
        (tests only: there should be none)."""
        if self.cat is None or not self._failed_any:
            return
        for k in sorted(keys):
            if not self.T.has(k):
                continue
            out: list = []
            CAT.walk(self.T.tree(k), "", out)
            for c, leaf in out:
                for suf, v, ones in CAT.views(leaf):
                    if v == 0 or v == ones or v not in self._failed_any:
                        continue
                    t = CAT.judge(self.cat.get(c + suf, CAT.UNKNOWN), v,
                                  self.failed, self.live_in, self.live_any)
                    if t is not None:
                        self.audit_hits.append((k, c + suf, v, t))

    # -- the ledger -----------------------------------------------------

    def _state(self, lst: C.Node) -> _ListState:
        st = self.lists.get(id(lst))
        if st is None or st.lst is not lst:
            st = self.lists[id(lst)] = _ListState(lst)
        return st

    def _identity(self, key: int, lst: C.Node, elem: C.Node, st: _ListState
                  ) -> list:
        """A JSON-safe identity for ``elem`` that a replay on another copy
        of the table can find: the hook's, else the bytes the game has for
        it and which of the elements with those bytes it is, and the same
        with its bytes now, where a mod changed it. (Those alone don't
        tell it from an element of the copy's own that has the value a mod
        gave this one.)"""
        if self._bi is not None and self._bi.copies == ():
            return []           # for this table only: nothing replays it
        if id(elem) in st.added_by:
            return ["n", *st.added_by[id(elem)]]
        hid = self.hook.identity(self, key, lst, elem) if self.hook else None
        if hid is not None:
            same = [e for e in st.vanilla
                    if self.hook.identity(self, key, lst, e) == hid]
            occ = next(i for i, e in enumerate(same) if e is elem)
            return ["h", list(hid) if isinstance(hid, tuple) else hid, occ]
        out: list = ["b"]
        for raw_of in (_was, C.Node.encode) if elem.dirty else (_was,):
            raw = raw_of(elem)
            same = [e for e in st.vanilla if raw_of(e) == raw]
            out += [raw.hex(),
                    next((i for i, e in enumerate(same) if e is elem), 0)]
        return out

    def _find_identity(self, key: int, lst: C.Node, ident: list
                       ) -> C.Node:
        st = self._state(lst)
        if ident[0] == "n":
            node = self._created.get(tuple(ident[1:]))
            if node is None or _pos_of(lst, node) is None:
                raise _Refuse("an element this mod added has no twin here")
            return node
        if ident[0] == "h":
            want = tuple(ident[1]) if isinstance(ident[1], list) else ident[1]
            same = [e for e in st.vanilla
                    if self.hook.identity(self, key, lst, e) == want]
        else:
            raw = bytes.fromhex(ident[1])
            same = [e for e in st.vanilla if _was(e) == raw]
            if len(same) <= ident[2] and len(ident) > 3:
                raw, ident = bytes.fromhex(ident[3]), ["b", *ident[3:]]
                same = [e for e in st.vanilla if e.encode() == raw]
        if len(same) <= ident[2]:
            what = self.hook.describe(want) if ident[0] == "h" and self.hook \
                else "the element"
            raise _Refuse(f"{what} has no twin in {self.lazy.stem}")
        node = same[ident[2]]
        if _pos_of(lst, node) is None:
            raise _Refuse("the element was removed")
        return node

    def viewed(self, lst: C.Node, i: int, mod_id: int) -> C.Node:
        """Element ``i`` of ``lst`` as mod ``mod_id`` sees the list."""
        st = self._state(lst)
        view = st.view(mod_id)
        n = len(view)
        j = i + n if i < 0 else i
        if not 0 <= j < n:
            raise _Refuse(f"the list has {n} element(s) for this mod; there "
                          f"is no element {i}")
        if _pos_of(lst, view[j]) is None:
            who = st.removed_by.get(id(view[j]), "another mod")
            raise _Refuse(f"element {i} was removed by '{who}'")
        return view[j]

    def index_fn(self, key: int) -> Callable[[C.Node, int], tuple]:
        bi = self._bi

        def fn(lst: C.Node, i: int) -> tuple[C.Node, int]:
            st = self._state(lst)
            if self._replay_ids is not None:
                if not self._replay_ids:
                    raise _Refuse("the replayed path has more list steps "
                                  "than were recorded")
                node = self._find_identity(key, lst, self._replay_ids.pop(0))
            else:
                self._known_place(st, i)
                node = self.viewed(lst, i, bi.mod_id)
                self._ids.append(self._identity(key, lst, node, st))
            return node, _pos_of(lst, node)
        return fn

    # -- resolution -----------------------------------------------------

    def resolve(self, key: int, path: str, *, create: bool = False
                ) -> N.Resolved:
        """``path`` in record ``key`` (a name refused for writing comes
        back with ``write_refusal`` set; every writer checks it)."""
        tree = self.T.tree(key)

        def mk(opt: C.Node) -> None:
            self.set_leaf(opt.children[0], 1)
            self._fresh.add(id(opt))

        try:
            r = N.resolve(cls=self.lazy.cls, build=self.lazy.layout,
                          game=self.game, stem=self.lazy.stem,
                          field_names=self.lazy.field_names(), tree=tree,
                          path=path, index_fn=self.index_fn(key),
                          create=mk if create else None)
        except N.NameRefused as exc:
            raise _Refuse(str(exc)) from None
        if r.positional:
            raise _Refuse(_unverified(r, self.game))
        return r

    def resolve_member(self, key: int, elem: C.Node, shape: str, name: str,
                       *, create: bool = True) -> N.Resolved:
        def mk(opt: C.Node) -> None:
            self.set_leaf(opt.children[0], 1)
            self._fresh.add(id(opt))
        try:
            r = N.resolve_in(cls=self.lazy.cls, build=self.lazy.layout,
                             node=elem, shape=shape, path=name,
                             create=mk if create else None)
        except N.NameRefused as exc:
            raise _Refuse(str(exc)) from None
        if r.positional:
            raise _Refuse(_unverified(r, self.game))
        return r

    # -- values ---------------------------------------------------------

    def _kind(self, key: int, node: C.Node) -> str:
        if node.kind != C.INT or node.plan[2] not in (4, 8):
            return "int"
        if self.replay and not self.first_look \
                or self.T.record(key).span is None:
            # A replay trusts the base run's answer; an added record has
            # no vanilla values (its source's are the same shape).
            return "int"
        tree = self.T.tree(key)
        # (the shape first: a path counts the elements before it, and a mod
        # may add hundreds to a list of thousands)
        return self.T._kinds.get(C._shape_of(node, tree)) \
            or self.T.number_kind(key, _path_of(node, tree))

    #: words in a field's name that say it holds a hash, a name or a key,
    #: never a float (random hash bits often read as floats)
    _NOT_FLOAT = frozenset({"hash", "string", "name", "path", "key", "tag",
                            "icon", "info", "group", "id", "lookup",
                            "event"})

    def _float_doubt(self, key: int, node: C.Node, r: N.Resolved | None
                     ) -> str | None:
        """Why a floating-point value isn't written into ``node``, a 4-byte
        field the game's values make ``"float"``, or None: its name (or
        its list's) mustn't say hash, name, key and the like, and at
        least 9 in 10 of the game's values there must read as floats
        (about 1 in 5 random hashes do)."""
        names = []
        n = node
        while n is not None and n.parent is not None:
            p = n.parent
            if p.kind == C.STRUCT and p.names:
                i = next(j for j, c in enumerate(p.children) if c is n)
                names.append(str(p.names[i]))
            n = p
        if r is not None:
            names.append(r.top_name)
            names.extend(str(x) for x in r.path.split("."))
        bad = next((x for x in names
                    if self._NOT_FLOAT & {w.lower() for w in re.findall(
                        r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])", x)}), None)
        if bad:
            return f"its name ({bad}) says it holds a hash, a name or a key"
        seen, look = self.T.float_share(key, _path_of(node, self.T.tree(key)))
        if 10 * look < 9 * seen:
            return (f"only {look} of the game's {seen} values there read as "
                    f"floats")
        return None

    def encode_int(self, key: int, node: C.Node, v: Any, r: N.Resolved | None
                   ) -> int:
        w, signed = node.plan[2], node.plan[3]
        ntype = r.ntype if r is not None else None
        tf = r.transform if r is not None else None
        if tf == "empty_hash" and isinstance(v, str):
            # DMM's text condition: only the empty one has a known 2.07
            # value (the table's one value, see table_aliases_207)
            if v:
                raise _Refuse(
                    f"{v!r}: on {self.game} this field holds a 32-bit hash "
                    f"of the condition text, and only the empty text's is "
                    f"known (0xEAC5E173, on every record), so only '' is "
                    f"written")
            v = EMPTY_HASH
        if tf == "disc_tag" and isinstance(v, str) \
                and v.startswith("Disc") and v[4:].isdigit():
            v = int(v[4:])
        if tf == "zero_flag":
            if not isinstance(v, (int, float)) or v not in (0, 1):
                raise _Refuse(f"{r.display} is a yes or no (1 or 0), not "
                              f"{v!r}")
            return 0 if v else int(node.value) or _FLAG_NO
        if tf == "fixed24":
            if not _is_int(v):
                raise _Refuse(f"{v!r} isn't a whole number")
            v = v << 24
            ntype = ntype or f"u{8 * w}"
        if tf == "f32bits" and isinstance(v, float):
            v = struct.unpack("<I", _pack_float(v, "<f"))[0]
            ntype = ntype or "u32"
        if isinstance(v, bool):
            if w != 1:
                raise _Refuse(f"true/false only goes into a 1-byte field; "
                              f"this one is {w} bytes")
            v = int(v)
        if ntype in ("f32", "f64"):
            if not _num(v):
                raise _Refuse(f"{v!r} isn't a number")
            fmt = _INT_FMT[ntype]
            if struct.calcsize(fmt) != w:
                raise _Refuse(f"a {ntype} doesn't fit this {w}-byte field")
            return int.from_bytes(_pack_float(v, fmt), "little")
        # 0 has the same bytes as a whole number and as a float, so the
        # field's number type doesn't matter for it (-0.0 has others)
        zero = _num(v) and v == 0 and math.copysign(1, v) > 0
        if self._strict and ntype is None and not zero \
                and not (r is not None and r.view is not None):
            fl = self._strict_number(key, node, v)
            if fl is not None:
                return fl
        elif ntype is None and not zero \
                and not (r is not None and r.view is not None):
            kind = self._kind(key, node)
            if kind == "blind" and _is_int(v):
                raise _Refuse(
                    "every record of the game's table holds 0 or all ones "
                    "(-1) here, which read the same as whole numbers and as "
                    "floating-point numbers, so the field's number type is "
                    "unknown and a whole number written there could be the "
                    "wrong encoding")
            if kind == "float":
                if isinstance(v, float) and w == 4:
                    why = self._float_doubt(key, node, r)
                    if why:
                        raise _Refuse(
                            f"the layout gives only this field's width, and "
                            f"{why}, so {v} isn't written as a "
                            f"floating-point number")
                    return int.from_bytes(_pack_float(v, "<f"), "little")
                raise _Refuse(
                    "at least half of the game's values here read as "
                    "floating-point numbers"
                    + (" (a double or two 32-bit floats)" if w == 8 else "")
                    + ", and the layout gives only the width, so a "
                    + ("whole number" if _is_int(v) else "value")
                    + " written there could be the wrong encoding")
        if isinstance(v, float):
            if not v.is_integer():
                raise _Refuse(f"{v} isn't a whole number, and the layout "
                              f"gives this field's width ({w} bytes), not a "
                              f"floating-point type")
            v = int(v)
        if not _is_int(v):
            raise _Refuse(f"the value {v!r} isn't a whole number")
        if ntype in _INT_FMT and int(ntype[1:]) == 8 * w:
            v = self._with_sign(v, ntype, r)
            _int_range(v, ntype)
        lo_s, hi_u = -(1 << (8 * w - 1)), (1 << (8 * w)) - 1
        if not lo_s <= v <= hi_u:
            raise _Refuse(f"{v} doesn't fit in the field's {w} byte"
                          f"{'s' if w > 1 else ''}")
        if signed:
            if v > (1 << (8 * w - 1)) - 1:
                v -= 1 << (8 * w)
        elif v < 0:
            v += 1 << (8 * w)
        return v

    def _with_sign(self, v: Any, ntype: str, r: N.Resolved, *,
                   view: bool = False) -> Any:
        """``v``, a number a mod sets in a signed 64-bit value: as some
        tools export one below 0, without its sign, it is that number.
        Only for amounts a mod can mean: 9999999999999999999 is a number
        too large for the value, not -8446744073709551617. In a ``view``
        a signed 32-bit number is given that way too."""
        full = 1 << (32 if ntype == "i32" else 64)
        least = full >> 1 if ntype == "i32" else full - (1 << 53)
        if not (ntype == "i64" or view and ntype == "i32") \
                or not _is_int(v) or not least <= v < full:
            return v
        nv = v - full
        self.notes.append(
            f"'{self._bi.mod_name if self._bi else ''}': "
            f"{r.display or r.path or 'the value'} holds numbers below 0 "
            f"too, and {v} is how {nv} reads without its sign, so {nv} is "
            f"written")
        return nv

    def _strict_number(self, key: int, node: C.Node, v: Any) -> int | None:
        """The bits to write for ``v`` in a record built from its fields
        when ``node`` holds a float32, None when it holds a whole number;
        refused when the game's values don't show which."""
        w = node.plan[2]
        if w not in (4, 8):
            return None
        if _is_int(v) and v == _ones(node):
            return None         # no floating-point number has this value
        kind = RF.strict_kind(self.lazy, self.layouts, key, node)
        where = _path_of(node, self.T.tree(key))
        if kind == "float":
            if isinstance(v, float):
                try:
                    return int.from_bytes(struct.pack("<f", v), "little")
                except OverflowError:
                    raise _Refuse(f"{where}: {v!r} is too large for its "
                                  f"4-byte floating-point number") from None
            raise _Refuse(
                f"{where} holds a floating-point number on {self.game}, so "
                f"{v!r} has to be given as one ({v!r}.0) or it could be the "
                f"wrong encoding")
        if kind == "blind" and _is_int(v) and v == -1:
            return None         # the one other value the game holds there
        if kind != "int":
            raise _Refuse(
                f"{where}: the game's values there don't show whether it "
                f"holds a whole number or a floating-point one, so {v!r} "
                f"could be the wrong encoding")
        if isinstance(v, float):
            raise _Refuse(f"{where} holds a whole number on {self.game}, "
                          f"not {v!r}")
        return None

    def _check_only(self, r: N.Resolved, v: Any) -> None:
        """Refuse a value a name isn't proven for (``only``), or that
        isn't a key of the table the name points into (``refs``)."""
        for name, stem, none, gone in r.refs:
            for k in v if isinstance(v, list) else [v]:
                if isinstance(k, float) and k.is_integer():
                    k = int(k)          # (written as that number)
                if not _is_int(k) or k in none \
                        or self.live_in is None:
                    continue
                live = self.live_in(stem, k)
                fa = self.failed.get(stem, {}).get(k)
                if fa is not None and not live:
                    bi = self._bi
                    if bi is not None:
                        self.ref_hits[(bi.mod_id, bi.seq)] = (stem, k)
                    raise _Refuse(ref_why(stem, k, fa,
                                          bi.mod_id if bi else -1))
                # (asked for a live one too: its add may still fail)
                if not self.new_in(stem, k) and not live:
                    if gone and self.no_dlc:
                        raise _Refuse(
                            f"the text {name} names isn't in {self.game} "
                            f"without its DLC ({k}). It may be one of the "
                            f"DLC, which isn't installed, or one of an older "
                            f"version of the game")
                    if gone:
                        raise _Refuse(
                            f"{name} names a text {self.game} doesn't have "
                            f"any more ({k}). The mod was made for an older "
                            f"version of the game and needs an update by its "
                            f"author")
                    raise _Refuse(f"{name} is a key of {stem} on "
                                  f"{self.game}, and {k} isn't one")
        for name, ok, why in r.only:
            if v == [] and [] in ok:
                continue
            if not (_is_int(v) or isinstance(v, bool)) or int(v) not in ok:
                shown = ("an empty list" if ok[0] == [] else str(ok[0])) \
                    if len(ok) == 1 else \
                    "a value the game's own records hold there" \
                    if len(ok) > 16 else f"one of {', '.join(map(str, ok))}"
                raise _Refuse(f"{name} can only be {shown}, not {v!r}: {why}")

    def write_view(self, key: int, r: N.Resolved, v: Any, *,
                   op: str = "set") -> None:
        node, view = r.node, r.view
        if isinstance(v, str) and view.width == 8 \
                and re.fullmatch(r"-?[0-9]{1,20}", v):
            v = int(v)          # tools that lose digits past 2**53 quote it
        self._before_named_write(r, v if op == "set" else (op, v))
        if node.kind == C.INT:
            raw = bytearray(struct.pack(node.plan[1], node.value))
        elif node.kind == C.BYTES:
            raw = bytearray(node.value)
        else:
            raise _Refuse(f"a view needs a fixed value, not a "
                          f"{node.kind_name}")
        w = view.width
        if view.offset + w > len(raw):
            raise _Refuse(f"the view at {view.offset} of {w} bytes runs past "
                          f"the {len(raw)}-byte value")
        fmt = _INT_FMT[view.ntype]
        cur = struct.unpack_from(fmt, raw, view.offset)[0]
        nv = self._combine(op, cur, v, view.ntype, r)
        if op == "set":
            nv = self._with_sign(nv, view.ntype, r, view=True)
        self._check_only(r, nv)
        if r.note and self._bi is not None:
            self._sums.append((self._bi.mod_name, "placed", key, r.note, 1))
        try:
            if view.ntype in ("f32", "f64"):
                raw[view.offset:view.offset + w] = _pack_float(nv, fmt)
            else:
                if isinstance(nv, bool) or not _is_int(nv):
                    raise _Refuse(f"{nv!r} isn't a whole number")
                _int_range(nv, view.ntype)
                struct.pack_into(fmt, raw, view.offset, nv)
        except struct.error:
            raise _Refuse(f"{nv} doesn't fit a {view.ntype}") from None
        if r.group:
            # one value held in every view of the group: the game can't
            # tell them apart, so a write sets them all
            self.claim((id(node), "group"), r.display or "", nv,
                       "the parts of one value")
            for g in r.group:
                struct.pack_into(_INT_FMT[g.ntype], raw, g.offset, nv)
        self._parts_now += [(node, g.offset, g.width)
                            for g in (view, *r.group)]
        self._numbers_now.setdefault(id(node), set()).add(frozenset(
            (g.offset, g.offset + g.width) for g in (view, *r.group)))
        if node.kind == C.INT:
            self.set_leaf(node, struct.unpack(node.plan[1], bytes(raw))[0])
        else:
            self.set_leaf(node, bytes(raw))

    def _combine(self, op: str, cur: Any, v: Any, ntype: str | None,
                 r: N.Resolved | None) -> Any:
        if op == "set":
            if r is not None and r.transform == "fixed24":
                if not _is_int(v):
                    raise _Refuse(f"{v!r} isn't a whole number")
                return v << 24
            return v
        if r is not None and r.transform == "zero_flag":
            raise _Refuse(f"{r.display} is a yes or no (1 or 0), so only a "
                          f"set changes it, not {op}")
        if not _num(v):
            raise _Refuse(f"{op} needs a number, not {v!r}")
        if isinstance(v, float) and not math.isfinite(v):
            raise _Refuse(f"{v!r} isn't a number a field can hold")
        if not _num(cur):
            raise _Refuse("the current value isn't a number")
        if op == "add":
            self._guard(cur, cur + v, ntype)
            return cur + v
        # scale: whole numbers round half away from zero
        out = cur * v
        self._guard(cur, out, ntype)
        if ntype in ("f32", "f64"):
            return out
        rounded = math.floor(abs(out) + 0.5) * (1 if out >= 0 else -1)
        if rounded != out:
            self.notes.append(
                f"'{self._bi.mod_name}': scale by {v} on {cur} gave {out}, "
                f"rounded to {rounded}")
        return rounded

    def _guard(self, cur: Any, out: Any, ntype: str | None = None) -> None:
        """DMM's ``guard_max``: what DMM does past it (caps the result,
        or leaves the value) isn't known, so a change it would touch is
        refused; below it every reading writes the same value."""
        g = getattr(self._bi.intent, "guard_max", None) if self._bi else None
        if g is None:
            return
        if not _num(g):
            raise _Refuse(f"guard_max {g!r} isn't a number")
        if _as_stored(cur, ntype) > _as_stored(g, ntype) \
                or _as_stored(out, ntype) > _as_stored(g, ntype):
            raise _Refuse(
                f"this value ({_shown(cur, ntype)}) would become "
                f"{_shown(out, ntype)}, past the mod's "
                f"guard_max {g}; whether DMM caps it at {g} or leaves it "
                f"unchanged isn't known, so it isn't written")

    def set_node_value(self, key: int, node: C.Node, v: Any,
                       r: N.Resolved | None, *, shape: str = "") -> None:
        """Set ``node`` (in record ``key``) from the JSON value ``v``."""
        k = node.kind
        if r is not None and r.keep:
            # first: a name placed by position only never changes its slot,
            # whichever form the value has
            self._part_of_new(r)
            self._keep_write(key, node, v, r, shape)
            return
        if k == C.LIST and self.hook is not None and not self._strict:
            v = self.hook.list_value(self, key, node, v)
        if r is not None:
            self._part_of_new(r)
        if is_raw(v) and k in (C.INT, C.FLOAT, C.BYTES):
            self._set_raw(node, v, r)
            return
        if r is not None and r.view is not None:
            if isinstance(v, dict) and r.group:
                self._set_group(key, r, v)
                return
            self.write_view(key, r, v)
            return
        if r is not None and r.spread:
            # one name for several values side by side
            if not isinstance(v, list) or len(v) != len(r.spread):
                raise _Refuse(f"{r.display} is {len(r.spread)} values, not "
                              f"{v!r}")
            for name, x in zip(r.spread, v, strict=True):
                rr = self.resolve_member(key, node, r.shape, name)
                self.set_node_value(key, rr.node, x, rr, shape=rr.shape)
            return
        if r is not None and (r.only or r.refs):
            self._check_only(r, v)
        if r is not None:
            self._before_named_write(r, v)
        if k == C.INT and self._strict and isinstance(v, list) \
                and len(v) == 2 and all(isinstance(x, float) for x in v) \
                and RF.strict_kind(self.lazy, self.layouts, key,
                                   node) == "floats":
            # two float32s in one 8-byte value
            self.set_leaf(node, struct.unpack(
                node.plan[1], struct.pack("<2f", *v))[0])
        elif k == C.INT:
            nt = self._elem_types.get(shape)
            if nt is not None and (r is None or r.ntype is None):
                r = dataclasses.replace(
                    r or N.Resolved(node, "", -1, "", shape), ntype=nt)
            self.set_leaf(node, self.encode_int(key, node, v, r))
            if self._fills and r is not None:
                self._named_now[id(node)] = (node, r.display)
        elif k == C.FLOAT:
            _pack_float(v, node.plan[1])
            self.set_leaf(node, float(v))
        elif k == C.BYTES and r is not None \
                and r.transform in ("f32list", "u32list") \
                and isinstance(v, list):
            # a fixed run of float32s / u32s given as numbers
            size = node.plan[1]
            fl = r.transform == "f32list"
            ok = all(_num(x) if fl else
                     (_is_int(x) and 0 <= x < 1 << 32) for x in v)
            if len(v) * 4 != size or not ok:
                raise _Refuse(f"this value is {size // 4} "
                              f"{'numbers' if fl else 'u32'}, not {v!r}")
            self.set_leaf(node, b"".join(
                _pack_float(x, "<f") if fl else struct.pack("<I", x)
                for x in v))
        elif k == C.BYTES:
            self.set_leaf(node, _hexbytes(v, node.plan[1]))
        elif k == C.CSTRING:
            if isinstance(v, str):
                self.set_leaf(node, v.encode("utf-8"))
            elif isinstance(v, (bytes, bytearray)) or v == [] and any(
                    [] in ok for _n, ok, _w in (r.only if r else ())):
                # ([]: only by a name whose exports write "empty" so)
                self.set_leaf(node, bytes(v))
            else:
                raise _Refuse(f"{v!r} isn't a string")
        elif k == C.OPT:
            if v is None:
                if len(node.children) > 1:
                    self.set_leaf(node.children[0], 0)
                return
            if len(node.children) == 1:
                self.set_leaf(node.children[0], 1)
                self._fresh.add(id(node.children[1]))
            self.set_node_value(key, node.children[1], v, None, shape=shape)
        elif k == C.STRUCT and node.desc == "LocalizableString":
            if isinstance(v, str):
                # (the words alone: held to what 'default' is)
                rr = self.resolve_member(key, node, shape, "default")
                self.set_node_value(key, rr.node, v, rr)
            elif isinstance(v, dict):
                for mk_, mv in v.items():
                    if mk_ == "default":
                        # DMM's name of the text (``_LOCALIZABLE``)
                        rr = self.resolve_member(key, node, shape, mk_)
                        self.set_node_value(key, rr.node, mv, rr)
                        continue
                    if mk_ not in ("category", "index", "text"):
                        raise _Refuse(f"a localizable string has category, "
                                      f"index and text, not {mk_!r}")
                    c = node.child(mk_)
                    self.set_node_value(key, c, mv, None)
            else:
                raise _Refuse(f"{v!r} isn't text for a localizable string")
        elif k == C.STRUCT and N._bare(node.desc) == "cond.logic":
            self._set_condition(node, v)
        elif k == C.STRUCT and isinstance(v, list) \
                and node.names == ("v",) and node.children:
            # a reader's one-member wrapper around a list
            self.set_node_value(key, node.children[0], v, None,
                                shape=shape + ".v")
        elif k == C.STRUCT and not isinstance(v, dict) \
                and _wrapper(node) is not None:
            # a one-member wrapper ({v: 600}): a scalar sets the member
            self.set_node_value(key, _wrapper(node), v, None,
                                shape=shape)
        elif k == C.STRUCT:
            if not isinstance(v, dict):
                raise _Refuse(f"a struct takes an object of member values, "
                              f"not {v!r}")
            whole = id(node) in self._fresh
            if whole and not v and not self._strict and N.only_whole(
                    self.lazy.layout, self.lazy.cls, shape, node):
                # (no member of it is written, which ``_part_of_new`` sees)
                self._made_now.setdefault(id(node), (node, set(), []))[
                    2].append((shape, []))
            given: set[str] = set()
            placed: list[str] = []
            if whole:
                self._whole.add(id(node))
            try:
                for name, mv in self._spread(node, shape, v).items():
                    rr = self.resolve_member(key, node, shape, name)
                    self.set_node_value(key, rr.node, mv, rr, shape=rr.shape)
                    given.add(rr.path.split(".", 1)[0].split("[", 1)[0])
                    placed += rr.keep
            finally:
                self._whole.discard(id(node))
            left = [n for n in node.names if n not in given]
            if whole and placed and left:
                raise _Refuse(
                    f"the record has no {shape.split('.', 1)[-1]}, so the "
                    f"mod has to give all {len(node.names)} of its values, "
                    f"and it gives {len(given)}: some of the names "
                    f"({', '.join(placed[:3])}, ...) are placed by their "
                    f"order only")
        elif k == C.LIST:
            if not isinstance(v, list):
                raise _Refuse(f"a list takes a JSON list, not {v!r}")
            self._setting[id(node)] = len(node.children)
            try:
                self._set_list(key, node, v, shape + "[]")
            finally:
                del self._setting[id(node)]
        elif CT.is_node(node):
            self._set_tree(key, node, v, r.parts if r is not None else ())
        elif k == C.VARIANT:
            if r is not None and r.transform == "disc_tag":
                self.set_leaf(node.children[0],
                              self.encode_int(key, node.children[0], v, r))
                return
            if self._strict and isinstance(v, dict):
                self._set_variant(key, node, v, shape)
                return
            if isinstance(v, dict) and set(v) in (
                    {"type_id", "value"}, {"tag", "value"}):
                self._set_empty_case(node, v)
                return
            raise _Refuse("a variant can't be set from Format 3; set its "
                          "'tag' or a member of its value")
        elif k == C.ARRAY:
            if not isinstance(v, list) or len(v) != len(node.children):
                raise _Refuse(f"this array takes exactly "
                              f"{len(node.children)} values")
            for c, cv in zip(node.children, v):
                self.set_node_value(key, c, cv, None, shape=shape + "[]")
        else:
            raise _Refuse(f"a {node.kind_name} value can't be changed")

    def _part_of_new(self, r: N.Resolved) -> None:
        """Remember the member of a struct this intent made (the record had
        none) that ``r`` writes, for ``_check_made``."""
        if not self._fresh or self._strict:
            return
        n = r.node
        while (p := n.parent) is not None:
            if p.kind == C.STRUCT and p.parent is not None \
                    and p.parent.kind == C.OPT \
                    and (id(p) in self._fresh or id(p.parent) in self._fresh):
                got = self._made_now.setdefault(id(p), (p, set(), []))
                got[1].add(p.names[_index(p.children, n)])
                if r.whole_only:
                    got[2].append((r.shape.rsplit(".", 1)[0], r.whole_only))
                return
            n = p

    def _check_made(self) -> None:
        """Refuse an intent that gives a record a struct it didn't have by
        some of its members only (``whole_only``): the others would be 0,
        which no record of the game holds there."""
        for node, given, by in self._made_now.values():
            if not by or not any(c is node for c in node.parent.children):
                continue
            left = [n for n in node.names if n not in given]
            if not left:
                continue
            shape, names = by[0]
            miss = [N.name_of(self.lazy.layout, self.lazy.cls, shape, node, n)
                    for n in left]
            more = f" and {len(miss) - 6} more" if len(miss) > 6 else ""
            gives = f"{len(given)} ({names[0]})" if names else "none"
            raise _Refuse(
                f"the record has no {shape.split('.', 1)[-1]}, so the mod "
                f"has to give all {len(node.names)} of its values in one "
                f"change, and it gives {gives}. Missing: "
                f"{', '.join(miss[:6])}{more}")

    def _set_variant(self, key: int, node: C.Node, v: dict, shape: str
                     ) -> None:
        """A variant given whole: its ``tag`` first, which decides what
        its other members are."""
        names = node.plan[1]
        left = [n for n in v if n not in names]
        if left or not _is_int(v.get("tag")):
            raise _Refuse(f"a variant takes an object of {', '.join(names)}"
                          + (f", not {', '.join(map(repr, left))}" if left
                             else ", and its 'tag' is a whole number"))
        self.set_leaf(node.children[0], v["tag"])
        for name in names[1:]:
            if name not in v:
                continue
            try:
                c = node.child(name)
            except C.PathError:
                raise _Refuse(f"this variant's case {v['tag']} holds no "
                              f"{name}") from None
            self.set_node_value(key, c, v[name], None,
                                shape=shape + ("" if name == "value"
                                               else f".{name}"))

    def _set_empty_case(self, node: C.Node, v: dict) -> None:
        """``{"type_id": 18, "value": null}``: a variant put on a case
        that holds nothing. A case with a value needs one: what the game
        makes of a zero there isn't known. (The members every case has are
        empty where the game uses one that holds nothing, as on all 1,104
        items without a default sub item.)"""
        tag = v["type_id"] if "type_id" in v else v["tag"]
        if not _is_int(tag):
            raise _Refuse(f"a variant's type is a whole number, not {tag!r}")
        case = node.plan[4].get(tag)
        if case is None:
            raise _Refuse(f"this value has no type {tag} on {self.game} (it "
                          f"has {', '.join(map(str, sorted(node.plan[4])))})")
        rest = node.children[1:1 + len(node.plan[3])]
        if v["value"] is not None or case != "" \
                or any(any(c.encode()) for c in rest):
            raise _Refuse(
                f"type {tag} of this value holds "
                f"{'nothing' if case == '' else 'something'}, and the mod "
                f"gives {M.shorten(repr(v['value']))}; from Format 3 only "
                f"a type that "
                f"holds nothing is set this way, with null")
        self.set_leaf(node.children[0], tag)

    def _set_group(self, key: int, r: N.Resolved, v: dict) -> None:
        """``{"a": 100, "b": 100, "c": 100}`` on a value the game holds in
        several equal parts (a view group): each part by its name. Parts
        given different values are refused (``claim``)."""
        views = N.views_for(self.lazy.layout, self.lazy.cls, r.shape)
        parts = {n: e for n, e in views.items()
                 if isinstance(e, dict) and e.get("group")
                 and N.View(int(e["view"][0]), str(e["view"][1])) in r.group}
        if set(v) != set(parts):
            raise _Refuse(f"this value has the parts "
                          f"{', '.join(sorted(parts))}, and the mod gives "
                          f"{', '.join(map(str, v)) or 'none'}")
        for name, mv in v.items():
            off, nt = parts[name]["view"]
            self.write_view(key, dataclasses.replace(
                r, view=N.View(int(off), str(nt)),
                display=f"{r.display}.{name}"), mv)

    def _keep_write(self, key: int, node: C.Node, v: Any, r: N.Resolved,
                    shape: str) -> None:
        """A write through a name placed by position only (``keep_ok``):
        taken when it leaves the slot's bytes as they are, refused when it
        would change one, or when the slot is in a value this intent made
        (nothing is held there yet). In a struct the mod gives whole, the
        value every such struct of the game holds there (``fresh``) is
        taken."""
        names = ", ".join(repr(p) for p in r.keep)
        why = "; ".join(r.why[p] for p in r.keep if p in r.why)
        if node.parent is not None and id(node.parent) in self._whole \
                and r.fresh:
            if v != r.fresh[0]:
                raise _Refuse(
                    f"{names} is placed by position only on {self.game} "
                    f"({why}), and in a value the record didn't have it can "
                    f"only be {r.fresh[0]!r}, not {v!r}")
            # the bytes the game's own structs hold there, so the slot's
            # number type (unknown where they all hold -1) isn't needed
            nt = r.ntype
            if nt is None and node.kind == C.INT:
                nt = f"u{8 * node.plan[2]}"
            self.set_node_value(key, node, v,
                                dataclasses.replace(r, keep=[], ntype=nt),
                                shape=shape)
            return
        n = node
        while n is not None:
            if id(n) in self._fresh:
                raise _Refuse(
                    f"{names} is placed by position only on {self.game} "
                    f"({why}), and this value is new (the record had none), "
                    f"so the slot holds nothing to keep")
            n = n.parent
        before = node.encode()
        self.set_node_value(key, node, v, dataclasses.replace(r, keep=[]),
                            shape=shape)
        if node.encode() != before:
            raise _Refuse(
                f"{names} is placed by position only on {self.game} "
                f"({why}); {v!r} would change the slot, so it isn't written")

    def _set_raw(self, node: C.Node, v: dict, r: N.Resolved | None
                 ) -> None:
        """``{"$raw": "<hex>"}``: exactly these bytes into one whole
        fixed-width value. The byte-patch translator writes this way, so
        the bytes a mod's author wrote are the bytes written, whatever the
        field's number type (no float or sign round trip)."""
        if r is not None and (r.view is not None or r.transform):
            raise _Refuse("raw bytes go into a whole value, not a named "
                          "part of one")
        p = node.parent
        if p is not None and p.kind in (C.OPT, C.VARIANT) \
                and p.children[0] is node:
            raise _Refuse("raw bytes go into a value, not an optional's flag "
                          "or a variant's tag")
        if r is not None:
            self._before_named_write(r, v)
        k = node.kind
        size = node.plan[1] if k == C.BYTES else node.plan[2]
        raw = _hexbytes(v[RAW_KEY], size)
        if k == C.BYTES:
            self.set_leaf(node, raw)
            return
        got = struct.unpack(node.plan[1], raw)[0]
        if k == C.FLOAT and struct.pack(node.plan[1], got) != raw:
            raise _Refuse(f"{raw.hex()} doesn't read back as the same "
                          f"floating-point bytes")
        self.set_leaf(node, got)

    def _set_condition(self, node: C.Node, v: Any) -> None:
        if v is None or v == 0 or v == 0xFFFFFFFF:
            var = node.children[0]
            if var.kind == C.VARIANT and int(var.children[0].value) != 0:
                self.set_leaf(var.children[0], 0)
            return
        raise _Refuse(f"conditions can't be written from Format 3 on "
                      f"{self.game} yet (only none: null, 0 or 4294967295); "
                      f"{v!r} looks like an older game version's condition "
                      f"key, and {self.game}'s rows carry the condition "
                      f"itself")

    def _placed(self, node: C.Node) -> bool:
        """Whether ``node`` is in the field whose conditions a mod names
        by their place only (``CT.PLACED``), and the game's own: not in
        an element a mod added."""
        top = CT.PLACED.get(self.lazy.cls)
        if top is None:
            return False
        n = node
        while n.parent is not None:
            up = n.parent
            if up.kind == C.LIST and id(n) in self._state(up).added_by:
                return False
            if up.parent is None:
                return self.lazy.field_names()[
                    next(i for i, c in enumerate(up.children) if c is n)
                ] == top
            n = up
        return False

    def _keep_condition(self, var: C.Node) -> None:
        """Refuse to take away a condition the game has when the mod
        gives only its place: a mod made for another game version would
        remove a different one."""
        if var.parent is not None and N._bare(var.parent.desc) \
                == "cond.logic" and self._placed(var):
            raise _Refuse(
                f"the mod removes the condition here without saying which "
                f"one it means, and {self.game} has one at this place that "
                f"may not be the one the mod was made for. Its checks can "
                f"be changed with '.tree'")

    def _keep_entries(self, lst: C.Node, shape: str) -> None:
        """``_keep_condition`` for the entries of a list of conditions."""
        top = CT.PLACED.get(self.lazy.cls)
        if lst.children and shape == f"{self.lazy.cls}.{top}[]":
            raise _Refuse(
                f"this would remove entries of the game's list of "
                f"conditions, and the mod doesn't say which conditions it "
                f"means; the list of {self.game} may not be the one the mod "
                f"was made for")

    @staticmethod
    def _cond_view(root: C.Node, vanilla: bytes, changes: Iterable[tuple]
                   ) -> C.Node:
        """The game's condition with only ``changes`` (of a ``_CondLog``)
        made, apart from the record's tree."""
        out = C._coerce(root.desc, root.plan, vanilla)
        for _mid, _name, parts, raw in changes:
            old = CT.part_of(out, parts)
            new = C._coerce(old.desc, old.plan, raw)
            up = old.parent
            if not parts:
                out = new
                continue
            new.parent = up
            up.children[next(j for j, c in enumerate(up.children)
                             if c is old)] = new
            up._touch()
        return out

    def _set_tree(self, key: int, node: C.Node, v: Any,
                  parts: tuple[str, ...]) -> None:
        """Put the condition nodes a mod's tree ``v`` stands for at
        ``parts`` of the condition ``node``. The mod names the place by a
        list position and gives no old value, so the new nodes must hold
        at least one of the checks (with its values) the game has there;
        ones that share none were made for another place, and nothing is
        written.

        Each mod changes the game's condition, not another mod's: when an
        earlier mod changed the same part (or one around or inside it),
        that mod's changes to this condition are taken out first. Changes
        to parts apart from each other are both kept."""
        try:
            raw = CT.encode_tree(v)
        except CT.TreeRefused as exc:
            raise _Refuse(str(exc)) from None
        root, above = CT.root_of(node)
        parts = above + parts
        flags = CT.flags_of(root)
        if flags != CT.FLAGS:
            raise _Refuse(f"the game's condition there has the flags "
                          f"{flags}, and only conditions with "
                          f"{CT.FLAGS} are known to hold these checks")
        holder = root.parent
        pos = next(j for j, c in enumerate(holder.children) if c is root)
        slot = (id(holder), pos)
        log = self._trees.get(slot)
        bi = self._bi
        before = log.changes if log is not None else []

        def meets(c: tuple) -> bool:
            n = min(len(c[2]), len(parts))
            return c[2][:n] == parts[:n]
        others = {c[0]: c[1] for c in before if c[0] != bi.mod_id}
        clash = {c[0] for c in before if c[0] in others and meets(c)}
        kept = [c for c in before if c[0] not in clash]
        game = root if log is None else self._cond_view(root, log.vanilla, ())
        now = self._cond_view(root, log.vanilla, kept) if clash else root
        try:
            old = CT.part_of(now, parts)
            new = C._coerce(old.desc, old.plan, raw)
            # a part the mod's own earlier change made is held against
            # the whole condition of the game
            own = any(c[0] == bi.mod_id and meets(c) for c in kept)
            if own:
                has = CT.calls_of(self._cond_view(
                    root, log.vanilla,
                    [*kept, (bi.mod_id, bi.mod_name, parts, raw)]))
                shared = CT.calls_of(game) & has
            else:
                shared = CT.calls_of(CT.part_of(game, parts)) \
                    & CT.calls_of(new)
        except CT.TreeRefused as exc:
            raise _Refuse(str(exc)) from None
        except C.CodecError as exc:
            raise _Refuse(f"the game's layout has no such condition: {exc}"
                          ) from None
        if not shared:
            raise _Refuse(
                f"none of the checks in the mod's condition is in the "
                f"condition {self.game} has at this place, so the mod was "
                f"made for another game version or another entry, and "
                f"writing it would replace a different condition")
        vanilla = log.vanilla if log is not None else root.encode()
        if now is not root:
            self._log_kids(holder)
            now.parent = holder
            holder.children[pos] = now
        up = old.parent
        if now is root:
            self._log_kids(up)
        new.parent = up
        up.children[next(j for j, c in enumerate(up.children)
                         if c is old)] = new
        up._touch()
        at = self.lazy.entry_name(key) or key
        for mid, name in others.items():
            if mid in clash:
                note = (f"'{bi.mod_name}' overrides '{name}' on a condition "
                        f"both change ({at}); the one from '{bi.mod_name}' "
                        f"is used")
                self._tell(key, holder.children[pos], mid)
            else:
                note = (f"'{bi.mod_name}' and '{name}' change different "
                        f"parts of one condition ({at}); both changes are "
                        f"used")
            self.cond_said.add(note)
            self.notes.append(note)
        self._undo.append(("tree", slot, log))
        self._trees[slot] = _CondLog(
            key, holder, pos, vanilla,
            [*kept, (bi.mod_id, bi.mod_name, parts, raw)])

    def left_out_checks(self) -> list[tuple[str, tuple, str, list[str]]]:
        """``(mod name, place, entry, checks)`` for each mod whose change
        takes checks out of a condition the game has."""
        out = []
        for log in self._trees.values():
            root = log.holder.children[log.pos]
            try:
                place = (log.key, _path_of(root, self.T.tree(log.key)))
            except (C.CodecError, StopIteration):
                continue        # its entry was taken out afterwards
            had = CT.calls_of(self._cond_view(root, log.vanilla, ()))
            gone = had - CT.calls_of(root)
            for mid, name in dict.fromkeys(c[:2] for c in log.changes):
                alone = self._cond_view(root, log.vanilla, [
                    c for c in log.changes if c[0] == mid])
                mine = gone - CT.calls_of(alone)
                if mine:
                    out.append((name, place, str(
                        self.lazy.entry_name(log.key) or log.key),
                        [CT.name_call(c) for c in sorted(mine)]))
        return out

    # -- elements -------------------------------------------------------

    def new_element(self, key: int, lst: C.Node, shape: str, js: Any,
                    pos: int | None = None, *,
                    count: int | None = None) -> C.Node:
        """Build an element of ``lst`` from ``js`` and insert it (at the
        hook's place, or ``pos``, or the end)."""
        inner = lst.plan[1]
        ipl = C._plan(inner)
        hook = self.hook if (self.hook and self.hook.owns(shape)
                             and not self._strict) else None
        if hook is not None:
            return hook.new_element(self, key, lst, shape, js, pos)
        if pos is None:
            pos = len(lst.children)
        cased = N.cased_spec(self.lazy.layout, self.lazy.cls, shape)
        if cased is not None and isinstance(js, dict) and not self._strict:
            return self._new_cased_element(key, lst, shape, js, pos, cased)
        if ipl[0] in (C.INT, C.BYTES) and isinstance(js, dict):
            return self._new_viewed_element(key, lst, shape, js, pos)
        if ipl[0] in (C.INT, C.FLOAT, C.BYTES, C.CSTRING):
            elem = self.insert(lst, pos, None)
            self.set_node_value(key, elem, js, None, shape=shape)
            return elem
        if isinstance(js, dict) and {"field", "op", "new"} <= set(js):
            raise _Refuse(
                f"the new {shape.split('.', 1)[-1]} element is itself a "
                f"Format 3 intent ({', '.join(sorted(js))}): the mod put an "
                f"intent inside its own 'new' value, so what the element "
                f"should hold isn't given")
        if ipl[0] == C.STRUCT and isinstance(js, dict):
            names = ipl[1]
            covered: set[str] = set()
            #: member -> the bytes of it given by the names of its parts
            parts: dict[str, set[int]] = {}
            paths: set[str] = set()
            elem = self.insert(lst, pos, None)
            js = self._spread(elem, shape, js)
            for name, mv in js.items():
                try:
                    rr = self.resolve_member(key, elem, shape, name)
                except _Refuse as exc:
                    ent = N.member_entry(self.lazy.layout, self.lazy.cls,
                                         shape, elem, name)
                    if ent is not None and ent.get("derived") \
                            and _derived_ok(js, mv, ent["derived"]):
                        # a member the mod derives from another one it
                        # gives, with no place of its own on this game
                        src, div = ent["derived"]
                        self.notes.append(
                            f"'{self._bi.mod_name}': {name!r} of a new "
                            f"{shape.split('.', 1)[-1]} element is {src} / "
                            f"{div:,}, which {self.game} doesn't hold; it "
                            f"was left out ({src} is written)")
                        continue
                    if ent is not None and ent.get("zero_ok") \
                            and ent.get("path") and _is_int(mv) and mv == 0:
                        # A slot whose name isn't proven, given 0: the new
                        # element's bytes there are 0 already, so any of
                        # the slots the name could be gets the same bytes.
                        covered.add(ent["path"].split(".", 1)[0])
                        continue
                    if ent is not None and ent.get("zero_ok"):
                        raise _Refuse(
                            f"member {name!r} of a new element: its slot is "
                            f"one of the element's u8 flags on {self.game}, "
                            f"but which one isn't proven, so only 0 (the "
                            f"same bytes whichever it is) is written, not "
                            f"{mv!r}: {ent.get('why', '')}".rstrip(": ")
                        ) from None
                    if _zero_like(mv):
                        self.notes.append(
                            f"'{self._bi.mod_name}': {name!r} of a new "
                            f"{shape.split('.', 1)[-1]} element has no place "
                            f"on {self.game}; its value {mv!r} was left out")
                        continue
                    raise _Refuse(f"member {name!r} of a new element has no "
                                  f"place on {self.game}, and its value "
                                  f"{mv!r} would be lost ({exc})") from None
                top = rr.path.split(".", 1)[0].split("[", 1)[0]
                covered.add(top)
                paths.add(rr.path.lstrip("."))
                if rr.view is not None and rr.path.lstrip(".") == top:
                    parts.setdefault(top, set()).update(range(
                        rr.view.offset, rr.view.offset + rr.view.width))
                self.set_node_value(key, rr.node, mv, rr, shape=rr.shape)
            same = N.constants_for(self.lazy.layout, self.lazy.cls, shape)
            for n, val in same.items():
                if n not in covered and not self._strict:
                    # one value on every element the game has
                    self.set_leaf(elem.child(n), val)
                    covered.add(n)
                    self._say_of(elem, "same", key, "")
            missing = [n for n in names if n not in covered]
            missing += [f"a part of {n}" for n, got in parts.items()
                        if n not in js and elem.child(n).kind == C.BYTES
                        and len(got) < elem.child(n).plan[1]]
            whole = N.whole_spec(self.lazy.layout, self.lazy.cls, shape)
            if whole is not None and not self._strict:
                missing += self._rest_of_whole(key, lst, shape, elem, whole,
                                               paths, js)
            if missing:
                raise _Refuse(
                    f"a new {shape.split('.', 1)[-1]} element must name every "
                    f"member on {self.game} (no template is known for this "
                    f"list); missing: {', '.join(missing)}")
            self._new_drop(key, lst, shape, elem, count, paths)
            return elem
        if ipl[0] == C.STRUCT and isinstance(js, str):
            elem = self.insert(lst, pos, None)
            self.set_node_value(key, elem, js, None, shape=shape)
            return elem
        if isinstance(js, list) and js \
                and all(isinstance(x, dict) for x in js):
            names = sorted({n for x in js for n in _flat_names(x)})
            raise _Refuse(
                f"the mod builds a new {shape.split('.', 1)[-1]} element "
                f"from a list of values named by {len(names)} names "
                f"({', '.join(names[:6])}{', ...' if len(names) > 6 else ''}), "
                f"and no table alias places those names in this list on "
                f"{self.game}, so its bytes would be a guess")
        raise _Refuse(f"can't build a {shape.split('.', 1)[-1]} element "
                      f"from {js!r}")

    def _rest_of_whole(self, key: int, lst: C.Node, shape: str,
                       elem: C.Node, spec: dict, paths: set[str], js: dict
                       ) -> list[str]:
        """The members of a new element that is one struct (``whole``) no
        name of the mod's covers, after filling the ones the game's own
        elements of the same kind (``twins``) agree on. A list set whole
        may give an element the game has at that place (``own``): it keeps
        the game's value."""
        pre = spec["in"]
        inner = elem.child(pre)
        given = {p[len(pre) + 1:].split(".", 1)[0].split("[", 1)[0]
                 for p in paths if p.startswith(pre + ".")}
        if isinstance(js.get(pre), dict):   # the struct in the layout's names
            given |= {n.split(".", 1)[0].split("[", 1)[0] for n in js[pre]}
        left = [n for n in inner.names if n not in given]
        out = [f"{pre}.{n}" for n in left if n not in spec["twins"]]
        if out or not left:
            return out          # (nothing to take from the game's own)
        has = None
        i = self.lazy.field_names().index(
            shape.split(".", 1)[1].removesuffix("[]"))
        if id(lst) in self._setting:
            # (the game's bytes: another mod may have changed its nodes)
            was = self.T.vanilla_field(self.T.record(key), i)
            game = was.children if was is not None \
                else self._state(lst).vanilla
            no = _pos_of(lst, elem) - self._setting[id(lst)]
            if 0 <= no < len(game) and all(
                    C.to_py(game[no].child(pre).child(m))
                    == C.to_py(inner.child(m)) for m in spec["own"]):
                has = game[no].child(pre)
        for n in left:
            if has is not None:
                self.set_leaf(inner.child(n), has.child(n).value)
                continue
            same = spec["twins"][n]
            want = [C.to_py(inner.child(m)) for m in same]
            held, own = set(), set()
            for rec in self.T.records:
                game = self.T.vanilla_field(rec, i)
                # (None: a record this Apply adds)
                for e in game.children if game is not None else ():
                    v = int(e.child(pre).child(n).value)
                    if rec.key == key:
                        own.add(v)
                    if [C.to_py(e.child(pre).child(m)) for m in same] == want:
                        held.add(v)
            if len(held) != 1:
                raise _Refuse(
                    f"the mod doesn't give {pre}.{n} of the new "
                    f"{shape.split('.', 1)[-1]} element, and "
                    + (f"{self.game}'s elements of the same kind hold "
                       f"different values there" if held else
                       f"{self.game} has no element of the same kind to "
                       f"take it from"))
            v = held.pop()
            self.set_leaf(inner.child(n), v)
            self._say_of(elem, "twin", key, f"{v}" + (
                "" if own <= {v} else ", where the record's own elements "
                                      "also hold others"))
        return out

    def _say_of(self, elem: C.Node, kind: str, key: int, what: str) -> None:
        """Say something of the new element ``elem`` (``summaries``)."""
        said = (self._bi.mod_name, kind, key, what, 1)
        self._sums.append(said)
        self._sum_of[id(said)] = said, elem

    def _taken_by(self, elem: C.Node) -> str | None:
        """The name of the mod whose change took ``elem``, or what it is
        in, out of its list; None when it is still there."""
        n: C.Node | None = elem
        while n is not None:
            n = self._now(n)
            st = self.lists.get(id(n.parent))
            if st is not None and st.lst is n.parent \
                    and id(n) in st.removed_by \
                    and _pos_of(n.parent, n) is None:
                return st.removed_by[id(n)]
            n = n.parent
        return None

    def _spread(self, elem: C.Node, shape: str, js: dict) -> dict:
        """``js`` with a member given as an object spread into its dotted
        names (``{"variant": {"lookup": 5, "tag": 0}}`` ->
        ``variant.lookup``, ``variant.tag``), where every one of those is
        a name CDUMM knows and the member itself isn't."""
        def known(name: str) -> bool:
            return N.member_entry(self.lazy.layout, self.lazy.cls, shape,
                                  elem, name) is not None
        out: dict = {}
        for name, v in js.items():
            ent = N.member_entry(self.lazy.layout, self.lazy.cls, shape,
                                 elem, name) if isinstance(v, list) else None
            if ent is not None and ent.get("spread"):
                if len(v) != len(ent["spread"]):
                    raise _Refuse(f"{name} is {len(ent['spread'])} values, "
                                  f"not {len(v)}")
                out.update(zip(ent["spread"], v, strict=True))
                continue
            sub = {f"{name}.{k}": x for k, x in v.items()} \
                if isinstance(v, dict) and v and not known(name) else {}
            if sub and all(map(known, sub)) and not set(sub) & set(js):
                out.update(sub)
            else:
                out[name] = v
        return out

    def _new_viewed_element(self, key: int, lst: C.Node, shape: str,
                            js: dict, pos: int) -> C.Node:
        """A new fixed-size element built from named parts (the views
        ``table_aliases_207`` proves for ``shape``): every byte of the
        element must be named, so nothing is left to a guess."""
        elem = self.insert(lst, pos, None)
        width = elem.plan[1] if elem.kind == C.BYTES else elem.plan[2]
        covered = bytearray(width)
        flat: dict[str, Any] = {}

        def flatten(d: dict, pre: str) -> None:
            # {"price": {"price": 5}} names the part "price.price"
            for k, v in d.items():
                if isinstance(v, dict):
                    flatten(v, f"{pre}{k}.")
                else:
                    flat[f"{pre}{k}"] = v
        flatten(js, "")
        views = N.views_for(self.lazy.layout, self.lazy.cls, shape)
        for name, mv in flat.items():
            rr = self.resolve_member(key, elem, shape, name)
            if rr.view is None or rr.node is not elem:
                raise _Refuse(f"{name!r} isn't a part of a "
                              f"{shape.split('.', 1)[-1]} element")
            self.write_view(key, rr, mv)
            for b in range(rr.view.offset, rr.view.offset + rr.view.width):
                covered[b] = 1
        if not all(covered):
            raise _Refuse(
                f"a new {shape.split('.', 1)[-1]} element must give every "
                f"part of its {width} bytes on {self.game}; it has "
                f"{', '.join(sorted(views)) or 'no named parts'}")
        return elem

    def _new_cased_element(self, key: int, lst: C.Node, shape: str,
                           js: dict, pos: int, spec: dict) -> C.Node:
        """A new element whose members depend on its case (``cased``): the
        case is set first, then every member by its name. A mod gives all
        of them, so nothing is left to a guess."""
        what = shape.split(".", 1)[-1]
        elem = self.insert(lst, pos, None)
        names = N.members_at(self.lazy.layout, self.lazy.cls, shape, elem)
        given: dict[str, Any] = {}

        def walk(d: dict, pre: str) -> None:
            for k, v in d.items():
                if isinstance(v, dict) and f"{pre}{k}" not in names:
                    walk(v, f"{pre}{k}.")
                else:
                    given[f"{pre}{k}"] = v
        walk(js, "")
        cases = spec["cases"]
        case = given.pop(spec["case"], None)
        kind = given.pop(spec["kind"], None)
        if isinstance(case, bool) or case not in cases \
                or kind not in (None, cases[case]):
            known = ", ".join(f"{c} ({n})" for c, n in cases.items())
            raise _Refuse(
                f"a new {what} element can only be of a kind whose every "
                f"value is known on {self.game}: {known}, not {case} "
                f"({kind})")
        for path, tag in ((spec["present"], 0), (spec["tag"], case)):
            n = elem
            for c in path.split("."):
                n = n.child(c)
            self.set_leaf(n, tag)
        want = [name for name, ent in names.items()
                if name not in spec["optional"]
                and ("by" not in ent or case in ent["by"][1])]
        left = [name for name in want if name not in given]
        if left:
            raise _Refuse(
                f"a new {what} element must give every value its kind has on "
                f"{self.game}; it leaves out {', '.join(left)}")
        for name, v in given.items():
            rr = self.resolve_member(key, elem, shape, name)
            self.set_node_value(key, rr.node, v, rr, shape=rr.shape)
        return elem

    def elem_identity(self, key: int, lst: C.Node, elem: C.Node) -> Any:
        if self.hook is not None:
            hid = self.hook.identity(self, key, lst, elem)
            if hid is not None:
                return hid
        return elem.encode()

    def _shown_set(self, key: int, lst: C.Node, cur: list[C.Node],
                   items: list[dict], shape: str, spec: dict
                   ) -> tuple[list[C.Node], Callable]:
        """A whole-list set in an export that shows only some elements
        (``list_sets`` in table_aliases_207): each wanted element is built
        from the game's element of the same ``template`` value (this
        list's own first, else the table's when every element there
        agrees on what the mod leaves out), and the hidden elements stay
        where they are. Returns the built elements and how to place them
        among the hidden ones."""
        hpath, hval = spec["hidden"]
        tpath, tname = spec["template"]
        hidden = {id(e) for e in cur if N._peek(e, hpath) == hval}
        shown = [e for e in cur if id(e) not in hidden]
        used: set[int] = set()
        built = []
        what = shape.split(".", 1)[-1]
        for i, js in enumerate(items):
            if tname not in js:
                raise _Refuse(f"element {i} of the new {what} names no "
                              f"{tname}, which picks the game's element its "
                              f"other members are taken from")
            want = js[tname]
            tpl = next((e for e in shown if id(e) not in used
                        and C.to_py(e.child(tpath)) == want), None)
            if tpl is not None:
                used.add(id(tpl))
            else:
                tpl = self._table_template(key, shape, js, spec, i)
            elem = self.insert(lst, len(lst.children), tpl)
            self._copied_now.append((tpl, elem))
            for name, mv in js.items():
                if name == tname:
                    continue
                try:
                    rr = self.resolve_member(key, elem, shape, name)
                except _Refuse as exc:
                    ent = N.member_entry(self.lazy.layout, self.lazy.cls,
                                         shape, elem, name)
                    slots = (ent or {}).get("slots") or []
                    held = [N._peek(elem, s) for s in slots]
                    if ent is not None and ent.get("zero_ok") and slots \
                            and _is_int(mv) and mv == 0 \
                            and all(h == 0 for h in held):
                        # 0 over 0 in every slot the name could be
                        continue
                    if ent is not None and ent.get("zero_ok") and slots:
                        raise _Refuse(
                            f"member {name!r} of element {i}: its slot is "
                            f"one of {', '.join(slots)} on {self.game}, which "
                            f"one isn't proven, and the element it is built "
                            f"from holds {held} there, so {mv!r} isn't "
                            f"written: {ent.get('why', '')}".rstrip(": ")
                        ) from None
                    raise _Refuse(f"member {name!r} of element {i} has no "
                                  f"place on {self.game} ({exc})") from None
                self.set_node_value(key, rr.node, mv, rr, shape=rr.shape)
            built.append(elem)

        def order(final: list[C.Node]) -> list[C.Node]:
            # the wanted elements take the shown ones' places, in order;
            # more go after the last of them, fewer leave places out
            out: list[C.Node] = []
            it = iter(final)
            last = 0
            for e in cur:
                if id(e) in hidden:
                    out.append(e)
                    continue
                b = next(it, None)
                if b is not None:
                    out.append(b)
                    last = len(out)
            rest = list(it)
            return out[:last] + rest + out[last:]
        return built, order

    def _keyed_set(self, key: int, lst: C.Node, cur: list[C.Node],
                   items: list[dict], shape: str, spec: dict
                   ) -> tuple[list[C.Node], None]:
        """A whole-list set in an export that names only some members of
        each element (``list_sets`` with a ``key``): a wanted element whose
        key this list holds is built from that element of the list (each
        used once, in order), so the members the mod doesn't name keep
        the game's bytes; any other is built new (``new_element``)."""
        kpath, kname = spec["key"]
        by_key: dict[Any, list[C.Node]] = {}
        for e in reversed(cur):
            by_key.setdefault(N._peek(e, kpath), []).append(e)
        built = []
        for i, js in enumerate(items):
            want = js.get(kname)
            # (a list or an object is no key)
            same = None if want is None or isinstance(want, (list, dict)) \
                else by_key.get(want)
            tpl = same.pop() if same else None
            if tpl is None:
                built.append(self.new_element(key, lst, shape, js,
                                              len(lst.children),
                                              count=len(items)))
                continue
            elem = self.insert(lst, len(lst.children), tpl)
            self._copied_now.append((tpl, elem))
            for name, mv in self._spread(elem, shape, js).items():
                if name == kname:
                    continue
                self._member_write(key, elem, shape, js, name, mv, i)
            built.append(elem)
        return built, None

    def _member_write(self, key: int, elem: C.Node, shape: str, js: dict,
                      name: str, mv: Any, i: int) -> None:
        """Write member ``name`` of an element copied from the game's
        (every byte the mod doesn't name is the game's already)."""
        try:
            rr = self.resolve_member(key, elem, shape, name)
        except _Refuse as exc:
            ent = N.member_entry(self.lazy.layout, self.lazy.cls, shape,
                                 elem, name)
            if ent is not None and ent.get("derived") \
                    and _derived_ok(js, mv, ent["derived"]):
                src, div = ent["derived"]
                self.notes.append(
                    f"'{self._bi.mod_name}': {name!r} of a "
                    f"{shape.split('.', 1)[-1]} element is {src} / {div:,}, "
                    f"which {self.game} doesn't hold; it was left out ({src} "
                    f"is written)")
                return
            raise _Refuse(f"member {name!r} of element {i} has no place on "
                          f"{self.game} ({exc})") from None
        self.set_node_value(key, rr.node, mv, rr, shape=rr.shape)

    def _new_drop(self, key: int, lst: C.Node, shape: str, elem: C.Node,
                  count: int | None, given: set[str]) -> None:
        """Complete a drop element built from a mod's names
        (``new_drops`` in table_aliases_207): an item drop (case tag 0)
        holds its item key twice and, in a set of more than one drop,
        65,535 after its amounts unless the mod gives that value
        (``given``: the codec paths it wrote); its key must be an item."""
        spec = N.new_element_spec(self.lazy.layout, self.lazy.cls, shape)
        if spec is None:
            return
        if N._peek(elem, spec["tag"]) != 0:
            return
        k = N._peek(elem, spec["key"])
        if self._strict:
            # nothing is completed in a record given whole
            given = {spec["fill"][0]}
        pay = elem
        for c in spec["payload"].split("."):
            pay = pay.child(c)
        if not k:
            raise _Refuse(f"a new drop of an item names no item key "
                          f"({spec['name']})")
        fa = self.failed.get("iteminfo", {}).get(int(k))
        if fa:
            bi = self._bi
            self.ref_hits[(bi.mod_id, bi.seq)] = ("iteminfo", int(k))
            raise _Refuse(ref_why("iteminfo", int(k), fa, bi.mod_id))
        items = self.item_keys()
        if items is not None and k not in items:
            dlc = k in (self.dlc_items() or set())
            cant = ""
            op = self._bi.intent.op
            why = _Refuse
            if dlc and self.dlc_route and op in _ADD_OPS:
                # as a store row naming such an item (StoreHook._build)
                got = self.dlc_only(key, (
                    f"item {k} is in a DLC copy of iteminfo only, so the "
                    f"drop goes into the DLC copy of record {key} only"))
                if isinstance(got, _Route):
                    if op == "list_insert":
                        # its place is counted in the base list: the copy
                        # finds the drop it goes before
                        got.ids = list(self._ids)
                    raise got
                why = _NoCopy
                cant = f", and the DLC's copy of this table can't take " \
                       f"record {key}: {got}"
            elif dlc and self.dlc_route:
                cant = "; to add it to the DLC's copy of the list, give it " \
                       "with list_append, list_extend, list_union, " \
                       "list_merge or list_insert"
            raise why(
                f"{spec['name']} {k} isn't an item of {self.game}'s iteminfo"
                + (f" (only its DLC copy holds it{cant})" if dlc else "")
                + ", and this list holds no drop with that key to copy, so "
                  "the kind of drop it is isn't known")
        if int(pay.value) == 0 and not self._strict:
            self.set_leaf(pay, int(k))
        elif int(pay.value) != int(k):
            raise _Refuse(f"a drop of an item holds its key twice, and the "
                          f"mod gives {k} and {pay.value}")
        fpath, fval = spec["fill"]
        node = elem
        for c in fpath.split("."):
            node = node.child(c)
        if int(node.value) != 0 or fpath in given:
            return
        n = count if count is not None else len(lst.children)
        if n < 2:
            # the roll count as the batch leaves it: DMM's DropSets mods
            # set drops before drop_roll_count
            if not self.final_int(key, spec["count_field"]):
                raise _Refuse(
                    f"a new drop in a set of one unrolled drop: such sets "
                    f"hold one of 0..10 or {fval} after the amounts on "
                    f"{self.game} ({spec['why']}), and which this one needs "
                    f"isn't known")
        self.set_leaf(node, fval)

    def _note_unnamed(self, key: int, cur: list[C.Node], final: list[C.Node],
                      shape: str, spec: dict) -> None:
        """A keyed whole-list set leaves out the elements the list held
        whose key the mod's list doesn't give: they are removed, and the
        note says which (not why: the mod may mean to replace them, or its
        list may be older than the game's)."""
        kpath, kname = spec["key"]
        left = [N._peek(e, kpath) for e in final]
        gone = []
        for e in cur:
            k = N._peek(e, kpath)
            if k in left:
                left.remove(k)
            else:
                gone.append(k)
        if gone:
            shown = ", ".join(map(str, gone[:5])) \
                + (", ..." if len(gone) > 5 else "")
            self._sums.append((self._bi.mod_name, "unnamed", key,
                               f"{len(gone)} ({kname} {shown})", len(gone)))

    def _writers(self, key: int, tops: Iterable[int],
                 member: str | None = None) -> list[int]:
        """The mods (ids, in batch order) whose intents wrote top-level
        fields ``tops`` of record ``key``; with ``member``, of a list only
        the ones that wrote the whole list or that member of an element.
        Else the mods that changed the record."""
        got: list[tuple[int, int]] = []
        for top in tops:
            name = self.lazy.field_names()[top]
            for pos, mid, path in self.top_touch.get((key, top), []):
                if member is None or _covers(path, name, member):
                    got.append((pos, mid))
        out: list[int] = []
        for _pos, mid in sorted(got):
            if mid not in out:
                out.append(mid)
        return out or list(self.sources.get(key, []))

    def _fill_leaves(self, key: int, li: int, fpath: str) -> list[C.Node]:
        """The ``fill`` number of each element of list field ``li`` of
        record ``key`` that has one."""
        out = []
        for node in self.T.tree(key).children[li].children:
            try:
                for c in fpath.split("."):
                    node = node.child(c)
            except C.PathError:
                continue
            if node.kind == C.INT:
                out.append(node)
        return out

    def sync_fill(self) -> None:
        """Every drop of a set the build leaves with more than one drop or
        a roll count holds the ``fill`` value after its amounts (65,535 on
        all 5,387 drops of such sets on game 2.07.03), whichever intent
        made the set so: a kept drop of a set of one unrolled drop holds
        0..10 there, and gets it. Noted for the mods that wrote the set's
        list or roll count. A value above 0 a mod gives by name is its own
        choice: it is written as given, and noted for that mod, since no
        such set of the game shows one."""
        for li, ci, fpath, fval in self._fills:
            for key in sorted(self.touched):
                if not self.T.has(key):
                    continue
                tree = self.T.tree(key)
                if len(tree.children[li].children) < 2 \
                        and not int(C.to_py(tree.children[ci]) or 0):
                    continue
                n = 0
                gave: dict[tuple[int, str], list[int]] = {}
                for node in self._fill_leaves(key, li, fpath):
                    old = int(node.value)
                    if old == fval:
                        continue
                    _n, mid = self._named.get(id(node), (None, None))
                    if id(node) in self.base_named:
                        mid = None
                        if old:
                            continue
                    if old and mid is not None:
                        gave.setdefault((mid, "kept level"), []).append(old)
                        continue
                    C.set_node(node, fval)
                    if mid is not None:
                        gave.setdefault((mid, "level"), []).append(old)
                    else:
                        n += 1
                for (mid, kind), vals in gave.items():
                    self._sums.append((
                        self._mod_names.get(mid, str(mid)), kind, key,
                        ", ".join(map(str, sorted(set(vals)))), len(vals)))
                if n:
                    for mid in self._writers(key, (li, ci)):
                        self._sums.append((self._mod_names.get(mid, str(mid)),
                                           "fill", key, f"{n} drop(s)", n))

    def sync_totals(self) -> list[tuple[int, int, int, list[int]]]:
        """Each touched record's ``totals`` field (``_totalDropRate``) set
        to the sum of its list's member (the drops' rates): on game
        2.07.03 it is that sum on all 15,421 sets, and a mod that changes
        the rates doesn't set it. A total is kept as written only when the
        highest priority mod that wrote the rates or the total wrote the
        total. Returns (key, old, new, mods that wrote the rates) of each
        one changed."""
        spec = N.totals_spec(self.lazy.layout, self.lazy.cls)
        if not spec:
            return []
        names = self.lazy.field_names()
        out = []
        for key in sorted(self.touched):
            if not self.T.has(key):
                continue
            tree = self.T.tree(key)
            for tname, (lname, mpath) in spec.items():
                ti, li = names.index(tname), names.index(lname)
                tt = self.top_touch.get((key, ti), [])
                lt = [x for x in self.top_touch.get((key, li), [])
                      if _covers(x[2], lname, mpath)]
                if tt and max(tt + lt)[1] in {m for _p, m, _x in tt}:
                    continue
                total = 0
                for e in tree.children[li].children:
                    v = N._peek(e, mpath)
                    if not _is_int(v):
                        total = None
                        break
                    total += v
                node = tree.children[ti]
                if total is None or node.kind != C.INT \
                        or int(node.value) == total:
                    continue
                old = int(node.value)
                C.set_node(node, total)
                out.append((key, old, total,
                            self._writers(key, (li,), mpath)))
        return out

    def summaries(self, totals: list[tuple[int, int, int, list[int]]],
                  only: tuple[str, ...] = ()) -> list[str]:
        """One note per mod for what the build did to many records
        (``only``: of these kinds)."""
        out = []
        there = " in the DLC's copy of the shops" if self.lazy.dlc else ""
        per: dict[tuple[str, str], list[tuple[int, str, int]]] = {}
        gone: dict[tuple[str, str], dict[int, None]] = {}
        for said in self._sums:
            mod, kind, key, what, n = said
            if only and kind not in only:
                continue
            if id(said) in self._sum_of and (by := self._taken_by(
                    self._sum_of[id(said)][1])) is not None:
                if by != mod:
                    gone.setdefault((mod, by), {})[key] = None
                continue
            per.setdefault((mod, kind), []).append((key, what, n))
        for (mod, by), said_of in gone.items():
            recs = [k for k in said_of if (mod, k) not in self.said_lost]
            if not recs:
                continue
            ex = ", ".join(self.lazy.entry_name(k) or str(k)
                           for k in recs[:3])
            more = f" and {len(recs) - 3} more" if len(recs) > 3 else ""
            out.append(
                f"'{mod}': new elements it adds to {len(recs)} record(s) "
                f"({ex + more}) aren't in the game: '{by}' changes the same "
                f"list and takes them out")
        for (mod, kind), got in per.items():
            ex = "; ".join(f"{self.lazy.entry_name(k) or k}: {w}"
                           for k, w, _n in got[:3])
            more = f"; and {len(got) - 3} more" if len(got) > 3 else ""
            if kind in ("renamed", "rekeyed"):
                ex = "; ".join(w for _k, w, _n in got[:3])
            if kind == "unnamed":
                out.append(
                    f"'{mod}': its whole lists of {len(got)} record(s) "
                    f"leave out {sum(n for _k, _w, n in got)} of the "
                    f"elements the game's lists hold there, and those were "
                    f"removed ({ex}{more})")
            elif kind == "raw_g":
                out.append(
                    f"'{mod}': {len(got)} shop row(s) it adds give raw_g 0, "
                    f"and were written with 65535 instead, the value every "
                    f"row of {self.game}'s shops holds ({ex + more})")
            elif kind == "restore":
                out.append(
                    f"'{mod}': {len(got)} shop row(s) it adds are marked "
                    f"is_restore_item 1, and were written as normal shop "
                    f"rows (0) instead{there}: another row already has that "
                    f"mark "
                    f"for the item, and the game refuses to load its shops "
                    f"when an item has two ({ex + more})")
            elif kind == "mark":
                out.append(
                    f"'{mod}': {len(got)} shop row(s) it gives are in the "
                    f"shop already and keep the is_restore_item they have, "
                    f"which isn't the one the mod gives: only the prices, "
                    f"the quantity, the threshold and the unlock of such a "
                    f"row are taken from the mod ({ex + more})")
            elif kind == "lock":
                out.append(
                    f"'{mod}': {len(got)} shop row(s) it gives are in the "
                    f"shop already and keep the unlock (sub_data) they have"
                    f"{there}: the one the mod gives can't be written "
                    f"({ex + more})")
            elif kind == "level":
                out.append(
                    f"'{mod}': {sum(n for _k, _w, n in got)} drop(s) it "
                    f"gives an enchant level (raw_56) are in sets with more "
                    f"than one drop or a roll count, and were written with "
                    f"65535 instead, the value every drop of such a set "
                    f"holds on {self.game} ({ex + more})")
            elif kind == "kept level":
                out.append(
                    f"'{mod}': {sum(n for _k, _w, n in got)} drop(s) of "
                    f"{len(got)} drop set(s) with more than one drop or a "
                    f"roll count have the enchant level (raw_56) the mod "
                    f"gives. No such set of {self.game} gives a level, so "
                    f"check in the game that the items drop with it "
                    f"({ex + more})")
            elif kind == "item drop":
                out.append(
                    f"'{mod}': {len(got)} new drop(s) name an item but are "
                    f"copied from a drop that gives a knowledge, so they "
                    f"would give nothing. They were written as drops of the "
                    f"item ({ex + more})")
            elif kind == "twin":
                got = list({k: (k, w, n) for k, w, n in got}.values())
                ex = "; ".join(f"{self.lazy.entry_name(k) or k}: {w}"
                               for k, w, _n in got[:3])
                more = f"; and {len(got) - 3} more" if len(got) > 3 else ""
                out.append(
                    f"'{mod}': the new elements it adds to {len(got)} "
                    f"record(s) don't say one value of {self.game}'s table, "
                    f"which was taken from the game's own elements of the "
                    f"same kind ({ex + more}). Check in the game that they "
                    f"work")
            elif kind == "unknown":
                out.append(
                    f"'{mod}': the weapon types it sets for {len(got)} "
                    f"equipment slot(s) leave out types that {self.game} "
                    f"has there and that the mod names nowhere, so it may "
                    f"be older than them. They were kept. To take a type "
                    f"out, the mod has to name it in a list_remove "
                    f"({ex + more})")
            elif kind == "look":
                ex = ", ".join(self.lazy.entry_name(k) or str(k)
                               for k, _w, _n in got[:3])
                more = f" and {len(got) - 3} more" if len(got) > 3 else ""
                out.append(
                    f"'{mod}': {len(got)} new item(s) ({ex + more}) were "
                    f"added without the special look the mod gives them, "
                    f"because its effect can't be added: {got[0][1]}")
            elif kind == "placed":
                for note in dict.fromkeys(w for _k, w, _n in got):
                    recs = list(dict.fromkeys(
                        k for k, w, _n in got if w == note))
                    ex = ", ".join(self.lazy.entry_name(k) or str(k)
                                   for k in recs[:3])
                    if len(recs) > 3:
                        ex += f" and {len(recs) - 3} more"
                    out.append(note.format(mod=mod, n=len(recs), names=ex))
            elif kind == "named":
                out.append(
                    f"'{mod}': {len(got)} new record(s) give no name, and "
                    f"got the one their own fields give every record of "
                    f"{self.game}'s table ({ex + more})")
            elif kind == "renamed":
                out.append(
                    f"'{mod}': {len(got)} new record(s) give another name "
                    f"than the one their own fields give every record of "
                    f"{self.game}'s table, and got that one instead "
                    f"({ex + more})")
            elif kind == "rekeyed":
                out.append(
                    f"'{mod}': {len(got)} new record(s) give a key that "
                    f"isn't the one of their mesh file, so the game would "
                    f"never find them. They were written under the right key "
                    f"instead ({ex + more})")
            elif kind == "from_dlc":
                out.append(
                    f"'{mod}': {len(got)} new record(s) are copies of a "
                    f"DLC's own, so they need that DLC ({ex + more})")
            elif kind == "same":
                recs = list(dict.fromkeys(k for k, _w, _n in got))
                ex = ", ".join(self.lazy.entry_name(k) or str(k)
                               for k in recs[:3])
                more = f" and {len(recs) - 3} more" if len(recs) > 3 else ""
                out.append(
                    f"'{mod}': {len(got)} new list element(s) of "
                    f"{len(recs)} record(s) leave out a value that is the "
                    f"same on every such element of {self.game}'s table, "
                    f"and that value was written ({ex + more})")
            elif kind == "letters":
                out.append(
                    f"'{mod}': {len(got)} new record(s) name "
                    f"{got[0][1]}. Those were written in the order of their "
                    f"letters, which is how the values lie in "
                    f"{self.game}'s table, but the game's data can't "
                    f"confirm which letter is which, so check the look in "
                    f"the game")
            elif kind == "constant":
                out.append(
                    f"'{mod}': {len(got)} new record(s) leave out fields "
                    f"that hold one value on every record of {self.game}'s "
                    f"table, and that value was written ({ex + more})")
            elif kind == "fill":
                out.append(
                    f"'{mod}': {len(got)} drop set(s) it changes have more "
                    f"than one drop or a roll count after this Apply, so "
                    f"all their drops hold 65535 after the amounts, as "
                    f"every drop of such a set does on {self.game} "
                    f"({ex}{more})")
        if totals:
            mods: dict[str, list[tuple[int, int, int]]] = {}
            for key, old, new, mids in totals:
                # A table shipped whole had its own totals right.
                for mid in (m for m in mids if m in self._not_whole):
                    mods.setdefault(self._mod_names.get(mid, str(mid)),
                                    []).append((key, old, new))
            for mod, got in mods.items():
                ex = "; ".join(f"{self.lazy.entry_name(k) or k}: {o:,} -> "
                               f"{n:,}" for k, o, n in got[:3])
                more = f"; and {len(got) - 3} more" if len(got) > 3 else ""
                out.append(
                    f"'{mod}': the total drop rate of {len(got)} drop set(s) "
                    f"whose drops it changes is written as the sum of the "
                    f"drops' rates, as every set's is on {self.game} "
                    f"({ex}{more})")
        return out

    def _table_template(self, key: int, shape: str, js: dict, spec: dict,
                        i: int) -> C.Node:
        """The game's element whose ``template`` value is the one ``js``
        gives, from the whole table (vanilla bytes), when every such
        element agrees on the members ``js`` doesn't name."""
        hpath, hval = spec["hidden"]
        tpath, tname = spec["template"]
        top, sub = shape.split(".", 1)[1].split("[", 1)[0], tpath
        idx = self.lazy.field_names().index(top)
        cache = self.__dict__.setdefault("_tpl_index", {})
        if shape not in cache:
            by: dict[str, list[C.Node]] = {}
            for rec in self.T.records:
                lst = self.T.vanilla_field(rec, idx) \
                    if rec.span is not None else None
                for e in (lst.children if lst is not None else ()):
                    if N._peek(e, hpath) != hval:
                        by.setdefault(repr(C.to_py(e.child(sub))), []
                                      ).append(e)
            cache[shape] = by
        cands = cache[shape].get(repr(js[tname]), [])
        what = shape.split(".", 1)[-1]
        if not cands:
            raise _Refuse(
                f"element {i} of the new {what} names {tname} "
                f"{js[tname]!r}, which no element of the game's table holds "
                f"on {self.game}, so its other members have no template")
        named = set()
        for name in js:
            ent = N.member_entry(self.lazy.layout, self.lazy.cls, shape,
                                 cands[0], name)
            if ent is not None and ent.get("zero_ok"):
                # its slot isn't proven: the elements must agree on both
                continue
            p = (ent or {}).get("path") or name
            named.add(p.split(".", 1)[0])
        names = cands[0].names
        keep = [j for j, n in enumerate(names) if n not in named]
        first = [cands[0].children[j].encode() for j in keep]
        if any([c.children[j].encode() for j in keep] != first
               for c in cands[1:]):
            raise _Refuse(
                f"element {i} of the new {what} names {tname} "
                f"{js[tname]!r}; the game's {len(cands)} elements with it "
                f"differ in members the mod doesn't name, so which to copy "
                f"isn't known")
        return cands[0]

    def _set_list(self, key: int, lst: C.Node, items: list, shape: str
                  ) -> None:
        if self.hook is not None and self.hook.owns(shape) \
                and not self._strict:
            self.hook.set_list(self, key, lst, items, shape)
            return
        if key not in self.added:
            self._keep_entries(lst, shape)
        self._whole_now.append(lst)
        st = self._state(lst)
        cur = list(lst.children)
        # (a record given whole has no elements of the game's to build on)
        spec = None if self._strict else \
            N.list_set_spec(self.lazy.layout, self.lazy.cls, shape)
        if spec is not None and "key" in spec \
                and all(isinstance(x, dict) for x in items):
            built, order = self._keyed_set(key, lst, cur, items, shape, spec)
        elif spec is not None and all(isinstance(x, dict) for x in items) \
                and not any(n in x for x in items
                            for n in spec["unless_named"]):
            built, order = self._shown_set(key, lst, cur, items, shape, spec)
        else:
            # Build the wanted elements at the end, then keep an existing
            # element wherever its bytes equal a wanted one (it keeps its
            # identity for later intents), and drop the rest.
            base = len(lst.children)
            built = [self.new_element(key, lst, shape, js, base + i,
                                      count=len(items))
                     for i, js in enumerate(items)]
            order = None
        pool: dict[bytes, list[C.Node]] = {}
        # Of two alike the first stays, but the game's own when the mod
        # gives bytes too: those speak about the game's. (A replay is told.)
        if self._replay_ids is None:
            own = self._bi.mod_id in self.bytes_mods
            if own:
                self._ids.append(["own"])
        elif own := self._replay_ids[:1] == [["own"]]:
            del self._replay_ids[0]
        for e in sorted(cur, key=lambda e: id(e) in st.added_by) \
                if own else cur:
            pool.setdefault(e.encode(), []).append(e)
        final: list[C.Node] = []
        kept: list[int] = []
        for i, b in enumerate(built):
            same = pool.get(b.encode())
            final.append(same.pop(0) if same else b)
            if final[-1] is not b and not self._is_added(st, final[-1]):
                kept.append(i)
            # (on another copy of the table the new one may be one it has)
            num = st.added_by.get(id(b))
            if num is not None and self._replay_ids is not None:
                self._created[num] = final[-1]
        # Which of them are the game's own: one the copy of a DLC lacks is
        # built there, and it stands for the game's (``_added_twin``).
        if self._replay_ids is None:
            if self.bytes_mods:     # (always: a list may hold lists)
                self._ids.append(["held", kept])
        elif self._replay_ids[:1] and self._replay_ids[0][0] == "held":
            for i in self._replay_ids.pop(0)[1]:
                self._games_like[id(final[i])] = final[i]
        if order is not None:
            final = order(final)
        self._log_kids(lst)
        stay = {id(f) for f in final}
        for e in cur:
            if id(e) not in stay:
                st.removed_by[id(e)] = self._bi.mod_name
        lst.children[:] = final
        for e in final:
            e.parent = lst
        lst._touch()
        if spec is not None and "key" in spec and key not in self.added:
            # (a record the mod adds is its own: nothing of the game's goes)
            self._note_unnamed(key, cur, final, shape, spec)
        view = st.view(self._bi.mod_id)
        self._log_view(view)
        view[:] = final
        self._miss(lst, None)

    # -- one intent -----------------------------------------------------

    def record_key(self, intent: Format3Intent) -> int:
        if _is_int(intent.key) and (intent.key in self.added
                                    or intent.key in self.seeded):
            return intent.key
        entry = intent.entry or ""
        if entry and _is_int(intent.key) and intent.key \
                and entry.lower() in (self.lazy.cls.lower(),
                                      self.lazy.stem.split(".", 1)[0]) \
                and not self.lazy.pinned.by_name.get(entry):
            # Some exports name the table's class as the entry (DMM's
            # "StoreInfo" with key 3101): the key names the record.
            intent = dataclasses.replace(intent, entry="")
        elif entry and self._entry_is_no_name(intent):
            intent = dataclasses.replace(intent, entry="")
        e, why = F._record_for(self.lazy.pinned, intent)
        if e is None:
            if _is_int(intent.key) and intent.key in self.deleted:
                raise _Refuse(f"record {intent.key} was deleted by "
                              f"'{self.deleted[intent.key]}'")
            if _is_int(intent.key) and not self.replay \
                    and intent.key in self.dlc_keys():
                if self.dlc_route and intent.op == "delete_record":
                    raise _Refuse(
                        f"record {intent.key} is in a DLC copy of "
                        f"{self.lazy.stem} only, and records can't be "
                        f"deleted from a DLC copy")
                if self.dlc_route:
                    raise _Route(intent.key, (
                        f"record {intent.key}"
                        f"{f' ({entry!r})' if entry else ''} is in a DLC "
                        f"copy of {self.lazy.stem} only, so it is written "
                        f"there only"))
                raise _Refuse(
                    f"record {intent.key}{f' ({entry!r})' if entry else ''} "
                    f"is in a DLC copy of {self.lazy.stem} only, not in the "
                    f"base table on {self.game}; CDUMM writes the base table "
                    f"and carries its changes into a DLC copy only for "
                    f"records the base holds, so a record only the DLC "
                    f"holds isn't written")
            raise _Refuse(why.replace(F.THIS_GAME, self.game))
        if e.key in self.deleted:
            raise _Refuse(f"record {e.key} was deleted by "
                          f"'{self.deleted[e.key]}'")
        return e.key

    def _entry_is_no_name(self, it: Format3Intent) -> bool:
        """Whether the record is told by ``it``'s key although its entry
        isn't that record's name: the entry is the key itself, or it names
        no record at all and the stock row the change adds to a store says
        which store it is for. The name of another record stays a refusal
        (the mod's key or its name is wrong, and which isn't known)."""
        key, entry = it.key, it.entry
        if not _is_int(key) or not key \
                or key not in self.lazy.pinned.by_key:
            return False
        name = self.lazy.entry_name(key)
        if not name or name == entry or self.lazy.pinned.by_name.get(entry):
            return False
        if entry == str(key):
            return True
        if self.lazy.cls != "StoreInfo" or it.op not in _APPEND_OPS \
                or not isinstance(it.new, dict) \
                or it.new.get("lookup_a") != key:
            return False
        return entry not in self.names_elsewhere()

    def _dlc_row(self, key: int, it: Format3Intent) -> Format3Intent:
        """``it``, whose ``where`` says ``"dlc": true`` (a row of the DLC
        copy's list), without it, on the copy; routed there from the
        base table."""
        where = {k: v for k, v in it.where.items() if k != "dlc"}
        if it.where["dlc"] is not True:
            raise _Refuse("'dlc' in 'where' can only be true")
        if it.op not in ("list_set", "list_remove", "remove"):
            raise _Refuse(f"'dlc' in 'where' is for list_set and "
                          f"list_remove, not {it.op}")
        if self.replay:
            return dataclasses.replace(it, where=where or None)
        what = (f"this change is for the DLC's copy of record {key} "
                f"({self.lazy.entry_name(key) or key}) only")
        if key not in self.dlc_keys():
            raise _Refuse(f"{what}, and this game has no DLC copy of "
                          f"{self.lazy.stem} with that record")
        if not self.dlc_route:
            raise _Refuse(f"{what}, and only the base table is written here")
        raise _Route(key, what)

    def dlc_only(self, key: int, why: str) -> _Route | str:
        """How a row or drop that belongs in the DLC's copy of record
        ``key`` gets there, or why it can't. Where the copy holds the
        record, the change is made in it. Where it doesn't, the copy gets
        the record: the game puts a DLC copy's records in place of the
        base ones, so it has to be the finished base record with the
        change made on top."""
        if key in self.dlc_keys():
            if self._bi is not None and self._bi.copies == ():
                return "the change's match doesn't hold there"
            return _Route(key, why)
        cant = self.dlc_place(key)
        return cant if cant else _Route(key, why, adds=True)

    def dlc_too(self, key: int, why: str, change: dict) -> None:
        """The part of the change being applied that belongs in the DLC's
        copy of record ``key`` alone, a record the copy is given: routed
        once the change itself is made (``_build_once``)."""
        self.later.append((dataclasses.replace(
            self._bi, intent=dataclasses.replace(
                self._bi.intent, **change)), _Route(key, why, adds=True)))

    def route(self, bi: BatchIntent, exc: _Route) -> None:
        """Log ``bi`` for the DLC copies only (``"dlc": true``, no
        element ids: the replay applies it as the mod gave it)."""
        self.routed.setdefault((bi.mod_id, bi.seq), (exc.key, exc.why))
        self.routes.append((bi.mod_id, bi.seq, exc.key, exc.why))
        op = {
            "key": exc.key, "mod_id": bi.mod_id, "mod_name": bi.mod_name,
            "seq": bi.seq, "intent": intent_to_json(bi.intent),
            "ids": list(exc.ids), "dlc": True}
        if bi.chain and "[*]" in (bi.intent.field or ""):
            op["chain"] = True
        if exc.adds:
            op["adds"] = True
        elif bi.copies is not None:
            op["copies"] = list(bi.copies)
        self.ops.setdefault(exc.key, []).append(op)

    def apply(self, bi: BatchIntent,
              late: dict[int, _Route | _NoCopy] | None = None) -> None:
        """Make one change, whole or not at all. ``late``: the places of
        the mod's list whose elements are left out here, and routed to the
        DLC's copy after it or, where that can't take them, named."""
        tick()
        self._bi = bi
        self.later = []
        self._late = late or {}
        self._mod_names[bi.mod_id] = bi.mod_name
        if not bi.whole:
            self._not_whole.add(bi.mod_id)
        self._ids = []
        part = (bi.mod_id, bi.seq, bi.intent.key)
        self._added_n = self._added_by_now.get(part, 0)
        self._undo = []
        self._undo_records = None
        self._log_intent = None
        self._notes_mark = len(self.notes)
        self._sums_mark = len(self._sums)
        self._pending = {}
        self._pending_text = []
        self._string_now = []
        self._fresh = set()
        self._made_now = {}
        self.outdone = {}
        self._types_now = {}
        self._setting = {}
        self._touch_now = []
        self._named_now = {}
        self._parts_now = []
        self._numbers_now = {}
        self._twin_now = ()
        self._said_now = []
        self._whole_now = []
        self._lifted = {}
        self._copied_now = []
        self._swaps = {}
        self._stands_now = {}
        self._stands_for_now = {}
        it = bi.intent
        try:
            key = self._apply(bi, it)
            self._check_made()
            if it.op not in _RECORD_OPS:
                self._check_refs()
            if key is not None and it.op not in _RECORD_OPS:
                self._agree(key)
                self._sign(key)
        except _Route as exc:
            # Nothing of it stays in the base table: the op log carries
            # it to the DLC replay, which applies it as a new intent.
            self._rollback()
            self._pending = {}
            self._pending_text = []
            self._string_now = []
            if exc.miss is not None:
                self._miss(*exc.miss)
            self._undo = []
            if exc.said:
                self.notes.append(exc.said)
            self.route(bi, exc)
            return
        except _Split as exc:
            self._gone += [n for i in range(self._added_n) if (
                n := self._created.get((bi.mod_id, bi.seq, i))) is not None]
            self._rollback()
            self.apply(bi, exc.late)
            to = {i: w for i, w in exc.late.items() if isinstance(w, _Route)}
            if to:
                self.later.append((
                    dataclasses.replace(bi, intent=dataclasses.replace(
                        it, new=[it.new[i] for i in to])),
                    next(iter(to.values()))))
            self.notes += [
                f"'{bi.mod_name}': "
                f"{self.lazy.entry_name(it.key) or it.entry or it.key}: "
                f"element {i} of the list the mod adds to {it.field} wasn't "
                f"added, the others were: {w}"
                for i, w in exc.late.items() if i not in to]
            return
        except (_Refuse, C.CodecError, N.NameRefused) as exc:
            self._rollback()
            raise _Refuse(str(exc)) from None
        except OverflowError:
            self._rollback()
            raise _Refuse("the change's number is too large for its "
                          "field") from None
        except UnicodeEncodeError as exc:
            self._rollback()
            raise _Refuse(
                f"the text {str(exc.object)[:60]!r} holds a broken Unicode "
                f"character, so it can't be written") from None
        except struct.error as exc:
            # this intent's own number, not the table's failure
            self._rollback()
            raise _Refuse(f"a number of it doesn't fit its field ({exc})"
                          ) from None
        except Exception as exc:
            self._rollback()
            raise _Refuse(_unexpected(exc)) from exc
        for nid, (node, _name) in self._named_now.items():
            self._named[nid] = (node, bi.mod_id)
        self._added_by_now[part] = self._added_n
        for slot, claims in self._pending.items():
            self._claims[(slot, bi.mod_id)] = claims[-1]
        self._stands.update(self._stands_now)
        self._stands_for.update(self._stands_for_now)
        self._text_is_index.extend(self._pending_text)
        for loc, i in self._string_now:
            by = self._string_by.setdefault(id(loc), [loc, None, None, set()])
            by[i] = bi.mod_id, bi.seq
            if i == 1:
                by[3].add(bi.mod_id)
        self._pending = {}
        self._pending_text = []
        self._string_now = []
        if key is not None:
            self._keep_mine(key, bi.mod_id)
        if self.keep_own:
            self._log_own(bi.mod_id)
        if key is not None:
            self.touched.add(key)
            self.bis_by_key.setdefault(key, []).append((bi.mod_id, bi.seq))
            self.sources.setdefault(key, [])
            if bi.mod_id not in self.sources[key]:
                self.sources[key].append(bi.mod_id)
            op = {
                "key": key, "mod_id": bi.mod_id, "mod_name": bi.mod_name,
                "seq": bi.seq,
                "intent": intent_to_json(self._log_intent or it),
                "ids": list(self._ids)}
            if bi.copies is not None:
                op["copies"] = list(bi.copies)
            self.ops.setdefault(key, []).append(op)
        pos = self._pos.get((bi.mod_id, bi.seq), -1)
        if key is not None and key in self.shared:
            self._changed(key, bi)
        for k, top, path in self._touch_now:
            self.top_touch.setdefault((k, top), []).append(
                (pos, bi.mod_id, path))
        self._touch_now = []
        self._undo = []

    def _keep_mine(self, key: int, mod_id: int) -> None:
        """Keep which values of record ``key`` the applied intent of mod
        ``mod_id`` wrote, whatever its operation was."""
        spans: dict[int, set[tuple[int, int]]] = {}
        for n, off, w in self._parts_now:
            spans.setdefault(id(n), set()).add((off, off + w))
        mine = self._mine.setdefault((key, mod_id), {})
        for kind, n, _old in self._undo:
            if kind not in ("val", "kids"):
                continue
            now = spans.get(id(n))
            had = mine.get(id(n), (n, set()))[1]
            mine[id(n)] = n, None if now is None or had is None \
                else had | now
            if now:
                self._numbers.setdefault(id(n), (n, set()))[1].update(
                    self._numbers_now.get(id(n), ()))

    def _log_own(self, mod_id: int) -> None:
        """Keep what the applied intent wrote as its mod's own
        (``as_seen``)."""
        def raw(n: C.Node, v: Any) -> bytes:
            return struct.pack(n.plan[1], v) \
                if n.kind in (C.INT, C.FLOAT) else bytes(v)
        old: dict[int, tuple[C.Node, Any]] = {}
        for kind, n, was in self._undo:
            if kind == "val":
                old.setdefault(id(n), (n, was))
        parts = {id(n) for n, _o, _w in self._parts_now}
        for nid, (n, was) in old.items():
            own = self._own.setdefault(nid, (n, {}))[1]
            now = raw(n, n.value)
            if n.kind == C.CSTRING:
                own[mod_id] = now
                continue
            got = own.setdefault(mod_id, {})
            before = raw(n, was)
            got.update((i, b) for i, b in enumerate(now)
                       if nid not in parts or b != before[i])
        for n, off, w in self._parts_now:
            now = raw(n, n.value)
            self._own.setdefault(id(n), (n, {}))[1].setdefault(
                mod_id, {}).update((i, now[i]) for i in range(off, off + w))

    def as_seen(self, key: int, elem: C.Node, shape: str,
                names: Iterable[str], mod_id: int) -> C.Node:
        """``elem`` with the values ``names`` have for mod ``mod_id``: the
        game's and the ones it wrote itself. ``elem`` as it is now where no
        other mod changed the record, and where those values can't be told
        apart (an element a mod added, a part a mod added or took away)."""
        if not elem.dirty or id(elem) in self._state(elem.parent).added_by \
                or all(m == mod_id
                       for m, _s in self.bis_by_key.get(key, ())):
            return elem
        try:
            seen = C._decode_exact(elem.desc, None, elem.buf, elem.start,
                                   elem.end)
            for name in names:
                now, was = (self.resolve_member(key, e, shape, name,
                                                create=False).node
                            for e in (elem, seen))
                now, was = _wrapper(now) or now, _wrapper(was) or was
                if now.children is not None or was.children is not None \
                        or now.plan != was.plan:
                    return elem
                own = self._own.get(id(now), (now, {}))[1].get(mod_id)
                if not own:
                    continue
                if was.kind == C.CSTRING:
                    C.set_node(was, own)
                    continue
                raw = bytearray(was.raw)
                for i, b in own.items():
                    raw[i] = b
                C.set_node(was, bytes(raw) if was.kind == C.BYTES else
                           struct.unpack(was.plan[1], raw)[0])
        except (_Refuse, C.CodecError):
            return elem
        seen.parent = elem.parent
        return seen

    def _apply(self, bi: BatchIntent, it: Format3Intent) -> int | None:
        op = it.op
        if op not in _KNOWN_OPS:
            raise _Refuse(f"op {op!r} isn't one CDUMM knows")
        self._check_effect_names(it)
        if op in _RECORD_OPS:
            return self._record_op(bi, it)
        if it.clone is not None:
            raise _Refuse("a clone block is only read on clone_record and "
                          "new_record intents")
        if is_raw(it.new):
            return self._apply_raw(bi, it)
        key = self.record_key(it)
        name = self.lazy.entry_name(key)
        if it.entry and name and it.entry not in (name, str(key)) \
                and self._entry_is_no_name(it):
            self.notes.append(
                f"'{bi.mod_name}': no record is named {it.entry!r}; its key "
                f"{key} is {name!r}, and the row it adds is for store {key}, "
                f"so it goes there")
            it = self._log_intent = dataclasses.replace(it, entry=name)
        if isinstance(it.where, dict) and "dlc" in it.where:
            it = self._dlc_row(key, it)
        field_path = it.field if isinstance(it.field, str) else ""
        if not field_path:
            raise _Refuse("the intent names no field")
        if isinstance(it.new, dict) and set(it.new) == {EDITS_KEY}:
            return self._apply_edits(bi, it, key)
        if self.hook is not None and self.hook.consumes(self, key, it):
            return None
        raw = N.raw_field_spec(self.lazy.layout, self.lazy.cls, field_path)
        if raw is not None:
            self._raw_patch(key, it, raw)
            return key
        field_path = self._grammar_field(bi, field_path)
        if op == "set":
            create = it.new is not None
        else:
            create = op in _APPEND_OPS or op in ("list_extend", "list_union",
                                                 "list_insert", "list_merge")
        r = self.resolve(key, field_path, create=create)
        self._check_old(key, r, it)
        if self.hook is not None and self.hook.owns_top(r.top_name):
            self.hook_keys.add(key)
            self.hook.before(self, key)
        if op == "set":
            v = it.new
            if self.hook is not None and self.hook.owns_top(r.top_name):
                v = self.hook.normalize(self, r.node, v)
            self.set_node_value(key, r.node, v, r, shape=r.shape)
            self._sync_drop_key(key, r.node)
            if self.hook is not None:
                self.hook.after_set(self, key, r, it.new)
            self._note_override(key, r, bi, it.new)
            if r.top >= 0 and r.path == r.top_name:
                self._put(self.forced, (key, r.top),
                          f"{it.entry or key}.{r.top_name}")
        elif op in ("add", "scale"):
            v = it.new if op == "add" else it.factor
            if op == "scale" and v is None:
                v = it.new
            if r.view is None and _wrapper(r.node) is not None:
                r = dataclasses.replace(r, node=_wrapper(r.node))
            before = r.node.encode()
            if r.view is not None:
                self.write_view(key, r, v, op=op)
            elif r.node.kind == C.INT:
                if r.ntype is None and self._kind(key, r.node) != "int":
                    raise _Refuse(f"{op} on a field whose number type isn't "
                                  f"known (the game's values here are 0/-1 "
                                  f"only, or read as floats)")
                cur = _as_type(r.node.value, r.ntype, r.node.plan[2])
                if r.node.plan[3] is False and r.transform == "fixed24":
                    cur >>= 24
                nv = self._combine(op, cur, v, r.ntype, r)
                if r.ntype == "i64" and _is_int(nv):
                    _int_range(nv, r.ntype)     # not a spelling of a mod's
                self.set_node_value(key, r.node, nv, r)
                self._note_override(key, r, bi, _shown(nv, r.ntype))
            elif r.node.kind == C.FLOAT:
                nv = self._combine(op, r.node.value, v, "f64", r)
                _pack_float(nv, r.node.plan[1])
                self.set_leaf(r.node, float(nv))
            else:
                raise _Refuse(f"{op} needs a number field, and this is a "
                              f"{r.node.kind_name}")
            self._build_on(key, r.node, before)
        else:
            self._list_op(bi, it, key, r)
        if self.hook is not None and self.hook.owns_top(r.top_name):
            self.hook.after_op(self, key)
        if r.top >= 0:
            self._put(self.labels, (key, r.top),
                      f"{it.entry or key}.{r.top_name}")
            self._touch_now.append((key, r.top, r.path))
        return key

    def _apply_edits(self, bi: BatchIntent, it: Format3Intent, key: int
                     ) -> int | None:
        """What a record given as bytes changes, each value where the
        game's own record has it (``_expand_blob``). A value the table's
        hook works out itself is noted as one given by name is, and goes
        neither into the record nor into the op log."""
        put = [js for js in it.new[EDITS_KEY]
               if not self._consumed(key, it, B.Edit.from_json(js))]
        if len(put) < len(it.new[EDITS_KEY]):
            it = self._log_intent = dataclasses.replace(
                it, new={EDITS_KEY: put})
        hooked = False
        for js in put:
            r = self._put_edit(key, B.Edit.from_json(js))
            hooked |= self.hook is not None \
                and self.hook.owns_top(r.top_name)
            name = f"{it.entry or key}.{r.top_name}"
            if r.path == r.top_name:
                self._put(self.forced, (key, r.top), name)
            self._put(self.labels, (key, r.top), name)
            self._touch_now.append((key, r.top, r.path))
            v = r.node.encode() if r.node.children is not None else \
                r.node.value
            self._note_override(key, r, bi,
                                v.hex() if isinstance(v, bytes) else v)
        if hooked:
            self.hook.after_op(self, key)
        return key if put else None

    def _consumed(self, key: int, it: Format3Intent, e: B.Edit) -> bool:
        """Whether the table's hook works out what ``e`` sets itself."""
        if self.hook is None or e.steps or e.data is None:
            return False
        return self.hook.consumes(self, key, dataclasses.replace(
            it, field=self.lazy.field_names()[e.top],
            new=C.to_py(C.decode_value(self.T.fields[e.top][1], e.data))))

    def _put_edit(self, key: int, e: B.Edit) -> N.Resolved:
        """One difference of a record given as bytes, written into record
        ``key``. A list step is the game's own element, wherever the mods
        before this one (and this one) left it."""
        name = self.lazy.field_names()[e.top]
        if name == CT.PLACED.get(self.lazy.cls):
            raise _Refuse(f"the mod's bytes change the record's conditions "
                          f"({name}), which are only written by their names")
        node = self.T.tree(key).children[e.top]
        path, shape = name, f"{self.lazy.cls}.{name}"
        for step in e.steps:
            i, tag = step if isinstance(step, tuple) else (step, None)
            if node.kind == C.LIST:
                node = self._games_own(key, node, i, path)
            elif tag is not None and (
                    node.kind != C.VARIANT
                    or int(node.children[0].value) != tag):
                raise _Refuse(f"{path} is of another type now than in the "
                              f"game's own record, so the value the mod's "
                              f"bytes change isn't there")
            elif (by := self._made_anew(key, node, i)) is not None:
                who = self._mod_names.get(by.mod_id, by.mod_id)
                raise _Refuse(f"{path} was emptied by '{who}' and is made "
                              f"anew, so the other values in it aren't the "
                              f"game's, which the mod's bytes go by")
            elif node.children is not None and i < len(node.children):
                if node.kind != C.ARRAY:
                    path += f".{node.names[i]}"
                    shape += f".{node.names[i]}"
                    node = node.children[i]
                    continue
                node = node.children[i]
            else:
                raise _Refuse(f"{path} holds no value there now")
            path += f"[{i}]"
            shape += "[]"
        r = N.Resolved(node, path, e.top, name, shape, display=path)
        if self.hook is not None and self.hook.owns_top(name):
            self.hook_keys.add(key)
            self.hook.before(self, key)
        if e.data is None:
            self._put_list(key, r, e)
            return r
        if e.data != node.encode():
            # (``_note_override`` names the one in ``writers``)
            seen = self.writers.get(id(node))
            self._note_lost(key, node, path, "sets it", seen and seen[0])
        self.give(node, e.data, path)
        if node.kind in (C.INT, C.FLOAT, C.BYTES):
            self._set_raw(node, {RAW_KEY: e.data.hex()}, None)
        elif node.kind == C.CSTRING:
            self.set_leaf(node, e.data[4:])
        elif node.children is None:
            raise _Refuse(f"{path} is a value CDUMM can't read, so it isn't "
                          f"written from bytes")
        else:
            self._put_parts(node, e.data, path)
        self._sync_drop_key(key, node)
        return r

    def _put_parts(self, node: C.Node, data: bytes, path: str) -> None:
        """Give a value that has parts the bytes ``data``."""
        self._log_kids(node)
        new = C.decode_value(node.desc, data).children
        for i, c in enumerate(node.children):
            self._swaps[id(c)] = c, path, new[i:i + 1]
        node.children[:] = new
        for c in new:
            c.parent = node
        node._touch()
        if node.desc == "LocalizableString":
            self._string_now += [(node, 1), (node, 2)]

    def _games_own(self, key: int, lst: C.Node, i: int, path: str,
                   gone_ok: bool = False) -> C.Node | None:
        """Element ``i`` of ``lst`` in the game's own record, wherever it
        is now, or the one that is it since a mod gave the whole list
        (``_link``). One a mod removed is refused, or None (``gone_ok``)."""
        st = self._state(lst)
        if self._replay_ids is not None:
            if not self._replay_ids:
                raise _Refuse("the replayed bytes have more list steps than "
                              "were recorded")
            ident = self._replay_ids.pop(0)
            return None if ident == ["gone"] else \
                self._find_identity(key, lst, ident)
        elem = self._as_opened(key, st, i)
        if elem is None:
            raise _Refuse(f"{path} isn't the game's own list any more: "
                          f"another change gives the value it is in anew")
        first, elem = elem, self._now(elem)
        if _pos_of(lst, elem) is None:
            if gone_ok:
                self._ids.append(["gone"])
                return None
            who = st.removed_by.get(id(elem), "another mod")
            raise _Refuse(f"element {i} of {path} was removed by '{who}'")
        self._ids.append(self._identity(key, lst, elem, st))
        if elem is not first:
            # (what the mod calls that element from here on)
            view = st.view(self._bi.mod_id)
            its = {id(x) for x in self._origins(elem)}
            self._log_view(view)
            view[:] = [elem if id(v) in its else v for v in view]
        return elem

    def _as_opened(self, key: int, st: _ListState, i: int) -> C.Node | None:
        """The game's element ``i`` of a list, or None when the list isn't
        the one the record was opened with."""
        elem = st.vanilla[i] if i < len(st.vanilla) else None
        return elem if elem is not None \
            and elem.buf is self.T.tree(key).buf else None

    def _put_list(self, key: int, r: N.Resolved, e: B.Edit) -> None:
        """What a record given as bytes does to one list. The work goes in
        this order, so that no step looks for an element another one took
        away or changed:

        1. find every element of the list the edit speaks about: the ones
           it takes out, the ones it moves, the ones it puts others
           between, what other bytes put where it puts its own and, on a
           DLC's copy, the ones the copy has of its own. Each is found by
           what it is (the game's element so and so, the one a mod added),
           never by the bytes it has now: a mod may have given it the
           bytes of another;
        2. take out the ones that go. Where new ones come for them they
           keep their places until those are there;
        3. lift the ones that move;
        4. place the moved and the new ones, run by run, in the list and
           in the mod's own view of it by one rule (``spot``): the new one
           that stands for an element goes where that is, or where the one
           is that other bytes put there; a run that comes for several,
           where those are; any other between the two it lies between in
           the mod's list, at the end when none follows. What stands for
           one of the game's is that one here. A new one that is there
           already isn't put in twice (``_added_twin``).

        What the bytes change in an element that stays is an edit of its
        own (``_put_edit``), which finds the element in the same way. Every
        other element stays, whoever's it is."""
        lst, me = r.node, self._bi
        st = self._state(lst)
        view = st.view(me.mod_id)
        # 1. find
        going = {i: self._games_own(key, lst, i, r.path, gone_ok=True)
                 for i in e.gone}
        moving = {i: self._games_own(key, lst, i, r.path, gone_ok=True)
                  for i in sorted(x for p in e.put for x in p.items
                                  if isinstance(x, int))}
        # (what other bytes put in the place of one that moves is that one)
        for i in [i for i, x in moving.items() if x is None]:
            moving[i] = self._stand_in(key, lst, i)
        skip = {*going, *moving}
        places = [self._between(key, lst, p, skip) for p in e.put]
        # what other bytes put where this mod puts its own
        theirs = {i: self._stand_in(key, lst, i)
                  for p in e.put for i in p.over if i is not None}
        apart, held = self._held_already(key, lst, e, {
            id(x) for x in (*going.values(), *moving.values(),
                            *theirs.values(),
                            *(x for at in places for x in at or ()))
            if x is not None})
        away = [i for i, x in (*going.items(), *moving.items()) if x is None]
        if self._replay_ids is None:
            for i in moving:
                if i in away and st.removed_by.get(
                        id(self._now(st.vanilla[i]))) == me.mod_name:
                    raise _Refuse(
                        f"the mod's bytes put element {i} of {r.path} in "
                        f"another place, and the mod itself takes it out")
        self._note_away(key, lst, r,
                        [i for i in away if theirs.get(i) is None],
                        any(isinstance(x, bytes) for p in e.put
                            for x in p.items))
        #: place of an element that goes -> what the edit puts there
        instead: dict[int, list[C.Node]] = {i: [] for i in e.gone}
        for i, elem in going.items():
            if elem is None:
                continue
            path = f"{r.path}[{i}]"
            self._swaps[id(elem)] = elem, path, instead[i]
            if not any(x == elem.encode() for p in e.put for x in p.items):
                self._note_lost(key, elem, path, "leaves it out")
        self._log_view(view)
        if me.mod_id in st.missing:
            self._miss(lst, 0)
        # 2. and 3. take out
        overs = {i for p in e.put for i in p.over if i is not None}

        def leave(elem: C.Node) -> None:
            self.remove(lst, elem)
            st.removed_by[id(elem)] = me.mod_name
        #: for each run, the ones that go where it comes, but for those
        #: one of it stands for
        gaps = [[i for i in e.gone if (p.after is None or i > p.after)
                 and (p.before is None or i < p.before) and i not in overs]
                for p in e.put]
        wait = overs.union(*gaps)
        for i, elem in going.items():
            if elem is not None and i not in wait:
                leave(elem)
        for elem in moving.values():
            if elem is not None:
                self.remove(lst, elem)
                self._lifted[id(elem)] = elem
        #: id of what goes or moves in the mod's own list -> its place in
        #: the game's
        lifted = {id(x): i for i, elem in (*going.items(), *moving.items())
                  if elem is not None for x in self._origins(elem)}
        if self._replay_ids is None:
            # (in the mod's own list they go or move too when another mod
            # took them out already: its later numbers count that list)
            lifted.update((id(st.vanilla[i]), i) for i in (*going, *moving)
                          if i < len(st.vanilla))
        view[:] = [v for v in view
                   if id(v) not in lifted or lifted[id(v)] in wait]
        # 4. place
        used: set[int] = set()
        #: (a replay's) what the base table has for a new one the copy has
        #: of its own: it counts for the next one alike
        spare: list[C.Node] = []
        for n, (p, place) in enumerate(zip(e.put, places, strict=True)):
            own = [held.get((n, j)) for j in range(len(p.items))]
            #: for each of the run, the ids of what is in its place now:
            #: the game's element, and what other bytes put there
            olds = [set() if i is None else {
                *(k for k, x in lifted.items() if x == i),
                *(id(x) for x in (going.get(i), theirs.get(i))
                  if x is not None)}
                for i in (p.over or [None] * len(p.items))]
            #: the ids of the ones that go and none of the run stands for
            rest = {k for k, i in lifted.items() if i in gaps[n]}
            if place is None and all(x is None for x in own) and not all(
                    any(id(c) in ids | rest for c in lst.children)
                    for ids in olds):
                raise _Refuse(f"an element goes into {r.path} between two "
                              f"that {self.lazy.stem} doesn't have, so its "
                              f"place there isn't known")
            nxt, prev = place or (None, None)
            #: the two it goes between: in the list, and in the mod's own
            ends = {id(lst.children): (nxt, prev), id(view): (nxt, prev)}
            if self._replay_ids is None:
                # (the mod's own list has the ones other mods took out)
                ends[id(view)] = self._around(p, st, skip,
                                              {id(x) for x in view})
            #: the last one of the run put in, by the same
            tails: dict[int, C.Node] = {}
            # (one the DLC's copy has of its own, where that lies in between)
            low = 0 if p.before is not None else max(
                (i + 1 for i, x in enumerate(lst.children)
                 if id(x) not in apart), default=0)
            beside = [{id(x)} if x is not None and self._lies(
                lst.children, x, (nxt, prev), low) else set() for x in own]

            def spot(elems: list[C.Node], j: int, *, olds=olds, ends=ends,
                     tails=tails, beside=beside, rest=rest) -> int:
                """Where the ``j``-th of the run goes in ``elems``."""
                at = {id(x): i for i, x in enumerate(elems)}
                got = [at[x] for x in olds[j] if x in at]
                if got:
                    return min(got)
                two = ends[id(elems)]
                for k in range(j + 1, len(olds)):
                    for x in olds[k] | beside[k]:
                        if x in at and (x in beside[k] or self._lies(
                                elems, elems[at[x]], two)):
                            return at[x]
                tail = tails.get(id(elems))
                after = None if tail is None or id(tail) not in at \
                    else at[id(tail)] + 1
                if after is not None and any(beside):
                    return after
                got = [at[x] for x in rest if x in at]
                if got:
                    return max(got)
                if after is not None and (two[0] is _FRONT or
                                          two[0] is None
                                          and two[1] is not None):
                    return after
                return self._slot(elems, *two)

            def see(elem: C.Node, j: int, *, spot=spot, olds=olds,
                    tails=tails) -> None:
                """Put ``elem`` into the mod's own view of the list."""
                i = spot(view, j)
                i -= sum(id(v) in olds[j] for v in view[:i])
                view[:] = [v for v in view if id(v) not in olds[j]]
                if _index(view, elem) is None:
                    view.insert(i, elem)
                tails[id(view)] = elem
            for j, item in enumerate(p.items):
                over = p.over[j] if p.over else None
                if isinstance(item, int):
                    elem = moving[item]
                    if elem is None:    # another mod removed it
                        if self._replay_ids is None:
                            see(st.vanilla[item], j)
                        continue
                    self._log_kids(lst)
                    lst.children.insert(spot(lst.children, j), elem)
                    lst._touch()
                    tails[id(lst.children)] = elem
                    see(elem, j)
                    continue
                their = theirs.get(over)
                twin, ids = own[j], self._replay_ids
                if ids and ids[0][:3] == ["twin", n, j]:
                    # (the one it was in the base table)
                    num = tuple(ids.pop(0)[3:])
                    got = self._created.get(num)
                    if _index(lst.children, got) is None:
                        pass
                    elif twin is None:
                        twin = got
                    else:       # (the copy's own is this one)
                        spare.append(got)
                elif twin is None and ids is not None:
                    twin = next((x for x in spare if x.encode() == item),
                                None)
                    spare = [x for x in spare if x is not twin]
                elif twin is None and ids is None:
                    # (a node with no children is false)
                    twin = self._added_twin(
                        key, lst, r.path, item, used, their,
                        [over] if over is not None else gaps[n],
                        over is not None)
                    if twin is not None:
                        self._ids.append(["twin", n, j,
                                          *st.added_by[id(twin)]])
                at = spot(lst.children, j)
                for x in [x for x in lst.children if id(x) in olds[j]]:
                    if x is twin:
                        continue
                    # the new one is there instead
                    at -= _pos_of(lst, x) < at
                    if x is their:
                        self._take_out(key, lst, r, over, x)
                    else:
                        leave(x)
                if own[j] is not None:
                    elem = own[j]
                    self._take_as_own(key, elem, item, r)
                    if beside[j]:
                        tails[id(lst.children)] = elem
                elif twin is not None:
                    elem = twin
                    used.add(id(elem))
                    self._added_n += 1
                    see(elem, j)
                else:
                    elem = self.insert(lst, at, item)
                    tails[id(lst.children)] = elem
                    used.add(id(elem))
                    self._bytes_put[id(elem)] = elem
                    if over is not None:
                        opened = self._as_opened(key, st, over) \
                            if self._replay_ids is None else None
                        if opened is not None:
                            self._stands_now[id(opened)] = elem
                        self._stands_for_now[id(elem)] = elem, \
                            None if opened is None else id(opened)
                    see(elem, j)
                for i in [over] if over is not None else gaps[n]:
                    if i in instead:
                        instead[i].append(elem)
            for x in [going[i] for i in gaps[n]]:
                if x is not None:
                    leave(x)
            view[:] = [v for v in view if id(v) not in rest]
        self.give(lst, self._own_list(lst), r.path, order=True)

    def _held_already(self, key: int, lst: C.Node, e: B.Edit,
                      found: set[int]) -> tuple[set[int], dict[tuple[int, int], C.Node]]:
        """(a replay on the DLC's copy) The elements of ``lst`` only the
        copy has (their ids), and which of them the new ones of ``e`` are
        already (place among ``e.put``, place in it): the bytes are held
        against the base game's record, so what they took over from the
        copy looks like the mod's. By their bytes, else by the thing they
        are about, each for one of them. ``found``: the ones the edit
        speaks about as elements of the game's (or a mod's); they aren't
        the copy's own."""
        none: tuple[set, dict] = set(), {}
        lz = self.lazy
        new = [((n, j), x) for n, p in enumerate(e.put)
               for j, x in enumerate(p.items) if isinstance(x, bytes)]
        if self._replay_ids is None or lz.base is None or not new \
                or key in self.seeded:
            return none
        if self._base_games is None:
            self._base_games = lz.base_table()
        T = self._base_games
        buf = self.T.tree(key).buf
        st = self._state(lst)
        if not T.has(key) or any(x.buf is not buf for x in st.vanilla):
            return none
        there = T.vanilla_field(T.record(key), e.top)
        for step in e.steps:
            there = there.children[step[0] if isinstance(step, tuple)
                                   else step]

        def node(data: bytes) -> C.Node:
            got = C.decode_value(lst.plan[1], data)
            got.parent = there
            return got
        key_of = _elem_keys(self)(e.top, there)
        # the ones that are the base game's: with the same bytes, as many
        # as it has (as ``_find_identity`` counts them) ...
        count: dict[bytes, int] = {}
        for x in there.children:
            raw = _was(x)
            count[raw] = count.get(raw, 0) + 1
        rest: list[C.Node] = []
        for x in st.vanilla:
            raw = _was(x)
            if count.get(raw):
                count[raw] -= 1
            else:
                rest.append(x)
        # ... and the ones about the same thing
        more = []
        for x in there.children:
            raw = _was(x)
            if count.get(raw):
                count[raw] -= 1
                more.append(x)
        was = [node(_was(x)) for x in rest]
        pairs = B.align(more, was, key_of, guess=False)
        left = [(x, w) for j, (x, w) in enumerate(zip(rest, was, strict=True))
                if j not in pairs and id(x) not in found
                and _pos_of(lst, x) is not None]
        if not left:
            return none
        pairs = B.align([w for _x, w in left], [node(x) for _at, x in new],
                        key_of, guess=False)
        return {id(x) for x, _w in left}, {
            new[j][0]: left[i][0] for j, i in pairs.items()}

    def _take_as_own(self, key: int, elem: C.Node, data: bytes,
                     r: N.Resolved) -> None:
        """The new element ``data`` of the mod's bytes is ``elem``, which
        the DLC's copy has already: it takes the values the mod gives."""
        me = self._bi
        self._created[(me.mod_id, me.seq, self._added_n)] = elem
        self._added_n += 1
        if data == elem.buf[elem.start:elem.end] or data == elem.encode():
            return
        said = len(self.notes)
        self._note_lost(key, elem, f"{r.path} (an element only the DLC's "
                                   f"copy has)", "sets it")
        # (the base build can't say it)
        self.cond_said.update(self.notes[said:])
        if elem.children is None:
            self.set_leaf(elem, C.decode_value(elem.desc, data).value)
            return
        self._put_parts(elem, data, r.path)

    def _stand_in(self, key: int, lst: C.Node, i: int) -> C.Node | None:
        """The element a mod's bytes put in the place of the game's element
        ``i`` of ``lst``, if it is there."""
        if self._replay_ids is not None:
            ident = self._replay_ids.pop(0) if self._replay_ids else ["gone"]
            got = None if ident == ["gone"] else \
                self._find_identity(key, lst, ident)
            # (one the DLC's copy has of its own stays: ``_held_already``)
            return got if id(got) in self._state(lst).added_by else None
        st = self._state(lst)
        old = self._as_opened(key, st, i)
        got = self._stands.get(id(old)) if old is not None else None
        got = got if got is None else self._now(got)
        if got is None or _pos_of(lst, got) is None:
            self._ids.append(["gone"])
            return None
        self._ids.append(self._identity(key, lst, got, st))
        return got

    def _take_out(self, key: int, lst: C.Node, r: N.Resolved, i: int,
                  elem: C.Node) -> None:
        """Take ``elem``, which stood for the game's element ``i``, out for
        the current mod's own one: of two, the later one counts."""
        st, me = self._state(lst), self._bi
        by = st.added_by[id(elem)][0]
        if by != me.mod_id:
            who = self._mod_names.get(by, by)
            self.notes.append(
                f"'{me.mod_name}': {self.lazy.entry_name(key) or key}."
                f"{r.path}[{i}]: '{who}' already put another element in its "
                f"place. The one this mod carries as bytes takes that place, "
                f"so what '{who}' put there is lost")
            self._tell_all(key, [r.top], [by])
            self._note_lost(key, elem, f"{r.path}[{i}]",
                            "takes its place", by)
        self.remove(lst, elem)
        st.removed_by[id(elem)] = me.mod_name

    def _note_away(self, key: int, lst: C.Node, r: N.Resolved,
                   away: list[int], puts: bool) -> None:
        """Say which of the game's elements the mod's bytes take out or
        move another mod took out before. ``puts``: they put new ones in."""
        st, me = self._state(lst), self._bi
        for i in away if self._replay_ids is None else ():
            who = st.removed_by.get(
                id(self._now(st.vanilla[i])), me.mod_name) \
                if i < len(st.vanilla) else me.mod_name
            if who == me.mod_name:
                continue
            both = puts and any(
                self._is_added(st, x) and self._mod_names.get(
                    st.added_by[id(x)][0]) == who for x in lst.children)
            self.notes.append(
                f"'{me.mod_name}': {self.lazy.entry_name(key) or key}."
                f"{r.path}: element {i} was already removed by '{who}'"
                + (". Which of the new ones stands for it isn't known, so "
                   "the list has the ones of both mods" if both else ""))

    def _between(self, key: int, lst: C.Node, p: B.Put, skip: set[int]
                 ) -> tuple[C.Node | None, C.Node | None] | None:
        """The elements ``p`` goes between: the nearest of the game's after
        it and before it that are still there (``skip``: the ones that
        go or move with this edit). None and None: at the end. None: this
        copy of the table has neither."""
        if p.before is None:
            return None, None
        st = self._state(lst)
        if self._replay_ids is not None:
            got: list[C.Node | None] = []
            idents = self._replay_ids.pop(0) if self._replay_ids else []
            for ident in idents if idents[:1] != [["front"]] else ():
                try:
                    got.append(ident and self._find_identity(key, lst, ident))
                except _Refuse:
                    got.append(None)
            if idents and idents[0] == ["front"]:
                return _FRONT, None
            if any(idents) and all(x is None for x in got):
                return None
            return tuple(got) if got else (None, None)
        buf = self.T.tree(key).buf
        nxt, prev = self._around(p, st, skip, {
            id(c) for c in lst.children
            if self._origins(c)[-1].buf is buf
            or self._instead_of(c) is not None})
        # (a node with no children is false)
        self._ids.append([None if x is None else
                          self._identity(key, lst, x, st)
                          for x in (nxt, prev)] if nxt is not _FRONT
                         else [["front"], None])
        return nxt, prev

    def _around(self, p: B.Put, st: _ListState, skip: set[int],
                here: set[int]) -> tuple[C.Node | None, C.Node | None]:
        """The nearest of the game's elements after and before ``p`` among
        the ones whose ids are ``here`` (None and None: at the end). One a
        mod's bytes put in the place of the game's is that one. Where the
        next one isn't there any more, but the one before is, or none is
        before, that alone counts (``_FRONT``: the front)."""
        if p.before is None:
            return None, None

        def near(places: Iterable[int]) -> tuple[int, C.Node | None]:
            for i in places:
                if i in skip or i >= len(st.vanilla):
                    continue
                old = st.vanilla[i]
                by = self._stands.get(id(old))
                for x in (old, self._now(old),
                          *(() if by is None else (self._now(by),))):
                    if id(x) in here:
                        return i, x
            return -1, None
        (i, nxt), (j, prev) = (
            near(range(p.before, len(st.vanilla))),
            near(range(-1 if p.after is None else p.after, -1, -1)))
        if i != p.before and p.after is None:
            return _FRONT, None
        return (None if i != p.before and j == p.after and prev is not None
                else nxt), prev

    @staticmethod
    def _lies(elems: list[C.Node], x: C.Node,
              two: tuple[C.Node | None, C.Node | None], low: int = 0
              ) -> bool:
        """Whether ``x`` is in ``elems`` before the first of ``two`` and
        after the second, and not before the place ``low``."""
        if two[0] is _FRONT:
            return False
        at = {id(c): i for i, c in enumerate(elems)}
        nxt, prev = (at.get(id(c)) if c is not None else None for c in two)
        i = at.get(id(x))
        return i is not None and max(
            low, 0 if prev is None else prev + 1) <= i and (
                nxt is None or i < nxt)

    @staticmethod
    def _slot(elems: list[C.Node], nxt: C.Node | None, prev: C.Node | None
              ) -> int:
        """The place in ``elems`` before ``nxt``, else after ``prev``, else
        at the end."""
        if nxt is _FRONT:
            return 0
        at = {id(x): i for i, x in enumerate(elems)}
        if nxt is not None and id(nxt) in at:
            return at[id(nxt)]
        if prev is not None and id(prev) in at:
            return at[id(prev)] + 1
        return len(elems)

    def _added_twin(self, key: int, lst: C.Node, path: str, data: bytes,
                    used: set[int], their: C.Node | None, about: list[int],
                    stands: bool) -> C.Node | None:
        """The element ``data`` where a mod added it already: it goes in
        once, as with ``_append``. ``used``: the ones counted, for bytes
        that add the same element more than once.

        Two that stand for two elements of the game's stay two, however
        alike they are, or one of the game's would be gone without a mod
        asking for it. So one that ``stands`` for the game's element
        ``about[0]`` is only the same as ``their``, which stands for it
        too, or, when nothing stands for it, as one this mod added by name
        or one the mod added that took it out. One that is added is the same as another added one, or as one
        that stands for an element that goes where this comes (``about``)."""
        st, me = self._state(lst), self._bi
        game = [st.vanilla[i] for i in about if i < len(st.vanilla)]
        gone = {st.removed_by.get(id(self._now(x))) for x in game
                if _pos_of(lst, self._now(x)) is None}

        def same(x: C.Node) -> bool:
            by = self._instead_of(x)
            if by is not None:
                return x is their or not stands and any(
                    by[1] == id(o) for o in game)
            who = st.added_by[id(x)][0]
            return not stands or their is None and (
                who == me.mod_id or self._mod_names.get(who) in gone)
        twin = next((x for x in lst.children if self._is_added(st, x)
                     and id(x) not in used
                     and id(x) not in self._games_like
                     and x.encode() == data and same(x)), None)
        if twin is None:
            return None
        used.add(id(twin))
        who = st.added_by[id(twin)][0]
        if who != me.mod_id:
            self.notes.append(
                f"'{me.mod_name}': {self.lazy.entry_name(key) or key}.{path} "
                f"already has this element, added by "
                f"'{self._mod_names.get(who, who)}', so it wasn't added "
                f"twice")
        return twin

    def changed_by(self, node: C.Node) -> set[int]:
        """The mods whose changes ``node`` holds now (``_sign``)."""
        got: set[int] = set()
        todo = [node]
        while todo:
            n = todo.pop()
            hands = [h for h in self._hands.get(id(n), ()) if h.stands()]
            got.update(h.mod_id for h in hands)
            if n.kind == C.LIST:
                got.update(h.mod_id for h in self._cut_from(n))
                got.update(self._movers[id(c)].mod_id for c in n.children
                           if id(c) in self._movers)
            if n.dirty or hands:
                todo.extend(n.children or ())
        n = node
        while not got and n.parent is not None:
            # (a value of an element a mod put in)
            if n.parent.kind == C.LIST:
                got.update(h.mod_id for h in self._hands.get(id(n), ())
                           if h.base is None)
            n = n.parent
        return got

    def _note_lost(self, key: int, node: C.Node, path: str, how: str,
                   named: int | None = None) -> None:
        """Say whose change to ``node`` goes when the mod's bytes put
        their own value there or take it out (``named``: a mod another
        note names)."""
        by = self._movers.get(id(node)) if how == "leaves it out" else None
        self._say_lost(key, path, how, {
            *self.changed_by(node), *([by.mod_id] if by is not None else ())
        } - {self._bi.mod_id, named})

    def _say_lost(self, key: int, path: str, how: str, mods: Iterable[int]
                  ) -> None:
        who = sorted(str(self._mod_names.get(m, m)) for m in mods)
        if who:
            names = " and ".join(f"'{w}'" for w in dict.fromkeys(who))
            self.notes.append(
                f"'{self._bi.mod_name}': "
                f"{self.lazy.entry_name(key) or key}.{path}: the record this "
                f"mod carries as bytes {how}, so what {names} changed there "
                f"is lost")
            top = re.split(r"[.\[ ]", path, maxsplit=1)[0]
            tops = {i for i, n in enumerate(self.lazy.field_names())
                    if n == top}
            self._said_lost(key, tops)
            self._tell_all(key, tops, mods)

    def _apply_raw(self, bi: BatchIntent, it: Format3Intent) -> int:
        """A byte patch the translator placed (``{"$raw": hex}``): the
        field is a codec path the translator proved, so it is walked as
        written. A mod-facing name (alias, export grammar, view, raw
        region) never stands in for it, whatever the alias tables hold.
        The table's own rules, the ``old`` bytes, the reference check
        (``apply``) and the drop's twin key hold as for any set; a value
        CDUMM works out itself refuses the edit, so the rest of the mod's
        record can be left out with it."""
        if it.op != "set" or it.match is not None:
            raise _Refuse("raw bytes are only written by a set on one "
                          "record")
        key = self.record_key(it)
        if key in self.added:
            raise _Refuse(f"record {key} is one '{self.added[key]}' adds, "
                          f"not the game's, so the patch's bytes aren't "
                          f"written into it")
        path = it.field if isinstance(it.field, str) else ""
        if self.hook is not None and self.hook.consumes(self, key, it):
            raise _Refuse(f"{path} is a value CDUMM works out itself here "
                          f"(a row's position, the number of rows, or "
                          f"whether one is a restore row), so the patch's "
                          f"bytes aren't written")
        r = self._resolve_codec(key, path)
        self._check_old(key, r, it)
        if self.hook is not None and self.hook.owns_top(r.top_name):
            self.hook_keys.add(key)
            self.hook.before(self, key)
        new, kept = self._raw_over(r.node, it)
        self.set_node_value(key, r.node, new, r, shape=r.shape)
        self._sync_drop_key(key, r.node)
        v = r.node.value
        nid = id(r.node)
        if kept:
            self._put(self.parts, nid, tuple(
                p for p in self.parts.get(nid, ()) if p not in kept))
        self._note_override(key, r, bi,
                            v.hex() if isinstance(v, bytes) else v)
        if kept:
            self._put(self.parts, nid, (*self.parts[nid], *kept))
        name = f"{it.entry or key}.{r.top_name}"
        if r.path == r.top_name:
            self._put(self.forced, (key, r.top), name)
        self._put(self.labels, (key, r.top), name)
        self._touch_now.append((key, r.top, r.path))
        return key

    def _raw_over(self, node: C.Node, it: Format3Intent
                  ) -> tuple[dict, list[tuple]]:
        """The bytes the byte patch ``it`` writes into ``node``, and the
        entries of ``parts`` it leaves standing: a number of the value that
        a mod before it gave by name, and that the patch doesn't change,
        stays as it is now. Which numbers other bytes belong to isn't known, so the rest
        of the value is as this mod has it: no number is half of each."""
        nums = self._numbers.get(id(node))
        if nums is None or not is_raw(it.old):
            return it.new, []
        old, new = (_hexbytes(v[RAW_KEY], None) for v in (it.old, it.new))
        cur = node.encode()
        if not len(old) == len(new) == len(cur):
            return it.new, []
        out, stay = bytearray(new), set()
        for number in nums[1]:
            if all(old[a:b] == new[a:b] for a, b in number):
                stay |= number
                for a, b in number:
                    out[a:b] = cur[a:b]
        return {RAW_KEY: out.hex()}, [
            p for p in self.parts.get(id(node), ()) if p[:2] in stay]

    def _resolve_codec(self, key: int, path: str) -> N.Resolved:
        """``path`` in record ``key`` read as the codec's own path and
        nothing else (list steps through the mod's ledger)."""
        names = self.lazy.field_names()
        try:
            comps = N.tokenize(path)
            top = N.resolve_top(self.lazy.cls, names, comps[0],
                                self.lazy.layout, self.game, self.lazy.stem)
        except N.NameRefused as exc:
            raise _Refuse(str(exc)) from None
        if names[top] != comps[0]:
            raise _Refuse(f"{comps[0]!r} isn't the layout's own name of a "
                          f"field")
        node = self.T.tree(key).children[top]
        codec, shape = names[top], f"{self.lazy.cls}.{names[top]}"
        index = self.index_fn(key)
        for c in comps[1:]:
            if isinstance(c, int):
                if node.kind == C.LIST:
                    node, pos = index(node, c)
                elif node.kind == C.ARRAY and 0 <= c < len(node.children):
                    node, pos = node.children[c], c
                else:
                    raise _Refuse(f"{codec} has no element {c}")
                codec += f"[{pos}]"
                shape += "[]"
                continue
            try:
                node = node.child(c)
            except C.PathError as exc:
                raise _Refuse(f"{codec}: {exc}") from None
            codec += f".{c}"
            shape += f".{c}"
        return N.Resolved(node, codec, top, names[top], shape, display=path)

    def _raw_int(self, key: int, field: str, v: dict) -> int | None:
        """The whole number the raw bytes ``v`` are in top-level
        ``field``, or None."""
        names = self.lazy.field_names()
        if field not in names or not self.T.has(key):
            return None
        node = self.T.tree(key).children[names.index(field)]
        if node.kind != C.INT:
            return None
        try:
            return int(struct.unpack(
                node.plan[1], _hexbytes(v[RAW_KEY], node.plan[2]))[0])
        except (_Refuse, struct.error):
            return None

    def note_mods(self, bis: Iterable[BatchIntent]) -> None:
        """Record the top-level names each mod uses on this table (a
        mod's export grammar is told by its names, ``grammars``)."""
        for bi in bis:
            fs = [bi.intent.field]
            if bi.intent.op in _RECORD_OPS and bi.intent.clone:
                # a clone's patches are the mod's names too
                fs += [p.get("field") for p in
                       bi.intent.clone.get("patches") or []
                       if isinstance(p, dict)]
                fs += list(bi.intent.clone.get("template") or {})
            for f in fs:
                if isinstance(f, str) and f:
                    self._mod_fields.setdefault(bi.mod_id, set()).add(
                        re.split(r"[.\[]", f, maxsplit=1)[0])

    def note_sets(self, bis: Iterable[BatchIntent]) -> None:
        """Record the batch's top-level number sets per record, in order,
        so a rule that depends on a count another intent sets later
        (``final_int``) reads the value the batch leaves there."""
        self._later = {}
        self._pos = {}
        for i, bi in enumerate(bis):
            self._pos[(bi.mod_id, bi.seq)] = i
            it = bi.intent
            f = it.field
            if it.op != "set" or not isinstance(f, str) or not f \
                    or re.search(r"[.\[]", f) \
                    or not (_is_int(it.new) or is_raw(it.new)):
                continue
            try:
                key = self.record_key(it)
            except Exception:
                continue
            v = self._raw_int(key, f, it.new) if is_raw(it.new) else it.new
            if v is None:
                continue
            self._later.setdefault((key, _fold(f)), []).append(
                ((bi.mod_id, bi.seq), v))

    def final_int(self, key: int, field: str) -> int:
        """Top-level number ``field`` of record ``key`` as the batch will
        leave it: the last set of it after the current intent, else what
        the record holds now."""
        here = self._pos.get((self._bi.mod_id, self._bi.seq), -1) \
            if self._bi is not None else -1
        idx = self.lazy.field_names().index(field)
        node = self.T.tree(key).children[idx]
        lo, hi = 0, 1 << 63
        if node.kind == C.INT:
            w, signed = node.plan[2], node.plan[3]
            lo, hi = (-(1 << (8 * w - 1)), (1 << (8 * w - 1)) - 1) \
                if signed else (0, (1 << (8 * w)) - 1)
        # a set the field can't hold is refused, so it leaves nothing
        later = [v for who, v in self._later.get((key, _fold(field)), [])
                 if self._pos.get(who, -1) > here
                 and _is_int(v) and lo <= v <= hi]
        if later:
            return int(later[-1])
        return int(C.to_py(node) or 0)

    def _grammar_path(self, mod_id: int, path: str) -> str:
        """``path`` read in the export grammar mod ``mod_id``'s names show
        (``grammars`` in table_aliases_207)."""
        gs = N.grammars_for(self.lazy.layout, self.lazy.cls)
        names = self._mod_fields.get(mod_id, set())
        for g in gs.values():
            if not names & set(g["markers"]):
                continue
            head = re.split(r"[.\[]", path, maxsplit=1)[0]
            tgt = g["fields"].get(head)
            if tgt:
                return tgt + path[len(head):]
        return path

    def _grammar_field(self, bi: BatchIntent, path: str) -> str:
        """``path`` read in the export grammar the mod's names show; the
        op log records the rewritten path, so a replay reads it the same
        way."""
        new = self._grammar_path(bi.mod_id, path)
        if new != path:
            self._log_intent = dataclasses.replace(
                self._log_intent or bi.intent, field=new)
        return new

    def _raw_patch(self, key: int, it: Format3Intent, spec: dict) -> None:
        """DMM's raw byte region (``old`` -> ``new`` hex of a run of the
        record, e.g. skill's ``_buff_data_raw``): every changed run is found
        in the record (``raw_region_207``), must lie inside one number or
        fixed blob, and is written there; one run whose place isn't
        certain refuses the intent."""
        try:
            old = bytes.fromhex(str(it.old or "").replace(" ", ""))
            new = bytes.fromhex(str(it.new or "").replace(" ", ""))
        except ValueError:
            raise _Refuse("'old' and 'new' must be hex bytes") from None
        if it.op != "set" or not old or len(old) != len(new):
            raise _Refuse(f"a raw byte region needs op set and 'old' and "
                          f"'new' of one length (got {len(old)} and "
                          f"{len(new)} bytes)")
        tree = self.T.tree(key)
        spans: list[tuple[int, int, C.Node]] = []
        full = b"".join(_leaf_spans(c, 0, spans, base)
                        for c, base in _bases(tree))
        ctx0 = int(spec.get("context", 12))
        patches: list[tuple[C.Node, int, bytes]] = []
        names = self.lazy.field_names()
        # The game's record says where a change goes, also when an earlier
        # mod changed this one: its change can make a buff that is on two
        # levels look like one that is on one.
        van = self._vanilla_spans(key)
        game = RR.Record.of(spec, van[0], van[2], van[1], names) \
            if van else None
        now: RR.Record | None = None
        game_reg: list = []
        now_reg: list = []
        over = 0
        i = 0
        while i < len(old):
            if old[i] == new[i]:
                i += 1
                continue
            j = i
            while j < len(old) and old[j] != new[j]:
                j += 1
            got = RR.place(game, old, i, j, ctx0, game_reg) if game \
                else RR.Placed()
            if got.at is not None:
                vat, (_vfull, vspans, vtops) = got.at, van
                leaf, off, vleaf, vtop = self._same_leaf(
                    tree, vspans, vtops, vat, j - i, i)
                cur, van_b = leaf.encode(), vleaf.encode()
                a, b = max(0, off - ctx0), off + (j - i) + ctx0
                if cur[a:b] == van_b[a:b]:
                    patches.append((leaf, off, new[i:j]))
                    i = j
                    continue
                # An earlier mod changed this value. The whole number that
                # holds the change, as this mod gives it, not only the
                # bytes that differ from its 'old': the earlier mod's
                # change may hold other bytes of the same number, and half
                # of each is a number neither mod wrote. Only that number:
                # the other numbers of a blob keep what they hold (an
                # earlier mod's change to them stays).
                u0, u1 = self._raw_number(spec, key, leaf, vleaf, vtop,
                                          vtops, off, off + (j - i), i)
                r0 = vat - i                  # the region's start
                s0 = vat - off                # the value's start
                lo, hi = max(s0 + u0, r0), min(s0 + u1, r0 + len(old))
                if any(cur[k] != van_b[k] for k in range(u0, u1)
                       if not lo <= s0 + k < hi):
                    raise _Refuse(
                        f"the change at {i} of the region is in a "
                        f"number an earlier mod in this Apply changed, "
                        f"and the region doesn't hold all of that "
                        f"number, so its value would be neither mod's")
                patches.append((leaf, lo - s0, new[lo - r0:hi - r0]))
                over += 1
                i = j
                continue
            stale = got.stale
            if not got.unsure and (game is None or full != game.full):
                # not in the game's record: a value an earlier mod gave
                # it, or a record a mod added
                if now is None:
                    now = RR.Record.of(spec, full, tree.children, spans,
                                       names)
                got = RR.place(now, old, i, j, ctx0, now_reg)
            if got.at is None and stale is not None:
                raise _Refuse(
                    f"the change at {i} of the region was made for a cost "
                    f"of {stale[0]}, and the game's own cost there is "
                    f"{stale[1]} on {self.game}, so it wasn't made. The mod "
                    f"needs an update by its author")
            if got.unsure:
                raise _Refuse(
                    f"the bytes around the change at {i} of the region are "
                    f"in this record on {self.game}, but the region doesn't "
                    f"show for certain that they are the ones the mod means "
                    f"(another level or value reads the same, or the game "
                    f"changed their list), so where it goes isn't known")
            if got.at is None:
                raise _Refuse(
                    f"the bytes around the change at {i} of the region "
                    f"aren't in this record on {self.game} (the game's "
                    f"layout of it changed), so where it goes isn't known")
            at = got.at
            hit = [s for s in spans if s[0] < at + (j - i) and s[1] > at]
            if len(hit) != 1 or hit[0][2].kind not in (C.INT, C.BYTES):
                raise _Refuse(
                    f"the change at {i} of the region spans "
                    f"{len(hit)} values of this record on {self.game}, not "
                    f"one number or fixed blob")
            s0, _s1, leaf = hit[0]
            patches.append((leaf, at - s0, new[i:j]))
            i = j
        if over:
            self.notes.append(
                f"'{self._bi.mod_name}': {self.lazy.entry_name(key) or key}."
                f"{it.field}: {over} change(s) were placed by the game's own "
                f"bytes, because an earlier mod in this Apply changed the "
                f"bytes around them; the number that holds each is "
                f"written as this mod gives it")
        if any(full[s0:s1] != leaf.encode() for s0, s1, leaf in spans):
            raise _Refuse(f"this record's values on {self.game} don't line "
                          f"up with its bytes, so a raw region can't be "
                          f"placed in it")
        for leaf, off, data in patches:
            raw_b = bytearray(leaf.encode())
            raw_b[off:off + len(data)] = data
            fresh = C._decode_exact(leaf.desc, leaf.plan, bytes(raw_b), 0,
                                    len(raw_b))
            self.set_leaf(leaf, fresh.value)
            top = next(c for c in tree.children
                       if any(c is x for x in _up(leaf)))
            path = names[_index(tree.children, top)]
            if leaf is not top:
                path = f"{path}.{_path_of(leaf, top)}".replace(".[", "[")
            v = leaf.value
            self._note_writer(key, leaf, path, off, off + len(data),
                              self._bi, v if _is_int(v) else data.hex())
        if not patches:
            self.notes.append(f"'{self._bi.mod_name}': {it.field}: 'old' "
                              f"and 'new' are the same bytes")

    def _vanilla_spans(self, key: int) -> tuple | None:
        """Record ``key`` as the game has it: its bytes, leaf spans and
        top-level fields (for ``_raw_patch``), or None for a record this
        Apply added."""
        rec = self.T.record(key)
        if rec.span is None:
            return None
        tops = []
        for idx in range(len(self.T.fields)):
            f = self.T.vanilla_field(rec, idx)
            if f is None:
                return None
            tops.append(f)
        spans: list[tuple[int, int, C.Node]] = []
        full = b""
        for f in tops:
            full += _leaf_spans(f, 0, spans, len(full))
        return full, spans, tops

    def _same_leaf(self, tree: C.Node, vspans: list, vtops: list,
                   vat: int, width: int, i: int
                   ) -> tuple[C.Node, int, C.Node, C.Node]:
        """The value of ``tree`` at the place of the game's value that
        holds bytes ``vat..vat+width`` of the record, the offset in it,
        and the game's value with its top-level field."""
        hit = [s for s in vspans if s[0] < vat + width and s[1] > vat]
        if len(hit) != 1 or hit[0][2].kind not in (C.INT, C.BYTES):
            raise _Refuse(f"the change at {i} of the region spans "
                          f"{len(hit)} values of this record on {self.game}, "
                          f"not one number or fixed blob")
        s0, _s1, vleaf = hit[0]
        top = vleaf
        while top.parent is not None:
            top = top.parent
        idx = next(k for k, t in enumerate(vtops) if t is top)
        node = tree.children[idx]
        path = _path_of(vleaf, top) if vleaf is not top else ""
        for part in filter(None, path.replace("[", ".[").split(".")):
            try:
                if node.kind == C.LIST:
                    # (the game's n-th, wherever an earlier mod left it)
                    lst, k = node, int(part[1:-1])
                    van = self._state(lst).vanilla
                    node = van[k] if k < len(van) \
                        and _pos_of(lst, van[k]) is not None else None
                else:
                    node = node.child(int(part[1:-1]) if part.startswith("[")
                                      else part)
            except C.PathError:
                node = None
            if node is None:
                break
        if node is None or node.kind != vleaf.kind \
                or (node.start, node.end) != (vleaf.start, vleaf.end) \
                or len(node.encode()) != len(vleaf.encode()):
            raise _Refuse(
                f"the bytes around the change at {i} of the region were "
                f"changed by an earlier mod in this Apply, and the value "
                f"that holds them in the game's record isn't where it was "
                f"any more, so where it goes isn't known")
        return node, vat - s0, vleaf, top

    def _raw_number(self, spec: dict, key: int, leaf: C.Node,
                    vleaf: C.Node, vtop: C.Node, vtops: list, a: int,
                    b: int, i: int) -> tuple[int, int]:
        """The bytes ``(start, end)`` of ``leaf`` (the game's ``vleaf``)
        that make up the number holding bytes ``a..b`` of it: all of an
        integer, the parts of a blob its layout names (``numbers`` of the
        raw field's alias, by the blob's place with its variant cases). A
        blob without a known layout gives the changed bytes alone, and
        only if the earlier mod left the rest of the blob as the game has
        it (else which of its numbers holds the change isn't known)."""
        width = len(leaf.encode())
        if leaf.kind == C.INT:
            return 0, width
        idx = next(k for k, t in enumerate(vtops) if t is vtop)
        place = _raw_place(vleaf, vtop, self.lazy.field_names()[idx])
        parts = (spec.get("numbers") or {}).get(f"{place}#{width}")
        if parts:
            got = [(o, o + w) for o, w in parts if o < b and o + w > a]
            if got and all(any(s <= k < e for s, e in got)
                           for k in range(a, b)):
                return min(s for s, _e in got), max(e for _s, e in got)
        cur, van_b = leaf.encode(), vleaf.encode()
        if any(cur[k] != van_b[k] for k in range(width) if not a <= k < b):
            raise _Refuse(
                f"the change at {i} of the region is in a {width}-byte "
                f"blob ({place}) an earlier mod in this Apply changed too, "
                f"and which of the blob's numbers holds it isn't known on "
                f"{self.game}, so it isn't written over that mod's change")
        return a, b

    def _sync_drop_key(self, key: int, node: C.Node) -> None:
        """A case-0 DropInfo (the layout's ``sub_1424B1080``: a store row's
        item, a drop set's drop) holds its item key twice, as the u64
        ``v.value.v.m0`` and as the case's u32 payload ``m1.value``: on
        2.07.03 they are equal in every one of storeinfo's rows and all
        17,288 of dropsetinfo's case-0 drops. A set of either sets both."""
        if node.kind != C.INT:
            return
        inner = node.parent
        if inner is not None and inner.kind == C.VARIANT:
            var, inner = inner, inner.parent
        else:
            var = None
        if inner is None or inner.kind != C.STRUCT \
                or tuple(inner.names[:2]) != ("m0", "m1"):
            return
        reader, hops = inner.parent, 0
        while reader is not None and hops < 4 \
                and N._bare(reader.desc) != "sub_1424B1080":
            reader, hops = reader.parent, hops + 1
        if reader is None or N._bare(reader.desc) != "sub_1424B1080":
            return
        m0, m1 = inner.children[0], inner.children[1]
        if m1.kind != C.VARIANT or int(m1.children[0].value) != 0 \
                or len(m1.children) < 2:
            return
        payload = m1.children[-1]
        if var is not None and node is payload:
            twin = m0
        elif node is m0:
            twin = payload
        else:
            return
        if twin.kind != C.INT:
            return
        self._twin_now = (node, twin)
        self.claim((id(inner), "dropkey"),
                   "the payload" if twin is m0 else "the u64 copy",
                   int(node.value), "a drop's item key (held twice)")
        if int(twin.value) == int(node.value):
            return
        if int(node.value) >= 1 << (8 * twin.plan[2]):
            raise _Refuse(f"item key {node.value} doesn't fit the "
                          f"{twin.plan[2]}-byte copy of it")
        self.set_leaf(twin, int(node.value))
        self.notes.append(
            f"'{self._bi.mod_name}': {self.lazy.entry_name(key) or key}: the "
            f"item key is held twice (value.raw_q and value.payload.body); "
            f"both were set to {int(node.value)}")

    def _before_mods(self, key: int, r: N.Resolved) -> C.Node | None:
        """The value ``r`` as the game has it, where only other mods of this
        Apply changed it. None where it is as the game has it, where the
        current mod changed it itself, and where a mod put it there."""
        n, me = r.node, self._bi.mod_id
        if key in self.added or n.buf is not self._opened(key) \
                or n.encode() == bytes(n.buf[n.start:n.end]) \
                or all(m == me for m, _seq in self.bis_by_key.get(key, ())):
            return None
        a, b = (0, _WHOLE) if r.view is None else (
            r.view.offset, r.view.offset + r.view.width)
        for node, spans in self._mine.get((key, me), {}).values():
            if any(x is n for x in _up(node)) and (
                    spans is None or any(s < b and a < e for s, e in spans)):
                return None
        return C._decode_exact(n.desc, n.plan, n.buf, n.start, n.end)

    def _check_old(self, key: int, r: N.Resolved, it: Format3Intent) -> None:
        """Refuse ``it`` where the game holds another value than the one it
        was made for (``old``). Where a mod before it changed the value, the
        game's own counts: both were made for this game, and the later one,
        which has the higher priority, wins as without ``old``."""
        old = it.old
        if old is None:
            return
        from cdumm.engine.format3_apply import _match_value_equals
        n = r.node
        if r.spread:
            if not isinstance(old, list) or len(old) != len(r.spread):
                raise _Refuse(f"{r.display} is {len(r.spread)} values, not "
                              f"{old!r}")
            for name, x in zip(r.spread, old, strict=True):
                self._check_old(key, self.resolve_member(
                    key, n, r.shape, name), dataclasses.replace(it, old=x))
            return
        if r.view is None and not isinstance(old, dict) \
                and _wrapper(n) is not None:
            n = _wrapper(n)             # (``old`` is the value in it)
            r = dataclasses.replace(r, node=n)
        if is_raw(old):
            # the byte-patch translator's form: the value's exact bytes
            # (or the very bytes the edit writes: nothing changes then,
            # as for the second of a drop's two copies of its item key)
            if n.children is not None or n.kind not in (C.INT, C.FLOAT,
                                                        C.BYTES):
                raise _Refuse("raw bytes compare with a whole fixed-width "
                              "value only")
            want = _hexbytes(old[RAW_KEY], None)
            got_b = n.raw
            if got_b != want and not (is_raw(it.new) and got_b == _hexbytes(
                    it.new[RAW_KEY], None)):
                was = self._before_mods(key, r)
                if was is not None and was.raw != want:
                    raise _Refuse(
                        f"expected the bytes {want.hex()} here, and the game "
                        f"has {was.raw.hex()} (the mod was made for other "
                        f"values)")
                if was is None:
                    raise _Refuse(
                        f"expected the bytes {want.hex()} here, found "
                        f"{got_b.hex()} (an earlier mod changed this value, "
                        f"or this copy of the table holds another)")
            return
        if isinstance(old, str) and not old.strip().lstrip("-").isdigit() \
                and n.kind != C.CSTRING:
            if n.kind == C.BYTES:
                want = _hexbytes(old, None)
                if n.value != want:
                    was = self._before_mods(key, r)
                    if was is None or was.value != want:
                        raise _Refuse(f"expected {old}, found "
                                      f"{(was or n).value.hex()}")
                return
            raise _Refuse(
                f"raw byte replacement ('old' bytes) inside a record isn't "
                f"possible on {self.game}; the record layouts moved")

        def differs(r: N.Resolved) -> tuple[Any, str | None] | None:
            got, nt = _held(r, old)
            want = _as_stored(old, nt)
            if _match_value_equals(got, want) \
                    or _no_nan(got) == _no_nan(want) or (
                    _is_int(got) and _match_value_equals(
                        _other_sign(r, got), want)):
                return None
            return got, nt
        bad = differs(r)
        if bad is None:
            return
        was = self._before_mods(key, r)
        if was is not None:
            bad = differs(dataclasses.replace(r, node=was))
        if bad is not None:
            got, nt = bad
            by = self.writers.get(id(r.node))
            why = "the mod was made for other values" if by is None \
                or was is not None or by[0] == self._bi.mod_id else \
                f"an earlier mod in this Apply, '{by[1]}', changed it"
            raise _Refuse(f"expected {old!r} here, found "
                          f"{_shown(got, nt)!r} ({why})")

    def _note_override(self, key: int, r: N.Resolved, bi: BatchIntent,
                       new: Any) -> None:
        if r.spread and isinstance(new, list):
            # one name for several values: each has a writer of its own
            for name, v in zip(r.spread, new, strict=True):
                part = self.resolve_member(key, r.node, r.shape, name)
                self._note_override(key, dataclasses.replace(
                    part, path=f"{r.path}.{part.path}"), bi, v)
            return
        if r.view is None and _wrapper(r.node) is not None:
            r = dataclasses.replace(r, node=_wrapper(r.node))
        if r.node.children is not None:
            return
        if r.transform == "zero_flag":
            new = r.node.value      # the note gives the field's own numbers
        a, b = (0, _WHOLE) if r.view is None else (
            r.view.offset, r.view.offset + r.view.width)
        self._note_writer(key, r.node, r.path, a, b, bi, new)

    def _note_writer(self, key: int, node: C.Node, path: str, a: int, b: int,
                     bi: BatchIntent, new: Any) -> None:
        """The current change gave bytes ``a..b`` of the value ``node``:
        say so where another mod had given them something else. (Two mods
        may each set a number of one blob, and give one number in two
        ways.)"""
        had = self.parts.get(id(node), ())
        now = node.encode()[a:b]
        prev = next((x for x in reversed(had) if x[0] < b and a < x[1]), None)
        if prev is not None and prev[2] != bi.mod_id \
                and prev[:2] + prev[5:] != (a, b, now):
            for n in self._twin_now if node in self._twin_now else [node]:
                self._tell(key, n, prev[2], (a, b))
            self.notes.append(
                f"'{bi.mod_name}' overrides '{prev[3]}' on "
                f"{self.lazy.entry_name(key) or key}.{path} "
                f"({prev[4]!r} -> {new!r})")
        self._put(self.parts, id(node), (
            *(x for x in had if not (a <= x[0] and x[1] <= b)),
            (a, b, bi.mod_id, bi.mod_name, new, now)))
        self._put(self.writers, id(node), (bi.mod_id, bi.mod_name, new))

    # -- list ops -------------------------------------------------------

    def _list_op(self, bi: BatchIntent, it: Format3Intent, key: int,
                 r: N.Resolved) -> None:
        lst = r.node
        wshape = r.shape
        # a reader's one-member wrappers around the list ({v: {v: [...]}})
        while lst.kind == C.STRUCT and lst.names == ("v",) and lst.children:
            lst = lst.children[0]
            wshape += ".v"
        inner = N.level_list(self.lazy.layout, self.lazy.cls, wshape)
        if inner and lst.kind == C.STRUCT and lst.names == (inner,):
            lst = lst.children[0]
            wshape += f".{inner}"
        if lst.kind == C.LIST and lst is not r.node:
            r = dataclasses.replace(r, node=lst, shape=wshape)
        if lst.kind != C.LIST:
            raise _Refuse(f"{it.op} needs a list, and {it.field} is a "
                          f"{lst.kind_name}")
        if r.only or r.refs:
            self._check_only(r, it.new if isinstance(it.new, list)
                             else [it.new])
        self._part_of_new(r)
        op = {"append": "list_append", "remove": "list_remove",
              "merge": "list_merge"}.get(it.op, it.op)
        st = self._state(lst)
        view = st.view(bi.mod_id)
        shape = r.shape + "[]"
        if self.hook is not None and self.hook.owns(shape):
            self.row_keys.add(key)
        if op in ("array_append", "list_append"):
            try:
                self._append(key, lst, shape, it.new, view)
            except _Route as exc:
                exc.miss = lst, len(view)
                raise
        elif op == "list_extend":
            if not isinstance(it.new, list):
                raise _Refuse("list_extend takes a JSON list of elements")
            self._each(lst, it.new, view, functools.partial(
                self._append, key, lst, shape, view=view))
        elif op == "list_union":
            self._union(key, lst, shape, it.new, view)
        elif op == "list_insert":
            idx = it.index if it.index is not None else \
                (it.where or {}).get("index")
            if not _is_int(idx):
                raise _Refuse("list_insert needs an integer 'index'")
            n = len(view)
            j = idx + n if idx < 0 else idx
            if self._replay_ids is not None:
                ident = self._replay_ids.pop(0) if self._replay_ids else None
                if ident is None or ident == ["end"]:
                    pos, j = len(lst.children), len(view)
                else:
                    before = self._find_identity(key, lst, ident)
                    pos = _pos_of(lst, before)
                    j = next((i for i, v in enumerate(view) if v is before),
                             len(view))
            else:
                self._known_place(st, idx, n)
                if not 0 <= j <= n:
                    raise _Refuse(f"the list has {n} element(s) for this "
                                  f"mod; there is no place {idx} to insert "
                                  f"at")
                if j == n:
                    last = next((_pos_of(lst, v) for v in reversed(view)
                                 if _pos_of(lst, v) is not None), None)
                    pos = len(lst.children) if last is None else last + 1
                    self._ids.append(["end"])
                else:
                    pos = _pos_of(lst, view[j])
                    if pos is None:
                        who = st.removed_by.get(id(view[j]), "another mod")
                        raise _Refuse(f"element {idx} was removed by '{who}'")
                    self._ids.append(self._identity(key, lst, view[j], st))
            try:
                elem = self.new_element(key, lst, shape, it.new, pos)
            except _Route as exc:
                exc.miss = lst, j
                raise
            self._log_view(view)
            view.insert(j, elem)
            self._moved(st, 1)
        elif op in ("list_remove", "list_set"):
            hits = self._select(key, lst, shape, it, view)
            if op == "list_remove":
                self._keep_entries(lst, shape)
                for e in hits:
                    if _pos_of(lst, e) is None:
                        self.notes.append(
                            f"'{bi.mod_name}': an element of {it.field} was "
                            f"already removed by "
                            f"'{st.removed_by.get(id(e), 'another mod')}'")
                        continue
                    if bi.from_bytes:
                        its = self.hook.describe(
                            self.hook.identity(self, key, lst, e))
                        self._swaps[id(e)] = e, f"{r.path} ({its})", []
                    self.remove(lst, e)
                    st.removed_by[id(e)] = bi.mod_name
                    at = next((i for i, v in enumerate(view) if v is e),
                              None)
                    if at is not None:
                        self._log_view(view)
                        del view[at]
                        if at < st.missing.get(bi.mod_id, 0):
                            self._moved(st, -1)
            else:
                if self.hook is not None and self.hook.owns(shape):
                    done = [e for e in hits
                            if self.hook.list_set(self, key, lst, e, it.new,
                                                  shape)]
                    if len(done) == len(hits):
                        return
                    if done:
                        raise _Refuse("list_set mixed whole rows and members")
                if not isinstance(it.new, dict):
                    if len(hits) == 1 and lst.plan[1] and \
                            C._plan(lst.plan[1])[0] != C.STRUCT:
                        self.set_node_value(key, hits[0], it.new, None,
                                            shape=shape)
                        return
                    raise _Refuse("list_set takes an object of member values")
                members = it.new
                if self.hook is not None and self.hook.owns(shape):
                    members = self.hook.guard_members(self, key, members)
                for e in hits:
                    for name, mv in members.items():
                        rr = self.resolve_member(key, e, shape, name)
                        self.set_node_value(key, rr.node, mv, rr,
                                            shape=rr.shape)
        elif op == "list_merge" and self._plain(lst) \
                and not N.views_for(self.lazy.layout, self.lazy.cls, shape):
            # a list of plain values has no members to merge: the ones it
            # doesn't hold are added (a number whose parts have names, as
            # an npc's dye colours, has them)
            self._union(key, lst, shape, it.new, view)
        elif op == "list_merge":
            if not it.merge_key:
                raise _Refuse("list_merge needs a 'merge_key'")
            items = it.new if isinstance(it.new, list) else [it.new]
            hooked = self.hook is not None and self.hook.owns(shape)
            mkey = it.merge_key
            if hooked:
                mkey = next(iter(self.hook.translate_where(
                    self, key, {mkey: None})))

            def merge(js: Any) -> None:
                want = _js_get(js, it.merge_key)
                if want is _MISSING:
                    raise _Refuse(f"every list_merge element needs its "
                                  f"{it.merge_key!r}")
                # every element in the list now (another mod's too)
                hit = [e for e in lst.children
                       if self._member_equals(key, e, shape, mkey, want)]
                if len(hit) > 1:
                    raise _Refuse(f"{len(hit)} elements have "
                                  f"{it.merge_key} = {want!r}")
                if hit:
                    members = js
                    if hooked:
                        members = self.hook.merge_members(
                            self, key, hit[0], js, it.merge_key)
                    elif not isinstance(js, dict):
                        raise _Refuse("a list_merge element is an object of "
                                      "member values")
                    for name, mv in members.items():
                        if name == it.merge_key:
                            continue
                        rr = self.resolve_member(key, hit[0], shape, name)
                        self.set_node_value(key, rr.node, mv, rr,
                                            shape=rr.shape)
                else:
                    self._append(key, lst, shape, js, view)
            self._each(lst, items, view, merge)
        else:
            raise _Refuse(f"op {it.op!r} isn't a list op")

    def _moved(self, st: _ListState, by: int) -> None:
        """The mod put an element into its view before the one only the
        DLC's copy gets, or took one out there."""
        me = self._bi.mod_id
        if me in st.missing:
            self._undo.append(("miss", st, dict(st.missing)))
            st.missing[me] += by

    def _each(self, lst: C.Node, items: list, view: list[C.Node],
              put: Callable[[Any], None]) -> None:
        """``put`` each of the elements ``items`` a mod gives ``lst``. The
        ones that belong in the DLC's copy only (an item only the DLC has)
        go there alone, or nowhere when the copy can't get the record: the
        base list gets the others (``_Split``), so a player without the DLC
        has them."""
        if not self._late:
            late: dict[int, _Route | _NoCopy] = {}
            for i, js in enumerate(items):
                try:
                    put(js)
                except (_Route, _NoCopy) as exc:
                    late[i] = exc
            if len(late) == len(items) and late:
                exc = next(iter(late.values()))
                if isinstance(exc, _Route):
                    exc.miss = lst, len(view)
                raise exc
            if late:
                raise _Split(late)
            return
        for i, js in enumerate(items):
            if i not in self._late:
                put(js)
            elif i == min(self._late):
                self._miss(lst, len(view))
        # (what was put may have been logged as something else)
        it = self._log_intent or self._bi.intent
        self._log_intent = dataclasses.replace(it, new=[
            js for i, js in enumerate(it.new) if i not in self._late])

    @staticmethod
    def _plain(lst: C.Node) -> bool:
        return C._plan(lst.plan[1])[0] in (C.INT, C.FLOAT, C.CSTRING)

    def _union(self, key: int, lst: C.Node, shape: str, new: Any,
               view: list[C.Node]) -> None:
        """Add the elements of ``new`` the list doesn't hold."""
        # (whole numbers by their value: mods add hundreds to lists of
        # thousands)
        pl = C._plan(lst.plan[1])
        ints = pl[0] == C.INT
        held = {e.value for e in lst.children} if ints else set()
        # what reads the same in either sign; -1 or 5.0 is held against
        # the elements as it is written
        top = 1 << (8 * pl[2] - 1 if pl[3] else 8 * pl[2]) if ints else 0

        def put(js: Any) -> None:
            if not (ints and _is_int(js) and 0 <= js < top):
                n = len(view)
                self._append(key, lst, shape, js, view, union=True)
                if ints:
                    held.update(e.value for e in view[n:])
            elif js not in held:
                self._log_view(view)
                view.append(self.new_element(key, lst, shape, js))
                held.add(view[-1].value)
        self._each(lst, new if isinstance(new, list) else [new], view, put)

    def _append(self, key: int, lst: C.Node, shape: str, js: Any,
                view: list[C.Node], *, union: bool = False) -> None:
        if js is None:
            raise _Refuse("the element to add is missing ('new' or 'value')")
        if self.hook is not None and self.hook.owns(shape):
            hid = self.hook.identity_js(self, key, js)
            if hid is not None and any(
                    self.hook.identity(self, key, lst, e) == hid
                    for e in lst.children):
                self.notes.append(
                    f"'{self._bi.mod_name}': "
                    f"{self.lazy.entry_name(key) or key} already has "
                    f"{self.hook.describe(hid)}, so it wasn't added twice")
                return
        elem = self.new_element(key, lst, shape, js)
        if not (self.hook and self.hook.owns(shape)):
            ident = elem.encode()
            st = self._state(lst)
            mine = self._bi.mod_id if self._bi else -1
            other = next((st.added_by[id(e)][0] for e in lst.children
                          if e is not elem and id(e) in st.added_by
                          and st.added_by[id(e)][0] != mine
                          and e.encode() == ident
                          and self._instead_of(e) is None), None)
            if union and any(e is not elem and e.encode() == ident
                             for e in lst.children):
                self.remove(lst, elem)
                return
            put = next((e for e in lst.children if e is not elem
                        and id(e) in self._bytes_put and e.encode() == ident
                        and st.added_by[id(e)][0] == mine), None)
            if put is not None:
                # the mod's own bytes of the record added it already
                del self._bytes_put[id(put)]
                self.remove(lst, elem)
                return
            if other is not None:
                # Two mods add the same element (two versions of one mod,
                # or two mods with the same reward): it goes in once, as
                # a store row two mods add does.
                self.remove(lst, elem)
                self.notes.append(
                    f"'{self._bi.mod_name}': "
                    f"{self.lazy.entry_name(key) or key}.{shape.split('.', 1)[-1]}"
                    f" already has this element, added by "
                    f"'{self._mod_names.get(other, other)}', so it wasn't "
                    f"added twice")
                return
        self._log_view(view)
        view.append(elem)

    def _member_equals(self, key: int, elem: C.Node, shape: str, name: str,
                       want: Any) -> bool:
        from cdumm.engine.format3_apply import _match_value_equals
        try:
            rr = self.resolve_member(key, elem, shape, name, create=False)
        except _Refuse:
            return False
        if rr.parts:
            return False            # a part of a condition isn't a value
        n = rr.node
        nt = rr.view.ntype if rr.view is not None else rr.ntype
        if rr.view is not None:
            raw = struct.pack(n.plan[1], n.value) if n.kind == C.INT \
                else n.value
            got = struct.unpack_from(_INT_FMT[rr.view.ntype], raw,
                                     rr.view.offset)[0]
        elif n.kind == C.INT:
            got = _as_type(n.value, rr.ntype, n.plan[2])
        elif n.children is None:
            got = n.value
            if isinstance(got, bytes) and n.kind == C.CSTRING:
                got = got.decode("utf-8", "replace")
        elif n.kind == C.STRUCT and n.names == ("v",):
            got = C.to_py(n)
        else:
            got = C.to_py(n)
        if isinstance(got, float):
            want = _as_stored(want, nt)
        return _match_value_equals(got, want)

    def _select(self, key: int, lst: C.Node, shape: str, it: Format3Intent,
                view: list[C.Node]) -> list[C.Node]:
        where = dict(it.where or {})
        every = bool(where.pop("all", False))
        widx = where.pop("index", None)
        idx = it.index if it.index is not None else widx
        if idx is not None:
            if not _is_int(idx):
                raise _Refuse("'index' must be a whole number")
            if self._replay_ids is not None:
                if not self._replay_ids:
                    raise _Refuse("no element was recorded for this index")
                cands = [self._find_identity(key, lst,
                                             self._replay_ids.pop(0))]
            else:
                n = len(view)
                j = idx + n if idx < 0 else idx
                st = self._state(lst)
                self._known_place(st, idx)
                if not 0 <= j < n:
                    raise _Refuse(f"the list has {n} element(s) for this "
                                  f"mod; there is no element {idx}")
                if _pos_of(lst, view[j]) is None:
                    who = st.removed_by.get(id(view[j]), "another mod")
                    raise _Refuse(f"element {idx} was removed by '{who}'")
                cands = [view[j]]
                self._ids.append(self._identity(key, lst, view[j], st))
        elif where:
            # a value match: every element in the list now, another mod's
            # too (an index is this mod's own view)
            cands = list(lst.children)
        else:
            cands = list(view)
        if where:
            if self.hook is not None and self.hook.owns(shape):
                where = self.hook.translate_where(self, key, where)
            if not where and idx is None:
                raise _Refuse("'where' names nothing to match")
            cands = [e for e in cands
                     if all(self._member_equals(key, e, shape, k, v)
                            for k, v in where.items())]
        elif idx is None:
            raise _Refuse(f"{it.op} needs 'where' or 'index'")
        if not cands:
            raise _Refuse(f"no element of {it.field} matches "
                          f"{it.where or {'index': idx}}")
        if len(cands) > 1 and not every:
            raise _Refuse(f"{len(cands)} elements of {it.field} match "
                          f"{it.where}; add \"all\": true to change every "
                          f"one, or narrow 'where'")
        return cands

    # -- record ops -----------------------------------------------------

    def _record_op(self, bi: BatchIntent, it: Format3Intent) -> int | None:
        T = self.T
        self._log_records()
        if it.op == "delete_record":
            key = self.record_key(it)
            if self.lazy.dlc:
                raise _Refuse("records can't be deleted from a DLC copy")
            if key in self.dlc_keys():
                raise _Refuse(
                    f"a DLC copy of {self.lazy.stem} holds record {key} too, "
                    f"and records can't be deleted from a DLC copy, so the "
                    f"game would keep it")
            if key in self.touched:
                raise _Refuse(f"record {key} is edited by another intent "
                              f"in this Apply")
            try:
                T.delete_record(key)
            except C.CodecError as exc:
                raise _Refuse(str(exc)) from None
            self.deleted[key] = bi.mod_name
            self.record_ops = True
            return key
        if it.clone is None:
            raise _Refuse(
                "new_record needs a 'source_key' (or 'template_key') to copy: "
                "a record built from a bare field list has no template")
        if "template" in it.clone:
            return self._record_from_fields(bi, it)
        src = it.clone.get("source_key")
        new_key = it.clone.get("new_key")
        name = it.clone.get("new_name")
        if src in self.deleted:
            raise _Refuse(f"no record has the source key {src}")
        far = None
        if not T.has(src):
            far = it.clone.get(DLC_RECORD_KEY) or self.dlc_record(src)
            if isinstance(far, str):
                raise _Refuse(far)
        self._check_free(new_key)
        try:
            if far is None:
                T.clone_record(src, new_key, name)
            else:
                # Beside the mod's other new records, in the table every
                # list, drop, recipe and shop row of the base tables can
                # name. What the copy itself names of the DLC is there once
                # the game has put the DLC's records in.
                if name is None and T.names_unique:
                    raise _Refuse(f"every record of {self.lazy.stem} has a "
                                  f"name of its own; give the copy of "
                                  f"record {src} a new one")
                T.add_record(
                    new_key, bytes.fromhex(far["name"]) if name is None
                    else name, bytes.fromhex(far["record"]))
        except C.CodecError as exc:
            raise _Refuse(str(exc)) from None
        if far is not None:
            self._log_clone(**{DLC_RECORD_KEY: far})
            self._sums.append((bi.mod_name, "from_dlc", new_key,
                               far["dlc"], 1))
        self.added[new_key] = bi.mod_name
        self.record_ops = True
        self._words_of_copy(src, new_key)
        patches = [dict(p, field=self._grammar_path(bi.mod_id, p["field"]))
                   for p in it.clone.get("patches") or []]
        if any(p["field"] != q["field"] for p, q in
               zip(patches, it.clone.get("patches") or [])):
            # the op log records the rewritten names, as for a set
            self._log_clone(patches=patches)
        made = self._item_drops(new_key, patches,
                                it.clone.get(ITEM_DROPS_KEY))
        if made:
            self._log_clone(**{ITEM_DROPS_KEY: made})
        left = self._without_look(new_key, patches)
        if len(left) != len(patches):
            patches = left
            self._log_clone(patches=patches)
        for p in patches:
            span = B.span_of(self.lazy.cls, self.lazy.field_names(),
                             p["field"], p["new"])
            if span is not None:
                for e in B.edits(span[0], *_blob_nodes(
                        self, new_key, p["field"], p["new"], span,
                        src if far is None else None),
                        _elem_keys(self)):
                    self._put_edit(new_key, e)
                continue
            sub = dataclasses.replace(it, op="set", key=new_key,
                                      entry="", field=p["field"],
                                      new=p["new"], clone=None)
            r = self.resolve(new_key, sub.field, create=p["new"] is not None)
            self.set_node_value(new_key, r.node, p["new"], r, shape=r.shape)
            self._sync_drop_key(new_key, r.node)
        if self.lazy.stem == RF.MESH_NAMED \
                and any(_is_mesh(p["field"]) for p in patches):
            why = RF.rules_for(self.lazy).broken(
                new_key, T.record(new_key).name, T.tree(new_key),
                (bi.mod_id, bi.seq) in self.own_name)
            if why:
                raise _Refuse(why)
        if (bi.mod_id, bi.seq) in self.own_name:
            self._log_clone(**{OWN_NAME_KEY: True})
        self._sum_by_mesh(bi, new_key)
        if self.hook is not None:
            self.hook.check_clone(self, new_key)
        self._check_refs()
        return new_key

    def _sum_by_mesh(self, bi: BatchIntent, key: int) -> None:
        for kind, name in self.by_mesh.get((bi.mod_id, bi.seq), ()):
            self._sums.append((bi.mod_name, kind, key, name, 1))

    def _log_clone(self, **parts: Any) -> None:
        """Log ``parts`` in the current intent's clone block, over what the
        mod gave (or an earlier call logged)."""
        it = self._log_intent or self._bi.intent
        self._log_intent = dataclasses.replace(
            it, clone=dict(it.clone, **parts))

    def _item_drops(self, key: int, patches: list[dict],
                    logged: list[int] | None = None) -> list[int]:
        """A new drop set whose mod gives an item to a drop copied from
        one that gives a knowledge (case 4): both copies of the drop's key
        are set to one number, which is an item and no knowledge. Such a
        drop gives nothing, and what the mod means is plain, so it is made
        a drop of an item (case 0, whose members are the same), with a
        note.

        Returns the places in ``_list`` of the drops it made so. They go
        into the op log (``ITEM_DROPS_KEY``): a build again from the log
        knows neither the items nor the knowledges, and gets them back as
        ``logged``."""
        spec = N.new_element_spec(self.lazy.layout, self.lazy.cls,
                                  "DropSetInfo._list[]")
        if spec is None:
            return []

        def to_item(elem: C.Node) -> None:
            for c in spec["tag"].split("."):
                elem = elem.child(c)
            self.set_leaf(elem, 0)
        lst = self.T.tree(key).children[
            self.lazy.field_names().index("_list")]
        if logged is not None:
            for i in logged:
                if not 0 <= i < len(lst.children) \
                        or N._peek(lst.children[i], spec["tag"]) != 4:
                    raise _Refuse(f"list[{i}] isn't a drop that gives a "
                                  f"knowledge")
                to_item(lst.children[i])
            return list(logged)
        items = self.item_keys() if self.live_in else None
        if items is None:
            return []
        made: list[int] = []
        given: dict[int, dict[str, Any]] = {}
        for p in patches:
            m = _DROP_KEY.fullmatch(p["field"])
            if m:
                given.setdefault(int(m[1]), {})[m[2]] = p["new"]
            elif p["field"] in ("list", "_list"):
                return []
        failed = self.failed.get("iteminfo", {})
        for i, two in given.items():
            k = two.get("raw_at_120")
            if len(two) < 2 or k != two["variant.lookup"] \
                    or not _is_int(k) or i >= len(lst.children) \
                    or N._peek(lst.children[i], spec["tag"]) != 4 \
                    or not (k in items or k in failed
                            or self.live_in("iteminfo", k)) \
                    or self.live_in("knowledgeinfo", k):
                continue
            to_item(lst.children[i])
            made.append(i)
            if self._bi is not None:
                self._sums.append((self._bi.mod_name, "item drop", key,
                                   f"item {k}", 1))
        return made

    def _without_look(self, key: int, patches: list[dict]) -> list[dict]:
        """``patches`` of the new item ``key`` without the ones that give
        it a special look (``item_effect_info``) whose add was refused:
        the item works without it, so it is added all the same, with a
        note."""
        gone = self.failed.get("effectinfo") \
            if self.lazy.stem == "iteminfo" else None
        if not gone:
            return patches
        keep = [p for p in patches if not (
            p["field"] in ("item_effect_info", "_itemEffectInfo")
            and _is_int(p["new"]) and p["new"] in gone)]
        if len(keep) < len(patches) and self._bi is not None:
            fx = next(p["new"] for p in patches if p not in keep)
            self._sums.append((self._bi.mod_name, "look", key,
                               gone[fx].why, 1))
        return keep

    def _check_effect_names(self, it: Format3Intent) -> None:
        """Refuse a change of an effect's six names (``lookups_c``) to a
        number that is none of the game's texts. All six are a stringinfo
        key or the empty name on every effect of the game."""
        if self.lazy.stem != "effectinfo" or self.live_in is None:
            return
        given = it.clone.get("patches") or [] if it.clone else [
            {"field": it.field, "new": it.new}]
        bad = []
        for p in given:
            v = p.get("new")
            if not isinstance(p.get("field"), str) or not _is_int(v) \
                    or not _EFFECT_NAME.search(p["field"]) \
                    or v == _NO_NAME or self.live_in("stringinfo", v):
                continue
            fa = self.failed.get("stringinfo", {}).get(v)
            if fa is not None:
                # (not asked for as a new one: it is refused already)
                bi = self._bi
                self.ref_hits[(bi.mod_id, bi.seq)] = ("stringinfo", v)
                raise _Refuse(ref_why("stringinfo", v, fa, bi.mod_id))
            if not self.new_in("stringinfo", v):
                bad.append(v)
        if bad:
            raise _Refuse(
                f"the mod gives this effect name(s) that aren't a text of "
                f"{self.game} ({', '.join(map(str, bad[:4]))}), so the game "
                f"couldn't find the effect. Every effect of the game names "
                f"texts there: the mod read or wrote those numbers at the "
                f"wrong place, and needs an update by its author")

    def _check_free(self, key: int) -> None:
        """Refuse ``key`` for a new record when the table, or a DLC copy
        of it, holds a record of that key."""
        if self.T.has(key):
            who = self.added.get(key)
            raise _Refuse(f"key {key} is already in the table"
                          + (f" (added by '{who}')" if who else ""))
        if self.lazy.dlc:
            raise _Refuse("records can't be added to a DLC copy")
        if not self.replay and key in self.dlc_keys():
            raise _Refuse(f"key {key} is already in a DLC copy of "
                          f"{self.lazy.stem}, whose record would take the "
                          f"new one's place when the game loads the DLC")

    def _record_from_fields(self, bi: BatchIntent, it: Format3Intent) -> int:
        """A ``new_record`` that copies no record: ``template`` gives every
        field of it. The record has to follow what every record of the
        game's own table shows of its key and name (``RF.rules_for``),
        give every part of every field by a proven name (a field left out
        is taken only where all of the game's records hold one value), and
        read back from its built bytes as exactly what was given."""
        T = self.T
        stem = self.lazy.stem
        rules = RF.rules_for(self.lazy)
        if rules.refusal:
            raise _Refuse(
                f"new_record needs a 'source_key' (or 'template_key') to "
                f"copy: CDUMM can't build a {stem} record from its fields "
                f"alone, because {rules.refusal}")
        new_key = it.clone["new_key"]
        given = dict(it.clone["template"])
        kv = given.pop("key", new_key)
        if not _is_int(kv) or kv != new_key:
            raise _Refuse(f"the record's 'key' isn't its new_key {new_key}")
        name = given.pop("string_key", None)
        if name is not None and not isinstance(name, str):
            raise _Refuse(f"the record's name (string_key) is a text, not "
                          f"{name!r}")
        new_name = it.clone.get("new_name")
        if name is not None and new_name not in (None, name):
            raise _Refuse(f"the mod gives the record two names, {name!r} and "
                          f"{new_name!r}")
        name = new_name if name is None else name
        if it.clone.get("patches"):
            raise _Refuse("a record built from its fields takes no patches; "
                          "give the values in 'template'")
        ones = (1 << (8 * T.frame.key_size)) - 1
        if new_key in (0, ones):
            raise _Refuse(f"key {new_key} is how the game's records say "
                          f"\"none\", so no new record takes it")
        self._check_free(new_key)
        odd = RF.not_finite(given)
        if odd:
            raise _Refuse(f"{odd} isn't a finite number, so no new record "
                          f"holds it")
        given = self._template_names(bi, given, name)
        derived = None if name else rules.name_from(self._by_field(given))
        if derived:
            # every record of the game's table is called what a field of
            # its own says (partprefabdyeslotinfo's by its mesh file)
            name = derived
            self._sums.append((bi.mod_name, "named", new_key, derived, 1))
        self._sum_by_mesh(bi, new_key)
        after = None
        if rules.ordered:
            # the game's records lie in key order: so does the new one
            below = [r.key for r in T.records if r.key < new_key]
            if len(below) == len(T.records):
                after = None
            elif below:
                after = max(below)
            else:
                raise _Refuse(
                    f"the records of {stem} lie in the order of their keys, "
                    f"and key {new_key} is below the first one's "
                    f"({T.records[0].key})")
        # (without its name the record is still laid out, to say in one go
        # what else is missing; ``_fill_record`` then refuses it)
        unnamed = T.names_unique and not name
        try:
            T.add_record(new_key, f"\0{new_key}" if unnamed else name or "",
                         None, after=after)
        except C.CodecError as exc:
            raise _Refuse(str(exc)) from None
        self.added[new_key] = bi.mod_name
        self.record_ops = True
        self._strict = True
        try:
            copied = self._fill_record(new_key, given, unnamed)
            self._read_back(new_key, given, copied)
            why = rules.broken(new_key, (name or "").encode("utf-8"),
                               T.tree(new_key),
                               (bi.mod_id, bi.seq) in self.own_name)
            if why:
                raise _Refuse(why)
            self._table_checks(new_key)
            self._check_refs()
        finally:
            self._strict = False
        if derived or given != {k: v for k, v in it.clone["template"].items()
                                if k not in ("key", "string_key")}:
            # the op log holds the record as built. (A constant with no
            # JSON form is left out there too: a build again reads it from
            # the same game table.)
            self._log_intent = dataclasses.replace(it, clone=dict(
                it.clone, template={"key": new_key, "string_key": name or "",
                                    **given}))
        if (bi.mod_id, bi.seq) in self.own_name:
            self._log_clone(**{OWN_NAME_KEY: True})
        return new_key

    def _by_field(self, given: dict) -> dict:
        """The values of ``given`` whose name is a whole field's, by the
        layout's name of it."""
        fields = self.lazy.field_names()
        out: dict = {}
        for fld, v in given.items():
            try:
                i = N.resolve_top(self.lazy.cls, fields, fld,
                                  self.lazy.layout, self.game,
                                  self.lazy.stem)
            except N.NameRefused:
                continue            # refused by name when it is written
            out[fields[i]] = v
        return out

    def _template_names(self, bi: BatchIntent, given: dict, name: str | None
                        ) -> dict:
        """``given`` with each name as this table's paths spell it."""
        fields = self.lazy.field_names()
        out: dict = {}
        for fld, v in given.items():
            path = self._grammar_path(bi.mod_id, str(fld))
            if path == "name" and "_name#2" in fields and name is not None:
                # The record's own name is given as string_key, so this
                # one is the payload field the game also calls _name.
                path = "_name#2"
            if path in out:
                raise _Refuse(f"the record gives {path} twice")
            out[path] = v
        return out

    def _fill_record(self, key: int, given: dict, unnamed: bool = False
                     ) -> dict[int, C.Node]:
        """Write every field of new record ``key`` from ``given``, to which
        a field the mod leaves out is added where it can be. Returns the
        fields left out whose one value has no JSON form that says what it
        is (a number of unknown type, ...): copied from the game's records
        byte for byte, by index. Refused with everything that is missing,
        the name included (``unnamed``)."""
        names = self.lazy.field_names()
        places: dict[str, str] = {}
        bad: list[str] = []
        plan: list[tuple[N.Resolved, Any]] = []
        for fld, v in given.items():
            try:
                r = self.resolve(key, fld, create=v is not None)
            except _Refuse as exc:
                bad.append(str(exc))
                continue
            top = r.top_name
            if r.view is not None and not r.group \
                    or r.path.removesuffix(".value") != top:
                bad.append(f"{fld!r} is a part of a field; a record built "
                           f"from its fields gives each whole")
                continue
            if top in places:
                raise _Refuse(f"the record gives {top} twice, as "
                              f"{places[top]!r} and {fld!r}")
            places[top] = fld
            plan.append((r, v))
        why = []
        if bad:
            more = f" (and {len(bad) - 3} more)" if len(bad) > 3 else ""
            why.append("; ".join(bad[:3]) + more)
        if unnamed:
            why.append(f"every record of {self.lazy.stem} has a name of its "
                       f"own, and this one has none: give it in "
                       f"'string_key'")
        left = [i for i, n in enumerate(names) if n not in places
                and C._plan(self.T.fields[i][1])[:2] != (C.BYTES, 0)]
        const = RF.constant_fields(self.lazy, left) if left else {}
        miss = [names[i] for i in left if i not in const]
        if miss and (unnamed or not bad):
            why.append(f"a record that copies none has to give every field; "
                       f"missing: {', '.join(miss)}")
        if why:
            raise _Refuse("; ".join(why))
        copied: dict[int, C.Node] = {}
        if left:
            tree = self.T.tree(key)
            for i in left:
                try:
                    v = RF.as_json(const[i], lambda n: (
                        "blind" if n.value in (-1, _ones(n)) else "unsure"))
                except RF.NotJson:
                    tree.children[i] = const[i]
                    const[i].parent = tree
                    tree._touch()
                    copied[i] = const[i]
                    continue
                # (two fields whose names the layout cut down to one are
                # told apart by position)
                fld = f"#{i}" if F._truncated_twins(
                    self.lazy.cls, names[i]) else names[i]
                given[fld] = v
                plan.append((N.Resolved(
                    tree.children[i], names[i], i, names[i],
                    f"{self.lazy.cls}.{names[i]}"), v))
            self._sums.append((self._bi.mod_name, "constant", key,
                               ", ".join(names[i] for i in left), len(left)))
        # numbers first: what a list may hold can depend on one of them
        plan.sort(key=lambda x: x[0].node.children is not None)
        for r, v in plan:
            try:
                self.set_node_value(key, r.node, v, r, shape=r.shape)
            except (OverflowError, struct.error):
                raise _Refuse(f"{places.get(r.top_name, r.top_name)}: a "
                              f"number in it doesn't fit its field"
                              ) from None
        return copied

    def _table_checks(self, key: int) -> None:
        """What the table itself holds true of its records, which nothing
        later in the build may put right in a record given whole."""
        tree = self.T.tree(key)
        lay, cls = self.lazy.layout, self.lazy.cls
        spec = N.new_record_spec(lay, cls) or {}
        for fld, ok in spec.get("only", {}).items():
            v = int(tree.child(fld).value)
            if v not in ok:
                raise _Refuse(f"{fld} can only be {ok[0]} in a new "
                              f"record, as in all of the game's, not {v}")
        if spec.get("letters"):
            self._note_letters(key, tree, *spec["letters"])
        for total, (lname, mpath) in N.totals_spec(lay, cls).items():
            got = [N._peek(e, mpath) for e in tree.child(lname).children]
            if not all(_is_int(x) for x in got):
                continue
            v = int(tree.child(total).value)
            if v != sum(got):
                raise _Refuse(
                    f"{total} is {v}, and it is the sum of the rates of the "
                    f"record's drops ({sum(got)}) on every record of "
                    f"{self.game}")
        if self.hook is not None:
            self.hook.check_new(self, key)

    def _read_back(self, key: int, given: dict, copied: dict[int, C.Node]
                   ) -> None:
        """Decode the built record from its own bytes and compare it with
        ``given``, name by name, and with the fields ``copied`` from the
        game's records; refuse one that differs or holds a part neither
        gave."""
        T = self.T
        raw = T.tree(key).encode(fresh=True)
        try:
            again = C._decode_exact(C.RECORD_DESC, T._plan, raw, 0, len(raw))
        except C.CodecError as exc:
            raise _Refuse(f"the new record doesn't read back: {exc}"
                          ) from None
        if again.encode(fresh=True) != raw:
            raise _Refuse("the new record doesn't read back as it was "
                          "written")
        rb = RF.Readback(self, key, again)
        try:
            for i, node in copied.items():
                rb.copied(i, node)
            for fld, v in given.items():
                rb.field(fld, v)
        except (RF.Mismatch, C.CodecError, struct.error,
                OverflowError) as exc:
            raise _Refuse(f"the record wouldn't hold what the mod gives: "
                          f"{exc}") from None
        miss = rb.missing()
        if miss:
            more = f" and {len(miss) - 6} more" if len(miss) > 6 else ""
            raise _Refuse(f"a record that copies none has to give every "
                          f"part of every field; missing: "
                          f"{', '.join(miss[:6])}{more}")

    def _note_letters(self, key: int, tree: C.Node, fld: str,
                      letters: list[str]) -> None:
        """Say that lettered names were placed in the letters' order,
        which the game's data doesn't show (``summaries``)."""
        if tree.child(fld).children:
            self._sums.append((self._bi.mod_name, "letters", key,
                               ", ".join(letters), 1))


_MISSING = object()


def _js_get(js: Any, dotted: str) -> Any:
    """``js["a"]["b"]`` for ``"a.b"`` (or ``js["a.b"]``), else
    ``_MISSING``."""
    if isinstance(js, dict) and dotted in js:
        return js[dotted]
    cur = js
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return _MISSING
        cur = cur[part]
    return cur


# ── intents as JSON (for the op log) ────────────────────────────────────


_INTENT_FIELDS = ("entry", "key", "field", "op", "new", "old", "match",
                  "clone", "factor", "where", "merge_key", "index",
                  "guard_max")


def intent_to_json(it: Format3Intent) -> dict:
    return {k: getattr(it, k, None) for k in _INTENT_FIELDS
            if getattr(it, k, None) is not None}


def intent_from_json(d: dict) -> Format3Intent:
    kw = {k: d.get(k) for k in _INTENT_FIELDS if k in d}
    kw.setdefault("entry", "")
    kw.setdefault("key", 0)
    kw.setdefault("field", "")
    kw.setdefault("op", "set")
    kw.setdefault("new", None)
    names = {f.name for f in dataclasses.fields(Format3Intent)}
    return Format3Intent(**{k: v for k, v in kw.items() if k in names})


# ── match ───────────────────────────────────────────────────────────────


def _expand_star(run: _Run, bi: BatchIntent) -> list[BatchIntent]:
    """A path with ``[*]`` (DMM: every element of the list) as one intent
    per element, keeping the elements ``where`` picks (member: value).

    The elements are the mod's own view of the list, as an index's are:
    the game's and the ones the mod adds, and ``where`` reads them with the
    values the mod sees (``_Run.as_seen``). One another mod removed is
    passed over, and one another mod added stays as that mod gives it,
    with a note; a change that picks nothing else is refused, and one that
    picks nothing at all is said (``_star_notes``)."""
    other: list[int] = []
    gone: list[str] = []
    out = _star(run, bi, other, gone)
    if not out and gone:
        raise _NoneHere(f"every element '{bi.intent.field}' picks was "
                        f"removed by '{gone[0]}'")
    if not out and other:
        raise _NoneHere(f"every element '{bi.intent.field}' picks is one "
                        f"another mod adds, and those stay as that mod gives "
                        f"them")
    key = run.record_key(bi.intent)
    run.stars[(bi.mod_id, bi.seq, key)] = _Star(
        bi.mod_name, bi.intent.field, bi.intent.where,
        run.lazy.entry_name(key) or str(key), len(out), len(other),
        run.lazy.stem)
    return out


def _star(run: _Run, bi: BatchIntent, other: list[int], gone: list[str]
          ) -> list[BatchIntent]:
    """``_expand_star``: each element's index is its place in the mod's
    view. ``other`` gets the record's key per element of another mod's,
    ``gone`` who removed each that isn't in the list now."""
    it = bi.intent
    if it.op not in ("set", "add", "scale"):
        raise _Refuse(f"'[*]' is read on set, add and scale, not {it.op}")
    if it.op in _RECORD_OPS or it.match is not None:
        raise _Refuse("'[*]' needs one record")
    field_path = it.field
    pre, rest = field_path.split("[*]", 1)
    key = run.record_key(it)

    def index(lst: C.Node, i: int) -> tuple[C.Node, int]:
        run._known_place(run._state(lst), i, bi=bi)
        node = run.viewed(lst, i, bi.mod_id)
        return node, _pos_of(lst, node)
    try:
        r = N.resolve(cls=run.lazy.cls, build=run.lazy.layout,
                      game=run.game, stem=run.lazy.stem,
                      field_names=run.lazy.field_names(),
                      tree=run.T.tree(key), path=pre, index_fn=index)
    except N.NameRefused as exc:
        if "holds no value" in str(exc):
            return []          # an absent optional list: no elements
        raise _Refuse(str(exc)) from None
    if r.positional:
        raise _Refuse(_unverified(r, run.game))
    lst = r.node
    if lst.kind == C.OPT:
        if len(lst.children) < 2:
            return []
        lst = lst.children[1]
        if lst.kind not in (C.LIST, C.ARRAY):
            # one optional value where the mod's export has a list of at
            # most one: it is the one element
            where = dict(it.where or {})
            if where and not all(run._member_equals(key, lst, r.shape, k, v)
                                 for k, v in where.items()):
                return []
            return [dataclasses.replace(bi, intent=dataclasses.replace(
                it, field=pre + rest, where=None))]
    if lst.kind not in (C.LIST, C.ARRAY):
        raise _Refuse(f"'{pre}' is a {lst.kind_name}, not a list, so "
                      f"'[*]' picks nothing")
    where = dict(it.where or {})
    shape = r.shape + "[]"

    def picked(el: C.Node) -> bool:
        if where:
            el = run.as_seen(key, el, shape, where, bi.mod_id)
        return all(run._member_equals(key, el, shape, k, v)
                   for k, v in where.items())
    view = lst.children
    if lst.kind == C.LIST:
        st = run._state(lst)
        view = st.view(bi.mod_id)
        mine = {id(e) for e in view}
        other += [key for e in lst.children
                  if id(e) not in mine and picked(e)]
        here = {id(e) for e in lst.children}
        if bi.mod_id in st.missing and key not in run.dlc_keys():
            run.notes.append(
                f"'{bi.mod_name}': {run.lazy.entry_name(key) or key}: its "
                f"change to every element of {pre} leaves the ones it adds "
                f"to the DLC's copy only as it gave them")
    out = []
    for i, el in enumerate(view):
        if not picked(el):
            continue
        if lst.kind == C.LIST and id(el) not in here:
            gone.append(st.removed_by.get(id(el), "another mod"))
            continue
        out.append(dataclasses.replace(
            bi, counted=True, intent=dataclasses.replace(
                it, field=f"{pre}[{i}]{rest}", where=None)))
    if "[*]" in rest:
        return [x for b in out for x in _star(run, b, other, gone)]
    return out


def _blob_nodes(run: _Run, key: int, path: str, new: Any,
                span: tuple[int, int], like: int | None = None
                ) -> tuple[list[C.Node], list[C.Node]]:
    """The fields in ``span`` of the game's record ``key`` (or of
    ``like``, which ``key`` is a copy of), and those a mod gives for it as
    bytes."""
    T = run.T
    rec = T.record(key if like is None else like)
    whole = path == B.WHOLE
    if whole and (rec.span is None or like is not None):
        raise _Refuse("a whole record as bytes is for a record of the game")
    try:
        nodes = B.read(T.fields, span, new, whole=whole, key=key,
                       key_size=T.frame.key_size,
                       name=rec.name.decode("utf-8", "replace"),
                       game=run.game)
    except B.BlobRefused as exc:
        raise _Refuse(str(exc)) from None
    if rec.span is not None:
        return [T.vanilla_field(rec, i) for i in range(*span)], nodes
    # a record a mod added: as it was before the mod's own patches
    t = T.tree(rec.key)
    was = C._decode_exact(t.desc, t.plan, t.buf, t.start, t.end)
    return was.children[slice(*span)], nodes


def _elem_keys(run: _Run) -> Callable[[int, C.Node], B.KeyOf]:
    """What tells the elements of a list apart when a record given as
    bytes is compared with the game's (``record_blob_207.edits``): the
    member a whole-list set goes by where one is listed, else the records
    the element names, by the reference catalog. An element that names
    none gives nothing."""
    cat = run.cat if run.cat is not None else \
        CAT.catalog_for(run._base, run.layouts)
    names = run.lazy.field_names()

    def of(top: int, lst: C.Node) -> B.KeyOf:
        spec = N.list_set_spec(run.lazy.layout, run.lazy.cls,
                               f"{run.lazy.cls}.{names[top]}[]") \
            if lst.parent is None else None
        if spec is not None and "key" in spec:
            path = spec["key"][0]
            return B.Sure(lambda e: (v,) if (v := N._peek(e, path)) else ())
        rel = CAT.ctx_of(lst) or ""
        ctx = names[top] + ("." if rel and rel[0] not in "[<{" else "") \
            + rel + "[]"

        def key(e: C.Node) -> tuple:
            leaves: list = []
            CAT.walk(e, ctx, leaves)
            sure: list = []
            maybe: list = []
            for c, leaf in leaves:
                for suf, v, ones in CAT.views(leaf):
                    refs = cat.get(c + suf, CAT.UNKNOWN)
                    if not refs or v in (0, ones) \
                            or refs[0].startswith(CAT.LOOSE):
                        continue
                    (sure if len(refs) == 1 else maybe).append((c + suf, v))
            return tuple(sure or maybe)
        return key
    return of


def _bytes_span(lazy: LazyTable, it: Format3Intent) -> tuple[int, int] | None:
    """The fields ``it`` gives as a record's bytes, or None."""
    if it.op in _RECORD_OPS or (isinstance(it.new, dict)
                                and EDITS_KEY in it.new):
        return None
    return B.span_of(lazy.cls, lazy.field_names(), it.field, it.new)


def _rules(run: _Run, key: int) -> str | None:
    """Why record ``key`` breaks its table's own rules, if it does."""
    try:
        return run.hook.after(run, key)
    except Exception as exc:  # noqa: BLE001
        return _unexpected(exc)


def _bytes_mods(lazy: LazyTable, bis: Iterable[BatchIntent]) -> set[int]:
    """The mods that give a record of the table as bytes."""
    return {bi.mod_id for bi in bis
            if _in_bytes(bi) or _bytes_span(lazy, bi.intent)}


def _expand_blob(run: _Run, bi: BatchIntent, span: tuple[int, int]
                 ) -> list[BatchIntent]:
    """A record given as bytes as the changes it makes: one intent with
    what differs from the game's own record (``record_blob_207.Edit``), and
    what it does to the rows of a list the table's hook keeps in step
    (storeinfo's stock) as a mod would write it."""
    it = bi.intent
    if it.op != "set":
        raise _Refuse(f"a record's bytes are for a set, not {it.op}")
    run._bi = bi
    key = run.record_key(it)
    old, nodes = _blob_nodes(run, key, it.field, it.new, span)
    every = edits = B.edits(span[0], old, nodes, _elem_keys(run))
    made = _Made((bi.mod_id, bi.seq), dict(enumerate(
        zip(old, nodes, strict=True), span[0])), edits)
    names = run.lazy.field_names()
    changed = list(dict.fromkeys(names[e.top] for e in edits))
    who = f"'{bi.mod_name}': {run.lazy.entry_name(key) or key}"
    out: list[BatchIntent] = []
    if run.hook is not None and edits:
        rows, own = run.hook.from_blob(run, key, dict(
            zip(names[slice(*span)], zip(old, nodes, strict=True),
                strict=True)))
        edits = [e for e in edits if names[e.top] not in own]
        made.edits = edits
        out = [dataclasses.replace(bi, from_bytes=True,
                                   intent=dataclasses.replace(it, **row))
               for row in rows]
    left = edits
    if bi.mod_id in run.bytes_mods:
        run._made.setdefault((key, bi.mod_id), []).append(made)
        left = run._one_change(key, made)
        run._quiet_losses(key, every)
    if left:
        out.insert(0, dataclasses.replace(bi, intent=dataclasses.replace(
            it, new={EDITS_KEY: [e.to_json() for e in left]})))
    if not changed:
        run.notes.append(f"{who}: the record the mod carries is the game's "
                         f"own, so it changes nothing")
    elif not out and not edits:
        run.notes.append(f"{who}: the mod carries the whole record as bytes, "
                         f"and nothing of what differs from the game's "
                         f"({', '.join(changed)}) is written")
    else:
        run.notes.append(f"{who}: the mod carries the whole record as bytes; "
                         f"only what differs from the game's is written: "
                         f"{', '.join(changed)}. The bytes don't show which "
                         f"version of the game they were made for: if it was "
                         f"an older version, this also puts back what the "
                         f"game itself changed there since")
    return out


class _Matches:
    """The ``match`` intents of one table's batch, each picked out once:
    on the base table and on every DLC copy of it, by what that copy
    holds. A record a match picks in both is written in the base table and
    mirrored; one it picks in some only is written there only. A match
    that looks into a list picks each table's own element, and so does a
    change to every element (``[*]``), so it is written to each on its own.

    ``skip`` are the parts (``BatchIntent.part``) a build refused, left
    out of the next one."""

    def __init__(self, stem: str, body: bytes, header: bytes, game: str,
                 copies: Callable[[], list[tuple[str, bytes, bytes]]]
                 | None = None, in_place: bool = False):
        self.in_place = in_place
        self.stem, self.body, self.header = stem, body, header
        self.game = game
        self._give = copies
        self._given: list[tuple[str, bytes, bytes]] | None = None
        self._base: M.Matcher | None = None
        self._dlc: list[tuple[str, M.Matcher]] | None = None
        #: a DLC copy is there and couldn't be read (known after ``dlc``)
        self.unread = False
        self._got: dict[tuple[int, int], list[BatchIntent] | str] = {}
        self.skip: dict[tuple[int, int, int, bool], str] = {}
        self.notes: dict[tuple[int, int], str] = {}
        #: (mod id, seq, record key) -> a ``[*]`` that picks nothing in the
        #: DLC copies, so it isn't logged for them
        self.empty: dict[tuple[int, int, int], _Star] = {}
        self._opened: dict[str, tuple[bytes, bytes, LazyTable]] = {}

    def base(self, lazy: LazyTable) -> M.Matcher:
        if self._base is None:
            self._base = M.Matcher(lazy, self.game)
        return self._base

    def dlc_names(self) -> set[str]:
        return {r.name.decode("utf-8", "replace")
                for _n, m in self.dlc() for r in m.lazy.table.records}

    def dlc_record(self, key: int) -> dict | str:
        """The record ``key`` that only a DLC copy of the table holds, for
        a copy of it in the base table (``DLC_RECORD_KEY``), or why there
        is none."""
        no = f"no record has the source key {key}"
        if F.dlc_only(self.stem):
            return no           # the table itself is the DLC's
        for name, m in self.dlc():
            if m.lazy.table.has(key):
                return {"dlc": name,
                        "name": m.lazy.table.record(key).name.hex(),
                        "record": m.lazy.table.tree(key).encode().hex()}
        if self.unread:
            return (f"no record has the source key {key} in {self.game}'s "
                    f"own table, and CDUMM couldn't read the DLC's. Let "
                    f"Steam verify the game's files, then Apply again")
        if self._dlc:
            return (f"no record has the source key {key}, neither in "
                    f"{self.game}'s own table nor in the installed DLC's")
        return no if self._give is None else (
            f"no record has the source key {key} in {self.game}'s own "
            f"table, and no installed DLC has such a table. If the record "
            f"is a DLC's, this mod needs that DLC")

    def dlc(self) -> list[tuple[str, M.Matcher]]:
        """A matcher per DLC copy. One that can't be read or opened is
        left out: the match is then the base table's, mirrored, and the
        Apply's DLC mirror says what is wrong with the copy."""
        if self._dlc is None:
            self._dlc = []
            try:
                given = self.copies()
            except Exception:
                logger.debug("DLC copies of %s not read", self.stem,
                             exc_info=True)
                given, self.unread = [], True
            for name, db, dh in given:
                lz, _why = self.open(name, db, dh)
                if lz is not None:
                    self._dlc.append((name, M.Matcher(lz, self.game)))
                else:
                    self.unread = True
        return self._dlc

    def copies(self) -> list[tuple[str, bytes, bytes]]:
        """The table's DLC copies, read once."""
        if self._given is None:
            self._given = list(self._give() or []) if self._give else []
        return self._given

    def open(self, name: str, db: bytes, dh: bytes
             ) -> tuple[LazyTable | None, str | None]:
        """``open_lazy_dlc`` on a DLC copy, whose bytes are checked once:
        each call gives a table nothing was changed in."""
        got = self._opened.get(name)
        if got is not None and got[0] is db and got[1] is dh:
            return got[2].again(), None
        from cdumm.engine.table_lazy_206 import open_lazy_dlc
        lz, why = open_lazy_dlc(self.stem, name, db, dh, self.body,
                                self.header)
        if lz is None:
            return None, why
        self._opened[name] = (db, dh, lz)
        return lz.again(), None

    def holding(self, key: int) -> tuple[str, ...]:
        """The DLC copies that hold record ``key``."""
        return tuple(n for n, m in self.dlc() if m.lazy.table.has(key))

    def place(self, table: C.Table, key: int) -> str | None:
        """Why record ``key`` of the base ``table`` can't be added to its
        DLC copy (``table_codec_206.merged_ordinal``), or None."""
        if self.in_place:
            return "an in-place install never writes a DLC copy"
        copies = self.dlc()
        if len(copies) != 1:
            return "there is no DLC copy CDUMM can write" if not copies \
                else "there are several DLC copies"
        if not table.has(key) or table.record(key).span is None:
            return "the record is one a mod adds"
        try:
            C.merged_ordinal(table, copies[0][1].lazy.table, key)
        except C.CodecError as exc:
            return str(exc)
        return None

    def expand(self, lazy: LazyTable, bi: BatchIntent) -> list[BatchIntent]:
        """``bi`` once per record its match picks, or ``_Refuse``."""
        me = (bi.mod_id, bi.seq)
        if me not in self._got:
            try:
                self._got[me] = self._pick(lazy, bi)
            except M.MatchRefused as exc:
                self._got[me] = str(exc)
        got = self._got[me]
        if isinstance(got, str):
            raise _Refuse(got)
        return got

    def ident(self, mod_id: int, seq: int, key: int, routed: bool) -> tuple:
        """What to leave out of the next build for one refused change:
        the record of a match, else the intent."""
        return (mod_id, seq, key, routed) if (mod_id, seq) in self._got \
            else (mod_id, seq)

    def _pick(self, lazy: LazyTable, bi: BatchIntent) -> list[BatchIntent]:
        it = bi.intent
        cond = M.compile_match(it.match)
        into = M.fold_path(it.field or "")
        chain = into if into in M.list_paths(cond) else ""
        # a list's elements are each table's own
        apart = M.is_nested(cond) or "[*]" in (it.field or "")
        here = self.base(lazy).select(cond)
        there = [(n, m, {r.key: r for r in m.select(cond)})
                 for n, m in self.dlc()]
        held = [(n, m.lazy.table) for n, m, _g in there]

        def one(rec: C.Record, copies: tuple[str, ...] | None,
                routed: str = "") -> BatchIntent:
            return dataclasses.replace(
                bi, copies=copies, routed=routed, chain=chain,
                intent=dataclasses.replace(
                    it, match=None, key=rec.key,
                    entry=rec.name.decode("utf-8", "replace")))
        out: list[BatchIntent] = []
        mirrored: set[int] = set()
        for rec in here:
            has = [n for n, t in held if t.has(rec.key)]
            also = [n for n, _m, g in there if rec.key in g]
            if not apart and has == also:
                mirrored.add(rec.key)
                out.append(one(rec, None))
            elif not has:
                out.append(one(rec, None))
            else:
                out.append(one(rec, () if apart else tuple(also)))
                if not apart:
                    mirrored.add(rec.key)
        only: dict[int, C.Record] = {}
        for _n, _m, g in there:
            for k, rec in g.items():
                if k not in mirrored:
                    only.setdefault(k, rec)
        for k, rec in only.items():
            names = tuple(n for n, _m, g in there if k in g)
            out.append(one(rec, names, (
                f"the match picks record {k} in a DLC copy of {self.stem}, "
                f"so it is written there")))
        n = len({b.intent.key for b in out})
        if not n:
            self.notes[(bi.mod_id, bi.seq)] = (
                f"'{bi.mod_name}': the match {M.shorten(it.match)} on "
                f"{self.stem} selected no record of {self.game}, so that "
                f"change does nothing")
        elif n > 2000:
            self.notes[(bi.mod_id, bi.seq)] = (
                f"'{bi.mod_name}': a match on {it.field} selected {n} "
                f"records of {self.stem}")
        return out


def _broken_chains(applied: Iterable[BatchIntent],
                   refused: Iterable[tuple[BatchIntent, str]]
                   ) -> dict[tuple[int, int, int, bool], str]:
    """The applied parts that go with a refused one: a mod's changes to
    one list that each look at the list first (put this before that, move
    the next one up) are one edit, and half of it would lose or repeat an
    element."""
    whole: dict[tuple[int, str], str] = {}
    one: dict[tuple[int, int, bool, str], str] = {}
    for bi, why in refused:
        if bi.intent.match is not None:
            try:
                lists = M.list_paths(M.compile_match(bi.intent.match))
            except M.MatchRefused:
                lists = set()
            into = M.fold_path(bi.intent.field or "")
            if into in lists:
                whole.setdefault((bi.mod_id, into),
                                 why.removeprefix(CHAIN_WHY))
        elif bi.chain:
            one.setdefault((bi.mod_id, bi.intent.key, bool(bi.routed),
                            bi.chain), why.removeprefix(CHAIN_WHY))
    if not whole and not one:
        return {}
    out = {}
    for bi in applied:
        if not bi.chain:
            continue
        why = whole.get((bi.mod_id, bi.chain)) or one.get(
            (bi.mod_id, bi.intent.key, bool(bi.routed), bi.chain))
        if why:
            out[bi.part] = CHAIN_WHY + why
    return out


#: Why a change to a list goes when another of its mod's to it does.
CHAIN_WHY = ("left out with another change of the mod to the same list, so "
             "the list isn't half-changed: ")


# ── verification ────────────────────────────────────────────────────────


def verify_rebuild(pinned: F._Table206, vanilla_body: bytes,
                   vanilla_header: bytes, body: bytes, header: bytes,
                   touched: Iterable[int], *, record_ops: bool,
                   label: str = "", spans: dict | None = None,
                   placed: dict[int, int] | None = None) -> str | None:
    """None when ``body``/``header`` are a sound rebuild of the vanilla
    table, else why not. Checked: the header frames the body (records
    contiguous from 0 to the end); without record ops the same keys,
    names, header order and ordinals as vanilla (``placed``: but for these
    records added to a DLC copy, each with its number), with them every
    ordinal its position; every record whose key isn't in ``touched``
    byte-identical to vanilla; every record tiling under the layout.
    ``spans`` collects each changed record's fields, as
    ``_field_spans`` finds them."""
    from cdumm.engine.table_codec_206 import _header_order
    where = label or pinned.stem
    ks = pinned.frame.key_size
    fr = parse_header_206(header, body, ks)
    if fr is None:
        return f"{where}: the new .pabgh doesn't frame the new .pabgb"
    pos = 0
    for e in fr.entries:
        if e.offset != pos:
            return f"{where}: record {e.key} doesn't start where the one " \
                   f"before it ends"
        pos = e.offset + e.size
    if pos != len(body):
        return f"{where}: the records don't end where the .pabgb does"
    van = pinned.frame
    vby = van.by_key()
    touched = set(touched)
    if not record_ops:
        placed = placed or {}
        if [(e.key, e.name) for e in fr.entries if e.key not in placed] != \
                [(e.key, e.name) for e in van.entries]:
            return f"{where}: the records' keys, names or order changed"
        if [k for k in _header_order(header, fr) if k not in placed] != \
                _header_order(vanilla_header, van):
            return f"{where}: the .pabgh lists the records in another order"
        if placed:
            nums = [struct.unpack_from("<I", body, e.offset + ks)[0]
                    for e in fr.entries]
            if nums != sorted(set(nums)) or placed != {
                    e.key: n for e, n in zip(fr.entries, nums, strict=True)
                    if e.key not in vby}:
                return f"{where}: an added record isn't in its place"
        for e in fr.entries:
            if e.key in placed:
                continue
            ve = vby[e.key]
            if body[e.offset + ks:e.offset + ks + ORDINAL_SIZE] != \
                    vanilla_body[ve.offset + ks:ve.offset + ks + ORDINAL_SIZE]:
                return f"{where}: record {e.key}'s u32 after its key changed"
    elif not ordinals_are_positions(body, fr):
        return f"{where}: an ordinal isn't its record's position"
    for e in fr.entries:
        ve = vby.get(e.key)
        if e.key in touched or ve is None:
            continue
        if body[e.offset + ks + ORDINAL_SIZE:e.offset + e.size] != \
                vanilla_body[ve.offset + ks + ORDINAL_SIZE:ve.offset + ve.size]:
            return f"{where}: record {e.key} changed, and no intent " \
                   f"touched it"
        if ve.name != e.name:
            return f"{where}: record {e.key}'s name changed"
    fields = [(f.name, f.type_descriptor) for f in pinned.schema.fields]
    for e in fr.entries:
        if e.key not in touched and e.key in vby:
            continue
        tick()
        got = _field_spans(fields, body, e.offset + ks + ORDINAL_SIZE,
                           e.offset + e.size)
        if got is None:
            return f"{where}: record {e.key} doesn't tile under the layout"
        if spans is not None:
            spans[e.key] = got
    return None


# ── output ──────────────────────────────────────────────────────────────


def _field_spans(fields: list[tuple[str, str]], buf: bytes, start: int,
                 end: int) -> list[tuple[int, int]] | None:
    from cdumm.semantic import pabgb_types
    out = []
    p = start
    try:
        for _n, d in fields:
            n = pabgb_types.consume_bytes(d, buf, p, end)
            if n is None:
                return None
            out.append((p, n))
            p += n
    except RecursionError:
        return None
    return out if p == end else None


def _moved_none(fields: list[tuple[str, str]], old: bytes, new: bytes,
                spans: list[tuple[int, int]]) -> bool:
    """Whether the record held in ``old`` where ``new`` holds it has its
    fields at the same ``spans``. What a field reads is decided by its own
    bytes, so only the ones that differ are walked."""
    from cdumm.semantic import pabgb_types
    end = spans[-1][0] + spans[-1][1] if spans else 0
    return all(
        old[p:p + n] == new[p:p + n]
        or pabgb_types.consume_bytes(d, old, p, end) == n
        for (_n, d), (p, n) in zip(fields, spans))


def _same_size_changes(run: _Run, vbody: bytes, nb: bytes,
                       spans: dict[int, list[tuple[int, int]]]
                       ) -> list[dict] | None:
    """Same-size replaces per top-level field (the ``format3_206`` shape),
    or None when a field of a touched record changed length. ``spans``
    are the changed records' fields in ``nb``."""
    from cdumm.engine.inplace_install import F3_206_TAG
    T = run.T
    ks = T.frame.key_size
    fields = T.fields
    vby = T.frame.by_key()
    out = []
    for key in sorted(run.touched, key=lambda k: vby[k].offset):
        ve = vby[key]
        vs = spans[key]
        if vs and vs[0][0] != ve.offset + ks + ORDINAL_SIZE:
            return None
        if not _moved_none(fields, vbody, nb, vs):
            return None
        for i, (off, n) in enumerate(vs):
            old, new = vbody[off:off + n], nb[off:off + n]
            forced = (key, i) in run.forced
            if old == new and not forced:
                continue
            scalar = C._plan(fields[i][1])[0] in (C.INT, C.FLOAT, C.BYTES,
                                                  C.CSTRING)
            label = run.labels.get((key, i)) or run.forced.get((key, i)) \
                or f"{key}.{fields[i][0]}"
            runs = [(off, n)]
            if not scalar and not forced:
                runs = []
                j = 0
                while j < n:
                    if old[j] == new[j]:
                        j += 1
                        continue
                    a = j
                    while j < n and old[j] != new[j]:
                        j += 1
                    runs.append((off + a, j - a))
            for a, m in runs:
                out.append({
                    "offset": a,
                    "original": vbody[a:a + m].hex(),
                    "patched": nb[a:a + m].hex(),
                    "record_key": key,
                    "record_rel_offset": a - ve.offset,
                    "label": label,
                    F3_206_TAG: True,
                })
    return out


def _attach(run: _Run, changes: list[dict], stem: str) -> None:
    seen: set[int] = set()
    for c in changes:
        k = c.get("record_key")
        ids = run.sources.get(k, []) if k is not None else \
            sorted({m for v in run.sources.values() for m in v})
        c["_source_mod_ids"] = list(ids)
        if ids:
            c["_source_mod_id"] = ids[0]
        c[TABLE_KEY] = stem
        if k is not None and k not in seen:
            seen.add(k)
            c[OPS_KEY] = run.ops.get(k, [])
        else:
            # The record's log is on its first change; the others carry
            # an empty one, so nothing takes them for changes without a
            # log (the old same-width DLC mirror would).
            c[OPS_KEY] = []


def texts_of(ops: Iterable[dict]) -> list[tuple[int, str, int, int, str]]:
    """The words the op logs ``ops`` add to the string tables: ``(mod id,
    mod name, category, index, text)``, each once."""
    return list(dict.fromkeys(
        (int(op["mod_id"]), str(op.get("mod_name", "")), int(cat), int(idx),
         str(text))
        for op in ops for cat, idx, text in op.get(TEXTS_KEY) or ()))


def _root(n: C.Node) -> C.Node:
    while n.parent is not None:
        n = n.parent
    return n


def _put_texts(ops: dict[int, list[dict]],
               texts: dict[tuple[int, int, int | None], list[list]]) -> None:
    """Log the words an intent gives a record of the base table
    (``_Run.settle_texts``) with its op for that record, for the string
    tables (``paloc_strings_207``)."""
    if not texts:
        return
    left = dict(texts)
    first: dict[tuple[int, int], dict] = {}
    for k, logged in ops.items():
        for op in logged:
            if op.get("dlc"):
                continue
            me = int(op["mod_id"]), int(op["seq"])
            first.setdefault(me, op)
            got = left.pop((*me, k), None)
            if got:
                op[TEXTS_KEY] = got
    for (m, s, _k), got in left.items():
        # (of a record its op isn't logged under)
        if (m, s) in first:
            op = first[(m, s)]
            op[TEXTS_KEY] = [*(op.get(TEXTS_KEY) or ()), *got]


def _carry_routed(run: _Run, res: TableResult, body: bytes,
                  stem: str) -> None:
    """The op log of records without a change of their own (intents routed
    to the DLC copies only, also when what the mod sets in the base record
    is what it holds already) rides on the first change, or, when the base
    table doesn't change, on a change that writes its first byte again
    (so the Apply's gates and the DLC replay still see the log)."""
    from cdumm.engine.inplace_install import F3_206_TAG
    has = {c.get("record_key") for c in res.changes}
    extra = [op for k in sorted(run.ops)
             if k not in run.touched or k not in has and any(
                 op.get("dlc") for op in run.ops[k])
             for op in run.ops[k]]
    if not extra:
        return
    if res.changes:
        res.changes[0][OPS_KEY] = list(res.changes[0].get(OPS_KEY) or []) \
            + extra
        return
    mods = sorted({int(op["mod_id"]) for op in extra})
    res.changes = [{
        "offset": 0, "original": body[:1].hex(), "patched": body[:1].hex(),
        "record_key": None,
        "label": f"{stem}: unchanged; its changes are for its DLC copies "
                 f"only",
        F3_206_TAG: True, TABLE_KEY: stem, OPS_KEY: extra,
        "_source_mod_ids": mods, "_source_mod_id": mods[0]}]
    res.shape = "same_size"
    res.new_body, res.new_header = body, run.lazy.table.header


def _lost_adds(order: list[BatchIntent],
               failed: dict[tuple[int, int], str] | None = None
               ) -> tuple[dict[tuple[int, int], str],
                          dict[int, BatchIntent]]:
    """(mod id, key) -> the mod whose record wins, for every record key
    that more than one mod adds (clone_record / new_record): the batch
    runs in priority order, the highest last, so the last mod to add a
    key wins it, as a later mod's value wins a field. An add in
    ``failed`` ((mod id, seq) -> why: it was refused when it won) wins
    nothing, so the next mod's add is used. Also returns key -> the
    winning add, for each key more than one mod adds."""
    adds: dict[int, list[BatchIntent]] = {}
    for bi in order:
        it = bi.intent
        if (bi.mod_id, bi.seq) in (failed or {}):
            continue
        if it.op in ("clone_record", "new_record") and it.clone:
            k = it.clone.get("new_key")
            if _is_int(k):
                adds.setdefault(k, []).append(bi)
    lost: dict[tuple[int, int], str] = {}
    wins: dict[int, BatchIntent] = {}
    for k, bis in adds.items():
        win = bis[-1]
        for bi in bis:
            if bi.mod_id != win.mod_id:
                lost[(bi.mod_id, k)] = win.mod_name
                wins[k] = win
    return lost, wins


def _lost_why(bi: BatchIntent, lost: dict[tuple[int, int], str]
              ) -> str | None:
    it = bi.intent
    k = it.clone.get("new_key") if it.op in ("clone_record", "new_record") \
        and it.clone else it.key
    if not lost or not _is_int(k) or (bi.mod_id, k) not in lost:
        return None
    return (f"'{lost[(bi.mod_id, k)]}' adds record {k} too and has the "
            f"higher priority, so its record {k} is used and this mod's "
            f"changes to record {k} were left out")


def _is_mesh(fld: Any) -> bool:
    return isinstance(fld, str) \
        and fld.replace("_", "").lower() == "meshfilename"


def _mesh_record(bi: BatchIntent) -> tuple[int, Any, Any] | None:
    """The key, the name and the mesh file the new record of ``bi`` is
    given, or None when it adds none."""
    it = bi.intent
    cl = it.clone
    if it.op not in ("clone_record", "new_record") or not cl \
            or not _is_int(cl.get("new_key")):
        return None
    tpl, name = cl.get("template"), cl.get("new_name")
    if isinstance(tpl, dict):
        given = list(tpl.items())
        if name is None:
            name = tpl.get("string_key")
    else:
        given = [(p.get("field"), p.get("new"))
                 for p in cl.get("patches") or [] if isinstance(p, dict)]
    mesh = [v for f, v in given if _is_mesh(f)]
    return cl["new_key"], name, mesh[-1] if mesh else None


def _by_mesh(batch: list[BatchIntent], table: C.Table
             ) -> tuple[list[BatchIntent],
                        dict[tuple[int, int], list[tuple[str, str]]],
                        set[tuple[int, int]]]:
    """``batch`` of ``RF.MESH_NAMED`` with each new record under the key
    and the name its mesh file gives it (``RF.by_mesh``), and what was put
    right per intent: (note kind, record name). A mod's other changes to a
    record whose key was put right follow it. A record under the right key
    keeps its own name where another record has its mesh file's (one file
    name in two folders), as no two records share a name; the third value
    is the (mod id, seq) of those."""
    #: name -> the keys of the records that have or ask for it
    named: dict[str, set[int]] = {}
    for r in table.records:
        named.setdefault(r.name.decode("utf-8", "replace"), set()).add(r.key)
    for bi in batch:
        got = _mesh_record(bi)
        if got is not None and got[1] and isinstance(got[1], str):
            key, _stem = RF.by_mesh(*got)
            named.setdefault(got[1], set()).add(key)
    out: list[BatchIntent] = []
    said: dict[tuple[int, int], list[tuple[str, str]]] = {}
    kept: set[tuple[int, int]] = set()
    moved: dict[tuple[int, int], int] = {}
    for bi in batch:
        it = bi.intent
        got = _mesh_record(bi)
        if got is not None:
            cl, (old, name, mesh) = it.clone, got
            tpl = cl.get("template")
            whole = isinstance(tpl, dict)
            key, stem = RF.by_mesh(old, name, mesh)
            if key == old and name and name != stem:
                if cl.get(OWN_NAME_KEY) or named.get(stem, set()) - {key}:
                    stem = name
                    kept.add((bi.mod_id, bi.seq))
                else:
                    named.setdefault(stem, set()).add(key)
            if whole and not (_is_int(tpl.get("key", old))
                              and tpl.get("key", old) == old):
                key, stem = old, name       # refused with its own reason
            if (key, stem) != (old, name) and (name or not whole):
                new = dict(cl, new_key=key, new_name=stem)
                if whole:
                    new["template"] = dict(tpl, key=key, string_key=stem)
                bi = dataclasses.replace(bi, intent=dataclasses.replace(
                    it, clone=new, key=key if it.key == old else it.key))
                said[(bi.mod_id, bi.seq)] = [
                    (kind, stem) for kind, on in (
                        ("rekeyed", key != old),
                        ("renamed", name and name != stem),
                        ("named", not name)) if on]
                # (not onto a record of the game: the add is refused then)
                if key != old and not table.has(old) and not table.has(key):
                    moved[(bi.mod_id, old)] = key
        out.append(bi)
    for i, bi in enumerate(out if moved else ()):
        it = bi.intent
        if it.op in ("clone_record", "new_record"):
            src = moved.get((bi.mod_id, (it.clone or {}).get("source_key")))
            if src is not None:
                out[i] = dataclasses.replace(bi, intent=dataclasses.replace(
                    it, clone=dict(it.clone, source_key=src)))
        elif (bi.mod_id, it.key) in moved:
            out[i] = dataclasses.replace(bi, intent=dataclasses.replace(
                it, key=moved[(bi.mod_id, it.key)]))
    return out, said, kept


def _own_add_why(bi: BatchIntent, own_failed: dict[tuple[int, int], str]
                 ) -> str | None:
    """A change to record ``k`` by a mod whose add of ``k`` (a key
    another mod adds too) was refused: it was for that mod's own record,
    so it isn't written onto the record the other mod adds."""
    it = bi.intent
    if not own_failed or it.op in _RECORD_OPS or not _is_int(it.key) \
            or (bi.mod_id, it.key) not in own_failed:
        return None
    return (f"this mod's add of record {it.key} was refused (the reason "
            f"is given with it); its changes to record {it.key} were for "
            f"that record, so they were left out, not written onto the "
            f"record {it.key} another mod adds")


@dataclass(frozen=True)
class FailedAdd:
    """A record key whose every add in this Apply was refused."""
    #: the first root reason
    why: str
    #: (mod id, name) of every refused add of the key, in batch order
    mods: tuple[tuple[int, str], ...]
    #: (target stem, key) when the add was refused for naming that record
    via: tuple[str, int] | None = None
    #: (target stem, key) of the record at the end of the chain (whose
    #: own add was refused with ``why``), when ``via`` is set
    root: tuple[str, int] | None = None


_NOUN = {"iteminfo": "item", "stringinfo": "string",
         "gimmickinfo": "gimmick", "interactioninfo": "interaction",
         "dropsetinfo": "drop set", "itemuseinfo": "item use",
         "patterndescriptioninfo": "pattern description",
         "multichangeinfo": "multichangeinfo record",
         "characterinfo": "character", "knowledgeinfo": "knowledge entry",
         "skill": "skill", "buffinfo": "buff", "missioninfo": "mission",
         "questinfo": "quest", "inventory": "inventory",
         "effectinfo": "effect", "charactergroupinfo": "character group",
         "itemgroupinfo": "item group", "localstringinfo": "text"}


def _noun(stem: str) -> str:
    return _NOUN.get(stem, f"{stem} record")


def _a(noun: str) -> str:
    return ("an " if noun[:1] in "aeiou" else "a ") + noun


def ref_path(node: C.Node) -> str | None:
    """``node``'s layout path in its record (member names, every list
    index as ``[]``), or None when it isn't in a record's tree (an
    element built and then left out)."""
    parts: list[str] = []
    n = node
    while n.parent is not None:
        p = n.parent
        i = next((j for j, c in enumerate(p.children or ()) if c is n),
                 None)
        if i is None:
            return None
        if p.kind in (C.LIST, C.ARRAY):
            parts.append("[]")
        else:
            names = p.names
            if i >= len(names):
                return None
            parts.append("." + names[i])
        n = p
    return "".join(reversed(parts)).lstrip(".")


def _ref_value(n: C.Node, ref: Ref) -> int | None:
    """The record key ``n`` holds as ``ref`` reads it, or None when
    ``ref``'s condition doesn't hold here."""
    p = n.parent
    if ref.tag is not None:
        if p is None or p.kind != C.VARIANT or not p.children \
                or p.children[0] is n \
                or int(p.children[0].value) != ref.tag:
            return None
    if ref.sibling_tag is not None:
        name, tag = ref.sibling_tag
        if p is None or p.kind != C.STRUCT or name not in p.names:
            return None
        sib = p.children[p.names.index(name)]
        if sib.kind != C.VARIANT or not sib.children \
                or int(sib.children[0].value) != tag:
            return None
    if ref.view is not None:
        raw = n.value if n.kind == C.BYTES else \
            struct.pack(n.plan[1], n.value) if n.kind == C.INT else None
        if raw is None or len(raw) < ref.view + 4:
            return None
        return int.from_bytes(raw[ref.view:ref.view + 4], "little")
    return int(n.value) if n.kind == C.INT else None


def _as_refs(r: Ref | tuple[Ref, ...] | None) -> tuple[Ref, ...]:
    return () if r is None else r if isinstance(r, tuple) else (r,)


def _refs_at(stem: str, path: str) -> tuple[Ref, ...]:
    """The ``Ref``s ``REFS`` lists for ``path`` of ``stem`` (none, one,
    or one per tag or view)."""
    return _as_refs(REFS.get(stem, {}).get(path))


def ref_targets(stem: str, adds: set[str] | None = None,
                layouts: str | None = None) -> set[str]:
    """The tables a member of ``stem`` names alone in the reference
    catalog of write policy ``layouts``: an entry of one table, from the
    game's values, a name or ``REFS`` (only those in ``adds``, when
    given). These order the builds; a member that may name several
    tables is judged again after the plan (format3_apply's closing
    pass). With no catalog for ``layouts`` (None, a build none ships
    for, or one that doesn't load) the newest catalog orders the builds:
    only the order comes from it, never a judgement, and the closing
    pass makes up for any edge it lacks."""
    out = CAT.single_targets_of(stem, CAT.plan_id(layouts))
    return out if adds is None else out & adds


#: the store hook's new rows name items (vanilla or added in this Apply)
_EXTRA_EDGES = {"storeinfo": {"iteminfo"}}
#: the order inside the one cyclic group of the map
_CYCLE_FIRST = ("iteminfo", "dropsetinfo", "multichangeinfo")


def _edges_of(s: str, adds: set[str] | None,
              layouts: str | None = None) -> set[str]:
    """The tables ``s`` names records of (``ref_targets`` and the store
    hook's items), only those in ``adds`` when given."""
    extra = _EXTRA_EDGES.get(s, set())
    return ref_targets(s, adds, layouts) | (
        extra if adds is None else extra & adds)


def ref_plan(stems: list[str], adds: set[str] | None = None,
             layouts: str | None = None) -> list[list[str]]:
    """``stems`` in build order: a table after every table it names
    records of (``ref_targets`` and the store hook's items), each group of
    tables that name each other (strongly connected) as one group in the
    order ``_CYCLE_FIRST`` then by name. Stems with no edge come last,
    each as its own group, in their order here.

    ``adds``: the stems whose records this Apply adds (a clone_record or
    new_record). Only an edge into one of them counts: a table nothing
    adds to has no failed key, so nothing that names it can be refused
    and its order doesn't matter. This keeps the map's big group of
    tables that name each other out of an Apply that adds to few."""
    stems = list(dict.fromkeys(stems))
    have = set(stems)
    edges = {s: sorted(_edges_of(s, adds, layouts) & have,
                       key=stems.index)
             for s in stems}
    linked = {s for s in stems if edges[s]} | \
        {t for s in stems for t in edges[s]}
    # Tarjan's strongly connected components
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    on: set[str] = set()
    stack: list[str] = []
    comps: list[list[str]] = []

    def visit(v: str) -> None:
        index[v] = low[v] = len(index)
        stack.append(v)
        on.add(v)
        for w in edges[v]:
            if w not in index:
                visit(w)
                low[v] = min(low[v], low[w])
            elif w in on:
                low[v] = min(low[v], index[w])
        if low[v] == index[v]:
            comp = []
            while True:
                w = stack.pop()
                on.discard(w)
                comp.append(w)
                if w == v:
                    break
            comps.append(comp)
    for s in stems:
        if s in linked and s not in index:
            visit(s)
    comp_of = {s: i for i, c in enumerate(comps) for s in c}
    # targets before sources, ties in the stems' order
    needs = {i: {comp_of[t] for s in c for t in edges[s]} - {i}
             for i, c in enumerate(comps)}
    first = {i: min(stems.index(s) for s in c) for i, c in enumerate(comps)}
    out: list[list[str]] = []
    done: set[int] = set()
    while len(done) < len(comps):
        i = min((i for i in needs if i not in done and needs[i] <= done),
                key=first.__getitem__)
        done.add(i)
        c = comps[i]
        out.append(sorted(c, key=lambda s: (
            _CYCLE_FIRST.index(s) if s in _CYCLE_FIRST else len(_CYCLE_FIRST),
            s)))
    out += [[s] for s in stems if s not in linked]
    return out


def ref_cyclic(group: list[str], adds: set[str] | None = None,
               layouts: str | None = None) -> bool:
    """Whether a ``ref_plan`` group names itself (built until it
    settles); ``adds`` and ``layouts`` as for ``ref_plan``."""
    return len(group) > 1 or any(s in _edges_of(s, adds, layouts)
                                 for s in group)


def ref_why(target: str, key: int, fa: FailedAdd, mod_id: int) -> str:
    """Why a change naming record ``key`` of ``target`` is left out."""
    noun = _noun(target)
    ids = [m for m, _n in fa.mods]
    who = "this mod" if mod_id in ids or not fa.mods \
        else f"'{fa.mods[-1][1]}'"
    root = fa.why if len(fa.why) <= 200 else fa.why[:200] + "…"
    because = ""
    if fa.via is not None:
        t2, k2 = fa.via
        because = f" because the {_noun(t2)} {k2} it names wasn't added"
        if fa.root is not None and fa.root != fa.via:
            # a longer chain: name the record at its end, with its own
            # reason
            tr, kr = fa.root
            return (f"it names {noun} {key}, which {who} adds, but that "
                    f"add was refused{because}; that goes back to the "
                    f"{_noun(tr)} {kr}, whose add was refused ({root}), so "
                    f"this change was left out: the game would look for "
                    f"{_a(noun)} that isn't there")
    return (f"it names {noun} {key}, which {who} adds, but that add was "
            f"refused{because} ({root}), so this change was left out: the "
            f"game would look for {_a(noun)} that isn't there")


def add_key(it: Format3Intent) -> int | None:
    """The record key a clone_record / new_record intent adds (its
    ``new_key``, or its own key when it copies nothing), else None."""
    if it.op not in ("clone_record", "new_record"):
        return None
    k = it.clone.get("new_key") if it.clone else it.key
    return k if _is_int(k) else None


def failed_adds(res: TableResult, keys: set[int],
                failed: dict[str, dict[int, FailedAdd]] | None = None
                ) -> dict[int, FailedAdd]:
    """The record keys ``res``'s clone_record / new_record intents
    failed to add, with the reason: not in ``keys`` (the table's vanilla
    keys and the keys a DLC copy of it holds) and not added by another
    intent. An add refused for naming a record whose add was refused
    (``res.ref_hits``) carries that record's root reason (``failed``),
    names it in ``via`` and the record at the end of the chain in
    ``root``."""
    out: dict[int, FailedAdd] = {}
    for bi, why in res.refused:
        k = add_key(bi.intent)
        if k is None or k in keys or k in res.added:
            continue
        via = res.ref_hits.get((bi.mod_id, bi.seq))
        root = None
        if via is not None:
            rfa = (failed or {}).get(via[0], {}).get(via[1])
            if rfa is not None:
                why = rfa.why
                root = rfa.root or via
        me = (bi.mod_id, bi.mod_name)
        prev = out.get(k)
        if prev is None:
            out[k] = FailedAdd(why, (me,), via, root)
        elif me not in prev.mods:
            out[k] = dataclasses.replace(prev, mods=prev.mods + (me,))
    return out


def settle_group(targets: list[str],
                 build: Callable[[str], tuple[TableResult, set[int]]],
                 rejudge: Callable[[str, set[int]], bool],
                 base_of: Callable[[str], str],
                 failed: dict[str, dict[int, FailedAdd]], *,
                 cap: int) -> dict[str, TableResult]:
    """Build a group of tables that name each other's records until no
    key newly fails. ``build(t)`` builds ``t`` with the current
    ``failed`` (and adds its refused adds to it), returning the result
    and the keys that newly failed. A table is built again only when
    ``rejudge(t, keys)`` says a value it left at a member that may name
    a record (``TableResult.ref_seen``) is one of the newly failed
    ``keys`` and is now refused there.
    Then once: keys still counted failed that a final build added are
    taken out of ``failed``, the tables refused for naming them are built
    again, and the rest settles again. More than ``cap`` builds again
    raise RuntimeError (nothing of the group may be written)."""
    built: dict[str, TableResult] = {}
    grew: dict[str, set[int]] = {}
    for t in targets:
        built[t], grew[t] = build(t)

    def spread() -> None:
        rounds = 0
        while any(grew.values()):
            rounds += 1
            if rounds > cap:
                raise RuntimeError("Format 3 reference settle didn't end")
            t = next(x for x in targets if grew[x])
            new, grew[t] = grew[t], set()
            for u in targets:
                if rejudge(u, new):
                    built[u], g = build(u)
                    grew[u] |= g
    spread()
    stale = {t: set(failed.get(base_of(t), {})) & built[t].added
             for t in targets}
    if any(stale.values()):
        gone = {(base_of(t), k) for t, ks in stale.items() for k in ks}
        for t, ks in stale.items():
            for k in ks:
                failed[base_of(t)].pop(k, None)
        for u in targets:
            if any(h in gone for h in built[u].ref_hits.values()):
                built[u], g = build(u)
                grew[u] |= g
        spread()
        left = sorted((base_of(t), k) for t in targets
                      for k in set(failed.get(base_of(t), {}))
                      & built[t].added)
        if left:
            logger.warning("Format 3: records counted as not added that "
                           "were added in the end: %s (changes naming them "
                           "may have been left out)", left[:20])
    return built


def _build_once(stem: str, body: bytes, header: bytes,
                batch: list[BatchIntent], game: str, policy,
                item_keys, dlc_keys=None, *, hooks_only: bool = False,
                dlc_route: bool = False,
                dropped: list[tuple[BatchIntent, str]] = (),
                failed_wins: dict[tuple[int, int], str] | None = None,
                failed: dict[str, dict[int, FailedAdd]] | None = None,
                capture: bool = False, live_in=None, live_any=None,
                add_keys: set[int] | None = None,
                layouts: str | None = None, new_in=None,
                matches: _Matches | None = None, words=None
                ) -> TableResult:
    res = TableResult(stem)
    lazy, why = open_lazy(stem, body, header, policy)
    if lazy is None:
        why = why.replace(F.THIS_GAME, game) if why else why
        res.refused = [(bi, why) for bi in batch]
        return res
    run = _Run(lazy, game, item_keys=item_keys, dlc_keys=dlc_keys,
               dlc_route=dlc_route, failed=failed, capture=capture,
               live_in=live_in, live_any=live_any, add_keys=add_keys,
               layouts=layouts, new_in=new_in)
    # match selectors first, then record ops, then the rest, in mod order
    if matches is None:
        matches = _Matches(stem, body, header, game)
    run.words = words
    run.names_elsewhere = matches.dlc_names
    run.dlc_record = matches.dlc_record
    run.dlc_place = functools.lru_cache(None)(
        functools.partial(matches.place, lazy.table))
    if stem == RF.MESH_NAMED:
        batch, run.by_mesh, run.own_name = _by_mesh(batch, lazy.table)
    expanded: list[BatchIntent] = []
    for bi in batch:
        if bi.intent.match is not None and bi.intent.op not in _RECORD_OPS:
            try:
                got = matches.expand(lazy, bi)
            except _Refuse as exc:
                res.refused.append((bi, str(exc)))
                continue
            except Exception as exc:  # noqa: BLE001
                res.refused.append((bi, _unexpected(exc)))
                continue
            note = matches.notes.get((bi.mod_id, bi.seq))
            if note:
                res.notes.append(note)
            if not got:
                res.written[bi.mod_id] = res.written.get(bi.mod_id, 0)
            for one in got:
                if one.part in matches.skip:
                    res.refused.append((one, matches.skip[one.part]))
                else:
                    expanded.append(one)
        else:
            expanded.append(bi)
    todo = [bi for bi in expanded if bi.intent.op in _RECORD_OPS] + \
        [bi for bi in expanded if bi.intent.op not in _RECORD_OPS]
    # what the base table takes
    order = [bi for bi in todo if not bi.routed]
    run.note_mods(order)
    run.note_sets(order)
    lost, wins = _lost_adds(order, failed_wins)
    # (mod id, key) -> why, for a mod whose winning add of a key was
    # refused: its other changes to that key were for its own record
    own_failed = {(bi.mod_id, bi.intent.clone.get("new_key")):
                  (failed_wins or {})[(bi.mod_id, bi.seq)]
                  for bi in order
                  if (bi.mod_id, bi.seq) in (failed_wins or {})
                  and bi.intent.op in ("clone_record", "new_record")
                  and bi.intent.clone
                  and _is_int(bi.intent.clone.get("new_key"))}
    if run.hook is not None:
        run.hook.prescan(run, order)
        if dropped:
            run.hook.note_dropped(run, dropped)
    run.keep_own = _stars_look(todo)
    run.bytes_mods = _bytes_mods(lazy, order)
    run.share(todo)
    for bi in order:
        if _in_bytes(bi) or _bytes_span(lazy, bi.intent):
            with contextlib.suppress(_Refuse, _Route):  # (said when made)
                run._stood[run.record_key(bi.intent)] = []
    applied: set[int] = set()
    done: list[BatchIntent] = []
    for one in todo:
        run.settle(one.mod_id)
        if one.routed:
            if (one.mod_id, one.seq, one.intent.key) in matches.empty:
                continue
            run.route(one, _Route(one.intent.key, one.routed))
            if "[*]" not in (one.intent.field or ""):
                res.written[one.mod_id] = res.written.get(one.mod_id, 0) + 1
            done.append(one)
            continue
        subs = [one]
        blob = _bytes_span(lazy, one.intent)
        if blob is not None or "[*]" in (one.intent.field or ""):
            # every element as the list is now, after the intents before
            # this one (the mod's own removes and inserts included)
            none: _NoneHere | None = None
            said = len(run.notes)
            try:
                subs = _expand_star(run, one) if blob is None else \
                    _expand_blob(run, one, blob)
            except _Route as exc:
                if (one.mod_id, one.seq, exc.key) not in matches.empty:
                    run.route(one, exc)
                    if blob is not None:
                        res.written[one.mod_id] = \
                            res.written.get(one.mod_id, 0) + 1
                continue
            except _NoneHere as exc:
                subs, none = [], exc
            except Exception as exc:  # noqa: BLE001
                del run.notes[said:]
                run.forget(one)
                res.refused.append((one, str(exc) if isinstance(
                    exc, _Refuse) else _unexpected(exc)))
                continue
            # A record a DLC copy holds too: that copy's list can have other
            # elements, so the change is made there on its own.
            key = run.record_key(one.intent)
            names = matches.holding(key) \
                if blob is None and run.dlc_route \
                and one.copies is None else ()
            if names:
                subs = [dataclasses.replace(s, copies=()) for s in subs]
                if (one.mod_id, one.seq, key) not in matches.empty:
                    run.route(dataclasses.replace(one, copies=names), _Route(
                        key, f"'[*]' is every element of each table's own "
                             f"list, so it is written to the DLC copy of "
                             f"{stem} on its own"))
                    none = None         # the copy's own answer counts
            if none is not None:
                res.refused.append((one, str(none)))
                continue
        failed_now = len(res.refused)
        for bi in subs:
            gone = (failed_wins or {}).get((bi.mod_id, bi.seq)) \
                or _lost_why(bi, lost) or _own_add_why(bi, own_failed)
            if gone:
                res.refused.append((bi, gone))
                continue
            try:
                run.apply(bi)
            except _Refuse as exc:
                res.refused.append((bi, str(exc)))
                continue
            if run.outdone:     # (nothing refuses the one that takes it)
                raise _Dropped({matches.ident(*i, False): w
                                for i, w in run.outdone.items()})
            for part, exc in run.later:
                run.route(part, exc)
            applied.add(id(bi))
            done.append(bi)
            res.written[bi.mod_id] = res.written.get(bi.mod_id, 0) + 1
        if blob is not None and len(res.refused) > failed_now:
            # a record given as bytes is taken whole or not at all
            if len(res.refused) - failed_now < len(subs):
                # (with what the same mod gives another value by name)
                raise _Dropped({(one.mod_id, one.seq):
                                res.refused[failed_now][1], **run.conflicts})
            del run.notes[said:]        # nothing of it was written
            run.forget(one)
    if not hooks_only:
        # A key more than one mod adds whose winning add was refused:
        # no record of it is in the table, so the other mods' adds
        # weren't lost to it. Built again, the next mod's add is used.
        why = {id(bi): w for bi, w in res.refused}
        bad = {(w.mod_id, w.seq): why[id(w)] for w in wins.values()
               if id(w) not in applied and id(w) in why}
        if bad:
            raise _LostWinner(bad)
    run.settle(None)
    broken = _broken_chains(done, [*dropped, *res.refused])
    if broken:
        raise _Dropped(broken)
    run.settle_texts()
    if run.conflicts:
        raise _Dropped(run.conflicts)
    _put_texts(run.ops, run.texts)
    if run.hook is not None:
        fails = {}
        for key in sorted(run.hook_keys):
            why = _rules(run, key)
            if why:
                fails[key] = (why, run.bis_by_key.get(key, []))
        if fails:
            raise _HookFailed(fails, {(bi.mod_id, bi.seq)
                                      for bi, _w in res.refused})
        run.hook.finish(run)
    res.ref_hits = dict(run.ref_hits)
    res.ref_ctx = dict(run.ref_ctx)
    res.ref_seen = run.ref_seen
    res.layouts = run.layouts
    if hooks_only:
        return res
    run.sync_fill()
    totals = run.sync_totals()
    run._unsay()
    lost_now = run.lost_changes(res.lost_told)
    res.notes.extend(run.summaries(totals) + lost_now + run.notes)
    res.left_out = run.left_out_checks()
    res.touched = set(run.touched)
    res.record_ops = run.record_ops
    res.added = set(run.added)
    res.routed = dict(run.routed)
    res.routes = list(run.routes)
    res.ops = run.ops
    res.stars = dict(run.stars)
    if AUDIT:
        run.audit(set(run.touched) | set(run.added))
        res.audit_hits = list(run.audit_hits)
    if not run.touched:
        _carry_routed(run, res, body, stem)
        return res
    nb, nh = C.encode_table(run.T)
    spans: dict[int, list[tuple[int, int]]] = {}
    bad = verify_rebuild(lazy.pinned, body, header, nb, nh, run.touched,
                         record_ops=run.record_ops, spans=spans)
    if bad:
        raise C.TableRefused(stem, bad)
    res.new_body, res.new_header = nb, nh
    res.body_delta = len(nb) - len(body)
    same = None
    if not run.record_ops and len(nb) == len(body) and nh == header:
        same = _same_size_changes(run, body, nb, spans)
    if same is not None:
        bad = F._self_check(lazy.pinned, body, same, nb) if same else None
        if bad:
            raise C.TableRefused(stem, bad)
        res.shape = "same_size" if same else "none"
        res.changes = same
        _attach(run, res.changes, stem)
        _carry_routed(run, res, body, stem)
        return res
    res.shape = "rebuild"
    ks = lazy.table.frame.key_size
    if run.record_ops:
        res.changes = [{
            "offset": 0, "original": body.hex(), "patched": nb.hex(),
            "label": f"{stem}: records added or removed",
            F3_206_REBUILD_TAG: True}]
        res.changes[0]["record_key"] = None
        run.sources[None] = sorted({m for v in run.sources.values()
                                    for m in v})
        _attach(run, res.changes, stem)
        res.changes[0][OPS_KEY] = [op for k in sorted(run.ops)
                                   for op in run.ops[k]]
    else:
        nfr = parse_header_206(nh, nb, ks)
        nby = nfr.by_key()
        vby = lazy.table.frame.by_key()
        for key in sorted(run.touched, key=lambda k: vby[k].offset):
            ve, ne = vby[key], nby[key]
            res.changes.append({
                "offset": ve.offset,
                "original": body[ve.offset:ve.offset + ve.size].hex(),
                "patched": nb[ne.offset:ne.offset + ne.size].hex(),
                "record_key": key,
                "label": f"{lazy.entry_name(key) or key}: record rebuilt "
                         f"({ne.size - ve.size:+d} bytes)",
                F3_206_REBUILD_TAG: True,
            })
        _attach(run, res.changes, stem)
        _carry_routed(run, res, body, stem)
    if nh != header:
        res.header_change = {
            "offset": 0, "original": header.hex(), "patched": nh.hex(),
            "label": f"{stem}.pabgh offsets and sizes",
            F3_206_REBUILD_TAG: True, TABLE_KEY: stem,
            "_source_mod_ids": sorted({m for v in run.sources.values()
                                       for m in v if v})}
        if res.header_change["_source_mod_ids"]:
            res.header_change["_source_mod_id"] = \
                res.header_change["_source_mod_ids"][0]
    return res


class _LostWinner(Exception):
    """The winning adds (mod id, seq) of record keys more than one mod
    adds that were refused, with the reason; the table is built again
    with the next mod's add winning each key."""

    def __init__(self, why: dict[tuple[int, int], str]):
        self.why = dict(why)
        super().__init__(f"{len(why)} winning add(s) refused")


class _Dropped(Exception):
    """Intents (mod id, seq) that can only be judged together, refused
    with the reason; the table is built again without them. For a
    ``match``, one record of it (``BatchIntent.part``)."""

    def __init__(self, why: dict[tuple, str]):
        self.why = dict(why)
        super().__init__(f"{len(why)} intent(s) dropped")


class _HookFailed(Exception):
    """A table's own rules failed after the batch, per record key: the
    reason and the intents (mod id, seq) that touched it, in order.
    ``refused`` are those that build had refused."""

    def __init__(self, fails: dict[int, tuple[str, list[tuple[int, int]]]],
                 refused: Iterable[tuple[int, int]] = ()):
        self.fails = fails
        self.refused = frozenset(refused)
        self.key = next(iter(fails))
        self.why, order = fails[self.key]
        self.order = list(dict.fromkeys(order))
        super().__init__(self.why)


#: places _culprit looks at one by one when its steps found none
_CULPRIT_TRIES = 16


def _culprit(stem: str, body: bytes, header: bytes,
             work: list[BatchIntent], game: str, policy, item_keys,
             dlc_keys, exc: _HookFailed, failed_wins=None, failed=None,
             **guard) -> tuple[int, int] | None:
    """The intent (mod id, seq) that makes record ``exc.key`` fail its
    table's rules. The rules may fail part of the way through good
    changes (a new record whose key goes with values set on it later), so
    it is looked for from the end: first the mod after the last ones whose
    changes to the record are fine together, then, in that mod's own
    changes, one that breaks what was fine without it. One mod's bad row
    then costs only that intent, not every mod's changes to the record.
    Each try is a build without the changes left out; there are at most as
    many as mods, about 2 log2 of the mod's changes, and ``_CULPRIT_TRIES``
    more when none of those was fine."""
    order = exc.order

    def fine(kept: list[tuple[int, int]]) -> bool:
        # (one refused for its 'old' could go in now, and fail the rules
        # in place of the one left out)
        gone = set(order) - set(kept) | exc.refused
        trial = [bi for bi in work if (bi.mod_id, bi.seq) not in gone]
        try:
            _build_once(stem, body, header, trial, game, policy, item_keys,
                        dlc_keys, hooks_only=True, failed_wins=failed_wins,
                        failed=failed, **guard)
        except _HookFailed as again:
            return exc.key not in again.fails
        except (C.TableRefused, _Dropped):
            pass
        return True

    by_mod: dict[int, list[tuple[int, int]]] = {}
    for one in order:
        by_mod.setdefault(one[0], []).append(one)
    groups = list(by_mod.values())
    m = next((m for m in range(len(groups) - 1, 0, -1)
              if fine([x for g in groups[:m] for x in g])), 0)
    before = [x for g in groups[:m] for x in g]
    mine = groups[m] if groups else []
    # fine with ``lo`` of the mod's changes, not with ``hi``
    lo, hi, step = 0, len(mine), 1
    failed_at = set()
    while hi - lo > 1:
        mid = max(len(mine) - step, lo + 1) if step else (lo + hi) // 2
        if fine(before + mine[:mid]):
            lo, step = mid, 0
        else:
            failed_at.add(mid)
            hi, step = mid, 2 * step
    if not lo and not m:
        # the steps may have passed over a place where the changes so far
        # were fine: look at the ones between, from the end
        between = [n for n in range(len(mine) - 1, 0, -1)
                   if n not in failed_at][:_CULPRIT_TRIES]
        lo = next((n for n in between if fine(before + mine[:n])), 0)
    return mine[lo] if mine else None


def _few_sweeps(fn: Callable) -> Callable:
    """``fn`` with Python's cycle collector looking less often. A table's
    records decode into millions of nodes that all stay; at the usual rate
    a quarter of a large build is spent going over them again."""
    @functools.wraps(fn)
    def run(*args, **kwargs):
        was = gc.get_threshold()
        if was[0]:                      # 0: someone turned it off
            gc.set_threshold(max(was[0], 100_000), max(was[1], 50),
                             max(was[2], 100))
        try:
            return fn(*args, **kwargs)
        finally:
            gc.set_threshold(*was)
    return run


@_few_sweeps
def build_table_207(target: str, body: bytes, header: bytes,
                    batch: list[BatchIntent], *,
                    policy: F.WritePolicy | None = None, game: str = "",
                    item_keys: Callable[[], set[int] | None] | None = None,
                    dlc_keys: Callable[[], set[int]] | None = None,
                    dlc_copies: Callable[[], list[tuple[str, bytes, bytes]]]
                    | None = None,
                    failed: dict[str, dict[int, FailedAdd]] | None = None,
                    capture: bool = False,
                    live_in: Callable[[str, int], bool] | None = None,
                    live_any: Callable[[int], bool] | None = None,
                    add_keys: set[int] | None = None,
                    new_in: Callable[[str, int], bool] | None = None,
                    layouts: str | None = None,
                    left_out: Iterable[tuple[BatchIntent, str]] = (),
                    in_place: bool = False,
                    words: Callable[[int, int, int, str], str | None]
                    | None = None) -> TableResult:
    """Every intent of ``batch`` on ``target`` (``storeinfo.pabgb``),
    applied to the vanilla ``body``/``header`` and verified. Never
    raises for a bad intent or a table it can't write: those come back
    in ``refused``. ``item_keys`` gives the game's item keys (new store
    rows must name one), ``dlc_keys`` the record keys a DLC copy of the
    table holds (those records can't be deleted). ``dlc_copies`` gives
    the table's DLC copies (``(dlc name, body, header)``): with it, what
    belongs in them only is routed there (``TableResult.routed``) and
    checked there by replaying the op log (``_check_routes``).
    ``failed`` (stem -> key -> ``FailedAdd``) are the records whose every
    add in this Apply was refused: an intent leaving one at a member the
    reference catalog (of write policy ``layouts``, else the table's
    own) says may name that table is refused (a routed one too, on the
    DLC copies; ``format3_207_catalog.judge``; ``live_in`` and
    ``live_any`` say which keys are records, none when not given).
    ``capture`` keeps the values the applied intents left at members
    that may name a record (``TableResult.ref_seen``), only those in
    ``add_keys`` when given. ``new_in`` says which records this Apply adds
    to which table: a name that needs a key of that table takes one of
    those before the table is built. ``left_out``: intents of the batch refused
    before the build, with the reason; they come back in ``refused``, and
    what goes with a refused intent goes with them. ``in_place``: the
    Apply writes the base table where it lies and no DLC copy, so a row or
    drop the copy would have to get a record for is left out by name
    (routed, it would refuse the whole Apply). ``words`` (mod id,
    category, index, text) says why the words a mod gives as a record's
    text can't go to the string tables, None when they can; without it a
    record's text can only be its index (``_Run.settle_texts``)."""
    from cdumm.archive.table_ext import strip_body_ext
    stem = strip_body_ext(target.rsplit("/", 1)[-1]).lower()
    game = game or F.game_label(policy=F.policy_for(stem, body, header))
    dropped: list[tuple[BatchIntent, str]] = list(left_out)
    gone = {(bi.mod_id, bi.seq) for bi, _w in dropped}
    work = [bi for bi in batch if (bi.mod_id, bi.seq) not in gone]
    failed_wins: dict[tuple[int, int], str] = {}
    guard = {"live_in": live_in, "live_any": live_any, "add_keys": add_keys,
             "new_in": new_in, "layouts": layouts, "words": words,
             "matches": _Matches(stem, body, header, game, dlc_copies,
                                 in_place)}
    for _ in range(2 * len(batch) + 10):
        try:
            res = _build_once(stem, body, header, work, game, policy,
                              item_keys, dlc_keys,
                              dlc_route=dlc_copies is not None,
                              dropped=dropped, failed_wins=failed_wins,
                              failed=failed, capture=capture, **guard)
            bad_routes = _check_routes(stem, body, header, res, game,
                                       dlc_copies, item_keys, failed,
                                       guard)
            if bad_routes:
                raise _Dropped(bad_routes)
            if res.routes and not res.touched and all(
                    i[:3] in res.dlc_stars and not res.dlc_stars[i[:3]].picked
                    for i in res.routes):
                # nothing changes in any copy: built again without logging
                # what picks nothing there
                guard["matches"].empty.update(res.dlc_stars)
                continue
        except _LostWinner as exc:
            failed_wins.update(exc.why)
            continue
        except _Dropped as exc:
            guard["matches"].empty.clear()
            guard["matches"].skip.update(
                {k: w for k, w in exc.why.items() if len(k) == 4})
            dropped += [(bi, exc.why[(bi.mod_id, bi.seq)]) for bi in work
                        if (bi.mod_id, bi.seq) in exc.why]
            work = [bi for bi in work if (bi.mod_id, bi.seq) not in exc.why]
            continue
        except _HookFailed as exc:
            bad_id = _culprit(stem, body, header, work, game, policy,
                              item_keys, dlc_keys, exc,
                              failed_wins=failed_wins, failed=failed,
                              **guard)
            bad = [bi for bi in work if (bi.mod_id, bi.seq) == bad_id]
            if not bad:
                res = TableResult(stem)
                res.refused = [(bi, exc.why) for bi in work] + dropped
                return res
            dropped += [(bi, exc.why) for bi in bad]
            work = [bi for bi in work if bi not in bad]
            guard["matches"].empty.clear()
            continue
        except C.TableRefused as exc:
            mods = list(dict.fromkeys(bi.mod_id for bi in work))
            if not mods:
                res = TableResult(stem)
                res.refused = dropped
                return res
            last = mods[-1]
            why = (f"the table built with this mod's changes failed "
                   f"CDUMM's checks ({exc.reason}), so this mod's changes "
                   f"to {stem} were left out")
            dropped += [(bi, why) for bi in work if bi.mod_id == last]
            work = [bi for bi in work if bi.mod_id != last]
            continue
        res.refused = dropped + res.refused
        for i, st in res.dlc_stars.items():
            if st.picked and not (i in res.stars and res.stars[i].picked):
                res.written[i[0]] = res.written.get(i[0], 0) + 1
        res.dlc_stars = {**guard["matches"].empty, **res.dlc_stars}
        res.notes += _star_notes(res)
        res.notes += _left_out_notes(res.left_out)
        return res
    res = TableResult(stem)
    res.refused = dropped + [(bi, "the table couldn't be built")
                             for bi in work]
    return res


# ── DLC replay ──────────────────────────────────────────────────────────


def adds_to(ops: list[dict], dlc: str | None) -> bool:
    """Whether the op log ``ops`` of a record adds it to the DLC copy
    ``dlc``, which doesn't hold it (``_Run.dlc_only``)."""
    return any(op.get("dlc") and op.get("adds")
               and dlc in op.get("copies", [dlc]) for op in ops)


@_few_sweeps
def replay_on(lazy: LazyTable, ops: dict[int, list[dict]], game: str,
              *, item_keys: Callable[[], set[int] | None] | None = None,
              refused_out: list[tuple] | None = None,
              lost_told: set[tuple[int, int, int, int]] | None = None,
              checks_out: list[tuple] | None = None,
              said_out: list[str] | None = None,
              stars_out: dict[tuple[int, int, int], _Star] | None = None,
              parts_out: list[tuple[BatchIntent, str]] | None = None,
              failed: dict[str, dict[int, FailedAdd]] | None = None,
              live_in=None, live_any=None, layouts: str | None = None,
              new_in=None, sums_out: list[str] | None = None,
              log: dict[int, list[dict]] | None = None,
              texts_out: dict[tuple[int, int, int | None], list[list]]
              | None = None
              ) -> tuple[bytes, bytes, set[int], list[str], list[str]]:
    """Replay the op log of a base build (``_f3_206_ops`` per record key)
    on ``lazy`` (a DLC copy), for the keys it holds. Returns ``(body,
    header, touched, notes, refusals)``; any refusal means the copy can't
    take the mirror. An op routed to the DLC copies only (``"dlc"``) is
    applied as the mod gave it (it has no base elements to find again).
    ``refused_out`` gets ``(mod id, seq, key, why)`` per refusal (mod id
    and seq None for a table rule of a record, key None too for the
    table's own checks), ``checks_out`` the ``left_out_checks``,
    ``said_out`` the notes about conditions two mods change,
    ``stars_out`` what each ``[*]`` came to, and ``parts_out`` the elements
    one couldn't change, with the reason: like in the base table, the
    others are changed. ``failed``, ``live_in``, ``live_any``, ``layouts``
    and ``new_in``: as for ``build_table_207``. ``sums_out`` gets the notes
    of the routed ops (the base build has none of theirs), and those about
    shop rows the copy takes in another way than the mod gives them.
    ``log``: the whole op log, when ``ops`` is a part of it."""
    run = _Run(lazy, game, replay=True, item_keys=item_keys, failed=failed,
               live_in=live_in, live_any=live_any, layouts=layouts,
               new_in=new_in)
    run.base_marks = {k: op["marks"] for k, v in (log or ops).items()
                      for op in v if "marks" in op}
    out = refused_out if refused_out is not None else []
    refusals: list[str] = []
    todo: list[tuple[int, dict, BatchIntent]] = []
    base: C.Table | None = None
    for key in sorted(ops):
        if not run.T.has(key):
            if not adds_to(ops[key], lazy.dlc):
                continue
            # The copy gets the base table's record, with every change the
            # base one got and the ones for the DLC only.
            try:
                base = base or lazy.base_table()
                rec = base.record(key)
                off, size = rec.span
                run.T.add_merged(
                    rec, base.body[off + base.frame.key_size
                                   + ORDINAL_SIZE:off + size],
                    C.merged_ordinal(base, run.T, key))
            except (C.CodecError, KeyError) as exc:
                refusals.append(f"record {key}: {exc}")
                out += [(int(op["mod_id"]), int(op["seq"]), key, str(exc))
                        for op in ops[key] if op.get("dlc")]
                continue
            run.seeded.add(key)
            run.touched.add(key)
        for op in ops[key]:
            if "copies" in op and lazy.dlc not in op["copies"] \
                    and (key not in run.seeded or op.get("dlc")):
                continue        # for the base table or another copy only
            it = intent_from_json(op["intent"])
            it = dataclasses.replace(it, key=key, match=None)
            todo.append((key, op, BatchIntent(
                int(op.get("mod_id", -1)), str(op.get("mod_name", "")),
                int(op.get("seq", 0)), it)))
    if run.hook is not None:
        run.hook.prescan(run, [bi for _k, _o, bi in todo])
    run.note_sets([bi for _k, _o, bi in todo])
    run.keep_own = _stars_look(bi for _k, _o, bi in todo)
    run.bytes_mods = _bytes_mods(lazy, (bi for _k, _o, bi in todo))
    run.share(bi for _k, _o, bi in todo)
    #: (the base build tells what is lost of the changes both tables get)
    here_only = {(key, bi.mod_id) for key, op, bi in todo if op.get("dlc")}
    run.shared &= {key for key, _mod in here_only}
    own_notes: list[str] = []
    #: what the routed ops say beside the kinds taken from every op below
    own_sums: list[tuple[str, str, int, str, int]] = []
    for key, op, bi in todo:
        run.settle(bi.mod_id)
        it = bi.intent
        routed = bool(op.get("dlc"))
        run.unheard = set() if routed else here_only
        said, summed = len(run.notes), len(run._sums)
        # Elements a mod added in base are found by the same handle
        # here: the replay keeps the (mod, seq) numbering.
        # (a routed insert finds the element it goes before.)
        run._replay_ids = None if routed and not op.get("ids") else \
            [list(x) for x in op.get("ids") or []]
        try:
            if routed and "[*]" in (it.field or ""):
                _replay_star(run, bi, bool(op.get("chain")), parts_out)
            elif routed and (span := _bytes_span(lazy, it)) is not None:
                # held against the copy's own record
                for sub in _expand_blob(run, bi, span):
                    run.apply(sub)
            else:
                run.apply(bi)
        except Exception as exc:  # noqa: BLE001
            why = str(exc) if isinstance(exc, _Refuse) else _unexpected(exc)
            refusals.append(f"record {key} ({lazy.entry_name(key) or key}"
                            f"): '{bi.mod_name}': {it.field}: {why}")
            out.append((bi.mod_id, bi.seq, key, why))
        finally:
            run._replay_ids = None
        if routed:
            own_notes += [n for n in run.notes[said:]
                          if n not in run.cond_said]
            own_sums += [s for s in run._sums[summed:]
                         if s[1] in ("same", "placed", "twin")]
        else:
            run.base_named.update(run._named_now)
    run.settle(None)
    # one mod's two values for one thing: neither is written
    done = {r[:3] for r in out}
    for key, op, bi in todo:
        why = run.conflicts.get((bi.mod_id, bi.seq))
        if why and op.get("dlc") and (bi.mod_id, bi.seq, key) not in done:
            refusals.append(f"record {key} ({lazy.entry_name(key) or key}"
                            f"): '{bi.mod_name}': {bi.intent.field}: {why}")
            out.append((bi.mod_id, bi.seq, key, why))
    if stars_out is not None:
        stars_out.update(run.stars)
    run.conflicts.clear()
    run.settle_texts((bi.mod_id, bi.seq) for _k, op, bi in todo
                     if op.get("dlc"))
    for key, op, bi in todo:
        # (the base build judged the others)
        why = run.conflicts.get((bi.mod_id, bi.seq))
        if why and op.get("dlc"):
            refusals.append(f"record {key} ({lazy.entry_name(key) or key}"
                            f"): '{bi.mod_name}': {bi.intent.field}: {why}")
            out.append((bi.mod_id, bi.seq, key, why))
    if texts_out is not None:
        texts_out.update(run.texts)
    if run.hook is not None:
        for key in sorted(run.hook_keys):
            why = _rules(run, key)
            if why:
                refusals.append(f"record {key}: {why}")
                out.append((None, None, key, why))
    run.sync_fill()
    run.sync_totals()
    if refusals or not run.touched:
        return lazy.table.body, lazy.table.header, set(run.touched), \
            run.notes, refusals
    if checks_out is not None:
        checks_out.extend(run.left_out_checks())
    if said_out is not None:
        said_out.extend(n for n in run.notes if n in run.cond_said)
    if sums_out is not None:
        run._sums = [s for s in run._sums if s[1] in (
            "restore", "lock", "level", "kept level")] + own_sums
        sums_out.extend(own_notes + run.summaries([]))
    if sums_out is not None:
        sums_out.extend(run.lost_changes(
            set() if lost_told is None else lost_told, here_only))
    nb, nh = C.encode_table(run.T)
    bad = verify_rebuild(lazy.pinned, lazy.table.body, lazy.table.header,
                         nb, nh, run.touched, record_ops=False,
                         label=lazy.stem, placed=run.T.placed)
    if bad:
        refusals.append(bad)
        out.append((None, None, None, bad))
    return nb, nh, set(run.touched), run.notes, refusals


def _replay_star(run: _Run, bi: BatchIntent, whole: bool,
                 parts_out: list[tuple[BatchIntent, str]] | None) -> None:
    """A ``[*]`` routed to this DLC copy: every element it can change, as
    in the base table. Refused when there is none, or when one can't be
    changed and the mod's changes to the list go together (``whole``)."""
    subs = _expand_star(run, bi)
    left: list[tuple[BatchIntent, str]] = []
    run.first_look = True
    try:
        for sub in subs:
            try:
                run.apply(sub)
            except _Refuse as exc:
                left.append((sub, str(exc)))
    finally:
        run.first_look = False
    if left and (whole or len(left) == len(subs)):
        raise _Refuse(left[0][1])
    if parts_out is not None:
        parts_out.extend(left)


def _stars_look(bis: Iterable[BatchIntent]) -> bool:
    """Whether a ``[*]`` among them picks elements by their values."""
    return any(bi.intent.where and "[*]" in (bi.intent.field or "")
               for bi in bis)


def _star_notes(res: TableResult) -> list[str]:
    """What the mods' ``[*]`` left alone: the elements other mods add, per
    mod, and each ``where`` that picks nothing. A record a DLC copy holds is
    the one in play, so there the copy's answer counts."""
    def names(recs: Iterable[str]) -> str:
        recs = list(dict.fromkeys(recs))
        more = f" and {len(recs) - 3} more" if len(recs) > 3 else ""
        return f"{', '.join(recs[:3])}{more}"
    out = []
    per: dict[str, dict[int, str]] = {}
    for (_m, _s, key), st in (*res.stars.items(), *res.dlc_stars.items()):
        if st.picked and st.others:
            per.setdefault(st.mod, {}).setdefault(key, st.name)
    for mod, recs in per.items():
        out.append(
            f"'{mod}': its changes to every element of a list leave "
            f"the elements other mods add to {len(recs)} record(s) "
            f"as those mods give them ({names(recs.values())})")
    # (mod id, seq) of the intents that pick an element somewhere: one
    # with a match has many records, and not all have to hold what it seeks
    hit = [{i[:2] for i, st in stars.items() if st.picked}
           for stars in (res.stars, res.dlc_stars)]
    #: (mod, what it picks, table, whether the base table is changed) ->
    #: the names of the records it picks nothing in
    none: dict[tuple[str, str, str, bool], dict[int, str]] = {}
    for dlc, stars in enumerate((res.stars, res.dlc_stars)):
        for i, st in stars.items():
            if st.picked or not st.where or i[:2] in hit[1] or (
                    not dlc and (i[:2] in hit[0] or i in res.dlc_stars)):
                continue
            none.setdefault((st.mod, st.what, st.table, i[:2] in hit[0]),
                            {})[i[2]] = st.name
    for (mod, what, table, base), recs in none.items():
        n, said = len(recs), names(recs.values())
        out.append(
            f"'{mod}': {what} picks no element in {n} record(s) of {table}, "
            f"the DLC's own copy of the table, which the game reads "
            f"({said}), so that change does nothing there" if base else
            f"'{mod}': {what} picks no element in {n} record(s) of {table} "
            f"({said}), so that change does nothing")
    return out


def _route_culprits(fresh: Callable[[], tuple[LazyTable | None, str | None]],
                    ops: list[dict], key: int, game: str,
                    items, failed=None, guard=None, every: bool = False,
                    log: dict[int, list[dict]] | None = None) -> set[tuple[int, int]]:
    """The routed ops (with ``every``, any ops) on record ``key`` that
    make it break its table's
    rules on the DLC copy: in order, each such op is replayed after the
    ops kept so far (on a ``fresh`` copy) and left out when the rules fail
    with it, as the base build does with ``_culprit``. ``guard``: the
    reference check's ``live_in``, ``live_any`` and ``layouts``; ``log``:
    the whole op log."""
    kept: list[dict] = []
    out: set[tuple[int, int]] = set()
    for op in ops:
        if op.get("dlc") or every:
            lz, _why = fresh()
            if lz is None:
                break
            got: list[tuple] = []
            replay_on(lz, {key: kept + [op]}, game, item_keys=items,
                      refused_out=got, failed=failed, log=log,
                      **(guard or {}))
            if any(m is None and k == key for m, _s, k, _w in got):
                out.add((int(op.get("mod_id", -1)), int(op.get("seq", 0))))
                continue
        kept.append(op)
    return out


def _routes_in_the_way(ops: list[dict],
                       replay: Callable[[list[dict]], list[tuple]]
                       ) -> dict[tuple[int, int], tuple[str, str]]:
    """The routed ops of one record that leave the DLC copy unable to take
    another op, one the base table took: (mod id, seq) -> (that other op's
    mod, why). In order, each routed op is tried with the ones kept so
    far; what is refused without any of them isn't their doing. ``replay``
    gives the refusals of an op log on a fresh copy."""
    def ident(op: dict) -> tuple[int, int]:
        return int(op.get("mod_id", -1)), int(op.get("seq", 0))
    routed = [ident(op) for op in ops if op.get("dlc")]
    names = {ident(op): str(op.get("mod_name", "")) for op in ops}

    def shared(kept: set[tuple[int, int]]) -> dict[tuple[int, int], str]:
        return {(m, s): w for m, s, _k, w in replay(
            [op for op in ops if not op.get("dlc") or ident(op) in kept])
            if m is not None and (m, s) not in routed}
    alone = shared(set())
    kept: set[tuple[int, int]] = set()
    out: dict[tuple[int, int], tuple[str, str]] = {}
    for at in routed:
        new = {i: w for i, w in shared(kept | {at}).items() if i not in alone}
        if new:
            other, why = next(iter(new.items()))
            out[at] = names[other], why
        else:
            kept.add(at)
    return out


def _left_out_notes(left_out: list[tuple[str, tuple, str, list[str]]]
                    ) -> list[str]:
    """One note per mod for the checks of the game its conditions leave
    out: each check, on how many conditions, and where."""
    per: dict[str, dict[str, list[str]]] = {}
    conds: dict[str, int] = {}
    for mod, _place, entry, checks in left_out:
        conds[mod] = conds.get(mod, 0) + 1
        for c in checks:
            per.setdefault(mod, {}).setdefault(c, []).append(entry)
    out = []
    for mod, checks in per.items():
        same: dict[tuple[str, ...], list[str]] = {}
        for c, at in checks.items():
            same.setdefault(tuple(at), []).append(c)
        said = []
        for at, cs in same.items():
            more = f" and {len(at) - 3} more" if len(at) > 3 else ""
            said.append(f"{', '.join(cs)} (in {', '.join(at[:3])}{more})")
        out.append(
            f"'{mod}': {conds[mod]} condition(s) it changes leave out checks "
            f"the game makes there: {'; '.join(said)}. The mod may mean "
            f"that; if it was made for an older game version, look for a "
            f"newer one")
    return out


def _with_dlc_items(item_keys: Callable[[], set[int] | None] | None
                    ) -> Callable[[], set[int] | None] | None:
    """``item_keys`` with the items only a DLC copy holds. Every new drop
    asks for them, so one answer is kept for as long as ``item_keys``
    gives the same set."""
    if item_keys is None:
        return None
    dlc_only = getattr(item_keys, "dlc_only", None) or (lambda: set())
    last: list[set[int]] = []

    def items() -> set[int] | None:
        base = item_keys()
        if base is None:
            return None
        if not last or last[0] is not base:
            last[:] = [base, base | dlc_only()]
        return last[1]
    return items


def _check_routes(stem: str, body: bytes, header: bytes, res: TableResult,
                  game: str, dlc_copies, item_keys, failed=None,
                  guard: dict | None = None) -> dict[tuple, str]:
    """The intents of ``res`` that its DLC copies can't take, with the
    reason (``_Matches.ident`` -> why): the op log (the base's ops and the
    routed ones) is replayed on every DLC copy that holds one of the
    records, as the Apply's DLC mirror does, with new store rows checked
    against the base and DLC items, and values naming a record whose add
    was refused (``failed``) refused there too, with the base build's
    live keys and catalog (``guard``, as ``build_table_207`` takes them).
    A routed intent that takes away what another one, made in both tables,
    is for goes first. When the routed ones all fit, a change made in both
    tables that a copy refuses goes too: the DLC's record is the one in
    play, so the change would do nothing there, and the mirror would
    refuse the whole Apply over it."""
    if dlc_copies is None or not res.ops:
        return {}
    routes = {(m, s, k): why for m, s, k, why in res.routes}
    matches = (guard or {}).get("matches") or _Matches(
        stem, body, header, game, dlc_copies)

    def drop(bad: dict[tuple[int, int, int], str]) -> dict[tuple, str]:
        out: dict[tuple, str] = {}
        for (m, s, k), why in bad.items():
            out.setdefault(matches.ident(m, s, k, (m, s, k) in routes), why)
        return out
    rg = {k: v for k, v in (guard or {}).items()
          if k in ("live_in", "live_any", "layouts", "new_in")}
    try:
        copies = matches.copies()
    except Exception as exc:  # noqa: BLE001 - unreadable: refuse the routes
        copies, err = [], f"CDUMM can't read them ({exc})"
    else:
        err = "there is none"
    if not copies:
        return drop({i: f"{why}, but the DLC copies of {stem} can't be "
                        f"written: {err}" for i, why in routes.items()})
    items = _with_dlc_items(item_keys)
    #: (mod id, seq, record key) -> why, of the routed ones and of those
    #: made in both tables
    bad: dict[tuple[int, int, int], str] = {}
    both: dict[tuple[int, int, int], str] = {}
    held: set[int] = set()
    for name, db, dh in copies:
        lz, why = matches.open(name, db, dh)
        if lz is None:
            for i, w in routes.items():
                bad.setdefault(i, f"{w}, but {why}")
            continue
        here = {k for k, ops in res.ops.items()
                if lz.table.has(k) or adds_to(ops, name)}
        if not here:
            continue
        keys = {k for _m, _s, k in routes if k in here}
        held |= keys
        refused: list[tuple] = []
        checks: list[tuple] = []
        said: list[str] = []
        texts: dict[tuple[int, int, int | None], list[list]] = {}
        sums: list[str] = []
        stars: dict[tuple[int, int, int], _Star] = {}
        parts: list[tuple[BatchIntent, str]] = []
        replay_on(lz, res.ops, game, item_keys=items, refused_out=refused,
                  lost_told=res.lost_told, checks_out=checks, said_out=said,
                  stars_out=stars, parts_out=parts, failed=failed,
                  sums_out=sums, texts_out=texts, **rg)
        res.notes += [n for n in sums if n not in res.notes]
        for i, st in stars.items():
            had = res.dlc_stars.get(i)
            if had is None or not had.picked:
                res.dlc_stars[i] = st
        have = {(bi.mod_id, bi.seq, w) for bi, w in res.refused}
        res.refused += [
            (bi, f"on {lz.stem}, the DLC's own copy of the table: {w}")
            for bi, w in parts if (bi.mod_id, bi.seq, w) not in have]
        words = (guard or {}).get("words")
        cant = f"{lz.stem}, the DLC's own copy of the table, can't take it: "
        for (m, s, k), got in texts.items():
            # The words that stand in this copy: of the changes made here
            # only, and of those another change took the place of in the
            # base table.
            routed = (m, s, k) in routes
            for op in res.ops.get(k, ()):
                if (int(op["mod_id"]), int(op["seq"])) != (m, s) \
                        or bool(op.get("dlc")) != routed:
                    continue
                have = list(op.get(TEXTS_KEY) or ())
                for cat, idx, text in got:
                    if [cat, idx, text] in have:
                        continue
                    have.append([cat, idx, text])
                    w = words(m, cat, idx, text) if words else \
                        "the words can't go to the string tables here"
                    if w and routed:
                        bad.setdefault((m, s, k), w)
                    elif w:
                        both.setdefault((m, s, k), cant + w)
                op[TEXTS_KEY] = have
                break
        if keys:
            # what the base build didn't say already
            res.notes += [n for n in said if n not in res.notes]
            have = {c[:2] for c in res.left_out}
            res.left_out += [c for c in checks if c[:2] not in have]
        clash: set[int] = set()
        for mid, seq, key, w in refused:
            if mid is None and key is not None:
                # a table rule of the record: the routed intents that
                # break it, found one by one, else any
                for every in (False, True):
                    culprits = _route_culprits(
                        functools.partial(matches.open, name, db, dh),
                        res.ops.get(key, []), key, game, items, failed, rg,
                        every=every, log=res.ops)
                    for m, s in culprits:
                        if (m, s, key) in routes:
                            bad.setdefault((m, s, key), (
                                f"{routes[(m, s, key)]}, but on {lz.stem}: "
                                f"{w}"))
                        else:
                            both.setdefault((m, s, key), cant + w)
                    if culprits:
                        break
                continue
            if mid is not None and (mid, seq, key) not in routes:
                clash.add(key)
                both.setdefault((mid, seq, key), cant + w)
            for i in (routes if mid is None else
                      {(mid, seq, key)} & routes.keys()):
                bad.setdefault(i, f"{routes[i]}, but on {lz.stem}: {w}")
        for key in sorted(clash & keys):
            def replay(ops: list[dict], key: int = key,
                       name: str = name, db: bytes = db, dh: bytes = dh
                       ) -> list[tuple]:
                fresh, _why = matches.open(name, db, dh)
                got: list[tuple] = []
                if fresh is not None:
                    replay_on(fresh, {key: ops}, game, item_keys=items,
                              refused_out=got, failed=failed, log=res.ops,
                              **rg)
                return got
            for (m, s), (who, w) in _routes_in_the_way(res.ops[key],
                                                       replay).items():
                bad.setdefault((m, s, key), (
                    f"{routes[(m, s, key)]}, and it gets in the way of a "
                    f"change '{who}' makes in both tables ({w})"))
    for (m, s, k), w in routes.items():
        if k not in held:
            bad.setdefault((m, s, k), f"{w}, but no DLC copy of {stem} CDUMM "
                                      f"can write holds record {k}")
    return drop(bad or both)


def raw_mirror_refusals(stem: str, body: bytes, header: bytes,
                        res: TableResult,
                        copies: Iterable[tuple[str, bytes, bytes]],
                        game: str, *, item_keys=None, failed=None,
                        guard: dict | None = None
                        ) -> dict[tuple[int, int], str]:
    """The translated byte patches (``{"$raw": ...}`` sets) of ``res``
    that a DLC copy of the table can't take, with the reason: (mod id,
    seq) -> why. A DLC copy's record replaces the base one, so an edit
    the copy can't take would be shadowed there, and the Apply's DLC
    mirror refuses the whole Apply over it. The op log of the records
    those edits touch is replayed on every copy that holds one, as the
    mirror does; an edit whose ``old`` bytes the copy doesn't hold is
    never written there. A copy that doesn't open is left for the mirror
    to refuse."""
    from cdumm.engine.table_lazy_206 import open_lazy_dlc

    def raws(ops: list[dict]) -> list[tuple[int, int]]:
        return [(int(o["mod_id"]), int(o["seq"])) for o in ops
                if is_raw(o["intent"].get("new"))]
    todo = {k: ops for k, ops in res.ops.items() if raws(ops)}
    bad: dict[tuple[int, int], str] = {}
    if not todo:
        return bad
    rg = {k: v for k, v in (guard or {}).items()
          if k in ("live_in", "live_any", "layouts", "new_in")}
    items = _with_dlc_items(item_keys)
    for name, db, dh in copies:
        lz, _why = open_lazy_dlc(stem, name, db, dh, body, header)
        if lz is None:
            continue
        here = {k: ops for k, ops in todo.items()
                if lz.table.has(k) or adds_to(ops, name)}
        if not here:
            continue
        got: list[tuple] = []
        replay_on(lz, here, game, item_keys=items, refused_out=got,
                  failed=failed, log=res.ops, **rg)
        for mid, seq, key, why in got:
            if mid is None:     # a rule of the record, or of the table
                ids = [i for k, ops in here.items() if key in (k, None)
                       for i in raws(ops)]
            else:
                ids = [i for i in raws(here[key]) if i == (mid, seq)]
            for i in ids:
                bad.setdefault(i, f"{lz.stem}, the DLC's own copy of the "
                                  f"table, can't take it: {why}")
    return bad


#: Why a translated edit goes when another of its mod's to the record does.
RAW_SIBLING_WHY = ("left out with another refused change of the mod to the "
                   "same record, so the record isn't half-changed")


def build_whole_records(batch: list[BatchIntent], raw: set[tuple[int, int]],
                        build: Callable[[list[BatchIntent]], TableResult],
                        mirror: Callable[[TableResult],
                                         dict[tuple[int, int], str]]
                        ) -> TableResult:
    """``build(batch)`` where each mod's translated byte patches (``raw``:
    their (mod id, seq)) to one record are applied together or not at
    all, whatever refuses one: the batch (another mod's value, a removed
    element, a record whose add was refused, a table rule), or ``mirror``
    (a DLC copy that can't take it). The table is built again without
    what goes with a refused one; the seqs stay, so what the Apply keeps
    per intent (``ref_hits``) still names it.

    Leaving edits out can make a refused one fit after all: its record
    gets one try with all its edits back (what stood in the way may have
    been another mod's edit that is gone too), and is then left out
    whole, never in part."""
    recs: dict[tuple[int, int], list[BatchIntent]] = {}
    for bi in batch:
        if (bi.mod_id, bi.seq) in raw:
            recs.setdefault((bi.mod_id, bi.intent.key), []).append(bi)
    out: dict[tuple[int, int], tuple[BatchIntent, str]] = {}
    #: record -> why its refused edits were, when its others were left out
    first: dict[tuple[int, int], dict[tuple[int, int], str]] = {}
    hits: dict[tuple[int, int], tuple] = {}
    retried: set[tuple[int, int]] = set()

    def ident(bi: BatchIntent) -> tuple[int, int]:
        return bi.mod_id, bi.seq
    while True:
        res = build([bi for bi in batch if ident(bi) not in out])
        if not recs:
            return res
        bad = {ident(bi): why for bi, why in res.refused}
        dlc = mirror(res)
        changed = False
        for rec, bis in recs.items():
            here = [bi for bi in bis if ident(bi) not in out]
            ok = [bi for bi in here if ident(bi) not in bad]
            if any(ident(bi) in dlc for bi in here):
                for bi in bis:
                    i = ident(bi)
                    if i in dlc or i in bad:
                        out[i] = (bi, dlc.get(i) or bad[i])
                    else:
                        out.setdefault(i, (bi, RAW_SIBLING_WHY))
            elif ok and len(ok) < len(here):
                first[rec] = {ident(bi): bad[ident(bi)] for bi in here
                              if ident(bi) in bad}
                for i in first[rec]:
                    if i in res.ref_hits:
                        hits[i] = (res.ref_hits[i], res.ref_ctx.get(i))
                for bi in ok:
                    out[ident(bi)] = (bi, RAW_SIBLING_WHY)
            elif ok and len(here) < len(bis):
                if rec not in retried:
                    retried.add(rec)
                    for bi in bis:
                        out.pop(ident(bi), None)
                else:
                    for bi in ok:
                        out[ident(bi)] = (bi, first[rec][ident(bi)])
            else:
                continue
            changed = True
        if not changed:
            break
    res.refused = list(res.refused) + list(out.values())
    for i, (hit, ctx) in hits.items():
        if i in out and i not in res.ref_hits:
            res.ref_hits[i] = hit
            if ctx is not None:
                res.ref_ctx[i] = ctx
    return res


# ── import ──────────────────────────────────────────────────────────────


def dry_run(target: str, body: bytes, header: bytes,
            intents: list[Format3Intent], *, game: str = "",
            dlc_keys: Callable[[], set[int]] | None = None,
            dlc_copies: Callable[[], list[tuple[str, bytes, bytes]]]
            | None = None,
            item_keys: Callable[[], set[int] | None] | None = None,
            words: Callable[[int, int, int, str], str | None] | None = None,
            ) -> tuple[Format3Validation, TableResult]:
    """One mod's intents through the engine, nothing kept: supported =
    applied (routed to the DLC copies included), skipped = refused with
    the reason. ``item_keys``, ``words``: as for ``build_table_207``. A
    value that has to be a key of another table is taken as one, and
    ``names_keys`` says there is such a value: only the whole mod's check
    knows the other tables."""
    out = Format3Validation()

    def _live_in(_stem: str, _key: int) -> bool:
        out.names_keys = True
        return True
    label = game or F.game_label(policy=F.policy_for(
        target.rsplit("/", 1)[-1].split(".", 1)[0], body, header))
    raw_why = (f"{label}: {{\"$raw\": ...}} is CDUMM's internal form for "
               f"translated byte patches, not a Format 3 value")
    for it in intents:
        if uses_raw(it):
            out.skipped.append((it, raw_why))
    intents = [it for it in intents if not uses_raw(it)]
    batch = [BatchIntent(0, "this mod", i, it) for i, it in enumerate(intents)]
    res = build_table_207(target, body, header, batch, game=game,
                          item_keys=item_keys, dlc_keys=dlc_keys,
                          dlc_copies=dlc_copies, words=words,
                          live_in=_live_in)
    refused_seqs = {bi.seq for bi, _w in res.refused}
    for bi, why in res.refused:
        out.skipped.append((batch[bi.seq].intent, f"{label}: {why}"))
    for bi in batch:
        if bi.seq not in refused_seqs:
            out.supported.append(bi.intent)
    return out, res
