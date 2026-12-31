"""Bug report dialog — collects logs, system info, and mod state for diagnostics."""
import logging
import os
import platform
import re
import shutil
import sys
from datetime import datetime
from pathlib import Path

from cdumm.platform import IS_MACOS, IS_WINDOWS

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QHBoxLayout,
    QTextEdit,
)

from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    ComboBox,
    FluentIcon,
    InfoBar,
    InfoBarPosition,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    SubtitleLabel,
)

from cdumm.asi.asi_manager import ASI_LOADER_NAMES
from cdumm.i18n import tr
from cdumm.storage.database import Database

# The scrub lives in issue_link so the link builder and its tests don't need
# Qt; it is imported here so `from cdumm.gui.bug_report import
# scrub_windows_paths` keeps working.
from cdumm.gui.issue_link import (
    CHOOSER_URL,
    SEVERITY_CRASH,
    SEVERITY_KEYS,
    build_issue_url,
    scrub_windows_paths,
)

logger = logging.getLogger(__name__)

from cdumm import __version__ as APP_VERSION


def copy_report_and_open_issue(report: str, severity_index: int,
                               description: str) -> bool:
    """Put the scrubbed report on the clipboard and open the pre-filled form.

    The form opens with its title and description filled and its report box
    empty, for the reporter to paste into. Returns False when no browser could
    be opened; the report is on the clipboard either way.
    """
    QApplication.clipboard().setText(scrub_windows_paths(report))
    url = build_issue_url(severity_index, description)
    return QDesktopServices.openUrl(QUrl(url))


def show_issue_opened(parent, opened: bool) -> None:
    """Tell the reporter what to do next, or where to go if no browser opened."""
    if opened:
        InfoBar.success(
            title=tr("main.copied"),
            content=tr("bug.report_github_ok"),
            duration=10000, position=InfoBarPosition.TOP, parent=parent,
        )
    else:
        InfoBar.warning(
            title=tr("main.error"),
            content=tr("bug.report_github_failed", url=CHOOSER_URL),
            duration=-1, position=InfoBarPosition.TOP, parent=parent,
        )


def _short_python_version() -> str:
    """Strip the compiler-info tail from sys.version."""
    v = sys.version.splitlines()[0]
    # e.g. '3.14.3 (tags/v3.14.3:323c59a, Feb  3 2026, 16:04:56)' -> '3.14.3'
    return v.split(" ", 1)[0]


def _is_admin_windows() -> str:
    """Return 'yes' / 'no' / 'unknown' for Windows administrator privilege."""
    if not IS_WINDOWS:
        return "n/a"
    try:
        import ctypes
        result = ctypes.windll.shell32.IsUserAnAdmin()
        if result == 1:
            return "yes"
        if result == 0:
            return "no"
        return "unknown"
    except Exception:
        return "unknown"


def _detect_game_platform(game_dir: Path | None) -> str:
    """Identify Steam / Xbox (Game Pass) / Epic / standalone from the install path.

    Uses the same heuristics as storage.game_finder (path tokens) plus a check
    for Steam's steam_appid.txt sidecar, and adds Xbox's MicrosoftGame.Config
    marker when present.
    """
    if not game_dir or not game_dir.exists():
        return "unknown"
    try:
        from cdumm.storage.game_finder import (
            is_steam_install, is_epic_install, is_xbox_install)
    except Exception:
        is_steam_install = is_epic_install = is_xbox_install = lambda _p: False
    try:
        if is_steam_install(game_dir):
            return "Steam"
        if is_xbox_install(game_dir):
            return "Xbox (Game Pass / Microsoft Store)"
        if is_epic_install(game_dir):
            return "Epic Games Store"
        # Fallback: sniff well-known files inside the install dir
        for marker in ("steam_api64.dll", "steam_appid.txt"):
            if (game_dir / marker).exists() or (game_dir / "bin64" / marker).exists():
                return "Steam (detected via sidecar)"
        if (game_dir / "MicrosoftGame.Config").exists():
            return "Xbox (Microsoft Store)"
        return "standalone / unknown"
    except Exception:
        return "unknown"


def _duplicate_nexus_links(db: Database) -> list[tuple[int, list[str]]]:
    """Return [(nexus_mod_id, [mod names...]), ...] for IDs used by 2+ PAZ mods."""
    try:
        rows = db.connection.execute(
            "SELECT nexus_mod_id, GROUP_CONCAT(name, '||') "
            "FROM mods "
            "WHERE mod_type='paz' AND nexus_mod_id IS NOT NULL "
            "GROUP BY nexus_mod_id "
            "HAVING COUNT(*) > 1").fetchall()
    except Exception:
        return []
    return [(r[0], (r[1] or "").split("||")) for r in rows]


def _file_level_conflicts(db: Database, enabled_only: bool = True,
                         limit: int = 20) -> list[tuple[str, int, list[str]]]:
    """Return [(file_path, mod_count, [mod names...]), ...] for files touched
    by 2+ (enabled) mods, ordered by overlap count desc."""
    filter_sql = ("AND md.mod_id IN (SELECT id FROM mods WHERE enabled = 1) "
                  if enabled_only else "")
    try:
        rows = db.connection.execute(
            f"SELECT md.file_path, COUNT(DISTINCT md.mod_id) AS n, "
            f"       GROUP_CONCAT(DISTINCT m.name) "
            f"FROM mod_deltas md JOIN mods m ON m.id = md.mod_id "
            f"WHERE 1=1 {filter_sql}"
            f"GROUP BY md.file_path HAVING n > 1 "
            f"ORDER BY n DESC, md.file_path LIMIT ?", (limit,)).fetchall()
    except Exception:
        return []
    out: list[tuple[str, int, list[str]]] = []
    for fp, n, names in rows:
        out.append((fp, n, (names or "").split(",")))
    return out


def _outdated_mods(db: Database, current_hash: str | None) -> list[tuple[int, str, str | None]]:
    """Return [(mod_id, name, mod's stored hash), ...] for mods whose
    game_version_hash differs from the current game's hash."""
    if not current_hash:
        return []
    try:
        rows = db.connection.execute(
            "SELECT id, name, game_version_hash FROM mods "
            "WHERE mod_type='paz' AND enabled=1 AND game_version_hash IS NOT NULL "
            "AND game_version_hash != ?", (current_hash,)).fetchall()
    except Exception:
        return []
    return [(r[0], r[1], r[2]) for r in rows]


def _is_relevant_log_line(ln: str) -> bool:
    """Keep only lines likely useful for diagnostics."""
    if "DEBUG cdumm.semantic.parser" in ln:
        return False
    if " DEBUG " in ln and "cdumm" in ln:
        # Skip all non-semantic DEBUG lines too — usually noisy internals.
        # Exception: DEBUG lines that mention apply/import/revert/snapshot.
        kw = ("apply", "import", "revert", "snapshot", "error", "fail")
        if not any(k in ln.lower() for k in kw):
            return False
    return True


