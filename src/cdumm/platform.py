"""Platform abstraction layer.

Centralises the OS-specific decisions that the rest of the codebase
makes ad hoc, so adding a new platform is one file diff instead of
fifteen. CDUMM is a Windows app at heart — the Crimson Desert client is
Windows-only — but the manager itself runs natively on macOS and Linux
so users on Whisky / CrossOver / Wine can manage mods without booting
into the Wine prefix every time.

Three things this module owns:

1. ``app_data_dir()`` — the per-user state directory CDUMM writes to.
   Windows: ``%LOCALAPPDATA%\\cdumm`` (i.e. ``~/AppData/Local/cdumm``).
   macOS:   ``~/Library/Application Support/cdumm``.
   Linux:   ``$XDG_DATA_HOME/cdumm`` (defaults to ``~/.local/share/cdumm``).

2. ``open_path(path)`` — the cross-platform replacement for
   ``os.startfile``. Hands a file or URL to whatever the user's OS
   considers the default opener (Explorer / Finder / xdg-open).

3. ``IS_WINDOWS`` / ``IS_MACOS`` / ``IS_LINUX`` flags so callers don't
   keep re-checking ``sys.platform`` strings.

Anything that touches the registry, the Win32 API, or NTFS-specific
behaviour stays guarded by ``IS_WINDOWS``. Anything that talks about
``bin64/CrimsonDesert.exe`` lives in the Wine prefix on macOS / Linux,
not on the host filesystem — but the Path object is the same shape
either way, so callers don't need to care.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

logger = logging.getLogger(__name__)

IS_WINDOWS = sys.platform == "win32"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")


def app_data_dir() -> Path:
    """Per-user CDUMM state directory.

    Returns the directory where CDUMM stores its log, single-instance
    lock, ``game_dir.txt`` pointer, the welcome-wizard marker, and any
    pre-CDMods migration database. Creating it is the caller's job —
    this function just returns the path.

    Historical: prior to v3.2 the path was hard-coded to
    ``Path.home() / "AppData" / "Local" / "cdumm"`` everywhere, which
    is a Windows-style path that happens to work as a regular folder
    on POSIX (Python's pathlib is happy with literal "AppData" as a
    directory name) — but stuffing app state into ``~/AppData`` on
    macOS and Linux is a faux pas, and on macOS it lives outside the
    Library tree where Time Machine and `defaults` expect it. This
    helper picks the right per-platform location.
    """
    if IS_WINDOWS:
        # %LOCALAPPDATA% is the canonical location; fall back to the
        # constructed path for the (rare) profile that has the env
        # var unset.
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            return Path(local_app) / "cdumm"
        return Path.home() / "AppData" / "Local" / "cdumm"
    if IS_MACOS:
        return Path.home() / "Library" / "Application Support" / "cdumm"
    # Linux / other POSIX: respect XDG_DATA_HOME.
    xdg = os.environ.get("XDG_DATA_HOME")
    if xdg:
        return Path(xdg) / "cdumm"
    return Path.home() / ".local" / "share" / "cdumm"


def open_path(path: str | Path) -> bool:
    """Hand ``path`` (a file, folder, or URL) to the OS default opener.

    Replacement for ``os.startfile``, which only exists on Windows.
    Returns True when the launcher fired; False when no opener was
    available or the call raised.

    Errors are caught and logged at WARNING level (with the failing
    path + the underlying OSError detail) so callers don't have to
    wrap each call in their own try/except. The previous version
    silently swallowed every exception, which lost the diagnostic
    detail the old ``os.startfile`` raise gave us — review feedback
    on PR #64 flagged that callers like ``mods_page._ctx_open_source``
    used to log the OSError message themselves and now show a
    generic "OS opener unavailable". Logging here at the source
    means every callsite gets free OSError detail in the user's log
    file without needing to change.

    On macOS and Linux this also handles ``steam://`` / ``nxm://`` URLs
    correctly because both ``open`` and ``xdg-open`` route URL schemes
    through the desktop's registered handlers. On Windows
    ``os.startfile`` did the same.
    """
    target = str(path)
    try:
        if IS_WINDOWS:
            os.startfile(target)  # Windows-only branch
            return True
        if IS_MACOS:
            subprocess.Popen(["open", target])
            return True
        # Linux / other POSIX: prefer xdg-open, fall back to gio open.
        for tool in ("xdg-open", "gio"):
            if shutil.which(tool):
                if tool == "gio":
                    subprocess.Popen(["gio", "open", target])
                else:
                    subprocess.Popen([tool, target])
                return True
        logger.warning(
            "open_path: no opener found for %s "
            "(tried xdg-open, gio); install xdg-utils or gnome-vfs", target)
        return False
    except OSError as e:
        # Faisal 2026-05-12: split the failure message into two log
        # lines so the exception type and message survive any
        # email/text reflow on long URIs. Without this split the
        # single line "open_path: failed to open <very long URL>:
        # <ExceptionType>: <message>" gets wrapped at ~76 cols on
        # reply-by-email and the exception detail drops off the end,
        # which costs me the one diagnostic I actually need. zvitko-hue
        # GitHub #88 reproduced this exact loss of detail.
        logger.warning("open_path: failed to open %s", target)
        logger.warning(
            "open_path: OSError raised: %s: %s",
            type(e).__name__, e)
        return False
    except Exception as e:
        logger.warning(
            "open_path: unexpected error opening %s", target)
        logger.warning(
            "open_path: exception raised: %s: %s",
            type(e).__name__, e)
        return False


def python3_launcher_command() -> list[str]:
    """Argv prefix that runs the user's SYSTEM Python 3, for executing a
    mod's bundled ``.py`` script.

    This must never be ``[sys.executable]``: on the frozen PyInstaller
    build, ``sys.executable`` points at ``CDUMM.exe`` itself, so handing
    it a mod script as an argument would just relaunch CDUMM instead of
    running the script. Windows ships the ``py`` launcher for exactly
    this case (it finds whichever Python is actually installed,
    independent of CDUMM's own bundled one). macOS and Linux have no
    such launcher, but ship ``python3`` on PATH by long-standing
    convention, so use that there instead.
    """
    if IS_WINDOWS:
        return ["py", "-3"]
    return ["python3"]


def worker_command(extra_args: list[str]) -> tuple[str, list[str]]:
    """Return ``(exe, args)`` for spawning a CDUMM worker subprocess.

    CDUMM's worker mode (``--worker <subcmd> ...``) is invoked via
    QProcess for snapshots, applies, imports, etc. The Windows
    PyInstaller build packages everything as a single ``CDUMM.exe``
    that re-launches itself; on the frozen build ``sys.executable``
    points at that exe and a plain ``[exe, "--worker", ...]`` works.

    Run-from-source (the macOS / Linux dev path until packaged
    ``.app`` / ``.AppImage`` builds exist) is different: ``sys.executable``
    is the Python interpreter, and ``[python3, "--worker", ...]``
    causes Python to reject ``--worker`` as an unknown command-line
    flag — the subprocess dies before reaching ``cdumm.main`` and
    every snapshot / apply / import worker silently no-ops.

    This helper picks the right pair: ``-m cdumm.main`` is prepended
    in run-from-source so the interpreter actually runs CDUMM's
    entry point first, then sees ``--worker``. Symptom of the bug
    this prevents: snapshot scans report ``0 files indexed`` and
    Apply / Import refuse to run.
    """
    if getattr(sys, "frozen", False):
        return sys.executable, list(extra_args)
    return sys.executable, ["-m", "cdumm.main", *extra_args]


def subprocess_no_window_kwargs() -> dict:
    """Return ``subprocess.Popen``/``subprocess.run`` kwargs that
    suppress the brief console window flash on Windows.

    The Windows ``console=False`` PyInstaller exe transiently allocates
    a console handle for any GUI-targeting child unless we pass
    ``CREATE_NO_WINDOW``; that flash appears every time CDUMM spawns
    7-Zip, ``--worker`` subprocesses, etc. On non-Windows the flag
    doesn't exist and shouldn't be passed (the kwarg is rejected).

    Use as ``subprocess.run(cmd, **subprocess_no_window_kwargs())``.
    """
    if not IS_WINDOWS:
        return {}
    flag = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    return {"creationflags": flag}


_IS_WINE: bool | None = None


def is_wine() -> bool:
    """True when this Windows build is running under Wine / Proton.

    Canonical check: Wine's ntdll exports ``wine_get_version``; real
    Windows never does. Cached after the first call. Always False on
    native macOS / Linux builds — those don't run inside a prefix.

    Used to widen game auto-detection to the host filesystem (Proton
    always maps ``Z:`` to ``/``, so the host's Steam libraries are
    reachable as ``Z:/home/...``) and to swap file pickers to the Qt
    dialog that can show hidden dot-folders (GitHub #386, NonDScript
    on Bazzite: the native Wine picker cannot enter ``.local``).
    """
    global _IS_WINE
    if _IS_WINE is None:
        detected = False
        if IS_WINDOWS:
            try:
                import ctypes
                kernel32 = ctypes.windll.kernel32
                kernel32.GetProcAddress.restype = ctypes.c_void_p
                kernel32.GetProcAddress.argtypes = (
                    ctypes.c_void_p, ctypes.c_char_p)
                kernel32.GetModuleHandleW.restype = ctypes.c_void_p
                ntdll = kernel32.GetModuleHandleW("ntdll.dll")
                if ntdll:
                    detected = bool(
                        kernel32.GetProcAddress(ntdll, b"wine_get_version"))
            except Exception as e:  # noqa: BLE001 - ctypes failure = not Wine
                logger.debug("is_wine detection failed: %s", e)
        _IS_WINE = detected
        if detected:
            logger.info("Running under Wine/Proton (wine_get_version present)")
    return _IS_WINE


def dont_wait_for_wmi() -> None:
    """Make ``platform.uname()`` and what uses it answer without WMI.

    Since Python 3.12 they ask Windows' WMI service for the version, with
    no time limit. When that service hangs, so does every program that
    asks: a library asks while CDUMM starts, and CDUMM then stays in the
    task list without ever showing a window. Python can also do without,
    but then runs ``ver`` in a console window, so the version is given to
    it here. The processor comes from the environment, as Python does it
    itself when WMI says no.
    """
    import platform as py_platform
    if sys.platform != "win32" or not hasattr(py_platform, "_wmi_query"):
        return

    def answer(table: str, *keys: str):
        if table != "OS":
            raise OSError("not supported")
        v = sys.getwindowsversion()
        # Each can be too low: the first in compatibility mode, the other
        # on a Windows that a small update moved on (25H2 says 24H2's).
        version = max(tuple(v[:3]), tuple(v.platform_version or ()))
        known = {
            "Version": ".".join(map(str, version)),
            "ProductType": str(v.product_type),
            "BuildType": "Multiprocessor Free",
            "ServicePackMajorVersion": str(v.service_pack_major),
            "ServicePackMinorVersion": str(v.service_pack_minor),
        }
        if not known.keys() >= set(keys):
            raise OSError("not supported")
        return (known[k] for k in keys)

    py_platform._wmi_query = answer
