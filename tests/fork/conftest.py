"""Process and import isolation for tests of the companion fork."""
from __future__ import annotations

import atexit
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

_override = os.environ.get("CDUMM_FORK_TEST_ROOT")
for key in tuple(os.environ):
    if key.startswith("CDUMM_"):
        os.environ.pop(key, None)

_repo = Path(__file__).resolve().parents[2]
_process_root = Path(_override) if _override else Path(tempfile.mkdtemp(prefix="cdumm-fork-"))
_process_root.mkdir(parents=True, exist_ok=True)
if not _override:
    atexit.register(shutil.rmtree, _process_root, ignore_errors=True)
_profile = _process_root / "Profile"
_temp = _process_root / "Temp"
_profile.mkdir(parents=True, exist_ok=True)
_temp.mkdir(parents=True, exist_ok=True)
for _name, _path in (("HOME", _profile), ("USERPROFILE", _profile),
                     ("APPDATA", _profile / "AppData" / "Roaming"),
                     ("LOCALAPPDATA", _profile / "AppData" / "Local"),
                     ("TEMP", _temp), ("TMP", _temp), ("TMPDIR", _temp)):
    _path.mkdir(parents=True, exist_ok=True)
    os.environ[_name] = str(_path)
os.environ["QT_QPA_PLATFORM"] = "offscreen"
os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
os.environ["PYTHONPATH"] = str(_repo / "src")
os.environ["CDUMM_FORK_POLICY"] = "1"
tempfile.tempdir = None


def _profile_env_isolated(env: dict[str, str], allowed_roots: tuple[Path, ...]) -> bool:
    names = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR")
    for name in names:
        value = env.get(name)
        if not value:
            return False
        try:
            resolved = Path(value).resolve()
            if not any(resolved.is_relative_to(root.resolve()) for root in allowed_roots):
                return False
        except (OSError, ValueError):
            return False
    return True


class WorkerFailure(AssertionError):
    def __init__(self, message: str, *, lines: list[dict], status: int | None,
                 stderr: str, timed_out: bool, raw_lines: list[str] | None = None):
        super().__init__(message)
        self.lines = lines
        self.status = status
        self.stderr = stderr
        self.timed_out = timed_out
        self.raw_lines = raw_lines or []


def run_worker(bed, command: str, *args: str, timeout: float = 30) -> list[dict]:
    """Run one real CDUMM worker with all profile paths inside this fixture bed."""
    import json

    root = bed.root.parent
    profile = root / "Profile"
    roaming = profile / "AppData" / "Roaming"
    local = root / "Local"
    temp_root = root / "Temp"
    for path in (profile, roaming, local, temp_root):
        path.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    source_path = str(_repo / "src")
    if env.get("CDUMM_FORK_TEST_HANG") == "1":
        source_path = str(root) + os.pathsep + source_path
    env.update({"HOME": str(profile), "USERPROFILE": str(profile),
                "APPDATA": str(roaming), "LOCALAPPDATA": str(local),
                "TEMP": str(temp_root), "TMP": str(temp_root),
                "TMPDIR": str(temp_root), "CDUMM_FORK_POLICY": "1",
                "PYTHONPATH": source_path, "QT_QPA_PLATFORM": "offscreen"})
    argv = [sys.executable, "-B", "-m", "cdumm.main", "--worker", command,
            *(str(arg) for arg in args)]
    process = subprocess.Popen(argv, cwd=str(_repo), env=env,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, encoding="utf-8", errors="replace")
    job = None
    if os.name == "nt":
        job = _attach_kill_on_close_job(process)
    timed_out = False
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        if job is not None:
            _terminate_job(job)
        else:
            process.kill()
        stdout, stderr = process.communicate()
    finally:
        if job is not None:
            _close_job(job)
    parsed: list[dict] = []
    raw_lines: list[str] = []
    for raw in stdout.splitlines():
        raw_lines.append(raw)
        try:
            value = json.loads(raw)
        except json.JSONDecodeError:
            raise WorkerFailure("worker emitted non-JSON output", lines=parsed,
                                status=process.returncode, stderr=stderr,
                                timed_out=timed_out, raw_lines=raw_lines) from None
        if not isinstance(value, dict):
            raise WorkerFailure("worker emitted a non-object JSON line", lines=parsed,
                                status=process.returncode, stderr=stderr,
                                timed_out=timed_out, raw_lines=raw_lines)
        parsed.append(value)
    if timed_out or process.returncode != 0:
        raise WorkerFailure("worker timed out" if timed_out else "worker failed",
                            lines=parsed, status=process.returncode, stderr=stderr,
                            timed_out=timed_out, raw_lines=raw_lines)
    return parsed


