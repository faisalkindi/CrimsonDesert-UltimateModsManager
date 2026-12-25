"""Headless CLI for CDUMM — used by external tools (crash monitor, scripts).

Commands:
    CDUMM.exe list-mods [--json]
    CDUMM.exe set-enabled --mod-id ID --enabled true|false
    CDUMM.exe apply [--game-dir PATH]
    CDUMM.exe cleanup-duplicates [--dry-run] [--game-dir PATH]
"""
import argparse
import json
import logging
import sys
from pathlib import Path

from cdumm import fork_policy
from cdumm.engine.cdmods_paths import get_cdmods_root
from cdumm.platform import IS_WINDOWS, app_data_dir

APP_DATA_DIR = app_data_dir()


def _cdmods_root(game_dir: Path, db=None) -> Path:
    """Return the CDMods root, honoring config override when a db is open."""
    if db is None:
        return get_cdmods_root(None, game_dir)
    from cdumm.storage.config import Config
    return get_cdmods_root(Config(db), game_dir)


def _attach_console():
    """Attach to parent console for windowed exe (console=False in PyInstaller).

    Only opens ``CONOUT$`` for streams that are currently ``None`` (a
    detached Windows GUI exe with no redirected stdout/stderr), so shell
    redirection (``> out.json``) and pipes are never hijacked.
    """
    if not IS_WINDOWS:
        return
    if sys.stdout is not None and sys.stderr is not None:
        return
    import ctypes
    kernel32 = ctypes.windll.kernel32
    if kernel32.AttachConsole(-1):  # ATTACH_PARENT_PROCESS
        try:
            if sys.stdout is None:
                sys.stdout = open("CONOUT$", "w", encoding="utf-8")  # noqa: SIM115
            if sys.stderr is None:
                sys.stderr = open("CONOUT$", "w", encoding="utf-8")  # noqa: SIM115
        except OSError:
            pass


def _is_gui_running(app_data: Path | None = None) -> bool:
    """Return True if another CDUMM GUI instance holds ``.gui_lock``."""
    lock_path = (app_data or APP_DATA_DIR) / ".gui_lock"
    if not lock_path.exists():
        return False
    try:
        content = lock_path.read_text(encoding="utf-8").strip()
        prior_pid: int | None = int(content) if content else 0
    except ValueError:
        prior_pid = 0
    except OSError:
        # On Windows the GUI holds a byte lock on the file, so reading it
        # fails while the GUI runs. Go straight to the lock probe.
        prior_pid = None
    if prior_pid is not None:
        if prior_pid <= 4:
            return False
        try:
            import psutil
            if not psutil.pid_exists(prior_pid):
                return False
        except Exception:
            return False

    # Confirm the OS file lock is actually held (rules out PID reuse).
    try:
        fh = open(lock_path, "r+", encoding="utf-8")
    except OSError:
        return True
    try:
        if IS_WINDOWS:
            import msvcrt
            fh.seek(0)
            try:
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            return False
        else:
            import fcntl
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            return False
    finally:
        fh.close()


def _is_game_running() -> bool:
    """Return True if Crimson Desert is currently running."""
    try:
        from cdumm.engine.game_monitor import find_game_process
        return find_game_process() is not None
    except Exception:
        return False


def _enforce_mutation_guards(*, check_game: bool = True,
                             check_gui: bool = True) -> None:
    """Refuse mutating CLI operations while CDUMM GUI or Crimson Desert runs."""
    if check_gui and _is_gui_running():
        print(
            "Error: CDUMM GUI is currently running. Close CDUMM before "
            "running mutating CLI commands.",
            file=sys.stderr,
        )
        sys.exit(1)
    if check_game and _is_game_running():
        print(
            "Error: Crimson Desert is currently running. Close the game "
            "before modifying game files.",
            file=sys.stderr,
        )
        sys.exit(1)


