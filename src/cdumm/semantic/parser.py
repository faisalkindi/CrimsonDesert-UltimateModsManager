"""Semantic parser for PABGB game data tables.

Parses binary PABGB files into structured records using the PABGH index
for entry boundaries. Each record becomes a dict of {field_name: value}
that can be diffed and merged at the field level.

PABGB format:
  .pabgh (index): count + N × (key + offset)
  .pabgb (body): sequential binary records at offsets from index
  Entry: u32 entry_id + u32 name_len + UTF-8 name + null + payload

Schema source: NattKh/CrimsonDesertModdingTools pabgb_complete_schema.json
  434 tables, 3708 fields from IDA Pro decompilation.
"""
from __future__ import annotations

import json
import logging
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cdumm.archive.table_ext import is_body_path, strip_table_ext
from cdumm.semantic.record_header import (
    KEY_ORDINAL,
    NAME_FIRST,
    KeyOrdinalIndex,
    header_end,
    looks_key_ordinal,
    parse_key_ordinal_index,
    read_header,
    table_header_order,
)

logger = logging.getLogger(__name__)

# Tables that use u32 count instead of u16 in pabgh header.
# From Potter's pycrimson: these specific tables have 4-byte count prefix.
#
# This list is now only a TIEBREAK, not the rule. It is hand-maintained,
# so it is wrong for any table nobody added -- `aimemoryinfo` needs a u32
# count, is absent here, and its index therefore did not parse at all,
# which makes the whole table unreachable to every writer. The width is
# now derived from the header (see `_pabgh_tilings`) and this list is
# consulted only when two tilings are both structurally valid, which
# happens only on tables with one or two entries.
UINT_COUNT_TABLES = frozenset({
    "characterappearanceindexinfo", "globalstagesequencerinfo",
    "sequencerspawninfo", "sheetmusicinfo", "spawningpoolautospawninfo",
    "itemuseinfo", "terrainregionautospawninfo", "textguideinfo",
    "validscheduleaction", "stageinfo", "questinfo", "gimmickeventtableinfo",
    "reviepointinfo", "aidialogstringinfo", "dialogsetinfo",
    "vibratepatterninfo", "platformachievementinfo",
    "levelgimmicksceneobjectinfo", "fieldlevelnametableinfo", "levelinfo",
    "board", "gameplaytrigger", "characterchange", "materialrelationinfo",
})

# Type → struct format + size mapping for the community schema types
_TYPE_MAP: dict[str, tuple[str, int]] = {
    "direct_u8": ("B", 1),
    "direct_u16": ("H", 2),
    "direct_u32": ("I", 4),
    "direct_u64": ("Q", 8),
    "direct_i8": ("b", 1),
    "direct_i16": ("h", 2),
    "direct_i32": ("i", 4),
    "direct_i64": ("q", 8),
    "direct_f32": ("f", 4),
    "direct_4B": ("I", 4),
    "direct_8B": ("Q", 8),
    "direct_12B": (None, 12),   # raw bytes, no struct format
    "direct_16B": (None, 16),
}


@dataclass(frozen=True)
class FieldSpec:
    """Schema definition for a single field in a PABGB record."""
    name: str
    stream_size: int         # bytes consumed from binary stream (0 if variable/walker-driven)
    field_type: str          # from schema: "direct_u32", "CString", etc.
    struct_fmt: str | None   # struct format char, None for complex types
    type_descriptor: str | None = None
    """Override type descriptor for the pabgb_types walker (e.g. ``"u32"``,
    ``"CArray<OccupiedEquipSlotData>"``, ``"COptional<DockingChildData>"``).
    Set when ``schemas/pabgb_type_overrides.json`` provides an entry for this
    field. Lets the format3 walker consume variable-length fields that the
    base schema marks as ``stream=?``. None = no override; use
    legacy field_type/stream_size logic."""


