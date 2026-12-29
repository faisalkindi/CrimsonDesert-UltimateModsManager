"""Format 3 (field-names) JSON mod handler.

Format 3 is a high-level semantic mod format that uses entry
names + field names + intent operations instead of raw byte
offsets. Files declare a ``target`` (the .pabgb game data
file they modify) and a list of ``intents``::

    {
      "format": 3,
      "target": "dropsetinfo.pabgb",
      "intents": [
        {"entry": "DropSet_Faction_Graymane",
         "key": 175001,
         "field": "drops",
         "op": "set",
         "new": [...]}
      ]
    }

This module covers parsing + validation. Applying intents to
binary data is handled elsewhere (Phase 2+).

**Phase 1 limitations.** We only classify an intent as supported
when:

  * the ``target`` matches a known PABGB table schema (one of
    434 from ``schemas/pabgb_complete_schema.json``),
  * the ``field`` exactly matches a schema field name,
  * the field has a known fixed-width ``direct_*`` type with a
    non-zero stream size, and
  * the ``op`` is ``"set"``.

Variable-length array fields (e.g., ``_list``), the friendly-
name → schema-name translation layer the upstream tool uses
internally (``drops`` → ``_list``), and ops other than ``"set"`` (``add_entry``,
``remove``, ``append``, etc.) are deferred to later phases.
"""
from __future__ import annotations

import json
import logging
import re
import struct
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

from cdumm.archive.table_ext import (
    is_body_path, strip_body_ext, strip_table_ext,
)
from cdumm.engine.characterinfo_writer import (
    SUPPORTED_FIELDS as _CHARACTERINFO_FIELDS,
)
from cdumm.engine.field_schema import (
    DTYPE_TABLE,
    FieldSchemaEntry,
    load_field_schema,
    locate_field,
)
from cdumm.semantic.parser import (
    get_schema,
    has_schema,
    parse_pabgh_index,
    parse_records,
    vouches_for,
)
from cdumm.semantic.record_header import key_ordinal_refusal, looks_key_ordinal

logger = logging.getLogger(__name__)


def _refuses_206(header: bytes, table_name: str) -> bool:
    """True, with a warning, when ``header`` is a game 2.06 header.

    The clone, delete and apply writers below rebuild records key first.
    ``parse_pabgh_index`` reads a 2.06 header now, so this is what keeps
    its offsets out of them; before, they got no usable index on 2.06.
    """
    if not looks_key_ordinal(header):
        return False
    logger.warning("%s", key_ordinal_refusal(
        f"{_table_name_from_target(table_name)}.pabgb"))
    return True


_SUPPORTED_OPS = frozenset({"set"})
# Ops whose element DMM exports may carry under ``value`` instead of
# ``new``.
_VALUE_AS_NEW_OPS = frozenset({
    "array_append", "list_append", "list_extend", "list_union",
    "list_insert", "list_merge", "list_set", "append", "merge"})

# interactioninfo pivot range path (Fast Pickup mods). Element 0 only:
# the locator frames ONE pivot pair per record, so there is nothing for a
# higher index to resolve to. Accepting ``[1]`` here would either write
# it to element 0 or (once apply routes only the writer's own
# SUPPORTED_FIELDS) drop it silently; rejecting it at validation instead
# surfaces it as an unsupported field before Apply runs (GitHub #317
# review). The writer still refuses records it cannot frame.
_INTERACTION_PIVOT_RE = re.compile(
    r"^interaction_pivot_list\[0\]\.raw_[ab]$")

_raw_schema_cache: dict[str, dict] | None = None


def _raw_field_metadata(table_name: str, field_name: str) -> dict | None:
    """Look up a field in the RAW schema JSON, before parser.py
    drops variable-length fields.

    Needed so we can distinguish "field doesn't exist" from "field
    exists but has stream=None / type=None" — the user-facing
    message is different for each.
    """
    global _raw_schema_cache
    if _raw_schema_cache is None:
        import sys
        candidates = [
            Path(__file__).parent.parent.parent / "schemas"
            / "pabgb_complete_schema.json",
            Path(__file__).parent.parent.parent.parent / "schemas"
            / "pabgb_complete_schema.json",
        ]
        if getattr(sys, "frozen", False):
            candidates.insert(
                0,
                Path(sys._MEIPASS) / "schemas"
                / "pabgb_complete_schema.json",
            )
        for path in candidates:
            if path.exists():
                try:
                    with open(path, "r", encoding="utf-8-sig") as f:
                        raw = json.load(f)
                    # Index by lowercase table name for matching
                    # parser.py's lowercase convention.
                    _raw_schema_cache = {
                        k.lower(): v for k, v in raw.items()
                    }
                    break
                except (OSError, ValueError):
                    pass
        if _raw_schema_cache is None:
            _raw_schema_cache = {}

    fields_raw = _raw_schema_cache.get(table_name.lower())
    if not fields_raw:
        return None
    for fr in fields_raw:
        if fr.get("f") == field_name:
            return fr
    return None


@dataclass(frozen=True)
class Format3Intent:
    """A single semantic intent from a Format 3 mod.

    ``old`` is optional and only set for raw-record replacements
    (``_buff_data_raw`` style intents): when both ``old`` and ``new``
    are hex strings, the apply path searches the entry's payload
    for ``old`` bytes and replaces them with ``new``. For regular
    primitive / list intents ``old`` stays None and ``new`` is the
    typed value to set.

    ``match`` is an optional selector: when set to a ``{field: value}``
    mapping, the intent targets *every* record in the table whose
    fields all equal the given values (AND across conditions) instead
    of a single ``entry``/``key``. The apply path decodes the table and
    expands one such intent into N concrete per-record ``set`` intents
    before writing, so no new byte-writing path is introduced. When
    ``match`` is set, ``entry`` is empty and ``key`` is 0 (both unused).
    """
    entry: str
    key: int
    field: str
    op: str
    new: Any
    old: str | None = None
    match: dict | None = None
    clone: dict | None = None
    # DMM Mod Builder's op:"scale" carries a numeric ``factor`` instead of a
    # ``new`` value. Parsed leniently so a scale intent doesn't fail the whole
    # mod; validate_intents decides whether the op is actually supported.
    factor: Any = None
    # DMM's list ops (Field JSON V3 author guide): ``where`` picks list
    # elements by member values (list_remove, list_set), ``merge_key``
    # names the member list_merge matches on, ``index`` picks one element
    # (list_set, list_remove, list_insert). Kept as given; only the game
    # 2.06+ engine (format3_207) reads them.
    where: dict | None = None
    merge_key: str | None = None
    index: int | None = None
    # DMM's scale/add bound: a change past it isn't written (format3_207)
    guard_max: Any = None


@dataclass
class Format3Validation:
    """Result of validating a list of intents against a target's schema.

    ``supported`` intents can be applied by the current Phase.
    ``skipped`` carries the intent + a human-readable reason for
    each one we cannot apply, so the UI can surface every skip
    rather than silently dropping it.
    """
    supported: list[Format3Intent] = field(default_factory=list)
    skipped: list[tuple[Format3Intent, str]] = field(default_factory=list)
    #: a value has to be a key of another table, which wasn't looked up
    names_keys: bool = False

    def summary(self) -> str:
        """Human-readable summary listing skip count + distinct reasons.

        Used by the importer to surface a single InfoBar message
        with the actionable details.
        """
        lines: list[str] = []
        if self.supported:
            lines.append(
                f"{len(self.supported)} intent(s) ready to apply"
            )
        if self.skipped:
            # Group identical reasons so the message stays short
            # on a 695-intent mod.
            from collections import Counter
            reasons = Counter(reason for _, reason in self.skipped)
            lines.append(f"{len(self.skipped)} intent(s) skipped:")
            for reason, count in reasons.most_common():
                lines.append(f"  - {count}x {reason}")
        return "\n".join(lines) if lines else "No intents to process"


# ── Parsing ─────────────────────────────────────────────────────────


def _parse_record_patches(raw: dict, i: int, label: str, op: str,
                          new_name: str | None
                          ) -> tuple[list[dict], str | None]:
    """A clone's ``patches``, each ``{"field": .., "new": ..}`` (DMM's
    exports spell the key ``path``). A patch of ``string_key`` (DMM's
    name for the record's own name, as in its ``match`` selectors) sets
    the copy's name: it is ``new_name`` and is taken out of the patches.
    Returns the patches and the copy's name."""
    raw_patches = raw.get("patches", [])
    if not isinstance(raw_patches, list):
        raise ValueError(
            f"{label} intent #{i} {op} 'patches' must be a list"
        )
    patches: list[dict] = []
    for j, p in enumerate(raw_patches):
        fld = None
        if isinstance(p, dict):
            fld = p.get("field", p.get("path"))
        if not isinstance(p, dict) or fld is None or "new" not in p:
            raise ValueError(
                f"{label} intent #{i} {op} patch #{j} must be an "
                f"object with 'field' (or 'path') and 'new'"
            )
        if str(fld) == "string_key" and isinstance(p["new"], str) \
                and new_name in (None, p["new"]):
            new_name = p["new"]
            continue
        # (a string_key that isn't a string, or that names the copy
        # other than new_name, stays a patch: that one patch is refused
        # when the table is built, and the rest of the mod still imports)
        patches.append({"field": str(fld), "new": p["new"]})
    return patches, new_name


def _parse_clone_intent(raw: dict, i: int, label: str) -> Format3Intent:
    """Parse a ``clone_record`` intent.

    Shape: ``{"op":"clone_record","source_key":N,"new_key":M,
    "new_name":"...","patches":[{"field":..,"new":..}, ...]}``. Copies the
    record at ``source_key`` to a brand-new record keyed ``new_key`` (with
    an optional new name), then applies ``patches`` (field sets) to the
    copy. Raises ValueError with a located message on malformed input.
    """
    src = raw.get("source_key")
    new_key = raw.get("new_key")
    for name, val in (("source_key", src), ("new_key", new_key)):
        if isinstance(val, bool) or not isinstance(val, int):
            raise ValueError(
                f"{label} intent #{i} clone_record needs an integer "
                f"'{name}' (a record id); got {val!r}"
            )
    new_name = raw.get("new_name")
    if new_name is not None and not isinstance(new_name, str):
        raise ValueError(
            f"{label} intent #{i} clone_record 'new_name' must be a string"
        )
    patches, new_name = _parse_record_patches(
        raw, i, label, "clone_record", new_name)
    clone: dict = {
        "source_key": src, "new_key": new_key, "patches": patches,
    }
    if new_name is not None:
        clone["new_name"] = new_name
    return Format3Intent(
        entry="", key=0, field="", op="clone_record",
        new=None, old=None, match=None, clone=clone,
    )


def _parse_delete_intent(raw: dict, i: int, label: str) -> Format3Intent:
    """Parse a ``delete_record`` intent: ``{"op":"delete_record",
    "key":N}`` (optional ``entry`` for a friendlier log label)."""
    key = raw.get("key")
    if isinstance(key, bool) or not isinstance(key, int):
        raise ValueError(
            f"{label} intent #{i} delete_record needs an integer 'key' "
            f"(the record to remove); got {key!r}"
        )
    return Format3Intent(
        entry=str(raw.get("entry", "")), key=key, field="",
        op="delete_record", new=None,
    )


def _parse_new_record_intent(raw: dict, i: int, label: str,
                             target: str = "") -> Format3Intent:
    """Parse a ``new_record`` intent.

    A new record has to be built from a known-good layout, so CDUMM's safe
    form bases it on an existing record: supply ``source_key`` (or
    ``template_key``) to copy, plus ``new_key``, an optional ``new_name``,
    and ``patches``. That routes through the same append-only, self-checked
    clone engine. DMM's exports give the whole record instead, as
    ``template`` (an object of every field's value): it is kept in
    ``clone["template"]``, and the engine (``format3_207``) builds the
    record for the tables it knows how to, and refuses the rest with the
    reason. With neither, the intent still parses but is skipped in
    validation with an actionable message.
    """
    src = raw.get("source_key", raw.get("template_key"))
    new_key = raw.get("new_key")
    if new_key is None and src is None and "entry" in raw and "new" in raw \
            and target.lower().endswith(".paloc"):
        # DMM's string-table add: {"op": "new_record", "entry": <string
        # key>, "field": "value", "new": <text>} on a .paloc target. It
        # parses (so the rest of the mod imports) and is refused when the
        # target is applied, with the reason.
        return Format3Intent(
            entry=str(raw["entry"]), key=raw.get("key", 0),
            field=str(raw.get("field", "")), op="new_record",
            new=raw["new"], old=None, match=None, clone=None,
        )
    if isinstance(new_key, bool) or not isinstance(new_key, int):
        raise ValueError(
            f"{label} intent #{i} new_record needs an integer 'new_key'"
        )
    new_name = raw.get("new_name")
    if new_name is not None and not isinstance(new_name, str):
        raise ValueError(
            f"{label} intent #{i} new_record 'new_name' must be a string"
        )
    patches, new_name = _parse_record_patches(
        raw, i, label, "new_record", new_name)
    clone: dict | None = None
    if isinstance(src, int) and not isinstance(src, bool):
        clone = {"source_key": src, "new_key": new_key, "patches": patches}
        if new_name is not None:
            clone["new_name"] = new_name
    elif src is None and isinstance(raw.get("template"), dict):
        clone = {"new_key": new_key, "template": raw["template"],
                 "patches": patches}
        if new_name is not None:
            clone["new_name"] = new_name
    return Format3Intent(
        entry="", key=new_key, field="", op="new_record",
        new=None, old=None, match=None, clone=clone,
    )


