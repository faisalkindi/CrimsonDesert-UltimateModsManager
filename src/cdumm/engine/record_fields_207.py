"""A new record built from its complete field list (``format3_207``).

DMM's exports give a ``new_record`` whole: ``template`` names every field
of the record, its ``key`` being the new record's own. No record of the
game is copied, so nothing but the template and the game's own table can
say whether the record is right. What this module adds to the engine's
usual checks:

* ``rules_for``: what every record of the table holds true of its key and
  name, measured on the installed game's own table, whichever table it is
  (no list of tables): the key is the hash of the name or of a text field,
  or equals a field; the name equals a field; no record has a name; the
  records lie in the order of their keys. A new record has to follow each.
  A table whose keys can't be explained takes no such record;
* ``constant_fields``: the top-level fields that hold one value on every
  record, the only ones a template may leave out;
* ``strict_kind``: what the game's values say a field with no declared
  number type is, with no benefit of the doubt;
* ``Readback``: reads the built record back name by name, compares every
  value with the one given, and lists what no name covered.
"""
from __future__ import annotations

import math
import re
import struct
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from cdumm.archive.hashlittle import hashlittle
from cdumm.engine import format3_206 as F
from cdumm.engine import format3_207_catalog as CAT
from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N
from cdumm.semantic import pabgb_types
from cdumm.semantic.record_header import IndexEntry
from cdumm.semantic.table_frame import ORDINAL_SIZE

__all__ = ["MIN_CONSTANT", "MIN_RECORDS", "MIN_SORTED", "Readback", "Rules",
           "as_json", "constant_fields", "not_finite", "rules_for",
           "strict_kind"]

SEED = 0xC5EDE
#: fewer records than this can't show what rule a table's keys follow
MIN_RECORDS = 5
#: ... nor that a field always holds one value
MIN_CONSTANT = 20
#: ... nor that the records lie in key order on purpose
MIN_SORTED = 10
#: a 4-byte key from here on looks like a hash: the keys the game counts
#: up are far below it
SCATTERED = 1 << 27

_INT_FMT = {"u8": "<B", "u16": "<H", "u32": "<I", "u64": "<Q",
            "i8": "<b", "i16": "<h", "i32": "<i", "i64": "<q",
            "f32": "<f", "f64": "<d"}


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _text(b: bytes) -> str:
    return b.decode("utf-8", "replace")


def _stem_of(text: bytes) -> bytes:
    """``a/b/c.pac`` -> ``c``."""
    return text.rsplit(b"/", 1)[-1].rsplit(b".", 1)[0]


#: the table whose every record has the hash of its mesh file as its key
#: and the mesh file's name as its name (1,703 of 1,703 on game 2.07.03).
#: No table names a record of it: the game finds it by the mesh alone
MESH_NAMED = "partprefabdyeslotinfo"


def by_mesh(key: int, name: str | None, mesh: Any) -> tuple[int, str | None]:
    """The key and the name the game needs for a new ``MESH_NAMED``
    record of ``mesh``. One of the two has to be right already: that says
    the mesh is the one the mod means, so the other is put right. With
    neither right (or no mesh file) both come back as given."""
    if not isinstance(mesh, str) or not mesh.endswith(".pac"):
        return key, name
    try:
        text = mesh.encode("utf-8")
    except UnicodeEncodeError:
        return key, name
    right, stem = hashlittle(text, SEED), _stem_of(text).decode("utf-8")
    return (right, stem) if key == right or name == stem else (key, name)


# ── the table's own rules ───────────────────────────────────────────────