@dataclass
class TableSchema:
    """Schema for a PABGB table — field definitions in read order."""
    table_name: str
    fields: list[FieldSpec]
    no_null_skip: bool = False
    """Path B: when True, the apply pipeline must NOT use CDUMM's
    `_payload_offset` null-terminator skip for this table. The byte
    after the entry name is the first real field (e.g. ItemInfo's
    ``_isBlocked``), not a null. Set via ``_no_null_skip: true`` in
    the type-override file. Empirically required for ItemInfo."""
    no_entry_header: bool = False
    """Path B: when True, ``_payload_offset`` returns the raw pabgh
    entry offset — there is no CDUMM-style entry header (entry_id +
    name_len + name) to skip. The schema's first field is at byte 0
    of the entry. Set via ``_no_entry_header: true`` in the override
    file. Empirically required for RegionInfo (the upstream parser
    notes: 'There is NO per-entry name header in RegionInfo PABGB.
    The _key and _stringKey are regular fields read by the table
    reader')."""
    verified_fields: frozenset[str] | None = None
    """Verified-only display gate. ``None`` = table not yet hand-curated;
    show every schema field as decoded (legacy behavior). A set = only
    these fields have been validated against real record data; the GUI
    renders any other field as ``(unverified)`` instead of a possibly-
    wrong value. Set via ``_verified_fields: [...]`` in the override file.
    ``_key`` / ``_name`` are always trustworthy and never gated."""
    build: str | None = None
    """The game build of a per-build layout (``semantic.build_layouts``),
    e.g. ``"2.04.08"``; None for every schema ``get_schema`` returns. A
    schema with a build is for reading, with one exception: the 2.06
    value writer (``engine.format3_206``) walks it to place same-size
    writes, only in the tables and on the bytes its pinned list names.
    The Game Data grid offers no edits on it."""
    memory_order: bool = False
    """True when ``fields`` are still in the base schema's order: the
    order of the field descriptors in memory, which is not the order a
    record stores them, minus every field the base schema gives no stream
    size. ``_load_schemas`` sets it for each table whose override has no
    ``_ordered_fields``. No field position in such a schema is proven, so
    ``vouches_for`` refuses all of them unless ``verified_fields`` names
    them."""

    @property
    def fixed_record_size(self) -> int | None:
        """Total size if all fields are fixed-width, None if variable."""
        total = 0
        for f in self.fields:
            if f.field_type == "CString" or f.field_type.startswith("array"):
                return None  # variable-length
            total += f.stream_size
        return total


def vouches_for(schema, field: str) -> bool:
    """Whether a Format 3 write or match may trust ``schema``'s position
    for ``field``.

    A schema with ``verified_fields`` vouches for exactly those fields.
    One without them vouches for every field when its order was curated
    (``_ordered_fields``), and for none while it is still in the base
    schema's memory order (``memory_order``): placing a field from that
    order is a guess, and the guess is wrong for dropsetinfo's fields on
    every record of the committed 1.13 fixture.
    """
    vf = getattr(schema, "verified_fields", None)
    if vf is not None:
        return field in vf
    return not getattr(schema, "memory_order", False)


# ── Schema loading ──────────────────────────────────────────────────────────

_loaded_schemas: dict[str, TableSchema] | None = None


