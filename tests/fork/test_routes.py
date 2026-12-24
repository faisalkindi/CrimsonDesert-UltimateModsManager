from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QObject

from tests.fork.bed import make_20703_game, tree_state
from tests.fork.conftest import WorkerFailure, run_worker


def _protected_trees(bed):
    return tuple(tree_state(path) for path in
                 (bed.root, bed.dmm, bed.save_root.parent))


def test_real_worker_self_check(tmp_path: Path):
    bed = make_20703_game(tmp_path)
    before = _protected_trees(bed)
    lines = run_worker(bed, "self_check", timeout=30)
    assert len(lines) == 1
    assert lines[0]["type"] == "done" and lines[0]["ok"]
    assert _protected_trees(bed) == before


def test_real_worker_unknown_command(tmp_path: Path):
    bed = make_20703_game(tmp_path)
    before = _protected_trees(bed)
    with pytest.raises(WorkerFailure) as raised:
        run_worker(bed, "not_a_worker_command", timeout=30)
    failure = raised.value
    assert failure.status == 1 and not failure.timed_out
    assert failure.lines == [{"type": "error",
                              "blocked": [],
                              "msg": "Unknown worker command: not_a_worker_command"}]
    assert _protected_trees(bed) == before


def test_worker_timeout_kills_its_process_tree(tmp_path: Path, monkeypatch):
    bed = make_20703_game(tmp_path)
    root = bed.root.parent
    child_pid_file = root / "worker-child.pid"
    (root / "sitecustomize.py").write_text(
        "import os, subprocess, sys, time\n"
        "if os.environ.get('CDUMM_FORK_TEST_HANG') == '1' and '--worker' in sys.argv:\n"
        " p=subprocess.Popen([sys.executable,'-B','-c',\"import os,time; open(os.environ['CDUMM_FORK_CHILD_PID_FILE'],'w').write(str(os.getpid())); time.sleep(60)\"])\n"
        " time.sleep(60)\n", encoding="utf-8")
    monkeypatch.setenv("CDUMM_FORK_TEST_HANG", "1")
    monkeypatch.setenv("CDUMM_FORK_CHILD_PID_FILE", str(child_pid_file))
    before = _protected_trees(bed)
    with pytest.raises(WorkerFailure) as raised:
        run_worker(bed, "self_check", timeout=10)
    failure = raised.value
    assert failure.timed_out
    assert failure.status is not None and failure.lines == []
    assert _protected_trees(bed) == before
    assert child_pid_file.is_file()
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
        child = kernel32.OpenProcess(0x00100000, False, int(child_pid_file.read_text()))
        if child:
            try:
                assert kernel32.WaitForSingleObject(child, 0) == 0
            finally:
                kernel32.CloseHandle(child)


def test_window_apply_and_snapshot_dispatch_is_recorded(tmp_path: Path, dispatch_capture):
    from cdumm.gui.fluent_window import CdummWindow

    bed = make_20703_game(tmp_path)
    window = QObject()
    tip = SimpleNamespace(setContent=lambda *_: None, setState=lambda *_: None)
    before = _protected_trees(bed)
    apply_args = ["apply", str(bed.root), str(bed.vanilla), str(bed.database), "0"]
    snapshot_args = ["snapshot", str(bed.root), str(bed.database)]
    CdummWindow._run_qprocess(window, apply_args, tip, lambda _msgs: None)
    CdummWindow._run_qprocess(window, snapshot_args, tip, lambda _msgs: None)

    expected = [
        ["--worker", *apply_args],
        ["--worker", *snapshot_args],
    ]
    assert [entry[0] for entry in dispatch_capture["commands"]] == expected
    assert [entry[2] for entry in dispatch_capture["commands"]] == [
        ["-m", "cdumm.main", *expected[0]],
        ["-m", "cdumm.main", *expected[1]],
    ]
    assert [item["arguments"] for item in dispatch_capture["starts"]] == [
        dispatch_capture["commands"][0][2], dispatch_capture["commands"][1][2]]
    assert [item["program"] for item in dispatch_capture["starts"]] == [sys.executable] * 2
    assert all(item["working_directory"] == "" for item in dispatch_capture["starts"])
    for item in dispatch_capture["starts"]:
        observed_env = dict(entry.split("=", 1) for entry in item["environment"] if "=" in entry)
        for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
            assert Path(observed_env[name]).resolve() == Path(os.environ[name]).resolve()
    assert _protected_trees(bed) == before
