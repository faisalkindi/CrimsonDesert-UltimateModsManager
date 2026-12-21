"""Prove (or refute) the old field names mods use on game 2.07 tables.

A dev tool, not shipped behaviour. ``table_aliases_207`` maps the names
the pre-2.06 writers used (dropset ``rates``, DMM's ``raw_a``,
``stat_level_data``, ...) onto 2.07 layout paths; an entry known only by
position is refused until a test proves it. This proves them with data:

1. An old table fixture (``tests/fixtures/vanilla*``) is read with
   CDUMM's own old reader for it, so every value has the name that
   reader (and the mods written against it) gives it.
2. The same table from a game 2.06+ install is decoded with the record
   codec (``table_lazy_206.open_lazy``; the build's own layout).
3. Records are joined by key, list elements by index (or by an identity
   member), and for every old name every 2.07 leaf is scored: how many
   joined values agree. A fixed blob ([u8;N]) is read at every offset at
   the old field's width, and so is an int wider than an old field (two
   old u32 packed in one 2.07 u64); an int list compares as a whole.

A name is **verified** when one 2.07 location (or a set of copies of
it: locations equal on >= 99.9% of the joined values, like the item key
DropInfo holds twice) agrees on at least 99% of its joined values, is
present on at least half of them (a deep optional can't stand for a
name), the old values aren't near-constant (below), and the location is
at least as wide as the old field; and ``table_names_207.resolve``
sends the name there. It is **refuted** when the resolver's location
holds the old value on under half the joined values (or the data proves
another place), **proven-unmapped** when the data proves a place the
resolver doesn't reach, and **unprovable** otherwise (no fixture, too
few joined values, constant values, two unrelated locations agree, or
nothing agrees), with the reason.

Why the bar (N): at least ``MIN_JOINED`` (20) joined values, at least
``MIN_DISTINCT`` (3) distinct values with ``MIN_OFF_MODE`` (10) joined
values off the most common one, or for a two-valued field
``MIN_OFF_BINARY`` (50) off it. A field holding one value everywhere
agrees with every other constant field, and a 0/1 flag agrees with any
correlated flag; with three values or more and ten values away from the
common one an unrelated field has to reproduce a non-trivial per-record
pattern to agree on 99% (a 2-valued flag needs more, since two flags
that are mostly 0 agree by chance far more often), and the uniqueness
test catches copies.

Rebalanced records: the game changed some values between the fixture's
build and 2.07 (prices, amounts, slot counts). A name whose best place
holds >= ``DRIFT_FLOOR`` (90%) of it anchors that place; the report also
scores each name on only the groups (record or element) whose *other*
anchored names all still hold their old values. A place that reaches
99% only there is reported, with both numbers, as unprovable
("rebalanced"): it is evidence, never proof, because names that move
together (min and max of a drop) select each other's agreeing records.

Second oracles (``ORACLES``): a name the rule above leaves unprovable
only because the game rebalanced its values, or because it is constant,
is verified when its table's oracle holds and the resolver reaches the
oracle's place: dropsetinfo's rate and amounts by sums and orders the
game obeys on every set (``oracle_dropset``), interactioninfo's pivot
through the committed game 2.06 fixture (``oracle_interaction``), skill
and npcinfo views by whole elements equal byte for byte
(``_oracle_identity``). Each keeps an equality floor and a rival bar;
the reason says which oracle and its numbers.

Reads only: the fixtures, the install's ``0008`` (and ``dlc``) archives,
and CDUMM's sources. Writes only under ``--out``, which must not be in
the install (or any ``CDMods``).

    python -B -I tools/derive_aliases_207.py --out <scratch dir> \
        --game <game copy> [--game <another game copy>]
        [--tables dropsetinfo,skill]

writes ``report.json`` and ``report.md`` (one row per name: verdict,
joined values, distinct values, best location, the resolver's location
and the reason) and caches the game tables under ``--out/game``.
"""
from __future__ import annotations

import argparse
import json
import struct
import sys
import time
import zlib
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests" / "fixtures"
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from cdumm.engine import table_codec_206 as C
from cdumm.engine import table_names_207 as N

PASS_RATE = 0.99
MIN_DISTINCT = 3
MIN_OFF_MODE = 10
MIN_JOINED = 20
#: a two-valued field needs this many joined values off the common one
MIN_OFF_BINARY = 50
#: a location holding this share of a name's joined values anchors it:
#: a group where an anchor no longer holds its old value was rebalanced
#: by the game between the builds
DRIFT_FLOOR = 0.90
#: A blob up to this many bytes is read at every offset.
MAX_BLOB = 96

#: Old value: an unsigned raw int of ``width`` bytes, or a tuple of them
#: (an int list compared whole).
Val = tuple  # (raw, width)


# ── the old side ─────────────────────────────────────────────────────


@dataclass
class OldList:
    """An old list field: its elements' named values."""
    elems: list[dict[str, Val]]
    #: join with the 2.07 list by index only when the lengths match
    strict: bool = True


@dataclass
class OldRecord:
    scalars: dict[str, Val] = field(default_factory=dict)
    lists: dict[str, OldList] = field(default_factory=dict)


@dataclass
class OldTable:
    stem: str
    fixture: str
    reader: str
    records: dict[int, OldRecord]
    #: old list name -> the mod path prefix (``drops`` -> ``drops[{i}]``)
    note: str = ""
    #: names to look up as a mod writes them: old name -> mod path
    #: (``{i}`` is an element index); default: the name itself
    mod_paths: dict[str, str] = field(default_factory=dict)
    #: per old list: (old identity member, 2.07 identity sub-path) to join
    #: elements by value instead of position
    identity: dict[str, tuple[str, str]] = field(default_factory=dict)
    #: records are keyed by entry name (the writer finds them by name)
    by_name: bool = False
    #: record key -> entry name; when known, records are joined by name
    #: (keys were renumbered between builds)
    names: dict[int, str] = field(default_factory=dict)


def _u(v: int, w: int) -> Val:
    return (int(v) & ((1 << (8 * w)) - 1), w)


def fixture_bytes(build: str, name: str) -> bytes:
    p = FIXTURES / build / (name + ".zlib")
    return zlib.decompress(p.read_bytes())


def _bounds(header: bytes, body: bytes, stem: str
            ) -> list[tuple[int, int, int]]:
    """``(key, start, end)`` of every record of a pre-2.04 table."""
    from cdumm.semantic.parser import parse_pabgh_index
    _ks, offs = parse_pabgh_index(header, stem, body)
    order = sorted(offs.items(), key=lambda kv: kv[1])
    return [(k, o, order[i + 1][1] if i + 1 < len(order) else len(body))
            for i, (k, o) in enumerate(order)]


def _names(body: bytes, bounds: list[tuple[int, int, int]],
           key_size: int = 4) -> dict[int, str]:
    """Entry names from the ``<key><u32 len><name>`` envelope; a name
    more than one record carries is left out."""
    out: dict[int, str] = {}
    seen: Counter = Counter()
    for key, lo, hi in bounds:
        try:
            n = struct.unpack_from("<I", body, lo + key_size)[0]
        except struct.error:
            continue
        if 0 < n < 256 and lo + key_size + 4 + n <= hi:
            nm = body[lo + key_size + 4:lo + key_size + 4 + n].decode(
                "utf-8", "replace")
            out[key] = nm
            seen[nm] += 1
    return {k: v for k, v in out.items() if seen[v] == 1}


def old_dropsetinfo() -> OldTable:
    from cdumm.engine.dropset_writer import parse_dropset_record
    fx = "vanilla113"
    body = fixture_bytes(fx, "dropsetinfo.pabgb")
    header = fixture_bytes(fx, "dropsetinfo.pabgh")
    recs: dict[int, OldRecord] = {}
    for key, lo, hi in _bounds(header, body, "dropsetinfo"):
        ds = parse_dropset_record(body[lo:hi])
        r = OldRecord()
        r.scalars = {
            "is_blocked": _u(ds.is_blocked, 1),
            "drop_roll_type": _u(ds.drop_roll_type, 1),
            "drop_roll_count": _u(ds.drop_roll_count, 4),
            "drop_tag_name_hash": _u(ds.drop_tag_name_hash, 4),
            "nee_slot_count": _u(ds.nee_slot_count, 2),
            "need_weight": _u(ds.need_weight, 8),
            "total_drop_rate": _u(ds.total_drop_rate, 8),
        }
        el = []
        for d in ds.drops:
            e = {
                "flag": _u(d.flag, 1),
                "item_key": _u(d.item_key, 4),
                "unk3": _u(d.unk3, 4),
                "unk4": _u(d.unk4, 4),
                "unk_cond_flag": _u(d.unk_cond_flag, 4),
                "unk_post_cond": _u(d.unk_post_cond, 4),
                "rates": _u(d.rates, 8),
                "rates_100": _u(d.rates_100, 8),
                "unk2": _u(d.unk2, 4),
                "min_value": _u(d.min_value, 8),
                "max_value": _u(d.max_value, 8),
                # the legacy pair, crossed on purpose (#491)
                "max_amt": _u(d.min_value, 8),
                "min_amt": _u(d.max_value, 8),
                "unk3_flags": _u(d.unk3_flags, 2),
                "item_key_dup": _u(d.item_key_dup, 4),
            }
            if d.extra_u8 is not None:
                e["extra_u8"] = _u(d.extra_u8, 1)
            if d.extra_u32 is not None:
                e["extra_u32"] = _u(d.extra_u32, 4)
            el.append(e)
        r.lists["drops"] = OldList(el)
        recs[key] = r
    mp = {f"drops.{m}": f"drops[{{i}}].{m}" for m in (
        "flag", "item_key", "unk3", "unk4", "unk_cond_flag",
        "unk_post_cond", "rates", "rates_100", "unk2", "min_value",
        "max_value", "max_amt", "min_amt", "unk3_flags", "item_key_dup",
        "extra_u8", "extra_u32")}
    return OldTable("dropsetinfo", fx, "dropset_writer.parse_dropset_record",
                    recs, mod_paths=mp,
                    names=_names(body, _bounds(header, body, "dropsetinfo")),
                    identity={"drops": ("item_key", "m0.v.value.v.m0")})