def _load_schemas() -> dict[str, TableSchema]:
    """Load table schemas from the bundled JSON schema file."""
    global _loaded_schemas
    if _loaded_schemas is not None:
        return _loaded_schemas

    # Look for schema file in multiple locations
    candidates = [
        Path(__file__).parent.parent.parent / "schemas" / "pabgb_complete_schema.json",
        Path(__file__).parent.parent.parent.parent / "schemas" / "pabgb_complete_schema.json",
    ]

    # Also check PyInstaller _MEIPASS
    if getattr(sys, "frozen", False):
        candidates.insert(0, Path(sys._MEIPASS) / "schemas" / "pabgb_complete_schema.json")

    schema_path = None
    for p in candidates:
        if p.exists():
            schema_path = p
            break

    if schema_path is None:
        logger.warning("PABGB schema file not found, semantic parsing unavailable")
        _loaded_schemas = {}
        return _loaded_schemas

    try:
        # utf-8-sig matches the override loader so a BOM-prefixed
        # base schema (e.g. edited via Notepad) doesn't silently
        # disable semantic parsing.
        with open(schema_path, "r", encoding="utf-8-sig") as f:
            raw = json.load(f)
    except Exception as e:
        logger.warning("Failed to load PABGB schema: %s", e)
        _loaded_schemas = {}
        return _loaded_schemas

    # Load type-descriptor overrides (Path B — fills the base schema's
    # stream=? gaps using crimson-rs-derived types). Same lookup order
    # as the base schema.
    overrides = _load_type_overrides(schema_path.parent)

    schemas: dict[str, TableSchema] = {}
    for table_name, fields_raw in raw.items():
        table_overrides = overrides.get(table_name, {})
        no_null_skip = bool(table_overrides.get("_no_null_skip", False))
        no_entry_header = bool(table_overrides.get("_no_entry_header", False))
        # `_verified_fields`: opt-in list of hand-validated fields. When
        # present, the GUI shows only these as decoded values and marks
        # every other field `(unverified)` — so a table can be worked
        # incrementally without ever presenting an unproven column.
        vf_raw = table_overrides.get("_verified_fields")
        verified_fields = frozenset(vf_raw) if vf_raw is not None else None
        # `_ordered_fields` REPLACES the upstream schema's array order.
        # The upstream schema sorts by memory address; the actual
        # on-disk deserialization order often differs (verified
        # empirically against vanilla ItemInfo 2026-04-27). When
        # provided, build the schema from this list, picking each
        # field's metadata from the upstream array (or from the
        # override entry).
        ordered = table_overrides.get("_ordered_fields")
        if ordered is not None:
            base_by_name = {fr.get("f", ""): fr for fr in fields_raw}
            # Refuse to load the table if any _ordered_fields entry has
            # neither a base schema entry NOR a type override providing
            # its width. The legacy fallback would silently drop such
            # fields, shifting every later field's offset (CONSENSUS-1
            # adversarial review finding 2026-04-27). Loud failure
            # forces author to fix the typo or add the override.
            unmatched = [
                fname for fname in ordered
                if fname not in base_by_name
                and not (table_overrides.get(fname) or {}).get("type")
            ]
            if unmatched:
                logger.error(
                    "Schema override for table '%s' lists fields in "
                    "_ordered_fields that have no base schema entry "
                    "AND no type override: %s. Refusing to load this "
                    "table — the silent drop would shift all later "
                    "field offsets. Either fix the typo or add a "
                    "type override for each listed field.",
                    table_name, unmatched)
                continue
            fields_raw = []
            for fname in ordered:
                base = base_by_name.get(fname, {"f": fname})
                fields_raw.append(base)
        fields = []
        for fr in fields_raw:
            fname = fr.get("f", "")
            ftype = fr.get("type", "")
            stream = fr.get("stream", 0)

            if not fname:
                continue

            # Apply type override if present. Overrides set type_descriptor;
            # the format3 walker (pabgb_types.consume_bytes) drives byte
            # consumption from the descriptor, so stream_size becomes a
            # hint rather than the source of truth. We still record the
            # primitive width when the descriptor is a known fixed type
            # so legacy callers that read stream_size keep working.
            override = table_overrides.get(fname)
            type_descriptor = None
            if override is not None:
                type_descriptor = override.get("type")
                # If the override is a primitive, set stream_size +
                # struct_fmt so the existing parse_record_payload /
                # _intents_to_v2_changes paths keep working without
                # extra wiring.
                from cdumm.semantic.pabgb_types import (
                    primitive_width, is_known_type,
                )
                prim_size = primitive_width(type_descriptor or "")
                if prim_size is not None:
                    stream = prim_size
                    ftype = f"direct_{type_descriptor}"
                else:
                    # Variable-length descriptor. Stream_size=0 means
                    # "ask the walker"; field_type stays whatever the
                    # upstream schema had (often `?` or
                    # `array_or_complex`) for trace.
                    stream = 0
                if not is_known_type(type_descriptor or ""):
                    logger.warning(
                        "Type override for %s.%s uses unknown descriptor %r; "
                        "ignoring", table_name, fname, type_descriptor)
                    type_descriptor = None

            if type_descriptor is None:
                # No override — use legacy upstream behavior: skip
                # fields the schema marks as stream=None or stream=0
                # (parser can't walk past them). With Path B, an
                # override fills most of these gaps for ItemInfo and
                # friends.
                if stream is None:
                    continue
                if stream == 0:
                    logger.debug("Schema field %s.%s has stream=0, skipping",
                                 table_name, fname)
                    continue

            # Determine struct format
            type_info = _TYPE_MAP.get(ftype)
            struct_fmt = type_info[0] if type_info else None

            fields.append(FieldSpec(
                name=fname,
                stream_size=stream if isinstance(stream, int) else 0,
                field_type=ftype,
                struct_fmt=struct_fmt,
                type_descriptor=type_descriptor,
            ))

        if fields:
            schemas[table_name.lower()] = TableSchema(
                table_name=table_name, fields=fields,
                no_null_skip=no_null_skip,
                no_entry_header=no_entry_header,
                verified_fields=verified_fields,
                memory_order=ordered is None)

    _loaded_schemas = schemas
    logger.info("Loaded %d PABGB table schemas (%d with type overrides)",
                len(schemas), len(overrides))
    return schemas


