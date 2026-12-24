"""Launch contracts for the companion. Application callers go through fork_policy."""
from __future__ import annotations

import logging
import os
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from cdumm import fork_guard as guard, fork_policy

SEVEN_ZIP = r"C:\Program Files\7-Zip\7z.exe"
_WORKERS = frozenset({
    "import", "import_batch", "reimport_batch", "apply", "revert", "snapshot",
    "verify", "check_mods", "fix", "inspect", "diagnose", "self_check",
})


def _deny(event="subprocess.Popen"):
    guard.refuse("CDUMM stopped an unexpected program or external link.", event=event)


@contextmanager
def _permit(argv, cwd):
    # On Windows Popen audits an already-quoted command, not a list.
    tls = guard._S.tls
    if (guard.stage_only() or getattr(tls, "process", None) is not None
            or not os.path.isabs(argv[0]) or not os.path.isabs(cwd)):
        _deny()
    tls.process = ("subprocess.Popen", (argv[0], subprocess.list2cmdline(argv), cwd))
    try:
        yield
    finally:
        tls.process = None


def _check_archive_input(path: str) -> None:
    """Accept ordinary absolute drive and UNC file names without probing the share."""
    name = path.replace("/", "\\")
    if name.startswith("\\\\"):
        parts = name[2:].split("\\")
        if len(parts) < 3:
            _deny()
    elif len(name) > 3 and guard._is_letter(name[0]) and name[1:3] == ":\\":
        parts = name[3:].split("\\")
    else:
        _deny()
    for part in parts:
        if (not part or part[-1] in ". "
                or any(c in guard._BAD_CHARS or c < " " for c in part)
                or part.split(".")[0].rstrip(" ").upper() in guard._RESERVED):
            _deny()


def _check_7zip(argv):
    if len(argv) != 6 or argv[0] != SEVEN_ZIP or argv[4] != "--":
        _deny()
    _check_archive_input(argv[-1])
    if argv[1:3] == ["x", "-y"] and argv[3].startswith("-o"):
        target = argv[3][2:]
        if not guard._public(guard._drive_path)("7zip", (target,), target):
            _deny()
        guard._public(guard._decide)("7zip", (target,), "write", target)
    elif argv[1:4] != ["l", "-slt", "-sccUTF-8"]:
        _deny()


def run_7zip(action: str, archive: Path, dest: Path | None = None):
    """Run just the two fixed forms. Member checks belong to the archive caller."""
    if action == "list" and dest is None:
        options = ["l", "-slt", "-sccUTF-8"]
    elif action == "extract" and dest is not None:
        options = ["x", "-y", "-o" + os.fspath(dest)]
    else:
        _deny()
    argv = [SEVEN_ZIP, *options, "--", os.fspath(archive)]
    _check_7zip(argv)
    cwd = os.path.dirname(SEVEN_ZIP)
    with _permit(argv, cwd):
        return subprocess.run(argv, executable=SEVEN_ZIP, cwd=cwd, capture_output=True,
                              stdin=subprocess.DEVNULL,
                              timeout=8 if action == "list" else 120,
                              creationflags=subprocess.CREATE_NO_WINDOW)


def restart_self(**kwargs):
    """A clean GUI entry, never a replay of file, URI, CLI or worker input."""
    frozen = getattr(sys, "frozen", False)
    env = {key: value for key, value in os.environ.items() if not key.startswith(("_MEI", "_PYI"))}
    options = {"env": env, "close_fds": True}
    if os.name == "nt":
        options["creationflags"] = 0x208  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    if not fork_policy.enabled():
        return subprocess.Popen([sys.executable, *(sys.argv[1:] if frozen else sys.argv)], **options)
    if kwargs:
        _deny()
    argv = [sys.executable] if frozen else [sys.executable, "-m", "cdumm.main"]
    cwd = os.path.dirname(sys.executable) if frozen else str(Path(__file__).resolve().parents[1])
    with _permit(argv, cwd):
        return subprocess.Popen(argv, executable=sys.executable, cwd=cwd, **options)


class _WorkerArgs(list):
    """Keep the platform helper's list API and an independent dispatch snapshot."""

    def __init__(self, exe, args):
        super().__init__(args)
        self.expected = exe, tuple(self)


def _validate_worker_args(verb, tail):
    # Task 6 will check the locked game and library here.
    if any(type(arg) is not str or "\0" in arg for arg in tail):
        _deny("QProcess.start")


def start_worker(proc, exe, args):
    if fork_policy.enabled():
        prefix = [] if getattr(sys, "frozen", False) else ["-m", "cdumm.main"]
        prefix.append("--worker")
        reader = None
        if hasattr(proc, "readChannelFinished"):
            from cdumm import fork_window

            verb = next((value for flag, value in zip(args, args[1:])
                         if flag == "--worker"), "")
            reader = fork_window.attach(proc, verb)
        try:
            if (guard.stage_only() or type(args) is not _WorkerArgs or exe != sys.executable
                    or (hasattr(proc, "nativeArguments") and proc.nativeArguments())
                    or not os.path.isabs(exe) or (exe, tuple(args)) != args.expected
                    or args[:len(prefix)] != prefix or len(args) <= len(prefix)
                    or args[len(prefix)] not in _WORKERS):
                _deny("QProcess.start")
            args = list(args.expected[1])
            _validate_worker_args(args[len(prefix)], args[len(prefix) + 1:])
        except guard.PolicyRefusal as exc:
            if reader is None:
                raise
            fork_window.claim(exc.sequence)
            reader.fail_start(str(exc))
            return
    proc.start(exe, args)


def open_external(url):
    if not fork_policy.enabled():
        if isinstance(url, str):
            import webbrowser
            return webbrowser.open(url)
        from PySide6.QtGui import QDesktopServices
        return QDesktopServices.openUrl(url)
    try:
        address = url if isinstance(url, str) else url.toString()
        parsed = urlsplit(address)
        # Never put a query, credentials, fragment or SSO identifier in logs.
        drive_path = len(parsed.scheme) == 1 and not parsed.netloc
        remote = (parsed.scheme or parsed.netloc) and parsed.scheme != "file" and not drive_path
        private = (
            parsed.username is not None or parsed.password is not None
            or (not drive_path and (parsed.query or parsed.fragment))
            or (remote and ((parsed.hostname or "").startswith("sso.")
                            or "sso" in parsed.path.lower().split("/")))
        )
        public = "[private address]" if private else address
        logging.getLogger(__name__).info("External link disabled. Address for copying: %s", public)
        from PySide6.QtCore import QThread
        from PySide6.QtWidgets import QApplication
        app = QApplication.instance()
        on_ui = isinstance(app, QApplication) and app.thread() == QThread.currentThread()
        try:
            if on_ui:
                QApplication.clipboard().setText(address)
        finally:
            from cdumm import fork_window

            fork_window.note(address, public, copy_on_tick=not on_ui)
    except Exception:
        pass  # best effort, including headless and shutdown paths
    return False
