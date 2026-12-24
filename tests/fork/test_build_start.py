from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import time
import types
from pathlib import Path

import pytest

from tests.fork.trial_profile import TrialPreflightError, trial_profile

REPO = Path(__file__).resolve().parents[2]


def _isolated_subprocess_env(tmp_path: Path, *, policy: str | None = None) -> dict[str, str]:
    env = os.environ.copy()
    for name in tuple(env):
        if name.startswith("CDUMM_"):
            env.pop(name)
    profile = tmp_path / "profile"
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR"):
        directory = profile / name.lower()
        directory.mkdir(parents=True, exist_ok=True)
        env[name] = str(directory)
    env["PYTHONPATH"] = os.pathsep.join((str(REPO / "src"), str(REPO)))
    env["QT_QPA_PLATFORM"] = "offscreen"
    if policy is not None:
        env["CDUMM_FORK_POLICY"] = policy
    return env


def _profile(tmp_path: Path):
    run = tmp_path / "run"
    state = run / "Profile" / "AppData" / "Local" / "cdumm"
    game = run / "Game"
    library = run / "Library"
    trial = run / "Trial"
    backup = run / "Backup"
    real = tmp_path / "real"
    for folder in (state, game / "bin64", game / "CDMods", library, trial,
                   backup, real / "bin64", real / "meta"):
        folder.mkdir(parents=True, exist_ok=True)
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(b"inert")
    (state / ".wizard_done").write_text("done", encoding="utf-8")
    (state / "game_dir.txt").write_text(str(game), encoding="utf-8")
    (state / "cdmods_path.txt").write_text(str(library), encoding="utf-8")
    (trial / "CDUMM.exe").write_bytes(b"trial exe")
    (real / "bin64" / "winmm.dll").write_bytes(b"loader")
    (real / "meta" / "0.papgt").write_bytes(b"signed index")
    (backup / "winmm.dll").write_bytes(b"loader")
    return run, state, game, library, trial, backup, real


def _run(tmp_path, *, discovery=None, spawn=None):
    run, state, game, library, trial, backup, real = _profile(tmp_path)
    starts = []

    def launch(exe, cwd):
        starts.append((exe, cwd))
        if spawn:
            spawn(exe, cwd)

    result = trial_profile(
        run_root=run,
        state_root=state,
        game_root=game,
        library_root=library,
        trial_root=trial,
        backup_root=backup,
        real_game_root=real,
        discovery=discovery or list,
        spawn=launch,
    )
    return result, starts, (run, state, game, library, trial, backup, real)


@pytest.mark.parametrize("fault", [
    "missing_marker", "escaped_path", "linked_pointer", "missing_wizard",
    "legacy_db", "unexpected_hit", "probe_exception", "bad_backup",
])
def test_trial_profile_rejects_unsafe_start(tmp_path, fault):
    run, state, game, library, trial, backup, real = _profile(tmp_path)
    if fault == "missing_marker":
        (state / "game_dir.txt").unlink()
    elif fault == "escaped_path":
        (state / "game_dir.txt").write_text(str(real), encoding="utf-8")
    elif fault == "linked_pointer":
        pointer = state / "game_dir.txt"
        pointer.unlink()
        try:
            pointer.symlink_to(state / "target.txt")
        except (OSError, NotImplementedError) as error:
            pytest.skip(f"symlink creation is unavailable: {error}")
        (state / "target.txt").write_text(str(game), encoding="utf-8")
    elif fault == "missing_wizard":
        (state / ".wizard_done").unlink()
    elif fault == "legacy_db":
        (state / "cdumm.db").write_bytes(b"legacy")
    elif fault == "bad_backup":
        (backup / "winmm.dll").write_bytes(b"wrong")

    starts = []

    def launch(exe, cwd):
        starts.append((exe, cwd))

    discovery = (lambda: [real]) if fault == "unexpected_hit" else list
    if fault == "probe_exception":
        def discovery():
            raise OSError("probe failed")

    rejected = False
    try:
        trial_profile(
            run_root=run,
            state_root=state,
            game_root=game,
            library_root=library,
            trial_root=trial,
            backup_root=backup,
            real_game_root=real,
            discovery=discovery,
            spawn=launch,
        )
    except TrialPreflightError:
        rejected = True

    assert starts == [], f"unsafe case {fault} reached spawn"
    assert rejected, f"unsafe case {fault} was accepted"