def _load_type_overrides(schemas_dir: Path) -> dict[str, dict[str, dict]]:
    """Load ``pabgb_type_overrides.json`` — type descriptors that fill
    the base schema's ``stream=?`` gaps using crimson-rs-derived
    types. Returns
    ``{table_name: {field_name: {"type": descriptor}}}``. Missing file
    or parse errors degrade silently to no overrides.
    """
    candidates = [
        schemas_dir / "pabgb_type_overrides.json",
        Path(__file__).parent.parent.parent / "schemas" / "pabgb_type_overrides.json",
        Path(__file__).parent.parent.parent.parent / "schemas" / "pabgb_type_overrides.json",
    ]
    if getattr(sys, "frozen", False):
        candidates.insert(0, Path(sys._MEIPASS) / "schemas" / "pabgb_type_overrides.json")

    for p in candidates:
        if not p.exists():
            continue
        try:
            # utf-8-sig transparently strips a leading BOM if present.
            # Notepad on Windows saves with BOM by default, so a user
            # editing the override file there would silently disable
            # all overrides without this. Iteration 9 systematic-
            # debugging finding 2026-04-27.
            with open(p, "r", encoding="utf-8-sig") as f:
                raw = json.load(f)
        except Exception as e:
            logger.warning("Failed to load type overrides at %s: %s", p, e)
            return {}
        # Strip the optional _meta block — table names never start with _.
        return {k: v for k, v in raw.items()
                if not k.startswith("_") and isinstance(v, dict)}
    return {}


def init_schemas() -> int:
    """Eagerly load schemas. Returns count of loaded tables."""
    schemas = _load_schemas()
    return len(schemas)


def supported_tables() -> list[str]:
    """List all tables with known schemas."""
    return sorted(_load_schemas().keys())


def has_schema(table_name: str) -> bool:
    """Check if a table has a known schema."""
    return table_name.lower() in _load_schemas()


def get_schema(table_name: str) -> TableSchema | None:
    """Get the schema for a table."""
    return _load_schemas().get(table_name.lower())


# ── PABGH index parsing ────────────────────────────────────────────────────

#: Count-prefix widths seen in the wild. A pabgh index is
#: ``[count][count x (key, u32 offset)]`` and the count is 1, 2 or 4
#: bytes depending on the table.
_PABGH_COUNT_WIDTHS = (1, 2, 4)

#: Largest plausible key width. Most tables use 2 or 4; one uses 8 and
#: one a 12-byte composite. The bound only exists to reject nonsense
#: tilings, so it is generous.
_PABGH_MAX_KEY = 32


def _pabgh_tilings(header_bytes: bytes) -> list[tuple[int, int, int]]:
    """Every ``(count_size, count, key_size)`` that tiles the header exactly.

    ``len(header) == count_size + count * (key_size + 4)`` has to hold
    with an integer key size, which on its own pins the layout for 130 of
    the 135 tables in a current install.
    """
    out = []
    for cs in _PABGH_COUNT_WIDTHS:
        if len(header_bytes) < cs:
            continue
        count = int.from_bytes(header_bytes[:cs], "little")
        if count <= 0:
            continue
        total_key_bytes = len(header_bytes) - cs - count * 4
        if total_key_bytes <= 0 or total_key_bytes % count:
            continue
        key_size = total_key_bytes // count
        if 1 <= key_size <= _PABGH_MAX_KEY:
            out.append((cs, count, key_size))
    return out


def _pabgh_offsets_well_formed(header_bytes: bytes, cs: int, count: int,
                               key_size: int) -> bool:
    """Do this tiling's offsets look like entry offsets?

    Entries tile the body in index order, so the offsets start at 0 and
    strictly increase. Verified to hold for all 130 tables whose tiling
    is unambiguous, which is what makes it usable as a tiebreak for the
    ones where it isn't.
    """
    pos = cs
    prev: int | None = None
    for _ in range(count):
        if pos + key_size + 4 > len(header_bytes):
            return False
        off = struct.unpack_from("<I", header_bytes, pos + key_size)[0]
        if prev is None:
            if off != 0:
                return False
        elif off <= prev:
            return False
        prev = off
        pos += key_size + 4
    return True


