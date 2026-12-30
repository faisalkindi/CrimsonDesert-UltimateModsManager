"""Vanilla tables of game builds a byte-patch mod may have been made for.

A JSON byte patch (``{patches: [{game_file, changes: [{offset, original,
patched}]}]}``) names bytes of one build's table. On game 2.06+ every
table was re-framed, so those offsets mean nothing on the installed game
unless CDUMM holds the table of the build the mod was made for (its
*source build*) and something that reads that table exactly (its
*source decoder*). ``bytepatch_translate`` uses both to turn each change
into field edits (record key + field path + bytes).

A source table is ``(label, stem, body, header)``. Its decoder, if any:

* ``LayoutDecoder``: a shipped per-build layout
  (``semantic.build_layouts.schema_for_bytes``: the bytes are pinned by,
  or every record tiles under, the layout) over a name-first (2.04) or
  2.06+ framing. Records decode to ``table_codec_206`` trees, which keep
  every value's bytes, so a change's bytes are placed on exact values.
* ``NativeItemDecoder``: iteminfo of the key-first 1.x builds, read by
  ``iteminfo_native_parser``. Admitted only when the layout it detects
  reads every record with nothing left opaque or over, and writes the
  whole table back byte for byte. Its values are named by that parser,
  so each name is proven against the installed game's layout before use
  (``bytepatch_translate``).
* inventory of the key-first 1.x builds: a ``LayoutDecoder`` with the
  fields in ``_INVENTORY_1X``, when they read every record exactly.

Anything else has no decoder, and its changes are refused.

Where the tables come from: the installed game (always), and bank
directories (``CDUMM_SOURCE_BANK``, ``os.pathsep``-separated, or given by
the caller). A bank directory is either one build (it holds
``<stem>.pabgb``/``.pabgh``, optionally zlib-compressed as ``.zlib``, or
a game copy: ``0008/0.pamt`` in it or its ``packages``) or a folder of such builds. A build's
label is its ``build.txt`` if it has one, else read off the folder name
(``vanilla113`` -> ``1.13``, ``vanilla20408`` -> ``2.04.08``,
``2.07.03`` as it is). Nothing here ships game data or writes anywhere.
"""
from __future__ import annotations

import bisect
import hashlib
import logging
import os
import re
import threading
import zlib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cdumm.engine import table_codec_206 as C

logger = logging.getLogger(__name__)

__all__ = ["BANK_ENV", "LayoutDecoder", "NativeItemDecoder", "SourceBank",
           "SourceRecord", "SourceTable", "label_for_dir"]

BANK_ENV = "CDUMM_SOURCE_BANK"


def label_for_dir(name: str) -> str:
    """A build label from a folder name."""
    m = re.fullmatch(r"vanilla(\d+)", name)
    if m:
        d = m.group(1)
        if len(d) == 5:            # 20408 -> 2.04.08
            return f"{d[0]}.{d[1:3]}.{d[3:]}"
        if len(d) == 4:            # 1161 -> 1.16.1
            return f"{d[0]}.{d[1:3]}.{d[3:]}"
        if len(d) == 3:            # 113 -> 1.13
            return f"{d[0]}.{d[1:]}"
        return d
    m = re.fullmatch(r"vanilla_b(\d+)", name)
    if m:
        return f"Steam build {m.group(1)}"
    return name


def _sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


@dataclass(frozen=True)
class SourceRecord:
    key: int
    name: str
    start: int          # record start (its key or name) in the body
    payload: int        # first byte after the key, name and ordinal
    end: int            # one past its last byte


class LayoutDecoder:
    """Records of a table a shipped layout reads exactly."""

    kind = "layout"

    def __init__(self, fields: list[tuple[str, str]], build: str):
        self.fields = fields
        self.build = build
        self._trees: dict[int, C.Node] = {}

    def tree(self, table: SourceTable, rec: SourceRecord) -> C.Node:
        got = self._trees.get(rec.key)
        if got is None:
            got = C.decode_record(self.fields,
                                  table.body[rec.payload:rec.end])
            self._trees[rec.key] = got
        return got