def _attach_kill_on_close_job(process):
    import ctypes
    from ctypes import wintypes

    class BasicLimit(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64), ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD), ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD), ("SchedulingClass", wintypes.DWORD)]

    class IoCounters(ctypes.Structure):
        _fields_ = [(name, ctypes.c_uint64) for name in
                    ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                     "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class ExtendedLimit(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BasicLimit), ("IoInfo", IoCounters),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.argtypes = (ctypes.c_void_p, wintypes.LPCWSTR)
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.SetInformationJobObject.argtypes = (wintypes.HANDLE, ctypes.c_int,
                                                 ctypes.c_void_p, wintypes.DWORD)
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = (wintypes.HANDLE, wintypes.HANDLE)
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    job = kernel32.CreateJobObjectW(None, None)
    info = ExtendedLimit()
    info.BasicLimitInformation.LimitFlags = 0x2000
    if (not job or not kernel32.SetInformationJobObject(job, 9, ctypes.byref(info),
                                                        ctypes.sizeof(info))
            or not kernel32.AssignProcessToJobObject(job, wintypes.HANDLE(process._handle))):
        error = ctypes.get_last_error()
        if job:
            kernel32.CloseHandle(job)
        raise ctypes.WinError(error)
    return job


def _terminate_job(job):
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.TerminateJobObject.argtypes = (ctypes.c_void_p, ctypes.c_uint32)
    kernel32.TerminateJobObject.restype = ctypes.c_int
    kernel32.TerminateJobObject(job, 1)


def _close_job(job):
    import ctypes
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CloseHandle.argtypes = (ctypes.c_void_p,)
    kernel32.CloseHandle.restype = ctypes.c_int
    kernel32.CloseHandle(job)


@pytest.fixture(autouse=True)
def _runtime_plugin_test_isolation(monkeypatch):
    """Keep synthetic fork cases independent and retain the real build gate."""
    from cdumm.engine import runtime_apply

    monkeypatch.setattr(runtime_apply, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: None)


@pytest.fixture(autouse=True)
def _fork_environment():
    """Keep all fork cases on the policy-enabled synthetic test environment."""
    assert os.environ["CDUMM_FORK_POLICY"] == "1"
    assert os.environ["QT_QPA_PLATFORM"] == "offscreen"
    root = Path(os.environ["HOME"]).parent
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
        assert Path(os.environ[name]).resolve().is_relative_to(root.resolve())
    yield


@pytest.fixture(autouse=True)
def _deny_external_integration(monkeypatch, tmp_path_factory):
    """Deny network and process/registry access outside checked Python children."""
    def denied(message):
        def deny(*args, **kwargs):
            raise AssertionError(message)
        return deny

    deny_network = denied("fork tests must not open network connections")
    deny_registry = denied("fork tests must not access the Windows registry")
    deny_process = denied("fork tests must not start an external process")
    allowed_roots = (_process_root, tmp_path_factory.getbasetemp())

    monkeypatch.setattr(socket, "create_connection", deny_network)
    monkeypatch.setattr(socket.socket, "connect", deny_network)
    monkeypatch.setattr(socket.socket, "connect_ex", deny_network)

    real_popen = subprocess.Popen

    def checked_popen(command, *args, **kwargs):
        argv = command if isinstance(command, (list, tuple)) else [command]
        executable = str(argv[0]) if argv else ""
        try:
            is_python = Path(executable).resolve() == Path(sys.executable).resolve()
        except OSError:
            is_python = False
        child_env = kwargs.get("env") or os.environ
        redirected = _profile_env_isolated(child_env, allowed_roots)
        arguments = [str(argument) for argument in argv[1:]]
        checked_entry = (
            "-c" in arguments
            or arguments[:3] == ["-B", "-m", "cdumm.main"]
            or arguments[:4] == ["-B", "-m", "cdumm.main", "--worker"]
        )
        if not is_python or not redirected or not checked_entry:
            raise AssertionError(f"unapproved process dispatch: {command!r}")
        return real_popen(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", checked_popen)
    from PySide6 import QtCore

    real_qprocess_start = QtCore.QProcess.start

    def checked_qprocess_start(process, program=None, *args, **kwargs):
        configured = program is None
        selected_program = process.program() if configured else program
        try:
            is_python = Path(str(selected_program)).resolve() == Path(sys.executable).resolve()
        except OSError:
            is_python = False
        if not is_python:
            raise AssertionError(f"unapproved QProcess program: {selected_program!r}")
        qenv = process.processEnvironment().toStringList()
        child_env = dict(item.split("=", 1) for item in qenv if "=" in item)
        if not child_env:
            child_env = dict(os.environ)
        if not _profile_env_isolated(child_env, allowed_roots):
            raise AssertionError("QProcess profile variables must resolve inside the test root")
        if configured:
            return real_qprocess_start(process, *args, **kwargs)
        return real_qprocess_start(process, program, *args, **kwargs)

    monkeypatch.setattr(QtCore.QProcess, "start", checked_qprocess_start)
    monkeypatch.setattr(QtCore.QProcess, "startDetached", deny_process)
    from PySide6 import QtGui, QtNetwork
    monkeypatch.setattr(QtGui.QDesktopServices, "openUrl", denied("fork tests must not open external URLs"))
    for cls, method in ((QtNetwork.QTcpSocket, "connectToHost"),
                        (QtNetwork.QUdpSocket, "connectToHost"),
                        (QtNetwork.QNetworkAccessManager, "get"),
                        (QtNetwork.QNetworkAccessManager, "post")):
        monkeypatch.setattr(cls, method, deny_network)
    monkeypatch.setattr(os, "system", deny_process)
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", denied("fork tests must not open a browser"))
    if hasattr(os, "startfile"):
        monkeypatch.setattr(os, "startfile", deny_process)
    try:
        import winreg
    except ImportError:
        return
    for name in ("OpenKey", "OpenKeyEx", "CreateKey", "CreateKeyEx", "DeleteKey",
                 "SetValue", "SetValueEx", "DeleteValue", "DeleteKeyEx", "ConnectRegistry"):
        if hasattr(winreg, name):
            monkeypatch.setattr(winreg, name, deny_registry)


@pytest.fixture(autouse=True)
def _restore_cached_paths(monkeypatch):
    import tempfile as tempfile_module

    from cdumm import cli, main
    from cdumm.engine import cdmods_paths, game_monitor
    old_cwd = Path.cwd()
    old_tempdir = tempfile_module.tempdir
    values = ((main, "APP_DATA_DIR"), (cli, "APP_DATA_DIR"),
              (cdmods_paths, "_APP_DATA_DIR"), (game_monitor, "CRASH_DUMP_DIR"))
    originals = [(module, attr, getattr(module, attr)) for module, attr in values]
    from cdumm import platform
    from cdumm.storage import game_finder
    calls = {"find_game_directories": 0, "app_data_dir": 0}
    monkeypatch.setattr(game_finder, "find_game_directories",
                        lambda: calls.__setitem__("find_game_directories", calls["find_game_directories"] + 1) or [])
    def app_data_stub():
        calls["app_data_dir"] += 1
        return Path(os.environ["LOCALAPPDATA"]) / "cdumm"
    monkeypatch.setattr(platform, "app_data_dir", app_data_stub)
    yield_calls = calls
    try:
        yield yield_calls
    finally:
        os.chdir(old_cwd)
        tempfile_module.tempdir = old_tempdir
        for module, attr, value in originals:
            setattr(module, attr, value)


@pytest.fixture
def dispatch_capture(monkeypatch):
    """Capture the real window worker-command translation and QProcess request."""
    from PySide6 import QtCore

    from cdumm import platform
    from cdumm.gui import fluent_window

    records = {"commands": [], "starts": []}
    real_worker_command = platform.worker_command

    def worker_command(args):
        result = real_worker_command(args)
        records["commands"].append((list(args), result[0], list(result[1])))
        return result

    def qprocess_start(process, program=None, arguments=None, *args, **kwargs):
        environment = process.processEnvironment().toStringList()
        if not environment:
            environment = [f"{key}={value}" for key, value in os.environ.items()]
        records["starts"].append({
            "program": process.program() if program is None else str(program),
            "arguments": process.arguments() if arguments is None else list(arguments),
            "working_directory": process.workingDirectory(),
            "environment": environment,
        })

    monkeypatch.setattr(fluent_window, "worker_command", worker_command)
    monkeypatch.setattr(QtCore.QProcess, "start", qprocess_start)
    return records