def _run_apply_worker(game_dir: Path, vanilla_dir: Path,
                      db_path: Path) -> list[str]:
    """Run ``ApplyWorker`` synchronously, printing progress/warnings/errors
    to stderr and returning all emitted error strings."""
    start = fork_policy.refusal_checkpoint()
    from cdumm.engine.apply_engine import ApplyWorker

    worker = ApplyWorker(game_dir, vanilla_dir, db_path, force_outdated=False)
    errors: list[str] = []

    def on_progress(pct, msg):
        print(f"[{pct:3d}%] {msg}", file=sys.stderr)

    def on_error(msg):
        errors.append(msg)
        if not fork_policy.already_recorded(msg, start):    # run_cli prints those, with the path
            print(f"ERROR: {msg}", file=sys.stderr)

    def on_warning(msg):
        print(f"WARNING: {msg}", file=sys.stderr)

    worker.progress_updated.connect(on_progress)
    worker.error_occurred.connect(on_error)
    worker.warning.connect(on_warning)
    worker.run()
    if start is not None:
        errors.extend(record.message for record in fork_policy.blocked_actions(start))
    return errors


def _setup_logging():
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s: %(message)s",
        stream=sys.stderr,
    )


def _resolve_game_dir(override: str | None = None) -> Path | None:
    """Find game directory from override, pointer file, or DB."""
    if override:
        p = Path(override)
        if p.exists():
            return p

    pointer = APP_DATA_DIR / "game_dir.txt"
    if pointer.exists():
        saved = pointer.read_text(encoding="utf-8").strip()
        if saved and Path(saved).exists():
            return Path(saved)

    return None


def _open_db(game_dir: Path):
    from cdumm.storage.database import Database
    db_path = get_cdmods_root(None, game_dir) / "cdumm.db"
    if not db_path.exists():
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        sys.exit(1)
    db = Database(db_path)
    db.initialize()
    return db


def cmd_list_mods(args):
    game_dir = _resolve_game_dir(args.game_dir)
    if not game_dir:
        print("Error: cannot find game directory. Use --game-dir.", file=sys.stderr)
        sys.exit(1)

    db = _open_db(game_dir)
    from cdumm.engine.mod_manager import ModManager
    mgr = ModManager(db, _cdmods_root(game_dir, db) / "deltas")
    mods = mgr.list_mods(args.type)

    if args.json:
        out = []
        for m in mods:
            entry = {
                "id": m["id"],
                "name": m["name"],
                "mod_type": m["mod_type"],
                "enabled": m["enabled"],
                "priority": m["priority"],
            }
            if args.status:
                entry["status"] = mgr.get_mod_game_status(m["id"], game_dir)
            out.append(entry)
        print(json.dumps(out, indent=2))
    else:
        for m in mods:
            if args.status:
                game_status = mgr.get_mod_game_status(m["id"], game_dir)
                print(f"[{game_status:>12s}] #{m['id']:>3d}  {m['name']}  ({m['mod_type']})")
            else:
                status = "ON " if m["enabled"] else "OFF"
                print(f"[{status}] #{m['id']:>3d}  {m['name']}  ({m['mod_type']})")

    db.close()


def cmd_set_enabled(args):
    _enforce_mutation_guards(check_game=False, check_gui=True)
    game_dir = _resolve_game_dir(args.game_dir)
    if not game_dir:
        print("Error: cannot find game directory. Use --game-dir.", file=sys.stderr)
        sys.exit(1)

    enabled = args.enabled.lower() in ("true", "1", "yes", "on")

    db = _open_db(game_dir)
    from cdumm.engine.mod_manager import ModManager
    mgr = ModManager(db, _cdmods_root(game_dir, db) / "deltas")

    # Verify mod exists
    mods = mgr.list_mods()
    mod = next((m for m in mods if m["id"] == args.mod_id), None)
    if not mod:
        print(f"Error: mod ID {args.mod_id} not found.", file=sys.stderr)
        db.close()
        sys.exit(1)

    mgr.set_enabled(args.mod_id, enabled)
    state = "enabled" if enabled else "disabled"
    print(f"{mod['name']} (#{args.mod_id}) {state}")
    db.close()