def old_statusinfo() -> OldTable:
    from cdumm.engine import statusinfo_writer as W
    fx = "vanilla113"
    body = fixture_bytes(fx, "statusinfo.pabgb")
    header = fixture_bytes(fx, "statusinfo.pabgh")
    recs: dict[int, OldRecord] = {}
    for key, lo, hi in _bounds(header, body, "statusinfo"):
        nlen = struct.unpack_from("<I", body, lo + 4)[0]
        tail = lo + W._ENVELOPE + nlen
        r = OldRecord()
        if hi - tail == W._RATE_TAIL_LEN:
            base = tail + W._SLD_TAIL_OFFSET
            raw = [struct.unpack_from("<Q", body, base + 8 * i)[0]
                   for i in range(W._SLD_COUNT)]
            # the number a mod writes: the writer stores it << 24
            assert all(v % (1 << W._FRACTION_BITS) == 0 for v in raw)
            r.lists["stat_level_data"] = OldList(
                [{"": _u(v >> W._FRACTION_BITS, 8)} for v in raw],
                strict=False)
        recs[key] = r
    return OldTable("statusinfo", fx, "statusinfo_writer (tail+68, 16 x u64)",
                    recs, mod_paths={"stat_level_data.": "stat_level_data[{i}]"},
                    names=_names(body, _bounds(header, body, "statusinfo")),
                    note="the number a mod writes (1.13 stored it << 24, "
                         "so raw >> 24 here)")


def old_characterinfo() -> OldTable:
    from cdumm.archive.format_parsers.characterinfo_full_parser import (
        parse_entry,
        parse_pabgh_index,
    )
    from cdumm.engine import characterinfo_writer as W
    fx = "vanilla113"
    body = fixture_bytes(fx, "characterinfo.pabgb")
    header = fixture_bytes(fx, "characterinfo.pabgh")
    del parse_pabgh_index  # its u16 count reads 6 records of 1.13's
    recs: dict[int, OldRecord] = {}
    maps = [("", W._FIELD_MAP),
            ("new_schema:", {k: v for k, v in W._NEW_SCHEMA_MAP.items()
                             if v != W._FIELD_MAP.get(k)})]
    for key, lo, hi in _bounds(header, body, "characterinfo"):
        rec = parse_entry(body, lo, hi)
        if rec is None:
            continue
        r = OldRecord()
        for pre, fmap in maps:
            for name, (okey, delta, fmt, width) in fmap.items():
                off = rec.get(okey)
                if off is None:
                    continue
                v = struct.unpack_from(fmt, body, off + delta)[0]
                r.scalars[pre + name] = _u(v, width)
        recs[key] = r
    mp = {f"new_schema:{k}": k for k in W._NEW_SCHEMA_MAP}
    return OldTable("characterinfo", fx,
                    "characterinfo_full_parser.parse_entry + "
                    "characterinfo_writer._FIELD_MAP/_NEW_SCHEMA_MAP",
                    recs, mod_paths=mp,
                    note="new_schema: names are the same names under the "
                         "writer's _NEW_SCHEMA_MAP (a mod that also names "
                         "appearance_name or character_prefab_path)")


def old_interactioninfo() -> OldTable:
    from cdumm.engine.interactioninfo_writer import locate_pivot_pair
    fx = "vanilla115"
    body = fixture_bytes(fx, "interactioninfo.pabgb")
    header = fixture_bytes(fx, "interactioninfo.pabgh")
    recs: dict[int, OldRecord] = {}
    for key, lo, hi in _bounds(header, body, "interactioninfo"):
        r = OldRecord()
        p = locate_pivot_pair(body, lo, hi)
        if p is not None:
            r.lists["interaction_pivot_list"] = OldList([{
                "raw_a": _u(struct.unpack_from("<I", body, p)[0], 4),
                "raw_b": _u(struct.unpack_from("<I", body, p + 4)[0], 4),
            }], strict=False)
        recs[key] = r
    mp = {f"interaction_pivot_list.{m}": f"interaction_pivot_list[0].{m}"
          for m in ("raw_a", "raw_b")}
    return OldTable("interactioninfo", fx,
                    "interactioninfo_writer.locate_pivot_pair", recs,
                    mod_paths=mp,
                    note="element 0 only (the writer's two names); the "
                         "values are f32 bits")


def old_knowledgeinfo() -> OldTable:
    from cdumm.engine.knowledgeinfo_writer import locate_is_default
    fx = "vanilla115"
    body = fixture_bytes(fx, "knowledgeinfo.pabgb")
    header = fixture_bytes(fx, "knowledgeinfo.pabgh")
    recs: dict[int, OldRecord] = {}
    for key, lo, hi in _bounds(header, body, "knowledgeinfo"):
        r = OldRecord()
        p = locate_is_default(body, lo, hi, key)
        if p is not None:
            for nm in ("is_default", "isDefault", "_isDefault"):
                r.scalars[nm] = _u(body[p], 1)
        recs[key] = r
    return OldTable("knowledgeinfo", fx,
                    "knowledgeinfo_writer.locate_is_default", recs)


def old_inventory(fx: str = "vanilla115") -> OldTable:
    """Keyed by record name: the writer finds a record by the name a mod
    gives (``_find_record_start``), then the first marker after it."""
    import re

    from cdumm.engine import inventory_writer as W
    body = fixture_bytes(fx, "inventory.pabgb")
    recs: dict = {}
    seen_marks: set[int] = set()
    for m in re.finditer(rb"[A-Za-z][A-Za-z0-9_]{2,63}", body):
        nm = m.group().decode()
        if nm in recs:
            continue
        rs = W._find_record_start(body, nm)
        if rs is None or rs != m.start() - 6:
            continue
        mk = body.find(W._MARK, rs)
        if mk < 0 or mk in seen_marks:
            continue
        seen_marks.add(mk)
        r = OldRecord()
        for fname, off in W._SLOT_FIELD_OFFSET.items():
            r.scalars[fname] = _u(struct.unpack_from("<H", body, mk + off)[0],
                                  2)
        recs[nm] = r
    return OldTable("inventory", fx,
                    "inventory_writer (_find_record_start by name, then the "
                    "u16s before the 28 80 02 00 00 marker)", recs,
                    by_name=True)


def old_equipslotinfo() -> OldTable:
    from cdumm.engine import equipslotinfo_writer as W
    from cdumm.semantic.parser import _parse_entry_header
    fx = "vanilla115"
    body = fixture_bytes(fx, "equipslotinfo.pabgb")
    header = fixture_bytes(fx, "equipslotinfo.pabgh")
    block = W.derive_fixed_block(body, header)
    recs: dict[int, OldRecord] = {}
    for key, lo, hi in _bounds(header, body, "equipslotinfo"):
        _k, _n, payload = _parse_entry_header(body, lo)
        _unk, records, _footer = W.parse_entry_records(body, payload, hi,
                                                       block)
        r = OldRecord()
        r.lists["entries"] = OldList([
            {"etl_hashes": (tuple(h for h in hashes), 4)}
            for _c, hashes, _f in records])
        recs[key] = r
    return OldTable("equipslotinfo", fx,
                    "equipslotinfo_writer.parse_entry_records", recs,
                    mod_paths={"entries.etl_hashes": "entries[{i}].etl_hashes"})


def old_npcinfo() -> OldTable:
    from cdumm.engine import npcinfo_writer as W
    from cdumm.semantic.parser import _parse_entry_header
    fx = "vanilla_b24994088"
    body = fixture_bytes(fx, "npcinfo.pabgb")
    header = fixture_bytes(fx, "npcinfo.pabgh")
    recs: dict[int, OldRecord] = {}
    for key, lo, hi in _bounds(header, body, "npcinfo"):
        _k, _n, payload = _parse_entry_header(body, lo)
        r = OldRecord()
        try:
            dl = W.locate_dye_lists(body, payload, hi, key)
        except W.NpcinfoWriteRefused:
            recs[key] = r
            continue
        r.lists["dye_color_group_data_list"] = OldList([
            {"dye_color_group_key": _u(a, 4), "dye_target_key": _u(b, 4)}
            for a, b in dl.groups])
        r.lists["dye_texture_set_data_list"] = OldList([
            {"texture_set_lookup": _u(a, 2), "dye_target_key": _u(b, 4)}
            for a, b in dl.texsets])
        recs[key] = r
    mp = {}
    for lst, ms in (("dye_color_group_data_list",
                     ("dye_color_group_key", "dye_target_key")),
                    ("dye_texture_set_data_list",
                     ("texture_set_lookup", "dye_target_key"))):
        for m in ms:
            mp[f"{lst}.{m}"] = f"{lst}[{{i}}].{m}"
    return OldTable("npcinfo", fx, "npcinfo_writer.locate_dye_lists", recs,
                    mod_paths=mp)


