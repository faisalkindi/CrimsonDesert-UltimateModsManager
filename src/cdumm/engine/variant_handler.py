"""Multi-variant JSON patch mod support.

When a user drops an archive that contains several JSON patch files (e.g.
"Trust Me 2x / 5x / 10x / 20x / Pet Abyss"), CDUMM stores them as ONE mod
row with a ``variants`` column instead of N separate rows. The cog icon
on the mod card lets the user toggle which variants are active without
re-importing.

Variants row format (stored as JSON text in ``mods.variants``)::

    [
      {"label": "Trust Me 10x",
       "filename": "friendly_gain_x10.json",
       "version": "1.1_ArmorPatched",
       "author": "GildyBoye",
       "enabled": true,
       "group": 0},
      ...
    ]

* ``group = -1`` → its own toggle (checkbox)
* ``group >= 0`` → radio group (only one variant in the group may be enabled)
* ``clashes`` (optional) → file names of the variants a checkbox can't be
  combined with; ticking one unticks those
* ``related`` (optional) → ``group`` and ``clashes`` were worked out by the
  current rules, so nothing reads the files again for them
* ``free`` (optional) → installed with "Allow multi-select": no limits

Clashes are detected at import time from what each variant writes: the byte
ranges of ``patches[].changes[]``, or the fields of a Format 3 variant.
Variants that all clash with each other get the same group id.

Layout on disk::

    CDMods/mods/<mod_id>/variants/<original-filename>.json   (one per variant)
    CDMods/mods/<mod_id>/merged.json                         (json_source target)

The merged file is regenerated whenever the cog's Apply button fires —
it just concatenates the ``patches`` lists from every enabled variant.
The rest of the apply pipeline (``process_json_patches_for_overlay``) is
unaware that variant mods exist.
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import tempfile
from bisect import bisect_right
from contextlib import suppress
from pathlib import Path

from cdumm.engine.mod_json import plain_details

logger = logging.getLogger(__name__)


# ── Data helpers ─────────────────────────────────────────────────────

def _number(raw) -> int | None:
    """An offset as JSON mods write it: a number, or hex or decimal text.
    Read as Apply reads it (json_patch_handler._apply_byte_patches)."""
    if raw is None or isinstance(raw, bool):
        return None
    if not isinstance(raw, str):
        try:
            return int(raw)
        except (ValueError, TypeError, OverflowError):
            return None
    for base in (0, 16):
        try:
            return int(raw.strip(), base)
        except ValueError:
            continue
    return None


def _change_length(change: dict) -> int:
    for name in ("original", "patched"):
        text = change.get(name)
        if not text or not isinstance(text, str):
            continue
        try:
            length = len(bytes.fromhex(text))
        except ValueError:
            continue
        if length:
            return length
    return 0


def _change_spans(change: dict) -> list[tuple[tuple, int, int]]:
    """Return ``[(place, start, end), ...]``: the bytes a change occupies.

    ``place`` says what the offsets count from: the file itself, or the
    record an entry-placed change names. Two edits placed in different
    records never share bytes, whatever their offsets are.

    For ``replace`` ops the span is the original byte count. For ``insert``
    ops it is a zero-width marker at the offset.
    """
    if change.get("type", "replace") == "insert":
        length = 0
    else:
        length = _change_length(change)
        if not length:
            return []
    out: list[tuple[tuple, int, int]] = []
    rel = change.get("rel_offset")
    if rel is None:
        rel = change.get("relative_offset", 0)
    for kind in ("entry", "record_key"):
        name = change.get(kind)
        if name is None or name == "":
            continue
        start = _number(rel)
        if kind == "record_key" and change.get("record_rel_offset") is not None:
            start = _number(change["record_rel_offset"])
        if start is not None:
            out.append(((kind, str(name)), start, start + length))
    start = _number(change.get("offset"))
    # an entry-placed change can carry "offset": 0 as a filler
    if start is not None and (start or not out):
        out.append(((), start, start + length))
    return out


def _variant_ranges(data: dict) -> dict[tuple, list[tuple]]:
    """Everything a byte-patch variant writes, as
    ``{(game_file, signature, *place): [(start, end, what), ...]}``.
    ``what`` tells two edits of one place apart; an insert has none."""
    out: dict[tuple, list[tuple]] = {}
    if not isinstance(data, dict):
        return out
    for patch in data.get("patches") or []:
        if not isinstance(patch, dict):
            continue
        gf = str(patch.get("game_file") or "").strip().lower().replace(
            "\\", "/")
        if not gf:
            continue
        sig = str(patch.get("signature") or "").lower()
        for change in patch.get("changes") or []:
            if not isinstance(change, dict):
                continue
            what = None
            if change.get("type", "replace") != "insert":
                what = str(change.get("patched") or "").replace(
                    " ", "").lower()
            for place, start, end in _change_spans(change):
                out.setdefault((gf, sig, *place), []).append(
                    (start, end, what))
    return out


# Format 3 operations that only add to a list. Two variants adding to one
# list are combined at Apply; neither takes the other's place.
_F3_JOIN_OPS = frozenset({
    "array_append", "list_append", "append", "list_extend", "list_union",
    "list_insert"})


def _variant_f3_slots(data: dict) -> dict[tuple, set[str]]:
    """What a Format 3 variant writes: (table, record, field) per intent
    (``entry`` or ``key`` names the record; a clone the key it adds), and
    for each the values it writes there ("+" for adding to a list).
    Two variants writing one slot are alternatives, as two byte patches
    of one range are (see :func:`_slots_clash`)."""
    if not isinstance(data, dict) or data.get("format") != 3:
        return {}
    blocks = data.get("targets")
    if not isinstance(blocks, list):
        blocks = [{"file": data.get("target") or data.get("file"),
                   "intents": data.get("intents")}]
    out: dict[tuple, set[str]] = {}
    for t in blocks:
        if not isinstance(t, dict) or not isinstance(t.get("intents"), list):
            continue
        f = str(t.get("file") or "").strip().lower().replace("\\", "/")
        f = f.rsplit("/", 1)[-1].split(".", 1)[0]
        for it in t["intents"]:
            if not isinstance(it, dict):
                continue
            if it.get("op") in ("clone_record", "new_record"):
                out.setdefault((f, "+", str(it.get("new_key"))), set()).add(
                    json.dumps(it, sort_keys=True))
                continue
            rec = it.get("entry") if it.get("entry") is not None \
                else it.get("key")
            if rec is None and it.get("match") is not None:
                rec = json.dumps(it.get("match"), sort_keys=True)
            what = "+" if it.get("op") in _F3_JOIN_OPS else json.dumps(
                {k: v for k, v in it.items()
                 if k not in ("entry", "key", "match", "label", "comment")},
                sort_keys=True)
            out.setdefault((f, str(rec), str(it.get("field"))), set()).add(
                what)
    return out


def _slots_clash(a: dict[tuple, set[str]], b: dict[tuple, set[str]]) -> bool:
    """Whether two Format 3 variants write different things to one slot.
    Both adding to a list, or both writing the same value, is no clash."""
    return any(a[slot] != b[slot] for slot in a.keys() & b.keys())


def _natural(s: str) -> list:
    """A sort key that puts x2 before x10."""
    return [int(t) if t.isdigit() else t.lower()
            for t in re.split(r"(\d+)", s)]


def _spans_overlap(a: tuple[int, int], b: tuple[int, int]) -> bool:
    """Whether two half-open byte ranges share a byte. Ranges that only
    touch don't. A zero-width range is an insert: it clashes with a
    replace it lands inside, and with an insert at the same offset (the
    order would be undefined)."""
    if a[0] == a[1] and b[0] == b[1]:
        return a[0] == b[0]
    return a[0] < b[1] and b[0] < a[1]


class _Spans:
    """The edits a variant makes in one place, ready to be compared: each
    comparison looks only at the edits near it, and edits two variants
    share are skipped at once. Packs of 20 presets with thousands of
    changes each are compared while the player waits."""

    def __init__(self, spans: list[tuple]) -> None:
        self._all = frozenset(spans)
        self._sorted = sorted(self._all, key=lambda s: s[:2])
        self._starts = [s[0] for s in self._sorted]
        self._ends: list[int] = []      # the furthest end up to here
        end = -1
        # The edits that can clash also when the other variant makes the
        # same one: an insert, and one that overlaps another edit in here.
        self._always: set[tuple] = set()
        for s in self._sorted:
            if s[0] < end or not s[2]:
                self._always.add(s)
            end = max(end, s[1])
            self._ends.append(end)

    def _hit_by(self, span: tuple) -> bool:
        i = bisect_right(self._starts, span[1]) - 1
        while i >= 0 and self._ends[i] >= span[0]:
            mine = self._sorted[i]
            if _spans_overlap(mine[:2], span[:2]) and not (
                    mine == span and span[2]):      # the same edit twice
                return True
            i -= 1
        return False

    def clash(self, other: _Spans) -> bool:
        return any(map(other._hit_by, self._always)) or any(
            map(other._hit_by, self._all - other._all)) or any(
            map(self._hit_by, other._all - self._all))


class Writes:
    """What one variant writes, worked out once for all comparisons."""

    def __init__(self, data: dict) -> None:
        self._fields = _variant_f3_slots(data)
        self._places = {place: _Spans(spans) for place, spans
                        in _variant_ranges(data).items()}

    def clash(self, other: Writes) -> bool:
        """Whether both write different things to the same bytes or the
        same field."""
        return _slots_clash(self._fields, other._fields) or any(
            self._places[place].clash(other._places[place])
            for place in self._places.keys() & other._places.keys())


# ── Conflict detection ───────────────────────────────────────────────

def detect_clashes(variant_data: list[dict]) -> list[set[int]]:
    """For each variant, the indices of those it can't be combined with:
    they write different things to the same bytes or the same field.

    Only direct clashes count. When A clashes with B and B with C, A and
    C can still be installed together.
    """
    writes = [Writes(d) for d in variant_data]
    out: list[set[int]] = [set() for _ in writes]
    for i, a in enumerate(writes):
        for j in range(i + 1, len(writes)):
            if a.clash(writes[j]):
                out[i].add(j)
                out[j].add(i)
    return out


def groups_from_clashes(clashes: list[set[int]]) -> list[int]:
    """Group ids for the variants that are plain alternatives: each one
    clashes with every other of its group, so exactly one can be chosen
    (a radio group). Everything else gets ``-1``: a variant with no
    clash, and one of a chain (A with B, B with C), where a radio group
    would lock out combinations that work. ``clashes`` says which of
    those can't be ticked together."""
    ids = [-1] * len(clashes)
    seen: set[int] = set()
    next_id = 0
    for i in range(len(clashes)):
        if i in seen:
            continue
        members, todo = {i}, [i]
        while todo:
            for j in clashes[todo.pop()]:
                if j not in members:
                    members.add(j)
                    todo.append(j)
        seen |= members
        if len(members) > 1 and all(
                clashes[m] == members - {m} for m in members):
            for m in members:
                ids[m] = next_id
            next_id += 1
    return ids