def parse_pabgh_index(header_bytes: bytes, table_name: str = "",
                      body: bytes | None = None
                      ) -> tuple[int, dict[int, int]]:
    """Parse PABGH index file.

    Returns (key_size, {key: offset_in_body}).

    The count prefix is 1, 2 or 4 bytes depending on the table, and it is
    DERIVED from the header rather than looked up by name: the name list
    was hand-maintained, so it was simply wrong for any table nobody had
    added, and a table whose index will not parse is invisible to every
    writer. Measured against a current install, deriving reproduces the
    old answer on 129 tables, fixes 2 the old code could not read at all,
    and disagrees on none.

    A game 2.06 header (``record_header.parse_key_ordinal_index``) is
    tried first, and comes back as a ``KeyOrdinalIndex``: the same
    ``{key: offset}``, carrying the names and sizes that header holds.
    0 of the 50 committed fixture headers (pre-2.04 and 2.04.08) read as
    one, so every older header still takes the path below. ``body`` is
    optional and only settles a 2.06 header that two framings read whole
    (three tiny tables on 2.06). Without it such a header is refused,
    as an ambiguous older one is.
    """
    name_lower = table_name.lower()
    if len(header_bytes) < 2:
        logger.warning("PABGH header too short: %d bytes", len(header_bytes))
        return 0, {}
    # An empty table is valid and silent, as before -- every count width
    # reads 0 for a 2-byte all-zero header.
    if not any(int.from_bytes(header_bytes[:cs], "little")
               for cs in _PABGH_COUNT_WIDTHS):
        return 0, {}

    if looks_key_ordinal(header_bytes):
        index = parse_key_ordinal_index(header_bytes, body)
        if index is None:
            logger.warning(
                "PABGH index for %s reads as a current-game header, but "
                "not under exactly one framing%s. Refusing rather than "
                "guessing one.", table_name,
                "" if body is None else " the body agrees with")
            return 0, {}
        return index.key_size, index

    cands = _pabgh_tilings(header_bytes)
    if len(cands) > 1:
        # Structural filter first, then the legacy name list. Ties only
        # arise on tables with one or two entries, where "offsets start
        # at 0 and increase" is trivially true either way.
        well = [c for c in cands
                if _pabgh_offsets_well_formed(header_bytes, *c)]
        if len(well) == 1:
            cands = well
        else:
            prefer = 4 if name_lower in UINT_COUNT_TABLES else 2
            cands = ([c for c in (well or cands) if c[0] == prefer]
                     or (well or cands))

    if not cands:
        logger.warning("PABGH key size calculation failed for %s: header=%d",
                       table_name, len(header_bytes))
        return 0, {}

    if len(cands) > 1:
        # Neither the structural invariant nor the name list could pick a
        # winner. Taking cands[0] here would silently choose the NARROWEST
        # count width and hand back a fabricated index -- a 19-byte header
        # of 03 00 00 00 + zeros returns (2, {0: 0}), which looks entirely
        # plausible to a caller. The old lookup-table code refused this
        # case, and refusing is right: an index nobody can pin down is not
        # something to guess at, because every writer downstream trusts
        # these offsets to place bytes.
        logger.warning(
            "PABGH index for %s is ambiguous: %d tilings survive both the "
            "well-formedness and name-preference filters (%s). Refusing "
            "rather than guessing a layout.",
            table_name, len(cands),
            ", ".join(f"count_size={c[0]},count={c[1]},key_size={c[2]}"
                      for c in cands))
        return 0, {}

    count_size, count, key_size = cands[0]

    offsets: dict[int, int] = {}
    pos = count_size
    for _ in range(count):
        if pos + key_size + 4 > len(header_bytes):
            break
        key = int.from_bytes(header_bytes[pos:pos + key_size], "little")
        offset = struct.unpack_from("<I", header_bytes, pos + key_size)[0]
        if key in offsets:
            logger.warning("Duplicate key %d in PABGH %s, overwriting", key, table_name)
        offsets[key] = offset
        pos += key_size + 4

    return key_size, offsets


# ── Record parsing ──────────────────────────────────────────────────────────

