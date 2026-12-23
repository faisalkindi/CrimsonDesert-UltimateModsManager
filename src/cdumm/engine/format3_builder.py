"""Mod-maker foundation — turn staged Game Data edits into a Format 3
(``.field.json``) mod, and optionally import it.

This is the Qt-free bridge between the Game Data tab's (future) editable
grid and CDUMM's existing Format 3 pipeline. It assembles the exact
``.field.json`` shape that ``import_from_natt_format_3`` already knows how
to validate (``validate_intents``) and apply, so every safety layer is
inherited unchanged:

* schema / ``field_schema`` resolution decides whether a field is writable;
* the verified-fields gate (``TableSchema.verified_fields``) makes
  ``validate_intents`` *skip* any edit to an unverified field; and
* the round-trip apply is the same one downloaded mods go through.

The builder holds no offsets, no struct packing and no apply logic of its
own — it only serialises intents. That keeps the mod maker safe by
construction: it can never write bytes the engine wouldn't already accept
from a hand-authored mod.
"""
from __future__ import annotations

import json
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class FieldEdit:
    """One staged edit captured from the Game Data grid.

    ``target`` is the ``.pabgb`` table (e.g. ``"wantedinfo.pabgb"``);
    ``entry``/``key`` identify the record (display name + numeric id);
    ``field`` is the schema field name; and ``new`` is the replacement
    value, whose type must match the field (int / float / str / list) —
    the caller validates that against the ``FieldSpec`` before staging.
    ``old`` is optional, used for display/audit only, and is never written
    into the mod.
    """

    target: str
    entry: str
    key: int
    field: str
    new: object
    old: object = None


def safe_filename(name: str) -> str:
    """``name`` as a file name's stem, never empty."""
    stem = re.sub(r"[^\w.\- ]+", "", str(name)).strip().replace(" ", "_")
    return stem or "cdumm_mod"


# ── grid-editing helpers (used by the Game Data mod-maker UI) ────────

_INT_FMT_CHARS = frozenset("bBhHiIlLqQnN")
_FLOAT_FMT_CHARS = frozenset("efd")


def is_editable_scalar_field(spec) -> bool:
    """True only for a single fixed-width scalar field (int / float).

    These are the fields the Format 3 writer packs directly by offset, so
    they are the ones the in-app mod maker exposes for editing. Variable-length
    fields (``CString``, ``CArray<...>``, ``COptional<...>``) and multi-byte raw
    blobs (``struct_fmt`` like ``"4B"``/``"16s"``) return ``False``. ``spec`` is
    duck-typed — any object with a ``struct_fmt`` attribute works (a
    ``semantic.parser.FieldSpec``). A field with no ``struct_fmt`` is never
    editable.
    """
    fmt = getattr(spec, "struct_fmt", None)
    if not fmt:
        return False
    core = str(fmt).lstrip("<>=!@")
    return len(core) == 1 and (core in _INT_FMT_CHARS or core in _FLOAT_FMT_CHARS)


def parse_scalar_value(spec, text: str):
    """Parse a user-typed cell value to the field's Python type.

    Ints accept decimal or ``0x`` hex; floats accept decimal/scientific.
    Raises ``ValueError`` on anything that doesn't fit, so the caller can
    reject the edit and keep the grid honest.
    """
    fmt = str(getattr(spec, "struct_fmt", None) or "").lstrip("<>=!@")
    ch = fmt[-1] if fmt else ""
    t = (text or "").strip()
    if t == "":
        raise ValueError("empty value")
    if ch in _FLOAT_FMT_CHARS:
        return float(t)
    if ch in _INT_FMT_CHARS:
        tl = t.lower()
        if tl.startswith(("0x", "+0x", "-0x")):
            return int(t, 16)
        return int(t)
    raise ValueError(f"field is not a fixed-width scalar (struct_fmt={fmt!r})")


