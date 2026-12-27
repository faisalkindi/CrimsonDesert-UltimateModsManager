"""A whole game 2.06+ data table a mod ships, as Format 3 intents.

Since game 2.06 CDUMM changes a data table only through its Format 3
engine (``format3_207.build_table_207``), and the runtime route serves
a changed table only when that engine built it again from the mods'
intents (``runtime_apply.table_write_refusals``). A mod that ships a
whole ``<table>.staticinfobody`` + ``.staticinfoheader`` (NPC Wardrobe
Unlocked: all 1,703 records of game 2.07.03's partprefabdyeslotinfo
byte for byte, then 872 new ones) was therefore left out whole.

``translate`` turns such a pair into intents against the table of the
installed game, record by record:

* a record whose name and bytes are the game's needs nothing;
* a record of the game the mod changed becomes ``set`` intents of the
  values that differ, each as deep as the two records have the same shape
  (so another mod's changes to the rest of a list stay), or of whole
  top-level fields where the engine doesn't take those; a record
  whose name changed is refused (Format 3 can't
  rename a record);
* a record the mod added becomes a ``new_record`` copied from the
  record before it in the shipped body (so it lands where the mod put
  it) with ``set`` patches for the fields that differ from that record;
* a record of the game the mod left out becomes ``delete_record``.

The diff is against the installed game's table, so it is the mod's own
only where the game itself didn't change the table since the build the
mod was made on. ``table_drift_207`` knows which records the game changed,
added or took out since each older build CDUMM pins:

* a record it never touched differs because of the mod: it is written;
* a record that is an older build's byte for byte, one the game added
  since and the shipped table lacks, or one the game took out since and
  the shipped table still has, is the game's own older state: the
  installed game's is kept, and it is no change of the mod;
* a record the game touched and the mod changed too can only be told
  apart when the rest of the shipped table shows it was made on the
  current build (it has the current bytes where the builds differ, and
  an older build's nowhere). Else it is refused with that reason.

Where the drift from an older build isn't known, every record the shipped
table holds differently or lacks is refused; records it adds are written.

A body shipped without its header is read with the game's own, when every
record still fits it.

The intents are then run through the engine on the game's table
(``format3_207.dry_run``) and every record of the result is compared
with the shipped one, key by key (name and payload bytes). Any record
the engine refused, or built differently, has its intents dropped and
the reason kept; what is returned builds exactly the shipped records.

Only a table the installed game's write policy lists, on the bytes it
pins, is translated (``table_lazy_206.open_lazy``), and the shipped
pair must frame and tile under that build's layout; anything else is
refused with the reason, because the shipped bytes can't be told apart
from another game build's.
"""
from __future__ import annotations

import dataclasses
import json
import logging
import math
from collections.abc import Callable, Container
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from cdumm.archive.table_ext import strip_table_ext
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import (
    _apply_field_aliases,
    _parse_intents_block,
)
from cdumm.engine.record_fields_207 import MESH_NAMED, by_mesh
from cdumm.engine.table_lazy_206 import open_lazy
from cdumm.semantic.table_frame import ORDINAL_SIZE

logger = logging.getLogger(__name__)

__all__ = ["ShippedTable", "translate"]