#: inventory of the key-first builds, as game 1.13 has it; used for another
#: one only when it reads every record exactly. It has 2.04.08's fields in another order,
#: with smaller entries in ``_inventoryMoveDataList``. Proven on game 1.13's
#: table (1.15's is the same file): all 20 records read exactly, and 11 of
#: the 15 fields hold in every record what 2.04.08 has in the field of that
#: name and in no other. The other four match it in all but the 1 to 5
#: records the game changed (it added list entries and moves, and raised one
#: storage's maximum).
_INVENTORY_1X = [
    ("_isBlocked", "u8"),
    ("_pushableItemTypeList", "CArray<[u8;3]>"),
    ("_excludedItemTypeList", "CArray<[u8;3]>"),
    ("_inventoryMoveDataList", "CArray<1.13/inventory.move>"),
    ("_defaultSlotCount", "u16"),
    ("_maxSlotCount", "u16"),
    ("_pushItemAlertUIText", "LocalizableString"),
    ("_InventoryNameUIText", "LocalizableString"),
    ("_keyGuideLocalStringInfo", "u32"),
    ("_pushableCheckType", "u8"),
    ("_npcUsableData", "u64"),
    ("_isMoveableInventory", "u8"),
    ("_needSaveSlotCount", "u8"),
    ("_isPushableItemOnlyOne", "u8"),
    ("_collectionItemList", "CArray<[u8;12]>"),
]


def _inventory_1x() -> list[tuple[str, str]]:
    """``_INVENTORY_1X``, with the types it names registered."""
    from cdumm.semantic.pabgb_types import SUBSTRUCT_DEFS, TAGGED_VARIANT_DEFS
    TAGGED_VARIANT_DEFS.setdefault("1.13/inventory.cond", {
        "discriminator": "u8", "variants": {0: "", 1: "[u8;9]"}})
    SUBSTRUCT_DEFS.setdefault("1.13/inventory.move", [
        ("m0", "u8"), ("m1", "u16"), ("m2", "u16"), ("m3", "u32"),
        ("m4", "LocalizableString"), ("m5", "LocalizableString"),
        ("m6", "LocalizableString"), ("m7", "CArray<[u8;13]>"),
        ("m8", "1.13/inventory.cond"), ("m9", "LocalizableString")])
    return _INVENTORY_1X


class NativeItemDecoder:
    """iteminfo of a key-first build, through ``iteminfo_native_parser``
    with the layout it detects (``label``)."""

    kind = "native"

    def __init__(self, fields: Any, label: str, items: dict[int, dict]):
        self.fields = fields
        self.label = label
        self.items = items

    def record(self, rec: SourceRecord) -> dict:
        return self.items[rec.key]

    def parse(self, data: bytes) -> tuple[dict, int]:
        """One record from ``data`` (a whole record, key first): its dict
        and where the parse ended."""
        from cdumm.engine import iteminfo_native_parser as P
        r = P._Reader(data, 0, rec_end=len(data))
        it = P._read_item(r, fields=self.fields)
        return it, r.pos

    def spec(self) -> list[tuple[str, str]]:
        return [(s[0], s[1]) for s in (self.fields or [])]


_DECODERS: dict[tuple[str, str, str], tuple[Any, str | None]] = {}
_DECODERS_LOCK = threading.Lock()


