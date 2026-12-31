"""JSON byte patches on game 2.06+ tables, translated into field edits.

A byte-patch mod (``{patches: [{game_file, changes: [{offset, original,
patched}]}]}``, v1; v2 adds ``entry``/``record_key`` + ``rel_offset``)
names bytes of the table of the game build it was made for. Game 2.06
re-framed every table, so on 2.06+ those offsets point at other values,
and CDUMM refuses every such change (``runtime_apply.byte_patch_refusals``).

This module turns each change into Format 3 ``set`` intents (record key +
field path + the exact bytes) for the op engine (``format3_207``), when
that can be proven, and refuses it with a reason naming the mod, file,
offset and why when it can't. Nothing is guessed: no value search inside
a record, no literal offset on new bytes, and a signature is only looked
for in the build a mod was made for.

The pipeline (per mod and file, a *group*):

0. The file is a policy-listed table whose installed header is a 2.06+
   one, and the installed table opens for writing (``R-NOTARGET``).
1. Shape: every change replaces bytes with as many bytes and states its
   ``original`` (``R-INSERT``, ``R-RESIZE``, ``R-NOORIG``; any one refuses
   the whole group: inserts mean structure).
2. Source build: where a change points is read the byte patcher's way
   (record key, entry name, else the literal offset); anchors pointing at
   two matching places refuse (``R-WHERE``). The offsets of a patch with a
   ``signature`` count from its end, in the build it was made for, or are
   plain ones (``_base``); a build that holds every change where both
   fit refuses (``R-SIGNATURE``). Every ``original`` must
   match a held build's vanilla table (``source_bank``; the installed
   game is one of them, with no precedence). A build that holds only some
   of them is not the mod's build (``R-PARTIALMATCH``, ``R-NOSOURCE``);
   two builds holding them all but reading them differently
   (``R-AMBIGUOUS``), or originals common enough to sit there by chance
   with no game version named by the mod (``R-EVIDENCE``), refuse too.
   A mod names its version only by saying plainly that it is for that
   one and naming no other (``_stated``). ``R-EVIDENCE`` doesn't hold
   either for a storage's slot counts in an inventory table from before
   2.06, when the signature shows that is what they are
   (``_signature_shows``).
   A 2.06+ build is only taken unnamed when no other 2.06+ build could
   be the mod's (``R-UNHELD``): neighbours share most bytes at the same
   offsets. CDUMM either holds the other build's table and compares, or
   ships a map of where it differs (``older_tables``), and one change
   whose ``original`` covers a byte that differs rules that build out.
   Neither ``R-EVIDENCE`` nor ``R-UNHELD`` holds for a change that proves
   its own place on the installed table (``_proves_itself``): its
   ``original`` starts with a record's key and holds the record through
   every value it changes, so no build can read it as another record,
   field or value. The mod's weaker changes stay refused.
   Two different changes to the same bytes refuse (``R-OVERLAP``).
3. Each change is placed on values of one record with the source build's
   decoder: never on the record's key, name, ordinal, a count, a length,
   a flag or a tag (``R-HEADER``, ``R-CROSS``, ``R-STRUCT``,
   ``R-UNTILED``). A change over several values is all or nothing; a
   change to part of a value keeps the rest of the value. On the
   installed table itself a change may also cover such bytes (a whole
   record, say) as long as it leaves them as they are: only the values
   it changes are written.
4. Each value maps to the installed game: the record by key (and name),
   the field by name with the same width, and the list element (or the
   top-level field) that holds it byte-identical, at the same index of a
   list of the same length, with the value at the same place in it
   (``R-RECORDGONE``, ``R-FIELDGONE``, ``R-FIELDTYPE``, ``R-ELEMCHANGED``,
   ``R-VALUECHANGED``). Values named by ``iteminfo_native_parser`` are
   mapped by a name proven on both tables (``R-NOMAP``).
5. One ``set`` per value, ``{"$raw": "<hex>"}``, with ``old`` the
   installed vanilla bytes ``{"$raw": "<hex>"}``: like the byte patcher's
   ``original`` check, it lands only where the game's value is that one
   (over an earlier mod's value, but not on a DLC copy holding another).
   Only the bytes a change covers are changed; native values are placed
   byte by byte, so two changes inside one value both land.
6. A mod's changes to one record apply together or not at all
   (``R-SIBLING``); in the joint batch too (``format3_apply``).
7. The intents are built once on their own and every written value is
   read back (``R-ENGINE`` when the engine refuses one or writes other
   bytes), then join the table's batch with the Format 3 mods.

What is built may hold more than the author's bytes: the op engine's own
table rules (``format3_207``) hold for these edits as for any Format 3
set, in the records the patch changes and nowhere else. On game 2.07.03
every vanilla record keeps them, so a record that breaks one is a state
the game never ships:

* a drop's or store row's item key is held twice: both copies follow;
* ``dropsetinfo``: when the drops' rates change and the patch doesn't
  write ``_totalDropRate`` itself, the total becomes their sum. A patch
  that raised one rate and left the old total gets the new one (what the
  game would do with rates that don't add up to it isn't known);
* ``dropsetinfo``: once a set has more than one drop or a roll count, the
  number after each drop's amounts is 65535.

Each is said in the Apply's notes. A value the patch did write
is still read back as written, or refused (``R-ENGINE``).
"""
from __future__ import annotations

import codecs
import logging
import math
import re
import struct
import threading
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import Format3Intent
from cdumm.engine.json_patch_handler import SIGNATURE_TAG
from cdumm.engine.source_bank import (
    NativeItemDecoder,
    SourceBank,
    SourceRecord,
    SourceTable,
)

logger = logging.getLogger(__name__)

__all__ = ["CODES", "Emitted", "GroupResult", "Refusal", "translate_group"]

#: Reason codes, each with what it means (``Refusal.text`` says it in full).
CODES = {
    "R-NOTARGET": "the installed table can't be opened for writing",
    "R-INSERT": "an insert",
    "R-RESIZE": "a change of size",
    "R-NOORIG": "no original bytes",
    "R-SIGNATURE": "offsets that fit both from a signature and as plain ones",
    "R-OVERLAP": "two changes write the same bytes differently",
    "R-WHERE": "the change points at two places",
    "R-NOSOURCE": "no held game version matches",
    "R-PARTIALMATCH": "only some changes match a held game version",
    "R-AMBIGUOUS": "two game versions read the changes differently",
    "R-EVIDENCE": "too little evidence for the game version",
    "R-UNHELD": "a neighbouring game version CDUMM holds no copy of could "
                "read the changes differently",
    "R-NODECODER": "no exact reader for the source table",
    "R-HEADER": "on the record's key, name or ordinal",
    "R-CROSS": "across two records",
    "R-STRUCT": "on a count, length, flag, tag or text",
    "R-UNTILED": "the source record doesn't decode exactly",
    "R-RECORDGONE": "the record isn't in the installed game",
    "R-FIELDGONE": "the field isn't in the installed game",
    "R-FIELDTYPE": "the field changed width or type",
    "R-NOMAP": "the field's name isn't proven on the installed game",
    "R-ELEMCHANGED": "the game changed the list entry or field",
    "R-VALUECHANGED": "the game changed the value",
    "R-SIBLING": "left out with a refused change to the same record",
    "R-ENGINE": "the op engine refused it or wrote other bytes",
}

#: Evidence that a held build (the installed game included) is the mod's:
#: how unlikely it is that every ``original`` sits where the change points
#: by chance. Each change scores ``log2(len(body) / n)`` bits, ``n`` being
#: how often its ``original`` occurs anywhere in that build's body (a run
#: or a repeating pattern counted by its period, so never fewer than the
#: overlapping count); the changes' scores add up. A build needs
#: ``MIN_EVIDENCE_BITS``, or the mod's own text naming it (``_stated``), or
#: a signature that shows a storage's slot counts (``_signature_shows``). A
#: change that proves its own place (``_proves_itself``) needs none.
#: See ``_evidence_bits`` for the measurement the threshold rests on.
MIN_EVIDENCE_BITS = 96.0


@dataclass
class Refusal:
    code: str
    changes: list[int]
    text: str


@dataclass
class Emitted:
    intent: Format3Intent
    key: int
    path: str
    expected: bytes
    changes: list[int]