def detect_conflict_groups(variant_data: list[dict]) -> list[int]:
    """Return a list of ``group`` ids aligned with ``variant_data``: the
    radio groups of :func:`groups_from_clashes`, ``-1`` for the rest."""
    return groups_from_clashes(detect_clashes(variant_data))


_VERSION_TAIL = re.compile(r"\s*[\-_]?\s*\d+(?:\.\d+){1,3}\s*$")


def preset_clashes(presets: list[tuple[Path, dict]]) -> list[set[int]]:
    """:func:`detect_clashes` for a pack's files, plus the ones whose
    names differ only by a version number at the end ("Mod 1.02.00" and
    "Mod 1.03.00"). Those are one mod made for two builds: their edits sit
    at different offsets, but installing both is never meant."""
    clashes = detect_clashes([d for _p, d in presets])
    same: dict[str, list[int]] = {}
    for i, (path, _d) in enumerate(presets):
        base = _VERSION_TAIL.sub("", path.stem).strip().lower()
        if base:
            same.setdefault(base, []).append(i)
    for idxs in same.values():
        for i in idxs:
            clashes[i] |= set(idxs) - {i}
    return clashes


def _set_relations(variants: list[dict], clashes: list[set[int]]) -> None:
    """Store each variant's radio group, and for one outside a group the
    file names of the variants it can't be combined with."""
    for i, (v, g) in enumerate(zip(variants, groups_from_clashes(clashes))):
        v["group"] = g
        v["related"] = True
        v.pop("clashes", None)
        if g == -1 and clashes[i]:
            v["clashes"] = [variants[j]["filename"]
                            for j in sorted(clashes[i])]