@dataclass
class SourceTable:
    """One build's vanilla ``stem`` table."""

    label: str
    stem: str
    body: bytes
    header: bytes
    live: bool = False
    #: A layout to read the table with instead of a shipped one (tests).
    fields: list[tuple[str, str]] | None = None
    _frame: Any = None
    _starts: list[int] = field(default_factory=list)
    _recs: dict[int, SourceRecord] = field(default_factory=dict)
    _by_name: dict[str, int] = field(default_factory=dict)
    _start_key: dict[int, int] = field(default_factory=dict)
    _own: Any = None
    _shas: Any = None

    @property
    def sha(self) -> str:
        got = self._shas        # asked for once per change
        if got is None or got[0] is not self.body \
                or got[1] is not self.header:
            got = self._shas = (self.body, self.header,
                                _sha(self.body) + _sha(self.header))
        return got[2]

    def frame(self) -> tuple[int, dict[int, int], str] | None:
        """``(key_size, {key: offset}, order)`` when the header indexes
        the body under one record framing, else None."""
        if self._frame is None:
            from cdumm.semantic.parser import parse_pabgh_index
            from cdumm.semantic.record_header import table_header_order
            got: Any = False
            try:
                ks, offs = parse_pabgh_index(self.header, self.stem,
                                             body=self.body)
                order = table_header_order(self.body, offs, ks) \
                    if offs else None
                if order is not None:
                    got = (ks, offs, order)
            except Exception:
                logger.debug("%s %s: no index", self.label, self.stem,
                             exc_info=True)
            self._frame = got
            if got:
                self._index(*got)
        return self._frame or None

    def _index(self, ks: int, offs: dict[int, int], order: str) -> None:
        from cdumm.semantic.record_header import (
            KEY_ORDINAL,
            KeyOrdinalIndex,
            header_end,
            read_header,
        )
        ents = sorted((o, k) for k, o in offs.items())
        names = offs.names() if isinstance(offs, KeyOrdinalIndex) else {}
        sizes = ({e.key: e.size for e in offs.entries}
                 if isinstance(offs, KeyOrdinalIndex) else {})
        for i, (o, k) in enumerate(ents):
            end = ents[i + 1][0] if i + 1 < len(ents) else len(self.body)
            if k in sizes:
                end = o + sizes[k]
            pay = header_end(self.body, o, ks, order)
            if order == KEY_ORDINAL:
                name = names.get(k, "")
            else:
                h = read_header(self.body, o, ks, order)
                name = h[1].decode("utf-8", "replace") if h else ""
            rec = SourceRecord(k, name, o, pay if pay is not None else end,
                               end)
            self._recs[k] = rec
            self._starts.append(o)
            self._start_key[o] = k
            if name:
                self._by_name.setdefault(name, k)

    def records(self) -> dict[int, SourceRecord]:
        self.frame()
        return self._recs

    def record_at(self, off: int) -> SourceRecord | None:
        """The record whose bytes hold ``off``."""
        if not self.frame():
            return None
        i = bisect.bisect_right(self._starts, off) - 1
        if i < 0:
            return None
        rec = self._recs[self._start_key[self._starts[i]]]
        return rec if off < rec.end else None

    def by_key(self, key: int) -> SourceRecord | None:
        return self.records().get(key)

    def by_name(self, name: str) -> SourceRecord | None:
        self.frame()
        k = self._by_name.get(name)
        return self._recs.get(k) if k is not None else None

    # -- decoders ---------------------------------------------------------

    def decoder(self) -> tuple[Any, str | None]:
        """``(decoder, None)`` or ``(None, why)``. Cached per bytes."""
        if self.fields is not None:
            if self._own is None:
                self._own = LayoutDecoder(list(self.fields), self.label)
            return self._own, None
        ck = (self.stem, _sha(self.body), _sha(self.header))
        with _DECODERS_LOCK:
            got = _DECODERS.get(ck)
        if got is not None:
            return got
        got = self._make_decoder()
        with _DECODERS_LOCK:
            _DECODERS[ck] = got
        return got

    def _make_decoder(self) -> tuple[Any, str | None]:
        from cdumm.semantic.record_header import KEY_FIRST
        fr = self.frame()
        if fr is None:
            return None, (f"CDUMM can't index game {self.label}'s "
                          f"{self.stem} (its header and body don't agree)")
        _ks, offs, order = fr
        if order == KEY_FIRST:
            if self.stem == "iteminfo":
                return self._native_items(offs)
            if self.stem == "inventory" and (dec := self._inventory()):
                return dec, None
            return None, (f"CDUMM has no layout that reads game "
                          f"{self.label}'s {self.stem} exactly")
        from cdumm.semantic.build_layouts import schema_for_bytes
        try:
            sch = schema_for_bytes(self.stem, self.body, self.header)
        except Exception:
            logger.debug("schema_for_bytes failed", exc_info=True)
            sch = None
        if sch is None:
            return None, (f"CDUMM has no layout that reads game "
                          f"{self.label}'s {self.stem} exactly")
        fields = [(f.name, f.type_descriptor) for f in sch.fields]
        return LayoutDecoder(fields, getattr(sch, "build", "") or ""), None

    def _inventory(self) -> LayoutDecoder | None:
        """The 1.x inventory layout, when it reads every record exactly."""
        dec = LayoutDecoder(_inventory_1x(), "1.13")
        try:
            for rec in self._recs.values():
                dec.tree(self, rec)
        except C.CodecError:
            return None
        return dec

    def _native_items(self, offs: dict[int, int]) -> tuple[Any, str | None]:
        from cdumm.engine import iteminfo_native_parser as P
        why = (f"CDUMM's iteminfo reader doesn't read game {self.label}'s "
               f"iteminfo exactly")
        try:
            starts = sorted(offs.values())
            fields = P.detect_iteminfo_layout(self.body, starts)
            if fields is None:
                return None, why
            items = P.parse_iteminfo_from_bytes(self.body, starts,
                                                fields=fields)
            if any(it.get("_opaque_record") or it.get("_tail_slack")
                   for it in items):
                return None, why
            if P.serialize_iteminfo(items, fields=fields) != self.body:
                return None, why
        except Exception:
            logger.debug("native iteminfo read failed", exc_info=True)
            return None, why
        label = next((lb for lb, f in P._ITEM_LAYOUTS if f is fields), "?")
        return NativeItemDecoder(fields, label,
                                 {int(it["key"]): it for it in items}), None