def cmd_cleanup_duplicates(args):
    """Find and merge duplicate mod rows.

    Symptom: drag-and-drop batch import in older builds skipped the
    name+version dedup gate, so re-importing a folder of all your
    mods doubled every row in the DB. This command finds groups of
    rows that share a name, picks the one most likely to be 'the
    real install' (applied, then enabled, then most-Nexus-metadata,
    then highest priority, then newest), copies any data only the
    siblings had into the kept row, and removes the rest along with
    their delta + source folders.

    --dry-run prints the plan and exits.
    """
    game_dir = _resolve_game_dir(args.game_dir)
    if not game_dir:
        print("Error: cannot find game directory. Use --game-dir.",
              file=sys.stderr)
        sys.exit(1)

    db_path = get_cdmods_root(None, game_dir) / "cdumm.db"
    if not db_path.exists():
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        sys.exit(1)

    from cdumm.engine.mod_dedup import (
        find_duplicate_groups, plan_cleanup, apply_cleanup,
    )
    from cdumm.engine.mod_manager import ModManager
    from cdumm.storage.database import Database

    db = Database(db_path)
    db.initialize()
    groups = find_duplicate_groups(db.connection)
    if not groups:
        print("No duplicate mod rows found. Nothing to do.")
        db.close()
        return

    plan = plan_cleanup(db.connection)
    total_dupes = sum(len(d) for _, d, _ in plan)
    print(f"Found {len(plan)} duplicate group(s) covering "
          f"{total_dupes} stale row(s):")
    print()
    for canon, deleted, update in plan:
        applied_flag = " [applied]" if canon.applied else ""
        print(f"  {canon.name}")
        print(f"    KEEP   id={canon.id} ver={canon.version!r} "
              f"fid={canon.nexus_real_file_id} "
              f"prio={canon.priority}{applied_flag}")
        for d in deleted:
            print(f"    DELETE id={d.id} ver={d.version!r} "
                  f"fid={d.nexus_real_file_id} prio={d.priority}")
        if update:
            print(f"    MERGE  copy {update} onto kept row")
        print()

    if args.dry_run:
        print("--dry-run set — no changes written.")
        db.close()
        return

    _enforce_mutation_guards(check_game=False, check_gui=True)
    deltas_dir = _cdmods_root(game_dir, db) / "deltas"
    mgr = ModManager(db, deltas_dir)
    results = apply_cleanup(mgr)
    print(f"Cleanup complete. Removed "
          f"{sum(len(d) for _, d in results)} duplicate row(s).")
    db.close()


def cmd_apply(args):
    _enforce_mutation_guards(check_game=True, check_gui=True)
    game_dir = _resolve_game_dir(args.game_dir)
    if not game_dir:
        print("Error: cannot find game directory. Use --game-dir.", file=sys.stderr)
        sys.exit(1)

    db_path = get_cdmods_root(None, game_dir) / "cdumm.db"
    if not db_path.exists():
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        sys.exit(1)

    # Open DB just to read the cdmods_path override for vanilla_dir.
    from cdumm.storage.database import Database as _Db
    _bootstrap_db = _Db(db_path)
    _bootstrap_db.initialize()
    vanilla_dir = _cdmods_root(game_dir, _bootstrap_db) / "vanilla"
    _bootstrap_db.close()

    errors = _run_apply_worker(game_dir, vanilla_dir, db_path)

    if errors:
        sys.exit(1)
    else:
        print("Apply complete.", file=sys.stderr)
        sys.exit(0)


def _macos_launch_options_check(game_dir: Path) -> tuple[str | None, str | None]:
    """``(blocker, hint)`` for a launch through Steam on macOS.

    ``blocker`` says why Steam can't start the game: its Launch Options run
    a CDUMM ``launch.sh`` that isn't there, or hold CDUMM's old
    ``DYLD_INSERT_LIBRARIES`` line, which Mac Steam can't run ("OS Error
    260", #458), and no Steam account's line starts the game through this
    install's ``launch.sh``. ``hint`` doesn't block: the same problem in
    another account's line only (the account signed in may be the one that
    works); a runtime manifest active without ``launch.sh`` (Apply writes
    it); or the line to paste when a runtime manifest is active,
    ``launch.sh`` is there and Steam's saved Launch Options don't run it
    (the game would start without mods; Steam may only save a line added
    since it started when it closes). Only a Steam install launches
    through Steam; read-only, Windows reads nothing, and a failed read
    doesn't block the launch.
    """
    from cdumm.engine import runtime_apply as _ra
    if not _ra.is_macos_steam_game(game_dir):
        return None, None
    try:
        state = _ra.macos_launch_options_state(game_dir)
        problem = _ra.macos_launch_options_problem(game_dir, state=state)
    except OSError:
        return None, None
    if problem is not None:
        if problem.blocking:
            return problem.message, None
        return None, problem.message
    if state.configured is True or not _ra.has_active_manifest(game_dir):
        return None, None
    if not _ra.macos_launcher_path(game_dir).is_file():
        return None, (
            "CDUMM's launch.sh, which Steam's Launch Options run to load the "
            "runtime plugin, isn't in " + str(_ra.runtime_dir(game_dir))
            + " (a CDUMM version before this one didn't write it), so the "
            "game starts without mods. Apply once to write it, then paste "
            "the line from Settings > Game > Copy Launch Options into Steam "
            "(right-click Crimson Desert > Properties > General > Launch "
            "Options).")
    try:
        line = _ra.macos_steam_launch_options(game_dir)
    except _ra.RuntimeApplyRefused as e:
        return None, str(e)
    return None, (
        "Steam's saved Launch Options for Crimson Desert don't start the game "
        "through CDUMM's launch.sh, so it may start without mods. Paste this "
        "line into Steam (right-click Crimson Desert > Properties > General > "
        "Launch Options), then launch again; Steam may only save a line "
        "pasted since it started when it closes:\n  " + line)


