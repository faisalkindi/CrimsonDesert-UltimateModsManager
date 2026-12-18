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
* a record of the game the mod changed becomes ``set`` intents, one per
  top-level field that differs (the field's whole value, read with the
  layout); a record whose name changed is refused (Format 3 can't
  rename a record);
* a record the mod added becomes a ``new_record`` copied from the
  record before it in the shipped body (so it lands where the mod put
  it) with ``set`` patches for the fields that differ from that record;
* a record of the game the mod left out becomes ``delete_record``.

The diff is against the installed game's table, so it is the mod's own
only when the mod was made on those bytes. When the game's table differs
between the builds CDUMM pins (``schemas/layouts/writable``: 2.07.03's
iteminfo, storeinfo and itemgroupinfo aren't 2.07.01's), a shipped table
may have been made on an older build, and then a record it holds
differently, or leaves out, may be the game's own update (2.07.01's
itemgroupinfo, shipped as is, "changes" 21 records and "removes" 18818
ItemGroup_christmas on 2.07.03; its iteminfo "removes" 5 items).
Those records are refused with that reason; records the mod adds (keys
the game's table doesn't hold) are still written. A table the same on
every pinned build (partprefabdyeslotinfo, 2.06.1 to 2.07.03) is
translated whole.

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
from dataclasses import dataclass, field
from typing import Any

from cdumm.archive.table_ext import strip_table_ext
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import (
    _apply_field_aliases,
    _parse_intents_block,
)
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
    #: records (or the whole table) that weren't translated, with why
    refused: list[str] = field(default_factory=list)
    #: the whole table was refused (``intents`` is then empty)
    why: str | None = None
    #: the table the intents build is byte for byte the shipped one
    identical: bool = False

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
        out = (f"{self.stem}: shipped whole; {', '.join(parts)}, written as "
               f"{len(self.intents):,} Format 3 intent(s)")
        if self.intents:
            out += (" (the table CDUMM builds from them is byte for byte "
                    "the shipped one)" if self.identical else
                    " (the table CDUMM builds from them holds the shipped "
                    "records, each byte for byte)")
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
        return [_js(c) for c in n.children]
    if k == C.STRUCT:
        return {name: _js(c) for name, c in zip(n.names, n.children)}
    if k == C.OPT:
        return None if len(n.children) < 2 else _js(n.children[1])
    raise _NoJson(f"a {n.kind_name} value ({n.desc}), which Format 3 "
                  f"can't set")


def _field_sets(tree: C.Node, base: C.Node) -> list[dict]:
    """``{"field", "new"}`` for every top-level field of ``tree`` whose
    bytes differ from ``base``'s."""
    out = []
    for name, a, b in zip(tree.names, tree.children, base.children):
        if a.encode() != b.encode():
            try:
                out.append({"field": name, "new": _js(a)})
            except _NoJson as exc:
                raise _NoJson(f"field {name} holds {exc}") from None
    return out


def _payload(t: C.Table, rec: C.Record) -> bytes:
    off, size = rec.span
    return bytes(t.body[off + t.frame.key_size + ORDINAL_SIZE:off + size])


def _name(rec: C.Record) -> str:
    try:
        return rec.name.decode("utf-8")
    except UnicodeDecodeError:
        raise _NoJson("its name isn't UTF-8") from None


