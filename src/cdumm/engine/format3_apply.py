"""Format 3 → v2 expansion for the apply pipeline (Phase 4 / Option B).

CDUMM's existing v2 mount-time apply path runs through
``aggregate_json_mods_into_synthetic_patches`` in apply_engine.py.
That function builds an ``aggregated[game_file] -> list[change]``
dict from every enabled v2 mod's stored JSON. Format 3 mods don't
have ``patches`` keys, so they contribute nothing through that
path, even though Phase 1-3's writer can resolve their intents
into the same shape of byte changes.

This module bridges the gap. ``expand_format3_into_aggregated()``
reads each enabled mod whose ``json_source`` points at a Format 3
file, extracts vanilla bytes for the target ``.pabgb``, resolves
each supported intent into a v2-style change dict
(``{entry, rel_offset, original, patched}``), and APPENDS the
results to the same ``aggregated`` dict.

Design invariants:

  * Existing v2 entries in ``aggregated`` are never modified , 
    only appended to.
  * Mods with no resolvable intents do NOT create empty
    ``aggregated[game_file] = []`` entries.
  * Vanilla extraction failures, malformed JSON, and unsupported
    PABGH key_sizes log at warning and skip that mod, never
    raising, the apply pipeline must always complete.
  * key_size guard mirrors apply_intents_to_pabgb_bytes (only 2
    or 4 are supported; anything else means a malformed header
    or a table layout we don't know).

Single-line wire-up in apply_engine.py is the next commit.
"""
from __future__ import annotations

import logging
import re
import struct
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, NamedTuple

from cdumm.archive.table_ext import (
    header_path_for, is_body_path, is_header_path, is_table_path,
    strip_body_ext, strip_table_ext, to_legacy_name,
)

# The writer's field-name resolver, shared on purpose: a `match` key must
# accept exactly the spellings a `field` key accepts, and copying the rule
# would let the two drift apart silently.
from cdumm.engine.iteminfo_writer import _resolve_field_name
from cdumm.engine import apply_progress, format3_206
from cdumm.engine.field_schema import (
    DTYPE_TABLE,
    load_field_schema,
    locate_field,
)
from cdumm.engine.format3_handler import (
    Format3Intent,
    _snake_to_camel,
    _table_name_from_target,
    NotFormat3Error,
    parse_format3_mod_targets,
    validate_intents,
)
from cdumm.engine.json_patch_handler import own_signature
from cdumm.semantic.parser import (
    get_schema,
    has_schema,
    identify_table_from_path,
    parse_pabgh_index,
    parse_records,
    vouches_for,
)
from cdumm.semantic.record_header import (
    KEY_ORDINAL,
    NAME_FIRST,
    header_end,
    looks_key_ordinal,
    writer_refusal,
)

logger = logging.getLogger(__name__)


VanillaExtractor = Callable[[str], "tuple[bytes, bytes] | None"]
"""Callable that takes a game_file path and returns (body, header)
bytes for the vanilla version of that file, or None if the file
can't be extracted. apply_engine wires this to its existing
``_get_vanilla_entry_content`` + ``_extract_sibling_entry`` helpers."""


# ── 'match' selector expansion ───────────────────────────────────────
#
# A Format 3 intent may carry a ``match`` selector instead of a single
# ``entry``/``key``: ``{"match": {field: value, ...}, "field": F,
# "new": N}`` targets *every* record whose fields all equal the given
# values (AND across conditions). We resolve that here, at apply time,
# once the table's vanilla bytes are in hand: decode the table with the
# same ``parse_records`` the diff/apply pipeline already uses, find the
# matching record keys, and emit one ordinary per-record ``set`` intent
# for each. Those flow through the existing, already-trusted writer path
# (and its verified-field write gate) — so ``match`` adds no new
# byte-writing code and cannot introduce a new corruption path. Matching
# is gated in ``validate_intents`` to verified (or metadata) fields, so
# we only ever compare against trustworthy decoded values.


_MISSING = object()
"""Distinguishes "no such field" from a field whose value really is
``None``. Matching treats both as no-match, but the traversal below must
not confuse "the key isn't there" with "the key holds None"."""


def _lookup_one(d: dict, name: str):
    """One path segment: ``d``'s value for ``name``. ``_MISSING`` if the
    segment isn't present under any accepted spelling.

    A ``match`` key must accept exactly the spellings the ``field`` key
    accepts, or a mod half-works: the same name resolves for the write but
    not for the selector, so the intent applies to nothing and reports no
    error. So this bridges *both* directions:

      * snake_case mod name -> camelCase record field, and
      * camelCase mod name -> snake_case record field,

    the second by delegating to the writer's ``_resolve_field_name``. That
    is deliberately the *same function* the writer uses rather than a copy,
    so the two can't drift -- it also carries the separator-insensitive
    fallback (``_equipAbleHash`` -> ``equipable_hash``, GitHub #191), which
    only accepts an unambiguous single match and so never silently picks
    the wrong field.
    """
    if name in d:
        return d[name]
    # snake_case mod name -> camelCase record field.
    cand = [f"_{name}"]
    if "_" in name:
        camel = _snake_to_camel(name)
        if camel != name:
            cand += [camel, f"_{camel}"]
    for n in cand:
        if n in d:
            return d[n]
    # camelCase mod name -> snake_case record field. The writer's resolver
    # only takes this branch for underscore-prefixed names, so normalise to
    # that shape; a bare `equipTypeInfo` then resolves like `_equipTypeInfo`.
    key = _resolve_field_name(f"_{name.lstrip('_')}", d)
    if key is not None:
        return d[key]
    return _MISSING


def _lookup_record_field(rec: dict, field: str):
    """Return ``rec``'s value for ``field``. Returns ``None`` when the
    field isn't present.

    ``field`` may be a dotted path into nested structs and lists:

        drop_default_data.use_socket
        drop_default_data.add_socket_material_item_list.0.item
        enchant_data_list.0.level

    Each segment is resolved with the same four name shapes the rest of
    the matcher uses, so nested fields behave exactly like flat ones (that
    means snake_case in the mod resolving a camelCase record field, but
    not the reverse -- same limitation flat fields already have).
    A segment applied to a list must be an integer index (negatives count
    from the end); anything else is a miss.

    There is deliberately **no** "any element" list traversal. It would be
    ambiguous against ``_match_value_equals``, where a list on the record
    side already means "match this list exactly" — so
    ``some_list.field == 5`` could mean "any element has field 5" or "the
    extracted values equal 5", and silently picking one would make a mod
    select records its author never intended. Index explicitly.
    """
    # A flat field wins outright, so a field whose real name happens to
    # contain a dot still resolves before we try to read it as a path.
    got = _lookup_one(rec, field)
    if got is not _MISSING:
        return got
    if "." not in field:
        return None

    # Accept the same DMM-dialect nested spellings the WRITER accepts.
    # Without this a mod can name sharpness_data.stat_data.stat_list_static
    # in `field` and have it resolve, while the identical spelling in
    # `match` resolves to None -- so the intent selects nothing, writes
    # nothing, and reports no error. That is precisely the half-working
    # asymmetry this module's _match_field_name docstring exists to
    # prevent, arriving through the nested path instead of the flat name.
    # Same function the writer uses, so the two cannot drift apart.
    from cdumm.engine.iteminfo_writer import _canonical_nested_path
    canonical = _canonical_nested_path(field)
    if canonical != field:
        got = _lookup_record_field(rec, canonical)
        if got is not None:
            return got

    cur: object = rec
    for seg in field.split("."):
        if isinstance(cur, dict):
            cur = _lookup_one(cur, seg)
            if cur is _MISSING:
                return None
        elif isinstance(cur, (list, tuple)):
            body = seg[1:] if seg.startswith("-") else seg
            if not body.isdigit():
                return None
            idx = int(seg)
            if not -len(cur) <= idx < len(cur):
                return None
            cur = cur[idx]
        else:
            # A scalar with path left to walk: the path is wrong for this
            # record's shape.
            return None
    return cur


def _match_value_equals(got, want) -> bool:
    """Type-tolerant equality between a decoded record value ``got`` and
    a mod-authored JSON value ``want`` (e.g. JSON ``5`` vs decoded int,
    or JSON ``"5"`` vs decoded ``5``).

    A list/tuple on the mod side means **any-of** (SQL ``IN``): the record
    matches when its value equals any one candidate. That lets a single
    intent target a whole family of records — pinapana's Crazy ExtraSockets
    (GitHub #272) selects 63 ``equip_type_info`` values in one intent
    instead of 63 separate intents.

    When the record's own value is *itself* a list, a list on the mod side
    keeps exact-equality semantics instead, so a genuinely list-valued
    field can still be matched whole and the two meanings never collide.
    """
    if got is None:
        return False
    # DMM Mod Builder emits operator objects for match conditions; the one it
    # uses is ``{"$in": [...]}`` (any-of), e.g. ``{"key": {"$in": [1, 4, 6]}}``.
    # Treat it exactly like the bare-list any-of below.
    if isinstance(want, dict) and len(want) == 1 and "$in" in want:
        cands = want["$in"]
        if isinstance(cands, (list, tuple)):
            return any(_match_value_equals(got, w) for w in cands)
        return _match_value_equals(got, cands)
    if isinstance(want, (list, tuple)) and not isinstance(got, (list, tuple)):
        return any(_match_value_equals(got, w) for w in want)
    if got == want:
        return True
    # numeric tolerance (int vs float), excluding bool surprises.
    if (isinstance(got, (int, float)) and not isinstance(got, bool)
            and isinstance(want, (int, float)) and not isinstance(want, bool)):
        if isinstance(got, int) and isinstance(want, int):
            return False        # as floats, two 64-bit keys can look alike
        try:
            return float(got) == float(want)
        except (TypeError, ValueError, OverflowError):
            return False
    # string-form tolerance ("5" == 5).
    if isinstance(want, str) and not isinstance(got, str):
        return str(got) == want
    return False


# DMM Mod Builder names the record-identity match fields ``key`` and
# ``string_key``; CDUMM's decoded records carry them as ``_key`` and ``_name``.
# Alias them so a DMM selector like ``{"string_key": "Riding_Dragon_1"}`` or
# ``{"key": {"$in": [1, 4, 6]}}`` resolves against the record metadata.
_DMM_MATCH_FIELD_ALIASES = {"key": "_key", "string_key": "_name"}
_MATCH_META = ("_name", "_key", "_entry_id")


def _match_record_keys(records: dict, match: dict) -> list:
    """Keys of every record in ``records`` whose fields all satisfy the
    ``match`` conditions (AND). Preserves ``records`` iteration order.
    An empty ``match`` matches every record (all([]) is True)."""
    def _read(key, rec, mf):
        amf = _DMM_MATCH_FIELD_ALIASES.get(mf, mf)
        if amf == "_key":
            # the record id is the dict key; some decoders also stamp _key.
            return rec.get("_key", key)
        if amf in _MATCH_META:
            return rec.get(amf)
        return _lookup_record_field(rec, mf)

    out = []
    for key, rec in records.items():
        if all(_match_value_equals(_read(key, rec, mf), mv)
               for mf, mv in match.items()):
            out.append(key)
    return out


def _decode_iteminfo_for_match(body: bytes, header: bytes) -> dict:
    """Decode iteminfo with the *native* parser, in ``parse_records``'
    ``{key: {field: value, _key, _name}}`` shape.

    The generic ``parse_records`` walker only reaches ~5 iteminfo fields
    before it stops, so a ``match`` on anything past them — including
    ``equip_type_info`` and everything nested under ``drop_default_data``,
    which is exactly what the socket mods select on (GitHub #272) — sees
    ``None`` and quietly matches nothing. The native parser decodes all
    116, so route iteminfo through it.

    Returns ``{}`` on any failure, so the caller falls back to the
    generic walker rather than losing the match entirely.
    """
    from cdumm.engine.iteminfo_native_parser import (
        detect_iteminfo_layout, parse_iteminfo_from_bytes,
    )
    # The native parser reads every record key first; a game 2.06 table
    # isn't framed that way.
    if looks_key_ordinal(header):
        return {}
    _key_size, off = parse_pabgh_index(header, "iteminfo")
    if not off:
        return {}
    starts = sorted(off.values())
    fields = detect_iteminfo_layout(body, starts)
    items = parse_iteminfo_from_bytes(body, starts, fields=fields)

    records: dict[int, dict] = {}
    for it in items:
        # Records the layout couldn't decode are carried opaque (all
        # fields dropped). Matching on them would compare against
        # nothing and silently select nothing, so leave them out and let
        # the caller's fallback decide — never guess.
        if it.get("_opaque_record"):
            continue
        key = it.get("key")
        if key is None:
            continue
        rec = dict(it)
        rec["_key"] = key
        rec["_name"] = it.get("string_key", "")
        records[key] = rec
    return records


def _iteminfo_layout_roots(body: bytes, header: bytes) -> frozenset | None:
    """Top-level field names of the iteminfo layout THIS game actually runs.

    ``None`` if the layout can't be resolved -- callers must fail open, since
    this is a safety net and not a gate.
    """
    from cdumm.engine.iteminfo_native_parser import detect_iteminfo_layout
    try:
        if looks_key_ordinal(header):
            return None
        _key_size, off = parse_pabgh_index(header, "iteminfo")
        if not off:
            return None
        fields = detect_iteminfo_layout(body, sorted(off.values()))
        if not fields:
            return None
        return frozenset(f[0] for f in fields)
    except Exception:  # noqa: BLE001 - never break apply over a guard
        logger.exception("iteminfo: could not resolve the layout's fields")
        return None


def drop_intents_the_layout_cannot_carry(
    target: str, intents: list, body: bytes, header: bytes,
) -> tuple[list, list]:
    """Refuse iteminfo nested paths the DETECTED layout can't address.

    The validator accepts a nested path when its root exists in ANY layout
    CDUMM knows (#259 removed the hardcoded allowlist that was refusing
    ``price_list[0].price.price`` and every gear-stat path -- that rule is
    right and stays). But "any layout CDUMM knows" includes layouts the
    installed game is not running. CDUMM's CD 1.13 layout does not expose
    ``prefab_data_list`` / ``gimmick_visual_prefab_data_list``, so
    ``prefab_data_list[0].tribe_gender_list`` validates clean, resolves to
    nothing, and the mod silently changes nothing (#285).

    Careful: this says the *decoder* can't address the field, NOT that the
    game record lacks it. Every 1.13 record carries 76-139 bytes of tail
    the layout never interprets (they round-trip because they're preserved
    opaquely as ``_tail_slack``, which is exactly why the byte-exact
    round-trip did not catch this). The prefab data is very likely in
    there. Until it's decoded, refusing honestly is the correct behaviour
    -- but do not tell users the field is gone.

    So the check has to happen HERE -- the apply path is the only place the
    game's own bytes are in hand. Scoping to the DETECTED layout, rather than
    the newest one CDUMM knows, is what keeps this from becoming a false
    refusal on a game version that really does carry the field.

    Returns ``(kept, dropped)`` where ``dropped`` is ``[(intent, why), ...]``.
    """
    bare = _table_name_from_target(target)
    bare = bare.replace("\\", "/").rsplit("/", 1)[-1].split(".", 1)[0]
    if bare != "iteminfo":
        return list(intents), []

    roots = _iteminfo_layout_roots(body, header)
    if roots is None:
        return list(intents), []

    kept: list = []
    dropped: list = []
    for intent in intents:
        field = getattr(intent, "field", "") or ""
        if not ("." in field or "[" in field):
            kept.append(intent)
            continue
        root = field.split(".", 1)[0].split("[", 1)[0]
        if root in roots:
            kept.append(intent)
            continue
        dropped.append((
            intent,
            f"CDUMM cannot write '{root}' on this build of Crimson Desert: "
            f"its decoder for this game version does not expose that field, "
            f"so applying the intent would change nothing. Refused rather "
            f"than reported as applied. (GitHub #285)"))
    return kept, dropped


def _decode_records_for_match(
    table_name: str, body: bytes, header: bytes,
) -> dict:
    """Decode a table for ``match`` resolution, preferring the richest
    decoder available for it.

    ``table_name`` arrives from ``_table_name_from_target``, which only
    strips the extension -- so a path-shaped target yields
    ``gamedata/binary__/client/bin/iteminfo``, not ``iteminfo``. Take the
    basename before deciding how to decode it. (``identify_table_from_path``
    is no use here: it wants the extension that was already stripped.) The
    original string is still what gets handed to ``parse_records``, so
    nothing about the generic path changes.
    """
    bare = table_name.replace("\\", "/").rsplit("/", 1)[-1].split(".", 1)[0]
    if bare == "iteminfo":
        try:
            records = _decode_iteminfo_for_match(body, header)
        except Exception:  # noqa: BLE001 - never break apply on a decode
            logger.warning(
                "Format 3 match: native iteminfo decode failed; falling "
                "back to the generic walker (matches on fields past the "
                "first few will find nothing).", exc_info=True)
        else:
            if records:
                logger.info(
                    "Format 3 match: decoded %d iteminfo records natively "
                    "(%d fields available to match on).",
                    len(records), len(next(iter(records.values()))))
                return records
    return parse_records(table_name, body, header)


def _expand_match_intents(
    target: str,
    vanilla_body: bytes,
    vanilla_header: bytes,
    intents: list[Format3Intent],
) -> list[Format3Intent]:
    """Replace each ``match`` intent in ``intents`` with concrete
    per-record ``set`` intents; pass non-match intents through unchanged.

    Decodes the target table once (natively for iteminfo, else via
    ``parse_records``) and, for each ``match`` intent, emits one
    ``Format3Intent`` per matched record carrying that record's real
    ``_name``/``_key`` so the existing writer resolves it exactly like a
    hand-authored single-record intent.
    """
    # ``getattr`` guard: some intent stand-ins (and any future
    # lightweight intent type) may not carry a ``match`` attribute at
    # all — those are, by definition, not match selectors.
    if not any(getattr(i, "match", None) is not None for i in intents):
        return list(intents)

    table_name = _table_name_from_target(target)
    try:
        records = _decode_records_for_match(
            table_name, vanilla_body, vanilla_header)
    except Exception:  # noqa: BLE001 - decode must never break apply
        logger.warning(
            "Format 3 match: could not decode %s to resolve a match "
            "selector; those intents produce 0 changes.", target,
            exc_info=True)
        records = {}

    out: list[Format3Intent] = []
    for intent in intents:
        match = getattr(intent, "match", None)
        if match is None:
            out.append(intent)
            continue
        matched = _match_record_keys(records, match) if records else []
        for key in matched:
            rec = records[key]
            out.append(Format3Intent(
                entry=str(rec.get("_name", "")),
                key=int(rec.get("_key", key)),
                field=intent.field,
                op="set",
                new=intent.new,
                old=getattr(intent, "old", None),
                match=None,
            ))
        logger.info(
            "Format 3 match on %s (%s == …) expanded to %d record(s) "
            "for field %r.", target, ",".join(match), len(matched),
            intent.field)
    return out


def _expand_append_intents(
    target: str,
    vanilla_body: bytes,
    vanilla_header: bytes,
    intents: list[Format3Intent],
) -> list[Format3Intent]:
    """Translate iteminfo ``array_append`` intents into concrete ``set``
    intents that carry the record's current list plus the new element.

    Appending to a nested iteminfo list (a socket-material list, an item
    tag list, …) is, mechanically, a nested ``set`` whose value is
    ``current_list + [element]``. iteminfo round-trips byte-exact through
    the whole-table writer, so this reuses that proven path rather than a
    bespoke in-place list splice: the writer grows exactly the one record
    and rebuilds the ``.pabgh`` index, same as any size-changing edit.

    Runs BEFORE ``_expand_match_intents`` so an ``array_append`` that also
    carries a ``match`` (append to every matched item — the socket-mod
    shape) is resolved here, per matched record, instead of being forced
    to a plain ``set`` by the match pass.

    dropsetinfo's ``drops`` keeps its dedicated writer path; only iteminfo
    is handled here. Non-append intents pass through untouched.
    """
    if not any(getattr(i, "op", "set") == "array_append" for i in intents):
        return list(intents)
    # _table_name_from_target returns the full path, not a bare table name
    # (the same gotcha the match router hit), so normalise to the basename
    # before comparing — otherwise the guard silently no-ops on a real
    # target path and the append is never expanded.
    tn = _table_name_from_target(target)
    bare = tn.replace("\\", "/").rsplit("/", 1)[-1].split(".", 1)[0]
    if bare != "iteminfo":
        return list(intents)

    try:
        records = _decode_records_for_match(
            "iteminfo", vanilla_body, vanilla_header)
    except Exception:  # noqa: BLE001 - decode must never break apply
        logger.warning(
            "Format 3 array_append: could not decode %s; those intents "
            "produce 0 changes.", target, exc_info=True)
        records = {}

    out: list[Format3Intent] = []
    for intent in intents:
        if getattr(intent, "op", "set") != "array_append":
            out.append(intent)
            continue

        match = getattr(intent, "match", None)
        if match is not None:
            keys = _match_record_keys(records, match) if records else []
        else:
            keys = [intent.key] if intent.key in records else []

        appended = 0
        for key in keys:
            rec = records[key]
            current = _lookup_record_field(rec, intent.field)
            if not isinstance(current, list):
                logger.warning(
                    "Format 3 array_append: %s.%s on key=%s is not a list "
                    "(got %s); skipping this record.",
                    target, intent.field, key, type(current).__name__)
                continue
            out.append(Format3Intent(
                entry=str(rec.get("_name", "")),
                key=int(rec.get("_key", key)),
                field=intent.field,
                op="set",
                new=list(current) + [intent.new],
                old=None,
                match=None,
            ))
            appended += 1
        logger.info(
            "Format 3 array_append on %s field %r expanded to %d record(s).",
            target, intent.field, appended)
    return out


# ── clone_record: record creation ───────────────────────────────────
#
# ``clone_record`` copies an existing record to a new key + optional name
# and patches a few fields on the copy. Unlike ``set``/``match`` it grows
# the table, so it emits a whole-table (body + .pabgh companion) change in
# the same offset=0 shape the iteminfo/skill writers use. The record
# creation itself lives in ``format3_handler.apply_clone_to_pabgb_bytes``,
# which is append-only and parse-back self-checked — a clone it can't do
# safely returns None and is skipped here, never applied.


_RECORD_OPS = ("clone_record", "delete_record", "new_record")