@dataclass
class ShippedTable:
    """What ``translate`` made of one shipped table."""

    stem: str
    #: the Format 3 target the intents are for (``<stem>.pabgb``)
    target: str
    #: Format 3 intents, as a mod's JSON gives them, in the order they
    #: apply
    intents: list[dict] = field(default_factory=list)
    same: int = 0
    changed: int = 0
    added: int = 0
    removed: int = 0
    #: records the shipped table holds as an older game build did; the
    #: installed game's are kept
    older: int = 0
    #: records (or the whole table) that weren't translated, with why
    refused: list[str] = field(default_factory=list)
    #: the whole table was refused (``intents`` is then empty)
    why: str | None = None
    #: ``why`` is that the game's own table isn't one CDUMM may write now
    #: (mods installed in place changed it, or a newer game), which says
    #: nothing about the shipped one
    unchecked: bool = False
    #: the table the intents build is byte for byte the shipped one
    identical: bool = False
    #: added records that get the name of their mesh file instead of the
    #: shipped one (``record_fields_207.by_mesh``)
    renamed: int = 0
    #: the changes add, remove or resize records
    resizes: bool = False

    @property
    def records_done(self) -> int:
        return self.changed + self.added + self.removed

    def summary(self, game: str) -> str:
        """One line for the import report."""
        if self.why:
            return f"{self.stem}: {self.why}"
        parts = [f"{self.same:,} record(s) the same as {game}'s"]
        if self.changed:
            parts.append(f"{self.changed:,} changed")
        if self.added:
            parts.append(f"{self.added:,} added")
        if self.removed:
            parts.append(f"{self.removed:,} removed")
        if self.older:
            parts.append(f"{self.older:,} the game has updated since (the "
                         f"game's own are kept)")
        out = (f"{self.stem}: shipped whole; {', '.join(parts)}, written as "
               f"{len(self.intents):,} Format 3 intent(s)")
        if self.intents:
            out += (" (the table CDUMM builds from them is byte for byte "
                    "the shipped one)" if self.identical else
                    f" ({self.renamed:,} of the added records get the name "
                    f"of their mesh file, as the game's own have; apart "
                    f"from that each of these records is built byte for "
                    f"byte as shipped)" if self.renamed else
                    " (each of these records is built byte for byte as "
                    "shipped)")
        if self.refused:
            shown = "; ".join(self.refused[:3])
            more = len(self.refused) - 3
            out += (f"; {len(self.refused):,} record(s) not written: {shown}"
                    + (f"; and {more:,} more" if more > 0 else ""))
        return out


class _NoJson(ValueError):
    """A value Format 3 can't give in JSON (the reason)."""


def _js(n: C.Node) -> Any:
    """``n``'s value as the JSON ``format3_207`` sets it from."""
    k = n.kind
    if k == C.INT:
        return n.value
    if k == C.FLOAT:
        v = n.value
        if not math.isfinite(v):
            raise _NoJson(f"{v!r} isn't a number JSON can carry")
        return v
    if k == C.CSTRING:
        try:
            return n.value.decode("utf-8")
        except UnicodeDecodeError:
            raise _NoJson("a string that isn't UTF-8") from None
    if k == C.BYTES:
        return n.value.hex()
    if k in (C.LIST, C.ARRAY):
        return [_row_js(c) for c in n.children]
    if k == C.STRUCT:
        return {name: _js(c) for name, c in zip(n.names, n.children)}
    if k == C.OPT:
        return None if len(n.children) < 2 else _js(n.children[1])
    raise _NoJson(f"a {n.kind_name} value ({n.desc}), which Format 3 "
                  f"can't set")


def _row_js(n: C.Node) -> Any:
    """A list's element: its value, or, where that holds a variant (a drop
    of a drop set), every value inside it under its path."""
    try:
        return _js(n)
    except _NoJson:
        if n.kind != C.STRUCT:
            raise
        out: dict[str, Any] = {}
        _flat(n, "", out)
        return out


def _flat(n: C.Node, path: str, out: dict[str, Any]) -> None:
    if n.children is None or n.kind in (C.LIST, C.ARRAY):
        out[path] = _js(n)
    elif n.kind == C.OPT and len(n.children) < 2:
        out[path] = None
    elif n.kind == C.VARIANT and n.children[0].value != 0:
        # Format 3 builds only case 0 (an item's drop, no condition)
        raise _NoJson(f"case {n.children[0].value} of a variant ({n.desc}), "
                      f"which Format 3 can't set")
    else:
        for name, c in zip(n.names, n.children):
            if n.kind != C.OPT or c is not n.children[0]:
                _flat(c, f"{path}.{name}" if path else name, out)