@dataclass
class GroupResult:
    mod_id: int
    mod_name: str
    game_file: str
    stem: str
    n: int
    source: str | None = None
    emitted: list[Emitted] = field(default_factory=list)
    refusals: list[Refusal] = field(default_factory=list)
    #: Where each change points, in the mod's own terms (``_Change.where``).
    wheres: list[str] = field(default_factory=list)
    #: ``R-UNHELD``: the game versions whose table CDUMM would need.
    unheld: list[str] = field(default_factory=list)

    def fetch_reason(self) -> str | None:
        """``R-NOSOURCE``, ``R-PARTIALMATCH`` or ``R-UNHELD`` when holding
        another game version's table could change the outcome
        (``steam_fetch``), else None. ``R-PARTIALMATCH`` counts: the
        closest held version matching only some changes means the mod's
        own version is still missing, whatever the bank already holds."""
        codes = {r.code for r in self.refusals}
        for c in ("R-NOSOURCE", "R-PARTIALMATCH", "R-UNHELD"):
            if c in codes:
                return c
        return None

    def refused_changes(self) -> set[int]:
        return {i for r in self.refusals for i in r.changes}

    @property
    def translated(self) -> int:
        """Changes fully carried by the emitted intents."""
        return self.n - len(self.refused_changes())

    def counts(self) -> Counter:
        c: Counter = Counter()
        for r in self.refusals:
            c[r.code] += len(r.changes)
        return c

    def messages(self, game: str) -> list[str]:
        """One line per reason code (count, first offsets, first text),
        then a summary line."""
        out = []
        by: dict[str, list[Refusal]] = {}
        for r in self.refusals:
            by.setdefault(r.code, []).append(r)
        for code, rs in by.items():
            n = sum(len(r.changes) for r in rs)
            more = f" ({n} change{'s' if n != 1 else ''})" if n > 1 else ""
            at = self._at(rs)
            text = rs[0].text
            if (more or at) and text.endswith("."):
                text = text[:-1]
            out.append(f"{text}{more}{at} [{code}]")
        src = f" (made for game {self.source})" if self.source else ""
        out.append(f"'{self.mod_name}': {self.game_file}: {self.translated} "
                   f"of {self.n} change(s) applied as field edits on {game}"
                   f"{src}.")
        return out

    def _at(self, rs: list[Refusal]) -> str:
        """`` at <where>, ...`` for the refused changes the first text
        doesn't already name (at most 3 listed)."""
        idx = sorted({i for r in rs for i in r.changes})
        ws = [self.wheres[i] for i in idx if i < len(self.wheres)]
        if not ws or (len(ws) == 1 and ws[0] in rs[0].text):
            return ""
        shown = ", ".join(ws[:3])
        if len(ws) > 3:
            shown += f" and {len(ws) - 3} more"
        return f"; at {shown}"


# ── changes ──────────────────────────────────────────────────────────────


@dataclass
class _Change:
    idx: int
    raw: dict
    original: bytes
    patched: bytes
    #: The signature its ``offset`` counts from (``_base``), if any.
    sig: bytes = b""

    def where(self) -> str:
        c = self.raw
        parts = []
        if c.get("entry"):
            parts.append(f"{c['entry']}")
        if c.get("record_key") is not None:
            parts.append(f"record {c['record_key']}")
        for k in ("record_rel_offset", "rel_offset", "relative_offset"):
            if c.get(k) is not None:
                parts.append(f"+{c[k]}")
                break
        off = c.get("offset")
        if off is not None:
            try:
                v = int(off, 0) if isinstance(off, str) else int(off)
                parts.append(f"offset {v} (0x{v:X})")
            except (TypeError, ValueError):
                parts.append(f"offset {off!r}")
        return " ".join(parts) or f"change {self.idx + 1}"


def _int(v: Any) -> int | None:
    if v is None or isinstance(v, bool):
        return None
    try:
        return int(v, 0) if isinstance(v, str) else int(v)
    except (TypeError, ValueError):
        return None


def _first(c: dict, *keys: str) -> Any:
    """The first of ``keys`` ``c`` carries (not None), else None."""
    for k in keys:
        if c.get(k) is not None:
            return c.get(k)
    return None


def _candidates(src: SourceTable, c: dict, base: int | None = 0
                ) -> list[int]:
    """Where ``c`` points in ``src``, read the way the byte patcher reads
    it (``json_patch_handler._resolve_all_offsets``): ``record_key`` from
    the record's start plus ``record_rel_offset`` (else
    ``relative_offset``, else ``rel_offset``, else 0); ``entry`` from the
    end of its name plus ``rel_offset`` (else ``relative_offset``, else
    0). The literal ``offset`` counts only when no anchor the change
    carries resolves in ``src``: an anchored change's ``offset`` is often
    not absolute at all (some tools write the relative offset there). It
    counts from ``base`` (``_base``), None when that isn't in ``src``."""
    out: list[int] = []
    rk = _int(c.get("record_key"))
    if rk is not None:
        rec = src.by_key(rk)
        rel = _int(_first(c, "record_rel_offset", "relative_offset",
                          "rel_offset") or 0)
        if rec is not None and rel is not None:
            out.append(rec.start + rel)
    entry = c.get("entry")
    if entry:
        rec = src.by_name(str(entry))
        rel = _int(_first(c, "rel_offset", "relative_offset") or 0)
        if rec is not None and rel is not None:
            out.append(rec.payload + rel)
    if not out:
        off = _int(c.get("offset"))
        if off is not None and base is not None:
            out.append(base + off)
    return list(dict.fromkeys(out))


def _base(src: SourceTable, chs: list[_Change], sig: bytes
          ) -> int | None | str:
    """Where the literal offsets of the changes with signature ``sig``
    count from in ``src``: the end of its first match, or 0 when plain
    offsets hold more of these changes' ``original`` bytes (some mods carry
    a signature their offsets don't count from; the byte patcher reads them
    so only when none fits from the signature). None when ``src`` doesn't
    have the signature, ``"two"`` when all of them fit both ways."""
    at = src.body.find(sig)
    if at < 0:
        return None
    end = at + len(sig)
    own = [ch for ch in chs if ch.sig == sig]

    def hits(base: int) -> int:
        return sum(isinstance(_locate(src, ch, base), int) for ch in own)

    signed, plain = hits(end), hits(0)
    if signed == plain == len(own) and any(
            _locate(src, ch, end) != _locate(src, ch, 0) for ch in own):
        return "two"
    return 0 if plain > signed else end


def _locate(src: SourceTable, ch: _Change, base: int | None = 0
            ) -> int | None | str:
    """The one place ``ch`` points at in ``src`` whose bytes are its
    ``original``: None when there is none, ``"two"`` when its anchors
    point at two such places (the byte patcher would take the first; which
    one the author meant isn't certain). ``base``: where its literal offset
    counts from (``_base``)."""
    n = len(ch.original)
    hits = [off for off in _candidates(src, ch.raw, base)
            if 0 <= off and src.body[off:off + n] == ch.original]
    if len(hits) > 1:
        return "two"
    return hits[0] if hits else None


def _signature(c: dict) -> bytes:
    """The signature ``c`` is marked with (``json_patch_handler
    .own_signature``); empty when it has none, or one that isn't hex (the
    byte patcher reads those offsets as plain ones)."""
    try:
        return bytes.fromhex(str(c.get(SIGNATURE_TAG) or ""))
    except ValueError:
        return b""


def _shape(changes: list[dict], mod: str, gf: str
           ) -> tuple[list[_Change], list[Refusal]]:
    out, bad = [], []
    for i, c in enumerate(changes):
        typ = str(c.get("type") or "replace").lower()
        ch = _Change(i, c, b"", b"")
        if typ == "insert":
            bad.append(Refusal("R-INSERT", [i], (
                f"'{mod}': {gf}: {ch.where()}: inserts bytes, which adds "
                f"structure a field edit can't express")))
            continue
        try:
            orig = bytes.fromhex(str(c.get("original") or ""))
            pat = bytes.fromhex(str(c.get("patched") or ""))
        except ValueError:
            orig, pat = b"", None
        if not orig or pat is None:
            bad.append(Refusal("R-NOORIG", [i], (
                f"'{mod}': {gf}: {ch.where()}: gives no original bytes, so "
                f"CDUMM can't tell what it was made against")))
            continue
        if len(pat) != len(orig):
            bad.append(Refusal("R-RESIZE", [i], (
                f"'{mod}': {gf}: {ch.where()}: replaces {len(orig)} bytes "
                f"with {len(pat)}, which changes the record's size")))
            continue
        out.append(_Change(i, c, orig, pat, _signature(c)))
    return out, bad


# ── values on the source side ────────────────────────────────────────────


@dataclass
class _Leaf:
    """One value a change lands on: where it is in the source record
    (``lo``..``hi`` relative to the payload), and how to find it in the
    installed game's record."""

    lo: int
    hi: int
    old: bytes
    # layout source: the codec node and its path
    node: C.Node | None = None
    path: str = ""
    # native source: the native field names of the value's group
    native: tuple[str, ...] = ()
    native_off: int = 0
    #: native source: ``(offset in the member, byte)`` for each byte the
    #: change writes into this member
    writes: list[tuple[int, int]] = field(default_factory=list)


def _value_leaf(n: C.Node) -> bool:
    if n.children is not None or n.kind not in (C.INT, C.FLOAT, C.BYTES):
        return False
    p = n.parent
    # not an optional's flag or a variant's tag
    return not (p is not None and p.kind in (C.OPT, C.VARIANT)
                and p.children and p.children[0] is n)