# ── the bank ─────────────────────────────────────────────────────────────


def _read(p: Path) -> bytes | None:
    if p.is_file():
        return p.read_bytes()
    z = p.with_name(p.name + ".zlib")
    if z.is_file():
        return zlib.decompress(z.read_bytes())
    return None


class SourceBank:
    """Every held build's vanilla tables, read when first asked for."""

    def __init__(self, dirs: list[Path | str] | tuple = ()):
        self.builds: list[tuple[str, Path]] = []
        for d in dirs:
            self._add(Path(d))
        self._cache: dict[tuple[str, str], SourceTable | None] = {}
        self._lock = threading.Lock()

    @classmethod
    def from_env(cls, extra: list[Path | str] | tuple = ()) -> SourceBank:
        env = os.environ.get(BANK_ENV, "")
        dirs = [p for p in env.split(os.pathsep) if p.strip()]
        return cls([*dirs, *extra])

    @staticmethod
    def _is_build(d: Path) -> bool:
        if _copy_root(d) is not None:
            return True
        return any(p.suffix in (".pabgb", ".zlib") for p in d.iterdir()
                   if p.is_file())

    def _add(self, d: Path) -> None:
        if not d.is_dir():
            return
        try:
            if self._is_build(d):
                self.builds.append((self._label(d), d))
                return
            for sub in sorted(d.iterdir()):
                if sub.is_dir() and self._is_build(sub):
                    self.builds.append((self._label(sub), sub))
        except OSError:
            logger.debug("source bank dir %s unreadable", d, exc_info=True)

    @staticmethod
    def _label(d: Path) -> str:
        bt = d / "build.txt"
        if bt.is_file():
            got = bt.read_text(encoding="utf-8").strip()
            if got:
                return got
        return label_for_dir(d.name)

    def labels(self) -> list[str]:
        return [lb for lb, _d in self.builds]

    def table(self, label: str, d: Path, stem: str) -> SourceTable | None:
        ck = (str(d), stem)
        with self._lock:
            if ck in self._cache:
                return self._cache[ck]
        got = None
        try:
            if _copy_root(d) is not None:
                pair = _from_game_copy(d, stem)
            else:
                b = _read(d / f"{stem}.pabgb")
                h = _read(d / f"{stem}.pabgh")
                pair = (b, h) if b is not None and h is not None else None
            if pair is not None:
                got = SourceTable(label, stem, pair[0], pair[1])
        except Exception:
            logger.debug("source bank %s %s unreadable", d, stem,
                         exc_info=True)
        with self._lock:
            self._cache[ck] = got
        return got

    def tables(self, stem: str) -> list[SourceTable]:
        out = []
        for label, d in self.builds:
            t = self.table(label, d, stem)
            if t is not None:
                out.append(t)
        return out


_PAMTS: dict[str, list] = {}


def _from_game_copy(game: Path, stem: str) -> tuple[bytes, bytes] | None:
    """``stem``'s body and header out of a read-only game copy."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.json_patch_handler import _extract_from_paz
    pamt = _copy_root(game) / "0008" / "0.pamt"
    got: dict[str, bytes] = {}
    key = str(pamt)
    entries = _PAMTS.get(key)
    if entries is None:
        entries = _PAMTS[key] = list(parse_pamt(
            str(pamt), paz_dir=str(pamt.parent), full_paths=True))
    for e in entries:
        fn = e.path.rsplit("/", 1)[-1].lower()
        for ext, k in ((".staticinfobody", "b"), (".staticinfoheader", "h"),
                       (".pabgb", "b"), (".pabgh", "h")):
            if fn == stem + ext and k not in got:
                got[k] = _extract_from_paz(e)
    if "b" in got and "h" in got:
        return got["b"], got["h"]
    return None


def _copy_root(game: Path) -> Path | None:
    """The folder of a game copy that holds ``0008`` (a Windows install,
    or a macOS one's ``packages``), else None."""
    for root in (game, game / "packages", game / "Contents" / "packages"):
        if (root / "0008" / "0.pamt").is_file():
            return root
    return None