def test_trial_profile_good_case_uses_stub_and_compares_both_files(tmp_path):
    result, starts, roots = _run(tmp_path)
    trial = roots[4]

    assert result.started
    assert not result.crashed
    assert result.changed_files == ()
    assert starts == [(trial / "CDUMM.exe", trial.resolve())]


@pytest.mark.parametrize("changed", ["loader", "index"])
def test_trial_profile_reports_changed_real_files_without_repair(tmp_path, changed):
    def modify(exe, cwd):
        target = roots[6] / ("bin64/winmm.dll" if changed == "loader" else "meta/0.papgt")
        target.write_bytes(b"changed by stub")

    roots = _profile(tmp_path)
    run, state, game, library, trial, backup, real = roots
    starts = []

    def launch(exe, cwd):
        starts.append((exe, cwd))
        modify(exe, cwd)

    result = trial_profile(
        run_root=run,
        state_root=state,
        game_root=game,
        library_root=library,
        trial_root=trial,
        backup_root=backup,
        real_game_root=real,
        discovery=list,
        spawn=launch,
    )

    assert result.changed_files == (("winmm.dll",) if changed == "loader" else ("0.papgt",))
    assert (real / "bin64" / "winmm.dll").read_bytes() == (
        b"changed by stub" if changed == "loader" else b"loader")


def test_trial_profile_crash_still_compares_and_never_repairs(tmp_path):
    roots = _profile(tmp_path)
    real = roots[6]

    def crash_after_change(exe, cwd):
        (real / "meta" / "0.papgt").write_bytes(b"changed before crash")
        raise RuntimeError("simulated close")

    result, starts, _ = _run(tmp_path, spawn=crash_after_change)

    assert result.started and result.crashed
    assert result.changed_files == ("0.papgt",)
    assert (real / "meta" / "0.papgt").read_bytes() == b"changed before crash"
    assert len(starts) == 1


def test_self_check_reports_native_and_parser_failures(monkeypatch):
    from cdumm import worker_process

    emitted = []
    monkeypatch.setattr(worker_process, "_emit", lambda payload: emitted.append(payload))
    monkeypatch.setattr(
        "cdumm.fork_policy.native_status",
        lambda: {"ok": False, "errors": {"exports": "missing callable"}},
    )
    monkeypatch.setattr(
        "cdumm.engine.skill_writer._get_parser", lambda: object())

    with pytest.raises(SystemExit) as error:
        worker_process._run_self_check()

    assert error.value.code == 1
    assert emitted == [{
        "type": "done",
        "ok": False,
        "cdumm_native": False,
        "skill_parser": True,
        "errors": {"exports": "missing callable"},
    }]


def test_self_check_accepts_the_upstream_none_emit_return(monkeypatch):
    from cdumm import worker_process

    emitted = []
    monkeypatch.setattr(
        "cdumm.fork_policy.native_status",
        lambda: {"ok": True, "errors": {}},
    )
    monkeypatch.setattr(
        "cdumm.engine.skill_writer._get_parser", lambda: object())

    monkeypatch.setattr(worker_process, "_emit", lambda payload: emitted.append(payload))

    worker_process._run_self_check()

    assert emitted[0]["type"] == "done" and emitted[0]["ok"]


@pytest.mark.parametrize("parser", [None, RuntimeError("parser failed")])
def test_self_check_rejects_unavailable_or_broken_parser(monkeypatch, parser):
    from cdumm import worker_process

    emitted = []
    monkeypatch.setattr(
        "cdumm.fork_policy.native_status",
        lambda: {"ok": True, "errors": {}})
    if isinstance(parser, Exception):
        def fail_parser():
            raise parser
        monkeypatch.setattr("cdumm.engine.skill_writer._get_parser", fail_parser)
    else:
        monkeypatch.setattr(
            "cdumm.engine.skill_writer._get_parser", lambda: parser)
    monkeypatch.setattr(worker_process, "_emit", lambda payload: emitted.append(payload))

    with pytest.raises(SystemExit) as error:
        worker_process._run_self_check()

    assert error.value.code == 1
    assert emitted[0]["ok"] is False
    assert emitted[0]["skill_parser"] is False
    assert "skill_parser" in emitted[0]["errors"]