def _layout_leaves(tree: C.Node, lo: int, hi: int
                   ) -> tuple[list[_Leaf] | None, str]:
    """The value leaves of ``tree`` covering payload bytes ``lo..hi``, or
    ``(None, why)`` when any byte there isn't inside one."""
    base = tree.start
    got: list[_Leaf] = []
    bad = ""

    def walk(n: C.Node) -> None:
        nonlocal bad
        s, e = n.start - base, n.end - base
        if e <= lo or s >= hi or bad:
            return
        if n.children is None:
            if _value_leaf(n):
                got.append(_Leaf(s, e, bytes(n.buf[n.start:n.end]), n))
            else:
                bad = _what(n)
            return
        for c in n.children:
            walk(c)

    walk(tree)
    if bad:
        return None, bad
    covered = set()
    for lf in got:
        covered.update(range(max(lf.lo, lo), min(lf.hi, hi)))
    if len(covered) != hi - lo:
        holder = _holder(tree, lo, hi)
        return None, holder
    from cdumm.engine.format3_207 import _path_of
    for lf in got:
        lf.path = _path_of(lf.node, tree)
    return got, ""


def _changed_leaves(tree: C.Node, ch: _Change, lo: int
                    ) -> tuple[list[_Leaf] | None, str]:
    """The value leaves ``ch`` (its first byte at payload offset ``lo``,
    negative when it starts before the payload) writes another byte into,
    or ``(None, why)`` when a byte it changes isn't inside one (``why`` is
    empty for a byte before the payload)."""
    out: dict[int, _Leaf] = {}
    end = lo
    for i, (a, b) in enumerate(zip(ch.original, ch.patched)):
        at = lo + i
        if a == b or at < end:
            continue
        if at < 0:
            return None, ""
        got, why = _layout_leaves(tree, at, at + 1)
        if not got:
            return None, why
        out[got[0].lo] = got[0]
        end = got[0].hi
    return list(out.values()), ""


def _what(n: C.Node) -> str:
    p = n.parent
    if n.kind == C.CSTRING:
        return "the text of a string (and its length)"
    if n.kind == C.OPAQUE:
        return "bytes CDUMM's layout keeps unread"
    if p is not None and p.kind == C.OPT:
        return "an optional value's present flag"
    if p is not None and p.kind == C.VARIANT:
        return "a variant's tag"
    return f"a {n.kind_name}"


def _holder(tree: C.Node, lo: int, hi: int) -> str:
    """What owns the bytes no value leaf holds (a list's count)."""
    from cdumm.engine.format3_207 import _path_of
    base = tree.start
    best = None

    def walk(n: C.Node) -> None:
        nonlocal best
        s, e = n.start - base, n.end - base
        if e <= lo or s >= hi:
            return
        best = n
        for c in n.children or ():
            walk(c)

    walk(tree)
    if best is not None and best.kind in (C.LIST,):
        return f"the count of {_path_of(best, tree) or 'a list'}"
    if best is not None and best is not tree:
        return f"structure in {_path_of(best, tree)}"
    return "structure"


_NATIVE_W = {"u8": ("<B", 1), "u16": ("<H", 2), "u32": ("<I", 4),
             "u64": ("<Q", 8), "i64": ("<q", 8), "f32": ("<f", 4)}


def _native_groups(spec: list[tuple[str, str]]) -> dict[str, tuple]:
    """``{name: (group head, offset in group)}`` for each fixed-width
    top-level native field; an ``unk_post_*`` field joins the named field
    before it (the parser's name for the rest of that value)."""
    out: dict[str, tuple] = {}
    head, off = None, 0
    for name, kind in spec:
        w = _NATIVE_W.get(kind)
        if w is None:
            head = None
            continue
        if name.startswith("unk_post_") and head is not None:
            out[name] = (head, off)
            off += w[1]
            continue
        head, off = name, w[1]
        out[name] = (name, 0)
    return out


def _diff(a: Any, b: Any, path: str = "") -> list[tuple] | None:
    """Leaves that differ between two native records, or None when their
    shapes differ."""
    if type(a) is not type(b):
        return None
    if isinstance(a, dict):
        if a.keys() != b.keys():
            return None
        out: list[tuple] = []
        for k in a:
            d = _diff(a[k], b[k], f"{path}.{k}" if path else k)
            if d is None:
                return None
            out += d
        return out
    if isinstance(a, list):
        if len(a) != len(b):
            return None
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            d = _diff(x, y, f"{path}[{i}]")
            if d is None:
                return None
            out += d
        return out
    if isinstance(a, (bytes, str)) and a != b and len(a) != len(b):
        return None
    if isinstance(a, float):
        # bit for bit: 0.0 == -0.0 and NaN != NaN under ``==``
        same = struct.pack("<d", a) == struct.pack("<d", b)
    else:
        same = a == b
    return [] if same else [(path, a, b)]


# ── the installed game ───────────────────────────────────────────────────


_NAME_PROOFS: dict[tuple, tuple[str, int] | str] = {}
_NAME_LOCK = threading.Lock()

#: A native name is proven on the installed layout when, over the records
#: both tables hold, its bytes equal the named field's on at least this
#: share, on at least ``_PROOF_NONDEFAULT`` records whose value isn't the
#: field's most common one, with at least two distinct values.
_PROOF_SHARE = 0.95
_PROOF_NONDEFAULT = 20


def _camel(n: str) -> str:
    p = n.split("_")
    return "_" + p[0] + "".join(x[:1].upper() + x[1:] for x in p[1:])


def _target_value(top: C.Node) -> tuple[C.Node | None, str]:
    """The fixed value a top-level field holds (an optional's value when
    present)."""
    if top.kind == C.OPT:
        if len(top.children) < 2:
            return None, ".value"
        return top.children[1], ".value"
    return top, ""


def _prove_native(src: SourceTable, dec: NativeItemDecoder, lazy,
                  head: str) -> tuple[str, int] | str:
    """``(target top-level name, its index)`` when the native group
    ``head`` is proven to be that field of the installed layout, else
    the reason it isn't."""
    ck = (src.sha, lazy.pinned.sha256, head)
    with _NAME_LOCK:
        got = _NAME_PROOFS.get(ck)
    if got is not None:
        return got
    got = _prove_native_uncached(src, dec, lazy, head)
    with _NAME_LOCK:
        _NAME_PROOFS[ck] = got
    return got


def _prove_native_uncached(src: SourceTable, dec: NativeItemDecoder, lazy,
                           head: str) -> tuple[str, int] | str:
    groups = _native_groups(dec.spec())
    kinds = dict(dec.spec())
    members = [n for n, (h, _o) in groups.items() if h == head]
    tn = _camel(head)
    names = lazy.field_names()
    if tn not in names:
        return f"no field {tn} for the reader's {head}"
    idx = names.index(tn)
    tbl = lazy.table
    eq = ne = 0
    vals: Counter = Counter()
    for key, it in dec.items.items():
        if not tbl.has(key) or any(m not in it for m in members):
            continue
        node, _sfx = _target_value(tbl.vanilla_field(tbl.record(key), idx))
        if node is None or not _value_leaf(node):
            continue
        want = b"".join(struct.pack(_NATIVE_W[kinds[m]][0], it[m])
                        for m in members)
        got = bytes(node.buf[node.start:node.end])
        if len(got) != len(want):
            return (f"{tn} is {len(got)} bytes and the reader's {head} "
                    f"{len(want)}")
        if got == want:
            eq += 1
            vals[want] += 1
        else:
            ne += 1
    top = vals.most_common(1)[0][1] if vals else 0
    if eq + ne == 0 or eq / (eq + ne) < _PROOF_SHARE \
            or len(vals) < 2 or eq - top < _PROOF_NONDEFAULT:
        return (f"the reader's {head} agrees with {tn} on {eq} of "
                f"{eq + ne} records ({len(vals)} distinct values), too few "
                f"to prove they are the same field")
    return tn, idx


# ── the translation ──────────────────────────────────────────────────────


@dataclass
class _Ctx:
    mod: str
    gf: str
    game: str
    src: SourceTable
    lazy: Any


def _msg(ctx: _Ctx, ch: _Change, text: str) -> str:
    return f"'{ctx.mod}': {ctx.gf}: {ch.where()}: {text}"


def _place(ctx: _Ctx, ch: _Change, off: int
           ) -> tuple[SourceRecord | None, list[_Leaf] | None, Refusal | None]:
    """Stage 3: the record and source values ``ch`` (at ``off``) lands on."""
    src = ctx.src
    rec = src.record_at(off)
    if rec is None:
        return None, None, Refusal("R-CROSS", [ch.idx], _msg(
            ctx, ch, f"isn't inside any record of game {src.label}'s "
                     f"{src.stem}"))
    end = off + len(ch.original)
    if end > rec.end:
        return rec, None, Refusal("R-CROSS", [ch.idx], _msg(
            ctx, ch, "runs across two records, which a value change can't "
                     "express"))
    if src.live:
        got, what = _live_values(ctx, ch, rec, off)
        if got is not None:
            return rec, got, None
        if what:
            return rec, None, Refusal("R-STRUCT", [ch.idx], _msg(
                ctx, ch, f"changes {what} in {rec.name or rec.key}, which "
                         f"a value change can't express"))
    if off < rec.payload:
        return rec, None, Refusal("R-HEADER", [ch.idx], _msg(
            ctx, ch, f"lands on {rec.name or rec.key}'s key, name or "
                     f"ordinal bytes, which a value change can't express"))
    lo, hi = off - rec.payload, end - rec.payload
    dec, why = src.decoder()
    if dec is None:
        return rec, None, Refusal("R-NODECODER", [ch.idx], _msg(
            ctx, ch, f"{why}, so it can't name the field"))
    if isinstance(dec, NativeItemDecoder):
        return rec, *_native_leaves(ctx, ch, dec, rec, off)
    try:
        tree = dec.tree(src, rec)
    except C.CodecError as exc:
        return rec, None, Refusal("R-UNTILED", [ch.idx], _msg(
            ctx, ch, f"CDUMM's layout for game {src.label} doesn't read "
                     f"record {rec.key} exactly ({exc}), so it can't name "
                     f"the field"))
    leaves, what = _layout_leaves(tree, lo, hi)
    if leaves is None:
        return rec, None, Refusal("R-STRUCT", [ch.idx], _msg(
            ctx, ch, f"lands on {what} in {rec.name or rec.key}, which a "
                     f"value change can't express"))
    return rec, leaves, None


