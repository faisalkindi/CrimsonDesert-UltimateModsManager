"""Three-level conflict detection engine.

Levels:
  1. PAPGT (metadata) — two mods modify PAMT in different directories → auto-handled
  2. PAZ (archive) — two mods modify the same PAZ at different byte ranges → warning
  3. Byte-range (data) — two mods modify overlapping byte ranges → conflict
"""
import logging
from dataclasses import dataclass
from pathlib import Path

from cdumm.archive.format_parsers import identify_records_for_file
from cdumm.archive.table_ext import alias_paths
from cdumm.engine.old_part_names_207 import same_row
from cdumm.engine.part_prefab_rows_207 import (
    full_path,
    parse_part_table,
    rows_by_key,
)
from cdumm.storage.database import Database

logger = logging.getLogger(__name__)

#: Format 3 ops that name the record they edit, so we can say up front
#: which items a mod touches. `match` selects by predicate; clone_record /
#: new_record / delete_record add or remove records. For those, the record
#: set isn't knowable without the game files — so we don't claim to know.
_KEYED_OPS = frozenset({"set", "array_append"})


@dataclass
class Conflict:
    mod_a_id: int
    mod_a_name: str
    mod_b_id: int
    mod_b_name: str
    file_path: str
    level: str  # "papgt", "paz", "byte_range"
    byte_start: int | None
    byte_end: int | None
    explanation: str
    winner_id: int | None = None
    winner_name: str | None = None