def _parse_entry_header(data: bytes, offset: int,
                        key_size: int = 4,
                        header_order: str | None = None
                        ) -> tuple[int, str, int]:
    """Parse entry header at ``offset``.

    ``header_order`` is the table's key/name order from
    ``record_header.table_header_order``. Game 2.04 writes the name
    before the id (``NAME_FIRST``); the byte that followed the name before
    follows the id there, and is skipped the same way. Without it, the
    header is read id first, as every pre-2.04 table is.

    The entry_id width matches the PABGH index ``key_size``: u16
    for storeinfo / inventory style tables, u32 for dropsetinfo /
    iteminfo style tables. Reading u32 unconditionally misreads
    the name_len, which then trips the safety check and bails to
    payload_start = offset + 8, putting every subsequent field
    read at the wrong offset and yielding garbage values.

    ``key_size`` 1 exists too, and used to fall into the u32 branch.
    That is not a hypothetical: mercenaryinfo has 1-byte keys, so
    reading the id as u32 swallowed three bytes of the name, and the
    table was written off as "memory-order misaligned" on the strength
    of it reading ASCII ``cenary`` where ``Mercenary_Main`` starts. At
    the right width it names 21 of 21 entries.

    The id width is now simply ``key_size``, with no special cases. An
    earlier revision of this function kept the wider keys (8, and a
    12-byte composite) on the u32 branch, on the reasoning that those
    tables carry no entry-name header, so there was "nothing to check an
    answer against". That reasoning was wrong twice over.

    There is an oracle: the PABGH index already gives the key for each
    offset, so the id read out of the body must equal it. Measured on a
    live install, reading at the full width gives ``eid == key`` for
    8344 of 8344 ``characterappearanceindexinfo`` entries and 988 of 988
    ``aieventtableinfo`` entries; reading them as u32 matches 0 of each.

    And the header is not absent, only empty -- every one of those 9,332
    entries carries ``name_len == 0`` followed by the usual NUL, i.e.
    the standard ``[id][u32 name_len][name][NUL]`` shape with no name.
    Truncating the id to 4 bytes left 4 bytes of it to be read as
    ``name_len``, which is why the header looked absent rather than
    empty.

    Widening is inert for every table that already worked: widths 1 and
    2 already used ``key_size``, and for width 4 ``key_size`` IS 4.

    Game 2.06 (``KEY_ORDINAL``) opens a record with the id and a u32, and
    keeps the name in the .pabgh, so the name returned is ``""`` and the
    same byte rule applies after the u32. The callers that show names
    take them from the ``KeyOrdinalIndex``.

    Returns ``(entry_id, entry_name, payload_start_offset)``.
    """
    if header_order in (NAME_FIRST, KEY_ORDINAL):
        got = read_header(data, offset, key_size, header_order)
        if got is None:
            return 0, "", offset
        eid, raw, id_end = got
        try:
            name = raw.decode("utf-8") if raw else ""
        except UnicodeDecodeError:
            name = ""
        payload_start = (id_end + 1 if id_end < len(data) and data[id_end] == 0
                         else id_end)
        return eid, name, payload_start

    eid_size = key_size if key_size > 0 else 4
    head_size = eid_size + 4  # entry_id + u32 name_len

    if offset + head_size > len(data):
        return 0, "", offset

    eid = int.from_bytes(data[offset:offset + eid_size], "little")
    nlen = struct.unpack_from("<I", data, offset + eid_size)[0]

    if nlen > 500 or offset + head_size + nlen > len(data):
        return eid, "", offset + head_size

    name_start = offset + head_size
    name_end = name_start + nlen

    if nlen > 0:
        try:
            name = data[name_start:name_end].decode("utf-8")
        except UnicodeDecodeError:
            name = ""
    else:
        name = ""

    # Skip null terminator after name
    payload_start = name_end + 1 if name_end < len(data) and data[name_end] == 0 else name_end
    return eid, name, payload_start


def _read_field(data: bytes, offset: int, spec: FieldSpec) -> tuple[Any, int]:
    """Read a single field from binary data.

    Returns (value, bytes_consumed).
    """
    if spec.field_type == "CString":
        # u32 length prefix + UTF-8 bytes
        if offset + 4 > len(data):
            return None, 0
        slen = struct.unpack_from("<I", data, offset)[0]
        if slen == 0:
            return "", 4
        if offset + 4 + slen > len(data):
            return None, 4
        try:
            value = data[offset + 4:offset + 4 + slen].decode("utf-8")
        except UnicodeDecodeError:
            value = data[offset + 4:offset + 4 + slen].hex()
        return value, 4 + slen

    if spec.struct_fmt:
        size = spec.stream_size
        if offset + size > len(data):
            return None, 0
        value = struct.unpack_from(f"<{spec.struct_fmt}", data, offset)[0]
        return value, size

    # Raw bytes (12B, 16B, etc.)
    size = spec.stream_size
    if offset + size > len(data):
        return None, 0
    return data[offset:offset + size].hex(), size


def parse_record_payload(payload: bytes, schema: TableSchema
                         ) -> dict[str, Any]:
    """Parse a record payload into a field dict using the schema.

    Returns {field_name: value} for all fields that could be parsed.
    """
    result: dict[str, Any] = {}
    offset = 0

    for spec in schema.fields:
        if offset >= len(payload):
            break
        value, consumed = _read_field(payload, offset, spec)
        if consumed == 0:
            break
        result[spec.name] = value
        offset += consumed

    return result


def _index_names(offsets: dict[int, int],
                 header_order: str | None) -> dict[int, str] | None:
    """The names a 2.06 index holds, ``{}`` for any other index, or None.

    None for a 2.06 index the body doesn't agree with: its offsets come
    from a header no older reading has, so reading its records the old
    way would frame every one of them wrong. Better no records than
    plausible ones. The callers here pass ``body=`` to parse_pabgh_index,
    which makes no index for such a body, so this is a backstop for a
    caller that leaves the body out.
    """
    if not isinstance(offsets, KeyOrdinalIndex):
        return {}
    if header_order != KEY_ORDINAL:
        return None
    return offsets.names()