def clash_indices(variants: list[dict]) -> list[set[int]]:
    """The stored relations of a mod's variants back as indices: a radio
    group's other members, and the ones ``clashes`` names."""
    index = {v.get("filename"): i for i, v in enumerate(variants)}
    out: list[set[int]] = []
    for i, v in enumerate(variants):
        g = v.get("group", -1)
        named = {index[n] for n in v.get("clashes") or () if n in index}
        out.append((named | {j for j, w in enumerate(variants)
                             if g >= 0 and w.get("group", -1) == g}) - {i})
    return out


def regroup_variants(variants: list[dict], variants_dir: Path) -> bool:
    """Work the relations out again from the installed variant files, if
    that wasn't done yet. Returns whether ``variants`` changed.

    Mods imported by an earlier version stored groups that locked
    variants which can be combined, or left Format 3 ones ungrouped. A
    mod installed with "Allow multi-select" stays without groups: that
    was the user's decision.
    """
    if any(v.get("free") for v in variants) or all(
            v.get("related") for v in variants):
        return False
    try:
        presets = [(Path(v["filename"]), json.loads(
            (variants_dir / v["filename"]).read_text(encoding="utf-8-sig")))
            for v in variants]
    except (OSError, ValueError, KeyError, TypeError):
        return False
    _set_relations(variants, preset_clashes(presets))
    return True


# ── Import helpers ──────────────────────────────────────────────────

def compute_variant_labels(
    presets: list[tuple[Path, dict]],
) -> list[str]:
    """Return one display label per preset.

    Each label is `data.get("name")` (or `path.stem` if name is missing).
    When two or more presets resolve to the same label, the shallowest
    parent-folder depth that makes the colliding set unique is found
    and that hint is appended in parens.

    Used by both the picker dialog (so users can tell variants apart
    at install time) and the cog panel (so they stay distinguishable
    in the variants metadata persisted on the mod row).

    ZapZockt 2026-04-26 (GitHub #49): Character Creator v4.9 ships
    six JSONs all called "Female Animations" / "Male Animations".
    Without this, every UI surface showed three indistinguishable
    rows.
    """
    raw: list[str] = []
    for path, data in presets:
        name = (data.get("name") or path.stem)
        if isinstance(name, str):
            name = name.strip()
        else:
            name = path.stem
        raw.append(name or path.stem)

    counts: dict[str, int] = {}
    for n in raw:
        counts[n] = counts.get(n, 0) + 1

    colliding: dict[str, list[int]] = {}
    for i, base in enumerate(raw):
        if counts.get(base, 0) > 1:
            colliding.setdefault(base, []).append(i)

    out: list[str] = list(raw)
    for base, idxs in colliding.items():
        parents_for: list[list[str]] = [
            [p for p in presets[i][0].parts[:-1]
             if p and p not in (".", "/", "\\")]
            for i in idxs
        ]
        max_depth = max((len(pf) for pf in parents_for), default=0)
        chosen: list[str] = ["" for _ in idxs]
        for depth in range(1, max_depth + 1):
            hints = [
                pf[-depth] if depth <= len(pf) else ""
                for pf in parents_for
            ]
            if len(set(hints)) == len(hints):
                chosen = hints
                break
        else:
            chosen = ["/".join(pf) for pf in parents_for]
        for i, hint in zip(idxs, chosen):
            out[i] = f"{base} ({hint})" if hint else base
    return out