def old_dyecolorgroupinfo() -> OldTable:
    from cdumm.engine import dyecolorgroupinfo_writer as W
    from cdumm.semantic.parser import _parse_entry_header
    fx = "vanilla_b24994088"
    body = fixture_bytes(fx, "dyecolorgroupinfo.pabgb")
    header = fixture_bytes(fx, "dyecolorgroupinfo.pabgh")
    recs: dict[int, OldRecord] = {}
    for key, lo, hi in _bounds(header, body, "dyecolorgroupinfo"):
        _k, _n, payload = _parse_entry_header(body, lo)
        _s, _e, elems = W.locate_color_list(body, payload, hi, key)
        r = OldRecord()
        r.lists["dye_color_data_list"] = OldList([
            {"raw_color": _u(c, 4), "texture_lookup": _u(t, 4)}
            for c, t in elems])
        recs[key] = r
    mp = {f"dye_color_data_list.{m}": f"dye_color_data_list[{{i}}].{m}"
          for m in ("raw_color", "texture_lookup")}
    return OldTable("dyecolorgroupinfo", fx,
                    "dyecolorgroupinfo_writer.locate_color_list", recs,
                    mod_paths=mp)


def old_skill(fx: str = "vanilla116") -> OldTable:
    from cdumm.engine import skill_writer as W
    parser = W._get_parser()
    body = fixture_bytes(fx, "skill.pabgb")
    header = fixture_bytes(fx, "skill.pabgh")
    entries = parser.parse_all(header, body)
    recs: dict[int, OldRecord] = {}
    widths = {"stat_type": 1, "stat_hash": 4, "flag": 1, "value": 8,
              "hash2": 4, "hash3": 4}
    for e in entries:
        r = OldRecord()
        f = e.get("fields") or e
        rsl = f.get("_useResourceStatList") if isinstance(f, dict) else None
        if rsl is None:
            rsl = _find_key(e, "_useResourceStatList")
        if isinstance(rsl, list):
            el = []
            for rs in rsl:
                d = {}
                for i, nm in enumerate(W._RESOURCE_STAT_LETTERS):
                    v = _u(rs[nm], widths[nm])
                    d[nm] = v
                    d[chr(ord("a") + i)] = v
                el.append(d)
            r.lists["use_resource_stat_list"] = OldList(el)
        recs[int(e["key"])] = r
    mp = {}
    for i, nm in enumerate(W._RESOURCE_STAT_LETTERS):
        for x in (nm, chr(ord("a") + i)):
            mp[f"use_resource_stat_list.{x}"] = \
                f"use_resource_stat_list[{{i}}].{x}"
    return OldTable("skill", fx, "_vendor/skillinfo_parser.parse_all "
                    "(_useResourceStatList)", recs, mod_paths=mp)


def _find_key(obj: Any, key: str) -> Any:
    if isinstance(obj, dict):
        if key in obj:
            return obj[key]
        for v in obj.values():
            got = _find_key(v, key)
            if got is not None:
                return got
    elif isinstance(obj, list):
        for v in obj:
            got = _find_key(v, key)
            if got is not None:
                return got
    return None


#: iteminfo names the popular mods set (max stack, price, durability,
#: weight, cooldowns, charges, ...): every scalar the old parser reads
#: is scored; these are listed first in the report.
ITEMINFO_POPULAR = (
    "max_stack_count", "max_endurance", "cooltime", "unk_post_cooltime_a",
    "unk_post_cooltime_b", "max_charged_useable_count",
    "unk_post_max_charged_a", "unk_post_max_charged_b", "item_tier",
    "equipable_level", "respawn_time_seconds", "item_type",
    "item_charge_type", "is_dyeable", "discardable", "is_blocked_store_sell",
    "apply_max_stack_cap", "use_average_price")

_OLD_INT_WIDTH = {"u8": 1, "i8": 1, "u16": 2, "i16": 2, "u32": 4, "i32": 4,
                  "u64": 8, "i64": 8, "f32": 4, "f64": 8}


def old_iteminfo(fx: str = "vanilla_b25116796") -> OldTable:
    from cdumm.engine import iteminfo_native_parser as P
    from cdumm.semantic.parser import parse_pabgh_index
    body = fixture_bytes(fx, "iteminfo.pabgb")
    header = fixture_bytes(fx, "iteminfo.pabgh")
    _ks, offs = parse_pabgh_index(header, "iteminfo", body)
    starts = sorted(set(offs.values()))
    fields = P.detect_iteminfo_layout(body, starts)
    if isinstance(fields, tuple):
        fields = fields[-1]
    items = P.parse_iteminfo_from_bytes(body, starts, fields=fields)
    spec = {s[0]: s[1] for s in (fields or P._ITEM_FIELDS)}
    recs: dict[int, OldRecord] = {}
    for it in items:
        if it.get("_opaque_record"):
            continue
        r = OldRecord()
        for nm, v in it.items():
            t = spec.get(nm)
            w = _OLD_INT_WIDTH.get(t or "")
            if w is None or isinstance(v, (dict, list, bytes)):
                continue
            if t == "f32":
                v = struct.unpack("<I", struct.pack("<f", v))[0]
            elif t == "f64":
                v = struct.unpack("<Q", struct.pack("<d", v))[0]
            r.scalars[nm] = _u(int(v), w)
        pl = it.get("price_list")
        if isinstance(pl, list):
            r.lists["price_list"] = OldList([{
                "key": _u(p["key"], 4),
                "price.price": _u(p["price"]["price"], 8),
                "price.sym_no": _u(p["price"]["sym_no"], 4),
                "price.item_info_wrapper":
                    _u(p["price"]["item_info_wrapper"], 4)}
                for p in pl])
        recs[int(it["key"])] = r
    mp = {f"price_list.{m}": f"price_list[{{i}}].{m}"
          for m in ("key", "price.price", "price.sym_no",
                    "price.item_info_wrapper")}
    # DMM's a/b/c triplets (format3_handler maps them onto these names)
    for r in recs.values():
        s = r.scalars
        for x, nm in (("a", "cooltime"), ("b", "unk_post_cooltime_a"),
                      ("c", "unk_post_cooltime_b")):
            if nm in s:
                s[f"cooltime.{x}"] = s[nm]
        for x, nm in (("a", "max_charged_useable_count"),
                      ("b", "unk_post_max_charged_a"),
                      ("c", "unk_post_max_charged_b")):
            if nm in s:
                s[f"max_charged_useable_count.{x}"] = s[nm]
    # 2.07 reorders some price lists: join elements by their key (the
    # blob's first u32, which the data proves on every joined element)
    return OldTable("iteminfo", fx, "iteminfo_native_parser ("
                    "detect_iteminfo_layout)", recs, mod_paths=mp,
                    identity={"price_list": ("key", "@0:4")},
                    note="scalars and price_list; cooltime.a/b/c and "
                         "max_charged_useable_count.a/b/c are DMM's "
                         "triplets (format3_handler's alias names)")


def old_buffinfo(fx: str = "vanilla115") -> OldTable:
    """Every name ``buffinfo_parser.locate_buff_field`` places (the old
    route's resolver), read at the offset and width it gives."""
    from cdumm._vendor import buffinfo_parser as P
    body = fixture_bytes(fx, "buffinfo.pabgb")
    header = fixture_bytes(fx, "buffinfo.pabgh")
    leaves = ([".absent_flag", ".leading_lookup", ".data.variant.type"]
              + [f".data.base.{n}" for n in P._PAYLOAD_COMMON_FIELDS]
              + sorted({f".data.variant.body.{f[0]}"
                        for _t, (_n, fs) in P._VARIANT_BODY_FIELDS.items()
                        for f in fs}))
    recs: dict[int, OldRecord] = {}
    mp: dict[str, str] = {}

    def read(eb: bytes, path: str) -> Val | None:
        try:
            got = P.locate_buff_field(eb, path)
        except (ValueError, struct.error, IndexError):
            return None
        if got is None:
            return None
        off, w, _dt = got
        return _u(int.from_bytes(eb[off:off + w], "little"), w)

    for key, lo, hi in _bounds(header, body, "buffinfo"):
        eb = body[lo:hi]
        r = OldRecord()
        for nm in P._WRAPPER_FIELDS:
            v = read(eb, nm)
            if v is not None:
                r.scalars[nm] = v
        try:
            count = P.parse_entry_prefix(eb).buff_data_count
        except ValueError:
            count = 0
        el = []
        for i in range(count):
            e = {}
            for leaf in leaves:
                v = read(eb, f"buff_data_list[{i}]{leaf}")
                if v is not None:
                    e[leaf[1:]] = v
            if not e:
                break
            el.append(e)
        if el:
            r.lists["buff_data_list"] = OldList(el, strict=False)
        recs[key] = r
    for leaf in leaves:
        mp[f"buff_data_list{leaf}"] = f"buff_data_list[{{i}}]{leaf}"
    return OldTable("buffinfo", fx, "_vendor/buffinfo_parser."
                    "locate_buff_field", recs, mod_paths=mp,
                    note="elements up to the last one the old walk places")


def old_stringinfo(fx: str = "vanilla115") -> OldTable:
    from cdumm.engine import stringinfo_writer as W
    body = fixture_bytes(fx, "stringinfo.pabgb")
    header = fixture_bytes(fx, "stringinfo.pabgh")
    recs: dict[int, OldRecord] = {}
    for key, (lo, hi) in W._record_bounds(body, header).items():
        b = W._buffer_bytes_at(body[lo:hi])
        r = OldRecord()
        if b is not None:
            r.scalars["buffer"] = (("str", bytes(b)), -1)
        recs[key] = r
    return OldTable("stringinfo", fx, "stringinfo_writer._buffer_bytes_at",
                    recs)