def cmd_launch_game(args):
    """GitHub #63: apply enabled mods, then launch the game.

    Fail-fast: if apply emits any error, exit non-zero WITHOUT
    launching the game. Users on handheld devices (Steam Deck, ROG
    Ally) register CDUMM as a non-Steam launcher and press Play
    once; launching into a broken state would be worse than
    surfacing the apply error.
    """
    _enforce_mutation_guards(check_game=True, check_gui=True)
    game_dir = _resolve_game_dir(args.game_dir)
    if not game_dir:
        print("Error: cannot find game directory. Use --game-dir.",
              file=sys.stderr)
        sys.exit(1)

    db_path = get_cdmods_root(None, game_dir) / "cdumm.db"
    if not db_path.exists():
        print(f"Error: database not found at {db_path}", file=sys.stderr)
        sys.exit(1)

    # Open DB just to read cdmods_path override.
    from cdumm.storage.database import Database as _Db
    _bootstrap_db = _Db(db_path)
    _bootstrap_db.initialize()
    vanilla_dir = _cdmods_root(game_dir, _bootstrap_db) / "vanilla"
    _bootstrap_db.close()

    errors = _run_apply_worker(game_dir, vanilla_dir, db_path)

    if errors:
        print("Apply failed; not launching game.", file=sys.stderr)
        sys.exit(1)

    blocker, hint = _macos_launch_options_check(game_dir)
    if blocker and not getattr(args, "force", False):
        print(blocker, file=sys.stderr)
        print("Not launching the game; pass --force to launch anyway.",
              file=sys.stderr)
        sys.exit(1)
    if hint:
        print(hint, file=sys.stderr)

    print("Apply complete; launching game...", file=sys.stderr)
    try:
        from cdumm.engine import launcher
        launcher.launch_game(game_dir)
    except FileNotFoundError as e:
        print(f"Launch failed: {e}", file=sys.stderr)
        sys.exit(1)
    except Exception as e:
        print(f"Launch failed: {e}", file=sys.stderr)
        sys.exit(1)
    sys.exit(0)