def _disambiguate_basenames(
    presets: list[tuple[Path, dict]],
) -> dict[Path, str]:
    """Map each preset's source path to a unique on-disk filename.

    When two or more presets share a basename (e.g. several
    `FemaleAnimations.json` files under different parent folders),
    prefix with parent folder name(s) so each preset gets a distinct
    name on disk.

    Bug from ZapZockt 2026-04-26 (GitHub #49): Character Creator v4.9
    ships six JSONs all called FemaleAnimations.json or
    MaleAnimations.json. Without this, copy_variants_to_mod_dir
    overwrote them all into one file.
    """
    name_counts: dict[str, int] = {}
    for path, _ in presets:
        name_counts[path.name] = name_counts.get(path.name, 0) + 1

    out: dict[Path, str] = {}
    for path, _ in presets:
        if name_counts[path.name] <= 1:
            out[path] = path.name
            continue
        parts = list(path.parts)
        # Walk up parents, prefixing with each, until the resulting
        # name is unique across the preset set.
        prefix_parts: list[str] = []
        for i in range(len(parts) - 2, -1, -1):
            prefix_parts.insert(0, parts[i])
            candidate = "__".join(prefix_parts) + "__" + path.name
            # Sanitize: strip drive letters / colons / slashes that
            # the OS won't accept as filename characters.
            safe = candidate.replace(":", "").replace("/", "_")
            safe = safe.replace("\\", "_")
            if safe not in out.values():
                out[path] = safe
                break
        else:
            # All parent paths exhausted, fall back to a hash suffix.
            import hashlib
            digest = hashlib.sha1(str(path).encode("utf-8")).hexdigest()[:8]
            out[path] = f"{path.stem}__{digest}{path.suffix}"
    return out


def build_variants_metadata(
    presets: list[tuple[Path, dict]],
    initial_selection: set[Path] | None = None,
    free: bool = False,
) -> list[dict]:
    """Turn picker results into the ``variants`` JSON blob stored on the mod.

    ``initial_selection`` — paths the user ticked at the picker. Those start
    ``enabled=True`` (of two that clash, the first). Remaining presets are
    stored disabled so the cog panel can later enable them without
    re-importing.

    ``free`` — the user pressed "Allow multi-select": every tick is kept,
    no variant is grouped with another, and ``"free": true`` on each says
    so to the cog panel and to later changes.

    When ``initial_selection`` is None, falls back to JMM-ish behaviour:
    enable the first variant in each conflict group + all independents.
    """
    clashes = ([set() for _ in presets] if free
               else preset_clashes(presets))
    group_ids = groups_from_clashes(clashes)
    selection = initial_selection or set()
    taken: set[int] = set()
    # with nothing ticked, each group's default is its first variant in
    # natural order (x2 before x10), not the first in the archive listing
    first_of: dict[int, int] = {}
    for idx, ((path, _d), group) in enumerate(zip(presets, group_ids)):
        if group != -1 and (group not in first_of or _natural(path.name)
                            < _natural(presets[first_of[group]][0].name)):
            first_of[group] = idx
    variants: list[dict] = []
    disamb = _disambiguate_basenames(presets)
    disamb_labels = compute_variant_labels(presets)
    for idx, ((path, data), group) in enumerate(zip(presets, group_ids)):
        data = plain_details(data)
        label = disamb_labels[idx] if idx < len(
            disamb_labels) else (data.get("name") or path.stem).strip()
        version = data.get("version")
        author = data.get("author")
        description = data.get("description")

        if selection:
            # User-driven: every tick, the first of two that clash.
            enabled = path in selection and not (clashes[idx] & taken)
            if path in selection and not enabled:
                logger.warning(
                    "variant import: %s was ticked together with a variant "
                    "it can't be combined with; it starts switched off",
                    path.name)
        elif group != -1:
            # Fallback: auto-pick first per group + all independents.
            enabled = first_of.get(group) == idx
        else:
            enabled = not (clashes[idx] & taken)
        if enabled:
            taken.add(idx)

        variants.append({
            "label": label,
            "filename": disamb.get(path, path.name),
            "version": version,
            "author": author,
            "description": description,
            "enabled": bool(enabled),
            "group": int(group),
        })
        if free:
            variants[-1]["free"] = True
    _set_relations(variants, clashes)
    return variants


class VariantStagingError(RuntimeError):
    """A staged re-import didn't produce everything it promised.

    Raised before anything the user already has is touched, so the
    caller can abort with the installed mod still intact.
    """


def verify_staged_variants(
    presets: list[tuple[Path, dict]], staged_dir: Path,
) -> None:
    """Check the staged copy actually contains every variant.

    ``copy_variants_to_mod_dir`` logs and continues when a copy fails,
    so "it returned" is not evidence that the files are there. A
    re-import that swaps a half-populated directory over the user's
    installed mod would lose variants silently, which is the same
    class of problem as GitHub #314 with a quieter failure mode.

    Raises :class:`VariantStagingError` naming what's missing.
    """
    expected = _disambiguate_basenames(presets)
    vdir = staged_dir / "variants"
    missing = [
        expected.get(src, src.name) for src, _data in presets
        if not (vdir / expected.get(src, src.name)).is_file()
    ]
    if missing:
        raise VariantStagingError(
            f"{len(missing)} of {len(presets)} variant file(s) did not "
            f"copy: {', '.join(sorted(missing)[:5])}"
            + (" ..." if len(missing) > 5 else ""))
    empty = [
        expected.get(src, src.name) for src, _data in presets
        if (vdir / expected.get(src, src.name)).stat().st_size == 0
    ]
    if empty:
        raise VariantStagingError(
            f"{len(empty)} staged variant file(s) are empty: "
            f"{', '.join(sorted(empty)[:5])}")