@dataclass
class Rules:
    """What every record of one game table holds true of its key and name
    (``rules_for``)."""

    stem: str
    records: int
    #: why the table takes no record built from its fields, or ""
    refusal: str = ""
    #: ("name", "lower" | "exact"), ("text", field), ("field", field),
    #: ("string", field): how the key follows
    key: list[tuple[str, str]] = field(default_factory=list)
    #: ("equal" | "stem", field): how the name follows
    name: list[tuple[str, str]] = field(default_factory=list)
    #: no record of the table has a name
    nameless: bool = False
    #: the records lie in the order of their keys
    ordered: bool = False

    def name_from(self, texts: dict[str, Any]) -> str | None:
        """The name the game's records with these fields (layout name ->
        value) would have, or None when no field gives it."""
        for how, fld in self.name:
            v = texts.get(fld)
            if isinstance(v, str) and v:
                return _stem_of(v.encode("utf-8")).decode("utf-8") \
                    if how == "stem" else v
        return None

    def broken(self, key: int, name: bytes, tree: C.Node,
               own_name: bool = False) -> str | None:
        """Why the game would not have a record ``key`` called ``name``
        with these fields, or None. ``own_name``: the name its fields give
        it is another record's, so it has one of its own."""
        what = f"a {self.stem} record"
        if self.nameless and name:
            return (f"the record's name must be '', as the game's records "
                    f"of {self.stem} have none, not {_text(name)!r}")
        for how, fld in self.key:
            if how == "name":
                if not name:
                    # (a table whose records needn't have one)
                    continue
                want = hashlittle(name.lower() if fld == "lower" else name,
                                  SEED)
                of = "name" + (" in small letters" if fld == "lower" else "")
                said = _text(name)
            elif how == "text":
                text = bytes(tree.child(fld).value)
                want = hashlittle(text, SEED) if text else None
                of, said = fld.lstrip("_"), _text(text)
            elif how == "string":
                want = int(tree.child(fld).children[1].value) >> 32
                if want != key:
                    return (f"the key of {what} is the upper half of its "
                            f"{fld}'s index, which is {want}, and the mod "
                            f"gives {key}")
                continue
            else:
                want = int(tree.child(fld).value)
                if want != key:
                    return (f"the key of {what} is the value of its {fld}, "
                            f"which is {want}, and the mod gives {key}")
                continue
            if want != key:
                return (f"the key of {what} is the hash of its {of}, which "
                        f"is {want} for {said!r}, and the mod gives {key}; "
                        f"the game would never find the record")
        for how, fld in () if own_name else self.name:
            text = bytes(tree.child(fld).value)
            must = _stem_of(text) if how == "stem" else text
            if name != must:
                return (f"the record's name must be {_text(must)!r}, as the "
                        f"game's records are named, not {_text(name)!r}")
        return None


_RULES: dict[tuple[str, str], Rules] = {}
#: fields that hold one value on every record of the base table and other
#: values in the game's own DLC copy of it: not constants
VARIES_IN_DLC: dict[str, frozenset[str]] = {
    "characterinfo": frozenset({
        "_campGuestData", "_shipStationDataList", "_managementBuffData"}),
    "fieldreviveinfo": frozenset({
        "_regionHeight", "_regionInfoList",
        "_exceptGamePlayTriggerInfoList",
        "_exceptLevelGimmickSceneObjectInfoList"}),
    "gameplaytrigger": frozenset({
        "_factionManagementInfo", "_tagList", "_gameExpression"}),
    "gimmickinfo": frozenset({
        "_managementStatDataList", "_attackByCollisionInfoListKey",
        "_isAttackByCollisionKeyFrame", "_isAttackByCollisionDocking",
        "_useCollisionShapeForBuoyancy"}),
    "globalgameevent": frozenset({
        "_globalGameEventName", "_durationTime"}),
    "globalstagesequencerinfo": frozenset({
        "_ignorePlayerState", "_useTemporalUniqueCharacter",
        "_gameEventExecuteData"}),
    "housingobjectinfo": frozenset({
        "_housingObjectBatchType", "_roofType", "_isFence", "_isDummy",
        "_isOpenBoundaryWall", "_curvedWallRadiusMeter",
        "_bridgeForwardAxis", "_placementPaddingQuarterMeter",
        "_wallpaperResourcePath", "_wallpaperPhysicsMaterialName",
        "_bridgePrefabPath"}),
    "iteminfo": frozenset({
        "_soundNameOnMaxCharged", "_soundSocketNameOnMaxCharged",
        "_factionManagementData"}),
    "levelgimmicksceneobjectinfo": frozenset({
        "_conditionOptionDataList", "_isSaveSearch",
        "_saveSearchGimmickInfo"}),
    "minigamedatainfo": frozenset({
        "_recoveryHP", "_completeMissionInfo", "_difficultyBuffInfo",
        "_uiTextureName", "_tag", "_difficultyBuffLevelList", "_name#2"}),
    "questinfo": frozenset({
        "_isSave"}),
    "stageinfo": frozenset({
        "_fieldInfo", "_relayBattle", "_dynamicStageUpdateOnlyOnMove",
        "_keepActorAfterStageClosed"}),
    "terrainregionautospawninfo": frozenset({
        "_spawnAtFlatPlace", "_autoSpawnVoxelLevelType",
        "_spawnablePhysicsMaterialList"}),
}
#: tables whose base records lie in key order and those of their DLC copy
#: don't, so the game doesn't need the order
UNORDERED_IN_DLC = frozenset({"globalgameeventgroup", "itemuseinfo", "npcinfo"})