def _parse_intents_block(
    raw_intents, label: str = "intents", target: str = "",
) -> list[Format3Intent]:
    """Validate a raw intents list and produce Format3Intent objects.

    Shared between the legacy single-target ``intents`` block and
    each per-target block under the newer ``targets: [...]`` shape.
    The error messages name the offending block via ``label`` so the
    user can locate the problem in a multi-target file.
    """
    if not isinstance(raw_intents, list):
        raise ValueError(
            f"Format 3 {label} is missing an intents list"
        )

    intents: list[Format3Intent] = []
    for i, raw in enumerate(raw_intents):
        if not isinstance(raw, dict):
            raise ValueError(
                f"{label} intent #{i} is not a JSON object"
            )
        # clone_record is a record-creation op with its own shape
        # (source_key / new_key / new_name / patches) and doesn't use the
        # entry/field/new triple, so parse it here and move on.
        if raw.get("op") == "clone_record":
            intents.append(_parse_clone_intent(raw, i, label))
            continue
        if raw.get("op") == "delete_record":
            intents.append(_parse_delete_intent(raw, i, label))
            continue
        if raw.get("op") == "new_record":
            intents.append(_parse_new_record_intent(raw, i, label, target))
            continue
        # The newer skill .field.json variant drops 'op' since 'set'
        # is implicit. We default to 'set' when absent. GitHub #66.
        # GitHub #125 AgentRatchet: DMM v3.1 mods (e.g. Refinement Cost
        # Reforged targeting multichangeinfo.pabgb) ship intents that
        # only carry 'entry' and omit 'key'. The v3.1 spec lists key as
        # required but also explicitly says "Try string_key (entry name)
        # first, then numeric key", which means in practice the entry
        # field is the primary record locator and key is a fallback the
        # mod author may not have populated. Accept missing key when an
        # entry name is present, default it to 0 (apply path looks up by
        # entry name and only falls back to key if the name miss).
        # A ``match`` selector replaces the single-record ``entry``/``key``
        # locator: it targets every record whose fields all equal the
        # given values (AND). When present, ``entry`` is not required ,
        # the apply path resolves records by decoding the table. ``field``
        # and ``new`` are always required.
        raw_match = raw.get("match")
        if raw_match is not None and not isinstance(raw_match, dict):
            raise ValueError(
                f"{label} intent #{i} has an invalid 'match' selector; "
                f"'match' must be an object of field:value conditions "
                f"(an empty object {{}} matches every record in the table)"
            )
        # An empty ``match: {}`` is DMM Mod Builder's "apply to every record"
        # selector (e.g. infinite durability on all items). It is valid --
        # the apply path's _match_record_keys treats a no-condition match as
        # "all records" (all([]) is True) -- so accept it here rather than
        # rejecting the whole mod.
        #
        # GitHub #125 made entry-without-key valid (real v3.1 exports treat
        # entry as the primary locator and leave key unpopulated). donr484's
        # "Cheap Gold Bars" (targeting iteminfo.pabgb by numeric key alone,
        # no entry) is the mirror case the fix never covered: key-without-
        # entry is just as valid a locator -- Format3Intent already defaults
        # a missing entry to "" (line ~429) and every apply path (storeinfo,
        # iteminfo, ...) resolves by key first and only falls back to entry
        # name when the key misses. So entry is required only when NEITHER
        # a match selector NOR a key locates the record.
        required_keys = (
            ("field",) if raw_match is not None or "key" in raw
            else ("entry", "field")
        )
        for required in required_keys:
            if required not in raw:
                raise ValueError(
                    f"{label} intent #{i} is missing required key "
                    f"'{required}'"
                )
        # ``op: scale`` (DMM Mod Builder) carries a ``factor`` instead of a
        # ``new``. Require that instead so the intent parses and reaches
        # validate_intents, which skips it per-intent if scale isn't supported
        # for the target -- rather than the missing-``new`` check taking the
        # whole mod down (the parser's lenient-on-op contract, #66).
        _op = str(raw.get("op", "set"))
        # DMM's ``array_append`` exports carry the element under
        # ``value`` rather than ``new`` (AerowynX's Expanded Vendor
        # Inventory Rebuilt V3, #191: 3,201 store appends and 400 dye
        # appends, every one shaped that way). Accept it as ``new``, and
        # the same for every other op that adds elements.
        if _op in _VALUE_AS_NEW_OPS and "new" not in raw and "value" in raw:
            raw = dict(raw)
            raw["new"] = raw["value"]
        raw_where = raw.get("where")
        if raw_where is not None and not isinstance(raw_where, dict):
            raise ValueError(
                f"{label} intent #{i} has an invalid 'where'; it must be "
                f"an object of member:value conditions")
        raw_index = raw.get("index")
        if raw_index is None and isinstance(raw_where, dict) \
                and set(raw_where) == {"index"}:
            raw_index = raw_where["index"]
        if raw_index is not None and (isinstance(raw_index, bool)
                                      or not isinstance(raw_index, int)):
            raise ValueError(
                f"{label} intent #{i} has a non-integer 'index' "
                f"{raw_index!r}")
        raw_merge_key = raw.get("merge_key")
        if raw_merge_key is not None and not isinstance(raw_merge_key, str):
            raise ValueError(
                f"{label} intent #{i} has a non-string 'merge_key'")
        if _op == "scale":
            if "factor" not in raw:
                raise ValueError(
                    f"{label} intent #{i} with op 'scale' is missing "
                    f"'factor' (the multiplier)")
        elif _op in ("list_remove", "remove"):
            # A remove names what goes by 'where' or 'index'; it has no
            # value (a missing 'new' used to reject the whole mod file).
            pass
        elif "new" not in raw:
            raise ValueError(
                f"{label} intent #{i} is missing 'new' "
                f"(the value to set)"
            )
        # ``key`` is the numeric record id. Spec calls it required but
        # in real-world v3.1 exports the entry name takes precedence
        # so a missing key still lets the apply path resolve the
        # record. Default to 0 (sentinel: "no numeric fallback").
        # Booleans pass isinstance(int), so reject explicitly when
        # the field IS present.
        if "key" in raw:
            raw_key = raw["key"]
            if isinstance(raw_key, bool) or not isinstance(raw_key, int):
                raise ValueError(
                    f"{label} intent #{i} has non-integer key "
                    f"{raw_key!r}, key must be an integer record id"
                )
        else:
            raw_key = 0
        # ``old`` is optional and only consulted on raw-record
        # replacement intents (e.g. _buff_data_raw on skill.pabgb):
        # the apply path treats a hex-string ``old`` alongside ``new``
        # as a literal byte search-and-replace within the entry's
        # payload. Any table CDUMM has a PABGB schema for ignores
        # ``old`` entirely. A non-hex-string value already fails
        # gracefully per-intent downstream (format3_apply's
        # bytes.fromhex raises, is caught, warns, and skips just that
        # intent) -- raising here instead took the whole mod down for
        # one bad intent (#467: Quest Givers On Map ships an int).
        raw_old = raw.get("old")
        # Parser stays lenient on op (#66 deadriver35 contract): accept
        # any string, default missing op to 'set'. The actual rejection
        # of unsupported ops happens in validate_intents downstream, so
        # one unsupported intent shows up in the per-mod skipped summary
        # instead of taking the whole import down.
        intents.append(Format3Intent(
            entry=str(raw.get("entry", "")),
            key=raw_key,
            field=str(raw["field"]),
            op=_op,
            new=raw.get("new"),
            old=raw_old,
            match=raw_match,
            factor=raw.get("factor"),
            where=raw_where,
            merge_key=raw_merge_key,
            index=raw_index,
            guard_max=raw.get("guard_max"),
        ))
    return intents


# GitHub #135 (Better Unique Gears, Luxxbell): NattKh's exporter
# models a few iteminfo fields as a three-element a/b/c group, e.g.
# it writes cooltime.a / cooltime.b / cooltime.c. CDUMM's iteminfo
# native parser flattens those same three on-disk i64 slots into
# three separate top-level fields. Verified 2026-05-20 against a
# vanilla 1.07.00 iteminfo.pabgb dump: cooltime, unk_post_cooltime_a
# and unk_post_cooltime_b always hold an identical value per record
# (e.g. WeatherWeaver_Necklace = 1800000 in all three), confirming
# they are one logical a/b/c triplet, not the "8-byte zero padding"
# the parser comment originally guessed. Same holds for
# max_charged_useable_count and its two unk_post_max_charged slots.
# Mapping the dotted a/b/c names onto CDUMM's flat field names lets
# the existing flat-field writer handle them with no special-casing.
_ITEMINFO_FIELD_ALIASES: dict[str, str] = {
    "cooltime.a": "cooltime",
    "cooltime.b": "unk_post_cooltime_a",
    "cooltime.c": "unk_post_cooltime_b",
    "max_charged_useable_count.a": "max_charged_useable_count",
    "max_charged_useable_count.b": "unk_post_max_charged_a",
    "max_charged_useable_count.c": "unk_post_max_charged_b",
    # GitHub #171 (pinapana): DMM's exports name socket-equipment
    # fields with the binary-side underscored camelCase
    # (_addSocketMaterialItemList / _socketValidCount / _useSocket).
    # CDUMM's iteminfo parser already knows them under their
    # snake_case path inside the drop_default_data struct
    # (drop_default_data.add_socket_material_item_list etc.) and the
    # iteminfo writer's nested-path resolver handles the dotted form
    # at apply time. Aliasing at parse time makes both the validator
    # and the writer see the canonical dotted form with no per-call
    # special-casing.
    "_addSocketMaterialItemList":
        "drop_default_data.add_socket_material_item_list",
    "_socketValidCount": "drop_default_data.socket_valid_count",
    "_useSocket": "drop_default_data.use_socket",
}


def _apply_field_aliases(
    target: str, intents: list[Format3Intent]
) -> None:
    """Rewrite known dotted alias field names to CDUMM's flat field
    names, mutating the ``intents`` list in place. Currently only the
    iteminfo cooltime / max_charged_useable_count a/b/c triplets
    (GitHub #135). Applied at parse time so the validator and the
    writer both see the canonical flat name and need no per-call
    special-casing.

    Format3Intent is a frozen dataclass, so each aliased entry is
    replaced with a fresh dataclasses.replace() copy rather than
    mutated in place.
    """
    if not is_body_path(target) or strip_table_ext(target) != "iteminfo":
        return
    import dataclasses
    for i, intent in enumerate(intents):
        canonical = _ITEMINFO_FIELD_ALIASES.get(intent.field)
        if canonical is not None:
            intents[i] = dataclasses.replace(intent, field=canonical)


class NotFormat3Error(ValueError):
    """The file is no Format 3 document, or no JSON at all."""


