"""Headless worker subprocess for CDUMM.

Runs import/apply/revert/snapshot in a SEPARATE PROCESS so Python's GIL
cannot starve the GUI thread.  Communicates via JSON lines on stdout.

Protocol (each line is valid JSON):
    {"type": "progress", "pct": 50, "msg": "Processing..."}
    {"type": "done", ...}          — operation-specific result fields
    {"type": "error", "msg": "..."}
    {"type": "warning", "msg": "..."}   — non-fatal warnings (revert)
    {"type": "activity", "cat": "...", "msg": "...", "detail": "..."}
"""

import json
import logging
import sys
from pathlib import Path

from cdumm.engine.cdmods_paths import get_cdmods_root


def _emit(obj: dict) -> None:
    """Write a JSON line to stdout for the parent process to read.

    Swallows OSError on write/flush so the function is safe to call
    from the outer error handler in :func:`worker_main`. Without this
    guard, a stdout pipe that's gone EINVAL or EPIPE during apply
    causes _emit to raise inside _run_apply, the outer except catches
    it and calls _emit again to report the error upward, and that
    second _emit raises the SAME error which propagates unhandled
    and crashes the worker without a clean exit. Nexus bug
    'CDUMM crashing, NOT THE GAME' (zellmann21b, 2026-05-03).

    When stdout is broken, fall back to stderr so a parent that's
    still alive can still see the message via subprocess.PIPE on
    its error stream.
    """
    try:
        line = json.dumps(obj)
    except (TypeError, ValueError):
        # Non-serializable value (Path, set, custom object). Fall
        # back to repr so we still emit SOMETHING the parent can
        # log, instead of letting the worker crash with TypeError.
        try:
            line = json.dumps({"type": "error",
                               "msg": f"unserializable: {obj!r}"})
        except Exception:
            line = '{"type":"error","msg":"unserializable payload"}'
    try:
        sys.stdout.write(line + "\n")
        sys.stdout.flush()
    except OSError:
        try:
            sys.stderr.write(
                f"worker._emit fallback (stdout broken): {line}\n")
            sys.stderr.flush()
        except OSError:
            # Both pipes broken. Nothing more we can do without
            # crashing the worker. Drop the message silently — the
            # parent will see the worker exit and treat it as a hard
            # failure.
            pass


# ── Import ────────────────────────────────────────────────────────────