def _field_sets(tree: C.Node, base: C.Node, fine: bool,
                skip: Container[str] = ()) -> list[dict]:
    """``{"field", "new"}`` sets that make ``base`` into ``tree``: with
    ``fine`` of the smallest values that differ (one number of a list's
    third row, so another mod's change to its second stays), else of every
    top-level field that does. ``skip``: top-level fields to leave out."""
    out: list[dict] = []

    def differ(path: str, a: C.Node, b: C.Node) -> None:
        if a.encode() == b.encode():
            return
        if fine and _same_shape(a, b):
            rows = a.kind in (C.LIST, C.ARRAY)
            for i, (x, y) in enumerate(zip(a.children, b.children)):
                differ(f"{path}[{i}]" if rows else f"{path}.{a.names[i]}",
                       x, y)
            return
        try:
            if fine and a.kind == b.kind == C.LIST \
                    and 0 < len(b.children) < len(a.children) \
                    and all(x.encode() == y.encode()
                            for x, y in zip(a.children, b.children)):
                out.extend([{"field": path, "op": "array_append",
                             "new": _row_js(c)}
                            for c in a.children[len(b.children):]])
                return
            out.append({"field": path, "new": _js(a)})
        except _NoJson as exc:
            raise _NoJson(f"field {path} holds {exc}") from None
    for name, a, b in zip(tree.names, tree.children, base.children):
        if name not in skip:
            differ(name, a, b)
    return out


def _worked_out(tree: C.Node, base: C.Node, spec: dict) -> set[str]:
    """The fields the engine works out itself once a mod changes what they
    are the sum of (a drop set's total rate, ``table_names_207.
    totals_spec``), and which hold that sum in ``tree``. An explicit set of
    one would stand even where another mod adds a row to the same list."""
    from cdumm.engine import table_names_207 as N

    def parts(t: C.Node, lname: str, member: str) -> list:
        return [N._peek(e, member)
                for e in t.children[t.names.index(lname)].children]
    out = set()
    for name, (lname, member) in spec.items():
        now = parts(tree, lname, member)
        if now != parts(base, lname, member) \
                and all(isinstance(v, int) for v in now) \
                and tree.children[tree.names.index(name)].value == sum(now):
            out.add(name)
    return out


def _same_shape(a: C.Node, b: C.Node) -> bool:
    """Whether ``a`` differs from ``b`` only somewhere inside."""
    if a.children is None or b.children is None or a.kind != b.kind \
            or len(a.children) != len(b.children):
        return False
    if a.kind in (C.LIST, C.ARRAY):
        return True
    # an optional's flag, or a variant's tag, says what follows it
    return a.names == b.names and (
        a.kind == C.STRUCT
        or a.children[0].encode() == b.children[0].encode())


def _payload(t: C.Table, rec: C.Record) -> bytes:
    off, size = rec.span
    return bytes(t.body[off + t.frame.key_size + ORDINAL_SIZE:off + size])


def _name(rec: C.Record) -> str:
    try:
        return rec.name.decode("utf-8")
    except UnicodeDecodeError:
        raise _NoJson("its name isn't UTF-8") from None