def build_format3_json(
    edits: Iterable[FieldEdit],
    *,
    title: str,
    author: str = "CDUMM Mod Maker",
    version: str = "1.0",
    description: str | None = None,
) -> dict:
    """Assemble a Format 3 mod ``dict`` from one or more :class:`FieldEdit`.

    A Format 3 mod carries a single ``target`` table, so every edit must
    target the same table. Raises ``ValueError`` on no edits or mixed
    targets. ``old`` is intentionally dropped — it is display metadata, not
    part of the mod.
    """
    edits = list(edits)
    if not edits:
        raise ValueError("no edits — nothing to build a mod from")
    targets = sorted({e.target for e in edits})
    if len(targets) != 1:
        raise ValueError(
            "all edits must target one table; got " + ", ".join(targets))

    intents = [
        {
            "entry": e.entry,
            "key": int(e.key),
            "field": e.field,
            "op": "set",
            "new": e.new,
        }
        for e in edits
    ]
    return {
        "modinfo": {
            "title": title,
            "version": version,
            "author": author,
            "description": description
            or f"{len(intents)} field edit(s) made with CDUMM's mod maker",
            "note": "Format 3 — created with CDUMM's in-app mod maker",
        },
        "format": 3,
        "target": targets[0],
        "intents": intents,
    }


def build_format3_targets(
    targets: Iterable[tuple[str, list[dict]]],
    *,
    title: str,
    author: str = "CDUMM Mod Maker",
    version: str = "1.0",
    description: str = "",
) -> dict:
    """Assemble a Format 3 mod ``dict`` that changes several tables, from
    ``(table, intents)`` pairs whose intents are ready-made JSON objects
    (``format3_handler.parse_format3_mod_targets`` reads it back)."""
    blocks = [{"file": t, "intents": list(i)} for t, i in targets if i]
    if not blocks:
        raise ValueError("no edits — nothing to build a mod from")
    return {
        "modinfo": {
            "title": title,
            "version": version,
            "author": author,
            "description": description,
            "note": "Format 3 — created with CDUMM's in-app mod maker",
        },
        "format": 3,
        "format_minor": 1,
        "targets": blocks,
    }


def write_field_json(mod: dict, out_path: str | Path) -> Path:
    """Serialise a Format 3 mod ``dict`` to ``out_path`` as UTF-8 JSON.

    The *export* primitive — a future "Export .field.json" button calls
    this so a user can save/share the mod without importing it. Parent
    directories are created as needed.
    """
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(mod, indent=2, ensure_ascii=False), encoding="utf-8")
    return out_path


def create_mod_from_edits(
    edits: Iterable[FieldEdit],
    *,
    title: str,
    game_dir: Path,
    db,
    snapshot,
    deltas_dir: Path,
    author: str = "CDUMM Mod Maker",
    existing_mod_id: int | None = None,
):
    """Build a Format 3 mod from ``edits``, write it to a ``.field.json``
    under ``deltas_dir``, and import it through the normal Format 3 path.

    Returns the ``ModImportResult`` from ``import_from_natt_format_3``. Its
    ``.error`` is set if the engine rejected the edits — e.g. an edit to an
    unverified or unsupported field, which ``validate_intents`` skips — so
    the caller (GUI) should surface ``.error`` and, on success, refresh the
    mod list from the returned ``mod_id``.
    """
    mod = build_format3_json(edits, title=title, author=author)
    return import_format3_mod(
        mod, title=title, game_dir=game_dir, db=db, snapshot=snapshot,
        deltas_dir=deltas_dir, existing_mod_id=existing_mod_id)


def import_format3_mod(
    mod: dict,
    *,
    title: str,
    game_dir: Path,
    db,
    snapshot,
    deltas_dir: Path,
    existing_mod_id: int | None = None,
):
    """Import a Format 3 mod ``dict`` through the normal Format 3 path and
    return its ``ModImportResult``. The staged file is removed again (the
    import keeps its own copy under ``mods/``)."""
    # Imported lazily so this module stays importable (and unit-testable)
    # without pulling the full import handler in at module load.
    from cdumm.engine.import_handler import import_from_natt_format_3

    Path(deltas_dir).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(
            prefix="cdumm_modmaker_", dir=str(deltas_dir),
            ignore_cleanup_errors=True) as stage:
        json_path = write_field_json(
            mod, Path(stage) / f"{safe_filename(title)}.field.json")
        return import_from_natt_format_3(
            json_path=json_path,
            game_dir=Path(game_dir),
            db=db,
            snapshot=snapshot,
            deltas_dir=Path(deltas_dir),
            existing_mod_id=existing_mod_id,
        )
