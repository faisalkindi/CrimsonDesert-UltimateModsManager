"""Which members of game 2.07 tables can name a record of which table:
the reference catalog (``schemas/refs/<policy>.json.gz``).

``tools/derive_ref_catalog_207.py`` writes it from the game's own tables
(the base table and every DLC copy): for every member leaf at every
depth, keyed by its context path, the tables whose keys hold every value
the game has there. ``format3_207`` reads it to leave out a change that
would name a record whose add was refused in the same Apply.

A context path is the member's layout path with every list or array
index written ``[]``, every VARIANT written ``name<t>`` (``t`` its tag
now), every STRUCT that has VARIANT children written
``name{c=t,...}`` with those children's tags, an OPT's value as
``.value``, and a LocalizableString as its ``.index`` only. A view
suffix follows: none for a whole number (its unsigned value), ``@0`` and
``@4`` for the halves of an 8-byte one, ``@off`` for the u32 at every
4-byte step of a byte value. 0 and all ones are never keys.

An entry is a tuple of table stems:

* ``()``: proven not a reference (the game holds values there that are
  no key of any table);
* ``(T,)`` or ``(T1, T2, ...)``: the member may name a record of each;
* ``("~T1", "~T2", ...)``: loose, the values there are keys of each
  ``T`` beyond what chance gives, though not all of them (or all of one
  copy's: the base table's or one DLC copy's);
* absent (``UNKNOWN``): the game holds no value there.
"""
from __future__ import annotations

import gzip
import json
import logging
import re
import struct
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from cdumm.engine import table_codec_206 as C

logger = logging.getLogger(__name__)

__all__ = ["LOOSE", "MAX_BLOB", "UNKNOWN", "catalog_for", "ctx_of",
           "judge", "load", "plan_id", "scope_of", "scope_of_holder",
           "single_targets_of", "targets_of", "views", "walk"]

#: the generator catalogues the u32 views of a byte value only below
#: this offset; a view past it has no entry (``UNKNOWN``)
MAX_BLOB = 256
#: a member the catalog doesn't list
UNKNOWN = None
#: the prefix of a loose entry's table
LOOSE = "~"

_CACHE: dict[str, dict[str, dict[str, tuple[str, ...]]]] = {}
_LOCK = threading.Lock()


def _dirs() -> list[Path]:
    here = Path(__file__).resolve()
    dirs = [here.parents[2] / "schemas" / "refs",
            here.parents[3] / "schemas" / "refs"]
    if getattr(sys, "frozen", False):
        dirs.insert(0, Path(sys._MEIPASS) / "schemas" / "refs")
    return dirs


def available() -> list[str]:
    """The policy ids a catalog ships for, newest first."""
    found = {p.name[:-len(".json.gz")] for d in _dirs() if d.is_dir()
             for p in d.glob("*.json.gz")}

    def order(s: str) -> tuple:
        return tuple(int(x) if x.isdigit() else -1 for x in s.split("."))
    return sorted(found, key=order, reverse=True)


def load(layouts: str | None) -> dict[str, dict[str, tuple[str, ...]]]:
    """The catalog of the write policy ``layouts`` (``"2.07.02"``):
    stem -> context path -> entry. ``{}`` when none ships for it (then
    every member is checked as ``UNKNOWN``; said once in the log)."""
    if not layouts:
        return {}
    got = _CACHE.get(layouts)
    if got is not None:
        return got
    with _LOCK:
        got = _CACHE.get(layouts)
        if got is not None:
            return got
        got = {}
        for d in _dirs():
            p = d / f"{layouts}.json.gz"
            if not p.is_file():
                continue
            try:
                with gzip.open(p, "rt", encoding="utf-8") as f:
                    raw = json.load(f)
                got = {s: {c: tuple(t) for c, t in m.items()}
                       for s, m in raw["tables"].items()}
            except Exception:
                logger.warning("reference catalog %s couldn't be read", p,
                               exc_info=True)
                got = {}
            break
        if not got:
            logger.info("no reference catalog for game tables %s: every "
                        "member is checked as one that may name any table",
                        layouts)
        _CACHE[layouts] = got
        return got