def parse_format3_mod_targets(
    path: Path,
) -> list[tuple[str, list[Format3Intent]]]:
    """Read a Format 3 file and return one (target, intents) pair per
    target the mod ships.

    Accepts BOTH dialects of the Field-JSON v3 spec:

    * **Singular** (original spec, FIELD_JSON_V3_SPEC.md
      2026-04-24)::

          {"format": 3, "target": "iteminfo.pabgb",
           "intents": [...]}

    * **Plural** (newer multi-target export, e.g. Double Resource
      Buff)::

          {"format": 3,
           "targets": [
             {"file": "buffinfo.pabgb", "intents": [...]},
             {"file": "iteminfo.pabgb", "intents": [...]}
           ]}

    The plural shape is normalized to a list of pairs so apply-time
    code can iterate uniformly. The singular shape returns a 1-pair
    list.

    Raises ``ValueError`` with a user-facing message on any
    structural problem , the importer surfaces those messages
    directly.
    """
    try:
        # utf-8-sig transparently strips a UTF-8 BOM. Mod files
        # authored on Windows in Notepad save with BOM by default.
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError) as e:
        raise NotFormat3Error(f"Cannot read Format 3 file: {e}") from e

    if not isinstance(data, dict) or data.get("format") != 3:
        raise NotFormat3Error(
            "Not a Format 3 file: missing or wrong "
            "\"format\": 3 marker"
        )

    # format_minor: 1 marks the v3.1 DMM-compatible dialect (targets[]
    # array, multi-table writes). v3.0 documents either omit this key or
    # set it to 0. Log when we see a v3.1 marker so bundles make it
    # obvious which dialect a mod is using. CDUMM accepts both dialects
    # uniformly so the log is purely informational. See
    # CrimsonGameMods/FIELD_JSON_V3_1_SPEC.md.
    format_minor = data.get("format_minor", 0)
    if isinstance(format_minor, int) and format_minor >= 1:
        logger.info(
            "Format 3.%d document accepted from %s",
            format_minor, path.name)

    has_singular = "target" in data
    has_plural = "targets" in data
    if has_singular and has_plural:
        raise ValueError(
            "Format 3 file has BOTH 'target' (singular) and "
            "'targets' (plural) keys, only one shape is allowed"
        )
    if not has_singular and not has_plural:
        raise ValueError(
            "Format 3 file is missing a \"target\" string or a "
            "\"targets\" list "
            "(should name the .pabgb file(s) the mod modifies)"
        )

    if has_singular:
        target = data.get("target")
        if not isinstance(target, str) or not target:
            raise ValueError(
                "Format 3 \"target\" must be a non-empty string "
                "naming the .pabgb file the mod modifies"
            )
        intents = _parse_intents_block(data.get("intents"), label="intents",
                                       target=target)
        _apply_field_aliases(target, intents)
        return [(target, intents)]

    raw_targets = data.get("targets")
    if not isinstance(raw_targets, list):
        raise ValueError(
            "Format 3 \"targets\" must be a list of "
            "{file, intents} entries"
        )
    if not raw_targets:
        raise ValueError(
            "Format 3 \"targets\" list is empty , a mod must "
            "declare at least one target"
        )

    pairs: list[tuple[str, list[Format3Intent]]] = []
    for ti, raw_t in enumerate(raw_targets):
        if not isinstance(raw_t, dict):
            raise ValueError(
                f"targets[{ti}] is not a JSON object"
            )
        file_value = raw_t.get("file")
        if not isinstance(file_value, str) or not file_value:
            raise ValueError(
                f"targets[{ti}] is missing a \"file\" string"
            )
        intents = _parse_intents_block(
            raw_t.get("intents"),
            label=f"targets[{ti}] ({file_value}) intents",
            target=file_value,
        )
        _apply_field_aliases(file_value, intents)
        pairs.append((file_value, intents))
    return _without_dlc_mirrors(pairs)


NO_TABLE = (
    "this Format 3 file doesn't say which data table it changes, and its "
    "fields don't show it. Its author has to add \"target\" with the "
    "table's name")

#: The tables whose records have no names (localstringinfo: most of them).
_NAMELESS = frozenset({"characterappearanceindexinfo", "localstringinfo",
                       "stringinfo"})


def _told_by_name(raw: Any) -> bool:
    """Whether a raw intent sets a field of one record and gives the
    record's name. Any other can find a record in a wrong table: the same
    keys are in many tables, and a ``match`` takes every record."""
    if not isinstance(raw, dict) or raw.get("match") is not None \
            or raw.get("op") in ("clone_record", "delete_record",
                                 "new_record"):
        return False
    entry, name = raw.get("entry"), raw.get("field")
    # an entry that is the key itself is no name (``_entry_is_no_name``)
    return (isinstance(name, str) and bool(name)
            and entry is not None and str(entry).strip() != ""
            and str(entry) != str(raw.get("key")))


def table_of_fields(raw_intents: list) -> str:
    """The table a file that names none changes, when only one table of
    the game has all of the file's fields. Every change has to give its
    record's name (``entry``): Apply checks it, so in a wrong table no
    record is found and nothing is written."""
    from cdumm.engine.format3_206 import load_policies
    from cdumm.engine.table_names_207 import tables_with
    found = tables_with(i["field"] for i in raw_intents) \
        if raw_intents and all(map(_told_by_name, raw_intents)) else []
    if len(found) == 1:
        stem = found[0]
        # an entry that is the table's own name is no name for Apply, and
        # the key alone tells the record (``record_key``)
        own = {stem, *(p.tables[stem].cls.lower() for p in load_policies()
                       if stem in p.tables)}
        if stem not in _NAMELESS and not any(
                str(i["entry"]).lower() in own for i in raw_intents):
            return f"{stem}.pabgb"
        found = []
    if found:
        raise ValueError(
            f"this Format 3 file doesn't say which data table it changes, "
            f"and {len(found)} tables have its fields. Its author has to add "
            f"\"target\" with the table's name")
    raise ValueError(NO_TABLE)


def names_no_table(data: Any) -> bool:
    """Whether a Format 3 document leaves out the table it changes."""
    return isinstance(data, dict) and data.get("format") == 3 \
        and not {"target", "targets", "file"} & data.keys() \
        and isinstance(data.get("intents"), list)


def _without_dlc_mirrors(
    pairs: list[tuple[str, list[Format3Intent]]],
) -> list[tuple[str, list[Format3Intent]]]:
    """``pairs`` without the changes a mod gives a second time for the
    DLC's copy of a table (``itemgroupinfo.dlc_01.pabgb``). CDUMM makes
    every change of the table in both copies by itself, so a change the
    mod also gives for the table is covered; one it gives for the DLC's
    copy alone stays, and is refused (``format3_206.dlc_copy_refusal``)."""
    from cdumm.engine.format3_206 import dlc_copy_target
    if not any(dlc_copy_target(t) for t, _i in pairs):
        return pairs
    own: dict[str, list[Format3Intent]] = {}
    for t, intents in pairs:
        if not dlc_copy_target(t):
            own.setdefault(_table_name_from_target(t), []).extend(intents)
    out = []
    for t, intents in pairs:
        base = dlc_copy_target(t)
        if base:
            left = list(own.get(_table_name_from_target(base), ()))
            n = len(intents)
            keep = []
            for i in intents:
                if i in left:
                    left.remove(i)
                else:
                    keep.append(i)
            intents = keep
            logger.info("%s: %d of %d changes are also given for %s, which "
                        "covers the DLC's copy", t, n - len(keep), n, base)
            if n and not keep:
                continue
        out.append((t, intents))
    return out


def parse_format3_mod(path: Path) -> tuple[str, list[Format3Intent]]:
    """Legacy single-target entry point. Returns ``(target, intents)``.

    Multi-target files (``targets: [{file, intents}, ...]``) raise
    ``ValueError`` so callers that haven't migrated don't silently
    drop intents past the first target. Migrate the call site to
    :func:`parse_format3_mod_targets` and iterate.
    """
    pairs = parse_format3_mod_targets(path)
    if len(pairs) > 1:
        raise ValueError(
            f"Multi-target Format 3 file with {len(pairs)} targets "
            f"hit a single-target caller. Use "
            f"parse_format3_mod_targets(path) and iterate the "
            f"returned (target, intents) pairs."
        )
    return pairs[0]


# ── Validation ──────────────────────────────────────────────────────


def _table_name_from_target(target: str) -> str:
    """Strip the table body extension and lowercase.

    ``parser.has_schema`` looks up by the lowercase filename stem —
    same convention CDUMM uses everywhere else. Both the mod-declared
    ``.pabgb`` name and the post-2026-09-04 ``.staticinfobody`` the
    game now ships strip to the same key (cdumm.archive.table_ext).

    Deliberately keeps any leading directory: a path-qualified target
    comes back as ``gamedata/iteminfo``. Two callers in
    ``format3_apply`` are built around that and re-derive the bare
    name themselves (see the comments at the ``array_append`` and
    ``match`` routers), so stripping the path here would silently
    change which intents those routers expand.
    """
    return strip_body_ext(target)


_SUPPORTED_OPS = frozenset({"set"})
_V32_RESERVED_OPS = frozenset({
    "list_set", "list_append", "list_remove", "list_merge",
    # Older mods sometimes used the unprefixed verbs; map them to the
    # same v3.2-reserved bucket so the skip reason is consistent.
    "append", "remove", "merge",
})


# statusinfo stat_level_data[N] path (DIRECT SPEED .cdmod stat mods). The
# statusinfo_writer bounds N to 0..15 and refuses non-rate records; this
# only needs to recognise the shape so the intent reaches that writer.
_STATUSINFO_SLD_RE = re.compile(r"^stat_level_data\[\d+\]$")

# statusgroupinfo status_info_list[N] path. The statusgroupinfo_writer
# refuses records that don't tile under the known grammar and indexes that
# more than one list could satisfy; this only recognises the shape.
_STATUSGROUP_SIL_RE = re.compile(r"^status_info_list\[\d+\]$")


def _partition_unsupported_op(
    intent: Format3Intent,
) -> str | None:
    """If the intent uses an op CDUMM cannot apply, return the
    skipped-reason string. Otherwise return None.

    Currently only "set" applies. v3.2-reserved list mutation ops get
    a specific message naming the spec; everything else gets a generic
    "unknown op" reason. RichmondS1337 GitHub #125, in service of
    DMM Field JSON v3.1 compatibility.
    """
    if intent.op in _SUPPORTED_OPS:
        return None
    if intent.op in _V32_RESERVED_OPS:
        return (
            f"intent uses op {intent.op!r} which is reserved for "
            f"Field JSON v3.2 (list mutation). CDUMM only supports "
            f"'set' today. Ask the mod author for a 'set'-shaped "
            f"variant, or wait for the v3.2 ops to land."
        )
    return (
        f"intent uses unknown op {intent.op!r}; CDUMM only "
        f"supports 'set'. If this is a real op from a newer spec, "
        f"file an issue with the mod's JSON attached."
    )


def _resolve_schema_field_name(
    name: str, field_specs: dict
) -> str | None:
    """Resolve a mod-authored field name to its canonical schema field
    name, trying the same four shapes the writer uses (exact /
    +underscore / snake→camel / snake→camel +underscore). Returns None
    if no shape is present in ``field_specs``."""
    cand = [name, f"_{name}"]
    if "_" in name:
        camel = _snake_to_camel(name)
        if camel != name:
            cand += [camel, f"_{camel}"]
    for n in cand:
        if n in field_specs:
            return n
    return None


# Metadata keys ``parse_records`` always attaches, decoded from the
# entry header (not the payload) so they're trustworthy to match on
# regardless of a table's ``verified_fields`` coverage.
_MATCH_META_FIELDS = frozenset({"_name", "_key", "_entry_id"})


def _classify_match_selector(
    intent: Format3Intent, schema, field_specs: dict
) -> str | None:
    """Validate a ``match`` intent's selector fields. Returns None when
    every match-field is safe to compare against — a hand-verified field
    (present in the table's ``verified_fields``) or the always-safe
    ``_name``/``_key``/``_entry_id`` metadata — otherwise a skip reason.

    Matching on an unverified field would compare against a garbage
    decode (its byte offset is unproven), so we refuse it, mirroring the
    write-time gate in ``format3_apply._resolve_write_pos``.
    """
    match = intent.match or {}
    # DMM Mod Builder names the identity match fields ``key``/``string_key``;
    # they resolve to CDUMM's ``_key``/``_name`` metadata (see
    # format3_apply._DMM_MATCH_FIELD_ALIASES), which are always safe to match.
    _dmm_aliases = {"key": "_key", "string_key": "_name"}
    for mf in match:
        if _dmm_aliases.get(mf, mf) in _MATCH_META_FIELDS:
            continue
        resolved = _resolve_schema_field_name(mf, field_specs)
        if resolved is None:
            return (
                f"match field {mf!r} is not a known field of this table"
            )
        if not vouches_for(schema, resolved):
            return (
                f"match field {mf!r} is not a verified field of this "
                f"table; matching on an unverified field is unsafe"
            )
    return None