def _live_values(ctx: _Ctx, ch: _Change, rec: SourceRecord, off: int
                 ) -> tuple[list[_Leaf] | None, str]:
    """The values ``ch`` changes, for a change on the installed table that
    also covers the record's key, ordinal or structure and leaves those
    bytes as they are, or ``(None, the structure it changes)``;
    ``(None, "")`` for any other change (stage 3 judges it).
    The installed record holds every byte ``ch`` covers, so leaving out
    the ones it doesn't change writes the same record."""
    tree = ctx.lazy.tree(rec.key)
    lo = off - rec.payload
    if lo >= 0 and _layout_leaves(tree, lo, lo + len(ch.original))[0]:
        return None, ""
    return _changed_leaves(tree, ch, lo)


def _native_leaves(ctx: _Ctx, ch: _Change, dec: NativeItemDecoder,
                   rec: SourceRecord, off: int
                   ) -> tuple[list[_Leaf] | None, Refusal | None]:
    src = ctx.src
    vb = src.body[rec.start:rec.end]
    pb = bytearray(vb)
    r0 = off - rec.start
    pb[r0:r0 + len(ch.patched)] = ch.patched
    try:
        pv, pend = dec.parse(bytes(pb))
    except Exception:
        logger.debug("patched record unread", exc_info=True)
        pv, pend = None, -1
    if pv is None or pend != len(pb):
        return None, Refusal("R-STRUCT", [ch.idx], _msg(
            ctx, ch, f"changes how {rec.name or rec.key} reads (a count, "
                     f"length or kind), which a value change can't express"))
    van = dec.record(rec)
    if _diff(van, pv) is None:
        return None, Refusal("R-STRUCT", [ch.idx], _msg(
            ctx, ch, f"changes the structure of {rec.name or rec.key} (a "
                     f"count, length or kind), which a value change can't "
                     f"express"))
    groups = _native_groups(dec.spec())
    kinds = dict(dec.spec())
    by_path: dict[str, _Leaf] = {}
    # Each byte the change alters, alone: the one value it belongs to and
    # its place in that value. Only those bytes are written, so two
    # changes into one value (a tool splitting around an unchanged byte)
    # both land, and the rest of the value keeps its bytes.
    for j in range(len(ch.patched)):
        if ch.patched[j] == ch.original[j]:
            continue
        one = bytearray(vb)
        one[r0 + j] = ch.patched[j]
        try:
            v1, end1 = dec.parse(bytes(one))
        except Exception:
            logger.debug("one-byte record unread", exc_info=True)
            v1, end1 = None, -1
        d = _diff(van, v1) if v1 is not None and end1 == len(one) else None
        if not d or len(d) != 1:
            return None, Refusal("R-STRUCT", [ch.idx], _msg(
                ctx, ch, f"byte {j + 1} of it isn't inside one value of "
                         f"{rec.name or rec.key}, so it can't be named"))
        path, old, new = d[0]
        if path not in groups:
            return None, Refusal("R-NOMAP", [ch.idx], _msg(
                ctx, ch, f"lands on {rec.name or rec.key}.{path}, a value "
                         f"CDUMM's iteminfo reader for game {src.label} "
                         f"can't map to {ctx.game} with certainty"))
        fmt = _NATIVE_W[kinds[path]][0]
        po, pn = struct.pack(fmt, old), struct.pack(fmt, new)
        at = [k for k in range(len(po)) if po[k] != pn[k]]
        if len(at) != 1 or po[at[0]] != ch.original[j] \
                or pn[at[0]] != ch.patched[j]:
            return None, Refusal("R-STRUCT", [ch.idx], _msg(
                ctx, ch, f"byte {j + 1} of it doesn't read back as one byte "
                         f"of {rec.name or rec.key}.{path}, so it can't be "
                         f"placed exactly"))
        lf = by_path.get(path)
        if lf is None:
            head, goff = groups[path]
            lf = by_path[path] = _Leaf(-1, -1, po, native=(head,),
                                       native_off=goff, path=path)
        lf.writes.append((at[0], ch.patched[j]))
    return list(by_path.values()), None


def _container(n: C.Node, root: C.Node) -> C.Node:
    """The deepest list/array element holding ``n``, else its top-level
    field."""
    cur = n
    while cur.parent is not None and cur.parent is not root:
        if cur.parent.kind in (C.LIST, C.ARRAY):
            return cur
        cur = cur.parent
    return cur


def _map_layout(ctx: _Ctx, ch: _Change, rec: SourceRecord, lf: _Leaf,
                ttree: C.Node) -> tuple[C.Node | None, str, Refusal | None]:
    """Stage 4 for a layout leaf: the installed game's node, its path."""
    from cdumm.engine.format3_207 import _path_of
    root = lf.node
    while root.parent is not None:
        root = root.parent
    top = lf.path.split(".", 1)[0].split("[", 1)[0]
    if top not in ctx.lazy.field_names():
        return None, "", Refusal("R-FIELDGONE", [ch.idx], _msg(
            ctx, ch, f"{rec.name or rec.key}.{lf.path} no longer exists in "
                     f"{ctx.game}"))
    try:
        tn = C.get(ttree, lf.path)
    except C.CodecError:
        return None, "", Refusal("R-FIELDGONE", [ch.idx], _msg(
            ctx, ch, f"{rec.name or rec.key}.{lf.path} isn't there in "
                     f"{ctx.game}"))
    sn = lf.node
    if tn.children is not None or tn.kind != sn.kind \
            or tn.end - tn.start != sn.end - sn.start or not _value_leaf(tn):
        return None, "", Refusal("R-FIELDTYPE", [ch.idx], _msg(
            ctx, ch, f"{rec.name or rec.key}.{lf.path} changed type "
                     f"({sn.desc} -> {tn.desc})"))
    sc = _container(sn, root)
    cpath = _path_of(sc, root)
    try:
        tc = C.get(ttree, cpath)
    except C.CodecError:
        tc = None
    same = (tc is not None
            and bytes(sc.buf[sc.start:sc.end]) == bytes(tc.buf[tc.start:tc.end])
            and sn.start - sc.start == tn.start - tc.start)
    # every list or array holding it has as many elements in both games
    a, b = sc, tc
    while same and a.parent is not None and a.parent is not root:
        if b is None or b.parent is None or b.parent.kind != a.parent.kind:
            same = False
            break
        if a.parent.kind in (C.LIST, C.ARRAY):
            same = len(a.parent.children or ()) == len(b.parent.children
                                                        or ())
        a, b = a.parent, b.parent
    if not same:
        cur = bytes(tn.buf[tn.start:tn.end])
        if sc is sn:
            return None, "", Refusal("R-VALUECHANGED", [ch.idx], _msg(
                ctx, ch, f"{rec.name or rec.key}.{lf.path}: {ctx.game} holds "
                         f"{cur.hex()}, not {lf.old.hex()} as in game "
                         f"{ctx.src.label}; the game changed it, so CDUMM "
                         f"leaves it"))
        return None, "", Refusal("R-ELEMCHANGED", [ch.idx], _msg(
            ctx, ch, f"{rec.name or rec.key}.{lf.path}: the game changed "
                     f"{cpath} since game {ctx.src.label}, so the mod's edit "
                     f"may no longer mean the same thing"))
    return tn, lf.path, None


def _overlaps(chs: list[_Change], offs: dict[int, int]) -> dict[int, int]:
    """``{change idx: another change it overlaps}``. Two changes to the
    same bytes are only certain when they are the same change twice (same
    place, same original, same patched); the byte patcher keeps whichever
    still finds its ``original`` first, which isn't something to guess."""
    spans = sorted(((offs[c.idx], offs[c.idx] + len(c.original), c)
                    for c in chs), key=lambda t: (t[0], t[1], t[2].idx))
    out: dict[int, int] = {}
    for i, (s, e, c) in enumerate(spans):
        for s2, _e2, c2 in spans[i + 1:]:
            if s2 >= e:
                break
            if s2 == s and c2.original == c.original \
                    and c2.patched == c.patched:
                continue
            out.setdefault(c.idx, c2.idx)
            out.setdefault(c2.idx, c.idx)
    return out


