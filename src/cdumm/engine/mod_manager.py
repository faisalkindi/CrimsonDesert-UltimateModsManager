"""Core mod state management — CRUD for mod registry."""
import logging
import os
import shutil
import stat
import sys
from pathlib import Path

from cdumm.engine.cdmods_paths import get_cdmods_root
from cdumm.storage.database import Database

logger = logging.getLogger(__name__)


def _clear_read_only_and_retry(func, path, exc) -> None:
    """shutil.rmtree error handler: clear the read-only attribute of what
    rmtree couldn't delete, and delete it again once.

    Only a failed delete is retried. rmtree also reports a folder it can't
    list, stat or open (os.scandir, os.lstat, and on macOS and Linux os.open
    and os.close, which take more than a path), and that error, an OSError,
    is raised as it is."""
    if isinstance(exc, tuple):  # onerror (Python < 3.12) gets sys.exc_info()
        exc = exc[1]
    if isinstance(exc, FileNotFoundError):
        return
    if func not in (os.unlink, os.remove, os.rmdir):
        raise exc
    try:
        os.chmod(path, os.lstat(path).st_mode | stat.S_IWRITE)
    except FileNotFoundError:
        return
    func(path)


def _rmtree_clearing_read_only(path: Path) -> None:
    """Delete a folder, read-only files included.

    Windows won't delete a read-only file, and shutil.copy2 keeps that
    attribute when the importer copies a mod's own file into deltas/<id>.
    Raises OSError for anything it still can't delete (a file held open,
    say) or can't walk."""
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_clear_read_only_and_retry)
    else:
        shutil.rmtree(path, onerror=_clear_read_only_and_retry)


def _unlink_clearing_read_only(path: Path) -> None:
    """Delete a file, read-only or not (see _rmtree_clearing_read_only).
    Raises OSError for a file it still can't delete; a missing one is
    fine."""
    try:
        os.unlink(path)
    except FileNotFoundError:
        return
    except PermissionError as e:
        _clear_read_only_and_retry(os.unlink, path, e)


def _finish_cut_off_swaps(sources_dir: Path, valid_ids: set[str]) -> set[str]:
    """Put back each ``sources/<id>`` whose swap was cut off between the
    two renames of import_handler._move_source_copy_in: the new version's
    copy, which the database already names, or the old folder where that
    copy is gone. Returns the names of the folders that couldn't be moved
    and the ids of their mods, for the sweep to leave alone."""
    waiting: set[str] = set()
    for old in list(sources_dir.glob(".*-old")):
        copy_name, _, mod_id = old.name.removesuffix("-old").rpartition("-")
        live = sources_dir / mod_id
        if mod_id not in valid_ids or live.exists():
            continue
        copy = sources_dir / copy_name
        try:
            os.replace(copy if copy.exists() else old, live)
        except OSError as e:
            logger.warning("Could not put back source folder %s (%s); trying "
                           "again at the next launch", live, e)
            waiting |= {old.name, copy_name, mod_id}
            continue
        logger.info("Put back source folder %s after a swap that was cut off",
                    live)
    return waiting