def classify_crash_trace(text: str) -> str:
    """Classify a faulthandler ``crash_trace`` dump.

    Returns one of:

    * ``"empty"``  — nothing was recorded.
    * ``"benign"`` — the ONLY fault recorded is the known Windows splash
      COM warning ``0x8001010d`` (``RPC_E_CANTCALLOUT_ININPUTSYNCCALL``)
      raised inside ``gui/splash.py`` during ``show_splash``. Qt/DWM
      raises this *continuable* exception the first time the frameless,
      translucent splash composits; CDUMM catches it and starts
      normally, but ``faulthandler`` still dumps it. It is NOT a crash
      and must never be surfaced as one, or every bug report headlines a
      phantom "previous session crashed".
    * ``"crash"`` — anything else: a real fault, a benign fault with a
      second fault stacked after it, or an unrecognised dump (fail safe
      toward "crash" so genuine problems are always surfaced).
    """
    if not text or not text.strip():
        return "empty"
    # A hard fault is often reported as "Fatal Python error: ..." — that is
    # never the benign splash case.
    if "Fatal Python error" in text:
        return "crash"
    headers = [ln for ln in text.splitlines()
               if "Windows fatal exception" in ln]
    # Benign is exactly one exception dump. Zero (unknown format) or more
    # than one (a real fault stacked after the splash warning) are not
    # benign.
    if len(headers) != 1:
        return "crash"
    if "0x8001010d" not in headers[0]:
        return "crash"
    # A single 0x8001010d dump is benign only when the crashing frame is
    # the splash. If any other module is implicated, treat it as real.
    if "show_splash" in text and "splash.py" in text:
        return "benign"
    return "crash"


def _format_import_date(d: str | None) -> str:
    if not d:
        return "?"
    # Trim seconds for compactness: '2026-04-16 20:31:32' -> '2026-04-16 20:31'
    return d[:16] if len(d) >= 16 else d


def _render_version(ver: str | None) -> str:
    """Render a stored version string for display.

    Returns '—' for missing, or 'v<stripped>' otherwise. Strips a leading
    'v'/'V' so versions saved as 'v2.5' don't render as 'vv2.5' after the
    formatter prepends its own 'v'.
    """
    if not ver:
        return "—"
    s = ver.strip()
    while s and s[0] in ("v", "V"):
        s = s[1:]
    return f"v{s}" if s else "—"


def _bytes_human(n: int) -> str:
    """Format a byte count as a human-readable string."""
    if n < 1024:
        return f"{n} B"
    if n < 1024 ** 2:
        return f"{n / 1024:.1f} KB"
    if n < 1024 ** 3:
        return f"{n / 1024 ** 2:.1f} MB"
    return f"{n / 1024 ** 3:.2f} GB"


def _folder_stats(path: Path, max_scan_seconds: float = 3.0) -> tuple[int, int]:
    """Return (file_count, total_bytes) of a folder. Bails out after a few
    seconds on huge trees so the bug report never hangs."""
    import time
    if not path or not path.exists() or not path.is_dir():
        return 0, 0
    count = 0
    total = 0
    start = time.monotonic()
    try:
        for f in path.rglob("*"):
            if not f.is_file():
                continue
            count += 1
            try:
                total += f.stat().st_size
            except OSError:
                pass
            if time.monotonic() - start > max_scan_seconds:
                break
    except Exception:
        pass
    return count, total


def _disk_free(path: Path) -> str:
    """Return a human-readable 'free/total' for the disk containing path."""
    try:
        du = shutil.disk_usage(str(path))
        return f"{du.free / 1024 ** 3:.1f} GB free of {du.total / 1024 ** 3:.1f} GB"
    except Exception as e:
        return f"(error: {e})"


def _is_program_files(path: Path) -> bool:
    # Resolve junctions/symlinks first. A path like C:\Program Files
    # (x86)\Steam\steamapps\... can be a junction to the user's
    # Documents folder where write permissions are fine. Bug
    # 2026-05-09 #69 (DemonBigj781). Falls back to the unresolved
    # string if resolve fails (nonexistent path, etc.).
    try:
        s = str(Path(path).resolve(strict=False)).lower()
    except (OSError, ValueError):
        s = str(path).lower()
    return "program files" in s


def _read_compat_flags(exe_path: Path) -> list[str]:
    """Read Windows AppCompatFlags\\Layers for the given exe.

    Per Microsoft docs (learn.microsoft.com), per-user flags live at
    HKCU\\Software\\Microsoft\\Windows NT\\CurrentVersion\\AppCompatFlags\\Layers
    with the full exe path as the value name and flags separated by spaces.
    Per-machine flags mirror this under HKLM. Returns flag list combined
    from both hives, or an empty list when not running on Windows or when
    no flags are set.
    """
    if not IS_WINDOWS:
        return []
    try:
        import winreg
    except Exception:
        return []
    key = r"Software\Microsoft\Windows NT\CurrentVersion\AppCompatFlags\Layers"
    flags: list[str] = []
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, key) as k:
                try:
                    val, _ = winreg.QueryValueEx(k, str(exe_path))
                    if isinstance(val, str):
                        for tok in val.split():
                            if tok and tok not in flags:
                                flags.append(tok)
                except FileNotFoundError:
                    pass
        except FileNotFoundError:
            pass
        except Exception:
            pass
    return flags


def _verify_fast(db: Database, game_dir: Path) -> dict:
    """Size-only verify of snapshot vs current disk. Much faster than the
    full verify (no rehashing). Same-size = assumed unchanged for TL;DR."""
    result = {"total": 0, "vanilla": 0, "modded": 0, "missing": 0}
    try:
        rows = db.connection.execute(
            "SELECT file_path, file_size FROM snapshots").fetchall()
    except Exception:
        return result
    result["total"] = len(rows)
    for fp, snap_size in rows:
        p = game_dir / fp.replace("/", os.sep)
        try:
            if not p.exists():
                result["missing"] += 1
                continue
            if p.stat().st_size != snap_size:
                result["modded"] += 1
            else:
                result["vanilla"] += 1
        except Exception:
            result["missing"] += 1
    return result


def _delta_size_for_mod(mod_id: int, deltas_dir: Path) -> int:
    """Return the total bytes stored under CDMods/deltas/<mod_id>/."""
    d = deltas_dir / str(mod_id)
    if not d.exists() or not d.is_dir():
        return 0
    total = 0
    try:
        for f in d.rglob("*"):
            if f.is_file():
                try:
                    total += f.stat().st_size
                except OSError:
                    pass
    except Exception:
        pass
    return total