_CONST: dict[tuple[str, str, int], bytes | None] = {}
_LOCK = threading.Lock()


def _table_id(lazy: Any) -> tuple[str, str]:
    return (lazy.stem, lazy.pinned.sha256)


def rules_for(lazy: Any) -> Rules:
    """The rules of ``lazy``'s table (kept per table bytes), measured, as
    everything here is, on the records of the game's own bytes
    (``frame.entries``): ``table.records`` is what the Apply has made of
    them so far, without those a mod deletes."""
    tid = _table_id(lazy)
    got = _RULES.get(tid)
    if got is None:
        got = _measure(lazy)
        with _LOCK:
            _RULES[tid] = got
    return got


def _measure(lazy: Any) -> Rules:
    T = lazy.table
    stem = lazy.stem.split(".", 1)[0]
    recs = T.frame.entries
    n = len(recs)
    out = Rules(stem, n)
    ks = T.frame.key_size
    if n < MIN_RECORDS:
        out.refusal = (f"the game's table holds {n} record(s), too few to "
                       f"show how its records are made")
        return out
    if ks > 4:
        out.refusal = (f"the keys of this table are {ks} bytes and hold "
                       f"several values together, and what each of them is "
                       f"isn't proven")
        return out
    keys = [r.key for r in recs]
    out.ordered = n >= MIN_SORTED and keys == sorted(keys) \
        and lazy.stem not in UNORDERED_IN_DLC
    named = [r for r in recs if r.name]
    out.nameless = not named
    if len(named) >= MIN_RECORDS:
        for how in ("lower", "exact"):
            if all(r.key == hashlittle(
                    r.name.lower() if how == "lower" else r.name, SEED)
                    for r in named):
                out.key.append(("name", how))
    by_name = bool(out.key) and len(named) == n
    # The fields every record agrees with so far; a field drops out at the
    # first record that disagrees, so most tables are left after a few.
    key_f: list[tuple[str, int]] = []
    name_f: list[tuple[str, int]] = []
    for i, (_name, desc) in enumerate(T.fields):
        k = C._plan(desc)[0]
        if k == C.CSTRING:
            key_f.append(("text", i))
            if len(named) == n:
                name_f += [("equal", i), ("stem", i)]
        elif k == C.INT:
            key_f.append(("field", i))
        elif N._bare(desc) == "LocalizableString":
            key_f.append(("string", i))
    for r in recs:
        if not key_f and not name_f:
            break
        cache = {i: C.decode_value(T.fields[i][1], T.body[off:off + size])
                 for i, off, size in _spans(
                     T, r, {i for _h, i in key_f} | {i for _h, i in name_f})}

        def key_ok(how: str, i: int, r: IndexEntry = r,
                   cache: dict = cache) -> bool:
            f = cache[i]
            if how == "field":
                return int(f.value) == r.key
            if how == "string":
                return int(f.children[1].value) >> 32 == r.key
            return bool(f.value) and hashlittle(bytes(f.value),
                                                SEED) == r.key

        def name_ok(how: str, i: int, r: IndexEntry = r,
                    cache: dict = cache) -> bool:
            t = bytes(cache[i].value)
            return (_stem_of(t) if how == "stem" else t) == r.name
        key_f = [x for x in key_f if key_ok(*x)]
        name_f = [x for x in name_f if name_ok(*x)]
    names = [f for f, _d in T.fields]
    whole = [(how, names[i]) for how, i in key_f if how != "string"]
    out.key += whole
    scattered = ks == 4 and 2 * sum(k >= SCATTERED for k in keys) > n
    if scattered and not by_name and not whole:
        # a string's index holds its record's key in most tables; it is
        # taken as the key's rule only where the key needs one
        out.key += [(how, names[i]) for how, i in key_f if how == "string"]
        if not any(h == "string" for h, _i in key_f):
            out.refusal = (f"the keys of its {n} records look like hashes, "
                           f"and what they are the hash of isn't known")
    equal = [("equal", names[i]) for how, i in name_f if how == "equal"]
    out.name = equal or [("stem", names[i]) for how, i in name_f
                         if how == "stem"]
    return out