def _build_record_ops_change_for_target(
    target: str,
    vanilla_body: bytes,
    vanilla_header: bytes,
    supported: list[Format3Intent],
) -> tuple[dict | None, dict | None, int]:
    """Build one whole-table change for a target whose supported intents
    include record-creation/deletion ops (``clone_record`` /
    ``delete_record``).

    Applies each record op sequentially in mod order (a refused op is
    skipped with a warning, never aborting the rest), then applies any
    remaining ``set`` intents on top. Returns ``(body_change,
    companion_change | None, n_ops_applied)``, or ``(None, None, 0)`` when
    nothing applied.
    """
    from cdumm.engine.format3_handler import (
        apply_clone_to_pabgb_bytes,
        apply_delete_to_pabgb_bytes,
        apply_intents_to_pabgb_bytes,
    )
    tn = _table_name_from_target(target)
    body, header = bytes(vanilla_body), bytes(vanilla_header)
    n_applied = 0
    for intent in supported:
        op = getattr(intent, "op", "")
        if op in ("clone_record", "new_record"):
            spec = getattr(intent, "clone", None)
            if not spec:
                continue  # new_record without a template; skipped upstream
            res = apply_clone_to_pabgb_bytes(tn, body, header, spec)
            if res is None:
                logger.warning(
                    "Format 3 %s on %s refused (source_key=%s, "
                    "new_key=%s); skipped, no bytes changed.",
                    op, target, spec.get("source_key"), spec.get("new_key"))
                continue
            body, header = res
            n_applied += 1
        elif op == "delete_record":
            res = apply_delete_to_pabgb_bytes(
                tn, body, header, getattr(intent, "key", None))
            if res is None:
                logger.warning(
                    "Format 3 delete_record on %s refused (key=%s not "
                    "found / unsafe); skipped, no bytes changed.",
                    target, getattr(intent, "key", None))
                continue
            body, header = res
            n_applied += 1
    if n_applied == 0:
        return None, None, 0
    # Apply remaining set intents (incl. match-expanded ones) on top of
    # the reshaped bytes so a mixed mod composes into one change.
    rest = [i for i in supported if getattr(i, "op", "") not in _RECORD_OPS]
    if rest:
        body = apply_intents_to_pabgb_bytes(tn, body, header, rest)
    body_change = {
        "offset": 0,
        "original": bytes(vanilla_body).hex(),
        "patched": bytes(body).hex(),
        "label": f"record ops x{n_applied} ({tn})",
    }
    companion = None
    if bytes(header) != bytes(vanilla_header):
        companion = {
            "offset": 0,
            "original": bytes(vanilla_header).hex(),
            "patched": bytes(header).hex(),
        }
    return body_change, companion, n_applied