def _translate_from(ctx: _Ctx, chs: list[_Change], offs: dict[int, int]
                    ) -> tuple[dict, list[Refusal]]:
    """Stages 3-6 from one source build. Returns ``({(key, path): slot},
    refusals)``; a slot is ``[node, bytearray, change idxs, entry]``."""
    lazy, src = ctx.lazy, ctx.src
    slots: dict[tuple[int, str], list] = {}
    refusals: list[Refusal] = []
    per_rec: dict[int, list[int]] = {}
    refused_rec: dict[int, int] = {}
    dec, _why = src.decoder()
    clash = _overlaps(chs, offs)
    for ch in chs:
        off = offs[ch.idx]
        if ch.idx in clash:
            rec = src.record_at(off)
            key = rec.key if rec is not None else None
            if key is not None:
                per_rec.setdefault(key, []).append(ch.idx)
                refused_rec.setdefault(key, ch.idx)
            other = clash[ch.idx]
            refusals.append(Refusal("R-OVERLAP", [ch.idx], _msg(
                ctx, ch, f"writes bytes change {other + 1} also writes, "
                         f"with other bytes; which one the mod means isn't "
                         f"certain")))
            continue
        rec, leaves, bad = _place(ctx, ch, off)
        key = rec.key if rec is not None else None
        if key is not None:
            per_rec.setdefault(key, []).append(ch.idx)
        if bad is not None:
            refusals.append(bad)
            if key is not None:
                refused_rec.setdefault(key, ch.idx)
            continue
        if not lazy.table.has(key):
            refusals.append(Refusal("R-RECORDGONE", [ch.idx], _msg(
                ctx, ch, f"{rec.name or key} ({key}) isn't in {ctx.game}")))
            refused_rec.setdefault(key, ch.idx)
            continue
        tname = lazy.entry_name(key)
        if rec.name and tname and rec.name != tname:
            refusals.append(Refusal("R-RECORDGONE", [ch.idx], _msg(
                ctx, ch, f"record {key} was {rec.name} in game {src.label} "
                         f"and is {tname} in {ctx.game}")))
            refused_rec.setdefault(key, ch.idx)
            continue
        ttree = lazy.tree(key)
        writes: list[tuple] = []
        bad = None
        for lf in leaves:
            if lf.native:
                got = _map_native(ctx, ch, rec, lf, ttree, dec)
            else:
                got = _map_layout(ctx, ch, rec, lf, ttree)
                if got[2] is None:
                    lo, hi = off - rec.payload, off - rec.payload \
                        + len(ch.original)
                    a, b = max(lo, lf.lo), min(hi, lf.hi)
                    got = (got[0], got[1], None,
                           [(a - lf.lo, ch.patched[a - lo:b - lo])])
            if got[2] is not None:
                bad = got[2]
                break
            writes.append(got)
        if bad is not None:
            refusals.append(bad)
            refused_rec.setdefault(key, ch.idx)
            continue
        for tn, tpath, _b, parts in writes:
            slot = slots.get((key, tpath))
            if slot is None:
                van = bytes(tn.buf[tn.start:tn.end])
                slot = slots[(key, tpath)] = [
                    tn, bytearray(van), [], tname, van]
            for at, data in parts:
                slot[1][at:at + len(data)] = data
            if ch.idx not in slot[2]:
                slot[2].append(ch.idx)
    # stage 6: a record is changed whole or not at all
    for key, first in refused_rec.items():
        done = {i for r in refusals for i in r.changes}
        sib = [i for i in per_rec.get(key, []) if i not in done]
        for k in [k for k in slots if k[0] == key]:
            del slots[k]
        if sib:
            name = lazy.entry_name(key) if lazy.table.has(key) else key
            refusals.append(Refusal("R-SIBLING", sib, (
                f"'{ctx.mod}': {ctx.gf}: {len(sib)} other change(s) to "
                f"{name or key} were left out with change {first + 1}, so "
                f"the record isn't half-changed")))
    return slots, refusals


def _map_native(ctx: _Ctx, ch: _Change, rec: SourceRecord, lf: _Leaf,
                ttree: C.Node, dec: NativeItemDecoder) -> tuple:
    head = lf.native[0]
    proof = _prove_native(ctx.src, dec, ctx.lazy, head)
    if isinstance(proof, str):
        return None, "", Refusal("R-NOMAP", [ch.idx], _msg(
            ctx, ch, f"lands on {rec.name or rec.key}.{lf.path}, and {proof}"
        )), None
    tn_name, idx = proof
    node, sfx = _target_value(ttree.children[idx])
    if node is None or not _value_leaf(node):
        return None, "", Refusal("R-VALUECHANGED", [ch.idx], _msg(
            ctx, ch, f"{rec.name or rec.key}.{tn_name} holds no value in "
                     f"{ctx.game}")), None
    cur = bytes(node.buf[node.start:node.end])
    a, b = lf.native_off, lf.native_off + len(lf.old)
    if cur[a:b] != lf.old:
        return None, "", Refusal("R-VALUECHANGED", [ch.idx], _msg(
            ctx, ch, f"{rec.name or rec.key}.{tn_name}: {ctx.game} holds "
                     f"{cur[a:b].hex()}, not {lf.old.hex()} as in game "
                     f"{ctx.src.label}; the game changed it, so CDUMM leaves "
                     f"it")), None
    return node, tn_name + sfx, None, [(a + k, bytes([v]))
                                       for k, v in lf.writes]


def _emit(slots: dict) -> list[Emitted]:
    out = []
    for (key, path), (_node, buf, idxs, tname, van) in slots.items():
        new = bytes(buf)
        # ``old`` holds the installed vanilla bytes: like the byte
        # patcher's own ``original`` check, the edit lands only where the
        # game's value is the one the mod was made against (over an
        # earlier mod's value, but not on a DLC copy that holds another).
        it = Format3Intent(entry=tname or "", key=key, field=path, op="set",
                           new={"$raw": new.hex()},
                           old={"$raw": van.hex()})
        out.append(Emitted(it, key, path, new, sorted(idxs)))
    return out


def _num(label: str) -> str:
    m = re.match(r"\d+\.\d+(?:\.\d+)?", (label or "").strip())
    return m.group(0) if m else label


def _labels_of(src: SourceTable) -> list[str]:
    """``src``'s label and every game version whose write policy pins
    exactly its table bytes (the installed table's label names one)."""
    out = [src.label]
    try:
        from cdumm.engine import format3_206 as F
        body_sha = _sha256(src.body)
        out += [p.game for p in F.load_policies()
                if (pin := p.tables.get(src.stem)) is not None
                and pin.pabgb_sha256 == body_sha]
    except Exception:
        logger.debug("write policies unread", exc_info=True)
    return out


def _is_text(b: bytes) -> bool:
    """Could ``b`` be the start of a string of a game table? Every string
    of all 135 listed tables is UTF-8 with no zero byte (859,083 to
    860,588 strings on each of games 2.06, 2.06.1, 2.07, 2.07.01 and
    2.07.03)."""
    if 0 in b:
        return False
    try:
        codecs.getincrementaldecoder("utf-8")().decode(b)
    except UnicodeDecodeError:
        return False
    return True


def _longest_elsewhere(body: bytes, at: int, start: int, end: int) -> int:
    """The length of the longest piece ``body[at:...]`` (up to ``end``)
    that also occurs outside ``start..end``, at least 1. One pass: a place
    that doesn't hold the piece found so far holds no longer one."""
    best, most = 1, end - at
    for a, b in ((0, start), (end, len(body))):
        while best < most:
            a = body.find(body[at:at + best + 1], a, b)
            if a < 0:
                break
            best += 1
            room, step = min(most, b - a), 64
            while best < room:      # how far the two run alike
                n = min(step, room - best)
                if body[at + best:at + best + n] \
                        == body[a + best:a + best + n]:
                    best, step = best + n, step * 2
                elif n == 1:
                    break
                else:
                    step = n // 2
            a += 1
    return best


def _own_bits(src: SourceTable, start: int, end: int) -> float:
    """``_evidence_bits`` for one change alone, the bytes ``start..end`` of
    ``src``: cut into the longest pieces that also occur elsewhere in the
    table, each piece scoring like a change of its own. A record made of
    common bytes scores low however long it is. Counts no further than
    ``MIN_EVIDENCE_BITS``."""
    body, size = src.body, max(len(src.body), 1)
    bits, at = 0.0, start

    while at < end and bits < MIN_EVIDENCE_BITS:
        lo = _longest_elsewhere(body, at, start, end)
        # the piece occurs no more often than its first bytes do
        n = max(_occurrences(src, body[at:at + min(lo, 32)]), 1)
        bits += max(math.log2(size / n), 0.0)
        at += lo
    return bits


def _reads_alike(payload: bytes, fields: list, want: list[_Leaf]) -> bool:
    """Would a build whose table has ``fields`` read a record starting
    with ``payload`` with the same values at the changed places? True as
    well when no record of that table can start with these bytes."""
    try:
        tree = C.decode_record(fields, payload)
    except C.NotThisTable:
        return True
    except C.TextRunsPast as exc:
        return not _is_text(payload[exc.at:])
    except C.CodecError:
        return False
    for lf in want:
        try:
            n = C.get(tree, lf.path)
        except C.CodecError:
            return False
        if (n.start, n.end, n.desc) != (lf.lo, lf.hi, lf.node.desc):
            return False
    return True