def _has_vanilla_backup(file_paths: list[str], vanilla_dir: Path) -> bool:
    """True if at least one of the mod's game files has a vanilla backup."""
    if not vanilla_dir or not vanilla_dir.exists():
        return False
    for fp in file_paths:
        if (vanilla_dir / fp.replace("/", os.sep)).exists():
            return True
    return False


def _resolve_vanilla_backup_display(
    json_source: str | None,
    file_paths: list[str],
    vanilla_dir: Path | None,
) -> str:
    """Render the `vanilla_backup=` value for a mod row in the bug report.

    PAZ mods have rows in `mod_deltas` listing the game files they
    target. For those, "yes" if at least one target has a vanilla
    backup on disk, otherwise "no". JSON-source mount-time mods
    legitimately have zero `mod_deltas` rows (they apply from the
    JSON at apply time, not from pre-computed deltas), so the
    file-paths-based backup check always returned False for them.
    That made the field actively misleading; "n/a (mount-time)" is
    accurate for those.

    Bug from Robhood19 (Nexus, 2026-04-29): user saw `vanilla_backup=no`
    on his JSON mods and assumed his backups were missing. They
    weren't, the field was wrong-shaped for the mount-time case.
    """
    if json_source and not file_paths:
        return "n/a (mount-time)"
    return "yes" if _has_vanilla_backup(
        file_paths, vanilla_dir) else "no"


def _exe_info(exe_path: Path) -> str:
    """Summarize game exe path, size, mtime for quick 'is this the exe you think' check."""
    if not exe_path or not exe_path.exists():
        return f"{exe_path} (MISSING)"
    try:
        st = exe_path.stat()
        size_mb = st.st_size / 1024 ** 2
        mtime = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        return f"{exe_path} ({size_mb:.1f} MB, mtime {mtime})"
    except Exception as e:
        return f"{exe_path} (error: {e})"


# ── Crash-trace parsing / GPU diagnostics ──────────────────────────────

# faulthandler headline prefixes that indicate a *native* fault: the
# crash is in C/C++ code and the Python frames it prints may be unrelated
# to the actual fault. Matched case-insensitively against the first
# non-empty line of the trace.
_NATIVE_CRASH_MARKERS = (
    "windows fatal exception",   # access violation, stack overflow, ...
    "segmentation fault",
    "bus error",
    "illegal instruction",
    "fatal python error: aborted",
)


def _crash_trace_candidates(app_data_dir: Path) -> list[tuple[str, Path]]:
    """Return (label, path) crash-trace sources in priority order.

    The preserved ``crash_trace.prev.txt`` (moved aside by main.py's
    ``_preserve_prior_crash_trace`` at the next startup) is the real
    previous-session trace and comes first. ``crash_trace.txt`` is only
    non-empty when faulthandler dumped *and* the process survived long
    enough to report in the same session — a rare fallback.
    """
    return [
        ("previous session", app_data_dir / "crash_trace.prev.txt"),
        ("this session", app_data_dir / "crash_trace.txt"),
    ]


def _parse_crash_headline(trace_text: str) -> tuple[str, bool]:
    """Extract the crash headline and whether it is a native fault.

    faulthandler writes the fault class on the first line, e.g.
    ``Windows fatal exception: access violation`` or
    ``Fatal Python error: Segmentation fault``. Returns
    ``(headline, is_native)``; ``headline`` is "" if none could be read.
    """
    headline = ""
    for line in trace_text.splitlines():
        s = line.strip()
        if s:
            headline = s
            break
    low = headline.lower()
    is_native = any(m in low for m in _NATIVE_CRASH_MARKERS)
    return headline, is_native


#: How much of a crash trace the report shows.
_TRACE_CHARS = 4000


def _faults(trace_text: str) -> list[str]:
    """The faults of a dump, each with its threads. One session can record
    several, and the harmless splash warning before or after a crash."""
    starts = [m.start() for m in re.finditer(
        r"^(?:Windows fatal exception|Fatal Python error)\b", trace_text,
        re.MULTILINE)]
    return [trace_text[a:b]
            for a, b in zip(starts, [*starts[1:], None])] or [trace_text]


def _last_fault(trace_text: str) -> str:
    """The fault that ended the session: the last one that isn't the
    harmless splash warning."""
    faults = _faults(trace_text)
    return ([f for f in faults if classify_crash_trace(f) != "benign"]
            or faults)[-1]


def _shorten_trace(trace_text: str, most: int = _TRACE_CHARS) -> str:
    """``trace_text``, cut to about ``most`` characters when it is longer.

    What says why it crashed stays: the first line of the fault that ended
    the session and the thread that crashed, from its newest call on, then
    its C stack. Other threads follow as long as they fit. The list of
    loaded modules at the end of a dump goes first; it alone can be longer
    than all the rest."""
    if len(trace_text) <= most:
        return trace_text
    fault = _last_fault(trace_text)
    blocks = [b.strip("\n") for b in re.split(r"\n\s*\n", fault)]
    blocks = [b for b in blocks if b.strip()
              and not b.lstrip().startswith("Extension modules:")]
    if len(blocks) < 2:
        half = most // 2
        return (fault if len(fault) <= most else
                fault[:half] + "\n(... shortened ...)\n" + fault[-half:])

    def rank(b: str) -> int:
        # the first line may stand right above the thread that crashed
        if re.search(r"^Current thread's C stack\b", b, re.MULTILINE):
            return 2
        return 1 if re.search(r"^Current thread\b", b, re.MULTILINE) else 3

    order = [blocks[0], *sorted(blocks[1:], key=rank)]
    shown, room, left = [], most, 0
    for i, b in enumerate(order):
        if i and rank(b) == 3 and len(b) > room and len(shown) > 1:
            left += 1
            continue
        fits = max(room, most // 3)
        if len(b) > fits:
            b = b[:fits].rsplit("\n", 1)[0] + "\n  (... older calls left out)"
        shown.append(b)
        room -= len(b)
    if left:
        shown.append(f"({left} other thread(s) left out)")
    earlier = [f.splitlines()[0] for f in _faults(trace_text) if f != fault
               and classify_crash_trace(f) != "benign"]
    if earlier:
        shown.append("Recorded before or after it: "
                     + "; ".join(earlier[-3:]))
    return "\n\n".join(shown)


def _windows_gpu_adapters() -> list[tuple[str, str]]:
    """Read installed display adapters (name, driver version) from the
    Windows registry — no GL context, no subprocess.

    Spinning up an OpenGL/D3D context to query the live GPU would risk
    crashing the crash reporter itself on a machine whose GPU driver is
    the very thing that just faulted. The registry's Display-adapter
    class key is a safe, static source. Returns [] on non-Windows or on
    any failure.
    """
    if not IS_WINDOWS:
        return []
    adapters: list[tuple[str, str]] = []
    try:
        import winreg
        class_key = (r"SYSTEM\CurrentControlSet\Control\Class"
                     r"\{4d36e968-e325-11ce-bfc1-08002be10318}")
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, class_key) as root:
            i = 0
            while True:
                try:
                    sub = winreg.EnumKey(root, i)
                except OSError:
                    break
                i += 1
                # Adapter instances are 4-digit keys (0000, 0001, ...);
                # skip 'Properties' and 'Configuration' sibling keys.
                if not (len(sub) == 4 and sub.isdigit()):
                    continue
                try:
                    with winreg.OpenKey(root, sub) as ak:
                        name, _ = winreg.QueryValueEx(ak, "DriverDesc")
                        try:
                            drv, _ = winreg.QueryValueEx(ak, "DriverVersion")
                        except OSError:
                            drv = "?"
                    adapters.append((str(name), str(drv)))
                except OSError:
                    continue
    except Exception:
        return adapters
    return adapters


