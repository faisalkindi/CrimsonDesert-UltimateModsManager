import atexit
import faulthandler
import os
import shutil
import sys
import logging
import threading
from pathlib import Path
from logging.handlers import RotatingFileHandler

from cdumm.platform import (
    IS_LINUX, IS_MACOS, IS_WINDOWS, app_data_dir, dont_wait_for_wmi)

dont_wait_for_wmi()             # before anything that asks for the version

APP_DATA_DIR = app_data_dir()


def _preserve_prior_crash_trace(trace_path: Path) -> None:
    """Move a previous session's crash trace aside before it is truncated.

    faulthandler keeps ``trace_path`` open for the whole session and
    rewrites it at fault time, so opening it ``"w"`` at startup wipes
    whatever the PREVIOUS session's fatal fault recorded. Without this
    rename the "CRASH TRACE (previous session)" bug-report section could
    never fire for a real hard crash: the relaunch destroyed the evidence
    before the user could generate a report. Move any non-empty prior
    trace to ``<name>.prev<suffix>`` so it survives into the next session,
    where the user actually clicks "generate bug report".

    Best-effort: never raises, so a locked or unwritable file can't block
    boot. ``os.replace`` overwrites an older ``.prev`` copy, so we always
    keep the most recent previous session's trace.
    """
    try:
        if not (trace_path.is_file() and trace_path.stat().st_size > 0):
            return
        prev = trace_path.with_name(
            trace_path.stem + ".prev" + trace_path.suffix)
        try:
            os.replace(trace_path, prev)
        except OSError:
            # The rename fails outright (WinError 32) while ANY process
            # still holds the file open — a hung prior instance whose
            # faulthandler handle never closed, or an AV scanner mid-scan.
            # Windows share semantics still let the caller's open("w")
            # truncate it, so swallowing this would destroy the trace
            # anyway — exactly the crash we most need the trace for. Copy
            # the bytes out instead, so it survives even when it can't be
            # moved.
            shutil.copyfile(trace_path, prev)
    except Exception:
        pass


_fault_log = None


def _enable_faulthandler(app_data: Path | None = None) -> None:
    """Enable C-level fault dumping for the primary GUI process.

    Kept out of module import time so ``--worker`` subprocesses, CLI
    invocations, and duplicate GUI launches never truncate or overwrite
    the active GUI session's ``crash_trace.txt`` (or its ``.prev`` copy).
    """
    global _fault_log
    if _fault_log is not None:
        return
    target_dir = app_data or APP_DATA_DIR
    try:
        target_dir.mkdir(parents=True, exist_ok=True)
        trace_path = target_dir / "crash_trace.txt"
        _preserve_prior_crash_trace(trace_path)
        _fault_log = open(trace_path, "w")  # noqa: SIM115
        faulthandler.enable(file=_fault_log)
    except Exception:
        try:
            import tempfile as _tempfile
            _tmp_trace = Path(_tempfile.gettempdir()) / "cdumm_crash_trace.txt"
            _preserve_prior_crash_trace(_tmp_trace)
            _fault_log = open(_tmp_trace, "w")  # noqa: SIM115
            faulthandler.enable(file=_fault_log)
        except Exception:
            try:
                faulthandler.enable(file=sys.stderr)
            except Exception:
                pass  # give up on faulthandler; process still boots


def _emergency_crash_dump(exc: BaseException) -> None:
    """Last-resort crash writer for failures BEFORE logging is wired.

    Domolinixd1000 reports CDUMM.exe closes within 2-3 seconds with no
    bug report possible. This path fires when main() raises before the
    excepthook is installed, writing a plain-text traceback to
    %LOCALAPPDATA%\\cdumm\\crash-pre-qt.log (or %TEMP% as fallback) so
    the user has something to paste.

    Skips ``SystemExit`` (clean exit, including normal close) and
    ``KeyboardInterrupt`` (Ctrl+C) — those are NOT crashes. Bug from
    Faisal 2026-04-27: every normal exit was leaving a misleading
    `Traceback ... SystemExit: 0` file that users (and the bug-report
    tool) interpreted as a crash. Phantom bug reports followed.
    """
    if isinstance(exc, (SystemExit, KeyboardInterrupt)):
        return
    import traceback
    tb = traceback.format_exception(type(exc), exc, exc.__traceback__)
    payload = "".join(tb)
    for target in (
            APP_DATA_DIR / "crash-pre-qt.log",
            Path(os.environ.get("TEMP", ".")) / "cdumm-crash-pre-qt.log"):
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(payload, encoding="utf-8")
            return
        except Exception:
            continue