def parse_records(table_name: str, body_bytes: bytes, header_bytes: bytes
                  ) -> dict[int, dict[str, Any]]:
    """Parse all records from a PABGB table into structured dicts.

    Args:
        table_name: table name (e.g., "inventory", "skill", "iteminfo")
        body_bytes: raw .pabgb file contents
        header_bytes: raw .pabgh file contents

    Returns:
        {record_key: {field_name: value}} for each record.
        Returns empty dict if schema not available.
    """
    schema = get_schema(table_name)
    if schema is None:
        return {}

    key_size, offsets = parse_pabgh_index(header_bytes, table_name,
                                          body=body_bytes)
    if not offsets:
        return {}
    header_order = table_header_order(body_bytes, offsets, key_size)
    names = _index_names(offsets, header_order)
    if names is None:
        return {}

    # Sort offsets to determine entry boundaries
    sorted_entries = sorted(offsets.items(), key=lambda x: x[1])

    records: dict[int, dict[str, Any]] = {}

    for idx, (key, entry_offset) in enumerate(sorted_entries):
        # Determine entry end
        if idx + 1 < len(sorted_entries):
            entry_end = sorted_entries[idx + 1][1]
        else:
            entry_end = len(body_bytes)

        if entry_offset >= len(body_bytes):
            continue

        entry_data = body_bytes[entry_offset:entry_end]

        # Parse entry header — entry_id width matches PABGH key_size.
        eid, name, payload_start = _parse_entry_header(
            entry_data, 0, key_size, header_order)
        payload = entry_data[payload_start:]

        # Parse payload using schema
        fields = parse_record_payload(payload, schema)

        # Include metadata
        fields["_key"] = key
        fields["_name"] = names.get(key, name)
        fields["_entry_id"] = eid

        records[key] = fields

    logger.debug("Parsed %d records from %s (%d fields per record)",
                 len(records), table_name,
                 len(schema.fields) if schema else 0)
    return records


# ── Display decode (read-only, for the Game Data grid) ───────────────────────
#
# parse_records() above is shared with the apply/diff pipeline (engine.py) and
# must not change. The functions below are a *display-only* decoder: they honor
# the override flags (no_entry_header / no_null_skip) and drive byte
# consumption through the format3 walker (pabgb_types.consume_bytes), so keyed
# tables with rich schema overrides — iteminfo, regioninfo, vehicleinfo,
# fieldinfo, stageinfo, characterinfo — render their real fields in the grid
# instead of stopping at the first variable-length field. When the walker can't
# safely step past a field, decoding stops there: earlier fields are kept and
# the rest are simply absent (never guessed).

_DISPLAY_PRIM_FMT = {
    "u8": "B", "i8": "b", "u16": "H", "i16": "h", "u32": "I", "i32": "i",
    "u64": "Q", "i64": "q", "f32": "f", "f64": "d",
}


def _display_payload_start(entry: bytes, schema: "TableSchema",
                           key_size: int,
                           header_order: str | None = None) -> int:
    """Byte offset of the first field, honoring the override flags."""
    if schema.no_entry_header:
        return 0
    if header_order in (NAME_FIRST, KEY_ORDINAL):
        id_end = header_end(entry, 0, key_size, header_order)
        if id_end is None:
            return 0
        if schema.no_null_skip:
            return id_end
        return (id_end + 1
                if id_end < len(entry) and entry[id_end] == 0 else id_end)
    eid_size = 2 if key_size == 2 else 4
    head = eid_size + 4
    if len(entry) < head:
        return 0
    nlen = struct.unpack_from("<I", entry, eid_size)[0]
    if nlen > 500 or head + nlen > len(entry):
        return head
    name_end = head + nlen
    if schema.no_null_skip:
        return name_end
    return (name_end + 1
            if name_end < len(entry) and entry[name_end] == 0 else name_end)


def _display_value(td: str, body: bytes, off: int, width: int) -> Any:
    """Human-readable value for a walked field. Strings decode inline;
    arrays show their element count; optionals show present/absent; anything
    without a scalar rendering falls back to compact hex."""
    td = (td or "").strip()
    fmt = _DISPLAY_PRIM_FMT.get(td)
    if fmt:
        try:
            return struct.unpack_from("<" + fmt, body, off)[0]
        except struct.error:
            return None
    if td == "CString":
        slen = struct.unpack_from("<I", body, off)[0]
        return body[off + 4:off + 4 + slen].decode("utf-8", "replace")
    if td == "LocalizableString":
        idx = struct.unpack_from("<Q", body, off + 1)[0]
        slen = struct.unpack_from("<I", body, off + 9)[0]
        if slen:
            return body[off + 13:off + 13 + slen].decode("utf-8", "replace")
        return f"loc#{idx}"          # text lives in the localization table
    if td.startswith("CArray<"):
        return f"[{struct.unpack_from('<I', body, off)[0]} items]"
    if td.startswith("COptional<"):
        return "—" if body[off] == 0 else "present"
    return body[off:off + width].hex()