def _renderer_diagnostics() -> list[str]:
    """Safe GPU / Qt-render diagnostics for the SYSTEM section.

    Captures the Qt version, active QPA platform plugin, the RHI backend
    override (if the user set one), and the installed GPU adapter(s).
    Render-stack faults (Qt3D preview, DDS texture decode) are the most
    common native crashes, so this makes them actionable. Every lookup is
    read-only and cannot spawn a graphics context.
    """
    lines: list[str] = []
    try:
        from PySide6.QtCore import qVersion
        lines.append(f"Qt Version: {qVersion()}")
    except Exception:
        pass
    try:
        app = QApplication.instance()
        if app is not None:
            lines.append(f"Qt Platform Plugin: {app.platformName()}")
    except Exception:
        pass
    rhi = os.environ.get("QSG_RHI_BACKEND")
    if rhi:
        lines.append(f"QSG_RHI_BACKEND (env override): {rhi}")
    adapters = _windows_gpu_adapters()
    if adapters:
        for name, drv in adapters:
            lines.append(f"GPU: {name} (driver {drv})")
    elif IS_WINDOWS:
        lines.append("GPU: (not detected)")
    return lines


def generate_bug_report(db: Database | None, game_dir: Path | None,
                        app_data_dir: Path | None) -> str:
    """Build a structured bug report for user-facing diagnostics."""
    body: list[str] = []
    tldr_flags: list[str] = []  # red-flag bullets collected during scan
    tldr_ok: list[str] = []     # positive observations
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # ── System ─────────────────────────────────────────────────────────
    body.append("--- SYSTEM ---")
    body.append(f"OS: {platform.platform()}")
    frozen = getattr(sys, "frozen", False)
    body.append(f"Python: {_short_python_version()} "
                 f"({'frozen' if frozen else 'source'})")
    # Every path in the shared report has its user name replaced, so say when
    # the name is one that path and encoding bugs depend on. Whether, not what.
    if not os.path.basename(os.path.expanduser("~")).isascii():
        body.append("User name: has non-ASCII characters")
    admin_state = _is_admin_windows()
    from cdumm.platform import is_wine
    under_wine = is_wine()
    if under_wine:
        body.append("Environment: Wine/Proton prefix")
    body.append(f"Running as administrator: {admin_state}")
    if admin_state == "yes":
        if under_wine:
            # Wine prefixes always report the user as administrator and
            # UAC does not exist there, so the drag-drop/install failure
            # modes the flag warns about don't apply (GitHub #388,
            # NonDScript's report led with this false alarm).
            body.append(
                "  (Wine artifact — the prefix user always reports as "
                "admin; not a real problem)")
        else:
            tldr_flags.append(
                "CDUMM is running as administrator — drag-drop and mod install "
                "will often fail. Close CDUMM and relaunch WITHOUT 'Run as admin'.")
    elif admin_state == "no":
        tldr_ok.append("Not running as admin (good)")

    game_exe: Path | None = None
    if game_dir:
        dir_ok = game_dir.exists()
        body.append(f"Game Dir: {game_dir} ({'exists' if dir_ok else 'MISSING'})")
        if not dir_ok:
            tldr_flags.append(
                f"Game directory '{game_dir}' doesn't exist on disk — reinstall "
                "the game or pick the correct folder in CDUMM.")
        if _is_program_files(game_dir):
            body.append("  ! WARNING: Game is installed under Program Files. "
                         "Windows restricts writes here; mod install can fail.")
            tldr_flags.append(
                "Game is installed under Program Files. Windows permissions "
                "often break mod install — consider moving the Steam library "
                "to a non-protected drive.")
        body.append(f"Game Platform: {_detect_game_platform(game_dir)}")
        # Game exe specifics — same-size check, admin compat flag, mtime.
        # The native macOS build is a Crimson Desert.app bundle with no
        # bin64/CrimsonDesert.exe at all (MACOS.md), so this check is
        # Windows/Linux(Proton)-only; on macOS it always reported
        # "MISSING" and told users their install was broken when it
        # wasn't (GitHub #457).
        if not IS_MACOS:
            game_exe = game_dir / "bin64" / "CrimsonDesert.exe"
            if not game_exe.exists():
                game_exe = game_dir / "CrimsonDesert.exe"
            body.append(f"Game Exe: {_exe_info(game_exe)}")
            if game_exe.exists():
                compat = _read_compat_flags(game_exe)
                if compat:
                    body.append(f"Game Exe Compat Flags: {' '.join(compat)}")
                    if any("RUNASADMIN" in c.upper() for c in compat):
                        tldr_flags.append(
                            "Game exe has RUNASADMIN set in Windows compatibility "
                            "flags — this causes WINerror 740 and blocks drag-drop. "
                            "Right-click CrimsonDesert.exe → Properties → "
                            "Compatibility → uncheck 'Run as administrator'.")
                else:
                    body.append("Game Exe Compat Flags: none")
        # Current game version hash (fingerprint of installed game files)
        try:
            from cdumm.engine.version_detector import detect_game_version
            gv = detect_game_version(game_dir)
            body.append(f"Game Version Hash: {gv or '(not detected)'}")
        except Exception as e:
            body.append(f"Game Version Hash: (error: {e})")
        # Disk free on the game drive
        body.append(f"Game Drive Free: {_disk_free(game_dir)}")
    if app_data_dir:
        body.append(f"App Data: {app_data_dir}")
        try:
            total = sum(f.stat().st_size for f in app_data_dir.rglob("*")
                        if f.is_file())
            body.append(f"App Data Size: {total / 1048576:.1f} MB")
        except Exception:
            pass
        body.append(f"App Data Drive Free: {_disk_free(app_data_dir)}")
    # Renderer / GPU — render-stack faults are the most common native
    # crashes (Qt3D preview, DDS decode); capture the stack safely.
    for _rline in _renderer_diagnostics():
        body.append(_rline)
    body.append("")

    # ── Storage ────────────────────────────────────────────────────────
    if game_dir:
        body.append("--- STORAGE ---")
        from cdumm.engine.cdmods_paths import get_cdmods_root
        from cdumm.storage.config import Config as _Config
        cdmods_dir = get_cdmods_root(
            _Config(db) if db is not None else None, game_dir)
        if cdmods_dir.exists():
            body.append(f"CDMods: {cdmods_dir}")
            for sub in ("vanilla", "deltas", "sources", "overlay"):
                sd = cdmods_dir / sub
                if sd.exists():
                    n, sz = _folder_stats(sd)
                    body.append(f"  {sub}/: {n} files, {_bytes_human(sz)}")
                else:
                    body.append(f"  {sub}/: (not present)")
        else:
            body.append("CDMods: (not present — fresh install or folder moved)")
            tldr_flags.append(
                "CDMods/ folder is missing inside the game directory. "
                "Applied mods and backups cannot be located. Reopen CDUMM to "
                "rebuild it, then reimport any mods you need.")
        body.append("")

    # ── Database-backed sections ──────────────────────────────────────
    if db:
        # Config
        body.append("--- SETTINGS ---")
        try:
            from cdumm.storage.config import Config
            cfg = Config(db)
            theme = cfg.get("theme") or "(default)"
            lang = cfg.get("language") or "(default)"
            api_set = bool(cfg.get("nexus_api_key"))
            body.append(f"  Theme: {theme}")
            body.append(f"  Language: {lang}")
            body.append(f"  NexusMods API key configured: {api_set}")
            # Bug 41: surface the last-known Nexus rate-limit snapshot
            # so support requests come with context for 429 / "update
            # check silent" complaints. Nothing sensitive — header
            # values only.
            try:
                from cdumm.engine.nexus_api import get_rate_limit_snapshot
                snap = get_rate_limit_snapshot()
                if snap:
                    body.append("  Nexus rate-limit (last response):")
                    for k in (
                        "X-RL-Hourly-Remaining", "X-RL-Hourly-Reset",
                        "X-RL-Daily-Remaining", "X-RL-Daily-Reset",
                    ):
                        if k in snap:
                            body.append(f"    {k}: {snap[k]}")
            except Exception as e:
                body.append(f"  Rate-limit read failed: {e}")
        except Exception as e:
            body.append(f"  Error reading settings: {e}")
        body.append("")

        # Snapshot
        body.append("--- SNAPSHOT ---")
        snap_count = 0
        snap_created: str | None = None
        try:
            # GitHub #127 BloodGozilla: the bug-report panel was
            # reporting the snapshot from N hours / days ago even after
            # the user had just clicked Rescan Game Files. SQLite in
            # WAL mode with the default deferred isolation level holds
            # a read transaction open on the GUI's connection until a
            # non-SELECT statement closes it. The snapshot itself was
            # written by SnapshotManager on a different (worker thread)
            # connection, so the GUI never saw the new rows until the
            # next app restart. Calling commit() on the GUI connection
            # here closes the lingering read txn so the very next
            # SELECT sees the worker's COMMIT and reports the real
            # current snapshot count and timestamp.
            try:
                db.connection.commit()
            except Exception:
                pass
            row = db.connection.execute(
                "SELECT COUNT(*), MAX(created_at) FROM snapshots").fetchone()
            snap_count, snap_created = (row[0] or 0), row[1]
            body.append(f"  Files tracked: {snap_count}")
            body.append(f"  Created: {snap_created or '(never)'}")
        except Exception as e:
            body.append(f"  Error: {e}")
        body.append("")

        if snap_count == 0:
            tldr_flags.append(
                "No snapshot present — Rescan Game Files before applying mods.")

        # Snapshot staleness check (game exe modified after snapshot?)
        try:
            if snap_created and game_exe and game_exe.exists():
                snap_dt = datetime.fromisoformat(
                    (snap_created or "").replace("T", " ").split(".")[0])
                exe_dt = datetime.fromtimestamp(game_exe.stat().st_mtime)
                if exe_dt > snap_dt:
                    tldr_flags.append(
                        f"Game exe was modified ({exe_dt:%Y-%m-%d %H:%M}) after "
                        f"your snapshot ({snap_dt:%Y-%m-%d %H:%M}) — game likely "
                        "updated or verified. Revert mods and Rescan Game Files.")
        except Exception:
            pass

        # Verify state (size-only, fast)
        body.append("--- VERIFY STATE (size-only, fast check) ---")
        if game_dir:
            vs = _verify_fast(db, game_dir)
            body.append(f"  Tracked: {vs['total']}")
            body.append(f"  Match snapshot (likely vanilla): {vs['vanilla']}")
            body.append(f"  Differ from snapshot (modded / unknown): {vs['modded']}")
            body.append(f"  Missing on disk: {vs['missing']}")
            if vs["missing"] > 0:
                tldr_flags.append(
                    f"{vs['missing']} file(s) tracked by the snapshot are "
                    "missing on disk — reverify via Steam.")
        else:
            body.append("  (game dir unknown)")
        body.append("")

        # PAZ Mods
        body.append("--- PAZ MODS ---")
        try:
            from cdumm.engine.cdmods_paths import get_cdmods_root
            from cdumm.storage.config import Config as _Config
            _cdmods = (
                get_cdmods_root(
                    _Config(db) if db is not None else None, game_dir)
                if game_dir else None
            )
            deltas_dir = (_cdmods / "deltas") if _cdmods else None
            vanilla_dir = (_cdmods / "vanilla") if _cdmods else None
            cursor = db.connection.execute(
                "SELECT id, name, enabled, priority, version, nexus_mod_id, "
                "import_date, configurable, source_path, applied, drop_name, "
                "json_source "
                "FROM mods WHERE mod_type = 'paz' ORDER BY priority")
            mods = cursor.fetchall()
            if not mods:
                body.append("  (no PAZ mods installed)")
            else:
                body.append(f"  Count: {len(mods)}")
                zero_delta_enabled = 0
                missing_source = 0
                for (mid, name, enabled, prio, ver, nexus_id,
                     import_date, configurable, source_path, applied,
                     drop_name, json_source) in mods:
                    state = "ON " if enabled else "OFF"
                    was_applied = " applied" if applied else ""
                    cfg_flag = " configurable" if configurable else ""
                    ver_str = _render_version(ver)
                    nx_str = f"nexus={nexus_id}" if nexus_id else "unlinked"
                    dc = db.connection.execute(
                        "SELECT COUNT(*) FROM mod_deltas WHERE mod_id = ?",
                        (mid,)).fetchone()[0]
                    dsize = _delta_size_for_mod(
                        mid, deltas_dir) if deltas_dir else 0
                    # Mod file paths (for vanilla-backup lookup)
                    file_paths = [r[0] for r in db.connection.execute(
                        "SELECT DISTINCT file_path FROM mod_deltas WHERE mod_id = ?",
                        (mid,)).fetchall()]
                    backup_display = _resolve_vanilla_backup_display(
                        json_source, file_paths, vanilla_dir)
                    src_status = "?"
                    if source_path:
                        src_status = ("ok" if Path(source_path).exists()
                                       else "MISSING")
                    body.append(f"  #{prio:>3} [{state}] {name}")
                    body.append(
                        f"        id={mid}  {ver_str}  {nx_str}  "
                        f"deltas={dc} ({_bytes_human(dsize)})  "
                        f"imported={_format_import_date(import_date)}"
                        f"{was_applied}{cfg_flag}")
                    body.append(
                        f"        source={src_status}  "
                        f"vanilla_backup={backup_display}")
                    if drop_name:
                        body.append(f"        drop_name={drop_name}")
                    # JSON-patch mods (both preset-picker singletons and
                    # multi-variant merged.json mods) apply at mount-time
                    # from their json_source; they legitimately have no
                    # deltas stored. Only flag pre-computed-delta mods
                    # that have zero deltas (those really are broken).
                    if dc == 0 and enabled and not json_source:
                        body.append("        !! WARNING: enabled but has no deltas")
                        zero_delta_enabled += 1
                    if source_path and src_status == "MISSING":
                        missing_source += 1
                if zero_delta_enabled:
                    tldr_flags.append(
                        f"{zero_delta_enabled} enabled mod(s) have zero deltas — "
                        "they won't change anything in-game. Reimport them.")
                if missing_source:
                    tldr_flags.append(
                        f"{missing_source} mod(s) have source_path pointing to "
                        "a deleted file — preset re-picking won't work for those.")
        except Exception as e:
            body.append(f"  Error reading mods: {e}")
        body.append("")

        # ASI Plugins
        body.append("--- ASI PLUGINS ---")
        try:
            cursor = db.connection.execute(
                "SELECT name, version, nexus_mod_id, priority, install_date "
                "FROM asi_plugin_state ORDER BY priority")
            asi_rows = cursor.fetchall()
            if not asi_rows:
                body.append("  (none)")
            else:
                body.append(f"  Count: {len(asi_rows)}")
                for name, ver, nexus_id, prio, install_date in asi_rows:
                    ver_str = _render_version(ver)
                    nx_str = f"nexus={nexus_id}" if nexus_id else "unlinked"
                    body.append(
                        f"  {name:<34} {ver_str:<11} {nx_str:<14} "
                        f"installed={_format_import_date(install_date)}")
        except Exception as e:
            body.append(f"  Error reading ASI plugins: {e}")
        body.append("")

        # Conflicts (from conflicts table — semantic conflict resolver output)
        body.append("--- CONFLICTS ---")
        try:
            cursor = db.connection.execute(
                "SELECT c.level, c.file_path, c.explanation, "
                "ma.name, mb.name "
                "FROM conflicts c "
                "JOIN mods ma ON c.mod_a_id = ma.id "
                "JOIN mods mb ON c.mod_b_id = mb.id")
            conflicts = cursor.fetchall()
            if conflicts:
                for level, fpath, explanation, name_a, name_b in conflicts:
                    body.append(f"  [{level}] {name_a} vs {name_b}")
                    body.append(f"    File: {fpath}")
                    body.append(f"    {explanation}")
            else:
                body.append("  (none)")
        except Exception as e:
            body.append(f"  Error reading conflicts: {e}")
        body.append("")

        # File-level overlap (mods touching the same game file)
        body.append("--- FILE OVERLAPS (enabled mods, top 20) ---")
        overlaps = _file_level_conflicts(db, enabled_only=True, limit=20)
        if not overlaps:
            body.append("  (no two enabled mods share any game file)")
        else:
            for fp, n, names in overlaps:
                preview = ", ".join(names[:5]) + (
                    f" (+{len(names) - 5} more)" if len(names) > 5 else "")
                body.append(f"  [{n} mods] {fp}")
                body.append(f"      -> {preview}")
            if overlaps[0][1] >= 3:
                tldr_flags.append(
                    f"Top overlap: {overlaps[0][1]} enabled mods all touch "
                    f"'{overlaps[0][0]}'. Whoever has the highest priority wins — "
                    "re-order if the wrong one is winning.")
        body.append("")

        # Installation checks — things outside CDUMM's own DB that affect behavior.
        # bin64/ and ASI loader DLLs are a Windows/Linux(Proton) concept: the
        # native macOS build is a Crimson Desert.app bundle with no bin64/ at
        # all, and ASI plugins are a Win32-only proxy-DLL format that isn't
        # possible there (MACOS.md). Checking for it on macOS always reported
        # "not present" and told users their install was incomplete or wrong
        # when it wasn't (GitHub #457).
        body.append("--- INSTALLATION CHECKS ---")
        if IS_MACOS:
            body.append("  bin64: n/a (native macOS build; ASI plugins unsupported)")
        else:
            bin64 = (game_dir / "bin64") if game_dir else None
            if bin64 and bin64.exists():
                body.append(f"  bin64: {bin64}")
                loader_names = sorted(
                    ASI_LOADER_NAMES | {"d3d11.dll", "xinput1_3.dll"})
                loaders_present = [n for n in loader_names if (bin64 / n).exists()]
                if loaders_present:
                    body.append(f"  ASI loader DLL(s): {', '.join(loaders_present)}")
                else:
                    body.append("  ASI loader DLL(s): NONE FOUND")
                    # Only flag as critical if user has ASI plugins
                    try:
                        asi_n = db.connection.execute(
                            "SELECT COUNT(*) FROM asi_plugin_state").fetchone()[0]
                    except Exception:
                        asi_n = 0
                    if asi_n:
                        tldr_flags.append(
                            f"{asi_n} ASI plugin(s) are installed but no ASI loader "
                            f"DLL is in bin64/ (looked for {', '.join(loader_names)}) "
                            "— ASI mods will not run without one. On Windows, "
                            "CDUMM's ASI page installs it while \"Manage ASI "
                            "loader\" is on in Settings. If yours goes by another "
                            "name, ignore this.")
                # Count installed .asi files
                asi_files = list(bin64.glob("*.asi"))
                body.append(f"  .asi files in bin64: {len(asi_files)}")
            else:
                body.append("  bin64: (not present)")
                tldr_flags.append(
                    "bin64/ folder missing — game install is incomplete or the "
                    "game_dir is wrong.")

        # Implicit-metadata presence
        if game_dir:
            meta_files = {
                "meta/0.papgt": (game_dir / "meta" / "0.papgt").exists(),
                "meta/0.pathc": (game_dir / "meta" / "0.pathc").exists(),
            }
            for k, v in meta_files.items():
                body.append(f"  {k}: {'present' if v else 'MISSING'}")
            if not all(meta_files.values()):
                tldr_flags.append(
                    "Required meta/ file is missing on disk — the game will "
                    "crash at launch. Run Steam verify.")
        body.append("")

        # Health checks — mod-state issues that commonly cause bug reports
        body.append("--- HEALTH CHECKS ---")
        issues_found = False

        # Current game hash for outdated detection
        current_hash: str | None = None
        try:
            from cdumm.engine.version_detector import detect_game_version
            current_hash = detect_game_version(game_dir) if game_dir else None
        except Exception:
            current_hash = None

        # Enabled mods with zero deltas. Mount-time JSON-patch mods
        # (json_source is non-null) apply on the fly and legitimately
        # have no deltas — skip them in this check.
        try:
            rows = db.connection.execute(
                "SELECT m.name FROM mods m "
                "WHERE m.enabled = 1 AND m.mod_type='paz' "
                "AND (m.json_source IS NULL OR m.json_source = '') "
                "AND NOT EXISTS (SELECT 1 FROM mod_deltas md WHERE md.mod_id = m.id)"
            ).fetchall()
            if rows:
                issues_found = True
                body.append(f"  ! {len(rows)} enabled mod(s) have no deltas "
                             "(won't change anything in-game):")
                for (n,) in rows:
                    body.append(f"      - {n}")
        except Exception as e:
            body.append(f"  (zero-delta scan failed: {e})")

        # Outdated mods
        outdated = _outdated_mods(db, current_hash)
        if outdated:
            issues_found = True
            body.append(f"  ! {len(outdated)} enabled mod(s) target a different "
                         "game version (probably won't apply correctly):")
            for mid, name, mod_hash in outdated:
                short_hash = (mod_hash[:12] + "...") if mod_hash else "?"
                body.append(f"      - {name} (stored hash {short_hash})")
            tldr_flags.append(
                f"{len(outdated)} enabled mod(s) target an older game version. "
                "Either force-apply with risk or wait for mod author to update.")

        # Missing snapshot
        if snap_count == 0:
            issues_found = True
            body.append("  ! No snapshot present — Rescan Game Files before "
                         "applying mods")

        # Duplicate NexusMods links
        dupes = _duplicate_nexus_links(db)
        if dupes:
            body.append(f"  - {len(dupes)} NexusMods link(s) reused by "
                         "multiple imported mods (variants from the same page):")
            for nexus_id, names in dupes:
                body.append(f"      nexus={nexus_id}: {', '.join(names)}")

        if not issues_found and not dupes:
            body.append("  All checks passed.")
            tldr_ok.append("All mod-state health checks passed")
        body.append("")

        # Recent activity (structured events)
        body.append("--- RECENT ACTIVITY (last 20) ---")
        try:
            cursor = db.connection.execute(
                "SELECT timestamp, category, message, detail "
                "FROM activity_log ORDER BY id DESC LIMIT 20")
            events = list(cursor.fetchall())
            if not events:
                body.append("  (empty)")
            else:
                for ts, cat, msg, detail in reversed(events):
                    ts_short = ts[:16] if ts and len(ts) >= 16 else (ts or "")
                    body.append(f"  {ts_short}  [{cat}] {msg}")
                    if detail:
                        d = detail.replace("\n", " ").strip()
                        if len(d) > 140:
                            d = d[:137] + "..."
                        if d:
                            body.append(f"      -> {d}")
        except Exception as e:
            body.append(f"  Error reading activity log: {e}")
        body.append("")

    # ── Log tail (filtered) ────────────────────────────────────────────
    body.append("--- LOG (last 50 relevant lines) ---")
    if app_data_dir:
        log_path = app_data_dir / "cdumm.log"
        if log_path.exists():
            try:
                raw = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                relevant = [ln for ln in raw if _is_relevant_log_line(ln)]
                tail = relevant[-50:] if len(relevant) > 50 else relevant
                if not tail:
                    body.append("  (no relevant lines in the last run)")
                for ll in tail:
                    body.append(f"  {ll}")
            except Exception as e:
                body.append(f"  Error reading log: {e}")
        else:
            body.append("  (log file not found)")
    body.append("")

    # ── Crash trace (if a recent session actually recorded a trace) ────
    # main.py preserves the previous session's faulthandler dump as
    # crash_trace.prev.txt at the next startup (the live crash_trace.txt is
    # truncated on every launch), so a real hard crash survives to be
    # reported here. The preserved previous-session trace takes priority
    # over any same-session dump; the first candidate with content wins.
    #
    # Every candidate goes through classify_crash_trace() FIRST. A dump
    # existing is not the same as a crash having happened: Qt/DWM raises a
    # *continuable* 0x8001010d (RPC_E_CANTCALLOUT_ININPUTSYNCCALL) the first
    # time the frameless splash composits, CDUMM catches it and starts
    # normally, and faulthandler dumps it regardless. Gating the section on
    # the file merely being non-empty therefore headlined a phantom
    # "previous session crashed" on EVERY bug report from EVERY Windows user
    # — the bug #273 exists to remove. So the richer per-fault reporting
    # below runs only once the classifier says this is a real crash.
    if app_data_dir:
        for _src_label, trace_path in _crash_trace_candidates(app_data_dir):
            if not trace_path.exists():
                continue
            try:
                text = trace_path.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                body.append("--- CRASH TRACE ---")
                body.append(f"  Error reading {trace_path.name}: {e}")
                body.append("")
                tldr_flags.append(
                    f"{trace_path.name} exists but couldn't be read — check "
                    "file permissions on the CDUMM app-data folder.")
                continue

            kind = classify_crash_trace(text)
            if kind == "empty":
                continue
            if kind == "benign":
                # Known-harmless splash COM warning, and nothing stacked
                # after it. Report it as an OK observation rather than a red
                # flag, so nobody chases a phantom crash — and don't dump
                # the scary-looking trace.
                tldr_ok.append(
                    "A non-fatal Windows splash warning "
                    "(0x8001010d / RPC_E_CANTCALLOUT_ININPUTSYNCCALL) was "
                    f"recorded ({_src_label}) and safely ignored — the app "
                    "started normally; not a crash.")
                break

            headline, is_native = _parse_crash_headline(
                _last_fault(text))
            flag = f"Crash detected ({_src_label})"
            if headline:
                flag += f": {headline}"
            if is_native:
                flag += (" — native fault, so the Python frames in the trace "
                         "may be unrelated to the real (C/C++) crash site")
            flag += ". Full trace at the bottom of this report."
            tldr_flags.append(flag)
            body.append(f"--- CRASH TRACE ({_src_label}) ---")
            if is_native:
                body.append(
                    "  NOTE: native fault — faulthandler can only print Python "
                    "frames, which may be unrelated to the actual crash in "
                    f"C/C++ code. Treat the fault type ({headline}) as the "
                    "primary signal (e.g. a GPU/driver fault in a render call).")
            shown = _shorten_trace(text)
            if shown != text:
                body.append("  (shortened)")
            for ll in shown.splitlines():
                body.append(f"  {ll}")
            body.append("")
            break

    # ── Assemble header + TL;DR + body ────────────────────────────────
    out: list[str] = []
    out.append("=" * 60)
    out.append("CRIMSON DESERT ULTIMATE MODS MANAGER -- BUG REPORT")
    out.append("=" * 60)
    out.append(f"Generated: {now}")
    out.append(f"App Version: {APP_VERSION}")
    out.append("")

    # TL;DR
    out.append("--- TL;DR ---")
    if tldr_flags:
        out.append(f"  {len(tldr_flags)} issue(s) detected:")
        for i, f in enumerate(tldr_flags, 1):
            out.append(f"    {i}. {f}")
    else:
        out.append("  No red flags detected in automatic scan.")
    if tldr_ok:
        out.append("  OK:")
        for m in tldr_ok:
            out.append(f"    - {m}")
    out.append("")

    out.extend(body)
    out.append("=" * 60)
    out.append("END OF BUG REPORT")
    out.append("=" * 60)
    return "\n".join(out)