_lock_fh = None


def _is_pid_alive(pid: int) -> bool:
    """Return True if a process with the given PID exists and is
    not a zombie. Defensive against psutil import failures.

    CDUMM never writes PID <= 0 to its lock file — real Windows
    PIDs are >= 4 (System Idle is 0, System is 4, then user
    processes). Treat any PID we'd never legitimately write as
    not-alive so a corrupt lock file with "0" doesn't pin CDUMM
    on the System Idle Process forever (psutil.pid_exists(0)
    returns True on Windows). Round-8 systematic-debugging.
    """
    if pid <= 4:
        return False
    try:
        import psutil
        return psutil.pid_exists(pid)
    except Exception:
        return False  # Fail-open: treat unknown as dead so we recover


def try_acquire_gui_lock(app_data: Path) -> tuple[bool, str]:
    """Attempt to acquire CDUMM's single-instance GUI lock.

    Reads any existing ``.gui_lock`` file. If it contains a PID of a
    LIVE process, refuses (returns ``(False, 'another_running')``).
    If the PID is dead, empty, or unparseable, treats the lock file
    as stale and clears it before re-acquiring.

    Returns:
        (acquired, reason) where reason is one of:
          ``'fresh'``                — first acquisition, no prior file
          ``'stale_pid_replaced'``   — stale lock cleared and re-taken
          ``'another_running'``      — live PID found, refused
          ``'io_error'``             — couldn't open / lock the file
                                       (permissions, AV interference)
    """
    global _lock_fh
    from cdumm import _gui_lock_handle
    lock_path = app_data / ".gui_lock"
    app_data.mkdir(parents=True, exist_ok=True)

    # Inspect any prior lock to determine if it's stale.
    stale = False
    fresh = not lock_path.exists()
    if lock_path.exists():
        try:
            content = lock_path.read_text(encoding="utf-8").strip()
            if not content:
                stale = True
            else:
                try:
                    prior_pid = int(content)
                    stale = not _is_pid_alive(prior_pid)
                except ValueError:
                    stale = True  # garbage / corrupt content
        except OSError:
            stale = False  # treat read failure as conservative

    # Open in append mode for the lock attempt: "w" would TRUNCATE the
    # live instance's PID out of the file before we know whether the
    # lock is even free, corrupting the stale-detection of every later
    # launch. The file is only truncated (and the new PID written)
    # AFTER the lock is acquired.
    try:
        if IS_WINDOWS:
            import msvcrt
            _lock_fh = open(lock_path, "a", encoding="utf-8")
            # Lock byte 0, the same region every instance locks. Append
            # mode positions at EOF, so seek explicitly first.
            _lock_fh.seek(0)
            try:
                msvcrt.locking(_lock_fh.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                # Another process has byte 1 of this file locked.
                # Distinguish stale (PID dead) from real (PID alive).
                _lock_fh.close()
                _lock_fh = None
                return (False, "another_running" if not stale else "io_error")
            _lock_fh.seek(0)
            _lock_fh.truncate()
            _lock_fh.write(str(os.getpid()))
            _lock_fh.flush()
            _gui_lock_handle.fh = _lock_fh
            atexit.register(lambda: _lock_fh.close() if _lock_fh else None)
        else:
            import fcntl
            _lock_fh = open(lock_path, "a", encoding="utf-8")
            try:
                fcntl.flock(_lock_fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                _lock_fh.close()
                _lock_fh = None
                return (False, "another_running" if not stale else "io_error")
            _lock_fh.seek(0)
            _lock_fh.truncate()
            _lock_fh.write(str(os.getpid()))
            _lock_fh.flush()
            _gui_lock_handle.fh = _lock_fh
            atexit.register(lambda: _lock_fh.close() if _lock_fh else None)
    except (OSError, ImportError):
        # Couldn't open the file at all (permissions, AV, missing
        # platform module). Different from "another instance".
        _lock_fh = None
        return (False, "io_error")

    if fresh:
        return (True, "fresh")
    if stale:
        return (True, "stale_pid_replaced")
    return (True, "fresh")  # No prior file by the time we got here


def release_gui_lock() -> None:
    """Release the single-instance GUI lock if held by this process.

    Called before spawning a replacement process in ``restart_app()`` so
    the relaunched instance does not collide with our lock and exit as a
    duplicate.
    """
    global _lock_fh
    from cdumm import _gui_lock_handle
    # The exe runs this file as __main__, so the caller may hold a second
    # copy of this module whose _lock_fh is None; the shared handle is the
    # real one.
    fh = _lock_fh or _gui_lock_handle.fh
    _lock_fh = None
    _gui_lock_handle.fh = None
    if fh is None:
        return
    try:
        if IS_WINDOWS:
            import msvcrt
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        else:
            import fcntl
            try:
                fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        fh.close()
    except OSError:
        pass


def setup_logging(app_data: Path) -> None:
    app_data.mkdir(parents=True, exist_ok=True)
    log_file = app_data / "cdumm.log"

    root_logger = logging.getLogger()
    root_logger.setLevel(logging.DEBUG)

    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")

    try:
        file_handler = RotatingFileHandler(
            log_file, maxBytes=10 * 1024 * 1024, backupCount=1,
            encoding="utf-8", delay=True,
        )
        # Override rotation to handle locked files on Windows
        _orig_rotate = file_handler.doRollover
        def _safe_rollover():
            try:
                _orig_rotate()
            except OSError:
                pass  # file locked by another process — skip rotation
        file_handler.doRollover = _safe_rollover
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(fmt)
        root_logger.addHandler(file_handler)
    except OSError:
        pass  # log file locked by another CDUMM instance — skip file logging

    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(logging.INFO)
    console_handler.setFormatter(fmt)
    root_logger.addHandler(console_handler)


def _flush_logs():
    for handler in logging.getLogger().handlers:
        try:
            handler.flush()
        except Exception:
            pass


def _global_exception_handler(exc_type, exc_value, exc_tb):
    logger = logging.getLogger("CRASH")
    logger.critical("Unhandled exception", exc_info=(exc_type, exc_value, exc_tb))
    _flush_logs()
    sys.__excepthook__(exc_type, exc_value, exc_tb)


def _thread_exception_handler(args):
    logger = logging.getLogger("CRASH")
    logger.critical(
        "Unhandled exception in thread %s",
        args.thread.name if args.thread else "unknown",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )
    _flush_logs()


def main() -> int:
    setup_logging(APP_DATA_DIR)
    sys.excepthook = _global_exception_handler
    threading.excepthook = _thread_exception_handler

    logger = logging.getLogger(__name__)
    logger.info("Starting Crimson Desert Ultimate Mods Manager")

    # Started by the version this one replaces, which waits to hear of it.
    # Taken out of the arguments, or "Restart now" would pass it on.
    from cdumm.engine import self_update
    updated = self_update.UPDATED in sys.argv
    if updated:
        sys.argv.remove(self_update.UPDATED)

    # Sweep stale extraction workspaces left over from prior runs that
    # crashed or were force-killed before atexit fired. Scoped strictly
    # to cdumm_* prefixes — never touches other apps' temp dirs. On
    # HDD-backed machines with a large %TEMP%, the sweep can take
    # several seconds of dir-stating — run on a background thread so
    # splash paints immediately. B3.
    try:
        from cdumm.engine.temp_workspace import sweep_stale
        import threading as _threading

        def _bg_sweep() -> None:
            try:
                sweep_stale(max_age_hours=48)
            except Exception as _e:
                logger.debug("temp_workspace bg sweep error: %s", _e)

        _sweep_thread = _threading.Thread(
            target=_bg_sweep, name="cdumm-temp-sweep", daemon=True)
        _sweep_thread.start()
    except Exception as e:
        logger.debug("temp_workspace startup sweep skipped: %s", e)

    # Single instance check — prevent two GUI windows
    global _lock_fh
    acquired, reason = try_acquire_gui_lock(APP_DATA_DIR)
    if acquired:
        if reason == "stale_pid_replaced":
            logger.info(
                "GUI lock had stale PID — previous CDUMM exited "
                "without cleanup. Acquired fresh lock.")
    else:
        # Could not acquire — another instance running, or
        # filesystem refused the open. Bring existing window to
        # front if reason is 'another_running', otherwise exit
        # silently with a logged error.
        if reason == "another_running":
            logger.info("Another CDUMM instance is already running, exiting")
            if updated:  # the user was quicker: that one is the new version
                self_update.say_up()
            if IS_WINDOWS:
                import ctypes
                from cdumm import __version__
                hwnd = ctypes.windll.user32.FindWindowW(None, f"CDUMM v{__version__}")
                if hwnd:
                    ctypes.windll.user32.ShowWindow(hwnd, 9)  # SW_RESTORE
                ctypes.windll.user32.SetForegroundWindow(hwnd)
            # On macOS / Linux there's no equivalent quick-front API
            # without an Apple Events / X11 helper — the second
            # instance just exits silently and leaves the user to
            # Cmd+Tab to the running window themselves.
        else:
            logger.error(
                "Could not acquire GUI lock (reason=%s). The "
                "lock file at %s may have wrong permissions, or "
                "an antivirus is holding it open. Try deleting "
                "%s and re-launching.",
                reason, APP_DATA_DIR / ".gui_lock",
                APP_DATA_DIR / ".gui_lock")
        return 0

    # Lock acquired: this is the sole primary GUI instance, so it is now
    # safe to rotate and open crash_trace.txt for faulthandler.
    _enable_faulthandler(APP_DATA_DIR)

    # Initialize i18n (English default, reloads with user preference after DB is ready)
    from cdumm.i18n import load as load_i18n
    load_i18n("en")

    # Set AppUserModelID so Windows taskbar shows our icon, not Python's.
    # No-op on macOS / Linux — the AUMID concept doesn't exist outside
    # the Windows shell. macOS uses CFBundleIdentifier from Info.plist
    # (set when we build the .app); Linux uses .desktop StartupWMClass.
    if IS_WINDOWS:
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(
                "kindiboy.cdumm.modmanager.3")
        except Exception:
            pass

    # Reduce GIL switch interval from 5ms to 0.5ms so the GUI thread
    # gets more frequent time slices during worker Python execution.
    sys.setswitchinterval(0.0005)

    # Interface zoom (accessibility): apply the saved UI scale before the
    # QApplication is constructed — Qt only reads QT_SCALE_FACTOR at that
    # point. Stored in a sidecar file so we don't need the SQLite config
    # this early in startup. An explicit user env override wins.
    try:
        from cdumm.gui.ui_scale import read_ui_scale
        _ui_scale = read_ui_scale()
        if _ui_scale != "1.0" and not os.environ.get("QT_SCALE_FACTOR"):
            os.environ["QT_SCALE_FACTOR"] = _ui_scale
    except Exception:
        pass

    # Minimal import for QApplication — everything else is lazy
    from PySide6.QtWidgets import QApplication
    from PySide6.QtGui import QGuiApplication
    app = QApplication(sys.argv)
    if updated:  # unpacked, and its libraries load
        self_update.say_up()
    # Fix PySide6 6.7+ Win11 style causing double borders on menus/shadows
    app.setStyle("fusion")
    app.setApplicationName("Crimson Desert Ultimate Mods Manager")

    # Wayland: bind this process to ``cdumm.desktop`` so the
    # compositor uses its ``Icon=`` field for both the window
    # decoration and the taskbar entry. Without this, the
    # ``setWindowIcon`` call below has no visible effect on Wayland —
    # the compositor ignores client-set icons and reverts to the
    # default app icon shortly after the window first appears
    # (reported by RoGreat on a Sway + Nix-packaged setup, PR #123).
    # Also fixes the "no icon in the taskbar after hide-on-launch"
    # case: Wayland matches the iconified app to ``cdumm.desktop``
    # via the app_id this call sets.
    #
    # The launcher (``scripts/cdumm-linux-native.sh``) installs the
    # corresponding ``cdumm.desktop`` and PNG icon under
    # ``$XDG_DATA_HOME`` on first run. X11 picks the same name up via
    # ``StartupWMClass`` in that file.
    if IS_LINUX:
        QGuiApplication.setDesktopFileName("cdumm")

    # Windows/Linux need an explicit Qt icon. On macOS, leave the Dock icon
    # under CFBundleIconFile control; setting the raw PNG here overrides the
    # native .icns and makes the Dock tile render larger than neighboring apps.
    from cdumm.gui.app_icon import apply_application_icon
    apply_application_icon(app)

    # Load Oxanium font
    from PySide6.QtGui import QFontDatabase
    font_path = None
    if getattr(sys, 'frozen', False):
        font_path = Path(sys._MEIPASS) / "assets" / "fonts" / "Oxanium-VariableFont_wght.ttf"
    else:
        font_path = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "Oxanium-VariableFont_wght.ttf"
    if font_path and font_path.exists():
        font_id = QFontDatabase.addApplicationFont(str(font_path))
        if font_id >= 0:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                from qfluentwidgets import setFontFamilies
                setFontFamilies([families[0], "Segoe UI"])

    from cdumm.gui import fluent_speed
    fluent_speed.start()

    # Set Fluent theme (default light, may be overridden by welcome wizard or saved pref)
    from qfluentwidgets import setTheme, Theme, setThemeColor
    setTheme(Theme.LIGHT)
    setThemeColor("#2878D0")

    # The look: today's, unless the game's was chosen in the settings
    from cdumm.gui import look
    look.start()

    # First-time welcome wizard: language, theme, and game folder
    # Uses its own marker file — independent of game_dir.txt which auto-detect writes
    _wizard_done_file = APP_DATA_DIR / ".wizard_done"
    _first_launch = not _wizard_done_file.exists()
    _wizard_lang = "en"
    _wizard_theme = "light"
    _wizard_game_dir = None
    if _first_launch:
        from PySide6.QtWidgets import QDialog

        from cdumm.gui.welcome_wizard import WelcomeWizard
        wizard = WelcomeWizard()
        if wizard.exec() != QDialog.DialogCode.Accepted:
            # Closed via ALT+F4, the taskbar close command or Escape
            # before finishing (#442) — exit instead of launching the
            # main window with unset language/theme/game folder. The
            # wizard will show again next launch since .wizard_done
            # is only written below, after a completed run.
            return 0
        _wizard_lang = wizard.chosen_language
        _wizard_theme = wizard.chosen_theme
        _wizard_game_dir = wizard.game_directory
        if _wizard_theme == "dark":
            setTheme(Theme.DARK)
        load_i18n(_wizard_lang)
        # Mark wizard as completed so it doesn't show again
        _wizard_done_file.write_text("done", encoding="utf-8")
        logger.info("Welcome wizard: lang=%s, theme=%s, game=%s",
                     _wizard_lang, _wizard_theme, _wizard_game_dir)

    # Show splash immediately before heavy imports
    from cdumm.gui.splash import show_splash
    splash = show_splash()
    app.processEvents()

    # Now do heavy imports
    splash.showMessage("  Loading database...", 0x0081)  # AlignLeft | AlignBottom
    app.processEvents()

    from cdumm.storage.database import Database
    from cdumm.storage.config import Config

    # Find game directory first — DB lives in CDMods/ inside game dir
    from cdumm.storage.config import Config as _TmpConfig

    # Persistent game_dir pointer in AppData (survives CDMods deletion)
    _game_dir_file = APP_DATA_DIR / "game_dir.txt"

    # Check for existing DB in AppData (pre-v1.7 installs)
    old_appdata_db = APP_DATA_DIR / "cdumm.db"
    old_cdmm_db = Path.home() / "AppData" / "Local" / "cdmm" / "cdumm.db"

    # Try to find game_dir: wizard result first, then pointer file, then old DBs, then auto-detect
    from cdumm.storage.game_finder import (
        find_game_directories, resolve_game_directory, validate_game_directory,
    )
    game_dir = None

    # Method 0: Use wizard result (first launch)
    if _wizard_game_dir and validate_game_directory(Path(_wizard_game_dir)):
        # The wizard already canonicalises macOS .app paths to the
        # inner ``packages/`` directory before storing, so this is a
        # straight assignment.
        game_dir = _wizard_game_dir
        logger.info("Game directory from wizard: %s", game_dir)

    # Method 1: Read from persistent pointer file (only if wizard did not pick one)
    if game_dir is None and _game_dir_file.exists():
        try:
            saved = _game_dir_file.read_text(encoding="utf-8").strip()
            if saved and validate_game_directory(Path(saved)):
                # On macOS users running CDUMM in a Windows VM in the
                # past stored the .app path itself; the rest of CDUMM
                # operates on the inner ``packages/`` directory. Walk
                # in via ``resolve_game_directory`` and silently upgrade
                # the pointer file when the canonical path differs so
                # the migration runs once, not every launch.
                resolved = str(resolve_game_directory(Path(saved)) or saved)
                game_dir = resolved
                if resolved != saved:
                    logger.info(
                        "Game directory from pointer (upgraded): %s -> %s",
                        saved, resolved)
                    try:
                        _game_dir_file.write_text(resolved, encoding="utf-8")
                    except Exception:
                        pass
                else:
                    logger.info("Game directory from pointer: %s", game_dir)
            elif saved:
                logger.info("Pointer path no longer valid: %s", saved)
        except Exception:
            pass

    # Method 2: Check old AppData DBs (pre-v1.7 migration)
    if game_dir is None:
        for old_db in [old_appdata_db, old_cdmm_db]:
            if old_db.exists():
                try:
                    tmp_db = Database(old_db)
                    tmp_db.initialize()
                    candidate = _TmpConfig(tmp_db).get("game_directory")
                    tmp_db.close()
                    if candidate and validate_game_directory(Path(candidate)):
                        game_dir = candidate
                except Exception:
                    pass
                if game_dir:
                    break

    # Method 3: Auto-detect if saved path is invalid (game was moved)
    if game_dir is None:
        detected = find_game_directories()
        if len(detected) == 1:
            game_dir = str(detected[0])
            logger.info("Auto-detected moved game: %s", game_dir)

    if game_dir is None:
        # First-run: game directory setup
        splash.close()
        from cdumm.gui.setup_dialog import SetupDialog
        dialog = SetupDialog()
        dialog_result = dialog.exec()
        gd_property = dialog.game_directory
        if dialog_result and gd_property:
            game_dir = str(gd_property)
            logger.info("Game directory configured: %s", game_dir)
        else:
            # Faisal 2026-05-12 GitHub #104 (Ze-del) and #106 (GoGOD7):
            # multiple users reported the wizard accepts a valid path
            # (green "Valid Crimson Desert installation found") then
            # CDUMM exits on OK click. Log which of the two conditions
            # tripped so the next bundle tells me whether the dialog
            # returned Rejected (Qt-side mystery) or game_directory was
            # None (signal-binding race in SetupDialog). Without this
            # split the warning alone cannot tell me where to look.
            logger.warning(
                "No game directory selected, exiting "
                "(dialog_result=%r, game_directory=%r)",
                dialog_result, gd_property)
            return 1
        splash = show_splash()
        app.processEvents()

    game_path = Path(game_dir)
    # DB bootstrap always uses the default CDMods location — the
    # cdmods_path override lives INSIDE this DB, so we cannot read it
    # before the DB is open. Override only affects derivative folders
    # (vanilla / deltas / sources) once the engine is running.
    from cdumm.engine.cdmods_paths import get_cdmods_root
    cdmods_dir = get_cdmods_root(None, game_path)

    # File-system layer: pick the DB path, optionally migrating an
    # AppData backup forward. Kept in a dedicated helper so the
    # "is this DB fresh?" decision can be tested without Qt / SQLite
    # open paths. See ``cdumm.storage.db_bootstrap``.
    from cdumm.storage.db_bootstrap import resolve_db_path
    bootstrap = resolve_db_path(cdmods_dir, APP_DATA_DIR)
    new_db = bootstrap.db_path

    db = Database(new_db)
    db.initialize()
    logger.info("Database initialized at %s", db.db_path)

    config = Config(db)

    # Save welcome wizard choices (first launch only)
    if _first_launch and _wizard_lang != "en":
        config.set("language", _wizard_lang)
    if _first_launch and _wizard_theme != "light":
        config.set("theme", _wizard_theme)

    # Reload i18n with user's language preference (skip if wizard already set it)
    user_lang = config.get("language") or "en"
    if user_lang != "en" and not _first_launch:
        load_i18n(user_lang)

    # Apply saved theme preference (skip if wizard already set it)
    if not _first_launch:
        saved_theme = config.get("theme") or "light"
        if saved_theme == "auto":
            from qfluentwidgets import setTheme, Theme
            setTheme(Theme.AUTO)
        elif saved_theme == "dark":
            from qfluentwidgets import setTheme, Theme
            setTheme(Theme.DARK)

    # Apply saved accent colour (overrides the default set at startup).
    _saved_accent = config.get("accent_color")
    if _saved_accent:
        try:
            from qfluentwidgets import setThemeColor
            setThemeColor(_saved_accent)
        except Exception:
            pass

    look.use_game(Path(game_dir))

    # Set RTL layout direction for Arabic/Hebrew/etc.
    from cdumm.i18n import is_rtl
    if is_rtl():
        from PySide6.QtCore import Qt
        app.setLayoutDirection(Qt.LayoutDirection.RightToLeft)

    # Ensure game_dir is saved in the new DB and pointer file
    if config.get("game_directory") != game_dir:
        config.set("game_directory", game_dir)
    try:
        _game_dir_file.parent.mkdir(parents=True, exist_ok=True)
        _game_dir_file.write_text(game_dir, encoding="utf-8")
    except Exception:
        pass

    splash.showMessage("  Loading game schemas...", 0x0081)
    app.processEvents()

    # Bug B (Nexus 2026-05-03): users report startup hangs with the
    # exe alive in Task Manager. Without log breadcrumbs we cannot
    # tell which step blocked. Log INFO before each heavy step so the
    # user's cdumm.log shows exactly where startup stopped.
    logger.info("Startup: loading game schemas")
    # Load semantic schemas eagerly so they're available for all operations
    try:
        from cdumm.semantic.parser import init_schemas
        schema_count = init_schemas()
        logger.info("Semantic schemas: %d tables loaded", schema_count)
    except Exception as e:
        # Was logger.debug — bumped to warning so silent schema-load
        # failures surface in default logs (Rank 1 hypothesis for the
        # Pr0nt / gabagoolboi47 launch crash).
        logger.warning("Semantic schemas unavailable: %s", e)

    splash.showMessage("  Checking game state...", 0x0081)
    app.processEvents()

    # Run heavy startup checks DURING splash (before UI shows)
    # so the window is responsive immediately when it appears.
    from cdumm.engine.snapshot_manager import SnapshotManager
    snapshot = SnapshotManager(db)

    startup_context = {"stale": False, "has_snapshot": snapshot.has_snapshot()}

    if startup_context["has_snapshot"]:
        splash.showMessage("  Verifying game files...", 0x0081)
        app.processEvents()

        # F2: one-time fingerprint backfill for installs that
        # predate the stable-fingerprint fix. No-ops after first
        # successful run. Must run BEFORE the stale-check below so
        # the comparison uses the new-algorithm values on both sides.
        from cdumm.engine.version_detector import (
            backfill_stored_fingerprints, detect_game_version,
        )
        # Bug B breadcrumb: AV scanning the game .exe can block this
        # call for tens of seconds; log so we can tell from logs that
        # we got here.
        logger.info("Startup: backfilling fingerprints")
        backfill_stored_fingerprints(db, game_path)

        # Check game version fingerprint (fast — just reads a config value)
        current_fp = detect_game_version(game_path)
        stored_fp = config.get("game_version_fingerprint")
        if stored_fp and current_fp and stored_fp != current_fp:
            startup_context["game_updated"] = True

    splash.showMessage("  Building UI...", 0x0081)
    app.processEvents()

    # Bug B breadcrumb: CdummWindow constructor is heavy (loads icons,
    # initializes pages, scans mods). Hangs here would otherwise show
    # only "Building UI..." in the splash with no log evidence.
    logger.info("Startup: building main window")
    from cdumm.gui.fluent_window import CdummWindow
    window = CdummWindow(db=db, game_dir=game_path, app_data_dir=APP_DATA_DIR,
                         startup_context=startup_context)
    logger.info("Startup: main window constructed; showing")
    window.show()
    splash.finish(window)
    # Bring the window to the foreground. Windows won't auto-raise a window
    # spawned from an already-focused terminal, so without this it can open
    # hidden behind other windows and look like it never launched.
    window.raise_()
    window.activateWindow()

    # The version before this one, and what an update that was cut off left
    # (#170). Only now that this one has its window: until then the old one
    # is the way back. In the background, as it may need a while to end.
    threading.Thread(target=self_update.tidy, name="cdumm-update-tidy",
                     daemon=True).start()

    # ── Frame stall profiler ─────────────────────────────────────────
    # Fires a 16ms timer and logs whenever the main thread stalls > 50ms.
    # Writes to frame_stalls.log so we can see EXACTLY what blocks the UI.
    import time as _time
    from PySide6.QtCore import QTimer as _QT

    _stall_log_path = APP_DATA_DIR / "frame_stalls.log"
    _stall_fh = None
    try:
        _stall_fh = open(_stall_log_path, "w", encoding="utf-8")  # noqa: SIM115
        _stall_fh.write("Frame stall profiler started\n")
        _stall_fh.flush()
    except OSError as _stall_err:
        logger.debug("Could not open frame_stalls.log (%s); profiler disabled", _stall_err)
        if _stall_fh is not None:
            try:
                _stall_fh.close()
            except OSError:
                pass
            _stall_fh = None

    if _stall_fh is not None:
        _last_tick = [_time.perf_counter()]
        _stall_count = [0]

        def _frame_tick():
            now = _time.perf_counter()
            dt_ms = (now - _last_tick[0]) * 1000
            _last_tick[0] = now
            if dt_ms > 50:  # >50ms = dropped frames
                _stall_count[0] += 1
                try:
                    _stall_fh.write(
                        f"STALL {_stall_count[0]}: {dt_ms:.0f}ms at "
                        f"{_time.strftime('%H:%M:%S')}\n")
                    _stall_fh.flush()
                except OSError:
                    _frame_timer.stop()

        _frame_timer = _QT()
        _frame_timer.setInterval(16)
        _frame_timer.timeout.connect(_frame_tick)
        _frame_timer.start()
        atexit.register(lambda: _stall_fh.close() if not _stall_fh.closed else None)

    code = app.exec()
    if getattr(window, "install_update", False):
        _install_update()
    return code


def _install_update() -> None:
    """The window is closed: give the new version this program's place. When
    that fails, say so and open this one again."""
    from PySide6.QtWidgets import QMessageBox

    from cdumm.engine import self_update
    from cdumm.i18n import tr
    release_gui_lock()  # or the new one would end at once
    try:
        self_update.put_in_place()
        return
    except self_update.NotBack as e:
        text = tr("update.not_back", file=str(e.old), name=e.name)
        again = False
    except self_update.UpdateError:
        text = tr("update.not_installed_mac" if IS_MACOS
                  else "update.not_installed")
        again = True
    QMessageBox.warning(None, tr("update.not_installed_title"), text)
    if again:
        try:
            self_update.start()
        except OSError:
            logging.getLogger(__name__).exception("CDUMM wasn't opened again")


if __name__ == "__main__":
    try:
        # Worker subprocess mode: headless, no GUI, JSON output on stdout
        if len(sys.argv) > 1 and sys.argv[1] == "--worker":
            from cdumm.worker_process import worker_main
            worker_main(sys.argv[2:])
        # CLI mode: if first arg is a known subcommand, skip GUI entirely
        elif len(sys.argv) > 1 and sys.argv[1] in {"list-mods", "set-enabled", "apply", "bisect", "cleanup-duplicates", "launch-game"}:
            from cdumm.cli import main as cli_main
            cli_main()
        # nxm:// URL handler — Windows fires this when the user clicks
        # "Mod Manager Download" on a registered Nexus page. Drop the
        # URL into a pending-queue file, then fall through to main()
        # which will either take the single-instance lock (and process
        # the queue) or exit silently (leaving the URL for the already-
        # running instance to pick up via its watcher).
        elif len(sys.argv) > 2 and sys.argv[1] == "--nxm":
            APP_DATA_DIR.mkdir(parents=True, exist_ok=True)
            pending = APP_DATA_DIR / "pending_nxm.txt"
            with open(pending, "a", encoding="utf-8") as f:
                f.write(sys.argv[2] + "\n")
            # Strip the consumed args so main() doesn't see them
            sys.argv = [sys.argv[0]]
            sys.exit(main())
        else:
            sys.exit(main())
    except BaseException as _bootstrap_exc:
        # Everything above went through setup_logging / excepthook; this
        # catches the nasty pre-logging failures (bad DLL load, missing
        # Qt plugin, OS-level I/O) that previously vanished silently.
        _emergency_crash_dump(_bootstrap_exc)
        raise