OLD_READERS: dict[str, Callable[[], OldTable]] = {
    "dropsetinfo": old_dropsetinfo,
    "interactioninfo": old_interactioninfo,
    "iteminfo": old_iteminfo,
    "skill": old_skill,
    "buffinfo": old_buffinfo,
    "statusinfo": old_statusinfo,
    "characterinfo": old_characterinfo,
    "equipslotinfo": old_equipslotinfo,
    "npcinfo": old_npcinfo,
    "dyecolorgroupinfo": old_dyecolorgroupinfo,
    "knowledgeinfo": old_knowledgeinfo,
    "inventory": old_inventory,
    "stringinfo": old_stringinfo,
}

#: Tables with old-writer names and no old fixture to read them from.
NO_FIXTURE = {
    "multichangeinfo": (
        "no pre-2.06 multichangeinfo body in tests/fixtures (the writer "
        "was laid out on 1.07.00, which isn't committed)"),
}


# ── the 2.07 side ────────────────────────────────────────────────────


def game_tables(game: Path, stems: Iterable[str], cache: Path
                ) -> dict[str, tuple[bytes, bytes]]:
    """``{stem: (body, header)}`` from the install's 0008 archive (read
    only), cached under ``cache``."""
    stems = set(stems)
    out: dict[str, tuple[bytes, bytes]] = {}
    cache.mkdir(parents=True, exist_ok=True)
    for s in list(stems):
        b, h = cache / f"{s}.b", cache / f"{s}.h"
        if b.exists() and h.exists():
            out[s] = (b.read_bytes(), h.read_bytes())
    todo = stems - set(out)
    if not todo:
        return out
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    root = game
    for cand in (game, game / "packages", game / "Contents" / "packages"):
        if (cand / "0008" / "0.pamt").exists():
            root = cand
            break
    got: dict[str, dict] = {}
    for e in parse_pamt(str(root / "0008" / "0.pamt"),
                        paz_dir=str(root / "0008"), full_paths=True):
        fn = e.path.rsplit("/", 1)[-1].lower()
        for ext, k in ((".staticinfobody", "b"), (".staticinfoheader", "h"),
                       (".pabgb", "b"), (".pabgh", "h")):
            if fn.endswith(ext) and fn[:-len(ext)] in todo:
                got.setdefault(fn[:-len(ext)], {})[k] = e
    for s, d in got.items():
        if "b" in d and "h" in d:
            body, header = _extract_from_paz(d["b"]), _extract_from_paz(d["h"])
            (cache / f"{s}.b").write_bytes(body)
            (cache / f"{s}.h").write_bytes(header)
            out[s] = (body, header)
    return out


def game_label(game: Path) -> str:
    try:
        from cdumm.engine.format3_206 import game_label as gl
        return gl(game)
    except Exception:  # noqa: BLE001 - a label only
        return game.name


def _shape(path: str) -> str:
    """``_list[3].m0`` -> ``_list[].m0``."""
    out, i = [], 0
    while i < len(path):
        c = path[i]
        if c == "[":
            j = path.index("]", i)
            out.append("[]")
            i = j + 1
        else:
            out.append(c)
            i += 1
    return "".join(out)


def _leaf_raw(n: C.Node) -> tuple[int, int] | None:
    k = n.kind
    if k in (C.INT, C.FLOAT):
        b = n.buf[n.start:n.end]
        return int.from_bytes(b, "little"), len(b)
    return None


def _values(nodes: Iterable[tuple[str, C.Node]], widths: set[int]
            ) -> dict[tuple, Any]:
    """Every 2.07 location under ``nodes`` (``(shape path, node)``) and
    its value: an int leaf ``(path, None, width)``; a view of a fixed
    blob ``(path, offset, width)`` at each old width, and the same views
    of an int leaf wider than an old field (two old u32 packed in one
    2.07 u64); an int list ``(path, None, 0)`` (a tuple); a string
    ``(path, None, -1)``."""
    out: dict[tuple, Any] = {}
    for p, n in nodes:
        if n.children is None:
            lr = _leaf_raw(n)
            if lr is not None:
                out[(p, None, lr[1])] = lr[0]
                if n.kind == C.INT:
                    b = n.buf[n.start:n.end]
                    for w in widths:
                        for o in range(len(b) - w + 1) if w < len(b) else ():
                            out[(p, o, w)] = int.from_bytes(b[o:o + w],
                                                            "little")
            elif n.kind == C.CSTRING:
                out[(p, None, -1)] = ("str", bytes(n.value))
            elif n.kind == C.BYTES:
                b = n.buf[n.start:n.end]
                if 0 < len(b) <= MAX_BLOB:
                    for w in widths:
                        for o in range(len(b) - w + 1):
                            out[(p, o, w)] = int.from_bytes(b[o:o + w],
                                                            "little")
        elif n.kind in (C.LIST, C.ARRAY):
            ch = n.children
            if all(c.children is None and _leaf_raw(c) is not None
                   for c in ch):
                out[(p, None, 0)] = ("t", tuple(_leaf_raw(c)[0]
                                                for c in ch))
    return out


def _invert(vals: dict[tuple, Any]) -> dict[Any, set]:
    idx: dict[Any, set] = {}
    for c, v in vals.items():
        if c[1] is not None:
            v = ("w", c[2], v)
        idx.setdefault(v, set()).add(c)
    return idx


def _walk_no_lists(n: C.Node, prefix: str) -> Iterable[tuple[str, C.Node]]:
    """Every (path, node) under ``n`` that isn't inside a list element;
    list nodes themselves are yielded (for whole-list compares)."""
    yield prefix, n
    if n.children is None or n.kind in (C.LIST, C.ARRAY):
        return
    for name, c in zip(n.names, n.children):
        yield from _walk_no_lists(c, f"{prefix}.{name}" if prefix else name)


def _lists(n: C.Node, prefix: str) -> Iterable[tuple[str, C.Node]]:
    """Every list not inside another list: ``(shape, list node)``."""
    if n.children is None:
        return
    if n.kind in (C.LIST, C.ARRAY):
        yield prefix, n
        return
    for name, c in zip(n.names, n.children):
        yield from _lists(c, f"{prefix}.{name}" if prefix else name)


def _lookup(idx: dict, v: Val) -> set:
    raw, w = v
    if isinstance(raw, tuple) and raw and raw[0] == "str":
        return idx.get(raw, set())
    if isinstance(raw, tuple):
        return idx.get(("t", raw), set())
    got = set(idx.get(raw, ()))
    if w:
        got |= idx.get(("w", w, raw), set())
    return got


def _match(c: tuple, cv: Any, v: Val) -> bool:
    raw, w = v
    if isinstance(raw, tuple):
        if raw and raw[0] == "str":
            return cv == raw
        return cv == ("t", raw)
    if c[1] is not None and c[2] != w:
        return False
    return cv == raw


# ── joining ──────────────────────────────────────────────────────────


def joined(old: OldTable, lz) -> list[tuple[int, Any]]:
    """``(2.07 key, old record key)`` of every record both sides hold:
    by name when the old reader keys by name or knows the names (keys
    were renumbered between builds), else by key."""
    if old.by_name or old.names:
        by = old.records if old.by_name else {
            nm: k for k, nm in old.names.items()}
        out = []
        for r in lz.table.records:
            nm = lz.entry_name(r.key)
            if nm in by:
                out.append((r.key, nm if old.by_name else by[nm]))
        return out
    return [(k, k) for k in old.records if lz.table.has(k)]


def _join_by_id(old_elems: list[dict], new_elems: list[C.Node],
                ident: tuple[str, str]) -> list | None:
    om, npath = ident
    nmap: dict[int, tuple[int, C.Node]] = {}
    for i, e in enumerate(new_elems):
        if npath.startswith("@"):
            # a view of a fixed blob element: "@offset:width"
            off, w = (int(x) for x in npath[1:].split(":"))
            b = e.buf[e.start:e.end] if e.kind == C.BYTES else b""
            if len(b) < off + w:
                return None
            v = (int.from_bytes(b[off:off + w], "little"), w)
        else:
            try:
                v = _leaf_raw(C.get(e, npath))
            except C.CodecError:
                return None
        if v is None or v[0] in nmap:
            return None
        nmap[v[0]] = (i, e)
    out = []
    seen = set()
    for j, oe in enumerate(old_elems):
        v = oe.get(om)
        if v is None or v[0] in seen:
            return None
        seen.add(v[0])
        if v[0] in nmap:
            out.append((j, oe) + nmap[v[0]])
    return out or None


def _old_widths(old: OldTable) -> set[int]:
    widths: set[int] = set()
    for r in old.records.values():
        widths |= {v[1] for v in r.scalars.values()
                   if isinstance(v[0], int) and v[1] > 0}
        for lst in r.lists.values():
            for e in lst.elems:
                widths |= {v[1] for v in e.values()
                           if isinstance(v[0], int) and v[1] > 0}
    return widths