def cmd_bisect(args):
    """Interactive bisection via CLI. Two sub-modes:
        bisect start [--mod-ids 1,2,3]  → starts session, applies first config, prints JSON state
        bisect report --crashed true/false → reports result, applies next config, prints JSON state
    """
    _enforce_mutation_guards(check_game=True, check_gui=True)
    game_dir = _resolve_game_dir(args.game_dir)
    if not game_dir:
        print("Error: cannot find game directory.", file=sys.stderr)
        sys.exit(1)

    db = _open_db(game_dir)
    try:
        from cdumm.engine.mod_manager import ModManager
        from cdumm.engine.binary_search import DeltaDebugSession

        mgr = ModManager(db, _cdmods_root(game_dir, db) / "deltas")
        vanilla_dir = _cdmods_root(game_dir, db) / "vanilla"
        db_path = get_cdmods_root(None, game_dir) / "cdumm.db"

        if args.action == "start":
            # Optionally filter to specific mod IDs
            if args.mod_ids:
                filter_ids = set(int(x) for x in args.mod_ids.split(","))
                # Disable mods NOT in the filter list
                for m in mgr.list_mods():
                    if m["enabled"] and m["id"] not in filter_ids:
                        mgr.set_enabled(m["id"], False)

            session = DeltaDebugSession(mgr)
            config = session.start_round()

            # Apply the config
            for mod_id, enabled in config.items():
                mgr.set_enabled(mod_id, enabled)

            errors = _run_apply_worker(game_dir, vanilla_dir, db_path)
            if errors:
                print("Bisect start aborted: apply failed.", file=sys.stderr)
                sys.exit(1)

            # Save session state
            _save_bisect_session(db, session)

            # Output state as JSON
            testing = [session.get_mod_name(m) for m in session.current_group]
            print(json.dumps({
                "phase": session.phase,
                "round": session.round_number,
                "testing": testing,
                "testing_count": len(testing),
                "total_suspects": len(session.all_ids),
                "status": session.get_phase_description(),
            }))

        elif args.action == "report":
            if not args.crashed:
                print(
                    "Error: --crashed true|false is required for 'bisect report'.",
                    file=sys.stderr,
                )
                sys.exit(1)
            crashed_val = str(args.crashed).strip().lower()
            if crashed_val not in ("true", "1", "yes", "false", "0", "no"):
                print(
                    f"Error: invalid --crashed value {args.crashed!r}; expected true or false.",
                    file=sys.stderr,
                )
                sys.exit(1)
            crashed = crashed_val in ("true", "1", "yes")

            # Load saved session
            session = _load_bisect_session(db, mgr)
            if not session:
                print("Error: no active bisection session. Run 'bisect start' first.", file=sys.stderr)
                sys.exit(1)

            status_msg = session.report_crash(crashed)
            print(f"Result: {status_msg}", file=sys.stderr)

            if session.is_done():
                culprit_ids = set(session._changes)
                culprits = [session.get_mod_name(m) for m in culprit_ids]
                # Restore original state BUT keep culprits disabled
                for mod_id, enabled in session.original_state.items():
                    if mod_id in culprit_ids:
                        mgr.set_enabled(mod_id, False)
                    else:
                        mgr.set_enabled(mod_id, enabled)
                errors = _run_apply_worker(game_dir, vanilla_dir, db_path)
                if errors:
                    print("Bisect final apply failed; session preserved.", file=sys.stderr)
                    sys.exit(1)
                _clear_bisect_session(db)
                print(json.dumps({
                    "phase": "done",
                    "culprits": culprits,
                    "rounds": session.round_number,
                }))
            else:
                # Apply next config
                config = session.start_round()
                for mod_id, enabled in config.items():
                    mgr.set_enabled(mod_id, enabled)
                errors = _run_apply_worker(game_dir, vanilla_dir, db_path)
                if errors:
                    print("Bisect round apply failed; previous session preserved.", file=sys.stderr)
                    sys.exit(1)
                _save_bisect_session(db, session)
                testing = [session.get_mod_name(m) for m in session.current_group]
                print(json.dumps({
                    "phase": session.phase,
                    "round": session.round_number,
                    "testing": testing,
                    "testing_count": len(testing),
                    "status": status_msg,
                }))
    finally:
        db.close()


def _save_bisect_session(db, session):
    data = json.dumps({
        "changes": session._changes,
        "n": session._n,
        "partition_index": session._partition_index,
        "testing_complement": session._testing_complement,
        "test_set": session._test_set,
        "current_group": session.current_group,
        "round_number": session.round_number,
        "history": session.history,
        "phase": session.phase,
        "all_ids": session.all_ids,
        "original_state": {int(k): v for k, v in session.original_state.items()},
    })
    db.connection.execute(
        "CREATE TABLE IF NOT EXISTS ddmin_progress (id INTEGER PRIMARY KEY, data TEXT)")
    db.connection.execute(
        "INSERT OR REPLACE INTO ddmin_progress (id, data) VALUES (1, ?)", (data,))
    db.connection.commit()