def _spans(T: C.Table, rec: IndexEntry, want: Iterable[int]
           ) -> list[tuple[int, int, int]]:
    """(index, offset, size) of the top-level fields ``want`` of a record
    of the game, in one walk."""
    want = set(want)
    p, end = rec.offset + T.frame.key_size + ORDINAL_SIZE, \
        rec.offset + rec.size
    out = []
    for i in range(max(want, default=-1) + 1):
        n = pabgb_types.consume_bytes(T.fields[i][1], T.body, p, end)
        if n is None:
            raise C.CodecError(f"{T.name}: record {rec.key} doesn't walk")
        if i in want:
            out.append((i, p, n))
        p += n
    return out


def constant_fields(lazy: Any, idxs: list[int]) -> dict[int, C.Node]:
    """Of the top-level fields ``idxs``, those that hold one value on
    every one of the game's records (at least ``MIN_CONSTANT``), each with
    that value."""
    T = lazy.table
    recs = T.frame.entries
    if len(recs) < MIN_CONSTANT:
        return {}
    sid = _table_id(lazy)
    out: dict[int, C.Node] = {}
    varies = VARIES_IN_DLC.get(lazy.stem, ())
    names = lazy.field_names()
    idxs = [i for i in idxs if names[i] not in varies]
    ask = {i for i in idxs if (*sid, i) not in _CONST}
    first: dict[int, bytes | None] = {}
    alive = set(ask)
    for r in recs:
        if not alive:
            break
        for i, off, size in _spans(T, r, alive):
            raw = T.body[off:off + size]
            if first.setdefault(i, raw) != raw:
                first[i] = None
                alive.discard(i)
    with _LOCK:
        for i in ask:
            _CONST[(*sid, i)] = first.get(i)
    for i in idxs:
        raw = _CONST[(*sid, i)]
        if raw is not None:
            out[i] = C.decode_value(T.fields[i][1], raw)
    return out


# ── number types ────────────────────────────────────────────────────────

#: words in a field's name that say it holds a hash, a name or a key ...
_NOT_FLOAT = frozenset({"hash", "string", "name", "path", "key", "tag",
                        "id", "lookup"})
#: ... and words that say so at its end (``_allyGroupInfo``, not
#: ``_physicsContactEventDeltaVelocityThreashold``)
_NOT_FLOAT_LAST = frozenset({"icon", "info", "group", "event", "list"})


def _names_a_key(path: str) -> bool:
    for part in re.split(r"[.\[\]]+", path):
        words = [w.lower() for w in re.findall(
            r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])", part)]
        if words and (_NOT_FLOAT & set(words)
                      or (len(words) > 1 and words[-1] in _NOT_FLOAT_LAST
                          and (words[-1] != "list"
                               or words[-2] in _NOT_FLOAT_LAST))):
            return True
    return False


def _path(node: C.Node, root: C.Node) -> str:
    parts: list[str] = []
    n = node
    while n is not root:
        p = n.parent
        i = next(j for j, c in enumerate(p.children) if c is n)
        parts.append(f"[{i}]" if p.kind in (C.LIST, C.ARRAY)
                     else f".{p.names[i]}")
        n = p
    return "".join(reversed(parts)).lstrip(".")


#: table -> place -> [values that aren't 0 or all ones, those that read as
#: floats (the count ``Table.float_share`` makes), those that read
#: as two float32s and not as a double], for every place at once
_SHARES: dict[tuple[str, str], dict[tuple, list[int]]] = {}