def _proves_itself(src: SourceTable, lazy, ch: _Change, off: int,
                   layouts: list[list]) -> bool:
    """Is ``ch``'s place on the installed table (``src``) proven by its
    own ``original``, whichever build the mod was made for?

    ``original`` starts where record K starts (its key and ordinal, then
    its values) and runs at least through the last value ``ch`` changes.
    On any build, bytes ``original`` sits on either start a record there
    or they don't:

    * They do: that record's key is K, and its values are read in order
      from the same bytes. A build with the same layout reads the same
      fields holding the same values at the same places. For a build
      whose layout differs (``layouts``, from ``_other_layouts``),
      ``original`` is read with that layout: it has to be a whole record
      with the same fields at the changed places, or bytes no record of
      it can start with (``_reads_alike``). A build before 2.06 has a
      name after the key: the ordinal and the bytes after it don't read
      as one.
    * They don't: the record's whole text sits somewhere else by chance,
      or as part of another value. ``_own_bits`` asks of this one change
      what ``MIN_EVIDENCE_BITS`` asks of a whole mod.

    So the edit is to the same record, field and old value everywhere,
    and copies CDUMM doesn't hold can't change what it means."""
    rec = src.record_at(off)
    end = off + len(ch.original)
    if rec is None or off != rec.start or end > rec.end or end <= rec.payload:
        return False
    try:
        want, _why = _changed_leaves(lazy.tree(rec.key), ch,
                                     off - rec.payload)
    except C.CodecError:
        return False
    if not want or any(rec.payload + lf.hi > end for lf in want):
        return False
    head = rec.payload - rec.start
    n = int.from_bytes(ch.original[head - 4:head], "little")
    if not n or _is_text(ch.original[head:head + n]):
        return False
    payload = ch.original[head:]
    return (all(_reads_alike(payload, f, want) for f in layouts)
            and _own_bits(src, off, end) >= MIN_EVIDENCE_BITS)


def _other_layouts(src: SourceTable, lazy, held: list[SourceTable]
                   ) -> list[list] | None:
    """The fields of ``src.stem`` on every 2.06+ build no copy of which is
    held (the shipped write policies name them), where they aren't the
    installed table's own; None when a build has another key size or its
    layout isn't shipped."""
    from cdumm.engine import format3_206 as F
    from cdumm.semantic.build_layouts import builds
    by_build = {b.build: b for b in builds()}
    key_size = lazy.table.frame.key_size
    have = {_sha256(t.body) for t in held}
    mine = [tuple(f) for f in lazy.table.fields]
    out: dict[str, list] = {}
    for p in F.load_policies():
        pin = p.tables.get(src.stem)
        if pin is None or pin.pabgb_sha256 in have:
            continue
        b = by_build.get(p.layouts_for(pin))
        fields = b.fields.get(pin.cls) if b is not None else None
        if fields is None or pin.key_size != key_size:
            return None
        if [tuple(f) for f in fields] != mine:
            out[pin.layout_fields_sha256] = fields
    return list(out.values())


def _plain_spans(chs: list[_Change], offs: dict[int, int]
                 ) -> list[tuple[int, int]]:
    """``(start, end)`` of each located change placed by its literal
    ``offset`` alone. ``_locate`` reads those at that offset in every
    build. A change with a record key or an entry name follows its record
    in another build, and one counted from a signature follows that, so
    they aren't listed."""
    return [(offs[ch.idx], offs[ch.idx] + len(ch.original)) for ch in chs
            if ch.raw.get("record_key") is None and not ch.raw.get("entry")
            and offs[ch.idx] == _int(ch.raw.get("offset"))]


#: The fields ``_signature_shows`` holds for: a storage's slot counts.
_SLOT_COUNTS = {"_defaultSlotCount", "_maxSlotCount"}


def _signature_shows(src: SourceTable, chs: list[_Change],
                     offs: dict[int, int], slots: dict) -> bool:
    """Do the signatures of ``chs`` show that they are a storage's slot
    counts in ``src``, an inventory table from before 2.06? A mod that makes
    one bag bigger changes two numbers, too few for ``MIN_EVIDENCE_BITS``.

    * Every value they change is one of ``_SLOT_COUNTS`` (``slots``: where
      they go on the installed table, which holds the same numbers there);
    * their offsets count from the signature, which is in ``src`` once, in
      the record they are in;
    * the bytes they cover there (joined where they touch) are in that
      record once.

    Not for other fields or tables. Between two iteminfo tables from before
    2.04 the same offset from an item's name can hold the same common bytes
    in the flags next to the ones the mod means, which no such check on one
    of the two tables sees."""
    from cdumm.engine.format3_206 import is_206_header
    if src.stem != "inventory" or is_206_header(src.header) or not slots \
            or any(path not in _SLOT_COUNTS for _key, path in slots):
        return False
    runs: list[list] = []       # [record, start, end]
    for ch in sorted(chs, key=lambda ch: offs[ch.idx]):
        off, end = offs[ch.idx], offs[ch.idx] + len(ch.original)
        at = src.body.find(ch.sig) if ch.sig else -1
        rec = src.record_at(at) if at >= 0 else None
        if rec is None or src.body.find(ch.sig, at + 1) >= 0 \
                or ch.raw.get("record_key") is not None \
                or ch.raw.get("entry") \
                or _int(ch.raw.get("offset")) != off - at - len(ch.sig) \
                or off < rec.payload or end > rec.end:
            return False
        if runs and runs[-1][0] is rec and off <= runs[-1][2]:
            runs[-1][2] = max(end, runs[-1][2])
        else:
            runs.append([rec, off, end])
    for rec, a, b in runs:
        first = src.body.find(src.body[a:b], rec.start, rec.end)
        if first != a or src.body.find(src.body[a:b], a + 1, rec.end) >= 0:
            return False
    return True


def _unheld_neighbours(src: SourceTable, held: list[SourceTable],
                       spans: list[tuple[int, int]] | tuple = ()
                       ) -> list[str]:
    """Game versions (2.06 and later, from the shipped write policies)
    whose ``src.stem`` bytes differ from every held build's, when ``src``
    is itself a 2.06+ build; else ``[]``. A version that can't hold
    ``src``'s bytes at every one of ``spans`` (``_plain_spans``) is left
    out: the shipped map of it says so (``older_tables``), and only for
    exactly the table it was made against."""
    try:
        from cdumm.engine import format3_206 as F
        from cdumm.engine.older_tables import older_map
        if not F.is_206_header(src.header):
            return []
        have = {_sha256(t.body) for t in held}
        games: dict[str, set[str]] = {}
        for p in F.load_policies():
            pin = p.tables.get(src.stem)
            if pin is not None and pin.pabgb_sha256 not in have:
                games.setdefault(pin.pabgb_sha256, set()).add(p.game)
        if games and spans:
            ours = _sha256(src.body)
            for sha in list(games):
                m = older_map(src.stem, ours, len(src.body), sha)
                if m is not None and m.rules_out(src.body, spans):
                    del games[sha]
        return sorted({g for gs in games.values() for g in gs})
    except Exception:
        logger.debug("write policies unread", exc_info=True)
        return ["(unknown: CDUMM's write policies didn't read)"]


def _sha256(b: bytes) -> str:
    import hashlib
    return hashlib.sha256(b).hexdigest()


_COUNTS: dict[tuple[str, bytes], int] = {}
_COUNTS_LOCK = threading.Lock()


def _period(b: bytes) -> bytes:
    """The shortest ``p`` with ``b`` a prefix of ``p * k`` (``0000`` ->
    ``00``, ``01000100`` -> ``0100``, ``0102`` -> ``0102``)."""
    for n in range(1, len(b)):
        if all(b[i] == b[i - n] for i in range(n, len(b))):
            return b[:n]
    return b


def _occurrences(src: SourceTable, o: bytes) -> int:
    """How often ``o`` occurs in ``src``'s body, never fewer than the
    overlapping count: a pattern that overlaps itself is counted by its
    period (``bytes.count`` skips overlaps)."""
    ck = (src.sha, o)
    with _COUNTS_LOCK:
        got = _COUNTS.get(ck)
    if got is None:
        p = _period(o)
        got = src.body.count(p) if len(p) < len(o) else src.body.count(o)
        with _COUNTS_LOCK:
            _COUNTS[ck] = got
    return got


def _evidence_bits(src: SourceTable, chs: list[_Change],
                   offs: dict[int, int]) -> float:
    """How unlikely it is that every change's ``original`` sits where it
    points in ``src`` by chance, in bits: each distinct place adds
    ``log2(len(body) / occurrences of its original)``.

    Measured on two samples: mods made on game 2.06 that the installed
    2.07.03 also holds every original of, read as other values there; and
    corpus mods against every held build that isn't theirs. See
    ``MIN_EVIDENCE_BITS``."""
    size = max(len(src.body), 1)
    seen: set[int] = set()
    bits = 0.0
    for ch in chs:
        at = offs.get(ch.idx)
        if at is None or at in seen:
            continue
        seen.add(at)
        n = max(_occurrences(src, ch.original), 1)
        bits += max(math.log2(size / n), 0.0)
    return bits