def translate(stem: str, vanilla_body: bytes, vanilla_header: bytes,
              body: bytes, header: bytes | None, *,
              game: str = "") -> ShippedTable:
    """The shipped ``body``/``header`` of table ``stem`` as Format 3
    intents against the game's ``vanilla_body``/``vanilla_header``.
    ``header`` is ``None`` when the mod doesn't ship it."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine import format3_207 as E
    from cdumm.engine import table_names_207 as N

    stem = strip_table_ext(stem)
    out = ShippedTable(stem, f"{stem}.pabgb")
    lz, why = open_lazy(stem, vanilla_body, vanilla_header)
    if lz is None:
        out.why = (f"the game's own {stem} can't be written: {why}")
        out.unchecked = True
        return out
    game = game or F.game_label(policy=lz.policy)
    vt = lz.table
    no_header = header is None
    if header is None:
        header = vanilla_header
    needs_header = ("the mod ships it without its header "
                    "(.staticinfoheader), and its records don't fit the "
                    "game's own header, so CDUMM can't read it")
    try:
        st = C.frame_table(body, header, vt.fields, vt.frame.key_size,
                           table=f"{stem} (shipped)")
    except C.TableRefused as exc:
        if no_header:
            out.why = needs_header
            return out
        out.why = (f"the shipped table doesn't read as {game}'s {stem} "
                   f"({exc.reason}), so it was probably made for another "
                   f"game build, or the file is damaged")
        return out
    if bytes(body) == bytes(vanilla_body) \
            and bytes(header) == bytes(vanilla_header):
        out.same = len(vt.records)
        out.identical = True
        return out
    shipped_keys = [r.key for r in st.records]
    if len(set(shipped_keys)) != len(shipped_keys):
        out.why = "the shipped table holds a key twice"
        return out
    for r in st.records:
        try:
            st.tree(r.key)
        except C.TableRefused as exc:
            if no_header:
                out.why = needs_header
                return out
            out.why = (f"record {r.key} of the shipped table doesn't read "
                       f"with {game}'s {stem} layout ({exc.reason}), so it "
                       f"was probably made for another game build, or the "
                       f"file is damaged")
            return out

    totals = N.totals_spec(lz.layout, lz.cls)
    vkeys = {r.key for r in vt.records}
    by_key: dict[int, list[dict]] = {}
    kind: dict[int, str] = {}
    refused: dict[int, str] = {}
    drift = _Drifts(stem, vanilla_body, vanilla_header, lz.policy.game, st,
                    vt)
    for r in vt.records:
        if not st.has(r.key):
            whose = drift.missing(r.key)
            if whose == GAME:
                out.older += 1
                continue
            kind[r.key] = "removed"
            if whose == UNSURE:
                refused[r.key] = (
                    f"the shipped table doesn't hold it, but the game "
                    f"changed {stem} between builds ({drift.builds} hold "
                    f"other bytes than {game}), so it may be a record the game "
                    f"added after the build the mod was made on; it isn't "
                    f"deleted")
                continue
            by_key[r.key] = [{"op": "delete_record", "key": r.key}]
    #: record -> its intents, fine or by whole fields (``_field_sets``)
    make: dict[int, Callable[[bool], list[dict]]] = {}
    prev: int | None = None
    skipped: set[int] = set()
    for r in st.records:
        key = r.key
        try:
            if key in vkeys:
                v = vt.record(key)
                if r.name == v.name and _payload(st, r) == _payload(vt, v):
                    out.same += 1
                    continue
                whose = drift.differs(key)
                if whose == GAME:
                    out.older += 1
                    continue
                kind[key] = "changed"
                if whose == UNSURE:
                    raise _NoJson(
                        f"the shipped table holds it differently, but the "
                        f"game changed {stem} between builds ({drift.builds} "
                        f"hold other bytes than {game}), so the difference may be "
                        f"the game's own update to it, which writing it "
                        f"would undo; without the table of the build the mod "
                        f"was made on CDUMM can't tell, so it isn't written")
                if r.name != v.name:
                    raise _NoJson(
                        f"the mod renames it from "
                        f"{v.name.decode('utf-8', 'replace')!r} to "
                        f"{r.name.decode('utf-8', 'replace')!r}, and Format "
                        f"3 can't rename a record")
                make[key] = partial(_changed, key, st.tree(key),
                                    vt.tree(key), totals)
                by_key[key] = make[key](True)
            else:
                if drift.extra(key) == GAME:
                    out.older += 1
                    skipped.add(key)
                    continue
                kind[key] = "added"
                if prev is None:
                    raise _NoJson("it comes before every record of the "
                                  "game's table, so there's no record to "
                                  "copy it from")
                # The engine runs record ops before field sets, so a copy
                # of a game record is a copy of the game's bytes, whatever
                # the shipped table (or the drift rule) does to that
                # record: its patches are what differs from those.
                base = vt.tree(prev) if prev in vkeys else st.tree(prev)
                make[key] = partial(_added, key, _name(r), prev,
                                    st.tree(key), base, totals)
                by_key[key] = make[key](True)
        except _NoJson as exc:
            refused[key] = str(exc)
        finally:
            # An older build's record isn't written, so nothing can be
            # copied from it.
            if key not in skipped:
                prev = key

    order = [r.key for r in vt.records if kind.get(r.key) == "removed"]
    order += [k for k in shipped_keys if k in kind]
    res = None
    for _ in range(8):
        _drop_orphans(by_key, refused, vkeys)
        intents = [it for k in order if k in by_key for it in by_key[k]]
        if not intents:
            break
        bad, res, out.renamed = _verify(
            E, stem, vanilla_body, vanilla_header, st, intents, game)
        if not bad:
            break
        for k, why_k in bad.items():
            was = by_key.pop(k, None)
            again = make.pop(k, None)
            try:
                coarse = again(False) if again else was
            except _NoJson:
                coarse = was
            if coarse != was:
                by_key[k] = coarse
            else:
                refused.setdefault(k, why_k)
        res = None
    else:
        for k in by_key:
            refused.setdefault(k, "CDUMM couldn't build the table from the "
                                  "intents")
        by_key.clear()

    out.intents = [it for k in order if k in by_key for it in by_key[k]]
    for k in by_key:
        setattr(out, kind[k], getattr(out, kind[k]) + 1)
    out.refused = [f"record {k} ({_label(st, vt, k)}): {w}"
                   for k, w in refused.items()]
    out.resizes = res is not None and res.shape == "rebuild"
    if res is None:
        out.renamed = 0
    out.identical = not no_header and bool(out.intents) and res is not None and \
        res.new_body == bytes(body) and res.new_header == bytes(header)
    return out


#: whose a difference between a shipped table and the game's is
MOD, GAME, UNSURE = "mod", "game", "unsure"


class _Drifts:
    """Tells the mod's changes in the shipped table ``st`` from the game's
    own updates to ``stem`` (``table_drift_207``; the module doc)."""

    def __init__(self, stem: str, body: bytes, header: bytes, policy: str,
                 st: C.Table, vt: C.Table) -> None:
        from cdumm.engine import table_drift_207 as D
        self.builds = _other_builds(stem, body, header)
        self.known = D.between(
            stem, policy, [b for b in self.builds.split(", ") if b])
        self._digest = lambda t, k: D.digest(t.record(k).name,
                                             _payload(t, t.record(k)))
        self._st = st
        self.current = self.known is not None and all(
            self._made_on_this(d, vt) for d in self.known)

    def _made_on_this(self, d, vt: C.Table) -> bool:
        """Whether where this build and ``d``'s differ, the shipped table
        has this build's records and none of the older ones."""
        st, same = self._st, 0
        for k in (*d.changed, *d.new):
            if st.has(k) and vt.has(k):
                got = self._digest(st, k)
                if got == d.changed.get(k):
                    return False
                same += got == self._digest(vt, k)
        for k, old in d.gone.items():
            if st.has(k) and self._digest(st, k) == old:
                return False
        return same > 0

    def missing(self, key: int) -> str:
        """Why the shipped table lacks a record of the game."""
        if self.known is None:
            return UNSURE
        if self.current or not any(key in d.new for d in self.known):
            return MOD
        return GAME

    def differs(self, key: int) -> str:
        """Why the shipped table holds a record of the game differently."""
        if self.known is None:
            return UNSURE
        old = {d.changed[key] for d in self.known if key in d.changed}
        if not old:
            return MOD
        if self._digest(self._st, key) in old:
            return GAME
        return MOD if self.current else UNSURE

    def extra(self, key: int) -> str:
        """Why the shipped table has a record the game doesn't."""
        old = {d.gone[key] for d in self.known or () if key in d.gone}
        return GAME if old and self._digest(self._st, key) in old else MOD