def latest() -> str | None:
    """The newest policy id a catalog ships for."""
    got = available()
    return got[0] if got else None


def plan_id(layouts: str | None) -> str | None:
    """The catalog that orders the builds of write policy ``layouts``:
    its own when one loads, else the newest that ships (build order
    only; the check itself reads ``layouts``' own catalog)."""
    if layouts and load(layouts):
        return layouts
    return latest()


def catalog_for(stem: str, layouts: str | None
                ) -> Mapping[str, tuple[str, ...]]:
    """``stem``'s entries (context path -> entry); for a table the
    catalog doesn't hold, what ``format3_207_refs.REFS`` lists for it."""
    cat = load(layouts)
    got = cat.get(stem)
    if got is None and cat:
        from cdumm.engine.format3_207_refs import REFS
        if stem in REFS:
            return _ListedRefs(REFS[stem])
    return got or {}


class _ListedRefs(dict):
    """The entries of a table from its ``REFS``: layout path (with the
    ``@off`` of a view) -> entry, looked up by context path. A member not
    listed is ``UNKNOWN``, as in a catalog."""

    _TAGS = re.compile(r"<\d+>|\{[^{}]*\}")

    def __init__(self, refs: Mapping[str, object]):
        super().__init__()
        for path, one in refs.items():
            for r in one if isinstance(one, tuple) else (one,):
                if r.tag is None and r.sibling_tag is None:
                    at = "" if r.view is None else f"@{r.view}"
                    self[path + at] = (r.target,)

    def get(self, ctx, default=None):
        return super().get(self._TAGS.sub("", ctx), default)


def _bare(t: str) -> str:
    return t.removeprefix(LOOSE)


def single_targets_of(stem: str, layouts: str | None) -> set[str]:
    """The tables a member of ``stem`` names alone (an entry of one
    table, not loose): the edges the build order follows."""
    return {ts[0] for ts in catalog_for(stem, layouts).values()
            if len(ts) == 1 and not ts[0].startswith(LOOSE)}


def targets_of(stem: str, layouts: str | None) -> set[str]:
    """Every table a member of ``stem`` may name."""
    return {_bare(t) for ts in catalog_for(stem, layouts).values()
            for t in ts}


# ── context paths ───────────────────────────────────────────────────────


def _mark(n: C.Node) -> str:
    """The ``{name=tag,...}`` marker of a STRUCT with VARIANT children."""
    out = []
    for name, c in zip(n.plan[1], n.children):
        if c.plan[0] == C.VARIANT and c.children:
            out.append(f"{name}={int(c.children[0].value)}")
    return "{" + ",".join(out) + "}" if out else ""


def walk(n: C.Node, ctx: str, out: list) -> None:
    """Append ``(context path, leaf)`` for every member leaf under ``n``,
    ``ctx`` being ``n``'s own context path (``ctx_of``)."""
    ch = n.children
    if ch is None:
        out.append((ctx, n))
        return
    k = n.plan[0]
    if k == C.LIST or k == C.ARRAY:
        c2 = ctx + "[]"
        for c in ch:
            walk(c, c2, out)
    elif k == C.VARIANT:
        c2 = f"{ctx}<{int(ch[0].value)}>"
        names = n.plan[1]
        for i in range(1, len(ch)):
            walk(ch[i], f"{c2}.{names[i]}", out)
    elif k == C.OPT:
        if len(ch) > 1:
            walk(ch[1], ctx + ".value", out)
    elif k == C.STRUCT:
        if n.desc == "LocalizableString":
            # only the string id (``index``) is a member
            walk(ch[1], ctx + ".index", out)
            return
        c2 = ctx + _mark(n)
        for name, c in zip(n.plan[1], ch):
            walk(c, f"{c2}.{name}" if c2 else name, out)