#: A game version as written: ``2.07.03``, ``v1.13``.
_VER = r"v?(\d+\.\d+(?:\.\d+)*)(?![\d]|\.\d)"
#: Words that make the number after them a game version.
_LEAD = (r"(?:(?:\bgame|\bpatch|\bupdate|\bbuild|\bcrimson\s*desert|\bfor)"
         r"[\s:_\-]*(?:game\s*)?(?:version\s*)?)")
#: Every number the text calls a game version, ...
_LED_RE = re.compile(_LEAD + r"(?<![\d.])" + _VER, re.IGNORECASE)
#: ... and every bare one written the game's way (one digit, two digits),
#: as in "game 1.13 / 1.14" or "not tested on 2.07.03". A mod's own
#: "v1.0" isn't.
_BARE_RE = re.compile(r"(?<![\d.])([1-9]\.\d\d(?:\.\d{1,2})?)"
                      r"(?![\d]|\.\d|\s*(?:x\b|%|s(?:ec\w*)?\b))", re.IGNORECASE)
#: A Steam build number, and "2.06+", "2.06.x", "2.06 or later".
_BUILD_RE = re.compile(r"\bbuild(?:\s*id)?[\s:_#\-]*\d{7,9}\b", re.IGNORECASE)
_RANGE_RE = re.compile(
    r"\d\.\d+(?:\.\d+)*(?:\s*\+|\.x\b|\s*(?:-|\bto\b|\band\b|\bor\b|&)\s*"
    r"(?:later|newer|above|up\b|higher|older|earlier|below|on(?:wards?)?\b))",
    re.IGNORECASE)
#: How a text says its mod is *for* the version that follows: the words
#: right before it, or nothing (a title, or a new part of one).
_AFFIRM_RE = re.compile(
    r"(?:^|[(\[|,:/\u2013\u2014-]|\bfor|\b(?:made|built|created|based)\s+"
    r"(?:on|with|against)|\bworks?\s+(?:on|with|in)|\btested\s+(?:on|with|in)"
    r"|\bcompatible\s+with|\bsupports?|\bupdated\s+to)\s*(?:the\s+)?"
    r"(?:(?:latest|current)\s+)?"
    r"(?:(?:game|patch|update|build|crimson\s*desert|version|for)[\s:_\-]*)*$",
    re.IGNORECASE)
#: Words in the version's own sentence that turn it round (not for it,
#: not yet, from before it) or make it a piece of history.
_DOUBT_RE = re.compile(
    r"\b(?:not|cannot|never|no\s+longer|incompatible|unsupported|untested"
    r"|un?able|nor|neither|except|unless|fail\w*|crash\w*|br(?:oke|eak)\w*"
    r"|outdated|out\s+of\s+date|obsolete|until|till|before|prior|pre|after"
    r"|since|soon|yet|will|going\s+to|upcoming|next|future|plan\w*|wait\w*"
    r"|wip|in\s+progress|needs?|older|newer|later|earlier|previous\w*"
    r"|old\s+(?:game|patch|update|build|version)s?\s+v?\d|from"
    r"|changed|releas\w*|came|is\s+out)\b"
    r"|n['\u2019]t\b", re.IGNORECASE)
#: Said anywhere, the mod isn't for the version it names (or isn't yet).
_STALE_RE = re.compile(
    r"\b(?:outdated|out\s+of\s+date|will\s+be\s+updated|not\s+(?:yet\s+)?"
    r"(?:been\s+)?updated|needs?\s+(?:an?\s+)?updat\w*|waiting\s+for)\b"
    r"|n['\u2019]t\s+(?:yet\s+)?(?:been\s+)?updated", re.IGNORECASE)


def _ver_key(v: str) -> tuple:
    """``2.06.01`` = ``2.06.1``, ``1.13.00`` = ``1.13``; ``2.6`` isn't
    ``2.06``."""
    p = v.split(".")
    rest = [int(x) for x in p[2:]]
    while rest and rest[-1] == 0:
        rest.pop()
    return (int(p[0]), p[1], *rest)


def _stated(text: str, labels: str | list[str]) -> bool:
    """True when ``text`` (the mod's title, description, file name, and
    its ``game_version``) says the mod is for the one build that
    ``labels`` name (one label, or every version with the same table
    bytes).

    A version named this way stands in for ``R-EVIDENCE`` and
    ``R-UNHELD``, so the text has to be plain, else it counts as naming
    nothing and those rules hold as they do for a mod that says nothing:

    * the version comes after ``game``, ``patch``, ``update``, ``build``,
      ``Crimson Desert`` or ``for``, itself after words that say the mod
      is for it (``_AFFIRM_RE``). A bare number is the mod's own version
      as often as the game's, so it doesn't count;
    * every game version in the text is one of that build's. A second one
      (a changelog, "not for 2.07.03 yet"), a range ("2.06+") or a Steam
      build number leaves open which bytes it was made on;
    * its sentence holds no word that turns it round ("not compatible
      with", "until", "soon", ...).

    Trailing zero parts match (``1.13`` = ``1.13.00``); other parts don't
    (``2.07`` isn't ``2.07.03``)."""
    ours = set()
    for lb in [labels] if isinstance(labels, str) else labels:
        # an installed game's label reads "2.07.02 (or a later build ...)"
        m = re.match(r"\d+\.\d+(?:\.\d+)?(?![\d.])", (lb or "").strip())
        if m is not None:
            ours.add(_ver_key(m.group(0)))
    text = text or ""
    if not ours or _BUILD_RE.search(text) or _RANGE_RE.search(text) \
            or _STALE_RE.search(text):
        return False
    named = {_ver_key(m.group(1)) for rx in (_LED_RE, _BARE_RE)
             for m in rx.finditer(text)}
    if not named or not named <= ours:
        return False
    plain = False
    for part in re.split(r"[.!?](?=\s|$)|[\n;]", text):
        for m in _LED_RE.finditer(part):
            if _DOUBT_RE.search(part):
                return False
            if _AFFIRM_RE.search(part[:m.start(1)].removesuffix("v")
                                 .removesuffix("V")):
                plain = True
    return plain


def _self_proven(live: SourceTable, lazy, chs: list[_Change],
                 offs: dict[int, int], held: list[SourceTable]
                 ) -> tuple[list[_Change], list[_Change]]:
    """``(the changes that prove their own place, those of them left out
    because a weaker change touches the same record)``."""
    try:
        layouts = _other_layouts(live, lazy, held)
    except Exception:
        logger.debug("write policies unread", exc_info=True)
        layouts = None
    if layouts is None:
        return [], []
    sure = [ch for ch in chs
            if _proves_itself(live, lazy, ch, offs[ch.idx], layouts)]
    weak = [(offs[ch.idx], offs[ch.idx] + len(ch.original))
            for ch in chs if ch not in sure]
    sib = []
    for ch in sure:
        rec = live.record_at(offs[ch.idx])
        if any(a < rec.end and rec.start < b for a, b in weak):
            sib.append(ch)
    return [ch for ch in sure if ch not in sib], sib