def iter_groups(old: OldTable, lz, widths: set[int]):
    """Every joined group: ``(locations, items)``. ``locations`` maps
    each 2.07 location of a joined record (or of one 2.07 list element)
    to its value; ``items`` are the old values joined to it, as
    ``(name, value, oid, sample)``: ``oid`` identifies the old value (one
    old value joined to several same-length 2.07 lists counts once),
    ``sample`` is ``(2.07 key, element position or None)``."""
    names = lz.field_names()
    for key, okey in joined(old, lz):
        tree = lz.tree(key)
        rec = old.records[okey]
        top = list(zip(names, tree.children))
        if rec.scalars:
            vals = _values([x for nm, c in top
                            for x in _walk_no_lists(c, nm)], widths)
            yield vals, [(nm, v, (okey, nm), (key, None))
                         for nm, v in rec.scalars.items()]
        if not rec.lists:
            continue
        lists = [x for nm, c in top for x in _lists(c, nm)]
        for lname, ol in rec.lists.items():
            ident = old.identity.get(lname)
            for sp, ln in lists:
                ch = ln.children or []
                if ident is None:
                    if ol.strict and len(ch) != len(ol.elems):
                        continue
                    pairs = [(j, oe, j, ne) for j, (oe, ne)
                             in enumerate(zip(ol.elems, ch))]
                else:
                    pairs = _join_by_id(ol.elems, ch, ident)
                    if pairs is None:
                        continue
                for j, oe, i, ne in pairs:
                    vals = _values([(f"{sp}[]" + ("." + p if p else ""), n)
                                    for p, n in _walk_no_lists(ne, "")],
                                   widths)
                    yield vals, [(f"{lname}.{m}", v, (okey, lname, j, m),
                                  (key, i)) for m, v in oe.items()]


# ── scoring ──────────────────────────────────────────────────────────


@dataclass
class Score:
    joined: int = 0                                   # old values joined
    agree: Counter = field(default_factory=Counter)   # loc -> agreeing
    den: Counter = field(default_factory=Counter)     # loc -> both exist
    vals: Counter = field(default_factory=Counter)    # old values joined
    samples: list = field(default_factory=list)       # (key, position)


@dataclass
class Detail:
    """Per name, for a few locations: copies and disagreeing examples."""
    #: (loc a, loc b) -> [both present, equal]
    pair: dict = field(default_factory=dict)
    misses: dict = field(default_factory=dict)        # loc -> examples


@dataclass
class Pass:
    scores: dict = field(default_factory=lambda: defaultdict(Score))
    #: the same, on the groups the game didn't rebalance (see ``anchors``)
    stable: dict = field(default_factory=lambda: defaultdict(Score))
    details: dict = field(default_factory=lambda: defaultdict(Detail))


def _account(s: Score, v: Val, oid, sample, seen: set, idx: dict,
             vals: dict) -> None:
    if oid not in seen:
        seen.add(oid)
        s.joined += 1
        s.vals[v[0]] += 1
        if len(s.samples) < 4:
            s.samples.append(sample)
    for c in _lookup(idx, v):
        s.agree[c] += 1
    for c in vals:
        s.den[c] += 1


def score(old: OldTable, lz, anchors: dict[str, tuple] | None = None,
          watch: dict[str, list[tuple]] | None = None,
          want: set[str] | None = None) -> Pass:
    """For every old name, how many of its joined values each 2.07
    location holds. With ``anchors`` (name -> its location), ``stable``
    counts a value only when every *other* anchored name of its group
    holds its old value too: a record (or element) the game rebalanced
    between the builds drops out, whatever field is being tested.
    ``watch`` (name -> locations) collects copies and misses; ``want``
    limits the names scored."""
    widths = _old_widths(old)
    out = Pass()
    seen: set = set()
    seen_st: set = set()
    for vals, items in iter_groups(old, lz, widths):
        if want is not None:
            items = [t for t in items if t[0] in want]
            if not items:
                continue
        idx = _invert(vals)
        held = {}
        if anchors:
            for nm, v, _oid, _s in items:
                a = anchors.get(nm)
                if a is not None and a in vals:
                    held[nm] = _match(a, vals[a], v)
        bad = [nm for nm, ok in held.items() if not ok]
        for nm, v, oid, sample in items:
            _account(out.scores[nm], v, oid, sample, seen, idx, vals)
            if anchors is not None and not [b for b in bad if b != nm]:
                _account(out.stable[nm], v, oid, sample, seen_st, idx, vals)
            locs = (watch or {}).get(nm)
            if not locs:
                continue
            d = out.details[nm]
            for c in locs:
                if c in vals and not _match(c, vals[c], v):
                    ex = d.misses.setdefault(c, [])
                    if len(ex) < 6:
                        ex.append({"key": sample[0], "elem": sample[1],
                                   "entry": lz.entry_name(sample[0]),
                                   "old": _show(v[0]),
                                   "game": _show(vals[c])})
            for a in locs:
                for b in locs:
                    if repr(a) < repr(b) and a in vals and b in vals:
                        p = d.pair.setdefault((a, b), [0, 0])
                        p[0] += 1
                        p[1] += vals[a] == vals[b]
    return out


def _show(v: Any) -> Any:
    if isinstance(v, tuple) and v and v[0] == "t":
        v = v[1]
    if isinstance(v, tuple) and v and v[0] == "str":
        return v[1][:40].decode("utf-8", "replace")
    if isinstance(v, tuple) and len(v) > 12:
        return list(v[:12]) + ["..."]
    return v if not isinstance(v, tuple) else list(v)


# ── verdicts ─────────────────────────────────────────────────────────


def _cand_str(c: tuple | None) -> str:
    if c is None:
        return ""
    p, off, w = c
    if off is None:
        return p if w <= 0 else f"{p} ({w * 8}-bit)"
    return f"{p} @{off} u{w * 8}"


@dataclass
class Verdict:
    name: str
    mod_path: str
    verdict: str          # verified / refuted / unprovable / proven-unmapped
    reason: str
    joined: int
    distinct: int
    off_mode: int
    old_width: int = 0
    best: str = ""
    best_rate: float = 0.0
    best_den: int = 0
    stable_rate: float | None = None
    stable_den: int = 0
    strong: list[str] = field(default_factory=list)
    twins: list[str] = field(default_factory=list)
    resolver: str = ""
    resolver_status: str = ""
    resolver_rate: float | None = None
    proven: list | None = None
    via: str = ""
    misses: list = field(default_factory=list)
    oracle: str = ""


def _step_in(node: C.Node, path: str) -> tuple[C.Node, str]:
    """Through structs of one member (a reader's ``v``, a one-member
    element), as the data side's leaves are named."""
    while node.kind == C.STRUCT and len(node.children or ()) == 1:
        path = f"{path}.{node.names[0]}"
        node = node.children[0]
    return node, path


def resolve_name(lz, game: str, stem: str, mod_path: str,
                 samples: list[tuple]) -> tuple:
    """``(location, status, transform)`` the resolver gives ``mod_path``
    on a record (and element) the name was joined on, else
    ``(None, reason, None)``."""
    names = lz.field_names()
    last = "never resolves"
    #: a non-leaf answer (e.g. another variant case on this sample) is
    #: kept only if no sample gives a leaf
    other = None
    for key, pos in samples or [(r.key, None) for r in
                                lz.table.records[:3]]:
        tree = lz.tree(key)
        p = mod_path.replace("{i}", str(pos if pos is not None else 0))
        try:
            r = N.resolve(cls=lz.cls, build=lz.layout or "2.07", game=game,
                          stem=stem, field_names=names, tree=tree, path=p)
        except (N.NameRefused, C.CodecError) as exc:
            last = str(exc)
            continue
        status = "positional" if r.positional else "verified"
        if r.view is not None:
            return ((_shape(r.path), r.view.offset, r.view.width), status,
                    r.transform)
        node, path = _step_in(r.node, r.path)
        shape = _shape(path)
        lr = _leaf_raw(node)
        if lr is not None:
            return (shape, None, lr[1]), status, r.transform
        if node.kind == C.CSTRING:
            return (shape, None, -1), status, r.transform
        if node.kind in (C.LIST, C.ARRAY):
            return (shape, None, 0), status, r.transform
        other = other or ((shape, None, -2), status, r.transform)
    return other or (None, last, None)


def _weak(s: Score) -> str | None:
    distinct = len(s.vals)
    top = s.vals.most_common(1)[0][1] if s.vals else 0
    off = s.joined - top
    if s.joined < MIN_JOINED:
        return f"only {s.joined} joined value(s) (< {MIN_JOINED})"
    if distinct < 2:
        return "constant: one value on every joined record"
    if distinct == 2 and off < MIN_OFF_BINARY:
        return (f"two values, {off} of {s.joined} off the common one "
                f"(< {MIN_OFF_BINARY})")
    if off < MIN_OFF_MODE:
        return (f"{distinct} values but only {off} of {s.joined} off the "
                f"common one (< {MIN_OFF_MODE})")
    return None