def test_worker_refuses_to_start_without_stdout(monkeypatch):
    from cdumm import worker_process

    monkeypatch.setattr(worker_process, "sys", types.SimpleNamespace(stdout=None))

    with pytest.raises(SystemExit) as error:
        worker_process.worker_main(["self_check"])

    assert error.value.code == 1


def test_bind_stdio_keeps_valid_text_streams(monkeypatch):
    from cdumm import fork_policy

    stdout = types.SimpleNamespace(write=lambda value: None, flush=lambda: None)
    stderr = types.SimpleNamespace(write=lambda value: None, flush=lambda: None)
    fake_system = types.SimpleNamespace(stdout=stdout, stderr=stderr, frozen=True)
    monkeypatch.setattr(fork_policy, "sys", fake_system)
    monkeypatch.setattr(
        fork_policy, "_duplicate_inherited_pipe",
        lambda number: pytest.fail("valid stream was replaced"))

    fork_policy.bind_stdio()

    assert fake_system.stdout is stdout
    assert fake_system.stderr is stderr


def test_bind_stdio_wraps_only_injected_pipe_handles(monkeypatch):
    from cdumm import fork_policy

    fake_system = types.SimpleNamespace(stdout=None, stderr=None, frozen=True)
    monkeypatch.setattr(fork_policy, "sys", fake_system)
    calls = []

    def duplicate(number):
        calls.append(number)
        return types.SimpleNamespace(write=lambda value: None, flush=lambda: None)

    monkeypatch.setattr(fork_policy, "_duplicate_inherited_pipe", duplicate)
    fork_policy.bind_stdio()

    assert calls == [0xFFFFFFF5, 0xFFFFFFF4]
    assert fake_system.stdout is not None and fake_system.stderr is not None


def test_bind_stdio_is_unchanged_when_policy_is_disabled(monkeypatch):
    from cdumm import fork_policy

    fake_system = types.SimpleNamespace(stdout=None, stderr=None, frozen=False)
    monkeypatch.setattr(fork_policy, "sys", fake_system)
    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    monkeypatch.setattr(
        fork_policy, "_duplicate_inherited_pipe",
        lambda number: pytest.fail("disabled policy must not replace streams"))

    assert not fork_policy.enabled()
    fork_policy.bind_stdio()

    assert fake_system.stdout is None
    assert fake_system.stderr is None


def test_frozen_policy_ignores_the_disable_environment_variable(monkeypatch):
    from cdumm import fork_policy

    monkeypatch.setattr(
        fork_policy, "sys", types.SimpleNamespace(frozen=True))
    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")

    assert fork_policy.enabled()


def test_pipe_duplicate_is_noninheritable_and_closes_the_owned_descriptor(monkeypatch):
    import ctypes

    from cdumm import fork_policy

    inherit_flags = []
    closed_handles = []

    class Function:
        def __init__(self, callback):
            self.callback = callback

        def __call__(self, *args):
            return self.callback(*args)

    def duplicate(_source_process, _source, _target_process, output,
                  _access, inheritable, _options):
        inherit_flags.append(inheritable)
        output._obj.value = 1234
        return 1

    kernel32 = types.SimpleNamespace(
        GetStdHandle=Function(lambda number: 100),
        GetFileType=Function(lambda handle: 3),
        GetCurrentProcess=Function(lambda: 200),
        DuplicateHandle=Function(duplicate),
        CloseHandle=Function(lambda handle: closed_handles.append(handle)),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, use_last_error: kernel32)

    class BinaryStream:
        closed = False

        def close(self):
            self.closed = True

    binary = BinaryStream()
    msvcrt_module = types.ModuleType("msvcrt")
    msvcrt_module.open_osfhandle = lambda handle, flags: 55
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt_module)
    monkeypatch.setattr(fork_policy.os, "fdopen", lambda descriptor, mode, closefd: binary)
    monkeypatch.setattr(
        fork_policy.io, "TextIOWrapper",
        lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError("wrapper failed")))

    assert fork_policy._duplicate_inherited_pipe(0xFFFFFFF5) is None
    assert inherit_flags == [False]
    assert binary.closed
    assert closed_handles == []