def _changed(key: int, tree: C.Node, base: C.Node, totals: dict,
             fine: bool) -> list[dict]:
    return [{"key": key, "op": "set", **s} for s in _field_sets(
        tree, base, fine, _worked_out(tree, base, totals))]


def _added(key: int, name: str, source: int, tree: C.Node, base: C.Node,
           totals: dict, fine: bool) -> list[dict]:
    skip = _worked_out(tree, base, totals) if fine else ()
    sets = _field_sets(tree, base, fine, skip)
    if any("op" in s for s in sets):
        # a new record's patches only set values
        sets = _field_sets(tree, base, False, skip)
    return [{"op": "new_record", "source_key": source, "new_key": key,
             "new_name": name, "patches": sets}]


def _other_builds(stem: str, body: bytes, header: bytes) -> str:
    """The game builds before this one (the newest whose pins are these
    bytes) that CDUMM pins ``stem`` on with other bytes (``"2.07,
    2.07.01"``): the builds a mod's shipped table may have been made on
    that the game has updated since. ``""`` when there are none."""
    import hashlib

    from cdumm.engine import format3_206 as F
    sha = (hashlib.sha256(body).hexdigest(),
           hashlib.sha256(header).hexdigest())
    pinned = [p for p in F.load_policies() if stem in p.tables]
    this = F.policy_for(stem, body, header)
    if this is None:
        return ""
    now = F._policy_sort_key(this.game)
    other = [p.game for p in pinned
             if F._policy_sort_key(p.game) < now
             and (p.tables[stem].pabgb_sha256,
                  p.tables[stem].pabgh_sha256) != sha]
    return ", ".join(sorted(other, key=F._policy_sort_key))