def translate_group(mod_id: int, mod_name: str, game_file: str,
                    changes: list[dict], lazy, *,
                    bank: SourceBank | None = None, stated: str = "",
                    game: str = "", verify: bool = True,
                    item_keys=None) -> GroupResult:
    """Translate one mod's ``changes`` to ``game_file`` (a table ``lazy``
    holds open for writing, ``table_lazy_206.open_lazy``). A change whose
    patch has a ``signature`` is marked with it (``json_patch_handler
    .own_signature``)."""
    stem = lazy.stem
    game = game or "the installed game"
    res = GroupResult(mod_id, mod_name, game_file, stem, len(changes))
    res.wheres = [_Change(i, c if isinstance(c, dict) else {}, b"", b"")
                  .where() for i, c in enumerate(changes)]
    chs, bad = _shape(changes, mod_name, game_file)
    if bad:
        res.refusals = bad
        rest = [ch.idx for ch in chs]
        if rest:
            res.refusals.append(Refusal(bad[0].code, rest, (
                f"'{mod_name}': {game_file}: its other {len(rest)} change(s) "
                f"were left out too: a mod that inserts or resizes bytes "
                f"changes structure, and half of it would leave the table "
                f"inconsistent")))
        return res
    live = SourceTable(game.replace("game ", ""), stem, lazy.table.body,
                       lazy.table.header, live=True)
    sources = [live]
    seen = {live.sha}
    for t in (bank.tables(stem) if bank is not None else []):
        if t.sha not in seen:
            seen.add(t.sha)
            sources.append(t)
    located: list[tuple[SourceTable, dict[int, int]]] = []
    sigs = list(dict.fromkeys(ch.sig for ch in chs if ch.sig))
    for s in sources:
        offs = {}
        bases: dict[bytes, Any] = {b"": 0}
        both = b""
        for sig in sigs:
            bases[sig] = _base(s, chs, sig)
            if bases[sig] == "two":
                both, bases[sig] = sig, s.body.find(sig) + len(sig)
        for ch in chs:
            off = _locate(s, ch, bases[ch.sig])
            if off == "two":
                res.refusals.append(Refusal("R-WHERE", [ch.idx], (
                    f"'{mod_name}': {game_file}: {ch.where()}: its record "
                    f"key and entry name point at two places in game "
                    f"{s.label} that both hold its original bytes; which "
                    f"one the author meant isn't certain")))
                rest = [c.idx for c in chs if c.idx != ch.idx]
                if rest:
                    res.refusals.append(Refusal("R-SIBLING", rest, (
                        f"'{mod_name}': {game_file}: its other {len(rest)} "
                        f"change(s) were left out with it")))
                return res
            if off is not None:
                offs[ch.idx] = off
        if both and len(offs) == len(chs):
            build = f"game {s.label}"
            res.refusals.append(Refusal(
                "R-SIGNATURE", [ch.idx for ch in chs], (
                    f"'{mod_name}': {game_file}: its offsets are counted "
                    f"from a signature ({both.hex()[:24]}...) in the file it "
                    f"was made for, and the byte patcher falls back to "
                    f"reading them as absolute; CDUMM can't tell which the "
                    f"author meant on {build}, so none are applied")))
            return res
        located.append((s, offs))
    n = len(chs)
    full = [(s, o) for s, o in located if len(o) == n]
    all_idx = [ch.idx for ch in chs]
    if not full:
        s, o = max(located, key=lambda x: len(x[1]))
        held = ", ".join([f"game {live.label}"]
                         + [f"game {t.label}" for t in sources[1:]])
        if len(o) and 2 * len(o) >= n:
            res.refusals.append(Refusal("R-PARTIALMATCH", all_idx, (
                f"'{mod_name}': {game_file}: only {len(o)} of {n} changes "
                f"match game {s.label} (the closest); the mod isn't for any "
                f"version CDUMM has, so none are applied")))
        else:
            res.refusals.append(Refusal("R-NOSOURCE", all_idx, (
                f"'{mod_name}': {game_file}: none of its {n} changes match a "
                f"game version CDUMM has a copy of ({held})"
                + (f"; the closest, game {s.label}, matches {len(o)}"
                   if len(o) else "")
                + f". Its byte offsets can't be mapped to {game} with "
                f"certainty, so CDUMM won't apply them. An updated version "
                f"of the mod is needed.")))
        return res
    # Every held build that holds all the originals (the installed game
    # gets no say of its own: an old mod's bytes sit at the same offsets
    # in it by chance often enough) must read the changes the same way,
    # and the evidence must rule out chance.
    outcomes = []
    for s, o in full:
        ctx = _Ctx(mod_name, game_file, game, s, lazy)
        slots, refs = _translate_from(ctx, chs, o)
        outcomes.append((s, o, slots, refs))
    if len(outcomes) > 1:
        sig = [sorted((k, bytes(v[1])) for k, v in sl.items())
               for _s, _o, sl, _r in outcomes]
        if any(x != sig[0] for x in sig[1:]):
            labels = " and ".join(f"game {s.label}"
                                  for s, _o, _sl, _r in outcomes)
            res.refusals.append(Refusal("R-AMBIGUOUS", all_idx, (
                f"'{mod_name}': {game_file}: the changes match {labels}, "
                f"which give different fields; CDUMM can't tell which was "
                f"meant")))
            return res
    bits = max(_evidence_bits(s, chs, o) for s, o, _sl, _r in outcomes)
    said = [s for s, _o, _sl, _r in outcomes
            if _stated(stated, _labels_of(s))]
    # The weaker changes: those that don't prove their own place. Only
    # these need the game version settled.
    weak, sure, sib = chs, [], []
    if not said and outcomes[0][0].live:
        sure, sib = _self_proven(live, lazy, chs, outcomes[0][1],
                                 [s for s, _o in located])
        weak = [ch for ch in chs if ch not in sure and ch not in sib]

    def only_sure(code: str, text: str) -> GroupResult:
        """Refuse the weaker changes with ``code``; keep the others."""
        res.refusals.append(Refusal(code, [ch.idx for ch in weak], text))
        if sib:
            res.refusals.append(Refusal("R-SIBLING", [ch.idx for ch in sib], (
                f"'{mod_name}': {game_file}: {len(sib)} other change(s) to "
                f"the same record(s) were left out with them, so no record "
                f"is half-changed")))
        if not sure:
            return res
        slots, refs = _translate_from(
            _Ctx(mod_name, game_file, game, live, lazy), sure, outcomes[0][1])
        return finish(live, slots, refs)

    def finish(src: SourceTable, slots: dict, refs: list) -> GroupResult:
        res.source = None if src.live else src.label
        res.refusals.extend(refs)
        res.emitted = _emit(slots)
        if verify and res.emitted:
            _verify(res, lazy, game, item_keys)
        return res

    if bits < MIN_EVIDENCE_BITS and not said and weak and not any(
            _signature_shows(s, chs, o, sl) for s, o, sl, _r in outcomes):
        labels = " and ".join(f"game {s.label}" for s, _o, _sl, _r in outcomes)
        return only_sure("R-EVIDENCE", (
            f"'{mod_name}': {game_file}: its {len(weak)} change(s) match "
            f"{labels}, "
            f"but bytes this common could sit there by chance ({bits:.0f} "
            f"bits of evidence, {MIN_EVIDENCE_BITS:.0f} needed), so it "
            f"isn't certain which game version it was made for. A mod whose "
            f"text says plainly which one game version it is for, and names "
            f"no other (for example \"for game 1.13\"), is read as made "
            f"for it."))
    pick = next((x for x in outcomes if x[0] in said), None) or next(
        (x for x in outcomes if x[0].live), outcomes[0])
    src, offs, slots, refs = pick
    # A 2.06+ build's neighbours share most of its bytes at the same
    # offsets: a mod made for one CDUMM holds no copy of matches here
    # almost wholly, and the few changes that moved land on other values
    # with every original matching (measured: up to 197 bits of evidence
    # on questinfo, 2.07 against 2.07.03). Only the mod naming the game
    # version settles that, or a change on a byte that version doesn't
    # have there; a held neighbour is compared above instead.
    unheld = _unheld_neighbours(src, [s for s, _o in located],
                                _plain_spans(chs, offs))
    if unheld and src not in said and weak:
        res.unheld = list(unheld)
        return only_sure("R-UNHELD", (
            f"'{mod_name}': {game_file}: its {len(weak)} change(s) match game "
            f"{src.label}, but {stem} differs on "
            f"{', '.join('game ' + g for g in unheld)}, which CDUMM holds "
            f"no copy of: a mod made for one of those would match here "
            f"too, with some changes on other values. A mod whose text says "
            f"plainly which one game version it is for, and names no other "
            f"(for example \"for game {_num(src.label)}\"), is read as made "
            f"for it."))
    return finish(src, slots, refs)


def _verify(res: GroupResult, lazy, game: str, item_keys) -> None:
    """Stage 7: build the intents alone and read every value back."""
    from cdumm.engine import format3_207 as E
    batch = [E.BatchIntent(res.mod_id, res.mod_name, i, em.intent)
             for i, em in enumerate(res.emitted)]
    tbl = lazy.table
    out = E.build_table_207(lazy.stem + ".pabgb", tbl.body, tbl.header,
                            batch, policy=lazy.policy, game=game,
                            item_keys=item_keys)
    bad: dict[int, str] = {bi.seq: why for bi, why in out.refused}
    if out.new_body and len(bad) < len(batch):
        try:
            nt = C.frame_table(out.new_body, out.new_header or tbl.header,
                               tbl.fields, tbl.frame.key_size,
                               table=lazy.stem)
        except C.CodecError as exc:
            nt = None
            for i in range(len(batch)):
                bad.setdefault(i, f"the built table didn't frame ({exc})")
        for i, em in enumerate(res.emitted):
            if i in bad or nt is None:
                continue
            try:
                got = C.get(nt.tree(em.key), em.path).raw
            except C.CodecError as exc:
                bad[i] = f"its value couldn't be read back ({exc})"
                continue
            if got != em.expected:
                bad[i] = (f"the engine wrote {got.hex()}, not "
                          f"{em.expected.hex()}")
    elif not out.new_body:
        for i in range(len(batch)):
            bad.setdefault(i, "the engine wrote nothing")
    if not bad:
        return
    dead_keys = {res.emitted[i].key for i in bad}
    keep, refs = [], []
    for i, em in enumerate(res.emitted):
        if i in bad:
            refs.append(Refusal("R-ENGINE", em.changes, (
                f"'{res.mod_name}': {res.game_file}: "
                f"{em.intent.entry or em.key}.{em.path}: {bad[i]}")))
        elif em.key in dead_keys:
            refs.append(Refusal("R-SIBLING", em.changes, (
                f"'{res.mod_name}': {res.game_file}: "
                f"{em.intent.entry or em.key}.{em.path} was left out with "
                f"another refused change to the record")))
        else:
            keep.append(em)
    res.emitted = keep
    res.refusals.extend(refs)