@pytest.mark.parametrize("file_type", [1, 2])
def test_duplicate_inherited_pipe_ignores_disk_and_console_handles(
        monkeypatch, file_type):
    import ctypes

    from cdumm import fork_policy

    calls = []

    class Function:
        def __init__(self, callback):
            self.callback = callback
        def __call__(self, *args):
            return self.callback(*args)

    kernel32 = types.SimpleNamespace(
        GetStdHandle=Function(lambda number: 100),
        GetFileType=Function(lambda handle: file_type),
        GetCurrentProcess=Function(lambda: 200),
        DuplicateHandle=Function(lambda *args: calls.append(args)),
        CloseHandle=Function(lambda handle: None),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, use_last_error: kernel32)

    assert fork_policy._duplicate_inherited_pipe(0xFFFFFFF5) is None
    assert calls == []


@pytest.mark.parametrize("failure", ["open", "fdopen"])
def test_duplicate_inherited_pipe_closes_handle_on_setup_failure(
        monkeypatch, failure):
    import ctypes

    from cdumm import fork_policy

    closed_handles = []
    closed_descriptors = []

    class Function:
        def __init__(self, callback):
            self.callback = callback
        def __call__(self, *args):
            return self.callback(*args)

    def duplicate(_source_process, _source, _target_process, output,
                  _access, _inheritable, _options):
        output._obj.value = 1234
        return 1

    kernel32 = types.SimpleNamespace(
        GetStdHandle=Function(lambda number: 100),
        GetFileType=Function(lambda handle: 3),
        GetCurrentProcess=Function(lambda: 200),
        DuplicateHandle=Function(duplicate),
        CloseHandle=Function(lambda handle: closed_handles.append(handle)),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, use_last_error: kernel32)
    msvcrt_module = types.ModuleType("msvcrt")
    if failure == "open":
        msvcrt_module.open_osfhandle = lambda handle, flags: (
            _ for _ in ()).throw(OSError("open failed"))
        monkeypatch.setattr(
            fork_policy.os, "close", lambda descriptor: closed_descriptors.append(descriptor))
    else:
        msvcrt_module.open_osfhandle = lambda handle, flags: 55
        monkeypatch.setattr(
            fork_policy.os, "fdopen",
            lambda descriptor, mode, closefd: (_ for _ in ()).throw(
                OSError("fdopen failed")))
        monkeypatch.setattr(
            fork_policy.os, "close", lambda descriptor: closed_descriptors.append(descriptor))
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt_module)

    assert fork_policy._duplicate_inherited_pipe(0xFFFFFFF5) is None
    if failure == "open":
        assert [handle.value for handle in closed_handles] == [1234]
        assert closed_descriptors == []
    else:
        assert closed_descriptors == [55]
        assert closed_handles == []


def test_duplicate_inherited_pipe_returns_utf8_text_stream(monkeypatch):
    import ctypes

    from cdumm import fork_policy

    class Function:
        def __init__(self, callback):
            self.callback = callback
        def __call__(self, *args):
            return self.callback(*args)

    def duplicate(_source_process, _source, _target_process, output,
                  _access, _inheritable, _options):
        output._obj.value = 1234
        return 1

    kernel32 = types.SimpleNamespace(
        GetStdHandle=Function(lambda number: 100),
        GetFileType=Function(lambda handle: 3),
        GetCurrentProcess=Function(lambda: 200),
        DuplicateHandle=Function(duplicate),
        CloseHandle=Function(lambda handle: None),
    )
    monkeypatch.setattr(ctypes, "WinDLL", lambda name, use_last_error: kernel32)
    msvcrt_module = types.ModuleType("msvcrt")
    msvcrt_module.open_osfhandle = lambda handle, flags: 55
    monkeypatch.setitem(sys.modules, "msvcrt", msvcrt_module)
    monkeypatch.setattr(fork_policy.os, "fdopen", lambda descriptor, mode, closefd: io.BytesIO())

    stream = fork_policy._duplicate_inherited_pipe(0xFFFFFFF5)

    assert isinstance(stream, io.TextIOWrapper)
    assert stream.encoding.lower().replace("-", "") == "utf8"
    stream.write("é")
    stream.flush()
    assert stream.buffer.getvalue().decode("utf-8") == "é"