def _classify_clone(
    intent: Format3Intent, schema, field_specs: dict,
    fs_entries: dict, table_name: str
) -> str | None:
    """Validate a ``clone_record`` intent. Returns None when supported,
    else a skip reason.

    A clone is supported when source_key/new_key are integers and every
    patch targets a plain schema field that is writable (reachable by the
    set writer) and verified. Collision of ``new_key`` and existence of
    ``source_key`` can only be known against the real table bytes, so
    those are enforced at apply time (the clone writer refuses + logs);
    here we validate structure and the patch fields.
    """
    clone = intent.clone or {}
    src = clone.get("source_key")
    new_key = clone.get("new_key")
    if "template" in clone:
        return ("new_record needs a 'source_key' (or 'template_key') to base "
                "the record on an existing one here; CDUMM can't build a "
                "record of this table from its fields alone")
    if isinstance(src, bool) or not isinstance(src, int):
        return "clone_record needs an integer source_key"
    if isinstance(new_key, bool) or not isinstance(new_key, int):
        return "clone_record needs an integer new_key"
    for p in clone.get("patches") or []:
        pf = str(p.get("field", "")) if isinstance(p, dict) else ""
        if not pf:
            return "clone_record patch is missing a 'field'"
        # gear_stat[...] on iteminfo is a byte-exact same-width i64 stat
        # overwrite located structurally in the record's opaque tail ,
        # allowed the same as a gear_stat SET on an existing item. Editing
        # a stat the clone doesn't carry is a clean no-op at apply time.
        if pf.startswith("gear_stat[") and table_name == "iteminfo":
            if _gear_stats_available():
                continue
            return (
                f"clone patch field {pf!r} targets a gear stat, but "
                f"gear-stat editing isn't available in this build"
            )
        resolved = _resolve_schema_field_name(pf, field_specs)
        if resolved is None:
            return (
                f"clone patch field {pf!r} isn't a plain schema field; "
                f"clone patches support verified scalar fields and "
                f"gear_stat[...] on iteminfo"
            )
        if not vouches_for(schema, resolved):
            return (
                f"clone patch field {pf!r} is not a verified field of "
                f"this table; patching it is unsafe"
            )
        temp = Format3Intent(entry="", key=new_key, field=pf,
                             op="set", new=p.get("new"))
        reason = _classify_intent(
            temp, schema, field_specs, fs_entries, table_name)
        if reason is not None:
            return f"clone patch field {pf!r}: {reason}"
    return None


def _classify_delete(intent: Format3Intent) -> str | None:
    """Validate a ``delete_record`` intent. Structural only — whether the
    key exists is checked against the real bytes at apply time (the
    delete writer refuses + logs a miss)."""
    if isinstance(intent.key, bool) or not isinstance(intent.key, int):
        return "delete_record needs an integer 'key' (the record to remove)"
    return None


# List fields whose parse->serialize round-trips byte-exact, so an
# ``array_append`` can add one element while preserving every existing
# element's bytes. dropsetinfo.drops is verified byte-exact on all 14,575
# vanilla records. Add a (table, field) here only after proving the same.
APPENDABLE_LIST_FIELDS = frozenset({
    ("dropsetinfo", "drops"),
    # Whole-table writers that build the appended element themselves
    # (#191, Expanded Vendor Inventory Rebuilt V3 + its Dye Addon).
    ("storeinfo", "stock_data_list"),
    ("npcinfo", "dye_color_group_data_list"),
    ("npcinfo", "dye_texture_set_data_list"),
    ("dyecolorgroupinfo", "dye_color_data_list"),
})

# storeinfo per-slot edits: ``stock_data_list[N].raw_c`` (quantity) and
# ``stock_data_list[N].sub_data`` (null to clear) on an EXISTING vanilla
# slot N. Handled by the storeinfo whole-table writer (#191).
_STOREINFO_SLOT_RE = re.compile(r"^stock_data_list\[\d+\]\.(raw_c|sub_data)$")


def _classify_array_append(
    intent: Format3Intent, table_name: str
) -> str | None:
    """Validate an ``array_append`` intent.

    Two supported shapes:
      * a field in ``APPENDABLE_LIST_FIELDS`` (dedicated writer, proven
        byte-exact list round-trip), where ``new`` is one element object;
      * any nested list path on ``iteminfo``, which is expanded at apply
        time into a ``set`` of ``current_list + [element]`` through the
        byte-exact whole-table writer (``_expand_append_intents``). The
        real "is this actually a list?" check happens there, once the
        record is decoded — here we only require a nested path so a bare
        scalar field can't slip through.

    Anything else gets an actionable skip pointing at ``set``."""
    if (table_name, intent.field) in APPENDABLE_LIST_FIELDS:
        if not isinstance(intent.new, dict):
            return (
                "array_append 'new' must be the element object to append "
                "(a single drop object for dropsetinfo.drops)"
            )
        return None

    if table_name == "iteminfo":
        if "." not in intent.field and "[" not in intent.field:
            return (
                f"array_append on iteminfo needs a nested list path (e.g. "
                f"'drop_default_data.add_socket_material_item_list'), not a "
                f"bare field like {intent.field!r}. Append targets a list "
                f"inside a record; a top-level scalar isn't one."
            )
        return None

    appendable = ", ".join(
        f"{t}.{f}" for t, f in sorted(APPENDABLE_LIST_FIELDS))
    return (
        f"op 'array_append' isn't supported for field {intent.field!r} "
        f"on '{table_name}' yet: CDUMM's list writers replace the whole "
        f"list, so use a 'set' intent whose value is the full new list "
        f"(the record's current items plus your addition). Appendable "
        f"list fields so far: {appendable}; plus any nested list path on "
        f"iteminfo."
    )


def paloc_reason(target: str, *, strings: int = 0, named: int = 0) -> str:
    """Why a Format 3 target that is a game string table isn't written:
    this game doesn't keep its text in the per-language string tables
    ``paloc_strings_207`` writes (game 2.06 and later do).
    ``strings``: how many strings the mod gives there; ``named``: how
    many of them the mod's own data-table changes name (as a string
    index), which will show without that text."""
    out = (f"'{target}' is one of the game's string tables (.paloc), and "
           f"CDUMM writes a mod's strings only into the per-language "
           f"string tables the latest game version has "
           f"(gamedata/stringtable/binary__/<lang>/<name>.paloc in groups "
           f"0019 to 0033), and this install doesn't have them, so the "
           f"{f'{strings} ' if strings else ''}string(s) this mod adds or "
           f"changes there aren't written")
    if named:
        out += (f". {named} of these strings are named by this mod's "
                f"changes to data tables (as a string index, e.g. a cloned "
                f"item's item_name.index), so what names them will show "
                f"without that text in game")
    return out + "; its changes to data tables still apply"


def validate_intents(
    target: str, intents: list[Format3Intent]
) -> Format3Validation:
    """Partition intents into supported (Phase 1 can apply) and
    skipped (Phase 1 cannot, with a per-intent reason).
    """
    result = Format3Validation()
    table_name = _table_name_from_target(target)

    from cdumm.engine.format3_206 import dlc_copy_refusal
    why = dlc_copy_refusal(target)
    if why:
        result.skipped = [(i, why) for i in intents]
        result.game_206 = True      # (offset-based JSON doesn't help)
        return result

    if target.lower().endswith(".paloc"):
        # A string table: its strings are written at Apply into the game's
        # per-language string tables (paloc_strings_207), which decides
        # where each lands; here only the intent's shape is checked.
        from cdumm.engine.paloc_strings_207 import classify
        result.supported, result.skipped = classify(target, intents)
        return result
    if target.lower().endswith(".pappt"):
        # the list of character parts: an archive file, not a data table.
        # Its new rows are written at Apply (part_prefab_rows_207); here
        # they are checked by themselves, without the game's file.
        from cdumm.engine import part_prefab_rows_207
        result.supported, result.skipped = part_prefab_rows_207.classify(
            target, intents)
        return result

    # array_append is classified up front so it works whether or not the
    # table has a PABGB schema (dropsetinfo's drops list is writer-handled,
    # not schema-driven). Supported only for proven-byte-exact list fields;
    # everything else gets an actionable skip.
    if any(i.op == "array_append" for i in intents):
        kept_aa: list[Format3Intent] = []
        for i in intents:
            if i.op == "array_append":
                reason = _classify_array_append(i, table_name)
                if reason is None:
                    result.supported.append(i)
                else:
                    result.skipped.append((i, reason))
            else:
                kept_aa.append(i)
        intents = kept_aa

    if not has_schema(table_name):
        # Three routes accept intents on a no-PABGB-schema table:
        #   1. (table, field) in LIST_WRITERS — vendored writer handles
        #      the binary layout (e.g. skill.pabgb _useResourceStatList).
        #   2. field is in field_schema/<table>.json — community-curated
        #      tid/offset/type entry, resolves the write position via
        #      locate_field. Added 2026-05-08 to land voiddoiv's
        #      skill.pabgb primitive contribution (Nexus comment).
        #   3. intent has an ``old`` hex string alongside ``new`` —
        #      raw-record byte replacement, anchored by searching for
        #      ``old`` inside the entry's payload bounds. Used by
        #      _buff_data_raw style intents on skill.pabgb where the
        #      mod author ships the full vanilla + modded bytes.
        #
        # A ``match`` selector needs a decoded PABGB schema (parse_records)
        # to resolve which records it applies to; a table with no schema
        # can't support it. Skip those here with a precise reason so they
        # never slip through to the writer unexpanded.
        kept: list[Format3Intent] = []
        for mi in intents:
            if mi.match is not None:
                result.skipped.append((
                    mi,
                    f"match selector needs a decoded schema for table "
                    f"'{table_name}', which CDUMM doesn't have yet"))
            elif mi.clone is not None or mi.op == "clone_record":
                result.skipped.append((
                    mi,
                    f"clone_record needs a decoded schema for table "
                    f"'{table_name}', which CDUMM doesn't have yet"))
            elif mi.op == "delete_record":
                result.skipped.append((
                    mi,
                    f"delete_record needs a decoded schema for table "
                    f"'{table_name}', which CDUMM doesn't have yet"))
            elif mi.op == "new_record":
                result.skipped.append((
                    mi,
                    f"new_record needs a decoded schema for table "
                    f"'{table_name}', which CDUMM doesn't have yet"))
            else:
                kept.append(mi)
        intents = kept

        fs_entries = load_field_schema(table_name)

        def _routable(i: Format3Intent) -> bool:
            # Indexed list paths ('entries[0].etl_hashes') normalize to
            # a wildcard key ('entries[].etl_hashes') so one LIST_WRITERS
            # registration covers every index (#190 equipslotinfo).
            normalized = re.sub(r"\[\d+\]", "[]", i.field or "")
            return (
                (table_name, i.field) in LIST_WRITERS
                or (table_name, normalized) in LIST_WRITERS
                or i.field in fs_entries
                or i.old is not None
            )

        if bool(intents) and all(_routable(i) for i in intents):
            for intent in intents:
                op_reason = _partition_unsupported_op(intent)
                if op_reason is not None:
                    result.skipped.append((intent, op_reason))
                else:
                    result.supported.append(intent)
            return result
        reason = (
            f"target '{target}' has no schema in CDUMM "
            f"(table '{table_name}' not in pabgb_complete_schema.json, "
            f"and field not in field_schema/{table_name}.json)"
        )
        for intent in intents:
            op_reason = _partition_unsupported_op(intent)
            if op_reason is not None:
                result.skipped.append((intent, op_reason))
            elif _routable(intent):
                result.supported.append(intent)
            else:
                result.skipped.append((intent, reason))
        return result

    schema = get_schema(table_name)
    # Map field name → spec for O(1) lookups.
    field_specs = {f.name: f for f in schema.fields}
    # Community-curated field schema (JMM-compatible). Empty if no
    # field_schema/<table>.json exists yet — that's normal.
    fs_entries = load_field_schema(table_name)

    for intent in intents:
        # clone_record is a record-creation op with its own validator; it
        # must be routed before the set-oriented op partition (which would
        # otherwise reject it as an unknown op).
        if intent.op == "new_record":
            if intent.clone is not None:
                # Template-based new record -> validate like a clone.
                reason = _classify_clone(
                    intent, schema, field_specs, fs_entries, table_name)
            else:
                reason = (
                    "new_record needs a 'source_key' (or 'template_key') "
                    "to base the record on an existing one; building a "
                    "record from a bare field template isn't supported "
                    "yet. Use clone_record on a similar record instead."
                )
            if reason is None:
                result.supported.append(intent)
            else:
                result.skipped.append((intent, reason))
            continue
        if intent.op == "clone_record" or intent.clone is not None:
            reason = _classify_clone(
                intent, schema, field_specs, fs_entries, table_name)
            if reason is None:
                result.supported.append(intent)
            else:
                result.skipped.append((intent, reason))
            continue
        if intent.op == "delete_record":
            reason = _classify_delete(intent)
            if reason is None:
                result.supported.append(intent)
            else:
                result.skipped.append((intent, reason))
            continue
        # Unsupported op is checked first; the schema/field walker
        # below assumes op == 'set' and would silently do a set-style
        # write for e.g. op='append' otherwise.
        op_reason = _partition_unsupported_op(intent)
        if op_reason is not None:
            result.skipped.append((intent, op_reason))
            continue
        reason = _classify_intent(
            intent, schema, field_specs, fs_entries, table_name)
        # A match selector additionally requires every match-field to be
        # safe to compare against (verified or metadata). The target
        # field itself was already vetted by _classify_intent above.
        if reason is None and intent.match is not None:
            reason = _classify_match_selector(intent, schema, field_specs)
        if reason is None:
            result.supported.append(intent)
        else:
            result.skipped.append((intent, reason))

    return result