def copy_variants_to_mod_dir(
    presets: list[tuple[Path, dict]],
    mod_dir: Path,
) -> Path:
    """Copy each picked JSON into ``<mod_dir>/variants/`` (unique names).

    Returns the variants directory path. Existing files are overwritten so
    a re-import refreshes stale patch data. When two presets share a
    basename, parent-folder prefixes are added to keep both copies on
    disk (see ``_disambiguate_basenames``).
    """
    vdir = mod_dir / "variants"
    vdir.mkdir(parents=True, exist_ok=True)
    disamb = _disambiguate_basenames(presets)
    for src_path, _data in presets:
        dest = vdir / disamb.get(src_path, src_path.name)
        try:
            shutil.copy2(src_path, dest)
        except Exception as e:
            logger.error("variant copy failed (%s, %s): %s", src_path, dest, e)
    return vdir


# ── merged.json synthesis ───────────────────────────────────────────

def synthesize_merged_json(
    mod_dir: Path,
    variants: list[dict],
    base_meta: dict | None = None,
    label_selections: dict[str, list[str]] | None = None,
) -> Path:
    """Write ``<mod_dir>/merged.json`` with patches from every enabled
    variant concatenated. ``mods.json_source`` should point at this file.

    ``base_meta`` may supply ``name`` / ``description`` / ``author`` /
    ``version`` — otherwise those are drawn from the first enabled
    variant.

    ``label_selections`` optionally narrows each variant's patches to
    only the labeled changes the user opted into via the per-variant
    cog dialog. Keyed by the variant's ``filename``; value is the list
    of labels that should survive. A variant whose filename is absent
    from the dict keeps ALL its changes (backward-compatible default).
    """
    vdir = mod_dir / "variants"
    enabled = [v for v in variants if v.get("enabled")]

    merged: dict = {
        "patches": [],
        "_variant_source": True,
    }
    if base_meta:
        for k in ("name", "author", "version", "description"):
            val = base_meta.get(k)
            if val:
                merged[k] = val

    for v in enabled:
        vpath = vdir / v["filename"]
        if not vpath.exists():
            logger.warning("variant file missing: %s", vpath)
            continue
        try:
            # utf-8-sig: tolerate BOM-prefixed variant JSONs (mod-author
            # files; matches the F3 scanner and mutex detector).
            data = json.loads(vpath.read_text(encoding="utf-8-sig"))
        except Exception as e:
            logger.error("variant parse failed (%s): %s", vpath, e)
            continue
        # Borrow top-level fields from the first variant if base_meta didn't
        # supply them.
        for k in ("name", "author", "version", "description"):
            if k not in merged and data.get(k):
                merged[k] = data[k]
        if isinstance(data, dict) and data.get("format") == 3:
            # A Format 3 variant carries intents, not byte patches: its
            # targets go into a Format 3 merged.json (Apply reads it as
            # one), each target block kept as the variant wrote it.
            merged["format"] = 3
            tg = data.get("targets")
            if isinstance(tg, list):
                merged.setdefault("targets", []).extend(tg)
            elif isinstance(data.get("intents"), list):
                # (the parser takes "target" too when a file has both)
                file = data.get("target") or data.get("file")
                if file:
                    merged.setdefault("targets", []).append(
                        {"file": file, "intents": data["intents"]})
            continue
        # Stable (patch_idx, change_idx) selection keys. Label-TEXT
        # matching (the previous approach) broke on any variant that
        # reused a label across multiple changes — picking one silently
        # picked every other change sharing that text. Codex P1.
        #
        # A small legacy concession: if picks is a list of plain
        # strings (DBs that wrote the old format before this fix),
        # fall back to label-text matching with a warning so users
        # don't lose their prior selections outright.
        selected_keys: set[tuple[int, int]] | None = None
        legacy_labels: set[str] | None = None
        if label_selections is not None:
            picks = label_selections.get(v["filename"])
            if picks is not None:
                if picks and isinstance(picks[0], str):
                    logger.warning(
                        "variant mod: legacy label-string selections for "
                        "'%s' — label collisions may resolve wrong. "
                        "Re-pick via the cog to upgrade the format.",
                        v["filename"])
                    legacy_labels = set(picks)
                else:
                    try:
                        selected_keys = {
                            (int(pi), int(ci)) for pi, ci in picks
                        }
                    except (TypeError, ValueError):
                        logger.warning(
                            "variant mod: malformed label picks for '%s', "
                            "keeping all changes", v["filename"])
        for p_idx, p in enumerate(data.get("patches", [])):
            if selected_keys is None and legacy_labels is None:
                merged["patches"].append(p)
                continue
            # Filter changes by (patch_idx, change_idx). Changes with
            # no label are kept unconditionally — they can't be
            # toggled in the UI.
            def _keep(c_idx: int, c: dict) -> bool:
                if "label" not in c:
                    return True
                if selected_keys is not None:
                    return (p_idx, c_idx) in selected_keys
                # legacy fallback
                return c.get("label") in (legacy_labels or set())
            kept = [
                c for c_idx, c in enumerate(p.get("changes", []))
                if _keep(c_idx, c)
            ]
            if kept:
                p_copy = dict(p)
                p_copy["changes"] = kept
                merged["patches"].append(p_copy)

    if merged.get("format") == 3 and merged["patches"]:
        # Byte-patch and Format 3 variants can't share one merged file:
        # Apply would read only one kind and drop the other unseen.
        raise ValueError(
            "this mod's enabled variants mix byte patches and Format 3 "
            "intents; enable variants of one kind")
    if merged.get("format") == 3:
        del merged["patches"]
    dest = mod_dir / "merged.json"
    dest.write_text(json.dumps(merged, indent=2), encoding="utf-8")
    return dest