def test_self_check_process_capture_subprocess_and_qprocess():
    import json
    import subprocess

    from PySide6.QtCore import QProcess, QProcessEnvironment

    repo = Path(__file__).resolve().parents[2]
    command = [sys.executable, "-B", "-m", "cdumm.main", "--worker", "self_check"]
    origin_probe = [sys.executable, "-B", "-c", "import cdumm; print(cdumm.__file__)"]
    origin = subprocess.run(
        origin_probe, cwd=repo, capture_output=True, text=True, timeout=30,
        check=False)
    assert Path(origin.stdout.strip()).resolve().is_relative_to(repo / "src")

    completed = subprocess.run(
        command, cwd=repo, capture_output=True, text=True, timeout=30,
        check=False)
    assert completed.returncode == 0
    subprocess_lines = [json.loads(line) for line in completed.stdout.splitlines()]
    assert len(subprocess_lines) == 1
    assert subprocess_lines[0]["type"] == "done" and subprocess_lines[0]["ok"]
    assert subprocess_lines[0]["errors"] == {}

    process = QProcess()
    process.setProgram(sys.executable)
    process.setArguments(origin_probe[1:])
    process.setWorkingDirectory(str(repo))
    process.setProcessEnvironment(QProcessEnvironment.systemEnvironment())
    process.start()
    assert process.waitForStarted(10000)
    assert process.waitForFinished(30000)
    assert process.exitCode() == 0
    qprocess_output = bytes(process.readAllStandardOutput()).decode("utf-8").strip()
    assert Path(qprocess_output).resolve().is_relative_to(repo / "src")

    process = QProcess()
    process.setProgram(sys.executable)
    process.setArguments(command[1:])
    process.setWorkingDirectory(str(repo))
    process.setProcessEnvironment(QProcessEnvironment.systemEnvironment())
    process.start()
    assert process.waitForStarted(10000)
    assert process.waitForFinished(30000)
    assert process.exitCode() == 0
    qprocess_lines = [json.loads(line) for line in bytes(
        process.readAllStandardOutput()).decode("utf-8").splitlines()]
    assert len(qprocess_lines) == 1
    assert qprocess_lines[0]["type"] == "done" and qprocess_lines[0]["ok"]
    assert qprocess_lines[0]["errors"] == {}


def _exercise_real_labels(expected_enabled: bool) -> None:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtWidgets import QApplication

    from cdumm import __version__, fork_policy
    from cdumm.gui.fluent_window import CdummWindow
    from cdumm.gui.pages.about_page import AboutPage
    from cdumm.i18n import tr

    assert fork_policy.enabled() is expected_enabled
    _app = QApplication.instance() or QApplication([])
    page = AboutPage()
    expected_version = __version__
    about_version = __version__ + ("+companion.1" if expected_enabled else "")
    expected_label = tr("about.version", version=about_version)
    assert page._version_label.text() == expected_label
    page.retranslate_ui()
    assert page._version_label.text() == expected_label

    class Panel:
        def widget(self, route_key):
            return None

    class Window:
        navigationInterface = types.SimpleNamespace(panel=Panel())

        def setWindowTitle(self, title):
            self.title = title

        def _fit_navigation(self):
            pass

    window = Window()
    for name in (
        "paz_mods_page", "asi_plugins_page", "activity_page", "settings_page",
        "about_page", "verify_state_page", "check_mods_page", "find_culprit_page",
        "inspect_mod_page", "fix_everything_page", "rescan_page", "game_data_page",
        "reshade_page", "bug_report_page",
    ):
        setattr(window, name, None)
    CdummWindow._retranslate_ui(window)
    if expected_enabled:
        assert window.title == "CDUMM Companion v3.17.36+companion.1"
    else:
        assert window.title == "CDUMM v3.17.36"