class ConflictDetector:
    def __init__(self, db: Database) -> None:
        self._db = db
        #: json_source -> {target: {(key, field)}}. Detection is O(mods^2),
        #: so each mod's Format 3 file is parsed once, not once per pair.
        self._f3_cache: dict[str, dict] = {}
        #: json_source -> {key_a: row} it adds to the character part list
        self._f3_part_rows: dict[str, dict] = {}
        #: delta_path -> {key_a: row} of a whole part list a mod installs,
        #: or None when it doesn't read
        self._whole_parts: dict[str, dict | None] = {}

    def _format3_touches(self, json_source: str | None) -> dict | None:
        """What a Format 3 mod actually edits: target -> {(key, field)}.

        GitHub #292 (falobos76, via #191). Two mods that both edit
        iteminfo.pabgb were declared to conflict UNCONDITIONALLY, even
        when one sets sockets on helmets and the other sets them on
        gloves. All of pinapana's socket mods really do apply together in
        game -- CDUMM just told the user they didn't, which pushes people
        to disable mods that were working. The worst kind of false
        positive.

        Format 3 mods carry per-record, per-field intents and apply_engine
        merges them, so CDUMM already KNOWS what each mod touches. The
        detector just wasn't looking: a Format 3 mod stores no delta and
        no byte ranges (its mod_deltas row is a stub whose byte_start/end
        are the PAZ ENTRY's, identical for every mod targeting that
        table), so file/entry granularity is all it had.

        Returns None when the intents can't be read -- the caller then
        keeps the old conservative "same entry = conflict" verdict rather
        than inventing a compatible one.
        """
        if not json_source:
            return None
        cached = self._f3_cache.get(json_source)
        if cached is not None:
            return cached or None
        try:
            from cdumm.engine.format3_handler import parse_format3_mod_targets
            pairs = parse_format3_mod_targets(Path(json_source))
        except Exception:
            self._f3_cache[json_source] = {}
            return None

        touches: dict[str, set] = {}
        for target, intents in pairs:
            if target.lower().endswith(".pappt"):
                # Rows added to the list of character parts are compared
                # by their values (_part_rows_info).
                rows = self._f3_part_rows.setdefault(json_source, {})
                for k, r in rows_by_key(target, intents).items():
                    rows.setdefault(k, r)
                touches[target] = {(k, "row") for k in rows}
                continue
            for intent in intents:
                # Which records an intent hits is only knowable up front for
                # ops that name their record. A `match` intent selects by a
                # predicate and parses with **key=0** — not None — so a naive
                # guard reads it as "edits item 0" and cheerfully declares it
                # compatible with everything. Gate on the OP, not the key.
                if intent.op not in _KEYED_OPS:
                    touches[target] = None
                    break
                if touches.get(target, set()) is None:
                    continue
                touches.setdefault(target, set()).add(
                    (intent.key, intent.field))
        self._f3_cache[json_source] = touches
        return touches

    @staticmethod
    def _entry_matches(target: str, entry_path: str) -> bool:
        """A Format 3 target is a bare name (iteminfo.pabgb); an entry_path
        may be the full game path. Compare on the basename -- the same trap
        that made `match` select zero records (#275) and array_append a
        no-op (#278).

        Compare on the alias set, not the literal basename: mods declare
        ``iteminfo.pabgb`` while a post-2026-09-04 entry_path reads
        ``gamedata/iteminfo.staticinfobody``. A literal compare misses,
        and two Format 3 mods editing the same table stop being seen as
        touching the same file (cdumm.archive.table_ext).
        """
        t = (target or "").lower().replace("\\", "/").rsplit("/", 1)[-1]
        e = (entry_path or "").lower().replace("\\", "/").rsplit("/", 1)[-1]
        return bool(t) and e in alias_paths(t)

    def _part_rows_info(
        self, entry_path: str,
        mod_a_name: str, mod_b_name: str,
        a_deltas: list[dict], b_deltas: list[dict],
    ) -> tuple[str, bool] | None:
        """:meth:`_semantic_conflict_info` for the list of character parts.

        Rows of two mods go in side by side, and on top of the whole file
        another mod installs. They only conflict on a ``key_a`` both give
        other values. None: both install the whole file, or one can't be
        read."""
        def rows_of(deltas: list[dict]) -> tuple[dict, bool] | None:
            """({key_a: row}, installs the whole file)"""
            rows: dict = {}
            whole = False
            for d in deltas:
                if d.get("delta_path") and full_path(d.get("entry_path")):
                    theirs = self._whole_part_rows(d["delta_path"])
                    if theirs is None:
                        return None
                    rows.update(theirs)
                    whole = True
            src = deltas[0].get("json_source") if deltas else None
            if src:
                if self._format3_touches(src) is None:
                    return None         # a byte patch, say
                rows.update(self._f3_part_rows.get(src, {}))
            return rows, whole

        a, b = rows_of(a_deltas), rows_of(b_deltas)
        if a is None or b is None or (a[1] and b[1]):
            return None
        shared = a[0].keys() & b[0].keys()
        differ = [k for k in shared if not same_row(a[0][k], b[0][k])]
        if differ:
            return ((f"{mod_a_name} and {mod_b_name} both change row on "
                     f"{len(differ)} of the same item(s) in {entry_path}."),
                    True)
        if a[1] or b[1]:
            one, other = ((mod_a_name, mod_b_name) if a[1]
                          else (mod_b_name, mod_a_name))
            return ((f"{one} installs the whole {entry_path}, and the rows "
                     f"of {other} are added to it. Both apply — compatible."),
                    False)
        why = (f"the {len(shared)} row(s) both add are the same" if shared
               else "different items")
        return ((f"{mod_a_name} ({len(a[0])} item(s)) and {mod_b_name} "
                 f"({len(b[0])} item(s)) both edit {entry_path}, but "
                 f"{why}. Both apply — compatible."), False)

    def _whole_part_rows(self, delta_path: str) -> dict | None:
        """{key_a: row} of the whole part list a mod installs."""
        if delta_path not in self._whole_parts:
            from pathlib import Path

            from cdumm.engine.delta_engine import load_entry_delta
            try:
                data, _meta = load_entry_delta(Path(delta_path))
                self._whole_parts[delta_path] = {
                    r[0].lower(): r for r in parse_part_table(data).rows}
            except Exception:
                logger.debug("%s: no part list read", delta_path,
                             exc_info=True)
                self._whole_parts[delta_path] = None
        return self._whole_parts[delta_path]

    def _semantic_conflict_info(
        self, entry_path: str,
        mod_a_name: str, mod_b_name: str,
        a_deltas: list[dict], b_deltas: list[dict],
    ) -> tuple[str, bool] | None:
        """Compare two mods on this entry at RECORD + FIELD level.

        Returns ``(explanation, is_conflict)``, or None when either mod's
        intents can't be read (caller keeps the conservative verdict).
        """
        if full_path(entry_path):
            return self._part_rows_info(entry_path, mod_a_name, mod_b_name,
                                        a_deltas, b_deltas)
        a_src = a_deltas[0].get("json_source") if a_deltas else None
        b_src = b_deltas[0].get("json_source") if b_deltas else None
        a_all = self._format3_touches(a_src)
        b_all = self._format3_touches(b_src)
        if not a_all or not b_all:
            return None

        def _for(all_touches):
            for target, keys in all_touches.items():
                if self._entry_matches(target, entry_path):
                    return keys
            return None

        a = _for(a_all)
        b = _for(b_all)
        if a is None or b is None:
            # one of them uses `match` on this table (or doesn't target it
            # at all) -- we can't say, so we don't.
            return None

        shared = a & b
        if shared:
            fields = sorted({f for _, f in shared})
            records = len({k for k, _ in shared})
            return (
                f"{mod_a_name} and {mod_b_name} both change "
                f"{', '.join(fields)} on {records} of the same "
                f"item(s) in {entry_path}.", True)

        a_recs = {k for k, _ in a}
        b_recs = {k for k, _ in b}
        if a_recs & b_recs:
            why = (f"the same {len(a_recs & b_recs)} item(s), but "
                   f"different fields")
        else:
            why = "different items"
        return (
            f"{mod_a_name} ({len(a_recs)} item(s)) and {mod_b_name} "
            f"({len(b_recs)} item(s)) both edit {entry_path}, but "
            f"{why}. Both apply — compatible.", False)

    @staticmethod
    def _texture_list_info(
        entry_path: str, mod_a_name: str, mod_b_name: str,
        a_deltas: list[dict], b_deltas: list[dict],
    ) -> tuple[str, bool] | None:
        """The same for two mods' copies of a texture list, which Apply
        merges name by name: only a name both give, with another content,
        is a conflict. None when the entry isn't such a list."""
        if not entry_path.lower().endswith(".xml"):
            return None
        from cdumm.engine.delta_engine import load_entry_delta
        from cdumm.engine.texture_lists import entries_in

        def _read(deltas: list[dict]) -> dict | None:
            out: dict = {}
            for d in deltas:
                if d.get("entry_path") != entry_path:
                    continue
                try:
                    body, _meta = load_entry_delta(Path(d["delta_path"]))
                except (OSError, ValueError, TypeError):
                    return None
                found = entries_in(body)
                if found is None:
                    return None
                out.update(found)
            return out or None

        a = _read(a_deltas)
        b = _read(b_deltas) if a else None
        if a is None or b is None:
            return None
        name = entry_path.rsplit("/", 1)[-1]
        both = sorted(k[1] for k in a.keys() & b.keys() if a[k] != b[k])
        if not both:
            return ((f"{mod_a_name} and {mod_b_name} both add to the texture "
                     f"list {name}. Both apply: compatible."), False)
        more = f" and {len(both) - 3} more" if len(both) > 3 else ""
        return ((f"{mod_a_name} and {mod_b_name} give different content for "
                 f"the same entries of {name}: {', '.join(both[:3])}{more}."),
                True)

    def detect_all(self) -> list[Conflict]:
        """Run full conflict detection across all enabled mods.

        Returns list of Conflict objects. PAPGT conflicts are informational
        (auto-handled). PAZ and byte-range conflicts require user attention.
        """
        conflicts: list[Conflict] = []

        # Get all enabled mods with their deltas
        enabled_mods = self._get_enabled_mods()
        if len(enabled_mods) < 2:
            return conflicts

        # Compare each pair of mods (cap total conflicts to prevent UI freeze)
        MAX_CONFLICTS = 200
        mod_ids = list(enabled_mods.keys())
        for i in range(len(mod_ids)):
            for j in range(i + 1, len(mod_ids)):
                pair_conflicts = self._compare_mods(
                    mod_ids[i], enabled_mods[mod_ids[i]],
                    mod_ids[j], enabled_mods[mod_ids[j]],
                )
                conflicts.extend(pair_conflicts)
                if len(conflicts) >= MAX_CONFLICTS:
                    break
            if len(conflicts) >= MAX_CONFLICTS:
                break

        # Store conflicts in database
        self._save_conflicts(conflicts)

        return conflicts

    def check_new_mod(self, mod_id: int) -> list[Conflict]:
        """Check a single mod against all other enabled mods."""
        conflicts: list[Conflict] = []

        enabled_mods = self._get_enabled_mods()
        if mod_id not in enabled_mods:
            return conflicts

        new_mod_deltas = enabled_mods[mod_id]
        for other_id, other_deltas in enabled_mods.items():
            if other_id == mod_id:
                continue
            pair_conflicts = self._compare_mods(mod_id, new_mod_deltas, other_id, other_deltas)
            conflicts.extend(pair_conflicts)

        return conflicts

    def _get_enabled_mods(self) -> dict[int, list[dict]]:
        """Get all enabled PAZ mods with their delta byte ranges and priority."""
        # json_source is where a Format 3 mod's intents actually live. It
        # was never selected, so the detector had no way to see WHAT a mod
        # edits -- only which file (#292).
        cursor = self._db.connection.execute(
            "SELECT m.id, m.name, m.priority, md.file_path, md.byte_start, md.byte_end, "
            "md.entry_path, md.delta_path, m.conflict_mode, m.json_source "
            "FROM mods m JOIN mod_deltas md ON m.id = md.mod_id "
            "WHERE m.enabled = 1 AND m.mod_type = 'paz' "
            "ORDER BY m.priority"
        )
        mods: dict[int, list[dict]] = {}
        for (mod_id, mod_name, priority, file_path, byte_start, byte_end,
             entry_path, delta_path, conflict_mode,
             json_source) in cursor.fetchall():
            if mod_id not in mods:
                mods[mod_id] = []
            mods[mod_id].append({
                "name": mod_name,
                "priority": priority,
                "file_path": file_path,
                "byte_start": byte_start,
                "byte_end": byte_end,
                # mods write the part list's path in more than one way
                "entry_path": full_path(entry_path) or entry_path,
                "delta_path": delta_path,
                "conflict_mode": conflict_mode or "normal",
                "json_source": json_source,
            })
        return mods

    def _compare_mods(
        self,
        mod_a_id: int, mod_a_deltas: list[dict],
        mod_b_id: int, mod_b_deltas: list[dict],
    ) -> list[Conflict]:
        """Compare two mods for conflicts at all three levels."""
        conflicts: list[Conflict] = []
        mod_a_name = mod_a_deltas[0]["name"] if mod_a_deltas else f"Mod {mod_a_id}"
        mod_b_name = mod_b_deltas[0]["name"] if mod_b_deltas else f"Mod {mod_b_id}"
        mod_a_priority = mod_a_deltas[0].get("priority", 0) if mod_a_deltas else 0
        mod_b_priority = mod_b_deltas[0].get("priority", 0) if mod_b_deltas else 0
        a_override = mod_a_deltas[0].get("conflict_mode") == "override" if mod_a_deltas else False
        b_override = mod_b_deltas[0].get("conflict_mode") == "override" if mod_b_deltas else False

        double_override = a_override and b_override
        if a_override and not b_override:
            winner_id, winner_name = mod_a_id, mod_a_name
        elif b_override and not a_override:
            winner_id, winner_name = mod_b_id, mod_b_name
        elif mod_a_priority <= mod_b_priority:
            # Lower priority number = higher in list = applied last = wins
            winner_id, winner_name = mod_a_id, mod_a_name
        else:
            winner_id, winner_name = mod_b_id, mod_b_name

        # Build winner reason for explanations
        if double_override:
            _winner_reason = f"WARNING: both mods declare override — {winner_name} wins by priority"
        elif a_override or b_override:
            _winner_reason = f"{winner_name} (override mode)"
        else:
            _winner_reason = f"{winner_name} (higher load order)"

        # Group deltas by file
        a_files: dict[str, list[dict]] = {}
        for d in mod_a_deltas:
            a_files.setdefault(d["file_path"], []).append(d)

        b_files: dict[str, list[dict]] = {}
        for d in mod_b_deltas:
            b_files.setdefault(d["file_path"], []).append(d)

        # Find common files
        common_files = set(a_files.keys()) & set(b_files.keys())

        # Check for PAPGT-level: different directories modifying PAMT
        a_dirs = {f.split("/")[0] for f in a_files if "/" in f}
        b_dirs = {f.split("/")[0] for f in b_files if "/" in f}
        a_pamt = any("pamt" in f.lower() for f in a_files)
        b_pamt = any("pamt" in f.lower() for f in b_files)

        if a_pamt and b_pamt and a_dirs != b_dirs:
            conflicts.append(Conflict(
                mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                file_path="meta/0.papgt",
                level="papgt",
                byte_start=None, byte_end=None,
                explanation=(
                    f"{mod_a_name} and {mod_b_name} modify PAMT files in different directories. "
                    "PAPGT will be rebuilt automatically — no action needed."
                ),
            ))

        if not common_files:
            return conflicts

        # For each shared file, check for conflicts
        for file_path in common_files:
            a_deltas = a_files[file_path]
            b_deltas = b_files[file_path]

            # Check if both mods use ENTR deltas for this file — compare at entry level
            a_entries = {d["entry_path"] for d in a_deltas if d.get("entry_path")}
            b_entries = {d["entry_path"] for d in b_deltas if d.get("entry_path")}

            if a_entries and b_entries:
                # Both use ENTR deltas — compare at entry level
                shared_entries = a_entries & b_entries
                if shared_entries:
                    for entry_path in sorted(shared_entries):
                        # Same table is NOT the same edit. Compare on
                        # (record, field) when both mods carry intents
                        # (#292) — two socket mods on different items
                        # compose, and saying otherwise makes people
                        # disable mods that were working.
                        sem = self._semantic_conflict_info(
                            entry_path, mod_a_name, mod_b_name,
                            a_deltas, b_deltas)
                        if sem is None:
                            sem = self._texture_list_info(
                                entry_path, mod_a_name, mod_b_name,
                                a_deltas, b_deltas)
                        if sem is not None:
                            explanation, is_conflict = sem
                            if not is_conflict:
                                # Compatible: report it, but with no winner
                                # and no "conflict" level, so the mod's
                                # status stays clean.
                                conflicts.append(Conflict(
                                    mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                                    mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                                    file_path=file_path,
                                    level="paz",
                                    byte_start=None, byte_end=None,
                                    explanation=explanation,
                                ))
                                continue
                            level = "semantic"
                            explanation = (
                                f"{explanation} Winner: {_winner_reason}.")
                        else:
                            level = "byte_range"
                            explanation = (
                                f"{mod_a_name} and {mod_b_name} both modify "
                                f"{entry_path} in {file_path}. "
                                f"Winner: {_winner_reason}.")
                        conflicts.append(Conflict(
                            mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                            mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                            file_path=file_path,
                            level=level,
                            byte_start=None, byte_end=None,
                            explanation=explanation,
                            winner_id=winner_id, winner_name=winner_name,
                        ))
                else:
                    # Different entries in the same PAZ — compatible
                    conflicts.append(Conflict(
                        mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                        mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                        file_path=file_path,
                        level="paz",
                        byte_start=None, byte_end=None,
                        explanation=(
                            f"{mod_a_name} and {mod_b_name} both modify {file_path} "
                            "but different game files inside it. Compatible."
                        ),
                    ))
                continue

            a_ranges = [(d["byte_start"], d["byte_end"]) for d in a_deltas
                        if d["byte_start"] is not None]
            b_ranges = [(d["byte_start"], d["byte_end"]) for d in b_deltas
                        if d["byte_start"] is not None]

            if not a_ranges or not b_ranges:
                # No byte-range info — PAZ-level warning
                conflicts.append(Conflict(
                    mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                    mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                    file_path=file_path,
                    level="paz",
                    byte_start=None, byte_end=None,
                    explanation=(
                        f"{mod_a_name} and {mod_b_name} both modify {file_path}. "
                        "They may be compatible if they change different parts of the file."
                    ),
                ))
                continue

            # Too many ranges for O(n²) — report PAZ-level and skip
            MAX_RANGE_PRODUCT = 100_000  # limit O(n*m) comparisons
            if len(a_ranges) * len(b_ranges) > MAX_RANGE_PRODUCT:
                conflicts.append(Conflict(
                    mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                    mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                    file_path=file_path,
                    level="paz",
                    byte_start=None, byte_end=None,
                    explanation=(
                        f"{mod_a_name} and {mod_b_name} both modify {file_path}. "
                        "Too many byte ranges for detailed comparison — "
                        f"winner: {winner_name} (higher load order)."
                    ),
                    winner_id=winner_id, winner_name=winner_name,
                ))
                continue

            # Check for byte-range overlaps
            has_overlap = False
            for a_start, a_end in a_ranges:
                for b_start, b_end in b_ranges:
                    if a_start < b_end and b_start < a_end:
                        # Overlap detected
                        has_overlap = True
                        overlap_start = max(a_start, b_start)
                        overlap_end = min(a_end, b_end)

                        # Try to get record-level explanation
                        record_info = identify_records_for_file(
                            file_path, overlap_start, overlap_end
                        )
                        if record_info:
                            explanation = (
                                f"{mod_a_name} and {mod_b_name} both modify "
                                f"{record_info} in {file_path}. "
                                f"Winner: {_winner_reason}."
                            )
                        else:
                            explanation = (
                                f"{mod_a_name} and {mod_b_name} both modify "
                                f"bytes {overlap_start}-{overlap_end} in {file_path}. "
                                f"Winner: {_winner_reason}."
                            )

                        conflicts.append(Conflict(
                            mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                            mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                            file_path=file_path,
                            level="byte_range",
                            byte_start=overlap_start, byte_end=overlap_end,
                            explanation=explanation,
                            winner_id=winner_id, winner_name=winner_name,
                        ))

            if not has_overlap:
                # Same file, no byte overlap → PAZ-level warning
                conflicts.append(Conflict(
                    mod_a_id=mod_a_id, mod_a_name=mod_a_name,
                    mod_b_id=mod_b_id, mod_b_name=mod_b_name,
                    file_path=file_path,
                    level="paz",
                    byte_start=None, byte_end=None,
                    explanation=(
                        f"{mod_a_name} and {mod_b_name} both modify {file_path} "
                        "but at different byte ranges. Likely compatible."
                    ),
                ))

        return conflicts

    def _save_conflicts(self, conflicts: list[Conflict]) -> None:
        """Store conflicts in database (replaces existing)."""
        self._db.connection.execute("DELETE FROM conflicts")
        for c in conflicts:
            self._db.connection.execute(
                "INSERT INTO conflicts (mod_a_id, mod_b_id, file_path, level, "
                "byte_start, byte_end, explanation, winner_id) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (c.mod_a_id, c.mod_b_id, c.file_path, c.level,
                 c.byte_start, c.byte_end, c.explanation, c.winner_id),
            )
        self._db.connection.commit()

    def get_mod_status(self, mod_id: int) -> str:
        """Get conflict status for a mod: 'clean', 'warning', 'resolved', or 'outdated'."""
        cursor = self._db.connection.execute(
            "SELECT level, winner_id FROM conflicts "
            "WHERE mod_a_id = ? OR mod_b_id = ?",
            (mod_id, mod_id),
        )
        rows = cursor.fetchall()
        levels = {row[0] for row in rows}
        winners = {row[1] for row in rows if row[1] is not None}

        # 'semantic' means two mods really do fight over the same field on
        # the same record. It was never emitted before (#292: the code that
        # produced it read a metadata key nothing writes), so neither status
        # function handled it -- a real conflict would have reported CLEAN.
        if levels & {"byte_range", "semantic"}:
            # All of these have a winner via load order
            if winners:
                return "resolved"
            return "conflict"
        if "paz" in levels:
            return "clean"  # same file, different records/bytes = compatible
        if "papgt" in levels:
            return "clean"  # PAPGT is auto-handled
        return "clean"

    def get_all_mod_statuses(self) -> dict[int, str]:
        """Batch-compute conflict status for all mods in a single query."""
        cursor = self._db.connection.execute(
            "SELECT mod_a_id, mod_b_id, level, winner_id FROM conflicts")
        mod_levels: dict[int, set[str]] = {}
        mod_has_winner: dict[int, bool] = {}
        for mod_a_id, mod_b_id, level, winner_id in cursor.fetchall():
            for mid in (mod_a_id, mod_b_id):
                mod_levels.setdefault(mid, set()).add(level)
                if winner_id is not None:
                    mod_has_winner[mid] = True

        statuses: dict[int, str] = {}
        for mid, levels in mod_levels.items():
            if levels & {"byte_range", "semantic"}:
                statuses[mid] = "resolved" if mod_has_winner.get(mid) else "conflict"
            else:
                statuses[mid] = "clean"
        return statuses

    def get_conflicts_for_mod(self, mod_id: int) -> list[Conflict]:
        """Get all conflicts involving a specific mod."""
        cursor = self._db.connection.execute(
            "SELECT c.mod_a_id, ma.name, c.mod_b_id, mb.name, "
            "c.file_path, c.level, c.byte_start, c.byte_end, c.explanation, "
            "c.winner_id, mw.name "
            "FROM conflicts c "
            "JOIN mods ma ON c.mod_a_id = ma.id "
            "JOIN mods mb ON c.mod_b_id = mb.id "
            "LEFT JOIN mods mw ON c.winner_id = mw.id "
            "WHERE c.mod_a_id = ? OR c.mod_b_id = ?",
            (mod_id, mod_id),
        )
        return [
            Conflict(
                mod_a_id=row[0], mod_a_name=row[1],
                mod_b_id=row[2], mod_b_name=row[3],
                file_path=row[4], level=row[5],
                byte_start=row[6], byte_end=row[7],
                explanation=row[8],
                winner_id=row[9], winner_name=row[10],
            )
            for row in cursor.fetchall()
        ]