def translate(stem: str, vanilla_body: bytes, vanilla_header: bytes,
              body: bytes, header: bytes, *, game: str = "") -> ShippedTable:
    """The shipped ``body``/``header`` of table ``stem`` as Format 3
    intents against the game's ``vanilla_body``/``vanilla_header``."""
    from cdumm.engine import format3_206 as F
    from cdumm.engine import format3_207 as E

    stem = strip_table_ext(stem)
    out = ShippedTable(stem, f"{stem}.pabgb")
    lz, why = open_lazy(stem, vanilla_body, vanilla_header)
    if lz is None:
        out.why = (f"the game's own {stem} can't be written: {why}")
        return out
    game = game or F.game_label(policy=lz.policy)
    vt = lz.table
    try:
        st = C.frame_table(body, header, vt.fields, vt.frame.key_size,
                           table=f"{stem} (shipped)")
    except C.TableRefused as exc:
        out.why = (f"the shipped table doesn't read as {game}'s {stem} "
                   f"({exc.reason}), so it was probably made for another "
                   f"game build")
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
            out.why = (f"record {r.key} of the shipped table doesn't read "
                       f"with {game}'s {stem} layout ({exc.reason}), so it "
                       f"was probably made for another game build")
            return out

    vkeys = {r.key for r in vt.records}
    by_key: dict[int, list[dict]] = {}
    kind: dict[int, str] = {}
    refused: dict[int, str] = {}
    drift = _other_builds(stem, vanilla_body, vanilla_header)
    for r in vt.records:
        if not st.has(r.key):
            kind[r.key] = "removed"
            if drift:
                refused[r.key] = (
                    f"the shipped table doesn't hold it, but the game "
                    f"changed {stem} between builds ({drift} hold other "
                    f"bytes than {game}), so it may be a record the game "
                    f"added after the build the mod was made on; it isn't "
                    f"deleted")
                continue
            by_key[r.key] = [{"op": "delete_record", "key": r.key}]
    prev: int | None = None
    for r in st.records:
        key = r.key
        try:
            if key in vkeys:
                v = vt.record(key)
                if r.name == v.name and _payload(st, r) == _payload(vt, v):
                    out.same += 1
                    continue
                kind[key] = "changed"
                if drift:
                    raise _NoJson(
                        f"the shipped table holds it differently, but the "
                        f"game changed {stem} between builds ({drift} hold "
                        f"other bytes than {game}), so the difference may be "
                        f"the game's own update to it, which writing it "
                        f"would undo; without the table of the build the mod "
                        f"was made on CDUMM can't tell, so it isn't written")
                if r.name != v.name:
                    raise _NoJson(
                        f"the mod renames it from "
                        f"{v.name.decode('utf-8', 'replace')!r} to "
                        f"{r.name.decode('utf-8', 'replace')!r}, and Format "
                        f"3 can't rename a record")
                sets = _field_sets(st.tree(key), vt.tree(key))
                by_key[key] = [{"key": key, "field": s["field"], "op": "set",
                                "new": s["new"]} for s in sets]
            else:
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
                by_key[key] = [{
                    "op": "new_record", "source_key": prev, "new_key": key,
                    "new_name": _name(r),
                    "patches": _field_sets(st.tree(key), base)}]
        except _NoJson as exc:
            refused[key] = str(exc)
        finally:
            prev = key

    order = [r.key for r in vt.records if kind.get(r.key) == "removed"]
    order += [k for k in shipped_keys if k in kind]
    res = None
    for _ in range(6):
        _drop_orphans(by_key, refused, vkeys)
        intents = [it for k in order if k in by_key for it in by_key[k]]
        if not intents:
            break
        bad, res = _verify(E, stem, vanilla_body, vanilla_header, st,
                           intents, game)
        if not bad:
            break
        for k, why_k in bad.items():
            refused.setdefault(k, why_k)
            by_key.pop(k, None)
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
    out.identical = bool(out.intents) and res is not None and \
        res.new_body == bytes(body) and res.new_header == bytes(header)
    return out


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
            intents: list[dict], game: str) -> tuple[dict[int, str], Any]:
    """Records whose intents the engine refused, or whose built bytes
    aren't the shipped ones, with why (empty when all are right), and
    the engine's result."""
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
        return bad, res
    if not res.new_body:
        return {i.get("new_key", i.get("key")):
                "CDUMM couldn't build the table from the intents"
                for i in intents}, res
    nt = C.frame_table(res.new_body, res.new_header, st.fields,
                       st.frame.key_size, table=f"{stem} (built)")
    keys = {i.get("new_key", i.get("key")) for i in intents}
    for k in keys:
        if not st.has(k):
            if nt.has(k):
                bad[k] = "the built table still holds it"
            continue
        if not nt.has(k):
            bad[k] = "the built table doesn't hold it"
            continue
        a, b = st.record(k), nt.record(k)
        if a.name != b.name or _payload(st, a) != _payload(nt, b):
            bad[k] = ("the record CDUMM builds from the intents isn't the "
                      "shipped one byte for byte")
    return bad, res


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