def test_constructor_and_tray_titles_use_policy_label():
    import ast

    source = (REPO / "src" / "cdumm" / "gui" / "fluent_window.py").read_text(
        encoding="utf-8")
    tree = ast.parse(source)
    title_calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in {"setWindowTitle", "setToolTip"}
        and ast.unparse(node).find("fork_policy.window_title") >= 0
    ]

    assert len(title_calls) == 3
    assert all("__version__" in ast.unparse(call) for call in title_calls)


def test_fork_labels_on_and_policy_off_in_a_separate_process(monkeypatch, tmp_path):
    monkeypatch.delenv("CDUMM_FORK_POLICY", raising=False)
    _exercise_real_labels(True)

    command = [
        sys.executable, "-B", "-c",
        (
            "from tests.fork.test_build_start import _exercise_real_labels; "
            "_exercise_real_labels(False)"
        ),
    ]
    completed = subprocess.run(
        command, cwd=REPO, env=_isolated_subprocess_env(tmp_path, policy="0"),
        capture_output=True, text=True, timeout=60, check=False)
    assert completed.returncode == 0, completed.stderr


def test_worker_rejects_missing_stdout_in_a_real_child(tmp_path):
    command = [
        sys.executable, "-B", "-c",
        (
            "import sys; from cdumm.worker_process import worker_main; "
            "sys.stdout = None; worker_main(['self_check'])"
        ),
    ]
    completed = subprocess.run(
        command, cwd=REPO, env=_isolated_subprocess_env(tmp_path),
        capture_output=True, text=True, timeout=30, check=False)
    assert completed.returncode == 1
    assert completed.stdout == ""


def test_worker_exits_one_when_stdout_and_stderr_are_unavailable(tmp_path):
    command = [
        sys.executable, "-B", "-c",
        (
            "import sys\n"
            "from cdumm import worker_process\n"
            "class Broken:\n"
            "    def write(self, value): raise BrokenPipeError()\n"
            "    def flush(self): raise BrokenPipeError()\n"
            "sys.stdout = Broken()\n"
            "sys.stderr = None\n"
            "worker_process.worker_main(['self_check'])\n"
        ),
    ]
    completed = subprocess.run(
        command, cwd=REPO, env=_isolated_subprocess_env(tmp_path),
        capture_output=True, text=True, timeout=30, check=False)
    assert completed.returncode == 1


def test_worker_exits_nonzero_when_final_output_pipe_is_closed(tmp_path):
    ready = tmp_path / "worker-ready.txt"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from cdumm import worker_process\n"
        "def delayed_terminal():\n"
        f"    Path({str(ready)!r}).write_text('ready', encoding='utf-8')\n"
        "    sys.stdin.readline()\n"
        "    worker_process._emit({'type': 'done', 'ok': True})\n"
        "worker_process._run_self_check = delayed_terminal\n"
        "worker_process.worker_main(['self_check'])\n"
    )
    process = subprocess.Popen(
        [sys.executable, "-B", "-c", code], cwd=REPO,
        env=_isolated_subprocess_env(tmp_path),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists(), "worker did not reach the terminal write"
        process.stdout.close()
        process.stdin.write(b"continue\n")
        process.stdin.flush()
        process.stdin.close()
        return_code = process.wait(timeout=20)
        stderr = process.stderr.read().decode("utf-8", errors="replace")
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
        if process.stdin and not process.stdin.closed:
            process.stdin.close()
        if process.stdout and not process.stdout.closed:
            process.stdout.close()
        if process.stderr and not process.stderr.closed:
            process.stderr.close()

    assert return_code == 1, stderr


def test_worker_self_check_uses_native_probe_when_policy_is_disabled(tmp_path):
    command = [
        sys.executable, "-B", "-m", "cdumm.main", "--worker", "self_check",
    ]
    completed = subprocess.run(
        command, cwd=REPO, env=_isolated_subprocess_env(tmp_path, policy="0"),
        capture_output=True, text=True, timeout=30, check=False)
    assert completed.returncode == 0, completed.stderr
    messages = [json.loads(line) for line in completed.stdout.splitlines()]
    assert len(messages) == 1
    assert messages[0]["type"] == "done" and messages[0]["ok"]
    assert messages[0]["cdumm_native"] is True
    assert "crimson_rs" not in messages[0]