def decode_record_display(entry_data: bytes, schema: "TableSchema",
                          key_size: int,
                          header_order: str | None = None) -> dict[str, Any]:
    """Walk one entry into {field: display_value}, walker-driven."""
    from cdumm.semantic import pabgb_types as _pt
    off = _display_payload_start(entry_data, schema, key_size, header_order)
    end = len(entry_data)
    out: dict[str, Any] = {}
    for spec in schema.fields:
        if spec.type_descriptor:
            w = _pt.consume_bytes(spec.type_descriptor, entry_data, off, end)
            if w is None:
                break
            out[spec.name] = _display_value(
                spec.type_descriptor, entry_data, off, w)
            off += w
        elif spec.struct_fmt:
            w = spec.stream_size
            if off + w > end:
                break
            out[spec.name] = struct.unpack_from(
                "<" + spec.struct_fmt, entry_data, off)[0]
            off += w
        elif spec.field_type == "CString":
            if off + 4 > end:
                break
            slen = struct.unpack_from("<I", entry_data, off)[0]
            if off + 4 + slen > end:
                break
            out[spec.name] = entry_data[
                off + 4:off + 4 + slen].decode("utf-8", "replace")
            off += 4 + slen
        else:
            w = spec.stream_size or 0
            if w == 0 or off + w > end:
                break
            out[spec.name] = entry_data[off:off + w].hex()
            off += w
    return out


def parse_records_display(table_name: str, body_bytes: bytes,
                          header_bytes: bytes) -> dict[int, dict[str, Any]]:
    """Display-only variant of parse_records for the Game Data grid.

    Same {key: {field: value}} shape, but flag- and walker-aware so richly
    overridden tables decode fully. Never used by the apply/diff pipeline.

    Uses ``schema_for_table`` rather than ``get_schema``: this is where a
    stale field order is actually visible to a user. CD 1.16 removed two
    ItemInfo fields, and a name-ordered walk that still expects them takes
    the next field's bytes as the missing one and desyncs everything after
    -- the grid then shows plausible-looking numbers in the wrong columns.
    Identical to ``get_schema`` for every table that declares no variant,
    and for any build the declared order already fits.
    """
    from cdumm.engine.schema_verify import schema_for_table

    schema = schema_for_table(table_name, body_bytes, header_bytes)
    if schema is None:
        return {}
    key_size, offsets = parse_pabgh_index(header_bytes, table_name,
                                          body=body_bytes)
    if not offsets:
        return {}
    header_order = table_header_order(body_bytes, offsets, key_size)
    names = _index_names(offsets, header_order)
    if names is None:
        return {}
    sorted_entries = sorted(offsets.items(), key=lambda x: x[1])
    records: dict[int, dict[str, Any]] = {}
    for idx, (key, entry_offset) in enumerate(sorted_entries):
        entry_end = (sorted_entries[idx + 1][1]
                     if idx + 1 < len(sorted_entries) else len(body_bytes))
        if entry_offset >= len(body_bytes):
            continue
        entry_data = body_bytes[entry_offset:entry_end]
        name = names.get(key, "")
        if not schema.no_entry_header and key not in names:
            _eid, name, _ps = _parse_entry_header(
                entry_data, 0, key_size, header_order)
        fields = decode_record_display(entry_data, schema, key_size,
                                       header_order)
        fields["_key"] = key
        fields["_name"] = name
        records[key] = fields
    return records


def identify_table_from_path(entry_path: str) -> str | None:
    """Extract table name from a PAMT entry path.

    e.g., 'gamedata/inventory.pabgb' → 'inventory'
         'gamedata/inventory.staticinfobody' → 'inventory'
         'gamedata/binary__/client/bin/iteminfo.pabgb' → 'iteminfo'
    """
    if not entry_path:
        return None

    # Get filename without extension
    parts = entry_path.rsplit("/", 1)
    filename = parts[-1] if len(parts) > 1 else parts[0]

    # Post-2026-09-04 installs store the same container as
    # <table>.staticinfobody; both names identify the same table
    # (cdumm.archive.table_ext).
    if not is_body_path(filename):
        return None

    table_name = strip_table_ext(filename)
    return table_name if has_schema(table_name) else None