def _run_import(mod_path: str, game_dir: str, db_path: str,
                deltas_dir: str, existing_mod_id: str | None = None,
                allow_scripts: bool = False) -> None:
    from cdumm.storage.database import Database
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.engine.import_handler import (
        detect_format, import_from_zip, import_from_7z, import_from_folder,
        import_from_json_patch, import_from_bsdiff, import_from_script,
        import_from_rar, import_from_natt_format_3, import_from_cdmod,
        set_import_progress_cb, set_allow_scripts,
    )
    from cdumm.engine.mod_parts import import_pack, updating_without_parts
    # Script-execution consent (audit C1/import): only the GUI's
    # explicit confirm dialog sets this for the re-dispatched import.
    set_allow_scripts(bool(allow_scripts))

    mod_path = Path(mod_path)
    game_dir = Path(game_dir)
    db_path = Path(db_path)
    deltas_dir = Path(deltas_dir)
    existing_id = int(existing_mod_id) if existing_mod_id else None

    db = Database(db_path)
    db.initialize()
    snapshot = SnapshotManager(db)

    fmt = detect_format(mod_path)
    _emit({"type": "progress", "pct": 0, "msg": f"Detected format: {fmt}"})
    set_import_progress_cb(lambda pct, msg: _emit({"type": "progress", "pct": pct, "msg": msg}))

    dispatch = {
        "zip": lambda: import_from_zip(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
        "7z": lambda: import_from_7z(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
        "rar": lambda: import_from_rar(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
        "folder": lambda: import_from_folder(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
        "script": lambda: import_from_script(mod_path, game_dir, db, snapshot, deltas_dir),
        "json_patch": lambda: import_from_json_patch(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
        "natt_format_3": lambda: import_from_natt_format_3(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
        "bsdiff": lambda: import_from_bsdiff(mod_path, game_dir, db, snapshot, deltas_dir),
        # .cdmod / crimson-mod-package (#288). Translated to Format 3 and
        # then run through the ordinary Format 3 importer -- without this
        # entry detect_format() would return "cdmod", find no handler, and
        # the drop would fail with "unsupported file format".
        "cdmod": lambda: import_from_cdmod(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
        # A pack with a required part and the parts the player ticked.
        "parts": lambda: import_pack(mod_path, game_dir, db, snapshot, deltas_dir, existing_mod_id=existing_id),
    }

    handler = dispatch.get(fmt)
    if handler is None:
        suffix = mod_path.suffix.lower()
        # GitHub #136 lupo1190: bare-.json drops of malformed JSON returned
        # 'Unsupported file format: .json' because every detector
        # (detect_json_patch, is_natt_format_3) calls json.load() and
        # treats JSONDecodeError as 'not my format'. With no detector
        # matching, the dispatch falls through to here. Try parsing the
        # file ourselves so the mod author / user sees the actual line
        # and column of their syntax error instead of a generic message.
        if suffix == ".json":
            try:
                with open(mod_path, "r", encoding="utf-8-sig") as _f:
                    import json as _json
                    _json.load(_f)
            except (FileNotFoundError, OSError) as _e_io:
                _emit({"type": "error",
                       "msg": f"Could not read {mod_path.name}: {_e_io}"})
                db.close()
                return
            except Exception as _e_parse:
                # json.JSONDecodeError exposes lineno, colno, msg.
                lineno = getattr(_e_parse, "lineno", None)
                colno = getattr(_e_parse, "colno", None)
                parse_msg = getattr(_e_parse, "msg", str(_e_parse))
                if lineno is not None and colno is not None:
                    detail = (
                        f"line {lineno}, col {colno}: {parse_msg}")
                else:
                    detail = parse_msg
                _emit({"type": "error",
                       "msg": (
                           f"{mod_path.name} is not valid JSON: "
                           f"{detail}. The mod author likely typed the "
                           f"JSON by hand and missed a comma, bracket, "
                           f"or quote. Run the file through a JSON "
                           f"validator (e.g. jsonlint.com) and share "
                           f"the line number above with the author."
                       )})
                db.close()
                return
        msg = f"Unsupported file format: {suffix or 'unknown'}"
        _emit({"type": "error", "msg": msg})
        db.close()
        return

    result = (handler() if fmt == "parts"
              else updating_without_parts(db, existing_id, handler))
    db.close()

    if result and result.error:
        err = {"type": "error", "msg": result.error}
        # Script-consent refusal (audit C1/import): carry the script
        # name so the GUI can show a confirm prompt and re-dispatch
        # the same import with --allow-scripts.
        if getattr(result, "needs_script_consent", None):
            err["needs_script_consent"] = result.needs_script_consent
            err["mod_path"] = str(mod_path)
        _emit(err)
    elif result:
        _emit({"type": "done", "name": result.name, "mod_id": result.mod_id,
               "update_of": getattr(result, "companions_of", None),
               "mod_type": result.mod_type, "error": None,
               "asi_staged": result.asi_staged or [],
               "info": getattr(result, "info", None)})
    else:
        _emit({"type": "error", "msg": "Import returned no result"})


# ── Batch Import ─────────────────────────────────────────────────────

def _run_batch_import(paths_file: str, game_dir: str, db_path: str,
                      deltas_dir: str) -> None:
    """Import multiple mods in a single process. Paths read from a file (one per line)."""
    from cdumm.storage.database import Database
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.engine.import_handler import (
        detect_format, import_from_zip, import_from_7z, import_from_folder,
        import_from_json_patch, import_from_bsdiff, import_from_script,
        import_from_rar, import_from_natt_format_3, import_from_cdmod,
        set_import_progress_cb,
    )
    from cdumm.engine.mod_parts import import_pack

    game_dir = Path(game_dir)
    db_path = Path(db_path)
    deltas_dir = Path(deltas_dir)

    # Read paths from file
    mod_paths = []
    for line in Path(paths_file).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            mod_paths.append(Path(line))

    if not mod_paths:
        _emit({"type": "error", "msg": "No mod paths in batch file"})
        return

    db = Database(db_path)
    db.initialize()
    snapshot = SnapshotManager(db)

    total = len(mod_paths)
    _emit({"type": "batch_start", "total": total})

    dispatch_map = {
        "zip": import_from_zip, "7z": import_from_7z,
        "rar": import_from_rar, "folder": import_from_folder,
        "script": import_from_script, "json_patch": import_from_json_patch,
        "bsdiff": import_from_bsdiff,
        "natt_format_3": import_from_natt_format_3,
        "cdmod": import_from_cdmod,
        "parts": import_pack,
    }

    # Per-mod timing instrumentation. ``perf_counter`` for accuracy
    # (monotonic, sub-microsecond resolution). Emitted via stderr so
    # the GUI's _on_stderr handler logs it without parsing as JSON.
    import time as _time
    import sys as _sys
    batch_start = _time.perf_counter()
    timings: list[tuple[str, float, str]] = []  # (mod_name, duration_s, fmt)

    def _log_timing(msg: str) -> None:
        # stderr path bypasses the JSON-pipe so timings land in the
        # log file without polluting the structured progress stream.
        print(f"[BATCH-TIMING] {msg}", file=_sys.stderr, flush=True)

    for idx, mod_path in enumerate(mod_paths):
        _emit({"type": "batch_progress", "index": idx, "total": total,
               "name": mod_path.name})

        set_import_progress_cb(lambda pct, msg, _i=idx: _emit({
            "type": "progress", "pct": pct, "msg": msg,
            "batch_index": _i, "batch_total": total}))

        mod_t0 = _time.perf_counter()
        t_detect_start = mod_t0
        try:
            fmt = detect_format(mod_path)
        except Exception as e:  # noqa: BLE001 - only this file's
            _emit({"type": "batch_item", "index": idx, "name": mod_path.name,
                   "error": str(e)})
            continue
        detect_ms = (_time.perf_counter() - t_detect_start) * 1000
        handler = dispatch_map.get(fmt)
        if handler is None:
            _emit({"type": "batch_item", "index": idx, "name": mod_path.name,
                   "error": f"Unsupported format: {mod_path.suffix}"})
            continue

        try:
            t_handler_start = _time.perf_counter()
            if fmt == "script":
                result = handler(mod_path, game_dir, db, snapshot, deltas_dir)
            elif fmt == "bsdiff":
                result = handler(mod_path, game_dir, db, snapshot, deltas_dir)
            else:
                result = handler(mod_path, game_dir, db, snapshot, deltas_dir)
            handler_ms = (_time.perf_counter() - t_handler_start) * 1000
        except Exception as e:
            # Discard any uncommitted rows the failed import left on the
            # shared connection. Without this, the NEXT mod's commit()
            # flushed the previous mod's partial mods/mod_deltas rows,
            # leaving orphan half-imported mods in the database.
            try:
                db.connection.rollback()
            except Exception as rb_err:
                print(f"[BATCH] rollback after crash failed: {rb_err}",
                      file=_sys.stderr, flush=True)
            _emit({"type": "batch_item", "index": idx, "name": mod_path.name,
                   "error": str(e)})
            continue

        mod_total_s = _time.perf_counter() - mod_t0
        timings.append((mod_path.name, mod_total_s, fmt))
        # Per-mod line: index, name, format, total, breakdown
        _log_timing(
            f"[{idx + 1}/{total}] {mod_path.name} "
            f"fmt={fmt} total={mod_total_s:.2f}s "
            f"(detect={detect_ms:.0f}ms handler={handler_ms:.0f}ms)")

        if result and result.error:
            # Same orphan-row protection as the except branch above:
            # an errored import may have returned with its transaction
            # still open (e.g. _process_extracted_files per-file error).
            try:
                db.connection.rollback()
            except Exception as rb_err:
                print(f"[BATCH] rollback after import error failed: {rb_err}",
                      file=_sys.stderr, flush=True)
            _b_err = {"type": "batch_item", "index": idx,
                      "name": mod_path.name, "error": result.error}
            # Script-consent refusal marker, same as the single-import
            # path: lets the GUI offer the consent prompt for a script
            # mod inside a batch instead of a dead-end refusal
            # (release-review minor, 2026-06-11).
            if getattr(result, "needs_script_consent", None):
                _b_err["needs_script_consent"] = result.needs_script_consent
                _b_err["mod_path"] = str(mod_path)
            _emit(_b_err)
        elif result:
            # Check if this mod is configurable (has labeled JSON changes)
            if result.mod_id:
                try:
                    row = db.connection.execute(
                        "SELECT json_source FROM mods WHERE id = ?",
                        (result.mod_id,)).fetchone()
                    js = row[0] if row else None
                    if js and Path(js).exists():
                        from cdumm.gui.preset_picker import has_labeled_changes
                        import json as _jj
                        jdata = _jj.loads(Path(js).read_text(encoding="utf-8"))
                        if has_labeled_changes(jdata):
                            db.connection.execute(
                                "UPDATE mods SET configurable = 1, source_path = ? WHERE id = ?",
                                (str(mod_path), result.mod_id))
                            db.connection.commit()
                except Exception:
                    pass
                # Store drop_name and extract version from folder name
                try:
                    from cdumm.engine.nexus_filename import (
                        extract_version_from_filename, parse_nexus_filename,
                    )
                    drop_name = mod_path.name
                    db.connection.execute(
                        "UPDATE mods SET drop_name = ? WHERE id = ? AND (drop_name IS NULL OR drop_name = '')",
                        (drop_name, result.mod_id))
                    existing_ver = db.connection.execute(
                        "SELECT version FROM mods WHERE id = ?", (result.mod_id,)).fetchone()
                    if not (existing_ver and existing_ver[0]):
                        # Unified extractor: Nexus timestamp format first,
                        # then v-prefix, then bare dotted version.
                        stem = mod_path.stem if mod_path.is_file() else mod_path.name
                        version_val = extract_version_from_filename(stem)
                        # nexus_id still useful for update-check linking
                        # (no-op on master where the client is a stub).
                        nexus_id, _ = parse_nexus_filename(stem)
                        if version_val:
                            db.connection.execute(
                                "UPDATE mods SET version = ? WHERE id = ?",
                                (version_val, result.mod_id))
                        if nexus_id:
                            db.connection.execute(
                                "UPDATE mods SET nexus_mod_id = ? "
                                "WHERE id = ? AND nexus_mod_id IS NULL",
                                (nexus_id, result.mod_id))
                    db.connection.commit()
                except Exception:
                    pass
            _emit({"type": "batch_item", "index": idx, "name": result.name,
                   "mod_id": result.mod_id, "mod_type": result.mod_type,
                   "error": None, "asi_staged": result.asi_staged or [],
                   "info": getattr(result, "info", None)})
        else:
            _emit({"type": "batch_item", "index": idx, "name": mod_path.name,
                   "error": "Import returned no result"})

    # Batch summary — what went where, slowest mods first. Helps
    # diagnose "why is batch slow" by exposing exactly which mods
    # dominated the wall-clock time.
    batch_total_s = _time.perf_counter() - batch_start
    sum_mod_s = sum(t for _, t, _ in timings)
    overhead_s = max(0.0, batch_total_s - sum_mod_s)
    avg_s = (sum_mod_s / len(timings)) if timings else 0.0
    _log_timing(
        f"BATCH SUMMARY: {len(timings)}/{total} imported in "
        f"{batch_total_s:.1f}s "
        f"(sum-of-mods={sum_mod_s:.1f}s avg={avg_s:.2f}s/mod "
        f"overhead={overhead_s:.1f}s)")
    # Top 5 slowest — the actual offenders.
    for name, dur, fmt in sorted(timings, key=lambda r: -r[1])[:5]:
        _log_timing(f"  slow: {dur:.2f}s [{fmt}] {name}")

    db.close()
    _emit({"type": "done", "batch_total": total})


# ── Batch Reimport ───────────────────────────────────────────────────

def _run_reimport_batch(paths_file: str, game_dir: str, db_path: str,
                        deltas_dir: str) -> None:
    """Re-run import for multiple mods, preserving each mod's id.

    Used after a game update: every mod's stored delta targets the
    old vanilla bytes, so every mod needs its delta regenerated
    against the new vanilla. Re-running import with ``existing_mod_id``
    keeps the mod row (name, notes, priority, enabled state) and
    only swaps out the stored deltas.

    Paths file format: one ``{mod_id}\\t{source_path}`` per line.
    """
    from cdumm.storage.database import Database
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.engine.import_handler import (
        detect_format, import_from_zip, import_from_7z, import_from_folder,
        import_from_json_patch, import_from_rar, import_from_natt_format_3,
        import_from_cdmod, set_import_progress_cb,
    )
    from cdumm.engine.mod_parts import choice_title, import_pack

    game_dir = Path(game_dir)
    db_path = Path(db_path)
    deltas_dir = Path(deltas_dir)

    entries: list[tuple[int, Path]] = []
    for line in Path(paths_file).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        mid_str, _, path_str = line.partition("\t")
        if not path_str:
            continue
        try:
            entries.append((int(mid_str), Path(path_str)))
        except ValueError:
            continue

    if not entries:
        _emit({"type": "error", "msg": "No mod entries in reimport file"})
        return

    db = Database(db_path)
    db.initialize()
    snapshot = SnapshotManager(db)

    total = len(entries)
    _emit({"type": "batch_start", "total": total})

    dispatch_map = {
        "zip": import_from_zip, "7z": import_from_7z,
        "rar": import_from_rar, "folder": import_from_folder,
        "json_patch": import_from_json_patch,
        "natt_format_3": import_from_natt_format_3,
        "cdmod": import_from_cdmod,
        "parts": import_pack,
    }

    for idx, (mod_id, mod_path) in enumerate(entries):
        _emit({"type": "batch_progress", "index": idx, "total": total,
               "name": choice_title(mod_path), "mod_id": mod_id})
        set_import_progress_cb(lambda pct, msg, _i=idx: _emit({
            "type": "progress", "pct": pct, "msg": msg,
            "batch_index": _i, "batch_total": total}))

        if not mod_path.exists():
            _emit({"type": "batch_item", "index": idx,
                   "name": choice_title(mod_path), "mod_id": mod_id,
                   "error": f"Source not found: {mod_path}"})
            continue

        try:
            fmt = detect_format(mod_path)
        except Exception as e:  # noqa: BLE001 - only this file's
            _emit({"type": "batch_item", "index": idx,
                   "name": choice_title(mod_path), "mod_id": mod_id,
                   "error": str(e)})
            continue
        handler = dispatch_map.get(fmt)
        if handler is None:
            _emit({"type": "batch_item", "index": idx,
                   "name": choice_title(mod_path), "mod_id": mod_id,
                   "error": f"Unsupported format for reimport: {fmt}"})
            continue

        try:
            result = handler(mod_path, game_dir, db, snapshot,
                             deltas_dir, existing_mod_id=mod_id)
        except Exception as e:
            try:
                db.connection.rollback()
            except Exception as rb_err:
                print(f"[REIMPORT] rollback after crash failed: {rb_err}",
                      file=sys.stderr, flush=True)
            _emit({"type": "batch_item", "index": idx,
                   "name": choice_title(mod_path), "mod_id": mod_id,
                   "error": str(e)})
            continue

        if result and result.error:
            try:
                db.connection.rollback()
            except Exception as rb_err:
                print(f"[REIMPORT] rollback after error failed: {rb_err}",
                      file=sys.stderr, flush=True)
            _emit({"type": "batch_item", "index": idx,
                   "name": choice_title(mod_path), "mod_id": mod_id,
                   "error": result.error})
        elif result:
            _emit({"type": "batch_item", "index": idx,
                   "name": result.name, "mod_id": result.mod_id,
                   "mod_type": result.mod_type, "error": None,
                   "info": getattr(result, "info", None)})
        else:
            _emit({"type": "batch_item", "index": idx,
                   "name": choice_title(mod_path), "mod_id": mod_id,
                   "error": "Reimport returned no result"})

    db.close()
    _emit({"type": "done", "batch_total": total})


# ── Apply ─────────────────────────────────────────────────────────────

def _run_apply(game_dir: str, vanilla_dir: str, db_path: str,
               force_outdated: str = "0") -> None:
    from cdumm.engine.apply_engine import ApplyWorker

    worker = ApplyWorker(
        game_dir=Path(game_dir),
        vanilla_dir=Path(vanilla_dir),
        db_path=Path(db_path),
        force_outdated=(force_outdated == "1"),
    )
    worker.progress_updated.connect(
        lambda pct, msg: _emit({"type": "progress", "pct": pct, "msg": msg}))
    worker.error_occurred.connect(
        lambda err: _emit({"type": "error", "msg": err}))
    # Non-fatal warnings (e.g. mount-time fallback used) surface to the
    # GUI via InfoBar.warning in on_apply_done — same shape as Revert.
    worker.warning.connect(
        lambda msg: _emit({"type": "warning", "msg": msg}))
    # Byte-patch mods that an older game version's tables could unlock
    # (steam_fetch): the GUI offers to fetch them after Apply.
    worker.fetch_needs.connect(
        lambda needs: _emit({"type": "fetch_needs", "needs": needs}))

    worker.run()
    _emit({"type": "done"})


# ── Revert ────────────────────────────────────────────────────────────

def _run_revert(game_dir: str, vanilla_dir: str, db_path: str) -> None:
    from cdumm.engine.apply_engine import RevertWorker

    worker = RevertWorker(
        game_dir=Path(game_dir),
        vanilla_dir=Path(vanilla_dir),
        db_path=Path(db_path),
    )
    worker.progress_updated.connect(
        lambda pct, msg: _emit({"type": "progress", "pct": pct, "msg": msg}))
    worker.error_occurred.connect(
        lambda err: _emit({"type": "error", "msg": err}))
    worker.warning.connect(
        lambda msg: _emit({"type": "warning", "msg": msg}))

    worker.run()
    _emit({"type": "done"})


# ── Snapshot ──────────────────────────────────────────────────────────

def _run_snapshot(game_dir: str, db_path: str) -> None:
    from cdumm.engine.snapshot_manager import SnapshotWorker

    worker = SnapshotWorker(
        game_dir=Path(game_dir),
        db_path=Path(db_path),
    )
    worker.progress_updated.connect(
        lambda pct, msg: _emit({"type": "progress", "pct": pct, "msg": msg}))
    worker.error_occurred.connect(
        lambda err: _emit({"type": "error", "msg": err}))
    worker.activity.connect(
        lambda cat, msg, det: _emit({"type": "activity", "cat": cat, "msg": msg, "detail": det}))

    # SnapshotWorker.finished emits count — capture it
    _result = [0]
    worker.finished.connect(lambda count: _result.__setitem__(0, count))

    worker.run()
    _emit({"type": "done", "count": _result[0]})


# ── Verify ────────────────────────────────────────────────────────────

def _run_verify(game_dir: str, db_path: str) -> None:
    import os
    from cdumm.storage.database import Database
    from cdumm.engine.snapshot_manager import hash_file

    game_dir = Path(game_dir)
    db = Database(Path(db_path))
    db.initialize()

    cursor = db.connection.execute(
        "SELECT file_path, file_hash, file_size FROM snapshots")
    snap_entries = cursor.fetchall()

    if not snap_entries:
        _emit({"type": "error", "msg": "No snapshot found"})
        db.close()
        return

    results = {"vanilla": [], "modded": [], "missing": [], "extra_dirs": [], "total": len(snap_entries)}

    for i, (file_path, snap_hash, snap_size) in enumerate(snap_entries):
        pct = int((i / len(snap_entries)) * 100)
        _emit({"type": "progress", "pct": pct, "msg": f"Checking {file_path}"})

        game_file = game_dir / file_path.replace("/", os.sep)
        if not game_file.exists():
            results["missing"].append(file_path)
            continue

        actual_size = game_file.stat().st_size
        if actual_size != snap_size:
            results["modded"].append(f"{file_path}: size {actual_size} != vanilla {snap_size}")
        else:
            actual_hash, _ = hash_file(game_file)
            if actual_hash != snap_hash:
                results["modded"].append(f"{file_path}: content differs (same size)")
            else:
                results["vanilla"].append(file_path)

    # Check for extra directories (>= 0036). Steam language packs occupy
    # the optional 0036-0040 slots on 2.0 and are vanilla, not extra.
    from cdumm.archive.papgt_manager import language_pack_dirs
    _lang_dirs = language_pack_dirs(game_dir)
    for item in sorted(game_dir.iterdir()):
        if (item.is_dir() and item.name.isdigit() and int(item.name) >= 36
                and item.name not in _lang_dirs):
            results["extra_dirs"].append(item.name)

    db.close()
    _emit({"type": "done", "results": results})


# ── Check Mods Health ─────────────────────────────────────────────────

def _run_check_mods(game_dir: str, db_path: str) -> None:
    import os
    from cdumm.storage.database import Database

    game_dir = Path(game_dir)
    db = Database(Path(db_path))
    db.initialize()
    issues = []

    # 1. Check vanilla file sizes
    _emit({"type": "progress", "pct": 10, "msg": "Checking vanilla file sizes..."})
    try:
        size_rows = db.connection.execute(
            "SELECT m.name, vs.file_path, vs.vanilla_size "
            "FROM mod_vanilla_sizes vs JOIN mods m ON vs.mod_id = m.id "
            "WHERE m.enabled = 1"
        ).fetchall()
        for i, (mod_name, fp, expected_size) in enumerate(size_rows):
            if i % 10 == 0:
                pct = 10 + int((i / max(len(size_rows), 1)) * 70)
                _emit({"type": "progress", "pct": pct, "msg": f"Checking {fp}"})
            from cdumm.storage.config import Config as _Config
            vanilla_path = (
                get_cdmods_root(_Config(db), game_dir)
                / "vanilla" / fp.replace("/", os.sep)
            )
            game_path = game_dir / fp.replace("/", os.sep)
            src = vanilla_path if vanilla_path.exists() else game_path
            if src.exists():
                actual_size = src.stat().st_size
                if actual_size != expected_size:
                    issues.append([mod_name,
                        f"{fp} size changed ({expected_size} -> {actual_size}). "
                        f"Game updated, mod needs re-importing"])
    except Exception:
        pass

    # 2. Check delta files exist
    _emit({"type": "progress", "pct": 85, "msg": "Checking delta files..."})
    delta_rows = db.connection.execute(
        "SELECT m.name, md.delta_path, md.file_path "
        "FROM mod_deltas md JOIN mods m ON md.mod_id = m.id "
        "WHERE m.enabled = 1"
    ).fetchall()
    checked_paths = set()
    for mod_name, dp, fp in delta_rows:
        if dp in checked_paths:
            continue
        checked_paths.add(dp)
        if not Path(dp).exists():
            issues.append([mod_name, f"Missing delta file for {fp}"])

    db.close()
    _emit({"type": "done", "issues": issues})


# ── Fix Everything ────────────────────────────────────────────────────

def _run_fix(game_dir: str, vanilla_dir: str, db_path: str,
             steam_verified: str = "0") -> None:
    import shutil
    from cdumm.storage.database import Database

    game_dir = Path(game_dir)
    vanilla_dir = Path(vanilla_dir)
    steam = steam_verified == "1"
    results = []  # list of {"title": ..., "desc": ..., "color": ...}

    # Step 1: Revert — ONLY when user hasn't Steam-verified.
    #
    # H1 fix: if the user just ran Steam's "Verify Integrity", the
    # game files on disk ARE clean 1.04 bytes. Running our revert
    # would overwrite them with whatever stale backups we have in
    # ``vanilla/`` (Frankenstein post-game-update), directly undoing
    # Steam's repair. That's what produced the "40 files reacquired"
    # loop users hit after a Steam patch.
    #
    # The Steam-verified branch trusts the disk and just wipes our
    # own state (backups, orphan dirs) so the fresh rescan below
    # captures reality.
    if not steam:
        _emit({"type": "progress", "pct": 5, "msg": "Reverting to vanilla..."})
        try:
            from cdumm.engine.apply_engine import RevertWorker
            rw = RevertWorker(
                game_dir=game_dir,
                vanilla_dir=vanilla_dir,
                db_path=Path(db_path),
            )
            rw.progress_updated.connect(
                lambda pct, msg: _emit({"type": "progress",
                                        "pct": 5 + int(pct * 0.30),
                                        "msg": msg}))
            rw.warning.connect(
                lambda msg: _emit({"type": "warning", "msg": msg}))
            _revert_err: list[str] = []
            rw.error_occurred.connect(lambda err: _revert_err.append(err))
            rw.run()
            if _revert_err:
                results.append({"title": "Revert Warning",
                                "desc": _revert_err[0], "color": "#EBCB8B"})
            else:
                results.append({"title": "Revert Complete",
                                "desc": "All game files restored to vanilla.",
                                "color": "#A3BE8C"})
        except Exception as e:
            results.append({"title": "Revert Warning",
                            "desc": f"Revert issue: {e}", "color": "#EBCB8B"})
    else:
        # An experimental in-place install (#458) changes .paz bytes in
        # place. Forget it only when the disk shows Steam really put the
        # original bytes back; if CDUMM's bytes are still there, the
        # verify didn't run, and deleting the record would leave modded
        # archives nobody knows about.
        from cdumm.engine.apply_engine import _snapshot_hash_lookup
        from cdumm.engine.inplace_install import clear_after_steam_verify
        # The snapshot lets it check an unreadable record's archives.
        _ipdb = Database(Path(db_path))
        _ipdb.initialize()
        try:
            ok, title, note = clear_after_steam_verify(
                game_dir, vanilla_dir.parent, _snapshot_hash_lookup(_ipdb))
        finally:
            _ipdb.close()
        if not ok:
            results.append({"title": title, "desc": note,
                            "color": "#EBCB8B"})
            _emit({"type": "done", "results": results,
                   "steam_verified": False, "cleaned": 0})
            return
        if note:
            results.append({"title": title, "desc": note,
                            "color": "#A3BE8C"})
        # Steam verify just finished — game is already clean 1.04.
        # Don't touch game archives. If a runtime-plugin manifest from an
        # earlier build is present under bin64/cdumm/, clear it so the
        # plugin stays inert until the user re-applies for the new build,
        # while leaving CdummRuntime.asi and the ASI loader in bin64/.
        _emit({"type": "progress", "pct": 35,
               "msg": "Steam-verified, skipping revert to preserve "
                      "clean game files"})
        try:
            from cdumm.engine import runtime_apply as _ra
            if (_ra.has_active_manifest(game_dir)
                    or _ra.staged_pathc_path(game_dir).exists()
                    or _ra.files_dir(game_dir).exists()):
                _ra.revert_runtime_install(game_dir)
                results.append({
                    "title": "Runtime Plugin Manifest Cleared",
                    "desc": "Removed bin64/cdumm/manifest.tsv and served "
                            "files; CdummRuntime.asi stays installed and inert "
                            "(Settings > Game > Remove runtime plugin removes it).",
                    "color": "#A3BE8C",
                })
        except Exception as e:
            results.append({
                "title": "Runtime Plugin Cleanup Warning",
                "desc": f"Could not clear bin64/cdumm/: {e}",
                "color": "#EBCB8B",
            })
        results.append({
            "title": "Revert Skipped (Steam-verified)",
            "desc": "Game files are already clean per Steam, no "
                    "revert needed.",
            "color": "#A3BE8C",
        })

    # Step 2: Clean orphan directories
    _emit({"type": "progress", "pct": 40, "msg": "Cleaning orphan directories..."})
    cleaned = 0
    try:
        db2 = Database(Path(db_path))
        db2.initialize()
        # A voice pack Steam installed after the last snapshot has no
        # snapshot rows either, and is not an orphan (#458).
        from cdumm.archive.papgt_manager import language_pack_dirs
        _lang_dirs = language_pack_dirs(game_dir, vanilla_dir)
        # A slot whose 0.pamt CDUMM itself added holds a CDUMM mod, not
        # Steam's pack, so it isn't exempt. Before #384, standalone mods
        # were numbered from 0036 up, so one can sit in a slot the PAPGT
        # now names, and standalone folders carry no overlay marker.
        _lang_dirs -= {
            fp.split("/", 1)[0] for (fp,) in db2.connection.execute(
                "SELECT DISTINCT file_path FROM mod_deltas "
                "WHERE is_new = 1 AND file_path LIKE '____/0.pamt'")}
        # The same holds for a slot whose mod was removed before an Apply
        # undid it: its rows are gone, pending_reverts still names the 0.pamt.
        # Not on 2.04, where Apply never consumes the record and every folder
        # the signed index lists is the game's.
        from cdumm.archive.papgt_manager import game_uses_signed_index
        if not game_uses_signed_index(game_dir):
            from cdumm.engine.pending_reverts import pending_new_pamt_dirs
            _lang_dirs -= pending_new_pamt_dirs(db2.connection)
        for d in sorted(game_dir.iterdir()):
            if (d.is_dir() and d.name.isdigit() and len(d.name) == 4
                    and int(d.name) >= 36 and d.name not in _lang_dirs):
                snap_check = db2.connection.execute(
                    "SELECT COUNT(*) FROM snapshots WHERE file_path LIKE ?",
                    (d.name + "/%",)).fetchone()[0]
                if snap_check == 0:
                    shutil.rmtree(d, ignore_errors=True)
                    cleaned += 1
        db2.close()
        if cleaned:
            results.append({"title": f"Cleaned {cleaned} orphan directories",
                            "desc": "", "color": "#A3BE8C"})
    except Exception as e:
        results.append({"title": "Cleanup Warning", "desc": str(e), "color": "#EBCB8B"})

    # Step 3: Steam-verified extras
    if steam:
        _emit({"type": "progress", "pct": 70, "msg": "Clearing vanilla backups..."})
        try:
            if vanilla_dir.exists():
                shutil.rmtree(vanilla_dir, ignore_errors=True)
                vanilla_dir.mkdir(parents=True, exist_ok=True)
            # The on-disk PAMT index cache for the vanilla backups is a
            # sibling of vanilla_dir (cdmods / ".pamt_index_<ver>_vanilla
            # .cache"), not inside it, so the rmtree above never touches
            # it. Its staleness check only compares mtimes, and a fresh
            # backup copy can carry over the source file's mtime, so a
            # cache built against the old backups can survive this reset
            # and keep serving archive offsets that no longer match the
            # freshly rebuilt backups (#439). Delete it so the next PAMT
            # lookup rebuilds the index from the fresh backups instead.
            for stale_cache in vanilla_dir.parent.glob(".pamt_index*_vanilla.cache"):
                stale_cache.unlink(missing_ok=True)
            results.append({"title": "Backups Cleared",
                            "desc": "Fresh rescan will rebuild them.", "color": "#A3BE8C"})
        except Exception as e:
            results.append({"title": "Backup Cleanup Warning",
                            "desc": str(e), "color": "#EBCB8B"})

    _emit({"type": "done", "results": results, "steam_verified": steam, "cleaned": cleaned})


# ── Inspect Mod ───────────────────────────────────────────────────────

def _run_inspect(mod_path: str, game_dir: str, db_path: str) -> None:
    from cdumm.storage.database import Database
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.engine.import_handler import set_import_progress_cb
    from cdumm.engine.mod_diagnostics import diagnose_mod

    mod_path = Path(mod_path)
    game_dir = Path(game_dir)
    db = Database(Path(db_path))
    db.initialize()
    snapshot = SnapshotManager(db)

    set_import_progress_cb(lambda pct, msg: _emit({"type": "progress", "pct": pct, "msg": msg}))
    _emit({"type": "progress", "pct": 0, "msg": f"Analyzing {mod_path.name}..."})

    from cdumm.engine.mod_compat_check import analyze_mod
    result = analyze_mod(mod_path, game_dir, db, snapshot)

    # Always run diagnostics — provides file structure analysis,
    # PAMT lookups, and actionable info for the mod author
    _emit({"type": "progress", "pct": 90, "msg": "Running diagnostics..."})
    diag_report = diagnose_mod(mod_path, game_dir, Path(db_path),
                               result.error or "")
    db.close()

    if result.error:
        _emit({"type": "done", "error": result.error, "mod_name": result.mod_name,
               "changed_files": [], "conflicts": [], "compatible_mods": [],
               "diagnostic_report": diag_report})
    else:
        conflicts = []
        for c in result.conflicts:
            conflicts.append(str(c.explanation) if hasattr(c, "explanation") else str(c))
        changed = []
        for f in result.changed_files:
            changed.append(f.get("path", str(f)) if isinstance(f, dict) else str(f))
        _emit({"type": "done", "error": None, "mod_name": result.mod_name,
               "changed_files": changed, "conflicts": conflicts,
               "compatible_mods": result.compatible_mods,
               "diagnostic_report": diag_report})


# ── Diagnose ──────────────────────────────────────────────────────────

def _run_diagnose(mod_path: str, game_dir: str, db_path: str,
                  original_error: str = "") -> None:
    from cdumm.engine.mod_diagnostics import diagnose_mod
    report = diagnose_mod(Path(mod_path), Path(game_dir), Path(db_path), original_error)
    _emit({"type": "done", "report": report})


# ── Entry point ───────────────────────────────────────────────────────

def _run_self_check() -> None:
    """Reports the runtime status of vendored extensions so smoke
    tests can verify the frozen exe bundles them correctly.

    Emits one `done` payload with `{ok: bool, crimson_rs: bool,
    skill_parser: bool, errors: dict[str, str]}`.
    """
    out: dict = {"ok": True, "crimson_rs": False, "skill_parser": False,
                 "errors": {}}
    try:
        from cdumm.engine.crimson_rs_loader import get_crimson_rs
        mod = get_crimson_rs()
        out["crimson_rs"] = mod is not None
        if mod is None:
            out["ok"] = False
            out["errors"]["crimson_rs"] = "loader returned None"
    except Exception as e:
        out["ok"] = False
        out["errors"]["crimson_rs"] = repr(e)
    try:
        from cdumm.engine.skill_writer import _get_parser
        parser = _get_parser()
        out["skill_parser"] = parser is not None
        if parser is None:
            out["ok"] = False
            out["errors"]["skill_parser"] = "loader returned None"
    except Exception as e:
        out["ok"] = False
        out["errors"]["skill_parser"] = repr(e)
    _emit({"type": "done", **out})


def worker_main(args: list[str]) -> None:
    """Entry point for --worker subprocess mode."""
    # Redirect logging to stderr AND to a log file in app_data_dir()
    # (never into the source/install dir, which may be read-only).
    log_handlers = [logging.StreamHandler(sys.stderr)]
    try:
        from cdumm.platform import app_data_dir
        log_dir = app_data_dir()
        log_dir.mkdir(parents=True, exist_ok=True)
        log_file = log_dir / "cdumm_worker.log"
        fh = logging.FileHandler(str(log_file), mode="w", encoding="utf-8")
        log_handlers.append(fh)
    except Exception:
        pass
    logging.basicConfig(
        handlers=log_handlers, level=logging.DEBUG,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if not args:
        _emit({"type": "error", "msg": "No worker command specified"})
        sys.exit(1)

    cmd = args[0]
    try:
        if cmd == "import":
            # import <mod_path> <game_dir> <db_path> <deltas_dir>
            #        [existing_mod_id] [--allow-scripts]
            _allow = "--allow-scripts" in args
            _pos = [a for a in args[5:] if not a.startswith("--")]
            _run_import(args[1], args[2], args[3], args[4],
                        _pos[0] if _pos else None,
                        allow_scripts=_allow)
        elif cmd == "import_batch":
            # import_batch <paths_file> <game_dir> <db_path> <deltas_dir>
            _run_batch_import(args[1], args[2], args[3], args[4])
        elif cmd == "reimport_batch":
            # reimport_batch <paths_file> <game_dir> <db_path> <deltas_dir>
            # paths_file has "mod_id\tsource_path" per line.
            _run_reimport_batch(args[1], args[2], args[3], args[4])
        elif cmd == "apply":
            # apply <game_dir> <vanilla_dir> <db_path> [force_outdated]
            _run_apply(args[1], args[2], args[3],
                       args[4] if len(args) > 4 else "0")
        elif cmd == "revert":
            # revert <game_dir> <vanilla_dir> <db_path>
            _run_revert(args[1], args[2], args[3])
        elif cmd == "snapshot":
            # snapshot <game_dir> <db_path>
            _run_snapshot(args[1], args[2])
        elif cmd == "verify":
            # verify <game_dir> <db_path>
            _run_verify(args[1], args[2])
        elif cmd == "check_mods":
            # check_mods <game_dir> <db_path>
            _run_check_mods(args[1], args[2])
        elif cmd == "fix":
            # fix <game_dir> <vanilla_dir> <db_path> [steam_verified]
            _run_fix(args[1], args[2], args[3],
                     args[4] if len(args) > 4 else "0")
        elif cmd == "inspect":
            # inspect <mod_path> <game_dir> <db_path>
            _run_inspect(args[1], args[2], args[3])
        elif cmd == "diagnose":
            # diagnose <mod_path> <game_dir> <db_path> [original_error]
            _run_diagnose(args[1], args[2], args[3],
                          args[4] if len(args) > 4 else "")
        elif cmd == "self_check":
            # self_check (no args) — reports vendored extension status
            _run_self_check()
        else:
            _emit({"type": "error", "msg": f"Unknown worker command: {cmd}"})
            sys.exit(1)
    except Exception as e:
        logging.error("Worker crashed: %s", e, exc_info=True)
        _emit({"type": "error", "msg": str(e)})
        sys.exit(1)