class BugReportDialog(MessageBoxBase):
    """Fluent-style bug report dialog."""

    def __init__(self, report_text: str, parent=None, is_crash: bool = False) -> None:
        super().__init__(parent)
        self._base_report = report_text

        self.titleLabel = SubtitleLabel(tr("bug.title"))
        self.viewLayout.addWidget(self.titleLabel)

        if is_crash:
            desc = BodyLabel(tr("bug.crash_desc"))
        else:
            desc = BodyLabel(tr("bug.normal_desc"))
        desc.setWordWrap(True)
        self.viewLayout.addWidget(desc)

        # Severity
        sev_row = QHBoxLayout()
        sev_row.addWidget(CaptionLabel(tr("bug.severity")))
        self._severity = ComboBox()
        self._severity.addItems([tr(k) for k in SEVERITY_KEYS])
        if is_crash:
            self._severity.setCurrentIndex(SEVERITY_CRASH)
        self._severity.setFixedWidth(220)
        sev_row.addWidget(self._severity)
        sev_row.addStretch()
        self.viewLayout.addLayout(sev_row)

        # Theme-aware QTextEdit styling (plain Qt, not qfluentwidgets)
        from qfluentwidgets import isDarkTheme
        if isDarkTheme():
            _te_style = ("QTextEdit { background: #1C2028; color: #E2E8F0; "
                         "border: 1px solid #2D3340; border-radius: 6px; padding: 8px; }")
        else:
            _te_style = ("QTextEdit { background: #FAFBFC; color: #1A202C; "
                         "border: 1px solid #E2E8F0; border-radius: 6px; padding: 8px; }")

        # User description field
        self.viewLayout.addWidget(CaptionLabel(tr("bug.what_happened")))
        self._desc_edit = QTextEdit()
        self._desc_edit.setMaximumHeight(80)
        self._desc_edit.setPlaceholderText(tr("bug.placeholder"))
        self._desc_edit.setStyleSheet(_te_style)
        self.viewLayout.addWidget(self._desc_edit)

        # Report preview
        self.viewLayout.addWidget(CaptionLabel(tr("bug.preview")))
        self._text_edit = QTextEdit()
        self._text_edit.setReadOnly(True)
        self._text_edit.setPlainText(scrub_windows_paths(report_text))
        self._text_edit.setFontFamily("Consolas")
        self._text_edit.setMinimumHeight(250)
        self._text_edit.setStyleSheet(_te_style)
        self.viewLayout.addWidget(self._text_edit)

        # Update preview when user types or changes severity
        self._severity.currentTextChanged.connect(lambda _: self._update_preview())
        self._desc_edit.textChanged.connect(self._update_preview)

        # Action buttons
        btn_row = QHBoxLayout()

        github_btn = PrimaryPushButton(FluentIcon.GITHUB, tr("bug.report_github"))
        github_btn.clicked.connect(self._report_on_github)
        btn_row.addWidget(github_btn)

        copy_btn = PushButton(tr("bug.copy"))
        copy_btn.clicked.connect(self._copy)
        btn_row.addWidget(copy_btn)

        save_btn = PushButton(tr("bug.save"))
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)

        btn_row.addStretch()
        self.viewLayout.addLayout(btn_row)

        # Override default buttons
        self.yesButton.setText(tr("main.close"))
        self.cancelButton.hide()

        self.widget.setMinimumWidth(700)

    def _update_preview(self) -> None:
        self._text_edit.setPlainText(self._get_full_report())

    def _get_full_report(self) -> str:
        """The report as shown and shared, with the user name scrubbed: every
        button and the preview read it from here."""
        severity = self._severity.currentText()
        desc = self._desc_edit.toPlainText().strip()
        header = f"--- SEVERITY: {severity} ---\n"
        if desc:
            header += f"\n--- USER DESCRIPTION ---\n{desc}\n"
        header += "\n"
        return scrub_windows_paths(header + self._base_report)

    def _report_on_github(self) -> None:
        opened = copy_report_and_open_issue(
            self._get_full_report(), self._severity.currentIndex(),
            self._desc_edit.toPlainText())
        show_issue_opened(self, opened)

    def _copy(self) -> None:
        clipboard = QApplication.clipboard()
        clipboard.setText(self._get_full_report())
        InfoBar.success(
            title=tr("main.copied"),
            content=tr("bug.copied"),
            duration=3000, position=InfoBarPosition.TOP, parent=self,
        )

    def _save(self) -> None:
        from cdumm.storage.config import default_export_dir
        default_name = (
            f"cdumm_bug_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.txt")
        default_path = default_export_dir(getattr(self, "_db", None)) / default_name
        path, _ = QFileDialog.getSaveFileName(
            self, tr("bug_page.save_dialog_title"),
            str(default_path),
            "Text Files (*.txt)",
        )
        if path:
            Path(path).write_text(self._get_full_report(), encoding="utf-8")
            InfoBar.success(
                title=tr("main.saved"),
                content=tr("bug.saved", path=path),
                duration=4000, position=InfoBarPosition.TOP, parent=self,
            )