class ModManager:
    """Manages the mod registry: list, enable/disable, remove, metadata."""

    def __init__(self, db: Database, deltas_dir: Path) -> None:
        self._db = db
        self._deltas_dir = deltas_dir

    def list_mods(self, mod_type: str | None = None) -> list[dict]:
        """List all mods ordered by priority (load order), optionally filtered by type."""
        query = (
            "SELECT id, name, mod_type, enabled, priority, import_date, "
            "game_version_hash, source_path, author, version, description, configurable, "
            "force_inplace, notes, group_id, drop_name, conflict_mode, target_language, "
            "nexus_mod_id, nexus_file_id, json_source, variants, "
            "last_apply_skipped_count, last_apply_skip_summary "
            "FROM mods"
        )
        if mod_type:
            cursor = self._db.connection.execute(
                query + " WHERE mod_type = ? ORDER BY priority", (mod_type,))
        else:
            cursor = self._db.connection.execute(query + " ORDER BY priority")
        return [
            {
                "id": row[0], "name": row[1], "mod_type": row[2],
                "enabled": bool(row[3]), "priority": row[4], "import_date": row[5],
                "game_version_hash": row[6], "source_path": row[7],
                "author": row[8], "version": row[9], "description": row[10],
                "configurable": bool(row[11]) if len(row) > 11 else False,
                "force_inplace": bool(row[12]) if len(row) > 12 else False,
                "notes": row[13] if len(row) > 13 else None,
                "group_id": row[14] if len(row) > 14 else None,
                "drop_name": row[15] if len(row) > 15 else None,
                "conflict_mode": row[16] if len(row) > 16 else "normal",
                "target_language": row[17] if len(row) > 17 else None,
                "nexus_mod_id": row[18] if len(row) > 18 else None,
                "nexus_file_id": row[19] if len(row) > 19 else None,
                "json_source": row[20] if len(row) > 20 else None,
                "variants": row[21] if len(row) > 21 else None,
                "last_apply_skipped_count": row[22] if len(row) > 22 else 0,
                "last_apply_skip_summary": row[23] if len(row) > 23 else None,
            }
            for row in cursor.fetchall()
        ]

    def get_disabled_patches(self, mod_id: int) -> list[int]:
        """Get the list of disabled patch indices for a mod."""
        row = self._db.connection.execute(
            "SELECT disabled_patches FROM mods WHERE id = ?", (mod_id,)
        ).fetchone()
        if row and row[0]:
            import json
            try:
                return json.loads(row[0])
            except (json.JSONDecodeError, TypeError):
                pass
        return []

    def set_disabled_patches(self, mod_id: int, indices: list[int]) -> None:
        """Set the list of disabled patch indices for a mod."""
        import json
        value = json.dumps(sorted(set(indices))) if indices else None
        self._db.connection.execute(
            "UPDATE mods SET disabled_patches = ? WHERE id = ?",
            (value, mod_id),
        )
        self._db.connection.commit()
        logger.info("Mod %d disabled patches: %s", mod_id, indices)

    def get_custom_values(self, mod_id: int) -> dict:
        """Get custom editable values for a mod, or empty dict."""
        import json
        row = self._db.connection.execute(
            "SELECT custom_values FROM mod_config WHERE mod_id = ?", (mod_id,)
        ).fetchone()
        if row and row[0]:
            try:
                return json.loads(row[0])
            except (json.JSONDecodeError, TypeError):
                pass
        return {}

    def set_custom_values(self, mod_id: int, values: dict) -> None:
        """Save custom editable values for a mod."""
        import json
        val_json = json.dumps(values) if values else None
        self._db.connection.execute(
            "INSERT INTO mod_config (mod_id, custom_values) VALUES (?, ?) "
            "ON CONFLICT(mod_id) DO UPDATE SET custom_values = excluded.custom_values",
            (mod_id, val_json),
        )
        self._db.connection.commit()
        logger.info("Mod %d custom values: %s", mod_id, values)

    def get_json_source(self, mod_id: int) -> str | None:
        """Get the json_source path for a mount-time JSON mod, or None."""
        row = self._db.connection.execute(
            "SELECT json_source FROM mods WHERE id = ?", (mod_id,)
        ).fetchone()
        return row[0] if row and row[0] else None

    def set_notes(self, mod_id: int, notes: str) -> None:
        """Set user notes for a mod."""
        self._db.connection.execute(
            "UPDATE mods SET notes = ? WHERE id = ?",
            (notes or None, mod_id),
        )
        self._db.connection.commit()

    def set_enabled(self, mod_id: int, enabled: bool) -> None:
        """Enable or disable a mod."""
        self._db.connection.execute(
            "UPDATE mods SET enabled = ? WHERE id = ?",
            (1 if enabled else 0, mod_id),
        )
        # The user's choice now, not CDUMM's (mod_companions).
        self._db.connection.execute(
            "UPDATE mod_companions SET switched_off = 0 WHERE mod_id = ?",
            (mod_id,))
        self._db.connection.commit()
        logger.info("Mod %d %s", mod_id, "enabled" if enabled else "disabled")

    def remove_mod(self, mod_id: int) -> None:
        """Remove a mod, its rows and its deltas and sources folders.

        Game files are not touched here. While the mod is still applied
        (the last Apply left it enabled), its game-file footprint goes to
        pending_reverts in the same transaction as the DELETE, and the
        next Apply or Revert undoes it like a disabled mod's rows. The
        folders go only after that commit, so a crash in between leaves
        orphan folders for the startup sweep, never rows without a record.
        A folder that can't be deleted then is logged and left to that
        sweep too: the mod is already gone, so this doesn't raise.
        """
        cursor = self._db.connection.execute("SELECT name, enabled FROM mods WHERE id = ?", (mod_id,))
        row = cursor.fetchone()
        mod_name = row[0] if row else f"Mod {mod_id}"
        was_enabled = bool(row[1]) if row else False

        if was_enabled:
            # Disable first — next Apply will revert its files
            self._db.connection.execute(
                "UPDATE mods SET enabled = 0 WHERE id = ?", (mod_id,))
            self._db.connection.commit()
            logger.info("Disabled for removal: %s (id=%d) — Apply needed to revert files",
                        mod_name, mod_id)

        from cdumm.engine.mod_companions import hand_on
        from cdumm.engine.pending_reverts import record_pending_reverts
        conn = self._db.connection
        try:
            recorded = record_pending_reverts(conn, mod_id)
            hand_on(conn, mod_id)
            # Delete from DB (cascade removes mod_deltas and conflicts)
            conn.execute("DELETE FROM mods WHERE id = ?", (mod_id,))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        if recorded:
            logger.info("Recorded %d game path(s) of applied mod %s for the next "
                        "Apply or Revert to undo", recorded, mod_name)

        # Delete the delta files, and the archived sources folder too:
        # that one was previously left behind, which caused stale files to
        # accumulate over repeat edit/re-import cycles and collide with
        # re-imports at the same name.
        for folder in (self._deltas_dir / str(mod_id),
                       self._deltas_dir.parent / "sources" / str(mod_id)):
            if folder.exists():
                try:
                    _rmtree_clearing_read_only(folder)
                except OSError as e:
                    logger.warning("Could not fully delete %s (%s); the startup "
                                   "sweep tries again", folder, e)
        logger.info("Removed mod: %s (id=%d)", mod_name, mod_id)

    def get_mod_details(self, mod_id: int) -> dict | None:
        """Get full mod details including delta information."""
        cursor = self._db.connection.execute(
            "SELECT id, name, mod_type, enabled, priority, import_date, game_version_hash, source_path "
            "FROM mods WHERE id = ?",
            (mod_id,),
        )
        row = cursor.fetchone()
        if not row:
            return None

        mod = {
            "id": row[0], "name": row[1], "mod_type": row[2],
            "enabled": bool(row[3]), "priority": row[4], "import_date": row[5],
            "game_version_hash": row[6], "source_path": row[7],
            "changed_files": [],
        }

        # Get delta details
        delta_cursor = self._db.connection.execute(
            "SELECT file_path, byte_start, byte_end FROM mod_deltas WHERE mod_id = ? "
            "ORDER BY file_path, byte_start",
            (mod_id,),
        )
        for file_path, byte_start, byte_end in delta_cursor.fetchall():
            mod["changed_files"].append({
                "file_path": file_path,
                "byte_start": byte_start,
                "byte_end": byte_end,
            })

        return mod

    def list_mod_game_files(self, mod_id: int) -> list[str]:
        """Return the distinct game-file paths this mod modifies, sorted.

        Reads from three sources in order so the result covers every
        mod type CDUMM supports today:

          1. ``mod_deltas`` for byte-range / ENTR-style deltas (PAZ mods
             imported as binary diffs against vanilla).
          2. ``json_source`` parsed as a Format 1 / 2 patch-list mod —
             each ``patches[i].game_file`` lands in the result.
          3. ``json_source`` parsed as a Format 3 mod via
             ``parse_format3_mod_targets`` — each ``target`` (single
             or multi-target) lands in the result.

        Empty result means the import produced nothing CDUMM tracks
        (probably an ASI / loose-file mod handled outside this pipeline).
        """
        files: set[str] = set()
        cur = self._db.connection.execute(
            "SELECT DISTINCT file_path FROM mod_deltas WHERE mod_id = ? "
            "ORDER BY file_path",
            (mod_id,),
        )
        for (file_path,) in cur.fetchall():
            if file_path:
                files.add(file_path)
        json_source = self.get_json_source(mod_id)
        if json_source:
            import json as _json
            try:
                jp = Path(json_source)
                if jp.exists():
                    data = _json.loads(jp.read_text(encoding="utf-8-sig"))
                    for patch in data.get("patches", []):
                        gf = patch.get("game_file")
                        if gf:
                            files.add(gf)
                    if data.get("format") == 3:
                        from cdumm.engine.format3_handler import (
                            parse_format3_mod_targets)
                        try:
                            for tgt, _ in parse_format3_mod_targets(jp):
                                if tgt:
                                    files.add(tgt)
                        except (ValueError, OSError):
                            pass
            except (ValueError, OSError) as _e:
                logger.debug(
                    "list_mod_game_files: parsing json_source for mod "
                    "%d failed (%s)", mod_id, _e)
        return sorted(files)

    def clear_deltas(self, mod_id: int) -> None:
        """Remove all deltas for a mod (keeps the mod entry intact)."""
        delta_dir = self._deltas_dir / str(mod_id)
        if delta_dir.exists():
            shutil.rmtree(delta_dir)
        self._db.connection.execute("DELETE FROM mod_deltas WHERE mod_id = ?", (mod_id,))
        self._db.connection.execute("DELETE FROM conflicts WHERE mod_a_id = ? OR mod_b_id = ?",
                                    (mod_id, mod_id))
        self._db.connection.commit()
        logger.info("Cleared deltas for mod %d", mod_id)

    def validate_mods_post_update(self, game_dir: Path) -> dict[int, str]:
        """Validate all mods against current game files after a game update.

        Checks each mod's delta metadata against current PAMT entries to
        detect if the game update broke any mods. Does NOT modify mod state —
        just returns a dict of {mod_id: reason} for broken mods.

        Checks:
        1. ENTR deltas: does the target entry still exist in PAMT? Is orig_size the same?
        2. Byte-range deltas: is the vanilla file size still the same?
        3. New files: always valid (standalone PAZ mods aren't affected by updates)
        """
        from cdumm.archive.paz_parse import parse_pamt

        broken: dict[int, str] = {}

        # Cache PAMT entries per directory to avoid re-parsing
        pamt_cache: dict[str, dict[str, tuple[int, int]]] = {}  # {dir: {entry_path: (comp_size, orig_size)}}

        def get_pamt_entries(pamt_dir: str) -> dict[str, tuple[int, int]]:
            if pamt_dir in pamt_cache:
                return pamt_cache[pamt_dir]
            pamt_path = game_dir / pamt_dir / "0.pamt"
            if not pamt_path.exists():
                pamt_cache[pamt_dir] = {}
                return {}
            try:
                entries = parse_pamt(str(pamt_path), paz_dir=str(game_dir / pamt_dir))
                result = {e.path: (e.comp_size, e.orig_size) for e in entries}
                pamt_cache[pamt_dir] = result
                return result
            except Exception as e:
                logger.warning("Failed to parse PAMT %s: %s", pamt_dir, e)
                pamt_cache[pamt_dir] = {}
                return {}

        # Get all mods with deltas
        mods = self._db.connection.execute(
            "SELECT id, name FROM mods WHERE id IN "
            "(SELECT DISTINCT mod_id FROM mod_deltas)").fetchall()

        for mod_id, mod_name in mods:
            reasons = []

            # Check ENTR deltas
            entr_deltas = self._db.connection.execute(
                "SELECT delta_path, entry_path, file_path FROM mod_deltas "
                "WHERE mod_id = ? AND entry_path IS NOT NULL",
                (mod_id,)).fetchall()

            for delta_path, entry_path, file_path in entr_deltas:
                pamt_dir = file_path.split("/")[0]
                pamt_entries = get_pamt_entries(pamt_dir)

                if not pamt_entries:
                    reasons.append(f"PAZ directory {pamt_dir} no longer has a valid PAMT")
                    break

                if entry_path not in pamt_entries:
                    reasons.append(f"{entry_path} no longer exists in {pamt_dir}")
                    continue

                # Compare orig_size from ENTR metadata against current PAMT
                try:
                    from cdumm.engine.delta_engine import load_entry_delta
                    _, meta = load_entry_delta(Path(delta_path))
                    old_orig = meta.get("vanilla_orig_size", 0)
                    new_comp, new_orig = pamt_entries[entry_path]
                    if old_orig and new_orig != old_orig:
                        reasons.append(
                            f"{entry_path} size changed ({old_orig} -> {new_orig})")
                except Exception:
                    pass

            # Check byte-range deltas via mod_vanilla_sizes
            size_rows = self._db.connection.execute(
                "SELECT file_path, vanilla_size FROM mod_vanilla_sizes "
                "WHERE mod_id = ?", (mod_id,)).fetchall()

            for file_path, stored_size in size_rows:
                game_file = game_dir / file_path.replace("/", os.sep)
                if game_file.exists():
                    current_size = game_file.stat().st_size
                    if current_size != stored_size:
                        reasons.append(
                            f"{file_path} size changed ({stored_size} -> {current_size})")

            if reasons:
                broken[mod_id] = "; ".join(reasons[:3])
                logger.info("Mod '%s' (id=%d) broken by game update: %s",
                            mod_name, mod_id, broken[mod_id])

        return broken

    def get_mod_game_status(self, mod_id: int, game_dir: Path) -> str:
        """Check if a mod is actually active in the game files.

        Returns:
            'active'      — mod's files differ from vanilla (mod is working)
            'not applied' — mod is enabled but game files are still vanilla
            'no data'     — mod has 0 deltas (broken import, needs re-import)
            'outdated'    — mod was imported for a different game version
            'disabled'    — mod is not enabled
        """
        # Check if enabled
        row = self._db.connection.execute(
            "SELECT enabled, game_version_hash FROM mods WHERE id = ?", (mod_id,)).fetchone()
        if not row or not row[0]:
            # Check if also outdated
            is_outdated = False
            if row and row[1]:
                if not hasattr(self, '_cached_game_version'):
                    try:
                        from cdumm.engine.version_detector import detect_game_version
                        self._cached_game_version = detect_game_version(game_dir)
                    except Exception:
                        self._cached_game_version = None
                if self._cached_game_version and row[1] != self._cached_game_version:
                    is_outdated = True
            if not is_outdated and row:
                bad_copy = self._db.connection.execute(
                    "SELECT COUNT(*) FROM mod_deltas "
                    "WHERE mod_id = ? AND is_new = 1 AND file_path LIKE '%.paz' AND byte_end > 100000000",
                    (mod_id,)).fetchone()[0]
                if bad_copy > 0:
                    is_outdated = True
            return "disabled (outdated)" if is_outdated else "disabled"

        # Check if mod is outdated (version mismatch or old format)
        is_outdated = False
        if row[1]:
            if not hasattr(self, '_cached_game_version'):
                try:
                    from cdumm.engine.version_detector import detect_game_version
                    self._cached_game_version = detect_game_version(game_dir)
                except Exception:
                    self._cached_game_version = None
            if self._cached_game_version and row[1] != self._cached_game_version:
                is_outdated = True

        if not is_outdated:
            bad_copy = self._db.connection.execute(
                "SELECT COUNT(*) FROM mod_deltas "
                "WHERE mod_id = ? AND is_new = 1 AND file_path LIKE '%.paz' AND byte_end > 100000000",
                (mod_id,)).fetchone()[0]
            if bad_copy > 0:
                is_outdated = True

        # Helper to append "(outdated)" suffix when applicable
        def _status(base: str) -> str:
            return f"{base} (outdated)" if is_outdated else base

        # If outdated with no further checks needed, return early
        if is_outdated:
            delta_count = self._db.connection.execute(
                "SELECT COUNT(*) FROM mod_deltas WHERE mod_id = ?", (mod_id,)).fetchone()[0]
            if delta_count == 0:
                return "outdated"

        # Check if mod has any deltas (or is a mount-time JSON mod)
        delta_count = self._db.connection.execute(
            "SELECT COUNT(*) FROM mod_deltas WHERE mod_id = ?", (mod_id,)).fetchone()[0]
        if delta_count == 0:
            # Mount-time JSON mods have no deltas — they patch at Apply time.
            # Check json_source to distinguish from broken imports.
            json_src = self.get_json_source(mod_id)
            if json_src:
                if not Path(json_src).exists():
                    return "no data"  # source file missing
                # Mount-time mod with valid JSON — check overlay like ENTR mods
                try:
                    if game_dir and game_dir.exists():
                        for d in game_dir.iterdir():
                            if (d.is_dir() and d.name.isdigit() and len(d.name) == 4
                                    and int(d.name) >= 37
                                    and (d / "0.paz").exists() and (d / "0.pamt").exists()):
                                return "active"
                except OSError:
                    pass
                return "not applied"
            return "no data"

        # Get the mod's target files (excluding meta/0.papgt which is always rebuilt)
        files = self._db.connection.execute(
            "SELECT DISTINCT file_path FROM mod_deltas WHERE mod_id = ? AND file_path != 'meta/0.papgt'",
            (mod_id,)).fetchall()
        if not files:
            return "no data"

        # Check if any target file differs from vanilla snapshot
        from cdumm.engine.snapshot_manager import hash_file

        # Check if mod has ENTR deltas — these go to overlay PAZ, not in-place.
        # If an overlay directory exists, the mod is active via overlay.
        has_entr = self._db.connection.execute(
            "SELECT COUNT(*) FROM mod_deltas WHERE mod_id = ? AND entry_path IS NOT NULL",
            (mod_id,)).fetchone()[0]
        if has_entr > 0:
            try:
                for d in game_dir.iterdir():
                    if (d.is_dir() and d.name.isdigit() and len(d.name) == 4
                            and int(d.name) >= 37
                            and (d / "0.paz").exists() and (d / "0.pamt").exists()):
                        return _status("active")
            except OSError:
                pass

        for (file_path,) in files:
            is_new = self._db.connection.execute(
                "SELECT is_new FROM mod_deltas WHERE mod_id = ? AND file_path = ? LIMIT 1",
                (mod_id, file_path)).fetchone()
            game_file = game_dir / file_path.replace("/", os.sep)

            if is_new and is_new[0]:
                if game_file.exists():
                    return _status("active")
                continue

            if not game_file.exists():
                continue

            snap = self._db.connection.execute(
                "SELECT file_hash FROM snapshots WHERE file_path = ?", (file_path,)).fetchone()
            if snap is None:
                from cdumm.storage.config import Config as _Config
                vanilla_dir = (
                    get_cdmods_root(_Config(self._db), game_dir) / "vanilla"
                )
                full_backup = vanilla_dir / file_path.replace("/", os.sep)
                range_backup = vanilla_dir / (file_path.replace("/", "_") + ".vranges")
                if full_backup.exists() or range_backup.exists():
                    return _status("active")
                continue
            from cdumm.engine.snapshot_manager import hash_matches
            if not hash_matches(game_file, snap[0]):
                return _status("active")

        return _status("not applied")

    def _reroot_moved_paths(self) -> int:
        """Point stored paths that name an old CDMods root at the one
        this session runs from.

        Delta, JSON and source paths are stored absolute. Moving the
        game folder with its default CDMods inside leaves them all
        naming the old drive, and the sweep below would delete every
        row as missing (#477). A missing path is re-rooted only when
        it sits in a ``deltas``, ``mods`` or ``sources`` folder of a
        folder named like the current CDMods root, and the re-rooted
        file exists.
        """
        root = self._deltas_dir.parent
        root_name = root.name.lower()
        anchors = {"deltas", "mods", "sources"}

        def _moved(stored: str) -> str | None:
            if not stored or os.path.exists(stored):
                return None
            parts = Path(stored).parts
            for i in range(len(parts) - 2, 0, -1):
                if (parts[i].lower() in anchors
                        and parts[i - 1].lower() == root_name):
                    candidate = root.joinpath(*parts[i:])
                    if candidate.exists():
                        return str(candidate)
            return None

        conn = self._db.connection
        changed = 0
        for table, column in (("mod_deltas", "delta_path"),
                              ("mods", "json_source"),
                              ("mods", "source_path")):
            rows = conn.execute(
                f"SELECT id, {column} FROM {table} "
                f"WHERE {column} IS NOT NULL AND {column} != ''").fetchall()
            for row_id, stored in rows:
                new = _moved(stored)
                if new is not None:
                    conn.execute(
                        f"UPDATE {table} SET {column} = ? WHERE id = ?",
                        (new, row_id))
                    changed += 1
        if changed:
            conn.commit()
            logger.info(
                "Re-rooted %d stored path(s) onto %s after a move",
                changed, root)
        return changed

    def cleanup_orphaned_deltas(self) -> None:
        """Remove delta folders on disk that have no matching mod in the DB.
        Also clean up DB entries pointing to missing delta files."""

        if self._deltas_dir.exists():
            cursor = self._db.connection.execute("SELECT id FROM mods")
            valid_ids = {str(row[0]) for row in cursor.fetchall()}
            for entry in self._deltas_dir.iterdir():
                if entry.is_dir() and entry.name not in valid_ids:
                    # The window runs this sweep while it starts, so a
                    # folder it can't delete must not raise.
                    try:
                        _rmtree_clearing_read_only(entry)
                    except OSError as e:
                        logger.warning("Could not delete orphaned delta folder %s "
                                       "(%s); trying again at the next launch",
                                       entry, e)
                        continue
                    logger.info("Cleaned up orphaned delta folder: %s", entry.name)

        self._reroot_moved_paths()

        # A re-import stages the new version in deltas/<id>/v-*/ and its
        # database commit makes it live (import_handler._StagedReplace).
        # A crash before that commit leaves a folder no row points into.
        if self._deltas_dir.exists():
            live = {(p.parent.parent.name, p.parent.name)
                    for p in (Path(dp) for (dp,) in self._db.connection.execute(
                        "SELECT DISTINCT delta_path FROM mod_deltas "
                        "WHERE delta_path != ''"))}
            for staged in self._deltas_dir.glob("*/v-*"):
                if (staged.is_dir()
                        and (staged.parent.name, staged.name) not in live):
                    try:
                        _rmtree_clearing_read_only(staged)
                    except OSError as e:
                        logger.warning("Could not delete unfinished re-import "
                                       "folder %s (%s); trying again at the "
                                       "next launch", staged, e)
                        continue
                    logger.info("Cleaned up unfinished re-import folder: %s",
                                staged)

        # Clean up DB entries pointing to missing delta files (zombie entries
        # from old game update resets that deleted files but kept DB rows)
        rows = self._db.connection.execute(
            "SELECT md.id, md.delta_path, m.name FROM mod_deltas md "
            "JOIN mods m ON m.id = md.mod_id").fetchall()
        missing_ids = []
        for md_id, dp, name in rows:
            # delta_path == '' marks a mount-time JSON / Format 3 stub
            # row (no delta file on disk by design — the apply phase
            # derives bytes from vanilla). os.path.exists('') is
            # False, so without this guard every such row looked
            # "missing" and got deleted on every launch (#476).
            if dp and not os.path.exists(dp):
                missing_ids.append(md_id)
        if missing_ids:
            # Batch deletes to avoid SQLite's variable limit (~999)
            for i in range(0, len(missing_ids), 500):
                batch = missing_ids[i:i + 500]
                placeholders = ",".join("?" * len(batch))
                self._db.connection.execute(
                    f"DELETE FROM mod_deltas WHERE id IN ({placeholders})",
                    batch)
            self._db.connection.commit()
            logger.info("Cleaned up %d orphaned delta DB entries", len(missing_ids))

        # Clean up orphaned source folders
        sources_dir = self._deltas_dir.parent / "sources"
        waiting: set[str] = set()
        if sources_dir.exists():
            valid_ids = {str(row[0]) for row in
                         self._db.connection.execute("SELECT id FROM mods").fetchall()}
            waiting = _finish_cut_off_swaps(sources_dir, valid_ids)
            for entry in sources_dir.iterdir():
                if (entry.is_dir() and entry.name not in valid_ids
                        and entry.name not in waiting):
                    try:
                        _rmtree_clearing_read_only(entry)
                    except OSError as e:
                        logger.warning("Could not delete orphaned source folder %s "
                                       "(%s); trying again at the next launch",
                                       entry, e)
                        continue
                    logger.info("Cleaned up orphaned source folder: %s", entry.name)

        # Remove zombie mods (0 deltas, disabled, no json_source, no archived
        # source folder — from genuinely failed imports that left nothing
        # behind to recover).
        #
        # xenoi60 GitHub #132: the previous predicate ('disabled + 0 deltas
        # + no json_source') also nuked legitimately-imported CB / loose-file
        # mods that happen to land with 0 deltas (e.g. CB handler detects 1
        # file but the byte-level diff is empty because the mod's payload
        # matches vanilla on the targeted offset, or the user has not run
        # Apply yet on a PAZ-replacement mod that only generates deltas at
        # apply time). Those mods DO have an archived source folder under
        # ``sources/<mod_id>/`` and the user can still apply / reimport
        # them. Adding the 'no source folder on disk' condition keeps the
        # cleanup focused on truly orphaned rows.
        zombies = self._db.connection.execute(
            "SELECT m.id, m.name FROM mods m "
            "WHERE m.enabled = 0 "
            "AND (m.json_source IS NULL OR m.json_source = '') "
            "AND NOT EXISTS "
            "(SELECT 1 FROM mod_deltas md WHERE md.mod_id = m.id)"
        ).fetchall()
        sources_root = self._deltas_dir.parent / "sources"
        kept_with_source: list[str] = []
        true_zombies: list[tuple[int, str]] = []
        for mod_id, name in zombies:
            src_dir = sources_root / str(mod_id)
            if (str(mod_id) in waiting
                    or src_dir.exists() and any(src_dir.iterdir())):
                kept_with_source.append(f"{name} (id={mod_id})")
                continue
            true_zombies.append((mod_id, name))
        for mod_id, name in true_zombies:
            self._db.connection.execute("DELETE FROM mods WHERE id = ?", (mod_id,))
            logger.info("Removed zombie mod (0 deltas, disabled, no source): %s (id=%d)", name, mod_id)
        if true_zombies:
            self._db.connection.commit()
            logger.info("Cleaned up %d zombie mod(s)", len(true_zombies))
        if kept_with_source:
            logger.info(
                "Preserved %d mod(s) with 0 deltas because their source "
                "folder still exists: %s",
                len(kept_with_source),
                ", ".join(kept_with_source[:5]) + (
                    f", +{len(kept_with_source) - 5} more"
                    if len(kept_with_source) > 5 else ""))

        # Duplicate mods are NOT removed here. This used to run an
        # automatic, unprompted removal on every launch, matched on
        # name + version + a position-based delta fingerprint (which
        # file/offset a mod targets). Two multiplier variants of the
        # same mod ("Loot 2x" and "Loot 10x") routinely target the
        # identical byte range of the identical file, so they fingerprint
        # as identical too, and one was silently deleted on every
        # restart (#476). Duplicate detection now lives entirely in
        # ``mod_dedup`` (content-based fingerprint) and surfaces as a
        # one-click "Clean up" banner (``_check_duplicate_mods`` in
        # fluent_window.py) instead of an unprompted launch-time delete.

    def rename_mod(self, mod_id: int, new_name: str) -> None:
        """Rename a mod."""
        self._db.connection.execute(
            "UPDATE mods SET name = ? WHERE id = ?", (new_name, mod_id))
        self._db.connection.commit()
        logger.info("Renamed mod %d to '%s'", mod_id, new_name)

    def get_file_counts(self) -> dict[int, int]:
        """Get delta file counts for all mods in a single query."""
        cursor = self._db.connection.execute(
            "SELECT mod_id, COUNT(*) FROM mod_deltas GROUP BY mod_id")
        return dict(cursor.fetchall())

    def get_mod_count(self) -> int:
        cursor = self._db.connection.execute("SELECT COUNT(*) FROM mods")
        return cursor.fetchone()[0]

    def get_next_priority(self) -> int:
        """Get the next available priority value (for new mods)."""
        cursor = self._db.connection.execute("SELECT COALESCE(MAX(priority), 0) + 1 FROM mods")
        return cursor.fetchone()[0]

    def move_up(self, mod_id: int) -> None:
        """Move a mod one row higher in the list (toward #1).

        CDUMM convention: **lower priority number wins**. The mod
        visually at the top of the mod list (#1) is the winner when
        two mods touch the same file. ``apply_engine._get_file_deltas``
        orders ``priority DESC`` so the mod with the lowest priority
        number applies LAST and therefore overwrites the others.
        """
        mods = self.list_mods()
        idx = next((i for i, m in enumerate(mods) if m["id"] == mod_id), None)
        if idx is None or idx == 0:
            return
        self._swap_priority(mods[idx]["id"], mods[idx - 1]["id"])
        logger.info("Moved mod %d up in load order (toward winner)", mod_id)

    def move_down(self, mod_id: int) -> None:
        """Move a mod one row lower in the list (away from #1).

        CDUMM convention: the mod near the BOTTOM of the mod list
        loses conflicts against mods above it. See :meth:`move_up`.
        """
        mods = self.list_mods()
        idx = next((i for i, m in enumerate(mods) if m["id"] == mod_id), None)
        if idx is None or idx >= len(mods) - 1:
            return
        self._swap_priority(mods[idx]["id"], mods[idx + 1]["id"])
        logger.info("Moved mod %d down in load order (toward loser)", mod_id)

    def _swap_priority(self, mod_a_id: int, mod_b_id: int) -> None:
        """Swap priority values between two mods."""
        cursor = self._db.connection.execute(
            "SELECT id, priority FROM mods WHERE id IN (?, ?)", (mod_a_id, mod_b_id))
        rows = {r[0]: r[1] for r in cursor.fetchall()}
        if len(rows) != 2:
            return
        self._db.connection.execute(
            "UPDATE mods SET priority = ? WHERE id = ?", (rows[mod_b_id], mod_a_id))
        self._db.connection.execute(
            "UPDATE mods SET priority = ? WHERE id = ?", (rows[mod_a_id], mod_b_id))
        self._db.connection.commit()

    def reorder_mods(self, ordered_ids: list[int]) -> None:
        """Reassign priorities based on a new ordering."""
        for priority, mod_id in enumerate(ordered_ids):
            self._db.connection.execute(
                "UPDATE mods SET priority = ? WHERE id = ?", (priority, mod_id))
        self._db.connection.commit()
        logger.info("Reordered %d mods", len(ordered_ids))

    def set_winner(self, mod_id: int) -> None:
        """Set a mod as #1 priority (wins all conflicts)."""
        cursor = self._db.connection.execute("SELECT COALESCE(MIN(priority), 1) - 1 FROM mods")
        min_priority = cursor.fetchone()[0]
        self._db.connection.execute(
            "UPDATE mods SET priority = ? WHERE id = ?", (min_priority, mod_id))
        self._db.connection.commit()
        logger.info("Set mod %d as winner (priority=%d)", mod_id, min_priority)

    # ── Crash Registry ────────────────────────────────────────────

    def flag_crash(self, mod_id: int, crashes_alone: bool = True,
                   context_mods: list[str] | None = None,
                   rounds: int | None = None) -> None:
        """Flag a mod as crash-causing. Keyed on mod_id + delta_hash."""
        mod = next((m for m in self.list_mods() if m["id"] == mod_id), None)
        if not mod:
            return
        delta_hash = self._compute_delta_hash(mod_id)
        game_ver = mod.get("game_version_hash", "")
        context = ",".join(context_mods) if context_mods else None
        self._db.connection.execute(
            "INSERT OR REPLACE INTO crash_registry "
            "(mod_id, mod_name, delta_hash, flagged_by, crashes_alone, "
            " context_mods, game_version, rounds_to_find) "
            "VALUES (?, ?, ?, 'auto_bisect', ?, ?, ?, ?)",
            (mod_id, mod["name"], delta_hash, 1 if crashes_alone else 0,
             context, game_ver, rounds))
        self._db.connection.commit()
        logger.info("Flagged crash: %s (id=%d, hash=%s)", mod["name"], mod_id, delta_hash)

    def clear_crash_flag(self, mod_id: int) -> None:
        """Clear crash flag for a mod (e.g. after update/reimport)."""
        self._db.connection.execute(
            "DELETE FROM crash_registry WHERE mod_id = ?", (mod_id,))
        self._db.connection.commit()

    def get_crash_flags(self) -> dict[int, dict]:
        """Get all flagged mods. Returns {mod_id: {name, flagged_at, ...}}."""
        try:
            rows = self._db.connection.execute(
                "SELECT mod_id, mod_name, delta_hash, flagged_at, flagged_by, "
                "crashes_alone, context_mods, game_version, rounds_to_find "
                "FROM crash_registry"
            ).fetchall()
        except Exception:
            return {}
        result = {}
        for r in rows:
            # Check if delta hash still matches (mod was reimported = hash changed)
            current_hash = self._compute_delta_hash(r[0])
            if current_hash != r[2]:
                # Mod changed since flagging — auto-clear
                self._db.connection.execute(
                    "DELETE FROM crash_registry WHERE mod_id = ? AND delta_hash = ?",
                    (r[0], r[2]))
                self._db.connection.commit()
                continue
            result[r[0]] = {
                "name": r[1], "delta_hash": r[2], "flagged_at": r[3],
                "flagged_by": r[4], "crashes_alone": bool(r[5]),
                "context_mods": r[6].split(",") if r[6] else [],
                "game_version": r[7], "rounds_to_find": r[8],
            }
        return result

    def is_flagged_crash(self, mod_id: int) -> bool:
        """Check if a mod is currently flagged as crash-causing."""
        flags = self.get_crash_flags()
        return mod_id in flags

    def get_crash_report(self) -> str:
        """Generate a copyable crash report of all flagged mods."""
        flags = self.get_crash_flags()
        if not flags:
            return "No problem mods detected."
        lines = [
            "═══ CDUMM Crash Report ═══",
            f"Generated: {__import__('datetime').datetime.now().strftime('%Y-%m-%d %H:%M')}",
            f"Problem mods: {len(flags)}",
            "",
        ]
        for mod_id, info in flags.items():
            lines.append(f"  ✗ {info['name']}")
            lines.append(f"    Flagged: {info['flagged_at']} by {info['flagged_by']}")
            if info['crashes_alone']:
                lines.append(f"    Crashes by itself")
            if info['context_mods']:
                lines.append(f"    Context: tested with {', '.join(info['context_mods'])}")
            if info['game_version']:
                lines.append(f"    Game version: {info['game_version']}")
            if info['rounds_to_find']:
                lines.append(f"    Found in {info['rounds_to_find']} bisection rounds")
            lines.append("")
        lines.append("Mods not listed here passed automated testing.")
        return "\n".join(lines)

    def _compute_delta_hash(self, mod_id: int) -> str:
        """Compute a fingerprint of a mod's deltas for change detection.

        For mount-time JSON mods (delta_path=""), uses the json_source
        file's mtime instead.
        """
        # Check if this is a mount-time JSON mod
        row = self._db.connection.execute(
            "SELECT json_source, disabled_patches FROM mods WHERE id = ?", (mod_id,)
        ).fetchone()
        if row and row[0]:
            import hashlib, os
            h = hashlib.md5()
            try:
                h.update(str(os.path.getmtime(row[0])).encode())
            except OSError:
                h.update(row[0].encode())
            # Include disabled_patches in hash so toggling invalidates crash flags
            if row[1]:
                h.update(row[1].encode())
            return h.hexdigest()[:16]

        rows = self._db.connection.execute(
            "SELECT delta_path FROM mod_deltas WHERE mod_id = ? ORDER BY delta_path",
            (mod_id,)).fetchall()
        if not rows:
            return ""
        import hashlib, os
        h = hashlib.md5()
        for (dp,) in rows:
            if not dp:
                continue
            try:
                h.update(str(os.path.getmtime(dp)).encode())
            except OSError:
                h.update(dp.encode())
        return h.hexdigest()[:16]