def _rates(s: Score) -> list[tuple[float, int, tuple]]:
    rates = sorted(((a / s.den[c], s.den[c], c) for c, a in s.agree.items()
                    if s.den[c]), key=lambda t: (-t[0], -t[1], repr(t[2])))
    # a location present on under half the joined values (a deep
    # optional) can't stand for the name
    cover = max(1, s.joined // 2)
    return [t for t in rates if t[1] >= cover]


def _classes(strong: list[tuple], d: Detail) -> list[list[tuple]]:
    """Strong locations grouped into copies (the same value wherever
    both exist, on >= 99.9% of the joined values)."""
    classes: list[list[tuple]] = []
    for c in [c for _r, _d, c in strong]:
        for cl in classes:
            a, b = sorted((cl[0], c), key=repr)
            both, eq = d.pair.get((a, b), (0, 0))
            if both and eq / both >= 0.999:
                cl.append(c)
                break
        else:
            classes.append([c])
    return classes


def _width_ok(cl: list[tuple], ow: int, s: Score) -> bool:
    """Same width, or wider where every agreeing game value fits the old
    width (it agreed with an old value, so it does)."""
    return all(c[2] <= 0 or ow <= 0 or c[2] >= ow for c in cl)


def classify(s: Score, d: Detail) -> tuple[list, list, list]:
    """``(rates, strong, classes)`` of one name's score."""
    rates = _rates(s)
    strong = [t for t in rates if t[0] >= PASS_RATE]
    return rates, strong, _classes(strong, d)


def judge(old: OldTable, lz, nm: str, p: Pass, game: str) -> Verdict:
    s = p.scores[nm]
    st = p.stable.get(nm)
    d = p.details.get(nm, Detail())
    mod_path = old.mod_paths.get(nm, nm)
    top_n = s.vals.most_common(1)[0][1] if s.vals else 0
    v = Verdict(nm, mod_path, "", "", s.joined, len(s.vals),
                s.joined - top_n, _old_width(old, nm))
    rates, strong, classes = classify(s, d)
    if rates:
        v.best = _cand_str(rates[0][2])
        v.best_rate, v.best_den = rates[0][0], rates[0][1]
    res, status, transform = resolve_name(lz, game, old.stem, mod_path,
                                          s.samples)
    if res is not None:
        v.resolver = _cand_str(res)
        v.resolver_status = status + (f" ({transform})" if transform
                                      else "")
        if s.den.get(res):
            v.resolver_rate = s.agree.get(res, 0) / s.den[res]
    else:
        v.resolver_status = f"refused: {status[:200]}"
    show = res if res is not None else (rates[0][2] if rates else None)
    v.misses = d.misses.get(show, [])
    how = ""
    weak = _weak(s)
    if not weak and not strong and st is not None and rates \
            and rates[0][0] >= DRIFT_FLOOR:
        # Rebalanced records: judge on the groups whose other anchored
        # names all hold their old values, if enough are left.
        srates, sstrong, sclasses = classify(st, d)
        if srates:
            v.stable_rate, v.stable_den = srates[0][0], srates[0][1]
        if st.joined >= max(MIN_JOINED, s.joined // 2) and not _weak(st) \
                and sstrong and sclasses \
                and sclasses[0][0] == rates[0][2]:
            strong, classes = sstrong, sclasses
            how = (f" on the {st.joined} of {s.joined} joined values whose "
                   f"group the game didn't rebalance ({rates[0][0]:.2%} on "
                   f"all)")
    v.strong = [f"{_cand_str(c)} {r:.4f} of {n}" for r, n, c in strong[:8]]
    if not s.joined:
        v.verdict, v.reason = "unprovable", "no joined values"
    elif weak:
        v.verdict, v.reason = "unprovable", weak
        if v.resolver_rate is not None and v.resolver_rate < 0.5:
            v.reason += (f"; the resolver's location holds the old value "
                         f"on only {v.resolver_rate:.1%}")
    elif not strong:
        v.verdict = "unprovable"
        v.reason = (f"nothing agrees on >= {PASS_RATE:.0%}: best "
                    f"{v.best} {v.best_rate:.2%} of {v.best_den}")
        if v.stable_rate is not None:
            v.reason += (f" ({v.stable_rate:.2%} of {v.stable_den} "
                         f"unrebalanced)")
        if v.resolver_rate is not None and v.resolver_rate < 0.5:
            v.verdict = "refuted"
            v.reason = (f"the resolver's location holds the old value on "
                        f"only {v.resolver_rate:.1%}; " + v.reason)
    elif len(classes) > 1:
        v.verdict = "unprovable"
        v.reason = (f"ambiguous: {len(classes)} unrelated locations agree "
                    f"({', '.join(_cand_str(cl[0]) for cl in classes[:4])})")
        if res is not None and not any(res in cl for cl in classes) \
                and v.resolver_rate is not None and v.resolver_rate < 0.5:
            v.verdict = "refuted"
            v.reason += "; the resolver's location isn't one of them"
    else:
        cl = classes[0]
        v.proven = [list(c) for c in cl]
        v.twins = [_cand_str(c) for c in cl[1:]]
        r_, n_, c_ = strong[0]
        twin = (f"; holds the same value as {', '.join(v.twins)} on every "
                f"joined record" if v.twins else "")
        if res is None:
            v.verdict = "proven-unmapped"
            v.reason = (f"the data proves {_cand_str(c_)} ({r_:.2%} of "
                        f"{n_}{how}){twin}, but the resolver refuses the "
                        f"name")
        elif res in cl and not _width_ok([res], v.old_width, s):
            v.verdict = "unprovable"
            v.reason = (f"width: the old field is {v.old_width * 8}-bit, "
                        f"the 2.07 location {res[2] * 8}-bit")
        elif res in cl:
            v.verdict = "verified"
            sc = s if not how else st
            r2 = sc.agree.get(res, 0) / sc.den[res] if sc.den.get(res) else r_
            v.reason = (f"one location agrees: {r2:.2%} of "
                        f"{sc.den.get(res, n_)} joined values{how}{twin}")
            if res[2] > v.old_width > 0:
                v.reason += (f"; the location is wider ({res[2] * 8}-bit) "
                             f"than the old field ({v.old_width * 8}-bit)")
        elif v.resolver_rate is None:
            v.verdict = "unprovable"
            v.reason = (f"the data finds {_cand_str(c_)} ({r_:.2%} of "
                        f"{n_}{how}), but the resolver's location "
                        f"{v.resolver} can't be compared on the joined "
                        f"records (another shape on 2.07)")
        else:
            v.verdict = "refuted"
            v.reason = (f"the data proves {_cand_str(c_)} ({r_:.2%} of "
                        f"{n_}{how}), the resolver's location {v.resolver} "
                        f"holds the old value on {v.resolver_rate:.1%}")
    if how and (v.verdict in ("verified", "proven-unmapped")
                or v.verdict == "refuted" and not (
                    v.resolver_rate is not None and v.resolver_rate < 0.5)):
        # below the bar on all joined values: evidence, not proof (a
        # resolver's place that holds under half of them stays refuted)
        v.verdict = "unprovable"
        v.reason = (f"rebalanced: below {PASS_RATE:.0%} on all joined "
                    f"values; " + v.reason)
    return v


def analyse(old: OldTable, lz, game: str,
            names: Iterable[str] | None = None) -> list[Verdict]:
    """Two passes over the joined records: the first finds each name's
    best location (its anchor, when one location holds >= ``DRIFT_FLOOR``
    of it), the second rescores with rebalanced groups set aside and
    collects copies and misses."""
    want = set(names) if names else None
    p1 = score(old, lz, want=want)
    anchors: dict[str, tuple] = {}
    watch: dict[str, list[tuple]] = {}
    for nm, s in p1.scores.items():
        rates = _rates(s)
        if rates and rates[0][0] >= DRIFT_FLOOR and not _weak(s):
            anchors[nm] = rates[0][2]
        locs = [c for _r, _n, c in rates[:6]]
        watch[nm] = locs
    for nm in list(p1.scores):
        res, _st, _t = resolve_name(lz, game, old.stem,
                                    old.mod_paths.get(nm, nm),
                                    p1.scores[nm].samples)
        if res is not None:
            watch[nm] = list(dict.fromkeys(watch[nm] + [res]))
    p2 = score(old, lz, anchors, watch, want)
    return [judge(old, lz, nm, p2, game)
            for nm in sorted(p2.scores, key=lambda n: (
                n not in ITEMINFO_POPULAR, n))
            if want is None or nm in want]


# ── second oracles ───────────────────────────────────────────────────
#
# Equality on >= 99% is the first rule. Some names miss it only because
# the game rebalanced values (drop rates and amounts) or because their
# value is constant (a byte every element holds the same). An oracle
# proves the place another way, each with its own numbers in the
# report: a sum or order every record of the game obeys, a chain through
# a nearer build (the committed game 2.06 fixture), or whole elements
# equal byte for byte. An oracle never stands alone: every one also
# needs the name's own equality (or its element's) on a large majority,
# no other location close, and the resolver to reach the same place.

#: an oracle's equality floor on all joined values, and the bar the rest
#: of the location's competitors must stay under
ORACLE_FLOOR = 0.95
ORACLE_RIVAL = 0.90


@dataclass
class Oracle:
    loc: tuple            # (shape, view offset or None, width)
    ok: bool
    evidence: str


def _int(n: C.Node) -> int:
    return int.from_bytes(n.buf[n.start:n.end], "little")


def _list_node(n: C.Node) -> C.Node:
    while n.kind not in (C.LIST, C.ARRAY):
        n = n.children[-1]
    return n


DROP_PRE = "_list[].m0.v.value.v.m1.pre"


def oracle_dropset(old: OldTable, lz) -> dict[str, Oracle]:
    """rates -> pre.m4, min -> pre.m6, max -> pre.m7.

    * sum: on game 2.07 the m4 of a set's drops add up to the set's
      ``_totalDropRate`` on every set (m4 is the drop rate); on vanilla
      1.13 a set's rates add up to 1,000,000 (2.07's usual total) on
      most sets (rates is the drop rate);
    * order: m6 <= m7 on every 2.07 drop, min <= max on every 1.13 drop;
    * equality on >= ``ORACLE_FLOOR`` of all joined drops, no other int
      of the DropInfo on >= ``ORACLE_RIVAL``, and on >= 99% of the drops
      of the sets whose *other* field the game left alone (rates judged
      on the sets whose min and max all hold, min/max on the sets whose
      rates all hold: a cross-check, not a self-selection)."""
    names = lz.field_names()
    li, ti = names.index("_list"), names.index("_totalDropRate")
    pre_names = ("m3", "m4", "m5", "m6", "m7", "m8")
    inv = Counter()
    drops: list[tuple[str, dict, dict]] = []   # (set, old drop, 2.07 ints)
    #: sets whose drop count changed: rebalanced, whatever field
    resized: set = set()
    joined_keys = dict(joined(old, lz))
    for r in lz.table.records:
        t = lz.tree(r.key)
        lst = _list_node(t.children[li])
        if not lst.children:
            continue
        inv["sets"] += 1
        total = 0
        by: dict[int, list[dict]] = defaultdict(list)
        for el in lst.children:
            v = C.get(el, "m0.v.value.v")
            pre = C.get(v, "m1.pre")
            ints = {f"pre.{m}": _int(C.get(pre, m)) for m in pre_names}
            ints["m0"] = _int(C.get(v, "m0"))
            total += ints["pre.m4"]
            inv["drops"] += 1
            inv["m6<=m7"] += ints["pre.m6"] <= ints["pre.m7"]
            by[ints["m0"]].append(ints)
        inv["sum"] += total == _int(t.children[ti])
        ok = joined_keys.get(r.key)
        if ok is None:
            continue
        ol = old.records[ok].lists.get("drops")
        if ol is None:
            continue
        oc = Counter(e["item_key"][0] for e in ol.elems)
        if len(ol.elems) != len(lst.children):
            resized.add(ok)
        for e in ol.elems:
            k = e["item_key"][0]
            if oc[k] == 1 and len(by.get(k, ())) == 1:
                drops.append((ok, e, by[k][0]))
    osets = osum = odrops = oorder = 0
    for rec in old.records.values():
        ol = rec.lists.get("drops")
        if not ol or not ol.elems:
            continue
        osets += 1
        osum += sum(e["rates"][0] for e in ol.elems) == 1_000_000
        for e in ol.elems:
            odrops += 1
            oorder += e["min_value"][0] <= e["max_value"][0]
    rate_ok: dict = defaultdict(lambda: True)
    mm_ok: dict = defaultdict(lambda: True)
    for s in resized:
        rate_ok[s] = mm_ok[s] = False
    for s, e, g in drops:
        rate_ok[s] &= g["pre.m4"] == e["rates"][0]
        mm_ok[s] &= (g["pre.m6"] == e["min_value"][0]
                     and g["pre.m7"] == e["max_value"][0])
    inv_ok = (inv["sum"] == inv["sets"] and inv["m6<=m7"] == inv["drops"]
              and oorder == odrops and osets and osum / osets >= 0.95)
    inv_txt = (f"game: sum of m4 = _totalDropRate on {inv['sum']:,}/"
               f"{inv['sets']:,} sets, m6 <= m7 on {inv['m6<=m7']:,}/"
               f"{inv['drops']:,} drops; 1.13: rates sum to 1,000,000 on "
               f"{osum:,}/{osets:,} sets, min <= max on {oorder:,}/"
               f"{odrops:,} drops")
    out: dict[str, Oracle] = {}
    for nm, src, loc, filt in (
            ("rates", "rates", "pre.m4", mm_ok),
            ("min_value", "min_value", "pre.m6", rate_ok),
            ("max_amt", "min_value", "pre.m6", rate_ok),
            ("max_value", "max_value", "pre.m7", rate_ok),
            ("min_amt", "max_value", "pre.m7", rate_ok)):
        n = len(drops)
        agree = Counter()
        for _s, e, g in drops:
            for c, gv in g.items():
                agree[c] += gv == e[src][0]
        rate = agree[loc] / n if n else 0.0
        rival = max((a / n for c, a in agree.items() if c != loc),
                    default=0.0) if n else 1.0
        fs = [(e, g) for s, e, g in drops if filt[s]]
        frate = (sum(g[loc] == e[src][0] for e, g in fs) / len(fs)
                 if fs else 0.0)
        miss_sets = {s for s, e, g in drops if g[loc] != e[src][0]}
        ok = (inv_ok and n >= MIN_JOINED and rate >= ORACLE_FLOOR
              and rival < ORACLE_RIVAL and len(fs) >= n // 2
              and frate >= PASS_RATE)
        other = "min/max" if filt is mm_ok else "rates"
        out[f"drops.{nm}"] = Oracle(
            (f"{DROP_PRE}.{loc[4:]}", None, 8), ok,
            f"sum/order oracle: {loc} = {src} on {rate:.2%} of {n:,} "
            f"joined drops (the misses in {len(miss_sets)} sets; best "
            f"other int {rival:.2%}), {frate:.2%} of the {len(fs):,} "
            f"drops of sets whose {other} all hold and drop count didn't "
            f"change; " + inv_txt)
    return out


def _open_fixture_206(stem: str):
    from cdumm.engine.table_lazy_206 import open_lazy
    lz, _why = open_lazy(stem, fixture_bytes(FIXTURE_206, f"{stem}.pabgb"),
                        fixture_bytes(FIXTURE_206, f"{stem}.pabgh"))
    return lz if lz is not None and lz.layout == "2.06" else None


#: the committed game 2.06 tables (build 26949954)
FIXTURE_206 = "vanilla_b26949954"


def oracle_interaction(old: OldTable, lz) -> dict[str, Oracle]:
    """raw_a -> m10 and raw_b -> m11 through game 2.06: the old pivot
    pair is joined to the committed 2.06 fixture (one build nearer, fewer
    rebalances), and 2.06's pivots to 2.07's by entry name and position:
    every 2.07 pivot has 2.06's member layout and equals its 2.06 pivot
    except where the game changed m10's value, so 2.07's m10 is 2.06's."""
    lz6 = _open_fixture_206("interactioninfo")
    if lz6 is None:
        return {}

    def pivots(t) -> dict[str, list[C.Node]]:
        i = t.field_names().index("_interactionPivotList")
        return {t.entry_name(r.key): _list_node(t.tree(r.key).children[i])
                .children for r in t.table.records}

    p6, p7 = pivots(lz6), pivots(lz)
    shape = elems = whole = 0
    diff_at: Counter = Counter()
    for nm, l6 in p6.items():
        l7 = p7.get(nm)
        if l7 is None or len(l7) != len(l6):
            continue
        for a, b in zip(l6, l7):
            elems += 1
            if list(a.names) != list(b.names) or [
                    c.end - c.start for c in a.children] != [
                    c.end - c.start for c in b.children]:
                continue
            shape += 1
            d = [m for m, x, y in zip(a.names, a.children, b.children)
                 if x.buf[x.start:x.end] != y.buf[y.start:y.end]]
            whole += not d
            for m in d:
                diff_at[m] += 1
    chain_ok = elems >= MIN_JOINED and shape == elems \
        and whole / elems >= PASS_RATE
    out: dict[str, Oracle] = {}
    for nm, loc in (("raw_a", "m10"), ("raw_b", "m11")):
        n = 0
        agree: Counter = Counter()
        vals: Counter = Counter()
        for rec_nm, okey in ((lz.entry_name(k), ok) for k, ok
                             in joined(old, lz)):
            ol = old.records[okey].lists.get("interaction_pivot_list")
            l6 = p6.get(rec_nm)
            if not ol or not l6:
                continue
            v = ol.elems[0][nm][0]
            n += 1
            vals[v] += 1
            for m, c in zip(l6[0].names, l6[0].children):
                if c.children is None and c.end - c.start == 4:
                    agree[m] += _int(c) == v
        rate = agree[loc] / n if n else 0.0
        rival = max((a / n for m, a in agree.items() if m != loc),
                    default=0.0) if n else 1.0
        ok = (chain_ok and n >= MIN_JOINED and len(vals) >= MIN_DISTINCT
              and rate >= PASS_RATE and rival < ORACLE_RIVAL)
        out[f"interaction_pivot_list.{nm}"] = Oracle(
            (f"_interactionPivotList[].{loc}", None, 4), ok,
            f"chain oracle via game 2.06 ({FIXTURE_206}): {loc} = {nm} on "
            f"{rate:.2%} of {n} joined pivots ({len(vals)} values, best "
            f"other member {rival:.2%}); 2.06 vs 2.07: {shape}/{elems} "
            f"pivots with the same members, {whole}/{elems} equal whole, "
            f"the rest differ only at {sorted(diff_at) or 'nothing'}")
    return out


def _oracle_identity(old: OldTable, lz, lname: str, field_: str,
                     members: tuple[str, ...], fmt: str,
                     views: dict[str, tuple[int, int]],
                     covered: dict[str, tuple[int, int]]
                     ) -> dict[str, Oracle]:
    """Whole elements byte for byte: the old reader's element (its
    ``members`` packed as ``fmt``, the layout it reads) against the 2.07
    element, joined by position in records of equal list length. A view
    is proven when the elements are equal on >= 99% of >= ``MIN_JOINED``
    elements with >= 10 distinct elements, and every differing byte lies
    inside another name's verified view (``covered``)."""
    i = lz.field_names().index(field_)
    n = same = 0
    distinct: set = set()
    bad_bytes: Counter = Counter()
    for key, okey in joined(old, lz):
        ol = old.records[okey].lists.get(lname)
        lst = _list_node(lz.tree(key).children[i]).children
        if not ol or len(ol.elems) != len(lst):
            continue
        for oe, ne in zip(ol.elems, lst):
            ob = struct.pack(fmt, *(oe[m][0] for m in members))
            nb = bytes(ne.buf[ne.start:ne.end])
            n += 1
            distinct.add(ob)
            if ob == nb:
                same += 1
                continue
            if len(ob) != len(nb):
                bad_bytes[-1] += 1
                continue
            for j, (x, y) in enumerate(zip(ob, nb)):
                if x != y:
                    bad_bytes[j] += 1
    cover = set()
    for off, w in covered.values():
        cover |= set(range(off, off + w))
    loose = sorted(set(bad_bytes) - cover)
    base_ok = (n >= MIN_JOINED and len(distinct) >= MIN_OFF_MODE
               and n and same / n >= PASS_RATE and not loose)
    out = {}
    for nm, (off, w) in views.items():
        ok = base_ok and not set(range(off, off + w)) & set(bad_bytes)
        out[f"{lname}.{nm}"] = Oracle(
            (f"{field_}[]", off, w), ok,
            f"identity oracle: the old {struct.calcsize(fmt)}-byte element "
            f"({', '.join(members)}) equals the 2.07 element byte for byte "
            f"on {same}/{n} joined elements ({len(distinct)} distinct); "
            f"differing bytes: {sorted(bad_bytes) or 'none'}")
    return out


def oracle_skill(old: OldTable, lz) -> dict[str, Oracle]:
    vs = {"a": (0, 1), "stat_type": (0, 1)}
    covered = {"d": (6, 8)}
    return _oracle_identity(
        old, lz, "use_resource_stat_list", "_useResourceStatList",
        ("stat_type", "stat_hash", "flag", "value", "hash2", "hash3"),
        "<BIBQII", vs, covered)


def oracle_npcinfo(old: OldTable, lz) -> dict[str, Oracle]:
    """Both dye lists carry the same target keys, so the first rule
    finds each list's target key in the other list too; the lists'
    own elements, equal byte for byte, say which is which."""
    out = _oracle_identity(
        old, lz, "dye_color_group_data_list", "_dyeColorGroupDataList",
        ("dye_color_group_key", "dye_target_key"), "<II",
        {"dye_color_group_key": (0, 4), "dye_target_key": (4, 4)}, {})
    out.update(_oracle_identity(
        old, lz, "dye_texture_set_data_list", "_dyeTextureSetDataList",
        ("texture_set_lookup", "dye_target_key"), "<HI",
        {"texture_set_lookup": (0, 2), "dye_target_key": (2, 4)}, {}))
    return out


ORACLES: dict[str, Callable[[OldTable, Any], dict[str, Oracle]]] = {
    "dropsetinfo": oracle_dropset,
    "interactioninfo": oracle_interaction,
    "skill": oracle_skill,
    "npcinfo": oracle_npcinfo,
}


def apply_oracles(stem: str, old: OldTable, lz, vs: list[Verdict]) -> None:
    """Promote a name the first rule left unprovable when its oracle
    holds and the resolver reaches the oracle's place; refute it when
    the oracle holds and the resolver goes elsewhere."""
    fn = ORACLES.get(stem)
    if fn is None:
        return
    got = fn(old, lz)
    for v in vs:
        o = got.get(v.name)
        if o is None:
            continue
        v.oracle = o.evidence
        if v.verdict == "verified":
            continue
        if not o.ok:
            v.reason += f"; {o.evidence} (doesn't hold)"
            continue
        if v.resolver == _cand_str(o.loc):
            v.via = v.verdict
            v.verdict = "verified"
            v.reason = f"{o.evidence}; first rule: {v.reason}"
        else:
            v.verdict = "refuted"
            v.reason = (f"{o.evidence}, but the resolver goes to "
                        f"{v.resolver or 'nowhere'}")



def _old_width(old: OldTable, nm: str) -> int:
    for r in old.records.values():
        if nm in r.scalars:
            return r.scalars[nm][1]
        if "." in nm:
            lname, m = nm.split(".", 1)
            lst = r.lists.get(lname)
            if lst:
                for e in lst.elems:
                    if m in e:
                        return e[m][1]
    return 0


# ── driver ───────────────────────────────────────────────────────────

#: Old-fixture build -> the game builds to use, nearest first. Only the
#: 2.07 builds count for a verdict (the aliases are 2.07 paths); the
#: first whose write policy accepts the table's bytes is used.
PREFER = ("2.07", "2.07.01", "2.07.02", "2.07.03")


def _check_out(out: Path, games: list[Path]) -> None:
    o = out.resolve()
    for g in games:
        g = g.resolve()
        if o == g or g in o.parents:
            raise SystemExit(f"--out {out} is inside the install {g}")
    if any(p.name.lower() == "cdmods" for p in [o, *o.parents]):
        raise SystemExit(f"--out {out} is inside a CDMods folder")
    if (o.drive or "").upper().startswith("E"):
        raise SystemExit("--out is on E: (the game install drive)")


def _rank(g: Path) -> int:
    try:
        return PREFER.index(g.name)
    except ValueError:
        return len(PREFER)


def open_game_table(stem: str, games: list[Path], out: Path):
    """``(LazyTable, game dir, notes)``: the table from the nearest game
    build whose write policy accepts it."""
    from cdumm.engine.table_lazy_206 import open_lazy
    notes = []
    for g in sorted(games, key=_rank):
        gt = game_tables(g, [stem], out / "game" / g.name)
        if stem not in gt:
            notes.append(f"{g.name}: no {stem}")
            continue
        lz, why = open_lazy(stem, *gt[stem])
        if lz is None:
            notes.append(f"{g.name}: {why}")
            continue
        return lz, g, notes
    return None, None, notes


def derive_table(stem: str, games: list[Path], out: Path,
                 names: Iterable[str] | None = None) -> dict:
    """The report for one table (``names``: only these old names)."""
    t0 = time.time()
    if stem in NO_FIXTURE:
        return {"error": NO_FIXTURE[stem]}
    old = OLD_READERS[stem]()
    if not old.names and not old.by_name:
        body = fixture_bytes(old.fixture, f"{stem}.pabgb")
        header = fixture_bytes(old.fixture, f"{stem}.pabgh")
        old.names = {k: n for k, n in _names(
            body, _bounds(header, body, stem)).items() if k in old.records}
    _check_out(out, games)
    lz, used, notes = open_game_table(stem, games, out)
    if lz is None:
        return {"error": "; ".join(notes)}
    label = game_label(used)
    vs = analyse(old, lz, label, names)
    apply_oracles(stem, old, lz, vs)
    return {
        "fixture": old.fixture, "reader": old.reader, "note": old.note,
        "game": label, "game_dir": used.name, "layout": lz.layout,
        "class": lz.cls, "old_records": len(old.records),
        "game_records": len(lz.table.records),
        "joined_records": len(joined(old, lz)),
        "join": "name" if (old.by_name or old.names) else "key",
        "seconds": round(time.time() - t0, 1),
        "names": [v.__dict__ for v in vs]}


def run(tables: list[str], games: list[Path], out: Path) -> dict:
    _check_out(out, games)
    out.mkdir(parents=True, exist_ok=True)
    report: dict = {"thresholds": {
        "pass_rate": PASS_RATE, "min_distinct": MIN_DISTINCT,
        "min_off_mode": MIN_OFF_MODE, "min_off_binary": MIN_OFF_BINARY,
        "min_joined": MIN_JOINED}, "tables": {}}
    for stem in tables:
        t = report["tables"][stem] = derive_table(stem, games, out)
        print(f"{stem}: {len(t.get('names', []))} names, "
              f"{t.get('joined_records', 0)} joined records "
              f"({t.get('seconds', 0)}s) {t.get('error', '')}", flush=True)
    return report


def markdown(report: dict) -> str:
    lines = [
        ("| table | name (mod path) | verdict | joined | distinct | "
         "best 2.07 location | resolver | why |"),
        "|---|---|---|---|---|---|---|---|"]
    for stem, t in report["tables"].items():
        if "error" in t:
            lines.append(f"| {stem} | (all) | unprovable | 0 | 0 | | | "
                         f"{t['error']} |")
            continue
        for v in t["names"]:
            loc = v["best"]
            if loc:
                loc += f" {v['best_rate']:.2%} of {v['best_den']}"
            res = f"{v['resolver']} {v['resolver_status']}".strip()
            lines.append(
                f"| {stem} | `{v['mod_path']}` | {v['verdict']} | "
                f"{v['joined']} | {v['distinct']} | {loc} | "
                f"{res.replace('|', '/')} | {v['reason'].replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--out", required=True, type=Path,
                    help="the only folder written (report, cached tables)")
    ap.add_argument("--game", action="append", type=Path, required=True,
                    help="a game 2.07.0x install (read only); repeatable, "
                         "the nearest build whose write policy accepts a "
                         "table is used")
    ap.add_argument("--tables", default=",".join(
        list(OLD_READERS) + list(NO_FIXTURE)))
    args = ap.parse_args(argv)
    tables = [t.strip() for t in args.tables.split(",") if t.strip()]
    report = run(tables, args.game, args.out)
    (args.out / "report.json").write_text(
        json.dumps(report, indent=1, default=str), encoding="utf-8")
    (args.out / "report.md").write_text(markdown(report), encoding="utf-8")
    counts = Counter(v["verdict"] for t in report["tables"].values()
                     for v in t.get("names", []))
    print(dict(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