def _snake_to_camel(name: str) -> str:
    """Convert ``foo_bar_baz`` to ``fooBarBaz``.

    Pure-string transform that mirrors the engine-internal naming
    convention. Underscores between letters become camelCase
    boundaries. Names without underscores pass through unchanged.
    Leading/trailing underscores are preserved (so callers can
    layer the +underscore-prefix step independently).
    """
    if "_" not in name:
        return name
    # Track leading underscores so we can preserve them.
    head = ""
    body = name
    while body.startswith("_"):
        head += "_"
        body = body[1:]
    # Split body on _, lower-case-then-capitalize each subsequent piece.
    parts = body.split("_")
    if not parts:
        return name
    camel = parts[0] + "".join(p[:1].upper() + p[1:] for p in parts[1:] if p)
    return head + camel


# Registry of (table_name, field) tuples that have a custom
# list-writer dispatching to a dedicated module. Add entries here
# as new list-of-dict writers are implemented. Used by both the
# validator (so the field passes classification) and the apply-time
# expander (so the change actually gets emitted).
LIST_WRITERS: dict[tuple[str, str], str] = {
    # Per-record dropset writer (CDUMM native parser).
    ("dropsetinfo", "drops"):
        "dropset_writer.build_drops_replacement_change",
    # Storeinfo whole-table writer (GitHub #183): rebuilds a store's
    # stock list (which can grow) plus the companion .pabgh in one
    # pass. Dispatched via the whole-table branch in format3_apply;
    # registered here so validation accepts the field instead of
    # rejecting it as schema-less.
    ("storeinfo", "stock_data_list"):
        "storeinfo_writer.build_storeinfo_changes",
    ("storeinfo", "_exchangeItemInfoListForSell"):
        "storeinfo_writer.build_storeinfo_changes",
    # npcinfo dye lists (GitHub #393, donr484's Dye Hard): whole-table
    # writer that rebuilds a Dyer's two dye lists (which grow) plus the
    # companion .pabgh. Dispatched via the whole-table branch in
    # format3_apply; registered here so validation accepts the fields.
    ("npcinfo", "dye_color_group_data_list"):
        "npcinfo_writer.build_npcinfo_changes",
    ("npcinfo", "_dyeColorGroupDataList"):
        "npcinfo_writer.build_npcinfo_changes",
    ("npcinfo", "dye_texture_set_data_list"):
        "npcinfo_writer.build_npcinfo_changes",
    ("npcinfo", "_dyeTextureSetDataList"):
        "npcinfo_writer.build_npcinfo_changes",
    # dyecolorgroupinfo colour lists (#191, Expanded Vendor Inventory
    # Rebuilt V3 Dye Addon): list at payload start, grows, .pabgh shift.
    ("dyecolorgroupinfo", "dye_color_data_list"):
        "dyecolorgroupinfo_writer.build_dyecolorgroupinfo_changes",
    ("dyecolorgroupinfo", "_dyeColorDataList"):
        "dyecolorgroupinfo_writer.build_dyecolorgroupinfo_changes",
    # Equipslotinfo whole-table writer (GitHub #190): rewrites a
    # record's etl_hashes list + the companion .pabgh. The wildcard
    # key matches 'entries[N].etl_hashes' for any N via the indexed-
    # path normalization in validate_intents.
    ("equipslotinfo", "entries[].etl_hashes"):
        "equipslotinfo_writer.build_equipslotinfo_changes",
    # Iteminfo whole-table writer (CDUMM native parser).
    # The full list of iteminfo list-of-dict fields the writer
    # accepts is in `iteminfo_writer.SUPPORTED_FIELDS`. We mirror the
    # commonly-used ones here so validation accepts them; the writer
    # itself is the source of truth for what's actually applicable.
    ("iteminfo", "enchant_data_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    # prefab_data_list carries the tribe/gender equip restrictions; #285
    # relocated it to the record tail on CD 1.13 and the native parser
    # decodes it (5,687 items non-empty), but it was never registered here,
    # so validation refused every whole-list write -- Equip Everything
    # (13k dls) and AXIOM QoL (22k) applied 0 of ~5,098 intents.
    ("iteminfo", "prefab_data_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "equip_passive_skill_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "occupied_equip_slot_data_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "item_tag_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "consumable_type_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "item_use_info_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "item_icon_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "sealable_item_info_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "sealable_character_info_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "sealable_gimmick_info_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "sealable_gimmick_tag_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "sealable_tribe_info_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "sealable_money_info_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "transmutation_material_gimmick_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "transmutation_material_item_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "transmutation_material_item_group_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "multi_change_info_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    ("iteminfo", "gimmick_tag_list"):
        "iteminfo_writer.build_iteminfo_intent_change",
    # Skill whole-table writer (vendored skillinfo_parser).
    ("skill", "_useResourceStatList"):
        "skill_writer.build_skill_intent_change",
    ("skill", "_buffLevelList"):
        "skill_writer.build_skill_intent_change",
    # inventory slot-count writer (DMM Mod Builder "max inventory" mods).
    # inventory.pabgb has no PABGB schema and its .pabgh carries no record
    # offsets, so these scalar fields route through the content-framed
    # inventory_writer, which locates records by name.
    ("inventory", "default_slot_count"):
        "inventory_writer.build_inventory_changes",
    ("inventory", "max_slot_count"):
        "inventory_writer.build_inventory_changes",
    ("inventory", "need_save_slot_count"):
        "inventory_writer.build_inventory_changes",
    # Current DMM Mod Builder naming (the ``_count`` suffix was dropped).
    # AXIOM's "Inventory Space 240/700" uses these and applied 0 bytes
    # because only the legacy names were registered. Same slots -- see
    # inventory_writer._SLOT_FIELD_OFFSET.
    ("inventory", "default_slots"):
        "inventory_writer.build_inventory_changes",
    ("inventory", "max_slots"):
        "inventory_writer.build_inventory_changes",
    ("inventory", "need_save_slots"):
        "inventory_writer.build_inventory_changes",
    # skill: current DMM addresses ONE element of the resource-stat list
    # and one field inside it, by letter -- ``use_resource_stat_list[0]
    # .d``. ``_routable`` normalizes ``[0]`` to ``[]``, the same wildcard
    # mechanism #190 added for equipslotinfo, so one entry per leaf
    # covers every index. skill_writer.parse_indexed_element_field is the
    # authority for which leaves resolve; test_skill_indexed_element.py
    # pins these two in sync.
    **{("skill", f"use_resource_stat_list[].{leaf}"):
       "skill_writer.build_skill_intent_change"
       for leaf in ("a", "b", "c", "d", "e", "f",
                    "stat_type", "stat_hash", "flag",
                    "value", "hash2", "hash3")},
    # knowledgeinfo is_default (recipe / elemental unlock mods). The
    # schema declares _isDefault as a direct_15B tagged primitive, which
    # validate_intents refuses because the schema doesn't say where in
    # those bytes the value sits. knowledgeinfo_writer locates it.
    ("knowledgeinfo", "is_default"):
        "knowledgeinfo_writer.build_knowledgeinfo_changes",
    ("knowledgeinfo", "isDefault"):
        "knowledgeinfo_writer.build_knowledgeinfo_changes",
}


def _diagnose_unsupported_intent(
    field: str, new_value, table_name: str = "",
) -> str | None:
    """Return a clear "not yet supported" message for Format 3
    intent shapes that can't be written, OR None if the intent is
    supported (either as a primitive or via a registered list writer).

    Two unsupported shapes:
      1. Dotted-path fields (``parent.child``): nested struct walking
         not implemented yet.
      2. List-of-dicts values where (table, field) is NOT in
         LIST_WRITERS: needs a dedicated serializer per table.
    """
    if "." in (field or ""):
        # buffinfo has a clean-room item-path resolver
        # (locate_buff_field) that handles ``buff_data_list[N].xxx``
        # and ``buff_data_list[N].data.base.X`` paths. Don't reject
        # those at validation , the apply-time helper does the real
        # resolution and emits zero-bytes-cleanly when an item is
        # behind an unknown variant tag.
        tn = strip_body_ext(table_name or "")
        if tn == "buffinfo" and (field or "").startswith(
                "buff_data_list["):
            return None
        # iteminfo: accept ANY nested path. The writer resolves it against
        # the real parsed record (iteminfo_writer.apply_nested_intent) and
        # reports "unresolved" / "shape" as a clean per-intent skip -- it
        # cannot corrupt the table with a path it doesn't understand. So
        # the validator has no business second-guessing which paths exist;
        # only the decoded record knows that.
        #
        # This used to be an allowlist of prefixes (prefab_data_list[,
        # drop_default_data., gimmick_visual_prefab_data_list[,
        # docking_child_data.), which made every new nested path a
        # code change and rejected mods the engine could already apply:
        #
        #   * GitHub #259 (Cheap Gold Bars): 'price_list[0].price.price'
        #     was refused here with "author needs to add a field_schema
        #     entry" -- advice the author could not act on, for a path the
        #     writer has handled since the nested-path fix.
        #   * Gear stats ('sharpness_data.stat_list[0].change_mb',
        #     'enchant_data_list[0]...change_mb') were refused too, so the
        #     whole gear-stat feature was dead end-to-end even though the
        #     writer tests passed -- they called the writer directly and
        #     never went through validation. The allowlist was the last
        #     gate nobody was testing.
        #
        # Accepted on the ROOT field existing on an iteminfo record, not on
        # an allowlist of full paths -- so a real root the writer can walk
        # (price_list, sharpness_data, enchant_data_list, drop_default_data,
        # prefab_data_list, docking_child_data, ...) is let through, while a
        # genuine typo ('not_a_field.nope') still gets a real error at
        # import rather than a silent "0 byte changes".
        # (#260 added 'price_list[' to the prefix allowlist that used to live
        # here. The rule above subsumes it -- price_list is a real iteminfo
        # root, so it is accepted -- along with every other prefix that was
        # on the list, and every one nobody had thought to add yet.)
        if tn == "iteminfo" and _iteminfo_nested_path_is_plausible(field):
            return None
        # GitHub #125 (Refinement Cost Reforged): multichangeinfo
        # fixed_material_data_list[N].item_info / .count are resolved
        # by the multichangeinfo writer's element patcher at apply
        # time, not by the generic nested-struct walker.
        if tn == "multichangeinfo" and (field or "").startswith(
                "fixed_material_data_list["):
            return None
        if tn == "storeinfo" and _STOREINFO_SLOT_RE.match(field or ""):
            return None
        # GitHub #150 (Female Animations): characterinfo
        # upper_chart.group_lookup / lower_chart.group_lookup are
        # resolved by the clean-room characterinfo writer.
        if tn == "characterinfo" and field in (
                "upper_chart.group_lookup", "lower_chart.group_lookup"):
            return None

        # Fast Pickup: interactioninfo interaction_pivot_list[0].raw_a /
        # .raw_b are resolved by the clean-room interactioninfo writer,
        # which frames the pivot range pair and refuses when it cannot
        # locate it unambiguously. Higher indexes fall through to the
        # message below -- they are genuinely not implemented.
        if tn == "interactioninfo" and _INTERACTION_PIVOT_RE.match(
                field or ""):
            return None
        return (
            f"field '{field}' targets a nested struct sub-field "
            f"(dotted path). Format 3 nested-field writes are not "
            f"implemented for this field yet. Ask the mod author "
            f"to flatten this intent or use the byte-offset JSON "
            f"variant if available."
        )
    if isinstance(new_value, list) and new_value and isinstance(
            new_value[0], dict):
        # Table-specific list-writer registered? Allow.
        tn = strip_body_ext(table_name or "")
        if (tn, field) in LIST_WRITERS:
            return None
        return (
            f"field '{field}' is a variable-length list-of-dicts "
            f"(e.g. enchant_data_list, equip_passive_skill_list). "
            f"This table doesn't have a list writer yet. Other "
            f"intents in the same mod still apply."
        )
    return None


def _is_nested_field(field: str) -> bool:
    """A path into a record's sub-structure, rather than a flat field.

    Deliberately the same predicate the iteminfo writer uses
    (``iteminfo_writer.is_nested_path``), and used by BOTH validator
    gates -- the diagnose step and the early-accept. When those two
    disagreed about what "nested" meant, an intent could pass one and be
    refused by the other, which is exactly how 'price_list[0].price.price'
    ended up rejected with a field_schema message (GitHub #259).
    """
    return "." in (field or "") or "[" in (field or "")


def _nested_root(field: str) -> str:
    """The record-level field a nested path starts from.

    'price_list[0].price.price' -> 'price_list'
    'sharpness_data.stat_list[0].change_mb' -> 'sharpness_data'
    """
    root = (field or "").split(".", 1)[0]
    return root.split("[", 1)[0]


@lru_cache(maxsize=1)
def _iteminfo_root_fields() -> frozenset:
    """Every top-level field name iteminfo can carry, across all layouts.

    This is what lets the validator accept a nested path WITHOUT an
    allowlist while still catching a genuine typo: 'price_list[0]...' has
    a real root, 'not_a_field.nope' does not. Union across layouts because
    a field can live in one game version's record and not another's
    (prefab_data_list moved to the tail in CD 1.13).
    """
    from cdumm.engine import iteminfo_native_parser as _nat
    names = {f[0] for f in _nat._ITEM_FIELDS}
    for _label, fields in _nat._ITEM_LAYOUTS:
        if fields:
            names |= {f[0] for f in fields}
    return frozenset(names)


def _iteminfo_nested_path_is_plausible(field: str) -> bool:
    """A nested iteminfo path the writer could plausibly resolve.

    Accepts on the ROOT existing, not on an allowlist of full paths --
    the decoded record is the only thing that knows whether the rest of
    the path resolves, and the writer already refuses cleanly when it
    doesn't (0 byte changes, never corruption). This keeps GitHub #259's
    'price_list[0].price.price' and the gear-stat paths working without
    a maintainer having to bless each new one, while a typo'd root still
    gets a real error at import instead of a silent no-op.
    """
    if not _is_nested_field(field):
        return False
    root = _nested_root(field)
    if root in _iteminfo_root_fields():
        return True
    # tolerate the underscored/camelCase engine dialect (_priceList)
    norm = root.replace("_", "").lower()
    return any(n.replace("_", "").lower() == norm
               for n in _iteminfo_root_fields())


def _classify_intent(
    intent: Format3Intent, schema, field_specs: dict,
    fs_entries: dict, table_name: str
) -> str | None:
    """Return ``None`` if the intent is supported, otherwise a
    human-readable reason for skipping it. See _diagnose_unsupported_intent
    for the deferred-feature catalogue.

    Resolution order: field_schema (community-curated) takes
    precedence over the PABGB engine schema, mirroring JMM's
    design where field_schema is the override layer mod authors
    target. Fall back to PABGB schema for direct matches against
    underscored engine names (``_dropRollCount`` etc.).

    For PABGB-schema fallbacks: the validator must verify the
    field's byte offset is *actually computable* via the same
    walk the writer uses — otherwise a flat field that sits
    after a variable-length field passes validation and silently
    no-ops at apply time.
    """
    if intent.op not in _SUPPORTED_OPS:
        return (
            f"op '{intent.op}' not supported in Phase 1 "
            f"(only 'set' is implemented)"
        )

    # A malformed mod JSON can produce field=None / field=42 /
    # field="" — every downstream lookup expects a non-empty
    # string. Surface a clean per-intent skip so other intents in
    # the same mod still apply. Round-14 systematic-debugging.
    if not isinstance(intent.field, str) or not intent.field:
        return (
            f"intent has no `field` name set "
            f"(got {type(intent.field).__name__}={intent.field!r}); "
            f"every Format 3 intent must specify which field to write"
        )

    # Format 3 nested writes (dotted paths and list-of-dicts) are
    # deferred to v3.3. Catch them here so users get a clear
    # message instead of a misleading "add a field_schema entry"
    # (which they can't — these need writer-side support, not
    # schema-side metadata).
    nested_msg = _diagnose_unsupported_intent(
        intent.field,
        getattr(intent, "new", None),
        table_name=table_name,
    )
    if nested_msg:
        return nested_msg

    # buffinfo nested-item paths (``buff_data_list[N].xxx``) are
    # resolved by the clean-room buffinfo parser at apply time, not
    # via field_schema or PABGB schema. Accept them up front so the
    # rest of the lookup chain doesn't reject them as "no field_schema
    # entry". The apply helper drops intents that don't actually
    # resolve, so a typo in the nested path produces a clean
    # "0 byte changes" warning rather than a misleading
    # "add a field_schema entry" instruction the author can't act on.
    tn_norm = strip_body_ext(table_name or "")
    if tn_norm == "buffinfo" and intent.field.startswith(
            "buff_data_list["):
        return None
    if tn_norm == "storeinfo" and _STOREINFO_SLOT_RE.match(intent.field):
        return None

    # interactioninfo (Fast Pickup - Increase Range): the pivot list is
    # field #26 of InteractionInfo with type None, so the generic walker
    # has no descriptor for it and parse_records returns no records at
    # all for this table. interactioninfo_writer frames the pivot f32
    # range pair instead, and refuses any record where it cannot locate
    # that frame unambiguously -- dropped cleanly at apply time with a
    # logged warning, the same contract as the other clean-room writers.
    if tn_norm == "interactioninfo" and _INTERACTION_PIVOT_RE.match(
            intent.field or "") and isinstance(
                getattr(intent, "new", None), int):
        return None

    # iteminfo nested-item paths (``prefab_data_list[N].xxx``,
    # ``drop_default_data.xxx``, ``gimmick_visual_prefab_data_list
    # [N].xxx``) are resolved by the iteminfo native writer's
    # path-walker at apply time, not via field_schema or PABGB
    # schema. The v3.2.11 fix added these to
    # ``_diagnose_unsupported_intent``'s whitelist so they're not
    # rejected as "nested writes not implemented", but the
    # validator still continued to field_specs lookup which fails
    # for nested paths and emitted a misleading "no field_schema
    # entry, author needs to add one" message. Bug reported by
    # helmysaini, niyaruza, cajae 2026-05-09 against
    # kliff_Wears_Damiane_Armor_Update_1.05.01.json on v3.2.13.
    # Mirror the buffinfo early-accept above so these intents reach
    # the apply-time path-walker.
    if tn_norm == "iteminfo" and (
        # ANY nested path. The iteminfo writer resolves it against the
        # real decoded record (apply_nested_intent) and reports
        # "unresolved" / "shape" as a clean per-intent skip, so a path it
        # doesn't understand produces "0 byte changes", never corruption.
        # The decoded record is the only thing that knows which paths
        # exist; the validator has no business guessing.
        #
        # This was an allowlist of prefixes, grown one bug report at a
        # time (prefab_data_list[, drop_default_data.,
        # gimmick_visual_prefab_data_list[, docking_child_data). Every
        # new nested path a mod author used needed a code change, and
        # until it landed the author got "add a field_schema entry" --
        # advice they cannot act on, for a field the engine could already
        # write. It cost us at least:
        #
        #   * GitHub #259 (Cheap Gold Bars): 'price_list[0].price.price'
        #     rejected at import, twice, across two releases.
        #   * Gear stats: 'sharpness_data.stat_list[0].change_mb' and
        #     'enchant_data_list[0]...change_mb' were rejected here, so
        #     the entire gear-stat feature was dead end-to-end while its
        #     writer tests passed -- they called the writer directly and
        #     never crossed this gate. An allowlist nobody tested is a
        #     feature flag nobody knows is off.
        _iteminfo_nested_path_is_plausible(intent.field)
        # Flat fields the schema walker cannot reach (a preceding
        # variable-length field has no descriptor) but the writer
        # round-trips byte-exact via _resolve_field_name. These stay
        # explicit: unlike nested paths, a bogus flat field should still
        # get the schema check and a real error.
        # Faisal 2026-05-12, GitHub #99 (Combat God's Plate Gloves).
        or intent.field in {
            "cooltime",
            "unk_post_cooltime_a",
            "unk_post_cooltime_b",
            # GitHub #135 (Better Unique Gears): the BARE whole-struct set.
            # `docking_child_data` is an `optional` struct, so the schema
            # walker reports stream_size=0 and rejects it as variable-length,
            # but the writer sets it wholesale. The dotted form
            # (docking_child_data.<sub>) is covered by the nested-path rule
            # above; this is the flat one, which is not.
            "docking_child_data",
        }
        # GitHub #191 (AbyssGearUnlock, pinapana): equipable_hash is a
        # primitive u32 the writer round-trips byte-exact and resolves
        # across separator/case variants (equipable_hash, _equipAbleHash).
        or intent.field.replace("_", "").lower() == "equipablehash"
    ):
        return None

    # GitHub #125 (Refinement Cost Reforged): multichangeinfo
    # fixed_material_data_list[N].item_info / .count intents are
    # resolved by the multichangeinfo writer at apply time
    # (multichangeinfo_writer.build_multichangeinfo_changes). The PABGB
    # schema walker can't reach the array - several fields before it
    # are variable-length - so early-accept here lets these intents
    # reach the writer. Intents on records whose array the writer
    # cannot locate are dropped cleanly at apply time with a logged
    # warning, mirroring the iteminfo nested-path early-accept above.
    if tn_norm == "multichangeinfo" and intent.field.startswith(
            "fixed_material_data_list["):
        return None

    # GitHub #224 (Female Armor Module): stringinfo's _buffer is a
    # length-prefixed variable-length string the PABGB schema drops
    # (stream=None), so the generic walker can't write it. The clean-room
    # statusinfo (DIRECT SPEED .cdmod stat mods): stat_level_data[N] is a
    # per-level uint64 element on the four rate records, stored as 24-bit
    # fixed point. statusinfo's PABGB schema is positional and has no such
    # array, so the generic walker can't resolve it; the clean-room
    # statusinfo writer (statusinfo_writer.build_statusinfo_changes)
    # locates the record by key and writes the element in place. The value
    # must be a whole number, and the writer refuses any record that isn't
    # a 212-byte rate record, any index outside 0..15, and any value that
    # doesn't fit once shifted -- each dropped cleanly at apply time with a
    # logged warning, mirroring the multichangeinfo/stringinfo early-accept.
    if tn_norm == "statusinfo" and _STATUSINFO_SLD_RE.match(intent.field) \
            and type(getattr(intent, "new", None)) is int:
        return None

    # statusgroupinfo: status_info_list[N] holds a statusinfo record key.
    # statusgroupinfo has no CDUMM PABGB schema, so the generic walker
    # can't resolve it; the clean-room statusgroupinfo writer walks the
    # record's list grammar and refuses anything it can't place uniquely.
    if tn_norm == "statusgroupinfo" \
            and _STATUSGROUP_SIL_RE.match(intent.field) \
            and type(getattr(intent, "new", None)) is int:
        return None

    # stringinfo writer (stringinfo_writer.build_stringinfo_changes)
    # locates the record by key, rewrites the buffer, and rebuilds the
    # companion .pabgh offsets. Accept the DMM name 'buffer' and the
    # engine name '_buffer' so these whole-table intents reach the
    # writer; intents whose key isn't in the table are dropped cleanly at
    # apply time with a logged warning. The value must be a string, which
    # the writer re-checks before committing.
    if tn_norm == "stringinfo" and intent.field.lstrip("_").lower() == (
            "buffer") and isinstance(getattr(intent, "new", None), str):
        return None

    # skill: current DMM addresses one element of a list and one field
    # inside it by letter -- ``use_resource_stat_list[0].d``. The legacy
    # whole-list names (``_useResourceStatList``) are in LIST_WRITERS and
    # match above; these indexed paths never did, so Timuela's "Focus
    # Aerial Roll doesn't cost Spirit" was refused outright. skill_writer
    # resolves the letter against the vendored parser's own wire order
    # and refuses any element or field the record doesn't actually have.
    if tn_norm == "skill" and isinstance(
            getattr(intent, "new", None), int) \
            and not isinstance(getattr(intent, "new", None), bool):
        from cdumm.engine.skill_writer import parse_indexed_element_field
        if parse_indexed_element_field(intent.field) is not None:
            return None

    # GitHub #150 (Female Animations) + #192 (mesh swap): characterinfo's
    # PABGB schema is a positional name-less decompiled structure, so the
    # schema walker can't resolve these field names. The clean-room
    # characterinfo writer (characterinfo_writer.build_characterinfo_changes)
    # locates them by walking each record to the action-chart block. The
    # accept-set is the writer's own SUPPORTED_FIELDS so the two can never
    # drift apart (the recurring two-spot edit that #150 flagged and #192
    # tripped over).
    if tn_norm == "characterinfo" and intent.field in _CHARACTERINFO_FIELDS:
        return None

    # List writer dispatch: this (table, field) pair has a registered
    # serializer (e.g. dropsetinfo.drops). The validator must accept
    # the intent so the apply-time expander can land the bytes.
    if (tn_norm, intent.field) in LIST_WRITERS:
        return None

    # Community-curated field_schema wins
    if intent.field in fs_entries:
        return None

    # Prefix + camelCase fallback lookup. Field-names mods use
    # snake_case field names without the underscore prefix. The
    # schema/overrides use camelCase WITH the prefix (engine-internal
    # form, e.g. `_gimmickInfo`). Try four shapes in order:
    #   1. exact (user's `cooltime`)
    #   2. +underscore  (user's `cooltime` → schema `_cooltime`)
    #   3. snake→camel  (user's `gimmick_info` → `gimmickInfo`)
    #   4. snake→camel +underscore (`gimmick_info` → `_gimmickInfo`)
    # Originally just (1)+(2): NoCooldownForALLItems was the trigger
    # (commit 7c9fb05). Round-5 systematic-debugging found Matrixz's
    # mod hits (4) for `gimmick_info` and `item_charge_type`.
    candidate_names = [intent.field, f"_{intent.field}"]
    if "_" in intent.field:
        camel = _snake_to_camel(intent.field)
        if camel != intent.field:
            candidate_names.extend([camel, f"_{camel}"])
    spec = None
    target_field_name = intent.field
    for name in candidate_names:
        if name in field_specs:
            spec = field_specs[name]
            target_field_name = name
            break
    if spec is None:
        # parser.py drops variable-length fields (stream=None) from
        # the loaded schema, so the field-not-found path can't tell
        # "really doesn't exist" from "exists but is an array we
        # can't write yet". Hit the raw schema for a better message.
        # Try the same name candidates the field_specs lookup used,
        # so an engine-internal underscore/camelCase name (user
        # 'buffer' -> schema '_buffer') resolves to its raw metadata
        # and yields the accurate variable-length message instead of a
        # misleading "add a field_schema entry" the author cannot act
        # on for a variable-length field (#224).
        raw = None
        raw_name = intent.field
        for _cand in candidate_names:
            _meta = _raw_field_metadata(table_name, _cand)
            if _meta is not None:
                raw, raw_name = _meta, _cand
                break
        if raw is not None and (
            raw.get("stream") is None
            or raw.get("type") is None
        ):
            return (
                f"field '{raw_name}' is a variable-length / "
                f"array field (stream=None in schema); writing "
                f"variable-length data lands in a later phase"
            )
        return (
            f"field '{intent.field}' has no field_schema entry "
            f"and isn't in the PABGB record schema. "
            f"Author needs to add a field_schema/{table_name}.json "
            f"entry mapping '{intent.field}' to a tid or rel_offset"
        )

    # Variable-length / unknown-layout fields: stream None or 0.
    if not spec.stream_size:
        return (
            f"field '{intent.field}' is variable-length or has "
            f"unknown binary layout (stream_size={spec.stream_size}); "
            f"writing arrays / variable-length data lands in a "
            f"later phase"
        )

    # Tagged-primitive fields (direct_13B, direct_15B): stream is
    # set but the actual numeric value lives at an unknown offset
    # inside the tagged bytes. Phase 1 does not write these.
    if spec.struct_fmt is None:
        return (
            f"field '{intent.field}' uses Pearl Abyss tagged-"
            f"primitive format ({spec.field_type}, "
            f"{spec.stream_size}B); writing into tagged primitives "
            f"needs a TID-based field schema and lands in Phase 2"
        )

    # Final check: the apply pipeline reaches a field by walking
    # the schema, consuming each preceding field's bytes. With
    # Path B's pabgb_types walker, fields with a known descriptor
    # (CArray, CString, COptional, sub-structs, tagged variants)
    # are also reachable. Fields preceded only by truly-unknown
    # layouts (no fixed size AND no descriptor) still fail here.
    if not _field_walker_reachable(schema, target_field_name):
        return (
            f"field '{intent.field}' has a preceding variable-"
            f"length field with unknown binary layout (no fixed "
            f"size and no walker-known type descriptor). Author "
            f"can add a field_schema entry with rel_offset or tid "
            f"to bypass the schema walk, or extend "
            f"schemas/pabgb_type_overrides.json with a descriptor "
            f"for the blocking field."
        )

    return None


# ── Apply (records-dict level) ──────────────────────────────────────


def apply_intents_to_records(
    vanilla_records: dict[int, dict[str, Any]],
    intents: list[Format3Intent],
) -> dict[int, dict[str, Any]]:
    """Synthesize the "mod records" dict for the existing semantic
    engine pipeline.

    Returns ONLY records that an intent successfully modified — mirroring
    what the differ expects from a real mod (a mod's PABGB only contains
    records the mod authored values for; vanilla-equal records are
    absent from the diff input).

    Out-of-band intents are dropped silently here. The upstream
    ``validate_intents`` call has already classified them and surfaced
    reasons through ``Format3Validation.skipped``.
    """
    out: dict[int, dict[str, Any]] = {}
    for intent in intents:
        # Phase 1 only writes 'set'. Other ops would change the record
        # shape (add_entry, remove) or compose values (append) — neither
        # belongs at this layer.
        if intent.op not in _SUPPORTED_OPS:
            continue
        if intent.key not in vanilla_records:
            continue
        vanilla_rec = vanilla_records[intent.key]
        if intent.field not in vanilla_rec:
            # Don't invent fields — the differ would treat a phantom
            # field as a real diff, and the rebuilder would have no
            # schema slot for it.
            continue
        if intent.key not in out:
            out[intent.key] = dict(vanilla_rec)  # shallow copy
        out[intent.key][intent.field] = intent.new
    return out


# ── Apply (binary level) ────────────────────────────────────────────


def _entry_payload_offset(body: bytes, entry_offset: int,
                          key_size: int) -> int | None:
    """Return the absolute byte offset where the payload starts
    inside the entry at ``entry_offset``.

    Entry header is ``[entry_id of key_size bytes] + [u32 name_len]
    + name UTF-8 + 0x00``. The entry_id width must match the
    PABGH index ``key_size`` (u16 for storeinfo / inventory style
    tables, u32 for dropsetinfo / iteminfo style tables) — read
    the wrong width and name_len comes out garbage, the bounds
    check trips, and we end up writing at the wrong byte offset.
    """
    eid_size = 2 if key_size == 2 else 4
    head_size = eid_size + 4
    if entry_offset + head_size > len(body):
        return None
    name_len = struct.unpack_from("<I", body, entry_offset + eid_size)[0]
    if name_len > 500 or entry_offset + head_size + name_len > len(body):
        return None
    name_end = entry_offset + head_size + name_len
    # Single byte null terminator after the name
    if name_end < len(body) and body[name_end] == 0:
        return name_end + 1
    return name_end


def _field_offset_in_payload(
    schema, target_field: str
) -> tuple[int, "FieldSpec"] | None:
    """Walk the schema's flat fields up to ``target_field``, summing
    their stream sizes. Returns ``(offset_in_payload, spec)`` or
    None if the field doesn't exist or any preceding field has
    unknown layout (which would invalidate the offset).

    Static-only walker — returns None as soon as any preceding field
    is variable-length (stream_size=0). The validator uses
    :func:`_field_walker_reachable` for the relaxed Path B check.
    """
    offset = 0
    for spec in schema.fields:
        if spec.name == target_field:
            return offset, spec
        if not spec.stream_size:
            # Variable-length / unknown field before our target
            # invalidates the static byte offset.
            return None
        offset += spec.stream_size
    return None


def _field_walker_reachable(schema, target_field: str) -> bool:
    """Return True when the runtime byte walker can reach ``target_field``
    at apply time. Path B added: a preceding field with a known
    ``type_descriptor`` counts as walkable even when ``stream_size=0``.

    The validator uses this to surface "supported" for fields like
    ``_cooltime`` whose static offset can't be summed but whose
    runtime offset is computable from the typed schema + body bytes
    (handled by ``format3_apply._consume_field_bytes``).

    Accepts both the raw mod-naming form (``cooltime``) and the
    underscore-prefixed CDUMM-internal form (``_cooltime``) — falls
    back to the prefixed variant if the unprefixed one isn't found.
    """
    from cdumm.semantic.pabgb_types import is_known_type
    # Build a candidate list: try the requested name first, then the
    # underscore-prefixed variant (mod-naming → schema-naming).
    candidates = [target_field]
    if not target_field.startswith("_"):
        candidates.append(f"_{target_field}")
    for spec in schema.fields:
        if spec.name in candidates:
            return True
        if spec.stream_size:
            continue
        if spec.type_descriptor and is_known_type(spec.type_descriptor):
            continue
        # Truly unknown — neither a fixed size nor a walker-known type.
        return False
    return False


def _pack_value(value, spec) -> bytes | None:
    """Pack a Python value into the field's binary format.

    Returns the bytes to write, or None if the value can't fit
    or the field doesn't have a known struct format.
    """
    if not spec.struct_fmt:
        return None
    try:
        return struct.pack(f"<{spec.struct_fmt}", value)
    except struct.error:
        # Out-of-range, wrong type, etc. Caller's job to refuse
        # rather than corrupting bytes.
        return None


def _raw_entries(table_name: str, body: bytes, header: bytes
                 ) -> dict[int, bytes]:
    """``{record_key: raw entry bytes}`` using the sorted PABGH offsets.

    A small local copy of the record-slicing logic so the clone writer
    stays self-contained (doesn't depend on a parser helper that isn't
    present on every branch).
    """
    _ks, offsets = parse_pabgh_index(header, table_name)
    if not offsets:
        return {}
    ordered = sorted(offsets.items(), key=lambda kv: kv[1])
    out: dict[int, bytes] = {}
    for i, (k, off) in enumerate(ordered):
        end = ordered[i + 1][1] if i + 1 < len(ordered) else len(body)
        if off < len(body):
            out[k] = bytes(body)[off:end]
    return out


def _gear_stats_available() -> bool:
    """Whether the gear-stat editing module is present in this build. It
    ships with the gear-stats feature; guarding on it keeps clone's
    gear_stat support from breaking builds where that feature isn't
    merged yet (so this file stays independent of it)."""
    try:
        import cdumm.engine.gear_stats  # noqa: F401
        return True
    except Exception:
        return False


def _apply_gear_patches_to_new_record(
    table_name: str, new_body: bytes, new_header: bytes,
    new_offset: int, gear_patches: list[dict],
) -> bytes | None:
    """Apply ``gear_stat[...]`` patches to the freshly-cloned record (the
    last record, at ``new_offset``).

    Each patch is a byte-exact **same-width** i64 overwrite located
    structurally in the record's opaque equipment tail — the same
    mechanism as a gear_stat SET on an existing item, verified byte-exact
    on the live iteminfo table. A stat the clone doesn't carry is a clean
    no-op. Returns the new body, or ``None`` if an edit somehow changed
    the record length (a same-width overwrite never should)."""
    try:
        from cdumm.engine import gear_stats as _gs
    except Exception:
        # gear-stat editing not in this build -> leave the clone as-is
        # (validate already gates gear_stat patches on availability).
        return bytes(new_body)
    all_recs = _raw_entries(table_name, new_body, new_header)
    if not all_recs:
        return None
    whitelist = _gs.build_stat_whitelist(list(all_recs.values()))
    rec = bytes(new_body)[new_offset:]   # the appended clone
    located = _gs.locate_gear_stats(rec, whitelist)
    edited = rec
    for p in gear_patches:
        idx = _gs.resolve_gear_stat_index(str(p["field"]), located)
        if idx is None:
            continue   # clone doesn't carry this stat -> clean no-op
        try:
            nv = int(p["new"])
        except (TypeError, ValueError):
            continue
        edited = _gs.apply_stat_edit(
            edited, located[idx].value_offset, nv)
        located = _gs.locate_gear_stats(edited, whitelist)
    if len(edited) != len(rec):
        return None   # same-width overwrite must not change length
    return bytes(new_body)[:new_offset] + edited


def apply_clone_to_pabgb_bytes(
    table_name: str,
    body: bytes,
    header: bytes,
    clone: dict,
) -> tuple[bytes, bytes] | None:
    """Clone one record to a new key + name and apply field patches.

    Community-standard ``clone_record``: deep-copy the source record's raw
    bytes, give the copy ``new_key`` (rewriting the entry-header id and the
    ``.pabgh`` index key) and an optional ``new_name``, append it to the
    end of the table, then apply ``patches`` (a list of ``{field, new}``
    sets) to the copy.

    Returns ``(new_body, new_header)`` or ``None`` when the clone can't be
    done safely. Corruption is impossible by construction + a mandatory
    parse-back self-check:

      * append-only — every existing record's bytes and ``.pabgh`` offset
        are preserved untouched (verified: ``new_body`` starts with ``body``
        and the rebuilt index equals the old one plus the new entry);
      * the rebuilt table is re-decoded and the new record verified to be a
        faithful copy of the source (equal on every non-patched field).

    Any failure — bad key, key collision, unhandled ``.pabgh`` width, a
    self-check miss — returns ``None`` so the caller emits no change.
    """
    tn = _table_name_from_target(table_name)
    schema = get_schema(tn)
    if schema is None:
        return None

    source_key = clone.get("source_key")
    new_key = clone.get("new_key")
    if isinstance(source_key, bool) or not isinstance(source_key, int):
        return None
    if isinstance(new_key, bool) or not isinstance(new_key, int):
        return None

    key_size, offsets = parse_pabgh_index(header, tn)
    if not offsets or key_size not in (2, 4) or _refuses_206(header, tn):
        return None
    if source_key not in offsets:
        return None
    if new_key in offsets:
        return None  # collision — refuse rather than overwrite
    if new_key < 0 or new_key >= (1 << (key_size * 8)):
        return None  # doesn't fit the index key width

    count = len(offsets)
    count_size = len(header) - count * (key_size + 4)
    if count_size not in (2, 4):
        return None  # .pabgh isn't the plain [count][key,offset]* shape

    src = _raw_entries(tn, body, header).get(source_key)
    if not src:
        return None

    # Entry layout: [entry_id(eid_size)][name_len u32][name][0x00][payload]
    eid_size = 2 if key_size == 2 else 4
    if len(src) < eid_size + 4:
        return None
    name_len = struct.unpack_from("<I", src, eid_size)[0]
    name_start = eid_size + 4
    name_end = name_start + name_len
    if name_end >= len(src) or src[name_end] != 0:
        return None  # malformed / no null terminator where expected
    payload = src[name_end + 1:]

    new_name = clone.get("new_name")
    if new_name is None:
        name_bytes = src[name_start:name_end]
    elif isinstance(new_name, str):
        name_bytes = new_name.encode("utf-8")
    else:
        return None

    new_entry = (
        new_key.to_bytes(eid_size, "little")
        + struct.pack("<I", len(name_bytes))
        + name_bytes + b"\x00" + payload
    )
    new_offset = len(body)
    new_body = bytes(body) + new_entry

    # Append (new_key, new_offset) to the index; existing bytes preserved.
    count_fmt = "<I" if count_size == 4 else "<H"
    new_header = (
        struct.pack(count_fmt, count + 1)
        + bytes(header)[count_size:]
        + new_key.to_bytes(key_size, "little")
        + struct.pack("<I", new_offset)
    )

    # Apply patches to the fresh record. Scalar fields go through the
    # trusted set writer; gear_stat[...] fields are byte-exact same-width
    # i64 overwrites located structurally in the record's opaque tail
    # (only the freshly-appended clone is touched — it's the last record).
    patches = [p for p in (clone.get("patches") or [])
               if isinstance(p, dict) and "field" in p and "new" in p]
    try:
        entry_name = name_bytes.decode("utf-8")
    except UnicodeDecodeError:
        entry_name = ""
    scalar_patches = [
        p for p in patches
        if not str(p["field"]).startswith("gear_stat[")]
    gear_patches = [
        p for p in patches
        if str(p["field"]).startswith("gear_stat[")]
    if scalar_patches:
        patch_intents = [
            Format3Intent(entry=entry_name, key=new_key,
                          field=str(p["field"]), op="set", new=p["new"])
            for p in scalar_patches
        ]
        new_body = apply_intents_to_pabgb_bytes(
            tn, new_body, new_header, patch_intents)
    if gear_patches:
        edited = _apply_gear_patches_to_new_record(
            tn, new_body, new_header, new_offset, gear_patches)
        if edited is None:
            return None
        new_body = edited

    # ── Self-check: corruption-proof gate ──────────────────────────
    # 1. Append-only: original body prefix untouched.
    if new_body[:len(body)] != body:
        return None
    # 2. Index integrity: rebuilt index == old index + the new entry.
    ks2, offs2 = parse_pabgh_index(new_header, tn)
    if ks2 != key_size:
        return None
    expected = dict(offsets)
    expected[new_key] = new_offset
    if offs2 != expected:
        return None
    # 3. Faithful copy: decode both and compare the new record to the
    #    source on every non-metadata, non-patched field.
    field_specs = {f.name: f for f in schema.fields}
    patched_names = set()
    for p in patches:
        if isinstance(p, dict) and "field" in p:
            r = _resolve_schema_field_name(str(p["field"]), field_specs)
            if r:
                patched_names.add(r)
    old_records = parse_records(tn, body, header)
    new_records = parse_records(tn, new_body, new_header)
    if new_key not in new_records or source_key not in old_records:
        return None
    src_rec = old_records[source_key]
    new_rec = new_records[new_key]
    _meta = {"_key", "_entry_id", "_name"}
    for fname, val in src_rec.items():
        if fname in _meta or fname in patched_names:
            continue
        if new_rec.get(fname) != val:
            return None
    # 4. Every original record still decodes byte-identically.
    old_raw = _raw_entries(tn, body, header)
    new_raw = _raw_entries(tn, new_body, new_header)
    for k, rb in old_raw.items():
        if new_raw.get(k) != rb:
            return None

    return new_body, new_header


def apply_delete_to_pabgb_bytes(
    table_name: str,
    body: bytes,
    header: bytes,
    key: int,
) -> tuple[bytes, bytes] | None:
    """Delete record ``key`` from a table -> ``(new_body, new_header)``
    or ``None`` when it can't be done safely.

    Rebuilds the body from the surviving entries (in body order) and the
    ``.pabgh`` index in its original file order with remapped offsets.
    Parse-back self-checked: the deleted key is gone, every surviving
    record decodes byte-identically, the index key set matches, and the
    body shrank by exactly the removed entry's size. Any failure returns
    ``None`` so the caller emits no change.

    (Byte-safety only: removing a record other tables reference is the
    modder's concern, same as any mod — this guarantees the table stays
    well-formed, not that the game likes it.)
    """
    tn = _table_name_from_target(table_name)
    if get_schema(tn) is None:
        return None
    if isinstance(key, bool) or not isinstance(key, int):
        return None
    key_size, offsets = parse_pabgh_index(header, tn)
    if not offsets or key_size not in (2, 4) or _refuses_206(header, tn):
        return None
    if key not in offsets:
        return None
    count = len(offsets)
    count_size = len(header) - count * (key_size + 4)
    if count_size not in (2, 4):
        return None
    raws = _raw_entries(tn, body, header)
    if key not in raws:
        return None

    ordered = sorted(offsets.items(), key=lambda kv: kv[1])
    new_body = bytearray()
    oldoff_to_newoff: dict[int, int] = {}
    for k, off in ordered:
        if k == key:
            continue
        oldoff_to_newoff[off] = len(new_body)
        new_body += raws[k]

    count_fmt = "<I" if count_size == 4 else "<H"
    idx = bytearray(struct.pack(count_fmt, count - 1))
    for k, off in offsets.items():  # preserve original index file order
        if k == key:
            continue
        idx += k.to_bytes(key_size, "little")
        idx += struct.pack("<I", oldoff_to_newoff[off])
    new_body = bytes(new_body)
    new_header = bytes(idx)

    # ── Self-check ──
    ks2, offs2 = parse_pabgh_index(new_header, tn)
    if ks2 != key_size:
        return None
    survivors = {k for k in offsets if k != key}
    if set(offs2) != survivors:
        return None
    old_records = parse_records(tn, body, header)
    new_records = parse_records(tn, new_body, new_header)
    if key in new_records:
        return None
    for k in survivors:
        if new_records.get(k) != old_records.get(k):
            return None
    new_raw = _raw_entries(tn, new_body, new_header)
    for k in survivors:
        if new_raw.get(k) != raws.get(k):
            return None
    if len(new_body) != len(body) - len(raws[key]):
        return None
    return new_body, new_header


def apply_intents_to_pabgb_bytes(
    table_name: str,
    vanilla_body: bytes,
    vanilla_header: bytes,
    intents: list[Format3Intent],
) -> bytes:
    """Apply each supported intent directly to ``vanilla_body``,
    returning the modified bytes.

    Phase 1 supports flat fixed-width fields only. An intent is
    silently ignored when:

      * the table has no schema, or
      * the intent's key isn't in the PABGH index, or
      * the intent's op is not 'set', or
      * the intent's field isn't a known fixed-width schema field
        with no preceding variable-length field, or
      * the value won't fit in the field's binary format.

    Use ``validate_intents`` upstream to surface skip reasons to
    the user — this writer is the apply step for already-validated
    intents and won't itself produce diagnostics.
    """
    if not has_schema(table_name):
        return vanilla_body

    schema = get_schema(table_name)
    key_size, offsets = parse_pabgh_index(vanilla_header, table_name)
    if not offsets or _refuses_206(vanilla_header, table_name):
        return vanilla_body
    # parse_pabgh_index derives key_size from arithmetic on the
    # header layout — it can yield 1, 3, 5, 6, 7, 8 from a
    # truncated or malformed header. The entry-header parser only
    # handles u16 (2) and u32 (4) widths. Refuse the apply for
    # anything else; silently misaligning every payload is worse
    # than not applying.
    if key_size not in (2, 4):
        logger.warning(
            "Format 3 apply on '%s' refused: unsupported PABGH "
            "key_size=%d (only 2 or 4 are handled)",
            table_name, key_size)
        return vanilla_body

    body = bytearray(vanilla_body)
    field_specs = {f.name: f for f in schema.fields}
    fs_entries = load_field_schema(table_name)
    unvouched: list[str] = []

    # Compute (start, end) bounds per record so the TID search has
    # an upper limit and won't match the next entry's bytes.
    sorted_offs = sorted(offsets.items(), key=lambda kv: kv[1])
    entry_bounds: dict[int, tuple[int, int]] = {}
    for idx, (k, off) in enumerate(sorted_offs):
        end = (sorted_offs[idx + 1][1]
               if idx + 1 < len(sorted_offs) else len(body))
        entry_bounds[k] = (off, end)

    for intent in intents:
        if intent.op not in _SUPPORTED_OPS:
            continue
        if intent.key not in entry_bounds:
            continue

        entry_off, entry_end = entry_bounds[intent.key]
        payload_off = _entry_payload_offset(body, entry_off, key_size)
        if payload_off is None:
            continue

        # Try community field_schema first (TID or rel_offset).
        fs_entry = fs_entries.get(intent.field)
        if fs_entry is not None:
            written = _apply_via_field_schema(
                body, fs_entry, payload_off, entry_end, intent.new)
            if written:
                continue
            # field_schema entry was present but write failed (TID
            # not found, value out of range, etc.). Don't fall back
            # to PABGB schema — the author meant the field_schema
            # path; falling back would silently target a different
            # field.
            continue

        # Fall back to PABGB schema for direct field-name match.
        if intent.field not in field_specs:
            continue
        # The gate format3_apply._resolve_write_pos applies: never place a
        # field the schema doesn't vouch for. Record-op mods send their
        # other set intents, and clone patches, through here.
        if not vouches_for(schema, intent.field):
            unvouched.append(intent.field)
            continue
        located = _field_offset_in_payload(schema, intent.field)
        if located is None:
            continue
        rel_off, spec = located
        abs_off = payload_off + rel_off

        packed = _pack_value(intent.new, spec)
        if packed is None or len(packed) != spec.stream_size:
            continue
        # Bound to THIS entry's end, not the whole body. Real game
        # entries are sometimes truncated when trailing fields hold
        # default values, so a schema-computed offset can validly
        # land past the entry's own end. Without this check, the
        # write spills into the next entry's bytes.
        if abs_off + spec.stream_size > entry_end:
            continue

        body[abs_off:abs_off + spec.stream_size] = packed

    if unvouched:
        logger.warning(
            "Format 3 apply on '%s': %d set intent(s) refused, because "
            "the schema doesn't vouch for their fields' positions (%s); "
            "nothing was written for them.", table_name, len(unvouched),
            ", ".join(sorted(set(unvouched))[:8]))
    return bytes(body)


# ── field_schema apply helpers ──────────────────────────────────────


def _apply_via_field_schema(
    body: bytearray, entry: FieldSchemaEntry,
    payload_off: int, entry_end: int, new_value
) -> bool:
    """Try writing ``new_value`` using a field_schema entry.

    Returns True on a successful write, False if the entry can't
    be applied (TID missing, value out of range, write would
    overflow entry bounds). The data_type was validated at load
    time so the dtype lookup here is guaranteed to hit, but check
    defensively in case someone constructed a FieldSchemaEntry
    by hand without going through the loader.
    """
    fmt_size = DTYPE_TABLE.get(entry.data_type.lower())
    if fmt_size is None:
        return False
    fmt, size = fmt_size

    # locate_field uses [blob_start, blob_end) — payload is the
    # entry's blob from JMM's perspective.
    abs_off = locate_field(
        bytes(body), payload_off, entry_end, entry)
    if abs_off is None:
        return False
    if abs_off + size > entry_end:
        return False

    try:
        packed = struct.pack(f"<{fmt}", new_value)
    except struct.error:
        return False

    body[abs_off:abs_off + size] = packed
    return True