def _shares(lazy: Any) -> dict[tuple, list[int]]:
    """``float_share`` of every 4- and 8-byte whole number of the game's
    table (a record given whole has most of them, and one pass over the
    table costs about what one field does)."""
    tid = _table_id(lazy)
    got = _SHARES.get(tid)
    if got is not None:
        return got
    T = lazy.table
    out: dict[tuple, list[int]] = {}

    def walk(n: C.Node, at: tuple) -> None:
        ch = n.children
        if ch is None:
            if n.kind != C.INT or n.plan[2] not in (4, 8):
                return
            raw = n.buf[n.start:n.end]
            if raw != bytes(len(raw)) and raw != b"\xff" * len(raw):
                c = out.setdefault(at, [0, 0, 0])
                c[0] += 1
                c[1] += F._value_looks_float(raw)
                c[2] += len(raw) == 8 and not F._looks_float(raw)
            return
        if n.kind in (C.LIST, C.ARRAY):
            for c in ch:
                walk(c, (*at, None))
            return
        last = len(ch) - 1 if n.kind == C.VARIANT \
            and len(ch) == len(n.plan[1]) else -1
        for i, c in enumerate(ch):
            walk(c, (*at, ("v", int(ch[0].value)) if i == last else i))
    head = T.frame.key_size + ORDINAL_SIZE
    for r in T.frame.entries:
        walk(C._decode_exact(C.RECORD_DESC, T._plan, T.body, r.offset + head,
                             r.offset + r.size), ())
    with _LOCK:
        _SHARES[tid] = out
    return out


def strict_kind(lazy: Any, layouts: str | None, key: int, node: C.Node
                ) -> str:
    """What a whole-number field with no declared type holds, by the
    game's own values at its place: ``"int"``, ``"float"`` (a float32),
    ``"floats"`` (two of them), ``"blind"`` (only 0 and all ones) or
    ``"unsure"``."""
    if node.kind != C.INT or node.plan[2] not in (4, 8):
        return "int"
    root = lazy.table.tree(key)
    seen, look, two = _shares(lazy).get(C._shape_of(node, root), (0, 0, 0))
    kind = F._kind(seen, look)
    if kind != "float":
        return kind
    path = _path(node, root)
    if 10 * look < 9 * seen:
        # a field of floats reads as floats on nearly every record
        return "int" if seen >= MIN_CONSTANT or _names_a_key(path) \
            else "unsure"
    ctx = CAT.ctx_of(node)
    entry = CAT.catalog_for(lazy.stem.split(".", 1)[0], layouts).get(
        ctx or "")
    if entry and not entry[0].startswith(CAT.LOOSE):
        return "int"            # every value there is a key of a table
    if _names_a_key(path):
        return "unsure"
    if node.plan[2] == 4:
        return "float"
    return "floats" if look == seen >= MIN_CONSTANT and 2 * two >= seen \
        else "unsure"


# ── a record as JSON, by the layout's names ─────────────────────────────


class NotJson(ValueError):
    """A value of a record that no template can give."""


def as_json(node: C.Node, kind: Any) -> Any:
    """``node`` as the JSON value a template gives for it, spelled with
    the layout's names. ``kind(node)`` is ``strict_kind`` of a number.
    ``NotJson`` for a value a template can't give."""
    k = node.kind
    if k == C.INT:
        v = int(node.value)
        w = node.plan[2]
        if w not in (4, 8) or v == 0:
            return v
        got = kind(node)
        ones = (1 << (8 * w)) - 1
        if got != "int" and v in (-1, ones):
            return ones
        if got in ("float", "floats"):
            fs = struct.unpack(f"<{w // 4}f", node.encode())
            if not all(map(math.isfinite, fs)):
                raise NotJson("a number that isn't finite")
            return fs[0] if got == "float" else list(fs)
        if got == "blind" and v not in (-1, ones):
            raise NotJson("a number of unknown type")
        if got == "unsure":
            raise NotJson("a number of unknown type")
        return v
    if k == C.FLOAT:
        return node.value
    if k == C.BYTES:
        return bytes(node.value).hex()
    if k == C.CSTRING:
        try:
            return bytes(node.value).decode("utf-8")
        except UnicodeDecodeError:
            raise NotJson("a text that isn't UTF-8") from None
    if k == C.OPT:
        return as_json(node.children[1], kind) \
            if len(node.children) > 1 else None
    if k in (C.LIST, C.ARRAY):
        return [as_json(c, kind) for c in node.children]
    if k == C.STRUCT and N._bare(node.desc) == "cond.logic":
        var = node.children[0]
        if var.kind == C.VARIANT and int(var.children[0].value) == 0:
            return None
        raise NotJson("a condition")
    if k == C.VARIANT:
        return {nm: int(c.value) if i == 0 else as_json(c, kind)
                for i, (nm, c) in enumerate(zip(node.names, node.children))}
    if k == C.STRUCT:
        return {nm: as_json(c, kind)
                for nm, c in zip(node.names, node.children)}
    raise NotJson(f"a {node.kind_name}")