def expand_format3_into_aggregated(
    aggregated: dict[str, list[dict]],
    signatures: dict[str, str],
    db,
    vanilla_extractor: VanillaExtractor,
    warnings_out: list[str] | None = None,
    participating_mod_ids: set | None = None,
    refused_206_out: list[dict] | None = None,
    game_dir=None,
    results_out: dict[str, tuple] | None = None,
    whole_tables: list | None = None,
    in_place: bool = False,
) -> None:
    """For each enabled mod whose json_source is a Format 3 file,
    resolve its intents into v2-style change dicts and append to
    ``aggregated[target]``.

    ``refused_206_out``, when given, gets one dict per (mod, game 2.06
    table) whose intents ``format3_206`` refused, with ``mod_id``,
    ``mod_name``, ``target``, ``refused``, ``intents``, ``written`` and
    ``reasons``.

    ``game_dir``, when given, names the game version in messages and
    tells which records a DLC copy of a table holds.

    ``results_out``, when given, gets ``target -> (its intents, its
    TableResult)`` for every game 2.06+ table built, one that crashed with
    all of its intents refused (``check_whole_mod``).

    ``in_place``: the Apply writes the game's own files and no DLC copy
    (``format3_207.build_table_207``).

    Mutates ``aggregated`` in place. Never raises. ``signatures`` isn't
    used: each change carries its own patch's (``own_signature``).
    Logs at warning on extraction failures, malformed JSON, and
    unsupported tables; logs at debug on successful expansion.

    ``whole_tables``, when given, are the data tables enabled mods ship
    whole (``whole_tables.Translated``): their intents go in at each mod's
    place in the order, before those of the mod's own Format 3 file.

    When ``warnings_out`` is provided, appends per-mod user-facing
    messages for cases the user needs to see (zero supported intents,
    vanilla extraction failure). The apply_engine wire-up routes
    these through the existing ``warning`` signal so on_apply_done
    renders them in the post-apply InfoBar, same surfacing the
    JMM-parity skipped-patches feature uses.
    """
    rows = db.connection.execute(
        "SELECT id, name, json_source, priority FROM mods "
        "WHERE enabled = 1 AND json_source IS NOT NULL "
        "AND json_source != '' "
        "ORDER BY priority DESC, id ASC"
    ).fetchall()
    whole: dict[int, list] = {}
    for w in whole_tables or ():
        whole.setdefault(w.mod_id, []).append(w)
    listed = {r[0] for r in rows}
    if whole.keys() - listed:
        rows = sorted(
            [*rows, *((m, ws[0].mod_name, None, ws[0].priority)
                      for m, ws in whole.items() if m not in listed)],
            key=lambda r: (-(r[3] or 0), r[0]))

    # Counters for the apply-time summary log line. INFO-level so
    # bug reports include it automatically, addresses the DX
    # review's "no measurement" finding.
    n_mods_processed = 0
    n_mods_changed = 0
    n_mods_skipped = 0
    n_bytes_changed = 0
    files_touched: set[str] = set()

    # Cross-mod accumulator for whole-table writer targets (iteminfo,
    # skill). Each whole-table writer emits ONE byte change covering
    # the entire .pabgb body, so per-mod dispatch can't compose: when
    # mod_A and mod_B both target iteminfo.pabgb, applying A then B
    # would reset the buffer to vanilla via the apply path's
    # "vanilla-remnant" recovery branch and discard A's edits. Fix:
    # collect intents from ALL mods first, dispatch once with the
    # union, emit a single change. Bug from systematic-debugging
    # round on test_iteminfo_multi_mod_compose.
    # multichangeinfo.pabgb is whole-table because its writer reparses
    # the whole table per record and also rebuilds the companion
    # multichangeinfo.pabgh (GitHub #125 Refinement Cost Reforged).
    # storeinfo.pabgb is whole-table for the same reason as
    # multichangeinfo: its writer rebuilds the entry's record list
    # (which can grow) and the companion storeinfo.pabgh offsets in
    # one pass (GitHub #183 stock_data_list).
    # equipslotinfo.pabgb (GitHub #190): records grow when a mod
    # appends etl hashes, so the writer rebuilds entry + .pabgh
    # offsets in one pass, same contract as storeinfo.
    # stringinfo.pabgb is whole-table because its writer rewrites the
    # variable-length _buffer string per record (records change length)
    # and rebuilds the companion stringinfo.pabgh offsets in one pass
    # (GitHub #224 Female Armor Module).
    _WHOLE_TABLE_TARGETS = {
        "iteminfo.pabgb", "skill.pabgb", "multichangeinfo.pabgb",
        "storeinfo.pabgb", "equipslotinfo.pabgb", "stringinfo.pabgb",
        "inventory.pabgb", "statusinfo.pabgb", "knowledgeinfo.pabgb",
        "interactioninfo.pabgb",
        # npcinfo.pabgb: dye-list writer (GitHub #393) rebuilds lists
        # that grow, so it needs the .pabgh rebuild this branch provides.
        "npcinfo.pabgb",
        # dyecolorgroupinfo.pabgb: colour-list writer (#191), same shape.
        "dyecolorgroupinfo.pabgb",
        # statusgroupinfo.pabgb is whole-table because the writer walks each
        # record's list grammar itself (statusgroupinfo has no CDUMM schema).
        # The writes are length-preserving, so no .pabgh rebuild.
        "statusgroupinfo.pabgb"}
    whole_table_intents: dict[str, list] = {}
    whole_table_mod_names: dict[str, list[str]] = {}
    # Per-INTENT mod attribution, index-aligned with
    # whole_table_intents[target]. Lets the per-intent refusal
    # degradation below name which mod contributed a dropped intent.
    whole_table_intent_mods: dict[str, list[str]] = {}
    # Track contributing mod ids per whole-table target so the
    # participating_mod_ids set picks them up on a successful
    # batch dispatch , H2 fix for Format 3 mods that go through
    # the whole-table path.
    whole_table_mod_ids: dict[str, list[int]] = {}
    # Game 2.06+ (#458): every mod's intents on a listed table, built
    # once after the loop by format3_207 (a store two mods add rows to is
    # one rebuild, not two that undo each other).
    batch_206: dict[str, dict] = {}
    # JSON byte patches on those tables: taken out of ``aggregated`` and
    # translated into intents of the same batch, at each mod's place in
    # the order (bytepatch_translate).
    bp_missing: dict[int, list[tuple[str, int]]] = {}
    bp_206 = _take_byte_patches_206(aggregated, vanilla_extractor,
                                    bp_missing)
    bp_ctx: dict = {}

    for mod_id, mod_name, json_source, _priority in rows:
        for target, n in bp_missing.pop(mod_id, ()):
            from cdumm.engine.runtime_apply import dlc_only_missing
            leave_out_dlc_only(mod_id, mod_name, target, n,
                               dlc_only_missing(game_dir, target),
                               warnings_out, refused_206_out,
                               byte_patch=True)
        for w in whole.get(mod_id, ()):
            _add_whole_table(w, batch_206, vanilla_extractor, warnings_out)
        if not json_source:
            n_mods_processed += 1
            continue
        if mod_id in bp_206:
            _translate_byte_patch_mod(
                mod_id, mod_name, json_source, bp_206.pop(mod_id),
                batch_206, bp_ctx, vanilla_extractor, warnings_out,
                refused_206_out, game_dir)
        try:
            jp = Path(json_source)
            if not jp.exists():
                continue
            # parse_format3_mod_targets returns one (target, intents)
            # pair per .pabgb file the mod modifies. Singular-shape
            # files yield a 1-pair list; multi-target files (newer
            # dialect, e.g. Double Resource Buff) yield one pair per
            # ``targets[i]`` entry.
            target_pairs = parse_format3_mod_targets(jp)
        except (NotFormat3Error, OSError):
            # The v2 path handles it, and names a file that can't be read.
            continue
        except ValueError as e:
            # A Format 3 mod with a change CDUMM can't make sense of; its
            # import refuses it, so an older version stored it.
            logger.warning("Format 3 mod %r left out: %s", mod_name, e)
            if warnings_out is not None:
                warnings_out.append(
                    f"Format 3 mod '{mod_name}' was left out: {e}")
            if refused_206_out is not None:
                refused_206_out.append({
                    "mod_id": mod_id, "mod_name": mod_name, "target": "",
                    "refused": 0, "intents": 0, "written": 0,
                    "reasons": [str(e)], "left_out": True})
            continue

        # Confirmed Format 3 mod from here on, count it once per mod,
        # not per target.
        n_mods_processed += 1

        for target, intents in target_pairs:
            # Speak one naming internally: _WHOLE_TABLE_TARGETS, the
            # per-table writer dispatch and the user-facing warnings
            # are all keyed on "<table>.pabgb". A mod that declares the
            # post-2026-09-04 "<table>.staticinfobody" resolves to the
            # same file either way (table_ext), and normalising here
            # keeps it on the whole-table writer path instead of
            # silently falling through to a byte-level no-op.
            target = to_legacy_name(target)
            # A table only a DLC has goes by its plain name, also when the
            # mod names the DLC's own file.
            only = format3_206.dlc_only_target(target)
            target = only or target
            if target.lower().endswith(".paloc"):
                # A string table: Apply writes every mod's strings in one
                # pass (paloc_strings_207.apply_format3_strings), which
                # reports what it refuses.
                continue
            if target.lower().endswith(".pappt"):
                # The list of character parts: the same way
                # (part_prefab_rows_207.apply_format3_part_rows).
                continue
            try:
                # Game 2.06+ (#458): a table on a pinned write list takes
                # its intents through format3_207, which reads the 2.06
                # framing and the layout through the record codec. That
                # includes the whole-table and other dedicated-writer
                # tables it lists: their writers refuse 2.06 bytes, so
                # there they never run. Its bytes decide, so they are
                # fetched first; on any other game they are reused below
                # and nothing else changes. Every mod's intents on the
                # table are collected and built once, after the loop.
                vanilla_early = None
                if format3_206.listed(_strip_pabgb(target)):
                    vanilla_early = vanilla_extractor(target)
                    if only and vanilla_early is None:
                        # The player doesn't have the DLC: only this
                        # table's changes are left out.
                        from cdumm.engine.runtime_apply import dlc_only_missing
                        n_mods_skipped += 1
                        leave_out_dlc_only(
                            mod_id, mod_name, target, len(intents),
                            dlc_only_missing(game_dir, target),
                            warnings_out, refused_206_out)
                        continue
                    if (vanilla_early is not None
                            and format3_206.is_206_header(vanilla_early[1])):
                        from cdumm.engine.format3_207 import (
                            BatchIntent,
                            uses_raw,
                        )
                        # One table, one batch: "gamedata/x.pabgb" is
                        # "x.pabgb" (and the key byte patches use), so
                        # every mod on it is checked against the others.
                        bare = f"{_strip_pabgb(target).lower()}.pabgb"
                        if target.lower() == f"gamedata/{bare}":
                            target = bare
                        b = batch_206.setdefault(target, {
                            "vanilla": vanilla_early, "items": [],
                            "mods": {}})
                        for it in intents:
                            seq = len(b["items"])
                            b["items"].append(BatchIntent(
                                mod_id, mod_name, seq, it))
                            if uses_raw(it):
                                # {"$raw": hex} is CDUMM's own form for
                                # translated byte patches: it skips value
                                # typing, so a mod's JSON doesn't get it.
                                # Refused in the batch, so a change naming
                                # a record it adds is left out with it.
                                b.setdefault("pre_refused", {})[
                                    (mod_id, seq)] = (
                                    "{\"$raw\": ...} is CDUMM's internal "
                                    "form for translated byte patches, not "
                                    "a Format 3 value")
                        b["mods"].setdefault(mod_id, [mod_name, 0])
                        b["mods"][mod_id][1] += len(intents)
                        continue

                # Validate intents against the schema + community field_schema
                validation = validate_intents(target, intents)
                if not validation.supported:
                    n_mods_skipped += 1
                    logger.warning(
                        "Format 3 mod '%s' (id=%d): no supported intents "
                        "for %s, %d skipped. Mod produced 0 byte changes.",
                        mod_name, mod_id, target,
                        len(validation.skipped))
                    whys = list(dict.fromkeys(
                        w for _i, w in validation.skipped))
                    if warnings_out is not None and len(whys) == 1:
                        warnings_out.append(
                            f"Format 3 mod '{mod_name}' produced 0 byte "
                            f"changes targeting '{target}': all "
                            f"{len(validation.skipped)} intent(s) skipped: "
                            f"{whys[0]}")
                    elif warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod '{mod_name}' produced 0 byte "
                            f"changes targeting '{target}': all "
                            f"{len(validation.skipped)} intent(s) skipped. "
                            f"Most likely the field_schema for this table "
                            f"doesn't yet have entries for the intent fields. "
                            f"Add a field_schema/<table>.json file with "
                            f"matching tid or rel_offset entries, or use the "
                            f"mod's offset-based JSON variant if available."
                        )
                    continue

                # Extract vanilla bytes for the target file
                vanilla = (vanilla_early if vanilla_early is not None
                           else vanilla_extractor(target))
                if vanilla is None:
                    n_mods_skipped += 1
                    logger.warning(
                        "Format 3 mod '%s' (id=%d): vanilla extraction "
                        "failed for %s; skipping.",
                        mod_name, mod_id, target)
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod '{mod_name}' produced 0 byte "
                            f"changes: vanilla bytes for '{target}' are "
                            f"unavailable. Most common cause: the live "
                            f"PAZ has been modded by another tool and "
                            f"the vanilla backup is missing. Revert to "
                            f"vanilla first (Settings -> Fix Everything), "
                            f"then re-apply. If the file is genuinely "
                            f"missing from your install, check the "
                            f"target name spelling or run Steam Verify."
                        )
                    continue
                vanilla_body, vanilla_header = vanilla

                # Expand any iteminfo 'array_append' intents into concrete
                # 'set' intents (current list + element) first, so an
                # append that also carries a 'match' is resolved per record
                # before the match pass forces op='set'. No-op unless an
                # array_append is present.
                supported = _expand_append_intents(
                    target, vanilla_body, vanilla_header,
                    validation.supported)

                # Expand any 'match' selector intents into concrete
                # per-record 'set' intents now that the table bytes are
                # available to decode. Non-match intents pass through
                # untouched, so this is a no-op for the common case.
                supported = _expand_match_intents(
                    target, vanilla_body, vanilla_header,
                    supported)
                if not supported:
                    # Every intent was a match selector that resolved to
                    # zero records (or the table wouldn't decode). Nothing
                    # to write, but not an error , report like other
                    # zero-change cases.
                    n_mods_skipped += 1
                    logger.debug(
                        "Format 3 mod '%s' (id=%d): match selector(s) for "
                        "%s matched 0 records; 0 byte changes.",
                        mod_name, mod_id, target)
                    continue

                # The validator accepts a nested iteminfo path when its ROOT
                # exists in ANY layout CDUMM knows -- but this game runs
                # exactly one of them. Now that the real bytes are in hand,
                # drop the intents whose root the installed record doesn't
                # carry, and say so. Without this the mod imports clean,
                # reports N intents "ready to apply", and then changes
                # nothing (#285). No-op on a game version that does carry
                # the field. Runs after expansion, so a 'match' that fans
                # out into per-record sets on a dead root is refused too.
                supported, layout_dropped = (
                    drop_intents_the_layout_cannot_carry(
                        target, supported, vanilla_body, vanilla_header))
                if layout_dropped:
                    reasons = sorted({why for _i, why in layout_dropped})
                    logger.warning(
                        "Format 3 mod '%s' (id=%d): %d intent(s) on %s "
                        "target a field this game's item record does not "
                        "carry; refused rather than silently applying "
                        "nothing. %s",
                        mod_name, mod_id, len(layout_dropped), target,
                        reasons[0])
                    if warnings_out is not None:
                        for why in reasons:
                            n = sum(1 for _i, w in layout_dropped if w == why)
                            warnings_out.append(
                                f"Format 3 mod '{mod_name}': {n} intent(s) "
                                f"skipped on '{target}' - {why}")
                if not supported:
                    # Everything the mod wanted to write is absent from this
                    # game's record. The warning above already named the
                    # field, so just count it like other zero-change cases.
                    n_mods_skipped += 1
                    continue

                # Record ops (clone_record / delete_record) reshape the
                # table, so they emit one whole-table body + .pabgh
                # companion change, routed like the iteminfo/skill
                # whole-table writers. Each op is parse-back self-checked
                # in the engine, so one it can't do safely is skipped,
                # never applied. Isolated to record-op-bearing mods; every
                # other Format 3 flow below is unchanged.
                if any(getattr(i, "op", "") in _RECORD_OPS
                       for i in supported):
                    body_change, companion, n_applied = (
                        _build_record_ops_change_for_target(
                            target, vanilla_body, vanilla_header, supported))
                    if body_change is None:
                        n_mods_skipped += 1
                        logger.warning(
                            "Format 3 mod '%s' (id=%d): record op(s) "
                            "produced 0 changes for %s (all refused).",
                            mod_name, mod_id, target)
                        continue
                    body_change["_target_file"] = target
                    body_change["_source_mod_ids"] = [mod_id]
                    aggregated.setdefault(target, []).append(body_change)
                    if companion is not None:
                        comp_target = header_path_for(target)
                        companion["_target_file"] = comp_target
                        companion["_source_mod_ids"] = [mod_id]
                        aggregated.setdefault(
                            comp_target, []).append(companion)
                    n_mods_changed += 1
                    files_touched.add(target)
                    n_bytes_changed += len(body_change["patched"]) // 2
                    if participating_mod_ids is not None:
                        participating_mod_ids.add(mod_id)
                    logger.info(
                        "Format 3 record ops: applied %d op(s) from "
                        "mod '%s' (id=%d) to %s%s",
                        n_applied, mod_name, mod_id, target,
                        " + .pabgh companion" if companion else "")
                    continue

                # Whole-table writer targets: defer dispatch to the
                # post-loop phase so all mods' intents land in a single
                # parse+serialize.
                if target in _WHOLE_TABLE_TARGETS:
                    whole_table_intents.setdefault(target, []).extend(
                        supported)
                    whole_table_intent_mods.setdefault(target, []).extend(
                        [mod_name] * len(supported))
                    whole_table_mod_names.setdefault(target, []).append(mod_name)
                    whole_table_mod_ids.setdefault(target, []).append(mod_id)
                    n_mods_changed += 1  # provisional; recounted below if no bytes
                    files_touched.add(target)
                    # Instrumentation for GitHub #105: macOS bundle showed
                    # Buffed Axiom Bracelet (iteminfo Format 3) produce
                    # zero changes with no iteminfo whole-table-writer log
                    # anywhere. This INFO line proves whether the intent
                    # reached this branch on this platform, and exactly
                    # which intents got batched.
                    logger.info(
                        "Format 3 batched %d supported intent(s) from mod "
                        "'%s' (id=%d) into whole-table writer queue for %s "
                        "(queue depth now %d)",
                        len(supported), mod_name, mod_id,
                        target, len(whole_table_intents[target]))
                    continue

                # Convert each supported intent into a v2-style change dict
                changes = _intents_to_v2_changes(
                    target, vanilla_body, vanilla_header, supported,
                    warnings_out=warnings_out)
                if not changes:
                    n_mods_skipped += 1
                    # Don't pollute aggregated with empty lists.
                    logger.debug(
                        "Format 3 mod '%s' (id=%d): all %d supported intents "
                        "resolved to zero changes (probably TID-not-found "
                        "or value out of range).",
                        mod_name, mod_id, len(supported))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod '{mod_name}' produced 0 byte "
                            f"changes targeting '{target}': all "
                            f"{len(validation.supported)} intents resolved "
                            f"to write-failures. Possible causes: the byte "
                            f"walker bailed on a variable-length field "
                            f"(e.g. a tagged-variant entry whose "
                            f"discriminator value isn't yet decoded, common "
                            f"for stageinfo's _sequencerDesc), TID not found "
                            f"in target entries, or value out of range for "
                            f"the field width. Check the CDUMM log for "
                            f"per-intent debug lines."
                        )
                    continue

                # Tag each change with the contributing mod's id so the apply
                # pipeline's _record_skip can attribute byte-mismatch failures
                # back to this mod and persist_skip_summary writes a row that
                # lights up the yellow SKIPPED badge.
                for c in changes:
                    c["_source_mod_id"] = mod_id
                    c["_target_file"] = target
                aggregated.setdefault(target, []).extend(changes)
                # Report this mod as a participant so persist_skip_summary
                # resets its last_apply_skipped_count on a clean re-apply.
                if participating_mod_ids is not None:
                    participating_mod_ids.add(mod_id)
                # Update summary counters for the apply-time log line.
                n_mods_changed += 1
                files_touched.add(target)
                for c in changes:
                    patched_hex = c.get("patched", "")
                    n_bytes_changed += len(patched_hex) // 2
                logger.debug(
                    "Format 3 mod '%s' (id=%d): expanded %d intents into "
                    "%d changes on %s",
                    mod_name, mod_id, len(validation.supported),
                    len(changes), target)
            except Exception as e:
                # EXPAND NEVER RAISES contract (docstring): an
                # unguarded struct.unpack_from on corrupt table bytes
                # must not abort the whole apply. Log, surface a
                # warning naming the mod + target, continue with the
                # next target.
                logger.error(
                    "Format 3 mod '%s' (id=%d): processing target %s "
                    "crashed: %s", mod_name, mod_id, target, e,
                    exc_info=True)
                if warnings_out is not None:
                    warnings_out.append(
                        f"Format 3 mod '{mod_name}' could not apply: "
                        f"processing '{target}' failed ({e}). The rest "
                        f"of the apply continued.")
                continue

    # Whole-table writer dispatch: parse vanilla once, apply ALL
    # collected intents from every contributing mod, serialize once,
    # emit a SINGLE change. This is what makes multi-mod composition
    # work for iteminfo / skill.
    # Instrumentation for GitHub #105: log the queue depth for every
    # whole-table target before we dispatch. If a target appears here
    # with zero intents (or is missing entirely from the dict despite
    # being expected), the per-mod batched log above will have told us
    # which mods contributed; this loop tells us what made it through.
    for _wtt in sorted(_WHOLE_TABLE_TARGETS):
        logger.info(
            "Format 3 whole-table dispatch entering for %s: %d "
            "intent(s) batched",
            _wtt, len(whole_table_intents.get(_wtt, [])))
    for target, batched in whole_table_intents.items():
        try:
            if not batched:
                logger.info(
                    "Format 3 whole-table writer for %s: queue empty, "
                    "nothing to dispatch (no mod contributed any supported "
                    "intents this run)", target)
                continue
            contributing_mods = whole_table_mod_names.get(target, [])
            vanilla = vanilla_extractor(target)
            if vanilla is None:
                logger.warning(
                    "Format 3 whole-table writer: vanilla extraction "
                    "failed for %s, skipping %d intent(s) from %d mod(s)",
                    target, len(batched), len(contributing_mods))
                if warnings_out is not None:
                    warnings_out.append(
                        f"Format 3 mod(s) {', '.join(repr(n) for n in contributing_mods)} "
                        f"could not apply: vanilla bytes for '{target}' "
                        f"are unavailable. Most common cause: the live "
                        f"PAZ has been modded by another tool and the "
                        f"vanilla backup is missing. Revert to vanilla "
                        f"first (Settings -> Fix Everything), then "
                        f"re-apply. If the file is genuinely missing "
                        f"from your install, run Steam Verify."
                    )
                continue
            vanilla_body, vanilla_header = vanilla

            # multichangeinfo.pabgb (GitHub #125): its writer produces one
            # per-record change for the .pabgb plus a rebuilt companion
            # .pabgh. The .pabgh change is injected under its own
            # aggregated key so the mount-time pipeline emits it as a
            # second overlay entry. Handled here, before the generic
            # _intents_to_v2_changes path, because that path emits changes
            # for a single target only.
            if target == "multichangeinfo.pabgb":
                from cdumm.engine.multichangeinfo_writer import (
                    build_multichangeinfo_changes,
                )
                mci_intents = [
                    (i.entry, i.key, i.field, i.new) for i in batched
                ]
                try:
                    pabgb_changes, pabgh_change = build_multichangeinfo_changes(
                        vanilla_body, vanilla_header, mci_intents)
                except Exception as e:
                    logger.error(
                        "Format 3 multichangeinfo writer crashed on %d "
                        "intent(s): %s", len(batched), e, exc_info=True)
                    pabgb_changes, pabgh_change = [], None
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 multichangeinfo: %d intent(s) from %d "
                        "mod(s) produced 0 record changes",
                        len(batched), len(contributing_mods))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for "
                            f"'multichangeinfo.pabgb'. The targeted "
                            f"refinement recipes may not exist in this game "
                            f"version, or every targeted material slot sits "
                            f"in a record whose material list CDUMM cannot "
                            f"locate yet."
                        )
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if pabgh_change is not None:
                    pabgh_change["_target_file"] = "multichangeinfo.pabgh"
                    if contrib_ids:
                        pabgh_change["_source_mod_ids"] = list(contrib_ids)
                    aggregated.setdefault(
                        "multichangeinfo.pabgh", []).append(pabgh_change)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 multichangeinfo writer: applied %d intent(s) "
                    "across %d mod(s), %d record change(s)%s",
                    len(batched), len(contributing_mods), len(pabgb_changes),
                    ", + pabgh offset rebuild"
                    if pabgh_change is not None else "")
                continue

            # stringinfo.pabgb (GitHub #224): same two-file contract as
            # multichangeinfo. The writer rewrites the variable-length
            # _buffer string per record (records change length) and
            # rebuilds the companion stringinfo.pabgh offsets in one pass.
            if target == "stringinfo.pabgb":
                from cdumm.engine.stringinfo_writer import (
                    build_stringinfo_changes,
                )
                si_intents = [
                    (i.entry, i.key, i.field, i.new) for i in batched
                ]
                try:
                    pabgb_changes, pabgh_change = build_stringinfo_changes(
                        vanilla_body, vanilla_header, si_intents)
                except Exception as e:
                    logger.error(
                        "Format 3 stringinfo writer crashed on %d "
                        "intent(s): %s", len(batched), e, exc_info=True)
                    pabgb_changes, pabgh_change = [], None
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 stringinfo: %d intent(s) from %d mod(s) "
                        "produced 0 record changes",
                        len(batched), len(contributing_mods))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for "
                            f"'stringinfo.pabgb'. The targeted string keys "
                            f"may not exist in this game version, or the new "
                            f"values matched the vanilla strings."
                        )
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if pabgh_change is not None:
                    pabgh_change["_target_file"] = "stringinfo.pabgh"
                    if contrib_ids:
                        pabgh_change["_source_mod_ids"] = list(contrib_ids)
                    aggregated.setdefault(
                        "stringinfo.pabgh", []).append(pabgh_change)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 stringinfo writer: applied %d intent(s) "
                    "across %d mod(s), %d record change(s)%s",
                    len(batched), len(contributing_mods), len(pabgb_changes),
                    ", + pabgh offset rebuild"
                    if pabgh_change is not None else "")
                continue

            # interactioninfo.pabgb (Fast Pickup - Increase Range):
            # interaction_pivot_list[0].raw_a/.raw_b are the pivot's
            # distance + lower-height f32 pair. Length-preserving.
            #
            # Only those two fields divert to the writer; every other
            # interactioninfo intent falls through to the standard path,
            # same partition as storeinfo/equipslotinfo below. Routing the
            # whole table here regressed is_blocked, interaction_type and
            # auto_moving_stop_distance from 1 change each to 0 refused
            # (GitHub #317 review) -- those reach the generic walker today
            # and produce real bytes. The accept-set is the writer's own
            # SUPPORTED_FIELDS so the two cannot drift apart.
            if target == "interactioninfo.pabgb":
                from cdumm.engine import interactioninfo_writer as _iw
                writer_batch, passthrough = [], []
                for _i in batched:
                    field_name = (getattr(_i, "field", "") or "").strip()
                    (writer_batch if field_name in _iw.SUPPORTED_FIELDS
                     else passthrough).append(_i)
                pt_changes = 0
                if passthrough:
                    extra = _intents_to_v2_changes(
                        target, vanilla_body, vanilla_header, passthrough,
                        warnings_out=warnings_out)
                    if extra:
                        pt_changes = len(extra)
                        contrib_ids_pt = list(
                            whole_table_mod_ids.get(target, []))
                        for c in extra:
                            c["_target_file"] = target
                            if contrib_ids_pt:
                                c["_source_mod_ids"] = list(contrib_ids_pt)
                        aggregated.setdefault(target, []).extend(extra)
                        for c in extra:
                            n_bytes_changed += len(c.get("patched", "")) // 2
                        if participating_mod_ids is not None:
                            for mid in contrib_ids_pt:
                                participating_mod_ids.add(mid)
                    logger.info(
                        "Format 3 interactioninfo: %d non-pivot intent(s) "
                        "handled by the standard path (%d change(s))",
                        len(passthrough), pt_changes)
                if not writer_batch:
                    continue
                batched = writer_batch
                try:
                    pabgb_changes, dropped = (
                        _iw.build_interactioninfo_changes(
                            vanilla_body, vanilla_header, batched))
                except Exception as e:
                    logger.error(
                        "Format 3 interactioninfo writer crashed on %d "
                        "intent(s): %s", len(batched), e, exc_info=True)
                    pabgb_changes, dropped = [], []
                if dropped:
                    drop_lines = []
                    for _it, _reason in dropped[:5]:
                        _label = (getattr(_it, "entry", "")
                                  or f"key={getattr(_it, 'key', '?')}")
                        drop_lines.append(
                            f"{_label}.{getattr(_it, 'field', '?')}: "
                            f"{_reason}")
                    more_n = len(dropped) - len(drop_lines)
                    logger.warning(
                        "Format 3 interactioninfo writer refused %d of %d "
                        "intent(s)", len(dropped), len(batched))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3: {len(dropped)} interactioninfo "
                            f"intent(s) skipped: " + "; ".join(drop_lines)
                            + (f"; and {more_n} more (see log)"
                               if more_n > 0 else ""))
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 interactioninfo: %d intent(s) from %d "
                        "mod(s) produced 0 record changes",
                        len(batched), len(contributing_mods))
                    # Silent when the standard path already contributed:
                    # the mod is not "0 byte changes", only its pivot
                    # intents were.
                    if warnings_out is not None and pt_changes == 0:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for "
                            f"'interactioninfo.pabgb'. The targeted keys may "
                            f"not exist in this game version, or every pivot "
                            f"already held the requested range.")
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 interactioninfo writer: applied %d intent(s) "
                    "across %d mod(s), %d record change(s)",
                    len(batched) - len(dropped), len(contributing_mods),
                    len(pabgb_changes))
                continue

            # inventory.pabgb (DMM Mod Builder "max inventory" mods):
            # default/max/need_save_slot_count u16 writes on records located
            # by name. Length-preserving, no companion .pabgh rebuild.
            if target == "inventory.pabgb":
                from cdumm.engine.inventory_writer import (
                    build_inventory_changes,
                )
                try:
                    pabgb_changes, dropped = build_inventory_changes(
                        vanilla_body, vanilla_header, batched)
                except Exception as e:
                    logger.error(
                        "Format 3 inventory writer crashed on %d "
                        "intent(s): %s", len(batched), e, exc_info=True)
                    pabgb_changes, dropped = [], []
                if dropped:
                    drop_lines = []
                    for _it, _reason in dropped[:5]:
                        _label = (getattr(_it, "entry", "")
                                  or f"key={getattr(_it, 'key', '?')}")
                        drop_lines.append(
                            f"{_label}.{getattr(_it, 'field', '?')}: "
                            f"{_reason}")
                    more_n = len(dropped) - len(drop_lines)
                    logger.warning(
                        "Format 3 inventory writer refused %d of %d "
                        "intent(s): %s", len(dropped), len(batched),
                        "; ".join(f"{getattr(i, 'field', '?')} ({r})"
                                  for i, r in dropped))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3: {len(dropped)} inventory intent(s) "
                            f"skipped: " + "; ".join(drop_lines)
                            + (f"; and {more_n} more (see log)"
                               if more_n > 0 else ""))
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 inventory: %d intent(s) from %d mod(s) "
                        "produced 0 record changes",
                        len(batched), len(contributing_mods))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for 'inventory.pabgb'. "
                            f"The named inventory record may not exist in "
                            f"this game version, or every slot count already "
                            f"held the requested value.")
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 inventory writer: applied %d intent(s) "
                    "across %d mod(s), %d record change(s)",
                    len(batched) - len(dropped), len(contributing_mods),
                    len(pabgb_changes))
                continue

            # statusinfo.pabgb (DIRECT SPEED stat mods): stat_level_data[i]
            # uint64 element writes on the four rate records, stored as
            # 24-bit fixed point. Length-preserving, so NO companion .pabgh
            # rebuild. The writer refuses any record that isn't a 212-byte
            # rate record, so it can never corrupt a regular stat that has
            # no stat_level_data array.
            if target == "statusinfo.pabgb":
                from cdumm.engine.statusinfo_writer import (
                    build_statusinfo_changes,
                )
                try:
                    pabgb_changes, dropped = build_statusinfo_changes(
                        vanilla_body, vanilla_header, batched)
                except Exception:
                    logger.exception(
                        "Format 3 statusinfo writer crashed on %d intent(s)",
                        len(batched))
                    pabgb_changes, dropped = [], []
                if dropped:
                    drop_lines = []
                    for _it, _reason in dropped[:5]:
                        _label = (getattr(_it, "entry", "")
                                  or f"key={getattr(_it, 'key', '?')}")
                        drop_lines.append(
                            f"{_label}.{getattr(_it, 'field', '?')}: "
                            f"{_reason}")
                    more_n = len(dropped) - len(drop_lines)
                    logger.warning(
                        "Format 3 statusinfo writer refused %d of %d "
                        "intent(s): %s", len(dropped), len(batched),
                        "; ".join(f"{getattr(i, 'field', '?')} ({r})"
                                  for i, r in dropped))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3: {len(dropped)} statusinfo intent(s) "
                            f"skipped: " + "; ".join(drop_lines)
                            + (f"; and {more_n} more (see log)"
                               if more_n > 0 else ""))
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 statusinfo: %d intent(s) from %d mod(s) "
                        "produced 0 record changes",
                        len(batched), len(contributing_mods))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for 'statusinfo.pabgb'. "
                            f"The targeted stat key may be missing from this "
                            f"game version, the record may not be a rate stat "
                            f"(only MoveSpeedRate, AttackSpeedRate, "
                            f"CriticalRate and DHIT carry stat_level_data), or "
                            f"every element already held the requested value.")
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 statusinfo writer: applied %d intent(s) "
                    "across %d mod(s), %d record change(s)",
                    len(batched) - len(dropped), len(contributing_mods),
                    len(pabgb_changes))
                continue

            # knowledgeinfo.pabgb ("Unlock All ... Recipes" / elementals):
            # is_default is declared direct_15B (a Pearl Abyss tagged
            # primitive), so validate_intents refuses it and the generic
            # walker has nowhere to write. The writer locates the single
            # flag byte inside the record. Length-preserving.
            if target == "knowledgeinfo.pabgb":
                from cdumm.engine.knowledgeinfo_writer import (
                    build_knowledgeinfo_changes,
                )
                try:
                    pabgb_changes, dropped = build_knowledgeinfo_changes(
                        vanilla_body, vanilla_header, batched)
                except Exception as e:
                    logger.error(
                        "Format 3 knowledgeinfo writer crashed on %d "
                        "intent(s): %s", len(batched), e, exc_info=True)
                    pabgb_changes, dropped = [], []
                if dropped:
                    drop_lines = []
                    for _it, _reason in dropped[:5]:
                        _label = (getattr(_it, "entry", "")
                                  or f"key={getattr(_it, 'key', '?')}")
                        drop_lines.append(
                            f"{_label}.{getattr(_it, 'field', '?')}: "
                            f"{_reason}")
                    more_n = len(dropped) - len(drop_lines)
                    logger.warning(
                        "Format 3 knowledgeinfo writer refused %d of %d "
                        "intent(s)", len(dropped), len(batched))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3: {len(dropped)} knowledgeinfo "
                            f"intent(s) skipped: " + "; ".join(drop_lines)
                            + (f"; and {more_n} more (see log)"
                               if more_n > 0 else ""))
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 knowledgeinfo: %d intent(s) from %d "
                        "mod(s) produced 0 record changes",
                        len(batched), len(contributing_mods))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for "
                            f"'knowledgeinfo.pabgb'. The targeted knowledge "
                            f"keys may not exist in this game version, or "
                            f"every one already had the requested value.")
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 knowledgeinfo writer: applied %d intent(s) "
                    "across %d mod(s), %d record change(s)",
                    len(batched) - len(dropped), len(contributing_mods),
                    len(pabgb_changes))
                continue

            # statusgroupinfo.pabgb: status_info_list[i] holds a statusinfo
            # record key. Length-preserving u32 element writes, so no
            # companion .pabgh rebuild. The writer refuses any record that
            # does not tile exactly under the known list grammar, any index
            # another list in the same record could also satisfy, any key
            # outside the statusinfo key space, and any edit that would
            # leave the record's reverse index inconsistent with its list.
            if target == "statusgroupinfo.pabgb":
                from cdumm.engine.statusgroupinfo_writer import (
                    build_statusgroupinfo_changes,
                )
                try:
                    pabgb_changes, dropped = build_statusgroupinfo_changes(
                        vanilla_body, vanilla_header, batched)
                except Exception:
                    logger.exception(
                        "Format 3 statusgroupinfo writer crashed on %d "
                        "intent(s)", len(batched))
                    pabgb_changes, dropped = [], []
                if dropped:
                    drop_lines = []
                    for _it, _reason in dropped[:5]:
                        _label = (getattr(_it, "entry", "")
                                  or f"key={getattr(_it, 'key', '?')}")
                        drop_lines.append(
                            f"{_label}.{getattr(_it, 'field', '?')}: "
                            f"{_reason}")
                    more_n = len(dropped) - len(drop_lines)
                    logger.warning(
                        "Format 3 statusgroupinfo writer refused %d of %d "
                        "intent(s): %s", len(dropped), len(batched),
                        "; ".join(f"{getattr(i, 'field', '?')} ({r})"
                                  for i, r in dropped))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3: {len(dropped)} statusgroupinfo "
                            f"intent(s) skipped: " + "; ".join(drop_lines)
                            + (f"; and {more_n} more (see log)"
                               if more_n > 0 else ""))
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 statusgroupinfo: %d intent(s) from %d "
                        "mod(s) produced 0 record changes",
                        len(batched), len(contributing_mods))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for "
                            f"'statusgroupinfo.pabgb'. The targeted group key "
                            f"may be missing from this game version, or the "
                            f"list slot already held the requested key.")
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 statusgroupinfo writer: applied %d intent(s) "
                    "across %d mod(s), %d change(s)",
                    len(batched) - len(dropped), len(contributing_mods),
                    len(pabgb_changes))
                continue

            # storeinfo.pabgb (GitHub #183) and equipslotinfo.pabgb
            # (GitHub #190): same two-file contract as multichangeinfo,
            # the writer rebuilds the targeted entry's record list (which
            # grows when a mod adds items/hashes) plus the companion
            # .pabgh offsets in one pass.
            #
            # Only the writer-supported list fields divert here; every
            # other intent on these targets falls through to the standard
            # path below (storeinfo has a PABGB schema for its scalar
            # fields, and equipslotinfo intents carrying `old` hex use the
            # raw-replacement branch). Without the partition, a mod mixing
            # stock_data_list with scalar storeinfo edits silently lost
            # the scalars (release-review finding, 2026-06-10). The list
            # replaces and the scalar changes cannot overlap: scalars live
            # in the entry head before the record list, and the apply
            # pipeline's cumulative shift covers offsets after a grown
            # entry, same as multichangeinfo's per-record growth.
            if target in ("storeinfo.pabgb", "equipslotinfo.pabgb",
                          "npcinfo.pabgb", "dyecolorgroupinfo.pabgb"):
                if target == "dyecolorgroupinfo.pabgb":
                    # #191: Expanded Vendor Inventory Rebuilt V3 Dye Addon.
                    from cdumm.engine.dyecolorgroupinfo_writer import (
                        SUPPORTED_FIELDS as _DCG_FIELDS,
                        DyecolorgroupinfoWriteRefused as StoreinfoWriteRefused,
                        build_dyecolorgroupinfo_changes as build_storeinfo_changes,
                    )
                    def _writer_supported(i):
                        return (getattr(i, "field", "") or "").strip() in _DCG_FIELDS
                elif target == "equipslotinfo.pabgb":
                    from cdumm.engine.equipslotinfo_writer import (
                        EquipslotWriteRefused as StoreinfoWriteRefused,
                        build_equipslotinfo_changes as build_storeinfo_changes,
                    )
                    import re as _re
                    def _writer_supported(i):
                        return _re.match(
                            r"^entries\[\d+\]\.etl_hashes$",
                            (getattr(i, "field", "") or "")) is not None
                elif target == "npcinfo.pabgb":
                    # GitHub #393: Dye Hard's dye lists. Same writer
                    # shape as storeinfo (list rebuild + .pabgh shift).
                    from cdumm.engine.npcinfo_writer import (
                        SUPPORTED_FIELDS as _NPC_FIELDS,
                        NpcinfoWriteRefused as StoreinfoWriteRefused,
                        build_npcinfo_changes as build_storeinfo_changes,
                    )
                    def _writer_supported(i):
                        return (getattr(i, "field", "") or "").strip() in _NPC_FIELDS
                else:
                    from cdumm.engine.storeinfo_writer import (
                        StoreinfoWriteRefused, build_storeinfo_changes,
                    )
                    from cdumm.engine.format3_handler import (
                        _STOREINFO_SLOT_RE as _slot_re)
                    def _writer_supported(i):
                        _f = (getattr(i, "field", "") or "").strip()
                        return (_f in ("stock_data_list",
                                       "_exchangeItemInfoListForSell")
                                or _slot_re.match(_f) is not None)
                _companion = header_path_for(target)
                # Per-intent mod attribution (index-aligned with the
                # original batched list, built BEFORE any filtering).
                _intent_mods = whole_table_intent_mods.get(target, [])
                _mod_by_intent: dict[int, str] = {}
                if len(_intent_mods) == len(batched):
                    for _i_obj, _m_name in zip(batched, _intent_mods):
                        _mod_by_intent[id(_i_obj)] = _m_name
                writer_batch = [i for i in batched if _writer_supported(i)]
                passthrough = [i for i in batched if not _writer_supported(i)]
                if passthrough:
                    extra = _intents_to_v2_changes(
                        target, vanilla_body, vanilla_header, passthrough,
                        warnings_out=warnings_out)
                    if extra:
                        contrib_ids_pt = list(
                            whole_table_mod_ids.get(target, []))
                        for c in extra:
                            c["_target_file"] = target
                            if contrib_ids_pt:
                                c["_source_mod_ids"] = list(contrib_ids_pt)
                        aggregated.setdefault(target, []).extend(extra)
                        for c in extra:
                            n_bytes_changed += len(c.get("patched", "")) // 2
                        if participating_mod_ids is not None:
                            for mid in whole_table_mod_ids.get(target, []):
                                participating_mod_ids.add(mid)
                        logger.info(
                            "Format 3 %s: %d non-list intent(s) handled by "
                            "the standard path (%d change(s))",
                            target, len(passthrough), len(extra))
                if not writer_batch:
                    continue
                batched = writer_batch
                # Per-intent refusal degradation (audit 2026-06-11): a
                # single refused/malformed intent used to abort the whole
                # multi-mod batch for this table. Probe-and-rebuild keeps
                # every intent the writer accepts and drops only the
                # refused ones, with a warning naming intents + mods.
                try:
                    pabgb_changes, pabgh_change, _dropped = (
                        _build_with_per_intent_refusals(
                            build_storeinfo_changes, StoreinfoWriteRefused,
                            vanilla_body, vanilla_header, batched))
                except Exception as e:
                    logger.error(
                        "Format 3 %s writer crashed on %d "
                        "intent(s): %s", target, len(batched), e,
                        exc_info=True)
                    pabgb_changes, pabgh_change, _dropped = [], None, []
                if _dropped:
                    kept_n = len(batched) - len(_dropped)
                    drop_lines = []
                    for _it, _reason in _dropped[:5]:
                        _label = (getattr(_it, "entry", "")
                                  or f"key={getattr(_it, 'key', '?')}")
                        drop_lines.append(
                            f"{_label}.{getattr(_it, 'field', '?')} "
                            f"(mod '{_mod_by_intent.get(id(_it), '?')}'): "
                            f"{_reason}")
                    more_n = len(_dropped) - len(drop_lines)
                    more_sfx = (f"; and {more_n} more (see log)"
                                if more_n > 0 else "")
                    logger.warning(
                        "Format 3 %s writer refused %d of %d intent(s); "
                        "the remaining %d applied. Dropped: %s",
                        target, len(_dropped), len(batched), kept_n,
                        "; ".join(
                            f"{(getattr(i, 'entry', '') or getattr(i, 'key', '?'))}"
                            f".{getattr(i, 'field', '?')} "
                            f"('{_mod_by_intent.get(id(i), '?')}': {r})"
                            for i, r in _dropped))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3: {len(_dropped)} intent(s) on "
                            f"'{target}' could not be applied and were "
                            f"skipped: " + "; ".join(drop_lines) + more_sfx
                            + (f". The other {kept_n} intent(s) on this "
                               f"table still applied." if kept_n else ""))
                if not pabgb_changes:
                    logger.warning(
                        "Format 3 %s: %d intent(s) from %d mod(s) "
                        "produced 0 changes", target, len(batched),
                        len(contributing_mods))
                    if warnings_out is not None:
                        warnings_out.append(
                            f"Format 3 mod(s) "
                            f"{', '.join(repr(n) for n in contributing_mods)} "
                            f"produced 0 byte changes for '{target}'. "
                            f"The targeted entry may not exist in this game "
                            f"version.")
                    continue
                contrib_ids = list(whole_table_mod_ids.get(target, []))
                for c in pabgb_changes:
                    c["_target_file"] = target
                    if contrib_ids:
                        c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(target, []).extend(pabgb_changes)
                if pabgh_change is not None:
                    pabgh_change["_target_file"] = _companion
                    if contrib_ids:
                        pabgh_change["_source_mod_ids"] = list(contrib_ids)
                    aggregated.setdefault(
                        _companion, []).append(pabgh_change)
                if participating_mod_ids is not None:
                    for mid in contrib_ids:
                        participating_mod_ids.add(mid)
                for c in pabgb_changes:
                    n_bytes_changed += len(c.get("patched", "")) // 2
                logger.info(
                    "Format 3 %s writer: applied %d intent(s) "
                    "across %d mod(s), %d change(s)%s",
                    target, len(batched) - len(_dropped),
                    len(contributing_mods),
                    len(pabgb_changes),
                    ", + pabgh offset rebuild"
                    if pabgh_change is not None else "")
                continue

            changes = _intents_to_v2_changes(
                target, vanilla_body, vanilla_header, batched,
                warnings_out=warnings_out)
            if not changes:
                logger.debug(
                    "Format 3 whole-table writer for %s: %d intent(s) "
                    "produced 0 changes", target, len(batched))
                if warnings_out is not None:
                    warnings_out.append(
                        f"Format 3 mod(s) {', '.join(repr(n) for n in contributing_mods)} "
                        f"produced 0 byte changes for '{target}'. "
                        f"Possible causes: all target item/skill keys in "
                        f"the mod are missing from this game version's "
                        f"table, or every intent set the field to its "
                        f"current value (no-op)."
                    )
                continue
            # Stamp _target_file plus the full list of contributing mod
            # ids on the merged change. A single int can't represent N
            # mods' shared intent, so we use _source_mod_ids (plural list)
            # , persist_skip_summary fans out one row per id when the
            # change byte-mismatches. H3 fix.
            #
            # Respect a pre-stamped _target_file: the iteminfo/skill
            # whole-table flush emits .pabgh companion changes that must
            # route to the index file, not the table (audit finding A).
            contrib_ids = list(whole_table_mod_ids.get(target, []))
            for c in changes:
                c.setdefault("_target_file", target)
                if contrib_ids:
                    c["_source_mod_ids"] = list(contrib_ids)
                aggregated.setdefault(c["_target_file"], []).append(c)
            # Whole-table dispatch produced bytes for this target , credit
            # every contributing mod as a participant so persist_skip_summary
            # resets their skip rows on a clean apply (H2 fix).
            if participating_mod_ids is not None:
                for mid in whole_table_mod_ids.get(target, []):
                    participating_mod_ids.add(mid)
            for c in changes:
                n_bytes_changed += len(c.get("patched", "")) // 2
            # #105 pitonpp macOS diagnostic: the writer reports applying
            # N intents and produces a single byte-level change covering
            # the whole table. If 'original' (vanilla bytes hex) and
            # 'patched' (modified bytes hex) compare equal, the writer
            # effectively produced vanilla, which mount-time will see as
            # zero byte diff. On Windows this never happens for the same
            # mods; on macOS pitonpp hits this every time. Comparing the
            # two strings here surfaces the exact failure point.
            for c in changes:
                orig_hex = c.get("original", "")
                patched_hex = c.get("patched", "")
                if len(orig_hex) == len(patched_hex) and orig_hex == patched_hex:
                    logger.warning(
                        "Format 3 whole-table writer for %s: produced a "
                        "change at offset %d where original==patched "
                        "(%d bytes). The writer effectively output vanilla "
                        "bytes despite %d batched intent(s). This points to "
                        "the writer failing to mutate the in-memory record "
                        "list before serialise. macOS-specific symptom in "
                        "GitHub #105 pitonpp.",
                        target, c.get("offset", 0), len(orig_hex) // 2,
                        len(batched))
                else:
                    # Find the first byte position where original differs
                    # from patched, so the bundle shows the writer DID
                    # mutate something.
                    first_diff = -1
                    for i in range(min(len(orig_hex), len(patched_hex))):
                        if orig_hex[i] != patched_hex[i]:
                            first_diff = i // 2
                            break
                    logger.info(
                        "Format 3 whole-table writer for %s: first byte "
                        "differs at offset %d, original len=%d patched len=%d",
                        target, first_diff,
                        len(orig_hex) // 2, len(patched_hex) // 2)
            logger.info(
                "Format 3 whole-table writer for %s: applied %d intents "
                "across %d mod(s) in one pass",
                target, len(batched), len(contributing_mods))
        except Exception as e:
            # EXPAND NEVER RAISES contract (docstring): corrupt or
            # unmodeled table bytes can blow an unguarded
            # struct.unpack_from out of the expansion helpers; one
            # bad table must not abort the whole apply. Log, warn
            # with the target + contributing mods, move on.
            logger.error(
                "Format 3 whole-table dispatch for %s crashed: %s",
                target, e, exc_info=True)
            if warnings_out is not None:
                warnings_out.append(
                    f"Format 3 mod(s) "
                    f"{', '.join(repr(n) for n in whole_table_mod_names.get(target, []))} "
                    f"could not apply: processing '{target}' failed "
                    f"({e}). The rest of the apply continued.")
            continue

    for mod_id in list(bp_206):
        # A byte-patch mod the query above didn't list (no json_source
        # row): translated last, in id order.
        got = db.connection.execute(
            "SELECT name, json_source FROM mods WHERE id = ?",
            (mod_id,)).fetchone()
        name, src = (got[0], got[1]) if got else (f"mod {mod_id}", None)
        _translate_byte_patch_mod(
            mod_id, name, src, bp_206.pop(mod_id), batch_206, bp_ctx,
            vanilla_extractor, warnings_out, refused_206_out, game_dir)

    item_keys_cache: list = []
    #: items this Apply adds to iteminfo (a mod's clones): a store row or
    #: list on another table may name them
    new_items: set[int] = set()
    with_new: list[set[int]] = []

    def _item_keys() -> set[int] | None:
        if not item_keys_cache:
            item_keys_cache.append(_iteminfo_keys(vanilla_extractor))
        keys = item_keys_cache[0]
        if keys is None or not new_items:
            return keys
        # every new drop asks: one set until the new items are others
        if not with_new or with_new[0] != new_items:
            with_new[:] = [set(new_items), keys | new_items]
        return with_new[1]

    dlc_items_cache: list = []

    def _dlc_items() -> set[int]:
        # items a DLC copy of iteminfo holds (for a true refusal only)
        if not dlc_items_cache:
            from cdumm.engine.runtime_apply import dlc_copy_keys
            dlc_items_cache.append(dlc_copy_keys(game_dir, "iteminfo")
                                   if game_dir else set())
        return dlc_items_cache[0]

    _item_keys.dlc_only = _dlc_items

    # The tables others name records of, when this Apply adds records to
    # them, are built before the tables that name them
    # (format3_207.ref_plan: iteminfo before the item groups and stores,
    # the strings, gimmicks and interactions before what names them), so
    # a change naming a record whose every add was refused is left out
    # with it. Tables that name each other's (or their own) records are
    # built until no key newly fails (format3_207.settle_group). A last
    # pass judges again what each table left at members that may name a
    # record, against the keys that failed after it was built, and the
    # refusals a later add took the ground from (_closing_pass). Each
    # table is emitted once, from its final build.
    from cdumm.engine import format3_207 as E
    from cdumm.engine import format3_207_catalog as CAT

    def _base(t: str) -> str:
        return _strip_pabgb(t).rsplit("/", 1)[-1]

    #: stem -> record key -> the refused adds of it
    failed: dict[str, dict[int, E.FailedAdd]] = {}
    built: dict[str, E.TableResult] = {}
    crashed: dict[str, Exception] = {}
    known_keys: dict[str, set[int]] = {}

    def _count_failed(t: str, res: E.TableResult) -> set[int]:
        if not any(bi.intent.op in ("clone_record", "new_record")
                   for bi, _why in res.refused):
            return set()        # no add refused: nothing failed
        if t not in known_keys:
            known_keys[t] = _failed_keys(t, batch_206[t], game_dir)
        got = E.failed_adds(res, known_keys[t], failed)
        old = failed.get(_base(t), {})
        failed[_base(t)] = {**got, **old}      # the first reason sticks
        return set(got) - set(old)

    def _crashed(t: str, e: Exception) -> E.TableResult:
        crashed[t] = e
        res = E.TableResult(_base(t))
        res.refused = [(bi, f"processing '{t}' failed ({e})")
                       for bi in batch_206[t]["items"]]
        built[t] = res
        return res

    for b in batch_206.values():
        b["in_place"] = in_place

    #: the keys this Apply's adds name: only these can fail
    add_keys = {k for t in batch_206 for bi in batch_206[t]["items"]
                for k in [E.add_key(bi.intent)] if k is not None}
    #: the write policy of the game's tables here (its reference catalog)
    policy = _policy_of(batch_206)
    layouts = policy.game if policy is not None else None
    if add_keys and layouts and not CAT.load(layouts):
        logger.warning(
            "Format 3: no reference catalog for game tables %s; a change "
            "naming a record whose add was refused is left out only when "
            "no table of the game holds that key", layouts)
    live_cache: dict[str, set[int]] = {}

    def _live_keys(s: str) -> set[int]:
        """The keys of table ``s``: the game's (its header), a DLC
        copy's, and those a build in this Apply added."""
        ks = live_cache.get(s)
        if ks is None:
            ks = _game_keys(s, vanilla_extractor, game_dir)
            live_cache[s] = ks
        more = [r.added for t2, r in built.items()
                if r.added and _base(t2) == s]
        return ks.union(*more) if more else ks

    def _live_in(t: str, v: int) -> bool:
        return v in _live_keys(t)

    # (what the refusal of a key the game doesn't have here can say)
    from cdumm.engine.runtime_apply import installed_dlcs
    _live_in.no_dlc = bool(game_dir) and not installed_dlcs(game_dir)

    all_live: list[set[int]] = []

    def _live_any(v: int) -> bool:
        if not all_live:
            acc: set[int] = set()
            for s in _live_stems(layouts, policy, game_dir):
                if s not in live_cache:
                    live_cache[s] = _game_keys(s, vanilla_extractor,
                                               game_dir)
                acc |= live_cache[s]
            all_live.append(acc)
        return v in all_live[0] or any(v in r.added for r in built.values())

    from cdumm.engine.paloc_strings_207 import WordCheck
    #: stem -> the keys this Apply's adds name there
    adds_of: dict[str, set[int]] = {}
    for t in batch_206:
        for bi in batch_206[t]["items"]:
            k = E.add_key(bi.intent)
            if k is not None:
                adds_of.setdefault(_base(t), set()).add(k)
    #: target -> the (stem, key) of this Apply's adds that its last build
    #: took by a name whose value has to be such a key
    named: dict[str, set[tuple[str, int]]] = {}
    building: list[str] = []

    def _new_in(s: str, v: int) -> bool:
        if v not in adds_of.get(s, ()):
            return False
        named[building[-1]].add((s, v))
        return True

    def _named_gone(t: str) -> bool:
        """An add ``t`` was built to name was refused after all."""
        return any(v in failed.get(s, {}) and not _live_in(s, v)
                   for s, v in named.get(t, ()))

    guard = {"live_in": _live_in, "live_any": _live_any,
             "add_keys": add_keys, "new_in": _new_in}
    if game_dir:
        guard["words"] = WordCheck(db, Path(game_dir), in_place=in_place)
    #: target -> the (stem, key) pairs counted failed when it was built
    snap: dict[str, set[tuple[str, int]]] = {}

    def _failed_pairs() -> set[tuple[str, int]]:
        return {(s, k) for s, d in failed.items() for k in d}

    def _build(t: str, capture: bool) -> tuple[E.TableResult, set[int]]:
        snap[t] = _failed_pairs()
        named[t] = set()
        building[:] = [t]
        apply_progress.stage(f"Building game table {_base(t)}")
        try:
            res = _build_206(t, batch_206[t], _item_keys, game_dir, failed,
                             capture, guard)
            crashed.pop(t, None)
            built[t] = res
        except Exception as e:  # EXPAND NEVER RAISES
            logger.exception("Format 3 on table %s crashed", t)
            res = _crashed(t, e)
        if _base(t) == "iteminfo":
            # the items of this build only (a build again replaces them)
            new_items.clear()
            if res.changes:
                new_items.update(res.added)
        return res, _count_failed(t, res)

    def _rejudge(u: str, keys: set[int]) -> bool:
        """A value ``u``'s build left at a member that may name a record
        is one of ``keys`` and is refused there now."""
        r = built.get(u)
        if r is None or u in crashed:
            return False
        if _named_gone(u):
            return True
        cat = CAT.catalog_for(_base(u), r.layouts)
        for v in keys & r.ref_seen.keys():
            for m in r.ref_seen[v]:
                if CAT.judge(cat.get(m, CAT.UNKNOWN), v, failed, _live_in,
                             _live_any) is not None:
                    return True
        return False

    stems = list(dict.fromkeys(_base(t) for t in batch_206))
    #: the tables this Apply adds records to: only edges into them order
    #: the builds (nothing can name a failed key of another table)
    adds_to = {_base(t) for t in batch_206
               if any(bi.intent.op in ("clone_record", "new_record")
                      for bi in batch_206[t]["items"])}
    #: keep what each build leaves at members that may name a record
    #: (only when something can fail)
    capture = bool(add_keys)
    plan = E.ref_plan(stems, adds_to, layouts)
    for group in plan:
        targets = [t for s in group for t in batch_206 if _base(t) == s]
        if not E.ref_cyclic(group, adds_to, layouts):
            for t in targets:
                _build(t, capture)
            continue
        adds = sum(1 for t in targets for bi in batch_206[t]["items"]
                   if bi.intent.op in ("clone_record", "new_record"))
        try:
            E.settle_group(targets, lambda t: _build(t, capture), _rejudge,
                           _base, failed, cap=2 + adds)
        except Exception as e:  # EXPAND NEVER RAISES; nothing of the group
            logger.exception("Format 3 on tables %s crashed",
                             ", ".join(targets))
            for t in targets:
                _count_failed(t, _crashed(t, e))
                if _base(t) == "iteminfo":
                    new_items.clear()

    if capture:
        order = [t for g in plan for s in g for t in batch_206
                 if _base(t) == s]
        n = _closing_pass(order, built, crashed, failed, snap, _base,
                          _rejudge, _live_in, _live_any,
                          lambda t: _build(t, capture),
                          named_gone=_named_gone,
                          cap=2 + sum(1 for t in batch_206
                                      for bi in batch_206[t]["items"]
                                      if E.add_key(bi.intent) is not None))
        for t in n.get("gave_up", ()):
            _count_failed(t, _crashed(t, RuntimeError(
                "the reference check didn't settle")))
            if _base(t) == "iteminfo":
                new_items.clear()
        logger.debug("Format 3 reference closing pass: %d build(s) again "
                     "(%s)", n["builds"], ", ".join(n["tables"]) or "none")
    for r in built.values():
        r.ref_seen = {}
    if results_out is not None:
        results_out.update((t, (batch_206[t]["items"], r))
                           for t, r in built.items())

    for target in batch_206:
        b = batch_206[target]
        try:
            if target in crashed:
                raise crashed[target]
            written = _emit_206(target, b, built[target], aggregated,
                                warnings_out, participating_mod_ids,
                                refused_206_out, game_dir)
        except Exception as e:  # EXPAND NEVER RAISES
            if target not in crashed:
                logger.exception("Format 3 on table %s crashed", target)
            names = ", ".join(repr(n) for n, _c in b["mods"].values())
            if warnings_out is not None:
                warnings_out.append(
                    f"Format 3 mod(s) {names} could not apply: processing "
                    f"'{target}' failed ({e}). The rest of the apply "
                    f"continued.")
            n_mods_skipped += len(b["mods"])
            continue
        for mid in b["mods"]:
            if written.get(mid):
                n_mods_changed += 1
            else:
                n_mods_skipped += 1
        nb = sum(len(c.get("patched", "")) // 2
                 for c in aggregated.get(target, [])
                 if c.get("_f3_206_table"))
        if nb:
            files_touched.add(target)
            n_bytes_changed += nb

    # Summary line, INFO level so bug reports auto-include it.
    # The single line summarizes "did the feature do anything?" so
    # users + maintainers can answer that question from the log
    # without digging into per-mod debug entries.
    logger.info(
        "Format 3 apply: %d mod(s) processed, %d byte(s) changed "
        "across %d file(s), %d mod(s) skipped (see warnings).",
        n_mods_processed, n_bytes_changed,
        len(files_touched), n_mods_skipped,
    )


def leave_out_dlc_only(mod_id: int, mod_name: str, target: str, n: int,
                       why: str, warnings_out: list[str] | None,
                       refused_206_out: list[dict] | None, *,
                       byte_patch: bool = False, whole: bool = False
                       ) -> None:
    """Say that ``n`` changes of a mod to a table only a DLC has are left
    out, and why. ``byte_patch``: they are a JSON byte patch's; ``whole``:
    the mod ships the table whole. Nothing else of the Apply is affected."""
    msg = (f"Mod '{mod_name}': its whole {_strip_pabgb(target)} table was "
           f"left out: {why}") if whole else (
        f"Byte-patch mod '{mod_name}': {n} change(s) to '{target}' left "
        f"out: {why}") if byte_patch else (
        f"Format 3 mod '{mod_name}': {n} intent(s) on '{target}' left "
        f"out: {why}")
    logger.warning("%s", msg)
    if warnings_out is not None:
        warnings_out.append(msg)
    if refused_206_out is not None:
        refused_206_out.append({
            "mod_id": mod_id, "mod_name": mod_name, "target": target,
            "refused": n, "intents": n, "written": 0, "reasons": [why],
            "dlc_only": True})


def check_whole_mod(json_path: Path, name: str,
                    vanilla_extractor: VanillaExtractor, game_dir=None,
                    ) -> dict[str, list[tuple[Format3Intent, str | None]]]:
    """What the Apply would do with the Format 3 mod ``json_path`` alone,
    all of its tables together: per game 2.06+ table (lower-case stem),
    the mod's intents in file order, each with why it is refused, or None.

    One table on its own can't tell that a change names a record the mod
    adds to another table and that add is refused there; the Apply's own
    build of the whole mod does. Writes nothing."""
    import sqlite3
    from types import SimpleNamespace
    con = sqlite3.connect(":memory:")
    try:
        con.execute("CREATE TABLE mods (id INTEGER, name TEXT, json_source "
                    "TEXT, priority INTEGER, enabled INTEGER)")
        con.execute("INSERT INTO mods VALUES (1, ?, ?, 1, 1)",
                    (name, str(json_path)))
        results: dict[str, tuple] = {}
        expand_format3_into_aggregated(
            {}, {}, SimpleNamespace(connection=con), vanilla_extractor,
            game_dir=game_dir, results_out=results)
    finally:
        con.close()
    out: dict[str, list[tuple[Format3Intent, str | None]]] = {}
    for target, (items, res) in results.items():
        why: dict[int, str] = {}
        for bi, reason in res.refused:
            why.setdefault(bi.seq, reason)
        stem = _strip_pabgb(target).rsplit("/", 1)[-1].lower()
        out.setdefault(stem, []).extend(
            (bi.intent, why.get(bi.seq)) for bi in items)
    return out


#: A mod's byte patch taken out for translation (the same key as
#: ``runtime_apply`` / ``inplace_install``'s ``BYTEPATCH_TAKEN_TAG``).
BYTEPATCH_TAKEN_TAG = "_bp206_taken"
#: Keys CDUMM's own writers put on changes; a change carrying one isn't a
#: mod's byte patch.
_CDUMM_TAGS = ("_f3_206", "_f3_rebuild", "_f3_206_rebuild", "_f3_206_ops",
               "_f3_206_table")


def _take_byte_patches_206(aggregated: dict[str, list[dict]],
                           vanilla_extractor: VanillaExtractor,
                           missing_out: dict[int, list[tuple[str, int]]]
                           | None = None) -> dict[int, list[tuple]]:
    """Mods' JSON byte patches on game 2.06+ tables, taken out of
    ``aggregated``: ``{mod_id: [(target, game_file, changes)]}`` (each
    change marked with its patch's signature: a mod's changes to one table
    stay together).

    A ``game_file`` counts when its table's (``<stem>.pabgb``) vanilla
    header is a 2.06+ one and the path is the table's own (its vanilla
    bytes are the table's), its header's, or a DLC copy's. What of them
    can't be translated is refused by name (``_no_translation``), so it
    never stops the other mods. Anything else stays where it is, for the
    byte patcher's own gates.

    Patches on a table only a DLC has, body or header, when the DLC isn't
    there (or can't be read): taken out into ``missing_out`` as
    ``{mod_id: [(target, number of changes)]}``.
    """
    from cdumm.engine.runtime_apply import is_dlc_path
    out: dict[int, list[tuple[str, str, list[dict]]]] = {}
    for gf in list(aggregated):
        if not is_table_path(gf):
            continue
        only = format3_206.dlc_only_target(gf)
        if only is not None and missing_out is not None \
                and not _readable(vanilla_extractor, only):
            _keep, gone = _own_and_mods(aggregated.pop(gf))
            for mid, chs in gone.items():
                missing_out.setdefault(mid, []).append((only, len(chs)))
            continue
        target = only or f"{strip_table_ext(gf)}.pabgb"
        try:
            van = vanilla_extractor(target)
            if van is None or not format3_206.is_206_header(van[1]):
                continue
            path = gf.replace("\\", "/")
            if is_body_path(gf) and not is_dlc_path(gf) \
                    and path.rsplit("/", 1)[-1].lower() != target:
                own = vanilla_extractor(path)
                if own is None or own[0] != van[0]:
                    continue
        except Exception:
            logger.debug("byte patch on %s not taken", gf, exc_info=True)
            continue
        keep, take = _own_and_mods(aggregated[gf])
        if not take:
            continue
        if keep:
            aggregated[gf] = keep
        else:
            del aggregated[gf]
        for mid, chs in take.items():
            out.setdefault(mid, []).append((target, gf, chs))
    return out


def _readable(vanilla_extractor: VanillaExtractor, target: str) -> bool:
    """``target``'s pair can be read (False for a DLC that isn't there)."""
    try:
        return vanilla_extractor(target) is not None
    except Exception:
        logger.warning("%s couldn't be read", target, exc_info=True)
        return False


def _own_and_mods(changes: list[dict]
                  ) -> tuple[list[dict], dict[int, list[dict]]]:
    """``changes`` split into CDUMM's own and the mods' byte patches (by
    mod id), the latter tagged as taken. They are marked on the dict
    itself, which the Apply's pre-expansion copy shares: the byte-patch
    gates then know one was taken and translated (or refused with a
    reason), not lost."""
    keep: list[dict] = []
    take: dict[int, list[dict]] = {}
    for c in changes:
        mid = c.get("_source_mod_id") if isinstance(c, dict) else None
        if mid is None or any(c.get(k) for k in _CDUMM_TAGS):
            keep.append(c)
            continue
        c[BYTEPATCH_TAKEN_TAG] = True
        take.setdefault(mid, []).append(c)
    return keep, take


def _no_translation(gf: str, target: str, headers: set[str]) -> str | None:
    """Why no change of a mod's byte patch on table path ``gf`` can be
    translated, or None. ``headers``: the tables whose header it patches."""
    from cdumm.engine.runtime_apply import is_dlc_path
    if is_dlc_path(gf) and not format3_206.dlc_only_target(gf):
        return ("it is the DLC's copy of the table, which CDUMM only changes "
                "together with the game's own table")
    if not is_body_path(gf):
        return ("it is the table's header, the list of where each record "
                "is, which only CDUMM's own table writer can change")
    if target in headers:
        return ("the mod also changes the table's header, so its changes "
                "move records, which a value change can't express")
    return None


@dataclass
class TablePatches:
    """What Apply makes of a JSON byte patch's data table changes
    (``judge_table_patches``)."""
    #: the installed game, as a message names it
    game: str
    #: names of the tables it changes
    tables: list[str]
    #: how many changes it makes to them, and how many can't be applied
    n: int
    lost: int
    #: why not, each starting with its table's name
    why: list[str]
    #: the ``game_file``s these are the changes of, as the mod writes them
    files: set[str]
    #: ... and those of a table some change to which can be applied
    fits: set[str]
    #: whether the mod changes other files too
    others: bool


def byte_patch_note(db, mod_id: int, patch_data: dict, game_dir) -> str:
    """What Apply will do with the data table changes of a JSON byte patch
    that was just imported as mod ``mod_id``, for the import's message:
    how many can be applied, and why the others can't. Empty when it
    changes no game 2.06+ table."""
    row = db.connection.execute(
        "SELECT name, json_source FROM mods WHERE id = ?",
        (mod_id,)).fetchone()
    got = judge_table_patches(mod_id, *row, patch_data, game_dir) \
        if row else None
    if got is None:
        return ""
    tables = ", ".join(got.tables)
    if not got.lost:
        return (f"All {got.n} change(s) to the game's data tables ({tables}) "
                f"can be applied on {got.game}.")
    shown = "\n".join(f"- {w}" for w in got.why[:4])
    if len(got.why) > 4:
        shown += f"\n- and {len(got.why) - 4} more reason(s), in the log"
    rest = (" The mod's other changes are not affected."
            if got.lost < got.n or got.others else "")
    return (f"{got.lost} of {got.n} change(s) to the game's data tables "
            f"({tables}) can't be applied on {got.game}, so CDUMM leaves "
            f"them out:\n{shown}{chr(10) if rest else ''}{rest.strip()}")


def judge_table_patches(mod_id: int, name: str, source, patch_data: dict,
                        game_dir) -> TablePatches | None:
    """What Apply will do with the changes of mod ``name``'s JSON byte patch
    to the game's data tables, or None when it changes no game 2.06+
    table. ``source``: where its words about the game version are read
    (``_stated_text``)."""
    from cdumm.engine.runtime_apply import dlc_only_missing, dlc_only_pair
    from cdumm.engine.v2_to_format3 import _load_vanilla_table
    agg: dict[str, list[dict]] = {}
    others = 0
    for p in patch_data.get("patches") or []:
        gf = str(p.get("game_file") or "") if isinstance(p, dict) else ""
        chs = [c for c in (p.get("changes") or []) if isinstance(c, dict)] \
            if gf else []
        if not is_table_path(gf):
            others += len(chs)
            continue
        agg.setdefault(gf, []).extend(
            {**{k: v for k, v in c.items() if k not in _CDUMM_TAGS},
             "_source_mod_id": mod_id}
            for c in own_signature({**p, "changes": chs}))
    if not agg:
        return None

    def vanilla(name: str):
        if format3_206.dlc_only_target(name):
            return dlc_only_pair(game_dir, name)
        return (_load_vanilla_table(Path(game_dir), name),
                _load_vanilla_table(Path(game_dir), header_path_for(name)))

    files = set(agg)
    missing: dict[int, list[tuple[str, int]]] = {}
    groups = _take_byte_patches_206(agg, vanilla, missing).get(mod_id) or []
    gone = missing.get(mod_id) or []
    if not groups and not gone:
        return None
    refused: list[dict] = []
    _translate_byte_patch_mod(mod_id, name, source, groups, {}, {}, vanilla,
                              None, refused, game_dir)
    refused += [{"target": t, "refused": k,
                 "reasons": [dlc_only_missing(game_dir, t)]} for t, k in gone]
    game = format3_206.game_label(game_dir)
    n = sum(len(g[2]) for g in groups) + sum(k for _t, k in gone)
    lost = sum(r["refused"] for r in refused)
    left = Counter()
    for t, _gf, chs in groups:
        left[t] += len(chs)
    for r in refused:
        left[r["target"]] -= r["refused"]
    gfs = [g[1] for g in groups]
    why = []
    for r in refused:
        for line in r["reasons"]:
            for gf in gfs:
                line = line.replace(f"'{name}': {gf}: ", "", 1)
            why.append(f"{r['target'].rsplit('.', 1)[0]}: {line}")
    return TablePatches(
        game, sorted({t.rsplit(".", 1)[0] for t, *_ in (*groups, *gone)}),
        n, lost, why, files - set(agg),
        {gf for t, gf, _chs in groups if left[t] > 0}, bool(others or agg))


def _add_whole_table(w, batch_206: dict[str, dict],
                     vanilla_extractor: VanillaExtractor,
                     warnings_out: list[str] | None) -> None:
    """Add the intents of a table a mod ships whole to its table's batch."""
    from cdumm.engine.format3_207 import BatchIntent
    b = batch_206.get(w.target)
    if b is None:
        vanilla = vanilla_extractor(w.target)
        if vanilla is None:
            if warnings_out is not None:
                warnings_out.append(
                    f"Mod '{w.mod_name}': its whole "
                    f"{_strip_pabgb(w.target)} table was left out: the "
                    f"game's own table couldn't be read. Run Fix Everything, "
                    f"then Apply again.")
            return
        b = batch_206[w.target] = {"vanilla": vanilla, "items": [],
                                   "mods": {}}
    for it in w.intents:
        b["items"].append(BatchIntent(w.mod_id, w.mod_name,
                                      len(b["items"]), it, whole=True))
    b["mods"].setdefault(w.mod_id, [w.mod_name, 0])
    b["mods"][w.mod_id][1] += len(w.intents)


def _translate_byte_patch_mod(mod_id: int, mod_name: str, json_source,
                              groups: list[tuple],
                              batch_206: dict[str, dict], ctx: dict,
                              vanilla_extractor: VanillaExtractor,
                              warnings_out: list[str] | None,
                              refused_206_out: list[dict] | None,
                              game_dir=None) -> None:
    """One byte-patch mod's changes on game 2.06+ tables, translated into
    intents appended to ``batch_206`` (``bytepatch_translate``). What
    can't be translated is reported, never put back for the byte patcher
    (it would refuse the whole Apply)."""
    from cdumm.engine import bytepatch_translate as T
    from cdumm.engine.format3_207 import BatchIntent
    from cdumm.engine.source_bank import SourceBank
    from cdumm.engine.table_lazy_206 import open_lazy
    if "bank" not in ctx:
        ctx["bank"] = SourceBank.from_env(extra=_fetched_bank_dirs())
    stated = _stated_text(json_source, mod_name)
    headers = {t for t, gf, *_ in groups if is_header_path(gf)}
    for target, gf, changes in groups:
        clean = [{k: v for k, v in c.items()
                  if k not in ("_needs_reanchor", BYTEPATCH_TAKEN_TAG)}
                 for c in changes]
        try:
            got = ctx.get(("lazy", target))
            if got is None:
                body, header = vanilla_extractor(target)
                lazy, why = open_lazy(_strip_pabgb(target), body, header)
                game = format3_206.game_label(
                    game_dir, policy=format3_206.policy_for(
                        _strip_pabgb(target), body, header))
                got = ctx[("lazy", target)] = (lazy, why, game, body, header)
            lazy, why, game, body, header = got
            no = _no_translation(gf, target, headers)
            if no is not None:
                res = T.GroupResult(mod_id, mod_name, gf,
                                    _strip_pabgb(target), len(clean))
                res.refusals.append(T.Refusal(
                    "R-NOTARGET", list(range(len(clean))),
                    f"'{mod_name}': {gf}: {no}"))
            elif lazy is None:
                res = T.GroupResult(mod_id, mod_name, gf,
                                    _strip_pabgb(target), len(clean))
                res.refusals.append(T.Refusal(
                    "R-NOTARGET", list(range(len(clean))),
                    f"'{mod_name}': {gf}: CDUMM can't yet write "
                    f"{_strip_pabgb(target)} on {game} ({why}), so no "
                    f"change to it can be applied"))
            else:
                apply_progress.stage(f"Reading the {_strip_pabgb(target)} "
                                     f"changes of "
                                     f"'{apply_progress.short(mod_name)}'")
                res = T.translate_group(mod_id, mod_name, gf, clean, lazy,
                                        bank=ctx["bank"], stated=stated,
                                        game=game)
        except Exception as e:
            logger.exception("byte patch translation of %r on %s crashed",
                             mod_name, gf)
            why = (f"'{mod_name}': {gf}: its byte patches couldn't be "
                   f"translated for this game version ({e}), so none of "
                   f"them was applied")
            if warnings_out is not None:
                warnings_out.append(f"Byte-patch mod {why}. The rest of the "
                                    f"apply continued.")
            if refused_206_out is not None:
                refused_206_out.append({
                    "mod_id": mod_id, "mod_name": mod_name,
                    "target": target, "refused": len(clean),
                    "intents": len(clean), "written": 0,
                    "reasons": [why]})
            continue
        lines = res.messages(game)
        for line in lines:
            logger.info("byte patch translation: %s", line)
        if res.emitted:
            b = batch_206.setdefault(target, {
                "vanilla": (body, header), "items": [], "mods": {}})
            bp = b.setdefault("bytepatch", set())
            for em in res.emitted:
                b["items"].append(BatchIntent(mod_id, mod_name,
                                              len(b["items"]), em.intent))
                bp.add(id(em.intent))
            b["mods"].setdefault(mod_id, [mod_name, 0])
            b["mods"][mod_id][1] += len(res.emitted)
        if res.refusals:
            reasons = lines[:-1]
            need = _fetch_need(res, mod_id, mod_name, gf, stated, game)
            if need is not None:
                reasons.append(FETCH_HINT)
            if warnings_out is not None:
                shown = "; ".join(reasons[:6])
                if len(reasons) > 6:
                    shown += f"; and {len(reasons) - 6} more"
                warnings_out.append(
                    f"Byte-patch mod '{mod_name}': {res.translated} of "
                    f"{res.n} change(s) to {gf} applied as field edits on "
                    f"{game}; the rest were refused. {shown}")
            if refused_206_out is not None:
                refused_206_out.append({
                    "mod_id": mod_id, "mod_name": mod_name,
                    "target": target, "refused": len(res.refused_changes()),
                    "intents": res.n, "written": res.translated,
                    "reasons": reasons,
                    **({"fetch": need} if need is not None else {})})


#: Added to a byte-patch refusal that fetching an old game version's
#: tables from Steam could change (``steam_fetch``).
FETCH_HINT = ("CDUMM can fetch old game data from Steam with your own Steam "
              "account, which may not make this mod work: use “Fetch old "
              "game data” here or on the mod's card.")


def _fetched_bank_dirs() -> list:
    """The player's Steam source bank (``steam_fetch.bank``), after any
    ``CDUMM_SOURCE_BANK`` folders."""
    try:
        from cdumm.steam_fetch.bank import default_bank_dir
        return [default_bank_dir()]
    except Exception:
        logger.debug("no Steam source bank folder", exc_info=True)
        return []


def _fetch_need(res, mod_id: int, mod_name: str, gf: str,
                stated: str, game: str = "") -> dict | None:
    """A ``steam_fetch.plan.FetchNeed`` (as a dict, it crosses the
    worker-process pipe) when ``res`` was refused for want of another
    game version's table, else None. ``game``: the installed game
    (``format3_206.game_label``); a mod naming only that version needs no
    fetch."""
    reason = res.fetch_reason()
    if reason is None:
        return None
    need = {"mod_id": mod_id, "mod_name": mod_name, "stem": res.stem,
            "game_file": gf, "reason": reason,
            "versions": list(res.unheld) if reason == "R-UNHELD" else [],
            "stated": stated, "installed": _installed_version(game)}
    return need if _fetch_offerable(need) else None


def _installed_version(game: str) -> str:
    """``"game 2.07.03"`` -> ``"2.07.03"``; "" for a label that names no
    one version ("game 2.06 or later")."""
    m = re.match(r"game (\d+\.\d+(?:\.\d+)?)(?:$| \()", game or "")
    return m.group(1) if m else ""


def _fetch_offerable(need: dict) -> bool:
    """Whether the fetch dialog would have anything to offer for ``need``
    (a build CDUMM knows the Steam files of, or no stated version, so the
    player can pick one). A mod naming only the installed version, versions
    with no known manifest id, or versions whose table was already fetched
    (it didn't help, or the mod wouldn't be refused) gets no fetch hint and
    opens no dialog. True when the build table can't be read: the dialog
    then says what it can't do."""
    try:
        from cdumm.steam_fetch.bank import default_bank_dir
        from cdumm.steam_fetch.builds import load_builds
        from cdumm.steam_fetch.plan import FetchNeed, offer_plan, offerable
        bank = default_bank_dir()
        return offerable(offer_plan([FetchNeed.from_dict(need)],
                                    load_builds(bank), bank))
    except Exception:
        logger.debug("fetch plan unread", exc_info=True)
        return True


def _stated_text(json_source, mod_name: str) -> str:
    """The mod's own words about the game it is for: ``modinfo``'s and the
    top level's title, name, description and ``game_version`` (as ``game
    <it>``), the file name, one per line. Not the mod's own ``version``:
    that is the mod's number, not the game's. ``json_source``: the mod's
    JSON, as its path or as (its name, what it holds)."""
    parts = [mod_name or ""]
    try:
        if isinstance(json_source, tuple):
            file, doc = json_source
        else:
            p = Path(json_source) if json_source else None
            doc = None
            if p is not None and p.is_file():
                import json
                doc = json.loads(p.read_text(encoding="utf-8-sig"))
                file = p.name
        if doc is not None:
            parts.append(file)
            for d in (doc, doc.get("modinfo") or {}):
                if isinstance(d, dict):
                    for k in ("title", "name", "description"):
                        if isinstance(d.get(k), str):
                            parts.append(d[k])
                    gv = d.get("game_version")
                    if isinstance(gv, str) and gv.strip():
                        parts.append(f"game {gv.strip()}")
    except Exception:
        logger.debug("mod text unread", exc_info=True)
    return "\n".join(parts)


def _iteminfo_keys(vanilla_extractor) -> set[int] | None:
    """The record keys of the game's iteminfo (its .pabgh), or None when
    it can't be read: new store rows name items by these."""
    from cdumm.semantic.table_frame import parse_header_206
    try:
        got = vanilla_extractor("iteminfo.pabgb")
    except Exception:  # None means "not checked"
        logger.debug("iteminfo not read for the item check", exc_info=True)
        return None
    if got is None or not format3_206.is_206_header(got[1]):
        return None
    fr = parse_header_206(got[1], got[0], 4)
    return {e.key for e in fr.entries} if fr is not None else None


def _intent_label(it: Format3Intent) -> str:
    from cdumm.engine.match_207 import shorten
    where = it.entry or (it.match and f"match {shorten(it.match)}") or it.key
    if it.op in ("clone_record", "new_record", "delete_record"):
        return f"{where} ({it.op})"
    return f"{where}.{it.field}"


def _paloc_names(target_pairs) -> dict[str, tuple[int, int]]:
    """Per .paloc target of one mod: how many strings it gives there
    (by key), and how many of those keys the mod's data-table intents
    name as a whole number anywhere in their values (a cloned item's
    item_name.index, ...)."""
    keys: dict[str, set[int]] = {}
    for target, intents in target_pairs:
        if not str(target).lower().endswith(".paloc"):
            continue
        ks = keys.setdefault(target, set())
        for it in intents:
            e = str(it.entry or "").strip()
            if e.isdigit():
                ks.add(int(e))
    if not keys:
        return {}
    used: set[int] = set()

    def walk(v) -> None:
        if isinstance(v, bool):
            return
        if isinstance(v, int):
            used.add(v)
        elif isinstance(v, str) and v.strip().isdigit():
            used.add(int(v.strip()))
        elif isinstance(v, dict):
            for x in v.values():
                walk(x)
        elif isinstance(v, (list, tuple)):
            for x in v:
                walk(x)
    for target, intents in target_pairs:
        if str(target).lower().endswith(".paloc"):
            continue
        for it in intents:
            walk(it.new)
            if it.clone:
                walk([p.get("new") for p in it.clone.get("patches", [])])
                # a record given whole names its strings in its template
                walk(it.clone.get("template"))
    return {t: (len(ks), len(ks & used)) for t, ks in keys.items()}


def _expand_206_batch(target: str, b: dict,
                      aggregated: dict[str, list[dict]],
                      warnings_out: list[str] | None,
                      participating_mod_ids: set | None,
                      refused_206_out: list[dict] | None,
                      item_keys, game_dir=None,
                      added_out: set[int] | None = None,
                      failed: dict | None = None
                      ) -> dict[int, int]:
    """Every mod's intents on one listed game 2.06+ table, built
    (``_build_206``) and emitted (``_emit_206``). ``failed``: as for
    ``format3_207.build_table_207``; ``added_out`` takes the keys of the
    records the build added. Returns intents written per mod id.
    """
    res = _build_206(target, b, item_keys, game_dir, failed)
    if added_out is not None and res.changes:
        added_out.update(res.added)
    return _emit_206(target, b, res, aggregated, warnings_out,
                     participating_mod_ids, refused_206_out, game_dir)


def _build_206(target: str, b: dict, item_keys, game_dir=None,
               failed: dict | None = None, capture: bool = False,
               guard: dict | None = None):
    """Every mod's intents on one listed game 2.06+ table, through
    ``format3_207.build_table_207`` (no side effects): the
    ``TableResult``. ``guard``: ``live_in``, ``live_any``, ``add_keys``
    and ``new_in`` for the reference check."""
    from cdumm.engine import format3_207 as E
    body, header = b["vanilla"]
    stem = _strip_pabgb(target)
    game = format3_206.game_label(
        game_dir, policy=format3_206.policy_for(stem, body, header))
    dlc_cache: list = []

    def _dlc_keys() -> set[int]:
        if not dlc_cache:
            from cdumm.engine.runtime_apply import dlc_copy_keys
            base = stem.rsplit("/", 1)[-1]
            # (a table only a DLC has is built from the DLC's own file)
            dlc_cache.append(dlc_copy_keys(game_dir, base)
                             if game_dir and not format3_206.dlc_only(base)
                             else set())
        return dlc_cache[0]

    copies: list = []

    def _dlc_copies() -> list[tuple[str, bytes, bytes]]:
        if not copies:
            from cdumm.engine.runtime_apply import dlc_copy_tables
            base = stem.rsplit("/", 1)[-1]
            copies.append([] if format3_206.dlc_only(base)
                          else dlc_copy_tables(game_dir, base))
        return copies[0]

    if format3_206.dlc_only(stem.rsplit("/", 1)[-1]) and guard:
        # (such a table isn't in the changes the string step reads)
        guard = {k: v for k, v in guard.items() if k != "words"}

    pre: dict[tuple[int, int], str] = b.get("pre_refused", {})
    left_out = [(bi, pre[(bi.mod_id, bi.seq)]) for bi in b["items"]
                if (bi.mod_id, bi.seq) in pre]

    def _build(items: list) -> E.TableResult:
        return E.build_table_207(
            target, body, header, items, game=game, item_keys=item_keys,
            dlc_keys=_dlc_keys, dlc_copies=_dlc_copies if game_dir else None,
            failed=failed, capture=capture, left_out=left_out,
            in_place=b.get("in_place", False), **(guard or {}))

    def _mirror(res: E.TableResult) -> dict[tuple[int, int], str]:
        # the translated byte patches a DLC copy of the table can't take
        try:
            got = _dlc_copies() if game_dir else []
        except Exception:   # the Apply's DLC mirror says so
            logger.debug("DLC copies of %s not read", stem, exc_info=True)
            return {}
        return E.raw_mirror_refusals(
            stem.rsplit("/", 1)[-1], body, header, res, got, game,
            item_keys=item_keys, failed=failed, guard=guard)

    # A translated byte patch changes a record whole or not at all
    # (bytepatch_translate), in every build of the table: this one is made
    # from the whole batch again each time the Apply asks for it.
    bp: set[int] = b.get("bytepatch", set())
    return E.build_whole_records(
        b["items"], {(bi.mod_id, bi.seq) for bi in b["items"]
                     if id(bi.intent) in bp}, _build, _mirror)


def _policy_of(batch_206: dict):
    """The first write policy whose pins one of the batch's tables
    matches (its game version names the reference catalog that checks
    the Apply), or None."""
    for t, b in batch_206.items():
        body, header = b["vanilla"]
        pol = format3_206.policy_for(
            _strip_pabgb(t).rsplit("/", 1)[-1], body, header)
        if pol is not None:
            return pol
    return None


def _live_stems(layouts: str | None, policy=None,
                game_dir=None) -> list[str]:
    """Every table whose keys count as live records for "a record of no
    table": the tables the reference catalog of ``layouts`` lists or
    names, every table ``policy`` pins (base and DLC copies), and every
    table a DLC folder of ``game_dir`` holds (some only a DLC has). The
    pins and the DLC folders keep this whole when no catalog ships for
    the build (or it doesn't load): every key of the game then still
    counts, so a value is refused only when no table holds it."""
    from cdumm.engine import format3_207_catalog as CAT
    cat = CAT.load(layouts)
    names = set(cat) | {t.removeprefix(CAT.LOOSE) for m in cat.values()
                        for ts in m.values() for t in ts}
    if policy is not None:
        names |= set(policy.tables)
        for pins in policy.dlc_tables.values():
            names |= set(pins)
    if game_dir:
        names |= _dlc_stems(game_dir)
    return sorted(names)


def _dlc_stems(game_dir) -> set[str]:
    """The tables (stems) the DLC folders under ``game_dir`` hold a copy
    of; empty when none can be read."""
    from cdumm.archive.paz_parse import parse_pamt
    out: set[str] = set()
    root = Path(game_dir) / "dlc"
    if not root.is_dir():
        return out
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        pamt = d / "0008" / "0.pamt"
        if not pamt.is_file():
            continue
        try:
            for e in parse_pamt(str(pamt), paz_dir=str(pamt.parent),
                                full_paths=True):
                fn = e.path.replace("\\", "/").rsplit("/", 1)[-1].lower()
                if fn.endswith(".staticinfobody"):
                    out.add(fn.split(".", 1)[0])
        except Exception:  # the DLC copies are only a refinement
            logger.debug("DLC tables of %s not read", d, exc_info=True)
    return out


def _game_keys(stem: str, vanilla_extractor, game_dir=None) -> set[int]:
    """The record keys of the game's table ``stem`` (its .pabgh, else
    the decoded table) and of every DLC copy of it; empty when none can
    be read."""
    from cdumm.semantic.table_frame import parse_header_206
    keys: set[int] = set()
    try:
        got = vanilla_extractor(f"{stem}.pabgb")
    except Exception:  # a table the game doesn't have
        logger.debug("%s not read", stem, exc_info=True)
        got = None
    if got is not None:
        try:
            fr = parse_header_206(got[1], got[0])
            if fr is not None:
                keys = {e.key for e in fr.entries}
            else:
                from cdumm.engine.table_lazy_206 import open_lazy
                lz, _why = open_lazy(stem, got[0], got[1])
                if lz is not None:
                    keys = {r.key for r in lz.table.records}
        except Exception:
            logger.debug("keys of %s not read", stem, exc_info=True)
    if game_dir:
        try:
            from cdumm.engine.runtime_apply import dlc_copy_keys
            keys |= dlc_copy_keys(game_dir, stem)
        except Exception:  # the DLC copies are only a refinement
            logger.debug("DLC keys of %s not read", stem, exc_info=True)
    return keys


def _closing_pass(order: list[str], built: dict, crashed: dict,
                  failed: dict, snap: dict, base_of, rejudge, live_in,
                  live_any, build, *, cap: int,
                  named_gone=lambda _t: False) -> dict:
    """After the plan: build a table again, in plan order, when a value
    it left at a member that may name a record failed after it was
    built and is refused there now (``rejudge``, and ``named_gone`` for
    the names that need a key of one table), or when a refusal it made no longer
    holds (the key was added in the end, or is now a record of another
    table the member may name). Keys counted failed that a final build
    added are taken back first. Repeated until nothing changes; after
    ``cap`` passes the tables still changing are given up (returned in
    ``gave_up``)."""
    from cdumm.engine import format3_207_catalog as CAT
    out = {"builds": 0, "tables": [], "gave_up": []}

    def take_back() -> None:
        for t in order:
            r = built.get(t)
            if r is None or t in crashed:
                continue
            d = failed.get(base_of(t))
            for k in set(d or ()) & r.added:
                d.pop(k, None)

    def stale(u: str) -> bool:
        r = built[u]
        cat = None
        for who, (t, v) in r.ref_hits.items():
            if v not in failed.get(t, {}):
                return True
            m = r.ref_ctx.get(who)
            if m is None:
                continue
            if cat is None:
                cat = CAT.catalog_for(base_of(u), r.layouts)
            if CAT.judge(cat.get(m, CAT.UNKNOWN), v, failed, live_in,
                         live_any) is None:
                return True
        return False

    for _ in range(cap + 1):
        take_back()
        changed: list[str] = []
        for u in order:
            if u not in built or u in crashed:
                continue
            now = {(s, k) for s, d in failed.items() for k in d}
            newer = {k for _s, k in now - snap.get(u, set())}
            if (newer and rejudge(u, newer)) or named_gone(u) or stale(u):
                build(u)
                changed.append(u)
        if not changed:
            return out
        out["builds"] += len(changed)
        out["tables"] += changed
    logger.warning("Format 3: the reference check didn't settle for %s; "
                   "nothing of them is written", ", ".join(changed))
    out["gave_up"] = changed
    return out


def _failed_keys(target: str, b: dict, game_dir=None) -> set[int]:
    """The keys an add to ``target`` never fails on: the vanilla table's
    and those a DLC copy of it holds (the record is there)."""
    from cdumm.engine.table_lazy_206 import open_lazy
    base = _strip_pabgb(target).rsplit("/", 1)[-1]
    body, header = b["vanilla"]
    keys: set[int] = set()
    lz, _why = open_lazy(base, body, header)
    if lz is not None:
        keys = {r.key for r in lz.table.records}
    if game_dir:
        try:
            from cdumm.engine.runtime_apply import dlc_copy_keys
            keys |= dlc_copy_keys(game_dir, base)
        except Exception:  # the DLC copies are only a refinement
            logger.debug("DLC keys of %s not read", base, exc_info=True)
    return keys


def _some(labels: list[str], most: int = 3) -> str:
    """``labels``, the ones past the first few as a number."""
    if len(labels) <= most + 1:
        return ", ".join(labels)
    return ", ".join(labels[:most]) + f", and {len(labels) - most} more"


def _new_records(target: str, b: dict, res, mod_id: int, game_dir
                 ) -> tuple[int, int]:
    """How many records the mod wanted to add to the table, and how many
    of them aren't in the game (one another mod adds is)."""
    from cdumm.engine.format3_207 import add_key
    adds = {add_key(bi.intent) for bi in b["items"]
            if bi.mod_id == mod_id} - {None}
    gone = {add_key(bi.intent) for bi, _w in res.refused
            if bi.mod_id == mod_id} - {None} - set(res.added)
    if gone:
        gone -= _failed_keys(target, b, game_dir)
    return len(adds), len(gone)


def new_items_note(lost: int, total: int) -> str:
    """What a player notices first when an item mod is refused, wholly or
    in part: its new items aren't in the game."""
    if lost == total:
        return (f"CDUMM can't add this mod's {lost} new item(s) to the game "
                f"yet, so every table change in the mod that needs them is "
                f"left out too.")
    return (f"CDUMM can't add {lost} of this mod's {total} new items to the "
            f"game yet, so every table change in the mod that needs them is "
            f"left out too.")


def missing_new_items(refused_206: list[dict]) -> list[str]:
    """``new_items_note`` for every mod of an Apply it is true of, with the
    mod's name; ``refused_206`` is what ``refused_206_out`` got."""
    return [f"'{r['mod_name']}': {new_items_note(gone, total)}"
            for r in refused_206
            for total, gone in [r.get("new_records") or (0, 0)]
            if gone and _strip_pabgb(
                r["target"]).rsplit("/", 1)[-1].lower() == "iteminfo"]


def _emit_206(target: str, b: dict, res, aggregated: dict[str, list[dict]],
              warnings_out: list[str] | None,
              participating_mod_ids: set | None,
              refused_206_out: list[dict] | None,
              game_dir=None) -> dict[int, int]:
    """Emit one game 2.06+ table's build (``_build_206``).

    Appends the changes to ``aggregated[target]`` (and a rebuilt .pabgh
    to its header file), tagged ``F3_206_TAG`` (same-size) or
    ``F3_206_REBUILD_TAG`` (records resized), and says per mod what was
    refused and why, and what was noted (a later mod's value over an
    earlier one's, a row already there). Returns intents written per
    mod id.
    """
    body, header = b["vanilla"]
    stem = _strip_pabgb(target)
    game = format3_206.game_label(
        game_dir, policy=format3_206.policy_for(stem, body, header))
    bp: set[int] = b.get("bytepatch", set())
    by_mod: dict[int, list[str]] = {}
    by_why: dict[int, dict[str, list[str]]] = {}
    for bi, why in res.refused:
        label = _intent_label(bi.intent)
        by_mod.setdefault(bi.mod_id, []).append(f"{label}: {why}")
        by_why.setdefault(bi.mod_id, {}).setdefault(why, []).append(label)
    bp_mods = {bi.mod_id for bi in b["items"] if id(bi.intent) in bp}
    for mid, (name, n) in b["mods"].items():
        reasons = list(dict.fromkeys(by_mod.get(mid, [])))
        if not reasons:
            continue
        # an intent a '[*]' or match expanded is refused once per element:
        # count the mod's intents, and the elements apart
        seqs = {bi.seq for bi, _w in res.refused if bi.mod_id == mid}
        refused = len(seqs)
        elems = len(by_mod[mid])
        # one reason is said once, however many changes it stopped
        whys = [f"{_some(list(dict.fromkeys(labels)))}: {why}"
                for why, labels in by_why[mid].items()]
        if refused_206_out is not None:
            refused_206_out.append({
                "mod_id": mid, "mod_name": name, "target": target,
                "refused": refused, "intents": n,
                "written": res.written.get(mid, 0), "reasons": reasons,
                "whys": whys,
                "new_records": _new_records(target, b, res, mid, game_dir)})
        shown = "; ".join(whys[:8])
        if len(whys) > 8:
            shown += f"; and {len(whys) - 8} more"
        part = (f" ({elems} of the elements or records their '[*]' or "
                f"match picked)" if elems != refused else "")
        if mid in bp_mods:
            what = ("Byte-patch mod",
                    "field edit(s) translated from its byte patches")
        else:
            what = ("Format 3 mod", "intent(s)")
        msg = (f"{what[0]} '{name}': {refused} of {n} {what[1]} on "
               f"'{target}' refused{part} on {game}. {shown}")
        logger.warning("%s", msg)
        if len(whys) > 8 or len(reasons) > len(whys):
            logger.info("all of them: %s", "; ".join(reasons[:200]))
        if warnings_out is not None:
            warnings_out.append(msg)
    notes = list(dict.fromkeys(res.notes))
    if notes:
        shown = "; ".join(notes[:8])
        if len(notes) > 8:
            shown += f"; and {len(notes) - 8} more"
        msg = f"Format 3 on '{target}' ({game}): {shown}"
        logger.info("%s", msg)
        if warnings_out is not None:
            warnings_out.append(msg)
    if not res.changes:
        return res.written
    for c in res.changes:
        c["_target_file"] = target
    aggregated.setdefault(target, []).extend(res.changes)
    if res.header_change is not None:
        comp = header_path_for(target)
        res.header_change["_target_file"] = comp
        aggregated.setdefault(comp, []).append(res.header_change)
    if participating_mod_ids is not None:
        for mid, n in res.written.items():
            if n:
                participating_mod_ids.add(mid)
    logger.info("Format 3 on %s table %s: %d intent(s) of %d mod(s), %s, "
                "%d change(s)%s", game, target, sum(res.written.values()),
                len(b["mods"]), res.shape, len(res.changes),
                f", body {res.body_delta:+d} bytes" if res.body_delta else "")
    return res.written


def _expand_206(target: str, intents: list[Format3Intent],
                vanilla: tuple[bytes, bytes], mod_id: int, mod_name: str,
                aggregated: dict[str, list[dict]],
                warnings_out: list[str] | None,
                participating_mod_ids: set | None,
                refused_206_out: list[dict] | None = None) -> int:
    """One mod's intents on a game 2.06 table, through ``format3_206``.

    Appends the changes to ``aggregated[target]``, tagged like every
    other Format 3 change plus ``inplace_install.F3_206_TAG`` (the
    in-place route lets only tagged changes into a 2.06 table), and says
    what was refused. Returns the number of bytes the changes write (0
    when nothing was written).
    """
    from cdumm.engine.inplace_install import F3_206_TAG
    body, header = vanilla
    changes, refused = format3_206.intents_to_changes_206(
        target, body, header, intents)
    if refused:
        reasons = list(dict.fromkeys(why for _i, why in refused))
        if refused_206_out is not None:
            refused_206_out.append({
                "mod_id": mod_id, "mod_name": mod_name, "target": target,
                "refused": len(refused), "intents": len(intents),
                "written": len(changes), "reasons": reasons})
        shown = "; ".join(reasons[:8])
        if len(reasons) > 8:
            shown += f"; and {len(reasons) - 8} more"
        msg = (f"Format 3 mod '{mod_name}': {len(refused)} of "
               f"{len(intents)} intent(s) on '{target}' refused on "
               f"{format3_206.THIS_GAME}. {shown}")
        logger.warning("%s", msg)
        if warnings_out is not None:
            warnings_out.append(msg)
    if not changes:
        return 0
    for c in changes:
        c["_source_mod_id"] = mod_id
        c["_target_file"] = target
        c[F3_206_TAG] = True
    aggregated.setdefault(target, []).extend(changes)
    if participating_mod_ids is not None:
        participating_mod_ids.add(mod_id)
    logger.info("Format 3 mod '%s' (id=%d): %d same-size change(s) on game "
                "2.06 table %s", mod_name, mod_id, len(changes), target)
    return sum(len(c["patched"]) // 2 for c in changes)


def _build_with_per_intent_refusals(
    build_fn, refused_exc, vanilla_body: bytes, vanilla_header: bytes,
    batched: list,
) -> "tuple[list[dict], dict | None, list[tuple]]":
    """Run a ``(pabgb_changes, pabgh_change)`` writer, degrading
    refusals to per-intent drops instead of aborting the whole
    multi-mod batch (audit finding, 2026-06-11).

    Strategy: try the full batch first (the common case costs one
    build). On a refusal, probe each intent individually to find the
    refused ones, then rebuild once with the survivors. Bounded at
    ``len(batched) + 2`` builds total. Returns
    ``(pabgb_changes, pabgh_change, dropped)`` where ``dropped`` is a
    list of ``(intent, reason)`` pairs.

    Non-refusal exceptions from the first full-batch build propagate
    to the caller (existing crash handling); during per-intent probing
    they just mark that one intent dropped.
    """
    dropped: list[tuple] = []
    try:
        changes, companion = build_fn(
            vanilla_body, vanilla_header, list(batched))
        return changes, companion, dropped
    except refused_exc as first_err:
        logger.warning(
            "Format 3 writer refused the %d-intent batch (%s); "
            "probing per-intent to keep the rest",
            len(batched), first_err)
    survivors = []
    for it in batched:
        try:
            build_fn(vanilla_body, vanilla_header, [it])
            survivors.append(it)
        except refused_exc as e:
            dropped.append((it, str(e)))
        except Exception as e:
            dropped.append((it, f"writer error: {e}"))
    if not survivors:
        return [], None, dropped
    try:
        changes, companion = build_fn(
            vanilla_body, vanilla_header, survivors)
        return changes, companion, dropped
    except refused_exc as e:
        # Refusal only in combination (should not happen for these
        # per-entry writers); conservative fallback drops everything
        # rather than guessing.
        for it in survivors:
            dropped.append((it, f"refused in combination: {e}"))
        return [], None, dropped


def _intents_to_v2_changes(
    target: str, vanilla_body: bytes, vanilla_header: bytes,
    intents: list[Format3Intent],
    *,
    warnings_out: list[str] | None = None,
) -> list[dict]:
    """Produce v2-format change dicts from a list of supported intents.

    Each output dict has: ``entry``, ``rel_offset``, ``original``,
    ``patched``, exactly the shape ``aggregate_json_mods_into_
    synthetic_patches`` aggregates from real v2 mods.
    """
    table_name = identify_table_from_path(target) or _strip_pabgb(target)
    from cdumm.engine.format3_handler import LIST_WRITERS

    # buffinfo.pabgb has a CDUMM PABGB schema entry but its declared
    # field stream sizes are wrong (e.g. _isBlocked declared as
    # direct_15B when it's actually a u8, _buffDataList declared as
    # direct_u32 when it's actually a length-prefixed variant array).
    # The generic schema walker silently lands at the wrong offset.
    # Route buffinfo through the clean-room buffinfo parser instead,
    # which knows the actual on-disk layout.
    if table_name == "buffinfo":
        unresolved: list[BuffinfoUnresolved] = []
        changes = _buffinfo_intents_to_changes(
            vanilla_body, vanilla_header, intents, unresolved)
        if unresolved:
            # Say WHICH fields couldn't be placed, so a mod author isn't
            # left guessing.
            #
            # "The entry exists" IS proven here: a key that isn't in the
            # PABGH index continues earlier without appending, so anything
            # in this list was found and only failed to resolve INSIDE the
            # record. The reason it failed is NOT proven -- this same
            # branch is reached when every field-name alias fails, so a
            # typo inside a buff_data_list[...] path (which the handler's
            # blanket early-accept lets through) lands here too. Name both
            # possibilities rather than asserting the one we can't tell
            # apart from the other.
            shown = ", ".join(f"{u.key}.{u.field}" for u in unresolved[:8])
            if len(unresolved) > 8:
                shown += f"; and {len(unresolved) - 8} more"
            logger.warning(
                "Format 3 buffinfo: %d intent(s) could not be placed. The "
                "entry exists, but the field path could not be resolved "
                "inside it -- either an undecoded variant body the item "
                "walk stalls on, or an unknown field name. Unplaced: %s",
                len(unresolved), shown)
        return changes

    # characterinfo.pabgb has a CDUMM PABGB schema, but it is a
    # positional name-less decompiled structure, so the generic walker
    # can't resolve a field by name. Route through the clean-room
    # characterinfo writer, which walks each record to the action-chart
    # block and writes the five fields Format 3 character-swap mods use
    # (GitHub #150).
    if table_name == "characterinfo":
        return _characterinfo_intents_to_changes(
            vanilla_body, vanilla_header, intents,
            warnings_out=warnings_out)

    has_cdumm_schema = has_schema(table_name)
    # Tables without a CDUMM PABGB schema are still processable when
    # intents route through either:
    #   1. a registered list writer (e.g. skill.pabgb via the vendored
    #      skillinfo_parser), or
    #   2. a community-curated field_schema/<table>.json entry that
    #      gives a tid/offset/type for primitive writes.
    if not has_cdumm_schema:
        fs_entries_no_schema = load_field_schema(table_name)
        def _has_list_writer(field: str) -> bool:
            # Indexed paths are registered under a wildcard key
            # ('entries[].etl_hashes', 'use_resource_stat_list[].d'),
            # exactly as validate_intents._routable normalizes them.
            # Matching only the raw field here is why skill's indexed
            # element paths passed validation and then produced no
            # change at all.
            if (table_name, field) in LIST_WRITERS:
                return True
            normalized = re.sub(r"\[\d+\]", "[]", field or "")
            return (table_name, normalized) in LIST_WRITERS

        list_routable = [
            i for i in intents if _has_list_writer(i.field)
        ]
        fs_routable = [
            i for i in intents
            if not _has_list_writer(i.field)
            and i.field in fs_entries_no_schema
            and i.old is None
        ]
        raw_routable = [
            i for i in intents
            if not _has_list_writer(i.field)
            and i.old is not None
        ]
        if not list_routable and not fs_routable and not raw_routable:
            return []
        out: list[dict] = []
        # Whole-table writer dispatch for the list-routable batch.
        if list_routable:
            # Carry the raw intents on the change so the apply loop
            # can REBUILD the whole-table bytes against the actual
            # buffer when the prebuilt original mismatches. A
            # whole-table change's `original` is the full table, so a
            # single stale byte anywhere (contaminated vanilla backup,
            # composition with another mod) used to skip the entire
            # batch (falobos76's v3.3.19 retest on #191).
            if table_name == "iteminfo":
                from cdumm.engine.iteminfo_writer import (
                    build_iteminfo_intent_change,
                )
                change = build_iteminfo_intent_change(
                    vanilla_body, list(list_routable),
                    vanilla_header=vanilla_header)
                if change is not None:
                    change["_f3_rebuild"] = {
                        "table": "iteminfo",
                        "intents": _portable_intents(list_routable),
                        # The live rebuild needs the index for exact
                        # record framing (the sniff walk swallows
                        # large-key records, audit M12) and so its
                        # pre-flight refuses size-diverged buffers
                        # whose prebuilt .pabgh companion would no
                        # longer match (release-review finding 3).
                        "header": vanilla_header.hex(),
                    }
                    _route_pabgh_companion(change, target, out)
                    out.append(change)
            elif table_name == "skill":
                from cdumm.engine.skill_writer import (
                    build_skill_intent_change,
                )
                change = build_skill_intent_change(
                    vanilla_body, vanilla_header, list(list_routable))
                if change is not None:
                    change["_f3_rebuild"] = {
                        "table": "skill",
                        "intents": _portable_intents(list_routable),
                        "header": vanilla_header.hex(),
                    }
                    _route_pabgh_companion(change, target, out)
                    out.append(change)
        # Per-record field_schema dispatch for primitive intents on
        # no-PABGB-schema tables. Mirrors the standard primitive path
        # below but skips the PABGB schema walk entirely (we have a
        # tid/offset directly from the community schema).
        if fs_routable:
            key_size_ns, offsets_ns = parse_pabgh_index(
                vanilla_header, table_name)
            # Game 2.04's name-first records and game 2.06's framing are
            # refused outright: the _payload_offset call below reads the
            # key-first header (#493).
            refusal_ns = (writer_refusal(vanilla_body, vanilla_header,
                                         table_name)
                          if offsets_ns else None)
            if refusal_ns:
                logger.warning(
                    "Format 3: %d intent(s) refused. %s", len(fs_routable),
                    refusal_ns)
            elif offsets_ns and key_size_ns in (2, 4):
                sorted_ns = sorted(
                    offsets_ns.items(), key=lambda kv: kv[1])
                bounds_ns: dict[int, tuple[int, int, str]] = {}
                for idx, (k, off) in enumerate(sorted_ns):
                    end = (
                        sorted_ns[idx + 1][1]
                        if idx + 1 < len(sorted_ns)
                        else len(vanilla_body)
                    )
                    name = _entry_name(vanilla_body, off, key_size_ns)
                    bounds_ns[k] = (off, end, name)
                for intent in fs_routable:
                    if intent.key not in bounds_ns:
                        continue
                    entry_off_ns, entry_end_ns, entry_name_ns = (
                        bounds_ns[intent.key])
                    payload_off_ns = _payload_offset(
                        vanilla_body, entry_off_ns, key_size_ns)
                    if payload_off_ns is None:
                        continue
                    fs_entry = fs_entries_no_schema[intent.field]
                    fmt_size = DTYPE_TABLE.get(
                        fs_entry.data_type.lower())
                    if fmt_size is None:
                        continue
                    fmt_ns, size_ns = fmt_size
                    abs_off_ns = locate_field(
                        vanilla_body, payload_off_ns,
                        entry_end_ns, fs_entry)
                    if abs_off_ns is None:
                        continue
                    if abs_off_ns + size_ns > entry_end_ns:
                        continue
                    try:
                        new_bytes_ns = struct.pack(
                            f"<{fmt_ns}", intent.new)
                    except struct.error:
                        continue
                    if len(new_bytes_ns) != size_ns:
                        continue
                    original_ns = bytes(
                        vanilla_body[abs_off_ns:abs_off_ns + size_ns])
                    eid_size_ns = 2 if key_size_ns == 2 else 4
                    name_len_ns = struct.unpack_from(
                        "<I", vanilla_body,
                        entry_off_ns + eid_size_ns)[0]
                    name_end_ns = (
                        entry_off_ns + eid_size_ns + 4 + name_len_ns)
                    rel_offset_ns = abs_off_ns - name_end_ns
                    out.append({
                        "entry": entry_name_ns or intent.entry,
                        "rel_offset": rel_offset_ns,
                        "original": original_ns.hex(),
                        "patched": new_bytes_ns.hex(),
                        "label": f"{intent.entry}.{intent.field}",
                    })
        # Raw-record replacement: intent ships full old + new hex
        # blobs and we search the entry's payload for an exact-once
        # match of old. Used by _buff_data_raw style intents on
        # skill.pabgb where the mod author exports the vanilla
        # bytes alongside their modded bytes (voiddoiv contribution
        # 2026-05-08).
        if raw_routable:
            key_size_rr, offsets_rr = parse_pabgh_index(
                vanilla_header, table_name)
            # The rel_offset below is measured from a key-first name, which
            # a game 2.06 record doesn't have. parse_pabgh_index reads a
            # 2.06 header now, so this is what keeps its offsets out.
            if offsets_rr and looks_key_ordinal(vanilla_header):
                logger.warning(
                    "Format 3: %d intent(s) refused. %s", len(raw_routable),
                    writer_refusal(vanilla_body, vanilla_header, table_name))
            elif offsets_rr and key_size_rr in (2, 4):
                sorted_rr = sorted(
                    offsets_rr.items(), key=lambda kv: kv[1])
                bounds_rr: dict[int, tuple[int, int, str]] = {}
                for idx, (k, off) in enumerate(sorted_rr):
                    end = (
                        sorted_rr[idx + 1][1]
                        if idx + 1 < len(sorted_rr)
                        else len(vanilla_body)
                    )
                    name = _entry_name(vanilla_body, off, key_size_rr)
                    bounds_rr[k] = (off, end, name)
                for intent in raw_routable:
                    if intent.key not in bounds_rr:
                        continue
                    entry_off_rr, entry_end_rr, entry_name_rr = (
                        bounds_rr[intent.key])
                    try:
                        old_bytes = bytes.fromhex(intent.old)
                        new_bytes_rr = bytes.fromhex(str(intent.new))
                    except (ValueError, TypeError):
                        logger.warning(
                            "Format 3 raw intent for %s.%s on entry "
                            "key=%d skipped: old/new are not valid "
                            "hex strings",
                            table_name, intent.field, intent.key)
                        continue
                    if not old_bytes or not new_bytes_rr:
                        continue
                    if len(old_bytes) != len(new_bytes_rr):
                        logger.warning(
                            "Format 3 raw intent for %s.%s on entry "
                            "key=%d skipped: old (%d bytes) and new "
                            "(%d bytes) must be equal length",
                            table_name, intent.field, intent.key,
                            len(old_bytes), len(new_bytes_rr))
                        continue
                    region = bytes(
                        vanilla_body[entry_off_rr:entry_end_rr])
                    first = region.find(old_bytes)
                    if first == -1:
                        logger.warning(
                            "Format 3 raw intent for %s.%s on entry "
                            "key=%d (%s) skipped: 'old' bytes not "
                            "found in entry payload (mod expects "
                            "different vanilla bytes than this game "
                            "version ships)",
                            table_name, intent.field, intent.key,
                            entry_name_rr or intent.entry)
                        continue
                    second = region.find(old_bytes, first + 1)
                    if second != -1:
                        logger.warning(
                            "Format 3 raw intent for %s.%s on entry "
                            "key=%d (%s) skipped: 'old' bytes match "
                            "at multiple positions (%d and %d) "
                            "inside entry, refusing to guess which "
                            "one to replace",
                            table_name, intent.field, intent.key,
                            entry_name_rr or intent.entry,
                            first, second)
                        continue
                    abs_off_rr = entry_off_rr + first
                    eid_size_rr = 2 if key_size_rr == 2 else 4
                    name_len_rr = struct.unpack_from(
                        "<I", vanilla_body,
                        entry_off_rr + eid_size_rr)[0]
                    name_end_rr = (
                        entry_off_rr + eid_size_rr + 4 + name_len_rr)
                    rel_offset_rr = abs_off_rr - name_end_rr
                    out.append({
                        "entry": entry_name_rr or intent.entry,
                        "rel_offset": rel_offset_rr,
                        "original": old_bytes.hex(),
                        "patched": new_bytes_rr.hex(),
                        "label": f"{intent.entry}.{intent.field}",
                    })
        return out

    key_size, offsets = parse_pabgh_index(vanilla_header, table_name)
    if not offsets:
        return []
    # H2 guard: we don't know how to walk entry headers for widths
    # other than u16/u32. Refusing is safer than misaligning.
    #
    # Deliberately still excludes key_size == 1, even though the PARSER
    # now reads 1-byte ids correctly. The rest of the write path does
    # not: _payload_offset (~:2806), _entry_name (~:2825), the batch
    # path (~:2232) and semantic/engine.py:255 all still compute
    # ``eid_size = 2 if key_size == 2 else 4``, so a 1-byte-key table
    # admitted here gets a 4-byte id read and _payload_offset returns
    # None for every entry -- measured 106 of 106 across the six live
    # ks=1 tables. The intents are then dropped with no warning at all,
    # which is strictly worse than this refusal: it trades a clear
    # diagnostic for silence. Widen this only together with those four
    # sites.
    if key_size not in (2, 4):
        logger.warning(
            "Format 3 expansion on '%s' refused: unsupported "
            "PABGH key_size=%d", target, key_size)
        return []

    # Order selection deliberately does NOT happen here.
    #
    # It was wired in at this line first, and that was the wrong place
    # twice over. It is unreachable for the one table that has a variant:
    # `iteminfo_force_batch` below routes every iteminfo intent to the
    # native writer before `_resolve_write_pos`, the only consumer of
    # `field_specs`. And selecting an order costs a decode of the whole
    # table, which this function runs once per apply -- against a body
    # that a previous intent has just modified, so the per-body cache
    # misses every time and the cost lands on every mod applied.
    #
    # The symptom being fixed is a stale field order in the Game Data
    # grid, so selection lives on that path (`parse_records_display`),
    # where it runs once per table body and is actually reachable.
    schema = get_schema(table_name)
    field_specs = {f.name: f for f in schema.fields}
    fs_entries = load_field_schema(table_name)

    # Compute (start, end) per record for TID search bounds + name lookup
    sorted_offs = sorted(offsets.items(), key=lambda kv: kv[1])
    entry_bounds: dict[int, tuple[int, int, str]] = {}
    for i, (k, off) in enumerate(sorted_offs):
        end = (sorted_offs[i + 1][1]
               if i + 1 < len(sorted_offs) else len(vanilla_body))
        name = _entry_name(vanilla_body, off, key_size)
        entry_bounds[k] = (off, end, name)

    no_null_skip = getattr(schema, "no_null_skip", False)
    no_entry_header = getattr(schema, "no_entry_header", False)

    out: list[dict] = []
    # Whole-table writers (iteminfo, skill) batch all their intents
    # into one offset=0 change for the entire .pabgb body.
    iteminfo_batch: list = []
    skill_batch: list = []

    # When a mod mixes primitive intents and list-of-dict intents on
    # the same iteminfo target, the primitive's per-record change
    # would be silently overwritten by the whole-file change (the
    # whole-file applies first by sort order, leaving the primitive's
    # `original` bytes mismatched against the new buffer). Route ALL
    # iteminfo intents through the writer when any list intent is
    # present so they compose in one parsed-dict pass. Bug from
    # systematic-debugging round on test_iteminfo_mixed_intents.
    # Iteminfo nested paths the native writer's path-resolver can
    # walk (prefab_data_list[N].xxx, drop_default_data.xxx,
    # gimmick_visual_prefab_data_list[N].xxx). These don't appear in
    # LIST_WRITERS because their field names are dynamic per-record,
    # but the writer handles them in its parsed-dict pass.
    def _is_iteminfo_nested_path(field: str) -> bool:
        return bool(field) and (
            field.startswith("prefab_data_list[")
            or field.startswith("drop_default_data.")
            or field.startswith("gimmick_visual_prefab_data_list[")
        )

    # ALL iteminfo intents route through the native writer, not just
    # list-of-dict batches. The PABGB schema walk below still carries
    # the pre-1.09 layout (schemas/pabgb_type_overrides.json lists
    # fields removed in 1.09/1.10 and lacks the added ones), so any
    # primitive intent on a field at/after _itemIconList walks with
    # wrong byte counts on a 1.10 binary: usually a silent drop, worst
    # case an in-bounds wrong-offset write (audit finding C,
    # 2026-06-10). The native parser tracks the live layout and the
    # writer handles primitives via dict assignment, so it is the
    # version-correct path for every iteminfo field.
    iteminfo_force_batch = (table_name == "iteminfo")
    skill_force_batch = (
        table_name == "skill" and any(
            (table_name, i.field) in LIST_WRITERS for i in intents
        )
    )

    # Game 2.04's name-first records and game 2.06's framing are refused
    # outright below (#493): the per-record list writers (dropset parses
    # each record key first) and the _payload_offset call both read the
    # key-first header. The iteminfo and skill batches check in their own
    # writers.
    order_refusal = writer_refusal(vanilla_body, vanilla_header, table_name)
    refused_order = 0
    # Fields the schema doesn't vouch for (parser.vouches_for), refused by
    # _resolve_write_pos below and reported once after the loop.
    unvouched: list[str] = []

    for intent in intents:
        # Batched whole-table writer dispatch (forced for iteminfo /
        # skill when any list-writer intent exists in the same mod).
        # These MUST run before the entry_bounds gate below: key-
        # omitted intents arrive with the sentinel key=0, which is
        # never in the pabgh index, and the writers resolve them by
        # entry NAME. Gating first silently dropped every name-only
        # iteminfo/skill intent on the production (has-schema) path
        # (release-review finding 1, 2026-06-11).
        if iteminfo_force_batch and table_name == "iteminfo":
            iteminfo_batch.append(intent)
            continue
        if skill_force_batch and table_name == "skill":
            skill_batch.append(intent)
            continue
        # Per-list-writer-only path (no primitives mixed in).
        if (table_name == "iteminfo"
                and ((table_name, intent.field) in LIST_WRITERS
                     or _is_iteminfo_nested_path(intent.field))):
            iteminfo_batch.append(intent)
            continue
        if table_name == "skill":
            # Whole-list names come from LIST_WRITERS; current DMM also
            # addresses one element by letter
            # (``use_resource_stat_list[0].d``), which the same
            # whole-table writer handles.
            from cdumm.engine.skill_writer import (
                parse_indexed_element_field,
            )
            if ((table_name, intent.field) in LIST_WRITERS
                    or parse_indexed_element_field(intent.field)
                    is not None):
                skill_batch.append(intent)
                continue

        if intent.key not in entry_bounds:
            continue
        if order_refusal:
            refused_order += 1
            continue
        entry_off, entry_end, entry_name = entry_bounds[intent.key]

        # Per-record list writer dispatch (e.g. dropsetinfo.drops):
        # one change emitted per intent, anchored at the entry name.
        if (table_name, intent.field) in LIST_WRITERS:
            change = _build_list_writer_change(
                table_name, intent, vanilla_body, entry_off, entry_end,
                entry_name)
            if change is not None:
                out.append(change)
            continue

        payload_off = _payload_offset(
            vanilla_body, entry_off, key_size,
            no_null_skip=no_null_skip,
            no_entry_header=no_entry_header)
        if payload_off is None:
            continue

        # Resolve write position via field_schema first, then PABGB schema
        write_pos = _resolve_write_pos(
            intent, fs_entries, field_specs, schema,
            vanilla_body, payload_off, entry_end, refused_out=unvouched)
        if write_pos is None:
            continue
        abs_off, size, fmt = write_pos

        if abs_off + size > entry_end:
            continue
        try:
            new_bytes = struct.pack(f"<{fmt}", intent.new)
        except struct.error:
            continue
        if len(new_bytes) != size:
            continue

        original_bytes = bytes(vanilla_body[abs_off:abs_off + size])
        # rel_offset must be in the same coordinate system as the apply
        # pipeline's `_build_name_offsets_generic`, which anchors entry
        # names at `name_end` (= entry_off + eid_size + 4 + name_len).
        # Earlier this emitted `abs_off - entry_off` (record-start
        # relative), causing the apply to land `8 + name_len` bytes
        # past the target field on every primitive Format 3 intent.
        # Bug from Faisal's Can It Stack JSON V3 test 2026-05-01: 1812
        # of 1827 max_stack_count patches mismatched because they were
        # reading bytes from adjacent string fields. Latent since
        # v3.2.3 when Format 3 primitive support shipped, the
        # ZirconX1 / Lichtnocht "applies cleanly but doesn't work
        # in-game" reports trace here.
        if no_entry_header:
            # No name field, so the apply pipeline can't use name_end.
            # Keep entry_off as the anchor (matches the no_entry_header
            # case in _payload_offset).
            rel_offset = abs_off - entry_off
        else:
            eid_size = 2 if key_size == 2 else 4
            _name_len = struct.unpack_from(
                "<I", vanilla_body, entry_off + eid_size)[0]
            name_end = entry_off + eid_size + 4 + _name_len
            rel_offset = abs_off - name_end

        out.append({
            "entry": entry_name or intent.entry,
            # Name-less records (e.g. wantedinfo) have no entry name to anchor
            # on, so also carry the numeric key + a record-START relative
            # offset. The apply's record_key resolver adds record_rel_offset to
            # the pabgh index offset (which is the record start), giving a
            # drift-safe write even when `entry` is empty. Without this, a
            # mod-maker edit to a name-less table resolved to nothing
            # ("unresolvable offset") because neither an entry name nor a
            # usable record_key was available.
            "record_key": intent.key,
            "record_rel_offset": abs_off - entry_off,
            "rel_offset": rel_offset,
            "original": original_bytes.hex(),
            "patched": new_bytes.hex(),
            "label": f"{intent.entry}.{intent.field}",
        })
    if refused_order:
        logger.warning(
            "Format 3: %d intent(s) refused. %s", refused_order,
            order_refusal)
    if unvouched:
        shown, why = _unvouched_refusal(table_name, schema, unvouched)
        msg = (f"Format 3: {len(unvouched)} intent(s) on '{target}' were "
               f"refused, so nothing was written for {shown}. {why}")
        logger.warning("%s", msg)
        if warnings_out is not None:
            warnings_out.append(msg)

    # Flush the iteminfo batch (whole-table writer): all collected
    # intents become a single offset=0 change covering the full
    # iteminfo.pabgb body, plus a .pabgh companion when record
    # offsets shifted (audit finding A).
    #
    # `_f3_rebuild` (the raw intents riding on the change) MUST be
    # attached HERE, not only in the no-schema branch above:
    # has_schema("iteminfo") is True, so production iteminfo flows
    # through THIS flush, and the v3.3.20 live-buffer rebuild never
    # fired for iteminfo until this was added (audit finding B,
    # 2026-06-10).
    if iteminfo_batch:
        from cdumm.engine.iteminfo_writer import (
            build_iteminfo_intent_change,
        )
        iteminfo_change = build_iteminfo_intent_change(
            vanilla_body, iteminfo_batch, vanilla_header=vanilla_header)
        if iteminfo_change is not None:
            iteminfo_change["_f3_rebuild"] = {
                "table": "iteminfo",
                "intents": _portable_intents(iteminfo_batch),
                # See the no-schema attach site: the live rebuild
                # needs the index for exact record framing and for
                # the size-divergence refusal (release-review
                # finding 3, 2026-06-11).
                "header": vanilla_header.hex(),
            }
            _route_pabgh_companion(iteminfo_change, target, out)
            out.append(iteminfo_change)

    # Same for skill: the skillinfo_parser needs the .pabgh
    # header to walk records, so we forward `vanilla_header` here.
    if skill_batch:
        from cdumm.engine.skill_writer import (
            build_skill_intent_change,
        )
        skill_change = build_skill_intent_change(
            vanilla_body, vanilla_header, skill_batch)
        if skill_change is not None:
            skill_change["_f3_rebuild"] = {
                "table": "skill",
                "intents": _portable_intents(skill_batch),
                "header": vanilla_header.hex(),
            }
            _route_pabgh_companion(skill_change, target, out)
            out.append(skill_change)

    return out


def _portable_intents(items) -> list[dict]:
    """JSON-serializable copies of intents, carried on whole-table
    changes so the apply loop can re-run the writer against the live
    buffer on a byte mismatch (#191)."""
    return [
        {"entry": i.entry, "key": i.key, "field": i.field,
         "op": i.op, "new": i.new, "old": i.old}
        for i in items
    ]


def _route_pabgh_companion(change: dict, target: str, out: list) -> None:
    """Pop a writer-attached ``_pabgh_companion`` off ``change`` and
    append it to ``out`` pre-stamped with the companion target file,
    so the caller's routing sends it to <table>.pabgh instead of the
    .pabgb (audit finding A)."""
    companion = change.pop("_pabgh_companion", None)
    if companion is None:
        return
    companion["_target_file"] = header_path_for(target)
    out.append(companion)


def _buffinfo_field_candidates(field: str) -> list[str]:
    """Yield naming-convention aliases for a buffinfo intent field.

    Mirrors the 4-shape lookup chain in
    ``format3_apply._resolve_write_pos`` (and the validator) so the
    apply-time path accepts every name the validator accepts. Without
    this the validator says "supported" but the apply silently emits
    nothing for camelCase names like ``_minLevel``.

    Item paths (``buff_data_list[N].xxx``) pass through unchanged ,
    only the leaf identifier inside wrapper-only paths is normalized.
    """
    if "[" in field or "." in field:
        # Item-path leaves are already snake_case in the parser; we
        # don't fan out aliases for them yet. (The field-names
        # dialect is the only known producer of these paths.)
        return [field]
    candidates = [field, f"_{field}"]
    from cdumm.engine.format3_handler import _snake_to_camel
    if "_" in field:
        camel = _snake_to_camel(field)
        if camel != field:
            candidates.extend([camel, f"_{camel}"])
    # camelCase → snake_case for inputs that came in camelCase.
    if any(c.isupper() for c in field):
        snake = []
        for i, c in enumerate(field):
            if c.isupper() and i > 0:
                snake.append("_")
            snake.append(c.lower())
        candidates.append("".join(snake))
    # Always try the leading-underscore-stripped form too , covers
    # ``_min_level`` -> ``min_level`` and ``_minLevel`` -> ``minLevel``.
    if field.startswith("_"):
        stripped = field[1:]
        candidates.append(stripped)
        if any(c.isupper() for c in stripped):
            snake2 = []
            for i, c in enumerate(stripped):
                if c.isupper() and i > 0:
                    snake2.append("_")
                snake2.append(c.lower())
            candidates.append("".join(snake2))
    # Deduplicate while preserving order.
    seen = set()
    out = []
    for c in candidates:
        if c not in seen:
            seen.add(c)
            out.append(c)
    return out


_BUFFINFO_DTYPE_PACK = {
    "u8": ("B", 1),
    "u16": ("H", 2),
    "u32": ("I", 4),
    "u64": ("Q", 8),
}


class BuffinfoUnresolved(NamedTuple):
    """One buffinfo intent the item walk could not reach."""
    field: str
    entry: str
    key: int


def _buffinfo_intents_to_changes(
    vanilla_body: bytes, vanilla_header: bytes,
    intents: list[Format3Intent],
    unresolved_out: list[BuffinfoUnresolved] | None = None,
) -> list[dict]:
    """Resolve buffinfo intents through the clean-room buffinfo parser.

    The generic schema walker can't walk past variable-length items, so
    the CDUMM PABGB schema for buffinfo is structurally wrong. This
    helper reads the PABGH key→offset table, slices each entry's bytes,
    delegates field resolution to ``buffinfo_parser.locate_buff_field``,
    and packs the new value with the dtype the parser reports.

    Intents whose key isn't in PABGH, whose field path isn't yet
    resolvable (e.g. items past an unknown variant), or whose new
    value doesn't fit the declared width, are dropped , the same shape
    the v2 aggregator uses.

    ``unresolved_out``, when given, collects the intents whose path the
    item walk could not reach. Resolvability is **per record**, not per
    path shape: the same ``buff_data_list[N].data.variant.body.f01``
    resolves on most entries but stalls at item 0 of
    ``BuffLevel_Difficulty_Boss`` (Ultra Hard Mode), where the walk
    can't get past that item's variant body. The validator therefore
    cannot pre-screen these by name -- it has no table bytes -- so
    without this list the caller only knew "0 byte changes" and told
    the user their entry might not exist in this game version, which is
    wrong and unactionable. See GitHub #190-era equipslotinfo for the
    same lesson: never report success, or a misleading failure, for a
    write we couldn't place.
    """
    from cdumm._vendor.buffinfo_parser import locate_buff_field

    key_size, offsets = parse_pabgh_index(vanilla_header, "buffinfo")
    if not offsets:
        return []
    # locate_buff_field reads each record key first. parse_pabgh_index
    # reads a game 2.06 header now, so this keeps its offsets out.
    if looks_key_ordinal(vanilla_header):
        logger.warning(
            "Format 3: %d intent(s) refused. %s", len(intents),
            writer_refusal(vanilla_body, vanilla_header, "buffinfo"))
        return []
    # buffinfo PABGH is u32-keyed in every shipped game version we've
    # observed. Refuse other widths rather than misalign.
    if key_size != 4:
        logger.warning(
            "Format 3 buffinfo expansion refused: PABGH key_size=%d "
            "(expected 4). Skipping all %d intent(s).",
            key_size, len(intents))
        return []

    sorted_offs = sorted(offsets.items(), key=lambda kv: kv[1])
    entry_bounds: dict[int, tuple[int, int]] = {}
    for i, (k, off) in enumerate(sorted_offs):
        end = (sorted_offs[i + 1][1]
               if i + 1 < len(sorted_offs) else len(vanilla_body))
        entry_bounds[k] = (off, end)

    out: list[dict] = []
    for intent in intents:
        bounds = entry_bounds.get(intent.key)
        if bounds is None:
            continue
        entry_off, entry_end = bounds
        entry_bytes = bytes(vanilla_body[entry_off:entry_end])
        # Mirror the validator's 4-shape field-name lookup so a path
        # like ``_minLevel`` (CDUMM schema convention) resolves the
        # same as ``min_level`` (field-names dialect convention). Without
        # this, intents would validate-then-fail-to-apply and present
        # to users as "imported, enabled, no effect".
        located = None
        for candidate in _buffinfo_field_candidates(intent.field):
            try:
                hit = locate_buff_field(entry_bytes, candidate)
            except (ValueError, struct.error):
                continue
            if hit is not None:
                located = hit
                break
        if located is None:
            if unresolved_out is not None:
                unresolved_out.append(BuffinfoUnresolved(
                    intent.field, intent.entry, intent.key))
            continue
        rel_in_entry, width, dtype = located
        if dtype == "cstring":
            # Length-preserving asset_path write: the located offset
            # points at the u32 length prefix. The string body sits 4
            # bytes later. We only support same-byte-length writes ,
            # changing the length would shift every subsequent byte
            # in the entry and require whole-entry re-encoding (which
            # then ripples through PAMT/PAPGT integrity hashes).
            if not isinstance(intent.new, str):
                continue
            length_pos = entry_off + rel_in_entry
            if length_pos + 4 > entry_end:
                continue
            current_len = struct.unpack_from(
                "<I", vanilla_body, length_pos)[0]
            new_b = intent.new.encode("utf-8")
            if len(new_b) != current_len:
                continue  # length change not supported here
            body_pos = length_pos + 4
            if body_pos + current_len > entry_end:
                continue
            original_bytes = bytes(
                vanilla_body[body_pos:body_pos + current_len])
            # Emit a change covering the body bytes only , length
            # prefix is unchanged.
            eid_size = 4
            name_len = struct.unpack_from(
                "<I", vanilla_body, entry_off + eid_size)[0]
            name_end = entry_off + eid_size + 4 + name_len
            try:
                entry_name = vanilla_body[
                    entry_off + eid_size + 4:name_end].decode("utf-8")
            except UnicodeDecodeError:
                entry_name = intent.entry
            out.append({
                "entry": entry_name or intent.entry,
                "rel_offset": body_pos - name_end,
                "original": original_bytes.hex(),
                "patched": new_b.hex(),
                "label": f"{intent.entry}.{intent.field}",
            })
            continue
        spec = _BUFFINFO_DTYPE_PACK.get(dtype)
        if spec is None:
            continue
        fmt, expected_width = spec
        if width != expected_width:
            continue
        # Writes to the tag byte (reachable via ``.data.variant.type``
        # OR ``.data.base.tag`` , same byte either way) need careful
        # handling because the tag determines the variant tail layout.
        # A real type change would leave the entry with the new tag's
        # discriminator but the OLD tag's tail bytes after the common
        # payload , silent corruption.
        # Accepted shapes:
        #   * "VariantName" string -> translate via _VARIANT_NAME_TO_TAG
        #   * int -> use as-is
        # In both cases the new value must match the current tag byte
        # (no-op confirmation). Mismatches are skipped silently;
        # type-changing writes need whole-tail re-encoding (deferred).
        new_value = intent.new
        is_tag_write = (
            intent.field.endswith(".data.variant.type")
            or intent.field.endswith(".data.base.tag")
        )
        if is_tag_write:
            current_tag = vanilla_body[entry_off + rel_in_entry]
            if isinstance(new_value, str):
                from cdumm._vendor.buffinfo_parser import (
                    _VARIANT_NAME_TO_TAG,
                )
                new_tag = _VARIANT_NAME_TO_TAG.get(new_value)
                if new_tag is None:
                    continue  # unknown variant name
                if new_tag != current_tag:
                    continue  # type change not supported
                new_value = current_tag
            elif isinstance(new_value, int):
                if new_value != current_tag:
                    continue  # type change not supported
            else:
                continue  # unsupported type
        try:
            new_bytes = struct.pack(f"<{fmt}", new_value)
        except (struct.error, TypeError):
            continue
        abs_off = entry_off + rel_in_entry
        if abs_off + width > entry_end:
            continue
        original_bytes = bytes(vanilla_body[abs_off:abs_off + width])

        # Compute rel_offset against the same anchor the apply pipeline
        # uses for buffinfo (name_end), matching the convention in the
        # generic schema-based path.
        eid_size = 4
        name_len = struct.unpack_from(
            "<I", vanilla_body, entry_off + eid_size)[0]
        name_end = entry_off + eid_size + 4 + name_len
        try:
            entry_name = vanilla_body[
                entry_off + eid_size + 4:name_end].decode("utf-8")
        except UnicodeDecodeError:
            entry_name = intent.entry

        out.append({
            "entry": entry_name or intent.entry,
            "rel_offset": abs_off - name_end,
            "original": original_bytes.hex(),
            "patched": new_bytes.hex(),
            "label": f"{intent.entry}.{intent.field}",
        })
    return out


def _characterinfo_intents_to_changes(
    vanilla_body: bytes, vanilla_header: bytes,
    intents: list[Format3Intent],
    *,
    warnings_out: list[str] | None = None,
) -> list[dict]:
    """Resolve characterinfo intents through the clean-room
    characterinfo writer (GitHub #150).

    The writer walks each record to the action-chart / skeleton block
    and resolves the five supported fields by name. Intents on
    unsupported fields, missing records, or out-of-range values are
    dropped inside the writer with a logged warning; the expand_format3
    caller surfaces a "0 byte changes" warning for whole-mod dropouts.

    A record the writer can only partly write is abandoned whole rather
    than left half-swapped (GitHub #329). That is not a whole-mod dropout
    -- the mod's other records still apply and produce changes -- so it
    would otherwise pass silently, which is exactly why the reporter saw
    a crash with no message. Surface it through ``warnings_out``.
    """
    from cdumm.engine.characterinfo_writer import (
        build_characterinfo_changes,
    )
    tuples = [
        (i.entry, i.key, i.field, i.new) for i in intents
    ]
    refusals: list[str] = []
    changes = build_characterinfo_changes(
        vanilla_body, vanilla_header, tuples, refusals_out=refusals)
    if refusals and warnings_out is not None:
        warnings_out.extend(refusals)
    return changes


def _build_list_writer_change(
    table_name: str,
    intent,
    vanilla_body: bytes,
    entry_off: int,
    entry_end: int,
    entry_name: str,
) -> "dict | None":
    """Dispatch a list-of-dict intent to its registered writer module.

    Currently registered:
      ('dropsetinfo', 'drops') -> dropset_writer.build_drops_replacement_change

    Returns a v2-style change dict suitable for the aggregator, or
    None on parse failure / wrong intent shape.
    """
    record_bytes = vanilla_body[entry_off:entry_end]
    if table_name == "dropsetinfo" and intent.field == "drops":
        # array_append: add one drop, existing drops byte-preserved.
        if getattr(intent, "op", "set") == "array_append":
            from cdumm.engine.dropset_writer import build_drop_append_change
            if not isinstance(intent.new, dict):
                return None
            return build_drop_append_change(
                record_bytes,
                intent_key=intent.key,
                intent_entry=entry_name or intent.entry,
                element_json=intent.new,
            )
        # op=set: replace the whole drops list.
        from cdumm.engine.dropset_writer import (
            build_drops_replacement_change,
        )
        if not isinstance(intent.new, list):
            return None
        return build_drops_replacement_change(
            record_bytes,
            intent_key=intent.key,
            intent_entry=entry_name or intent.entry,
            new_drops_json=intent.new,
        )
    return None


def _unvouched_refusal(table_name: str, schema,
                       fields: list[str]) -> tuple[str, str]:
    """``(names, why)`` for fields refused because the schema doesn't
    vouch for them: the field names to show, and the reason."""
    names = sorted(set(fields))
    shown = ", ".join(names[:8])
    if len(names) > 8:
        shown += f" and {len(names) - 8} more"
    if getattr(schema, "verified_fields", None) is not None:
        one = len(names) == 1
        return shown, (
            f"{'It is' if one else 'They are'} not among {table_name}'s "
            f"verified fields, so "
            f"{'its offset is' if one else 'their offsets are'} unproven.")
    return shown, (
        f"CDUMM's schema for {table_name} lists its fields in memory "
        f"order, not the order its records store them, so no field "
        f"position in it is proven. A field_schema/{table_name}.json "
        f"entry with a rel_offset or tid can place a field.")


def _resolve_write_pos(
    intent: Format3Intent, fs_entries: dict, field_specs: dict,
    schema, body: bytes, payload_off: int, entry_end: int,
    *, refused_out: list[str] | None = None,
) -> "tuple[int, int, str] | None":
    """Return (abs_offset, size, struct_fmt) for the write, or None.

    Mirrors the precedence the Phase 1-3 writer + validator use:
    field_schema entry → PABGB schema field → None.

    When the schema doesn't vouch for the field (``parser.vouches_for``),
    the intent's field name is appended to ``refused_out``, so the caller
    can say which fields it refused rather than just writing nothing.
    """
    fs_entry = fs_entries.get(intent.field)
    if fs_entry is not None:
        fmt_size = DTYPE_TABLE.get(fs_entry.data_type.lower())
        if fmt_size is None:
            return None
        fmt, size = fmt_size
        abs_off = locate_field(
            body, payload_off, entry_end, fs_entry)
        if abs_off is None:
            return None
        return abs_off, size, fmt

    # Field-name lookup: field-names mods use snake_case without
    # the leading underscore; the schema/overrides use camelCase
    # with prefix (`_gimmickInfo`). Mirror the validator's four-shape
    # lookup at format3_handler.py: exact / +underscore /
    # snake→camel / snake→camel + underscore. Round-5 systematic-
    # debugging finding (Matrixz mod's gimmick_info / item_charge_type).
    from cdumm.engine.format3_handler import _snake_to_camel
    candidate_names = [intent.field, f"_{intent.field}"]
    if "_" in intent.field:
        camel = _snake_to_camel(intent.field)
        if camel != intent.field:
            candidate_names.extend([camel, f"_{camel}"])
    spec = None
    target_name = intent.field
    for n in candidate_names:
        if n in field_specs:
            spec = field_specs[n]
            target_name = n
            break
    if spec is None or not spec.struct_fmt or not spec.stream_size:
        return None
    # Honor the verified-only gate. A table may mark which fields have been
    # validated against real record data (schemas/pabgb_type_overrides.json
    # `_verified_fields`). Fields it doesn't vouch for render `(unverified)`
    # in the grid because their real offset isn't proven — so a Format 3 mod
    # must not write to them either, or the write could land on the wrong
    # byte.
    #
    # A table with no `_ordered_fields` vouches for nothing: its fields are
    # in the base schema's memory order, with every field that has no
    # stream size dropped, so the walk below places each field after the
    # wrong ones. Its "original" bytes are read from that same wrong spot,
    # so no later check notices. On the 1.13 dropsetinfo fixture every
    # _dropRollCount write landed 22 bytes past the field, and 3 of 6
    # records then failed parse_dropset_record.
    if not vouches_for(schema, target_name):
        if refused_out is not None:
            refused_out.append(intent.field)
        return None
    # Walk schema fields up to target. For each field, use its actual
    # binary footprint so variable-length fields (CString, etc.) are
    # consumed correctly. Pure stream_size summation breaks when any
    # preceding field has a variable encoding. Round-N review.
    abs_off = payload_off
    for f in schema.fields:
        if f.name == target_name:
            return abs_off, spec.stream_size, spec.struct_fmt
        consumed = _consume_field_bytes(body, abs_off, f, entry_end)
        if consumed is None:
            return None  # unknown / unsupported variable type
        abs_off += consumed
        if abs_off >= entry_end:
            return None
    return None


def _consume_field_bytes(body: bytes, off: int, spec, entry_end: int
                          ) -> int | None:
    """Return how many bytes ``spec`` consumes starting at ``off``,
    or None if the type isn't safely walkable.

    Resolution order:
      1. ``spec.type_descriptor`` (Path B override), delegate to
         ``pabgb_types.consume_bytes`` for full PABGB primitive +
         CArray + COptional + tagged-variant + sub-struct support.
      2. Legacy ``CString`` literal in ``spec.field_type``.
      3. Legacy ``stream_size`` for fixed-size fields.
      4. None (caller must bail).
    """
    # Defensive negative-offset guard mirroring pabgb_types.consume_bytes.
    # struct.unpack_from with a negative offset reads from the buffer's
    # end and raises struct.error when there aren't enough bytes, the
    # exception would propagate up. In production callers always pass
    # non-negative offsets, but this keeps the legacy path symmetric
    # with the walker's defenses. Iteration 5 systematic-debugging
    # finding 2026-04-27.
    if off < 0:
        return None
    descriptor = getattr(spec, "type_descriptor", None)
    if descriptor:
        from cdumm.semantic.pabgb_types import consume_bytes
        return consume_bytes(descriptor, body, off, entry_end)
    if spec.field_type == "CString":
        if off + 4 > min(len(body), entry_end):
            return None
        slen = struct.unpack_from("<I", body, off)[0]
        # Defensive 10MB cap mirroring pabgb_types.consume_bytes; a
        # garbage slen=0xFFFFFFFF passes the bounds check trivially
        # because off+4+4294967295 overflows the comparison only after
        # int promotion, but the cap makes the failure intent explicit.
        if slen > 10_000_000:
            return None
        if off + 4 + slen > min(len(body), entry_end):
            return None
        return 4 + slen
    if spec.stream_size:
        # Fixed-size field (struct_fmt set OR raw direct_NB): consume
        # the declared stream_size IF it fits within the entry payload
        # AND the buffer. Iteration 6 systematic-debugging finding , 
        # the previous unconditional `return spec.stream_size` would
        # report a successful consume even past EOF, breaking
        # downstream offset accounting.
        if off + spec.stream_size > min(entry_end, len(body)):
            return None
        return spec.stream_size
    # stream_size=0 means the schema didn't classify this, can't
    # walk safely.
    return None


def _payload_offset(body: bytes, entry_off: int,
                    key_size: int,
                    no_null_skip: bool = False,
                    no_entry_header: bool = False,
                    header_order: str | None = None) -> "int | None":
    """Return the byte offset where the entry's first payload field starts.

    Three modes (in priority order):

    * ``no_entry_header=True``, payload IS the entry; return ``entry_off``
      verbatim. Required for tables like RegionInfo where ``_key`` and
      ``_stringKey`` are regular schema fields (no separate header).

    * ``no_null_skip=True``, skip the standard entry header (entry_id +
      name_len + name) but do NOT skip a trailing zero byte. Required for
      ItemInfo, VehicleInfo, FieldInfo, StageInfo where the byte after
      the name is a real ``_isBlocked`` u8 field, not padding.

    * Default, legacy heuristic from ``format3_handler``: skip a single
      0 byte after the name when present. Works for tables where the
      post-name byte is genuinely padding.

    ``header_order`` is the table's key/name order from
    ``record_header.table_header_order``. On a name-first table (game
    2.04) the id follows the name, and the two rules above apply to the
    byte after the id instead of the byte after the name. On a game 2.06
    table (``KEY_ORDINAL``) the record opens with the id and a u32, and
    they apply to the byte after the u32.
    """
    if no_entry_header:
        # Strict `<` so EOF itself is rejected, there's no field to
        # read at exactly `len(body)`. Adversarial review CONSENSUS-2
        # 2026-04-27. The walker's per-primitive bounds checks would
        # also catch a subsequent read, but rejecting up front
        # surfaces malformed PAMT offsets at the right layer.
        return entry_off if 0 <= entry_off < len(body) else None
    if header_order in (NAME_FIRST, KEY_ORDINAL):
        id_end = header_end(body, entry_off, key_size, header_order)
        if id_end is None:
            return None
        if no_null_skip:
            return id_end
        if id_end < len(body) and body[id_end] == 0:
            return id_end + 1
        return id_end
    # The id width is simply key_size. This used to read
    # `2 if key_size == 2 else 4`, which silently truncated every other
    # width -- and `parser._parse_entry_header` was fixed for exactly that
    # bug while this copy was not. Its docstring names the cost: mercenaryinfo
    # has 1-byte keys, so reading the id as u32 swallowed three bytes of the
    # header and the table "was written off as memory-order misaligned on the
    # strength of it".
    #
    # Widening is inert for everything that already worked -- widths 1 and 2
    # already used key_size there, and for width 4 key_size IS 4 -- so this
    # only changes tables that were being mis-read.
    eid_size = key_size if key_size > 0 else 4
    head_size = eid_size + 4
    if entry_off + head_size > len(body):
        return None
    name_len = struct.unpack_from("<I", body, entry_off + eid_size)[0]
    if name_len > 500 or entry_off + head_size + name_len > len(body):
        return None
    name_end = entry_off + head_size + name_len
    if no_null_skip:
        return name_end
    if name_end < len(body) and body[name_end] == 0:
        return name_end + 1
    return name_end


def _entry_name(body: bytes, entry_off: int,
                key_size: int) -> str:
    """Read the name string from an entry header. Empty string on
    failure, the caller falls back to ``intent.entry``.

    Same id-width fix as ``_payload_offset``: the width is ``key_size``,
    not ``2 if key_size == 2 else 4``. On a 1-byte-key table the old form
    read three bytes of the id as part of ``name_len`` and returned a
    garbage name, which then silently fell back to ``intent.entry``.
    """
    eid_size = key_size if key_size > 0 else 4
    head_size = eid_size + 4
    if entry_off + head_size > len(body):
        return ""
    name_len = struct.unpack_from("<I", body, entry_off + eid_size)[0]
    if name_len > 500 or entry_off + head_size + name_len > len(body):
        return ""
    try:
        return body[
            entry_off + head_size:entry_off + head_size + name_len
        ].decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _strip_pabgb(target: str) -> str:
    """Table name for a body target, in either naming family (table_ext).

    Body extensions only, matching the pre-rename behaviour exactly: a
    header path is returned with its extension intact so the caller
    still fails the table lookup it always failed.
    """
    name = target.rsplit("/", 1)[-1] if "/" in target else target
    return strip_body_ext(name)