# ── Single-row import for multi-variant drops ───────────────────────

def import_multi_variant(
    presets: list[tuple[Path, dict]],
    source: Path,
    game_dir: Path,
    mods_dir: Path,
    db,
    existing_mod_id: int | None = None,
    initial_selection: set[Path] | None = None,
    free: bool = False,
    note: bool = True,
) -> dict | None:
    """Turn a multi-JSON picker selection into a single mod row.

    Every preset passed in is copied under ``variants/`` so the cog can
    toggle any of them later. ``initial_selection`` — paths the user
    ticked at the picker — starts enabled; the rest are stored disabled
    (and accessible via the cog panel). ``free`` — "Allow multi-select" was
    on (see :func:`build_variants_metadata`).

    Layout produced::

        CDMods/mods/<mod_id>/variants/<original-json-filename>   (one per preset)
        CDMods/mods/<mod_id>/merged.json                         (enabled subset)

    Returns ``{"mod_id": int, "mod_name": str, "variants": [...],
    "merged_json": str, "info": str}`` on success, or ``None`` on empty
    input. ``info``: what Apply will do with the enabled presets' changes to
    the game's data tables, for the import's message ("" for none). That
    reads those tables, which takes seconds: with ``note`` off it stays ""
    and the caller asks :func:`table_note` where nobody waits for it.
    """
    if not presets:
        return None

    # Re-import preserving prior selection (A5). When re-importing
    # over an existing mod, carry the old variants' enabled state
    # for variants whose filename still exists — the user's pick
    # survives an update-drop instead of silently resetting to the
    # first variant.
    carryover_selection: set[Path] | None = None
    if existing_mod_id is not None and initial_selection is None:
        try:
            old_row = db.connection.execute(
                "SELECT variants FROM mods WHERE id = ?",
                (existing_mod_id,)).fetchone()
            if old_row and old_row[0]:
                old_variants = json.loads(old_row[0])
                # the names the files were stored under, which differ
                # from p.name when two share one
                stored_as = _disambiguate_basenames(presets)
                old_enabled_names = {
                    v["filename"] for v in old_variants
                    if isinstance(v, dict) and v.get("enabled")
                }
                carryover = {
                    p for p, _d in presets
                    if stored_as[p] in old_enabled_names
                }
                free = free or any(
                    isinstance(v, dict) and v.get("free")
                    for v in old_variants)
                if carryover:
                    carryover_selection = carryover
                    logger.info(
                        "variant re-import: carrying over %d "
                        "enabled variants from prior mod_id=%d",
                        len(carryover), existing_mod_id)
        except Exception as _e:
            logger.debug(
                "variant re-import: carryover lookup failed: %s", _e)

    variants_meta = build_variants_metadata(
        presets, initial_selection or carryover_selection, free=free)
    mod_name = derive_mod_name_from_source(source, fallback=presets[0][0].stem)

    # Stamp against current game version so the mod can be flagged if the
    # game updates beneath it.
    from cdumm.engine.version_detector import detect_game_version
    try:
        game_ver_hash = detect_game_version(game_dir)
    except Exception:
        game_ver_hash = None

    # Pull author/version from the FIRST variant so the card shows something.
    first = plain_details(presets[0][1])
    author = first.get("author")
    version = first.get("version")
    description = first.get("description")

    merged_meta = {
        "name": mod_name,
        "author": author,
        "version": version,
        "description": description,
    }

    # GitHub #314: stage first, swap last. This used to DELETE the
    # deltas and rmtree the mod directory and only THEN start copying
    # the new files in, so a disk-full, a locked file, an antivirus hold
    # on a freshly written file or a permissions blip between the two
    # left the user's installed mod deleted with nothing to put back.
    # The caller catches broadly and reports "couldn't import", so it
    # read as though nothing had happened.
    #
    # Now everything is built in a sibling directory first. The old
    # content is not touched until the replacement is complete AND
    # verified, the swap is a rename, and the previous directory is kept
    # until the database has committed , so any failure along the way
    # can put it back.
    mods_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=mods_dir))
    backup: Path | None = None
    swapped = False
    try:
        copy_variants_to_mod_dir(presets, staging)
        verify_staged_variants(presets, staging)
        merged_name = synthesize_merged_json(
            staging, variants_meta, merged_meta).name

        if existing_mod_id is not None:
            mod_id = existing_mod_id
            db.connection.execute(
                "DELETE FROM mod_deltas WHERE mod_id = ?", (mod_id,))
            # Bug from Faisal 2026-05-03 (NPC Trust Gain "Click To Update"
            # left pill red): the re-import path was rewriting deltas and
            # the mod_dir but leaving the identity fields stale. Result:
            # mods.version stayed at the OLD version after a successful
            # update, so the next Nexus update check kept flagging the mod
            # as outdated. Mirror the INSERT branch's identity fields here.
            db.connection.execute(
                "UPDATE mods SET name = ?, author = ?, version = ?, "
                "description = ?, game_version_hash = ?, "
                "last_apply_skipped_count = 0, "
                "last_apply_skip_summary = NULL WHERE id = ?",
                (mod_name, author, version, description,
                 game_ver_hash, mod_id))
            from cdumm.steam_fetch.offers import forget_refusals
            forget_refusals(db.connection, mod_id)
        else:
            priority = db.connection.execute(
                "SELECT COALESCE(MAX(priority), 0) + 1 FROM mods"
            ).fetchone()[0]
            cur = db.connection.execute(
                "INSERT INTO mods (name, mod_type, priority, author, "
                "version, description, game_version_hash, configurable) "
                "VALUES (?, 'paz', ?, ?, ?, ?, ?, 1)",
                (mod_name, priority, author, version, description,
                 game_ver_hash),
            )
            mod_id = cur.lastrowid

        mod_dir = mods_dir / str(mod_id)
        merged_path = mod_dir / merged_name
        db.connection.execute(
            "UPDATE mods SET json_source = ?, variants = ?, configurable = 1 "
            "WHERE id = ?",
            (str(merged_path), json.dumps(variants_meta), mod_id),
        )

        # The swap. Everything above is reversible; from here the old
        # directory is only ever moved aside, never removed, until the
        # commit below has succeeded.
        if mod_dir.exists():
            backup = mods_dir / f".replaced-{mod_id}-{os.getpid()}"
            if backup.exists():
                shutil.rmtree(backup, ignore_errors=True)
            os.replace(mod_dir, backup)
        os.replace(staging, mod_dir)
        swapped = True
        staging = None

        db.connection.commit()
    except Exception:
        with suppress(Exception):
            db.connection.rollback()
        # Restore whenever the old directory was moved aside, whether or
        # not the replacement made it into place. Keying this off
        # ``swapped`` instead would let the finally-block delete the
        # backup when the second rename was the thing that failed , the
        # very data loss this is meant to prevent.
        if backup is not None:
            with suppress(Exception):
                if swapped:
                    shutil.rmtree(mod_dir, ignore_errors=True)
            with suppress(Exception):
                os.replace(backup, mod_dir)
                backup = None
            if backup is None:
                logger.error(
                    "variant re-import failed %s the swap; restored the "
                    "previous mod directory for mod_id=%s",
                    "after" if swapped else "during", existing_mod_id)
            else:
                # The restore itself failed, so ``backup = None`` above
                # never ran. Do not claim a recovery that didn't happen --
                # this is the message someone reads while trying to get
                # their mod back. The finally-block leaves the backup in
                # place and logs where to find it.
                logger.error(
                    "variant re-import failed %s the swap AND the previous "
                    "mod directory could not be restored for mod_id=%s",
                    "after" if swapped else "during", existing_mod_id)
        else:
            logger.error(
                "variant re-import failed before touching the installed "
                "mod (mod_id=%s); nothing was removed", existing_mod_id)
        raise
    finally:
        if staging is not None:
            shutil.rmtree(staging, ignore_errors=True)
        if backup is not None:
            # Delete the backup ONLY once the mod directory is confirmed
            # back in place. Two paths reach here with ``backup`` still
            # set and the directory missing, and in both the backup is
            # the user's only remaining copy:
            #
            #   * the restoring ``os.replace(backup, mod_dir)`` above sits
            #     inside ``suppress(Exception)``, so when IT fails the
            #     following ``backup = None`` never runs;
            #   * a BaseException (KeyboardInterrupt, SystemExit) raised
            #     after the backup rename skips ``except Exception``
            #     entirely, while this block still runs.
            #
            # Keying this off "we reached the finally" rather than "the
            # directory is actually there" re-creates exactly the data
            # loss this staging rewrite exists to eliminate.
            if mod_dir.exists():
                shutil.rmtree(backup, ignore_errors=True)
            else:
                logger.error(
                    "variant re-import for mod_id=%s could not restore the "
                    "mod directory; the previous copy has been LEFT IN "
                    "PLACE at %s -- move it back to %s to recover",
                    existing_mod_id, backup, mod_dir)

    # Adjacent fix from systematic-debugging review of the version-
    # update bug: the apply fingerprint hashed mods.json_source PATH
    # (not contents) plus mod_deltas (always empty for variant mods).
    # Bust it via the centralized helper so the next Apply re-runs.
    from cdumm.engine.apply_engine import invalidate_apply_fingerprint
    invalidate_apply_fingerprint(game_dir)

    logger.info("variant mod: created id=%d '%s' with %d variants "
                "(%d enabled, %d conflict groups)",
                mod_id, mod_name, len(variants_meta),
                sum(1 for v in variants_meta if v["enabled"]),
                len({v["group"] for v in variants_meta if v["group"] >= 0})),

    return {
        "mod_id": mod_id,
        "mod_name": mod_name,
        "variants": variants_meta,
        "merged_json": str(merged_path),
        "info": (table_note(db, mod_id, merged_path, game_dir)
                 if note else ""),
    }