def ctx_of(node: C.Node) -> str | None:
    """``node``'s context path in its record (None when it isn't in a
    record's tree any more, or is a VARIANT's tag, an OPT's flag, or a
    LocalizableString's category or text)."""
    segs = []
    n = node
    while n.parent is not None:
        p = n.parent
        i = next((j for j, c in enumerate(p.children or ()) if c is n),
                 None)
        if i is None:
            return None
        k = p.plan[0]
        if k == C.LIST or k == C.ARRAY:
            segs.append("[]")
        elif k == C.VARIANT:
            if i == 0:
                return None
            segs.append(f"<{int(p.children[0].value)}>.{p.plan[1][i]}")
        elif k == C.OPT:
            if i == 0:
                return None
            segs.append(".value")
        else:
            if p.desc == "LocalizableString" and i != 1:
                return None
            segs.append(f"{_mark(p)}.{p.plan[1][i]}")
        n = p
    s = "".join(reversed(segs))
    return s.removeprefix(".")


def scope_of(n: C.Node) -> C.Node:
    """The subtree whose context paths a write of leaf ``n`` can change:
    for a VARIANT's tag or an OPT's flag, the struct holding it (its
    marker names the tag), else the VARIANT or OPT itself; for any other
    leaf, the leaf."""
    p = n.parent
    if p is not None and p.plan[0] in (C.VARIANT, C.OPT) and p.children \
            and p.children[0] is n:
        return scope_of_holder(p)
    return n


def scope_of_holder(p: C.Node) -> C.Node:
    """The struct holding VARIANT or OPT ``p``, else ``p``."""
    q = p.parent
    if q is not None and q.plan[0] == C.STRUCT:
        return q
    return p


def views(leaf: C.Node) -> list[tuple[str, int, int]]:
    """``(suffix, unsigned value, all ones of that width)`` of a leaf: a
    whole number, plus ``@0``/``@4`` of an 8-byte one; the u32 at every
    4-byte step of a byte value (``@off``), however long."""
    k = leaf.plan[0]
    if k == C.INT:
        w = leaf.plan[2]
        ones = (1 << (8 * w)) - 1
        v = int(leaf.value) & ones
        out = [("", v, ones)]
        if w == 8:
            out.append(("@0", v & 0xFFFFFFFF, 0xFFFFFFFF))
            out.append(("@4", v >> 32, 0xFFFFFFFF))
        return out
    if k == C.BYTES or k == C.OPAQUE:
        b = leaf.value
        return [(f"@{o}", struct.unpack_from("<I", b, o)[0], 0xFFFFFFFF)
                for o in range(0, len(b) - 3, 4)]
    return []


# ── the judgement ───────────────────────────────────────────────────────


def judge(entry: tuple[str, ...] | None, v: int,
          failed: Mapping[str, Iterable[int]],
          live_in: Callable[[str, int], bool] | None = None,
          live_any: Callable[[int], bool] | None = None) -> str | None:
    """The table whose refused add value ``v`` at a member with catalog
    ``entry`` names (the change is refused), or None (it names nothing
    refused). ``failed``: stem -> the keys whose every add in this Apply
    was refused. ``live_in(T, v)``: ``v`` is a key of ``T`` (its game
    table, a DLC copy, or added in this Apply); ``live_any(v)``: of any
    table. Without them nothing counts as live (the strict answer)."""
    if entry is UNKNOWN:
        hit = sorted(t for t, d in failed.items() if v in d)
        if not hit or (live_any is not None and live_any(v)):
            return None
        return hit[0]
    if not entry:
        return None
    if entry[0].startswith(LOOSE):
        hit = [t for t in map(_bare, entry) if v in failed.get(t, ())]
        if not hit or (live_any is not None and live_any(v)):
            return None
        return hit[0]
    hit = [t for t in entry if v in failed.get(t, ())]
    if not hit:
        return None
    if len(entry) > 1 and live_in is not None and any(
            live_in(t, v) for t in entry if t not in hit):
        return None
    return hit[0]