# ── reading the record back ─────────────────────────────────────────────


def not_finite(v: Any, where: str = "") -> str | None:
    """The place of the first infinity or NaN in the JSON value ``v``, or
    None."""
    if isinstance(v, float) and not math.isfinite(v):
        return f"{where} ({v})"
    parts = v.items() if isinstance(v, dict) else \
        enumerate(v) if isinstance(v, list) else ()
    for k, x in parts:
        at = f"{where}[{k}]" if isinstance(v, list) else \
            f"{where}.{k}" if where else str(k)
        got = not_finite(x, at)
        if got:
            return got
    return None


class Mismatch(ValueError):
    """The built record doesn't hold what the template gives."""


class Readback:
    """Compares a built record (decoded from its own bytes) with the
    template it was built from, name by name, and tracks which bytes a
    name gave. It has its own reading of every value form, so a value the
    engine dropped, defaulted or changed on the way shows here."""

    def __init__(self, run: Any, key: int, tree: C.Node) -> None:
        self.run, self.key, self.tree = run, key, tree
        #: id(leaf) -> the bytes given, or None for all of them
        self.seen: dict[int, set[int] | None] = {}

    # -- names ----------------------------------------------------------

    def _resolve(self, node: C.Node, shape: str, name: str) -> N.Resolved:
        lz = self.run.lazy
        return N.resolve_in(cls=lz.cls, build=lz.layout, node=node,
                            shape=shape, path=name)

    def field(self, name: str, v: Any) -> None:
        """Compare top-level ``name``, given as ``v``."""
        lz = self.run.lazy
        try:
            r = N.resolve(cls=lz.cls, build=lz.layout, game=self.run.game,
                          stem=lz.stem, field_names=lz.field_names(),
                          tree=self.tree, path=name)
        except N.NameRefused as exc:
            raise Mismatch(str(exc)) from None
        self.value(r.node, v, r, r.shape, name)

    def copied(self, i: int, node: C.Node) -> None:
        """Compare top-level field ``i`` with the game's own ``node``."""
        got = self.tree.children[i]
        if got.encode() != node.encode():
            raise self._differ(str(self.tree.names[i]), node.encode().hex(),
                               got.encode().hex())
        self._cover_all(got)

    # -- coverage -------------------------------------------------------

    def _cover(self, leaf: C.Node, off: int | None = None, n: int = 0
               ) -> None:
        got = self.seen.setdefault(id(leaf), set())
        if off is None:
            self.seen[id(leaf)] = None
        elif got is not None:
            got.update(range(off, off + n))
        # the optionals above it are there because it is
        p, c = leaf.parent, leaf
        while p is not None:
            if p.kind == C.OPT and c is not p.children[0]:
                self.seen[id(p.children[0])] = None
            p, c = p.parent, p

    def _cover_all(self, node: C.Node) -> None:
        self._cover(node)
        for c in node.children or ():
            self._cover_all(c)

    def missing(self) -> list[str]:
        """The parts of the record no name gave, each by the name a mod
        gives it where it has one."""
        out: list[str] = []
        cls = self.run.lazy.cls

        def walk(n: C.Node, path: str, shape: str, above: list) -> None:
            if n.kind in (C.LIST, C.ARRAY):
                if id(n) not in self.seen and not n.children:
                    out.append(self._said(n, path, above))
                for i, c in enumerate(n.children):
                    walk(c, f"{path}[{i}]", shape + "[]", above)
                return
            if n.children is None:
                got = self.seen.get(id(n), set())
                size = len(n.encode())
                if got is not None and size and len(got) < size:
                    out.append(self._said(n, path, above) if not got
                               else f"a part of {path}")
                return
            if path:
                above = [*above, (n, path, shape)]
            for nm, c in zip(n.names, n.children):
                same = n.kind == C.OPT or (n.kind == C.VARIANT
                                           and nm == "value")
                walk(c, f"{path}.{nm}" if path else nm,
                     shape if same else f"{shape}.{nm}", above)
        walk(self.tree, "", cls, [])
        return out

    def _said(self, leaf: C.Node, path: str, above: list) -> str:
        """A name a mod may give ``leaf`` or the
        value it is in, else its path."""
        lz = self.run.lazy
        for node, at, shape in above:
            names = N.member_names(lz.layout, lz.cls, shape, node)
            for name in sorted(names, key=lambda x: (-len(x), x)):
                try:
                    r = self._resolve(node, shape, name)
                except N.NameRefused:
                    continue
                n = leaf
                while n is not node and n is not r.node:
                    n = n.parent
                if n is not node and not r.positional \
                        and not r.write_refusal:
                    return f"{at}.{name}"
        return path

    # -- values ---------------------------------------------------------

    def _differ(self, where: str, given: Any, holds: Any) -> Mismatch:
        return Mismatch(f"{where} was given as {str(given)[:60]} and would "
                        f"be written as {str(holds)[:60]}")

    def _number(self, raw: bytes, v: Any, ntype: str | None,
                tf: str | None) -> bool:
        """Whether ``raw`` (little endian) reads as the given ``v``."""
        if tf == "empty_hash" and v == "":
            v = 0xEAC5E173
        if tf == "zero_flag":
            return isinstance(v, (int, float)) and v in (0, 1) \
                and bool(v) != any(raw)
        if tf == "disc_tag" and isinstance(v, str):
            v = int(v[4:]) if re.fullmatch(r"Disc\d+", v) else None
        if tf == "fixed24" and _is_int(v):
            v <<= 24
        if tf == "f32bits" and isinstance(v, float):
            return raw == struct.pack("<f", v)
        if isinstance(v, bool):
            return len(raw) == 1 and raw[0] == int(v)
        if ntype in ("f32", "f64"):
            return _num(v) and raw == struct.pack(_INT_FMT[ntype], v) \
                and (not _is_int(v)
                     or struct.unpack(_INT_FMT[ntype], raw)[0] == v)
        if isinstance(v, float):
            if v == 0 and math.copysign(1, v) > 0:
                return raw == bytes(len(raw))
            return len(raw) == 4 and raw == struct.pack("<f", v)
        if not _is_int(v):
            return False
        bits = 8 * len(raw)
        return -(1 << (bits - 1)) <= v < 1 << bits \
            and int.from_bytes(raw, "little") == v % (1 << bits)

    def value(self, node: C.Node, v: Any, r: N.Resolved | None, shape: str,
              where: str) -> None:
        k = node.kind
        ntype = r.ntype if r is not None else None
        tf = r.transform if r is not None else None
        if r is not None and r.view is not None:
            self._view(node, v, r, shape, where)
            return
        if k in (C.INT, C.BYTES) and isinstance(v, dict):
            self._parts(node, v, shape, where)
        elif k in (C.INT, C.FLOAT):
            raw = node.encode()
            if k == C.FLOAT:
                ok = _num(v) and raw == struct.pack(node.plan[1], v)
            elif isinstance(v, list):
                ok = len(raw) == 8 and len(v) == 2 and all(map(_num, v)) \
                    and raw == struct.pack("<2f", *v)
            else:
                ok = self._number(raw, v, ntype, tf)
            if not ok:
                raise self._differ(where, v, node.value)
            self._cover(node)
        elif k == C.BYTES:
            self._bytes(node, v, tf, where)
        elif k == C.CSTRING:
            if not isinstance(v, str) or bytes(node.value) != v.encode():
                raise self._differ(where, v, node.value)
            self._cover(node)
        elif k == C.OPT:
            self._cover(node.children[0])
            if (v is None) != (len(node.children) == 1):
                raise self._differ(where, v, "a value" if v is None
                                   else "none")
            if v is not None:
                self.value(node.children[1], v, None, shape, where)
        elif k in (C.LIST, C.ARRAY):
            if not isinstance(v, list) or len(v) != len(node.children):
                raise self._differ(where, v, f"{len(node.children)} "
                                             f"element(s)")
            self._cover(node)
            for i, (c, x) in enumerate(zip(node.children, v)):
                self.value(c, x, None, shape + "[]", f"{where}[{i}]")
        elif k == C.VARIANT and tf == "disc_tag":
            self.value(node.children[0], v, r, shape, where)
        elif k == C.STRUCT and N._bare(node.desc) == "cond.logic":
            var = node.children[0]
            if v not in (None, 0, 0xFFFFFFFF) or isinstance(v, bool) \
                    or int(var.children[0].value) != 0:
                raise self._differ(where, v, "a condition")
            self._cover_all(node)
        elif k == C.STRUCT and not isinstance(v, dict) \
                and len(node.children) == 1:
            sub = shape + ".v" if isinstance(v, list) else shape
            self.value(node.children[0], v, None, sub, where)
        elif k in (C.STRUCT, C.VARIANT) and isinstance(v, dict):
            for name, x in self.run._spread(node, shape, v).items():
                self._member(node, shape, v, name, x, f"{where}.{name}")
        else:
            raise self._differ(where, v, f"a {node.kind_name}")

    def _member(self, node: C.Node, shape: str, js: dict, name: str, v: Any,
                where: str) -> None:
        try:
            r = self._resolve(node, shape, name)
            if r.positional:
                raise N.NameRefused(f"{name!r} has no proven place")
        except N.NameRefused as exc:
            lz = self.run.lazy
            ent = N.member_entry(lz.layout, lz.cls, shape, node, name) or {}
            if ent.get("derived"):
                src, div = ent["derived"]
                if _is_int(v) and _is_int(js.get(src)) \
                        and v == js[src] // div:
                    return
            if ent.get("zero_ok") and _is_int(v) and v == 0:
                slots = ent.get("slots") or \
                    ([ent["path"]] if ent.get("path") else [])
                for s in slots:
                    c = node
                    for step in s.split("."):
                        c = c.child(step)
                    if c.children is None and not any(c.encode()):
                        self._cover(c)
                return
            raise Mismatch(str(exc)) from None
        self.value(r.node, v, r, r.shape, where)

    def _view(self, node: C.Node, v: Any, r: N.Resolved, shape: str,
              where: str) -> None:
        raw = node.encode()
        if isinstance(v, dict) and r.group:
            for name, x in v.items():
                sub = self._resolve(node, r.shape, name)
                self._view(node, x, sub, shape, f"{where}.{name}")
            return
        for w in r.group or (r.view,):
            part = raw[w.offset:w.offset + w.width]
            if not self._number(part, v, w.ntype, r.transform):
                raise self._differ(where, v, part.hex())
            self._cover(node, w.offset, w.width)

    def _bytes(self, node: C.Node, v: Any, tf: str | None, where: str
               ) -> None:
        raw = bytes(node.value)
        if isinstance(v, list) and tf in ("f32list", "u32list"):
            fmt = f"<{len(v)}{'f' if tf == 'f32list' else 'I'}"
            ok = raw == struct.pack(fmt, *v)
        else:
            ok = isinstance(v, str) and raw.hex() == re.sub(
                r"\s+", "", v).lower().removeprefix("0x")
        if not ok:
            raise self._differ(where, v, raw.hex())
        self._cover(node)

    def _parts(self, node: C.Node, v: dict, shape: str, where: str) -> None:
        """A fixed value given by the names of its parts."""
        for name, x in _flat(v).items():
            try:
                r = self._resolve(node, shape, name)
            except N.NameRefused as exc:
                raise Mismatch(str(exc)) from None
            self._view(node, x, r, shape, f"{where}.{name}")


def _flat(d: dict, pre: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in d.items():
        if isinstance(v, dict):
            out.update(_flat(v, f"{pre}{k}."))
        else:
            out[f"{pre}{k}"] = v
    return out