def table_note(db, mod_id: int, merged_json: str | Path,
               game_dir: Path) -> str:
    """What Apply will do with the data table changes of the presets
    :func:`import_multi_variant` just imported, "" for none."""
    from cdumm.engine.import_handler import _table_patch_note
    try:
        merged = json.loads(Path(merged_json).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return _table_patch_note(db, mod_id, merged, game_dir)


def _persist_selected_labels(db, mod_id: int,
                             effective_labels: dict) -> None:
    """Upsert ``selected_labels`` on the mod_config row without
    clobbering sibling columns.

    The previous path used ``INSERT OR REPLACE INTO mod_config
    (mod_id, selected_labels)`` which — per SQLite semantics — deletes
    the whole row and recreates it with only the listed columns. Any
    ``custom_values`` the user had saved earlier silently vanished on
    every variant Apply. Codex P2 finding.

    The two-step INSERT-then-UPDATE keeps every other column intact
    while updating just the selected_labels blob.
    """
    db.connection.execute(
        "INSERT OR IGNORE INTO mod_config (mod_id) VALUES (?)",
        (mod_id,))
    db.connection.execute(
        "UPDATE mod_config SET selected_labels = ? WHERE mod_id = ?",
        (json.dumps(effective_labels), mod_id))


def update_variant_selection(
    mod_id: int, selection: list[dict], mods_dir: Path, db,
    label_selections: dict[str, list[str]] | None = None,
) -> None:
    """Called by the cog's Apply button. ``selection`` must mirror the
    variants-row order; only the ``enabled`` field is used here. Two
    variants that clash are never both enabled, unless the mod was
    installed with "Allow multi-select".

    ``label_selections`` optionally narrows each variant's internal
    labeled changes (e.g. Unlimited Dragon Flying's five Ride Duration
    presets → pick one). Keyed by variant filename; the value is the
    list of labels the user ticked in the per-variant cog sub-dialog.
    Persisted to ``mod_config.selected_labels`` so the choice survives
    across sessions.
    """
    row = db.connection.execute(
        "SELECT variants FROM mods WHERE id = ?", (mod_id,)
    ).fetchone()
    if not row or not row[0]:
        logger.warning("variant update: mod %d has no variants column", mod_id)
        return
    try:
        existing = json.loads(row[0])
    except Exception as e:
        logger.error("variant update: bad JSON on mod %d: %s", mod_id, e)
        return

    if len(selection) != len(existing):
        logger.error("variant update: selection length mismatch "
                     "(got %d, have %d)", len(selection), len(existing))
        return

    regroup_variants(existing, mods_dir / str(mod_id) / "variants")

    # Of two enabled variants that clash, the first one stays.
    clashes = clash_indices(existing)
    taken: set[int] = set()
    for i, (v, chosen) in enumerate(zip(existing, selection)):
        enabled = bool(chosen.get("enabled"))
        if enabled and clashes[i] & taken:
            logger.warning(
                "variant update: '%s' can't be combined with a variant that "
                "is on; it stays off", v.get("label") or v.get("filename"))
            enabled = False
        if enabled:
            taken.add(i)
        v["enabled"] = enabled

    mod_dir = mods_dir / str(mod_id)
    merged_meta_row = db.connection.execute(
        "SELECT name, author, version, description FROM mods WHERE id = ?",
        (mod_id,),
    ).fetchone()
    merged_meta = {
        "name": merged_meta_row[0] if merged_meta_row else None,
        "author": merged_meta_row[1] if merged_meta_row else None,
        "version": merged_meta_row[2] if merged_meta_row else None,
        "description": merged_meta_row[3] if merged_meta_row else None,
    }
    # Merge any previously-persisted label selections with the ones the
    # user just picked in this Apply. Only the variants the user touched
    # this round are replaced; others keep their last saved selection so
    # re-opening the cog and hitting Apply doesn't wipe untouched
    # variants back to "all labels enabled".
    stored_labels: dict[str, list[str]] = {}
    try:
        lbl_row = db.connection.execute(
            "SELECT selected_labels FROM mod_config WHERE mod_id = ?",
            (mod_id,)).fetchone()
        if lbl_row and lbl_row[0]:
            parsed = json.loads(lbl_row[0])
            if isinstance(parsed, dict):
                stored_labels = {
                    str(k): list(v) for k, v in parsed.items()
                    if isinstance(v, list)
                }
    except Exception:
        pass
    effective_labels = dict(stored_labels)
    if label_selections:
        effective_labels.update(label_selections)

    merged_path = synthesize_merged_json(
        mod_dir, existing, merged_meta,
        label_selections=effective_labels if effective_labels else None)

    db.connection.execute(
        "UPDATE mods SET variants = ?, json_source = ? WHERE id = ?",
        (json.dumps(existing), str(merged_path), mod_id),
    )
    if effective_labels:
        _persist_selected_labels(db, mod_id, effective_labels)
    db.connection.commit()
    logger.info("variant mod: mod_id=%d updated selection (%d/%d enabled%s)",
                mod_id,
                sum(1 for v in existing if v["enabled"]),
                len(existing),
                f", {len(label_selections)} variant(s) with label picks"
                if label_selections else "")


# ── Archive-name guess ───────────────────────────────────────────────

def derive_mod_name_from_source(source: Path, fallback: str) -> str:
    """Given the ZIP / folder the user dropped, produce a display name.

    Just prettifies the archive / folder name — per user preference
    (option b.i): ONE mod card per drop, named for the archive itself.
    """
    from cdumm.engine.import_handler import prettify_mod_name
    stem = source.stem if source.is_file() else source.name
    pretty = prettify_mod_name(stem) if stem else ""
    return pretty or fallback