def _drop_orphans(by_key: dict[int, list[dict]],
                  refused: dict[int, str], vkeys: set[int]) -> None:
    """A record copied from an added one that isn't written isn't written
    either. A copy of a game record (``vkeys``) copies the game's bytes,
    so it doesn't need that record's changes written."""
    while True:
        gone = [k for k, its in by_key.items()
                if its[0].get("source_key") in refused
                and its[0].get("source_key") not in vkeys]
        if not gone:
            return
        for k in gone:
            src = by_key.pop(k)[0]["source_key"]
            refused[k] = f"it is copied from record {src}, which isn't written"


def _label(st: C.Table, vt: C.Table, key: int) -> str:
    t = st if st.has(key) else vt
    return t.record(key).name.decode("utf-8", "replace") or str(key)


def _verify(E, stem: str, vb: bytes, vh: bytes, st: C.Table,
            intents: list[dict], game: str
            ) -> tuple[dict[int, str], Any, int]:
    """Records whose intents the engine refused, or whose built bytes
    aren't the shipped ones, with why (empty when all are right), the
    engine's result, and how many records it named after their mesh file."""
    target = f"{stem}.pabgb"
    its = _parse_intents_block(json.loads(json.dumps(intents)),
                               target=target)
    _apply_field_aliases(target, its)
    val, res = E.dry_run(target, vb, vh, its, game=game)
    bad: dict[int, str] = {}
    for it, why in val.skipped:
        k = (it.clone or {}).get("new_key", it.key)
        bad.setdefault(k, why)
    if bad:
        return bad, res, 0
    if not res.new_body:
        return {i.get("new_key", i.get("key")):
                "CDUMM couldn't build the table from the intents"
                for i in intents}, res, 0
    nt = C.frame_table(res.new_body, res.new_header, st.fields,
                       st.frame.key_size, table=f"{stem} (built)")
    keys = {i.get("new_key", i.get("key")) for i in intents}
    renamed = 0
    for k in keys:
        if not st.has(k):
            if nt.has(k):
                bad[k] = "the built table still holds it"
            continue
        if not nt.has(k):
            bad[k] = (
                "its key isn't the one of its mesh file, so the game would "
                "never find it" if stem == MESH_NAMED
                else "the built table doesn't hold it")
            continue
        a, b = st.record(k), nt.record(k)
        if _payload(st, a) != _payload(nt, b) \
                or a.name != b.name and not _mesh_name(stem, st, k, b.name):
            bad[k] = ("the record CDUMM builds from the intents isn't the "
                      "shipped one byte for byte")
        elif a.name != b.name:
            renamed += 1
    return bad, res, renamed


def _mesh_name(stem: str, st: C.Table, key: int, name: bytes) -> bool:
    """Whether ``name`` is the one the mesh file of the shipped record
    ``key`` gives it."""
    if stem != MESH_NAMED:
        return False
    mesh = _js(st.tree(key).child("_meshFileName"))
    return by_mesh(key, None, mesh) == (key, name.decode("utf-8", "replace"))


def as_target(shipped: ShippedTable, source: str) -> dict:
    """A Format 3 ``targets`` entry for ``shipped``'s intents."""
    return dataclasses.asdict(_Target(shipped.target, shipped.intents,
                                      source))


@dataclass
class _Target:
    file: str
    intents: list[dict]
    #: the archive file(s) the intents were read from (for people; the
    #: Format 3 parser ignores it)
    cdumm_shipped_table: str