def _load_bisect_session(db, mgr):
    from cdumm.engine.binary_search import DeltaDebugSession
    try:
        row = db.connection.execute(
            "SELECT data FROM ddmin_progress WHERE id = 1").fetchone()
        if not row:
            return None
        saved = json.loads(row[0])
        session = DeltaDebugSession(mgr)
        session._changes = saved["changes"]
        session._n = saved["n"]
        session._partition_index = saved["partition_index"]
        session._testing_complement = saved["testing_complement"]
        session.round_number = saved["round_number"]
        session.history = saved["history"]
        session.phase = saved["phase"]
        session.all_ids = saved["all_ids"]
        # JSON dict keys are always strings — convert back to int
        session.original_state = {int(k): v for k, v in saved["original_state"].items()}
        # Restore _test_set and current_group (critical for report_crash)
        if "test_set" in saved:
            session._test_set = saved["test_set"]
            session.current_group = saved.get("current_group", list(session._test_set))
        else:
            # Recompute from algorithm state (backward compat)
            partitions = session._split(session._changes, session._n)
            if session._partition_index < len(partitions):
                if not session._testing_complement:
                    session._test_set = partitions[session._partition_index]
                else:
                    session._test_set = [
                        mid for mid in session._changes
                        if mid not in partitions[session._partition_index]
                    ]
            else:
                session._test_set = list(session._changes)
            session.current_group = list(session._test_set)
        return session
    except Exception:
        return None


def _clear_bisect_session(db):
    try:
        db.connection.execute("DELETE FROM ddmin_progress WHERE id = 1")
        db.connection.commit()
    except Exception:
        pass


def main():
    return fork_policy.run_cli(_main)


def _main():
    _attach_console()
    _setup_logging()

    parser = argparse.ArgumentParser(
        prog="cdumm",
        description="CDUMM command-line interface for external tool integration.",
    )
    sub = parser.add_subparsers(dest="command")

    # list-mods
    p_list = sub.add_parser("list-mods", help="List mods")
    p_list.add_argument("--json", action="store_true", help="Output as JSON")
    p_list.add_argument("--status", action="store_true", help="Include game file status (active/not applied)")
    p_list.add_argument("--type", default=None, help="Filter by mod_type (paz, asi)")
    p_list.add_argument("--game-dir", default=None, help="Game directory override")

    # set-enabled
    p_set = sub.add_parser("set-enabled", help="Enable or disable a mod")
    p_set.add_argument("--mod-id", type=int, required=True, help="Mod ID")
    p_set.add_argument("--enabled", required=True, help="true or false")
    p_set.add_argument("--game-dir", default=None, help="Game directory override")

    # apply
    p_apply = sub.add_parser("apply", help="Apply current mod state to game files")
    p_apply.add_argument("--game-dir", default=None, help="Game directory override")

    # launch-game (GitHub #63: handheld one-shot)
    p_launch = sub.add_parser(
        "launch-game",
        help="Apply enabled mods then launch Crimson Desert (fail-fast on apply error)")
    p_launch.add_argument("--game-dir", default=None, help="Game directory override")
    p_launch.add_argument(
        "--force", action="store_true",
        help="Launch even when Steam's Launch Options on macOS can't start "
             "the game (they run a CDUMM launch.sh that isn't there, or hold "
             "CDUMM's old DYLD_INSERT_LIBRARIES line)")

    # cleanup-duplicates
    p_dedup = sub.add_parser(
        "cleanup-duplicates",
        help="Merge & remove duplicate mod rows (e.g. after a batch re-import)")
    p_dedup.add_argument("--dry-run", action="store_true",
                          help="Print the plan without modifying the DB")
    p_dedup.add_argument("--game-dir", default=None,
                          help="Game directory override")

    # bisect
    p_bisect = sub.add_parser("bisect", help="Binary search for problem mod")
    p_bisect.add_argument("action", choices=["start", "report"], help="start or report")
    p_bisect.add_argument("--mod-ids", default=None, help="Comma-separated mod IDs to test (optional)")
    p_bisect.add_argument("--crashed", default=None, help="true/false — did the game crash?")
    p_bisect.add_argument("--game-dir", default=None, help="Game directory override")

    args = parser.parse_args()

    if args.command == "list-mods":
        cmd_list_mods(args)
    elif args.command == "set-enabled":
        cmd_set_enabled(args)
    elif args.command == "apply":
        cmd_apply(args)
    elif args.command == "launch-game":
        cmd_launch_game(args)
    elif args.command == "bisect":
        cmd_bisect(args)
    elif args.command == "cleanup-duplicates":
        cmd_cleanup_duplicates(args)
    else:
        parser.print_help()
        sys.exit(1)


if __name__ == "__main__":
    main()
