"""Companion process boundary. Native probes use only synthetic inputs."""
from __future__ import annotations

import ast
import logging
import os
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.fork.test_guard import Case, _run, _SRC

SEVEN = r"C:\Program Files\7-Zip\7z.exe"
EVENTS = (
    "os.system", "os.exec", "os.spawn", "os.posix_spawn", "os.startfile",
    "os.startfile/2", "webbrowser.open", "_winapi.CreateProcess", "subprocess.Popen",
)
_SETUP = r"""
import subprocess
from cdumm import fork_process as FP
ext(X)
exe = FP.SEVEN_ZIP
archive = str(X/'-switch with spaces.zip')
argv = [exe, 'l', '-slt', '-sccUTF-8', '--', archive]
cwd = str(X)
line = subprocess.list2cmdline(argv)
def pop(app=exe, cmd=line, folder=cwd):
    sys.audit('subprocess.Popen', app, cmd, folder, None)
def native(app=exe, cmd=line, folder=cwd):
    sys.audit('_winapi.CreateProcess', app, cmd, folder)
def emit_sequence():
    pop()
    FG._check_create_process(exe, line, cwd)
    native()
"""


def matrix(name, action, outcome="deny", prepare=""):
    return Case("process", name, action, outcome, _SETUP + "\n" + prepare)


_CASES = [
    Case("process", event, f"sys.audit({event!r}, 'steam://mock?key=secret', 'mock', None)")
    for event in EVENTS
] + [
    matrix("ok", "with FP._permit(argv, cwd): emit_sequence()", "allow"),
    matrix("nested", "with FP._permit(argv, cwd), FP._permit(argv, cwd): pass"),
    matrix("used", "with FP._permit(argv, cwd): emit_sequence(); native()"),
    matrix("used_pop", "with FP._permit(argv, cwd): emit_sequence(); pop()"),
    matrix("order", "with FP._permit(argv, cwd): native()"),
    matrix("error", """
        try:
            with FP._permit(argv, cwd):
                pop()
                raise ValueError()
        except ValueError:
            FG._check_create_process(exe, line, cwd)
    """),
    matrix("thread", """
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(1) as pool, FP._permit(argv, cwd):
            pool.submit(pop).result()
    """),
    matrix("dry", "with FP._permit(argv, cwd): emit_sequence()", prepare="P.enter_stage()"),
    matrix("dry_mid", "with FP._permit(argv, cwd): pop(); P.enter_stage(); FG._check_create_process(exe, line, cwd)"),
    matrix("wrong_exe", "with FP._permit(argv, cwd): pop(str(X/'7z.exe'))"),
    matrix("more", "with FP._permit(argv, cwd): pop(cmd=line+' extra')"),
    matrix("reordered", "with FP._permit(argv, cwd): pop(cmd=subprocess.list2cmdline(argv[::-1]))"),
    matrix("cwd", "with FP._permit(argv, cwd): pop(folder=str(G))"),
    matrix("other_event", "with FP._permit(argv, cwd): sys.audit('os.startfile', exe, 'open')"),
    matrix("native_line", "with FP._permit(argv, cwd): pop(); FG._check_create_process(exe,line+' x',cwd)"),
    matrix("native_event", "with FP._permit(argv, cwd): pop(); FG._check_create_process(exe,line,cwd); native(cmd='wrong')"),
    matrix("fake_control", r"with FP._permit(argv, cwd): pop(); FG._check_create_process(exe,line,cwd); native(cmd='\x01')"),
    matrix("native_cwd", "with FP._permit(argv, cwd): pop(); FG._check_create_process(exe,line,cwd); native(folder=str(G))"),
    matrix("native_exe", "with FP._permit(argv, cwd): pop(); FG._check_create_process(exe,line,cwd); native(app='7z')"),
    matrix("shell", """
        # Nothing can get as far as CreateProcess even with a broken audit rule.
        _winapi.CreateProcess = lambda *a: sys.exit(10)
        with FP._permit(argv, cwd):
            subprocess.Popen(argv, executable=exe, cwd=cwd, shell=True)
    """),
    matrix("restart_shell", "P.restart_self(shell=True)", prepare="_winapi.CreateProcess = lambda *a: sys.exit(11)"),
    matrix("restart_override", "P.restart_self(executable='other')", prepare="_winapi.CreateProcess = lambda *a: sys.exit(11)"),
    matrix("dry_worker", """
        from cdumm.platform import worker_command
        P.enter_stage()
        P.start_worker(None, *worker_command(['--worker', 'self_check']))
    """),
    matrix("dry_archive", "P.run_7zip('list', Path(archive))", prepare="P.enter_stage(); _winapi.CreateProcess = lambda *a: sys.exit(11)"),
    matrix("dry_restart", "P.restart_self()", prepare="P.enter_stage(); _winapi.CreateProcess = lambda *a: sys.exit(11)"),
    matrix("script", r"""
        script = X/'made up script.py'
        script.write_text('import sys; print(sys.argv[1])')
        args = [sys.executable, '-B', str(script), 'quoted "value"']
        with FP._permit(args, cwd):
            result = subprocess.run(args, executable=args[0], cwd=cwd, capture_output=True, text=True)
        assert result.returncode == 0 and result.stdout.strip() == args[-1], result
    """, "allow"),
    matrix("seven", """
        import zipfile
        with zipfile.ZipFile(archive, 'w') as z:
            z.writestr('made up.txt', b'passed')
        listing = P.run_7zip('list', Path(archive))
        assert listing.returncode == 0 and b'made up.txt' in listing.stdout, listing
        dest = X/'out folder'
        dest.mkdir()
        result = P.run_7zip('extract', Path(archive), dest)
        assert result.returncode == 0 and (dest/'made up.txt').read_bytes() == b'passed', result
    """, "allow"),
] + [
    matrix(name, expr, prepare="_winapi.CreateProcess = lambda *a: sys.exit(12)")
    for name, expr in {
        "bare": "FP._check_7zip(['7z', *argv[1:]])",
        "elsewhere": "FP._check_7zip([str(X/'7z.exe'), *argv[1:]])",
        "extra": "FP._check_7zip([*argv, '-ofoo'])",
        "switch": "P.run_7zip('list', Path('-ofoo'))",
        "relative": "P.run_7zip('extract', Path(archive), Path('here'))",
        "game": "P.run_7zip('extract', Path(archive), G)",
        "save": "P.run_7zip('extract', Path(archive), S)",
        "dmm": "P.run_7zip('extract', Path(archive), D)",
        "unowned": "P.run_7zip('extract', Path(archive), R/'Prof')",
        "alias": "P.run_7zip('extract', Path(archive), X/'junction')",
        "quote": """P.run_7zip('list', Path(archive+'"'))""",
        "option": "P.run_7zip('--help', Path(archive))",
    }.items()
]


@pytest.mark.parametrize("case", _CASES, ids=lambda case: case.name)
def test_child_matrix(tmp_path, case):
    if case.name == "seven" and not Path(SEVEN).is_file():
        pytest.skip("7-Zip not installed")
    _run(tmp_path, case)


_WORKERS = {
    "gui/fluent_window.py": {
        "CdummWindow._run_diagnostic_then_show": "diagnose",
        "CdummWindow._diagnose_failed_mod": "diagnose",
        "CdummWindow._launch_batch_import": "import_batch",
        "CdummWindow._launch_import_worker": "import",
        "CdummWindow._run_qprocess": "apply",
    },
    "gui/pages/tool_page.py": {
        f"{page}Page._on_run_clicked": verb for page, verb in (
            ("VerifyState", "verify"), ("CheckMods", "check_mods"),
            ("InspectMod", "inspect"), ("FixEverything", "fix"),
        )
    },
    "gui/pages/mods_page.py": {"ModsPage._ctx_batch_reimport": "reimport_batch"},
}


@pytest.mark.parametrize("file,site,verb", [(f, s, v) for f, sites in _WORKERS.items()
                                            for s, v in sites.items()])
def test_qprocess(file, site, verb, monkeypatch):
    """Execute each actual launch expression without constructing a window."""
    from cdumm import fork_policy, platform

    tree = ast.parse((_SRC / "cdumm" / file).read_text(encoding="utf8"))
    for part in site.split("."):
        tree = next(n for n in tree.body if getattr(n, "name", "") == part)
    call, = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and ast.unparse(n.func) in {"fork_policy.start_worker", "proc.start"}]
    dispatch = compile(ast.Expression(call), file, "eval")
    starts = []
    proc = SimpleNamespace(start=lambda exe, args: starts.append((exe, list(args))))
    for frozen in (False, True):
        monkeypatch.setattr(sys, "frozen", frozen, raising=False)
        extra = ["--worker", verb, "one", "two", "three", "four"]
        exe, args = platform.worker_command(extra)
        scope = dict(fork_policy=fork_policy, proc=proc, exe=exe, args=args)
        eval(dispatch, scope)
        assert starts.pop() == (sys.executable, ([] if frozen else ["-m", "cdumm.main"]) + extra)
        proc.nativeArguments = lambda: "extra"
        with pytest.raises(fork_policy.PolicyRefusal):
            eval(dispatch, scope)
        del proc.nativeArguments
        for change in ("exe", "verb", "prefix", "tail", "append", "order", "unknown", "unbound"):
            exe, args = platform.worker_command(extra)
            if change == "exe":
                exe = "python"
            elif change == "verb":
                args[-5] = "revert"
            elif change == "prefix":
                args[0] = "-c"
            elif change == "tail":
                args[-1] = "elsewhere"
            elif change == "append":
                args.append("extra")
            elif change == "order":
                args[-2:] = args[-2:][::-1]
            elif change == "unbound":
                args = list(args)
            with pytest.raises(fork_policy.PolicyRefusal):
                if change == "unknown":
                    exe, args = platform.worker_command(["--worker", "unknown"])
                eval(dispatch, dict(scope, exe=exe, args=args))
            assert not starts


def test_open_external(monkeypatch, caplog):
    from cdumm import fork_policy, platform
    from PySide6.QtCore import QUrl
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    copied = []
    monkeypatch.setattr(QApplication, "clipboard", lambda: SimpleNamespace(setText=copied.append))
    caplog.set_level(logging.INFO)
    url = "https://example.invalid/public"
    assert fork_policy.open_external(QUrl(url)) is False
    assert copied == [url] and url in caplog.text
    assert platform.open_path("steam://mock") is False
    assert copied[-1] == "steam://mock"
    with ThreadPoolExecutor(1) as pool:
        assert pool.submit(fork_policy.open_external, url).result() is False
    assert len(copied) == 2
    for suffix in ("sso?id=credential123", "?key=credential123", "?access_token=credential123", "?APIKEY=credential123"):
        assert fork_policy.open_external("https://example.invalid/" + suffix) is False
    assert "credential123" not in caplog.text + repr(fork_policy.blocked_actions())
    assert app is not None
    monkeypatch.setattr(QApplication, "clipboard", lambda: 1 / 0)
    assert fork_policy.open_external(url) is False


@pytest.mark.parametrize("enabled", [True, False])
def test_bug_report_stays_on_clipboard(monkeypatch, enabled):
    from cdumm.gui.bug_report import copy_report_and_open_issue
    from PySide6.QtGui import QDesktopServices
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    clipboard = SimpleNamespace(text="")
    clipboard.setText = lambda text: setattr(clipboard, "text", text)
    monkeypatch.setattr(QApplication, "clipboard", lambda: clipboard)
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: True)
    monkeypatch.setenv("CDUMM_FORK_POLICY", "1" if enabled else "0")
    opened = copy_report_and_open_issue("Report C:/Users/Example/log.txt", 0, "Example issue")
    assert opened is not enabled
    assert app is not None
    assert clipboard.text == "Report C:/Users/USER/log.txt"


def test_clean_restart(monkeypatch):
    import subprocess
    from cdumm import main
    from cdumm.gui import notifications
    from PySide6.QtWidgets import QApplication

    calls = []
    monkeypatch.setattr(main, "release_gui_lock", lambda: calls.append("release"))
    monkeypatch.setattr(sys, "argv", ["foreign.py", "--worker", "apply"])
    monkeypatch.setenv("_PYI_TEST", "bad")
    monkeypatch.setattr(subprocess, "Popen", lambda args, **kw: calls.append((args, kw)))
    monkeypatch.setattr(QApplication, "quit", lambda: calls.append("quit"))
    for frozen in (True, False):
        monkeypatch.setattr(sys, "frozen", frozen, raising=False)
        notifications.restart_app()
        release, (args, kw), quit_app = calls
        assert (release, quit_app) == ("release", "quit")
        assert list(args) == [sys.executable] + ([] if frozen else ["-m", "cdumm.main"])
        assert kw["executable"] == sys.executable and os.path.isabs(kw["cwd"])
        assert "_PYI_TEST" not in kw["env"] and kw["close_fds"]
        calls.clear()


# File, qualified function, primitive(s), reason or owner. Exact counts matter.
_SITES = [
    ("fork_process.py", "run_7zip", "run", "fixed list/extract"),
    ("fork_process.py", "restart_self", "Popen Popen", "upstream or clean restart"),
    ("fork_process.py", "start_worker", "start", "bound worker"),
    ("fork_process.py", "open_external", "openUrl browser", "upstream only"),
    ("platform.py", "open_path", "startfile Popen Popen Popen", "upstream only"),
    ("engine/configurable_scanner.py", "_rescue_archive", "run", "upstream only, Task 3D"),
    ("engine/import_handler.py", "_extract_nested_archives", "run", "upstream only, Task 3D"),
    ("engine/import_handler.py", "_extract_rar", "run", "upstream only, Task 3D"),
    ("gui/fluent_window.py", "_archive_likely_needs_dialog", "run", "upstream only, Task 3D"),
    ("gui/fluent_window.py", "CdummWindow._import_with_prechecks", "run run", "upstream only, Task 3D"),
    ("gui/pages/mods_page.py", "ModsPage._extract_archive_for_cog", "run", "upstream only, Task 3D"),
    ("engine/import_handler.py", "import_from_script", "run", "closed, Task 5 script imports"),
    ("engine/import_handler.py", "import_script_live", "Popen", "closed, Task 5 live scripts"),
    ("engine/game_monitor.py", "launch_via_steam", "startfile", "closed, Task 8 bisect"),
    ("engine/launcher.py", "_run_exe", "Popen", "closed, Task 12 direct launch"),
    ("gui/fluent_window.py", "CdummWindow._on_launch_game", "Popen " * 7, "closed, Task 12 launch"),
    ("engine/game_index.py", "convert_to_wav", "run", "closed, Task 12 audio preview"),
    ("gui/pages/game_data_page.py", "GameDataPage._start_playback", "Popen", "closed, Task 12 afplay"),
    ("gui/pages/game_data_page.py", "GameDataPage._open_location", "Popen startfile Popen Popen",
     "closed, Task 12 file manager"),
    ("engine/nxm_handler.py", "_linux_query_current_handler", "run", "Linux only, Task 12"),
    ("engine/nxm_handler.py", "register_linux_handler", "run run", "Linux only, Task 12"),
    ("engine/nxm_handler.py", "unregister_linux_handler", "run", "Linux only, Task 12"),
    ("engine/runtime_apply.py", "macos_steam_running", "run", "macOS only, Task 12"),
]


class _Calls(ast.NodeVisitor):
    def __init__(self):
        self.aliases = {}
        self.stack = []
        self.calls = Counter()

    def visit_Import(self, node):
        for name in node.names:
            self.aliases[name.asname or name.name] = name.name

    def visit_ImportFrom(self, node):
        for name in node.names:
            self.aliases[name.asname or name.name] = f"{node.module}.{name.name}"

    def visit_FunctionDef(self, node):
        outer = self.aliases.copy()
        self.stack.append(node.name)
        if not isinstance(node, ast.ClassDef):
            for arg in (*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs):
                if self.resolve(arg.annotation).endswith(".QProcess"):
                    self.aliases[arg.arg] = "QProcess()"
        self.generic_visit(node)
        self.stack.pop()
        self.aliases = outer

    visit_AsyncFunctionDef = visit_ClassDef = visit_FunctionDef

    def resolve(self, expr):
        if isinstance(expr, ast.Name):
            return self.aliases.get(expr.id, expr.id)
        if isinstance(expr, ast.Attribute):
            return self.resolve(expr.value) + "." + expr.attr
        if isinstance(expr, ast.Call):
            return self.resolve(expr.func) + "()"
        return ""

    def visit_Assign(self, node):
        for target in node.targets:
            if isinstance(target, ast.Name):
                self.aliases[target.id] = self.resolve(node.value)
        self.generic_visit(node)

    def visit_Call(self, node):
        name = self.resolve(node.func)
        owner, _, op = name.rpartition(".")
        if owner == "webbrowser":
            op = "browser"
        elif owner == "subprocess" and op not in {"list2cmdline", "STARTUPINFO"}:
            pass
        elif owner == "os" and (op.startswith(("exec", "spawn", "posix_spawn"))
                                or op in {"system", "startfile", "popen"}):
            pass
        elif op in {"openUrl", "startDetached", "startCommand", "setNativeArguments", "CreateProcess"}:
            pass
        elif op in {"start", "execute"} and ("QProcess" in owner or
                                              (op == "start" and (owner == "proc" or len(node.args) >= 2))):
            pass
        else:
            op = None
        if op:
            self.calls[".".join(self.stack), op] += 1
        self.generic_visit(node)


def test_source():
    root = _SRC / "cdumm"
    found = Counter()
    for folder, dirs, files in root.walk():
        dirs[:] = [d for d in dirs if d != "_vendor"]
        for file in files:
            if not file.endswith(".py"):
                continue
            path = folder / file
            scan = _Calls()
            scan.visit(ast.parse(path.read_text(encoding="utf-8-sig")))
            for (site, op), count in scan.calls.items():
                found[path.relative_to(root).as_posix(), site, op] = count
    expected = Counter((file, site, op) for file, site, ops, reason in _SITES
                       for op in ops.split())
    assert found == expected, (found - expected, expected - found)


def test_source_aliases():
    scan = _Calls()
    scan.visit(ast.parse("""
import subprocess as sub, webbrowser as web
from _winapi import CreateProcess as create
from PySide6.QtCore import QProcess as Worker
create()
def launch_worker(child: Worker):
    child.start()
from os import startfile as sf, execl as ex, spawnv as sv
from PySide6.QtCore import QProcess as Q
from PySide6.QtGui import QDesktopServices as DS
p = Q()
go = p.start
go()
Q.startDetached('x')
launch = sub.run
launch([])
DS.openUrl(None)
web.open('x')
sf('x')
ex()
sv()
"""))
    assert {op for _, op in scan.calls} == {
        "start", "startDetached", "run", "openUrl", "browser", "startfile", "execl", "spawnv", "CreateProcess",
    }
    assert scan.calls["launch_worker", "start"] == 1


def test_refused_uri(monkeypatch):
    from cdumm import fork_policy
    from cdumm.engine import launcher
    from cdumm.gui import fluent_window

    with pytest.raises(fork_policy.PolicyRefusal):
        launcher._open_uri("steam://mock")
    notices = []
    monkeypatch.setattr(fluent_window.InfoBar, "error", lambda **kw: notices.append(kw))
    fluent_window.CdummWindow._on_launch_game(SimpleNamespace(_game_dir=Path("mock")))
    assert notices


def test_secret_event(tmp_path):
    _run(tmp_path, Case("process", "secret", """
        denied(lambda: sys.audit("webbrowser.open", "https://example.invalid/?key=secret"))
        assert "secret" not in repr(P.blocked_actions())
        denied(lambda: sys.audit("os.startfile", "steam://mock", "open"))
    """, "both"))


def test_archive_calls(tmp_path, monkeypatch):
    from cdumm import fork_policy
    from cdumm.engine import import_handler
    from cdumm.gui import fluent_window
    import subprocess

    calls = []
    archive = tmp_path / "sample.rar"
    monkeypatch.setattr(fork_policy, "run_7zip", lambda *args: calls.append(args) or
                        SimpleNamespace(stdout=b"Path = a.json\nPath = b.json\n", returncode=0))
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("unexpected tool"))
    assert fluent_window._archive_likely_needs_dialog(archive)
    assert calls == [("list", archive)]
    archive.touch()
    assert "clear list" in import_handler._extract_rar(archive, tmp_path)
    assert calls == [("list", archive)] * 2


def test_exact_forms(tmp_path, monkeypatch):
    from cdumm import fork_policy
    import subprocess

    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: calls.append((argv, kw)))
    archive = tmp_path / "-switch.zip"
    fork_policy.run_7zip("list", archive)
    fork_policy.run_7zip("extract", archive, fork_policy.require_external(tmp_path))
    assert [argv for argv, kw in calls] == [
        [SEVEN, "l", "-slt", "-sccUTF-8", "--", str(archive)],
        [SEVEN, "x", "-y", "-o" + str(tmp_path), "--", str(archive)],
    ]
    for _, kw in calls:
        assert kw["executable"] == SEVEN and kw["cwd"] == os.path.dirname(SEVEN)
        assert kw.get("stdin") == subprocess.DEVNULL
        assert not kw.get("shell")


@pytest.mark.parametrize("kind", ["scripts", "audio", "steam", "location"])
def test_refusal_recovery(tmp_path, kind):
    prepare = """
import contextlib, io
from types import SimpleNamespace
ext(X)
ext(R/'Temp')
def unexpected(*args, **kwargs):
    raise AssertionError("unexpected native start")
_winapi.CreateProcess = unexpected
# A second audit hook stands below the guard for startfile, which has no
# separate Python CreateProcess call. Never enter the real shell.
def stop(event, args):
    if event.startswith("os.startfile"):
        unexpected()
sys.addaudithook(stop)
with contextlib.redirect_stdout(io.StringIO()):
    from cdumm.engine import game_index, game_monitor, import_handler as imports
    from cdumm.gui.pages.game_data_page import GameDataPage
messages = []
page = SimpleNamespace(_audio_backend="afplay", _stop_playback=lambda: None,
                       _set_status=lambda *a: messages.append(a))
"""
    actions = {
        "scripts": """
            script = X/'mock.py'
            script.write_text('pass')
            imports.import_staging_dir = lambda _: tempfile.TemporaryDirectory(dir=X)
            imports._detect_script_targets = lambda *a: []
            for run in (imports.import_from_script, imports.import_script_live):
                result = run(script, G, None, None, X/'deltas', allow_scripts=True)
                assert result.error and "CDUMM" in result.error, result
            assert not list(X.glob("tmp*"))
        """,
        "audio": """
            game_index.find_vgmstream = lambda: "vgmstream"
            assert not game_index.convert_to_wav(b"mock", str(X/"mock.wav"))
            assert not list((R/'Temp').glob("*.wem"))
            GameDataPage._start_playback(page, "mock.wav", "test", 0)
            assert messages and not hasattr(page, "_play_timer")
        """,
        "steam": """
            game_monitor.get_steam_app_id = lambda _: 0
            game_monitor.find_game_process = lambda: None
            game_monitor.disable_crashpad = lambda *a: None
            game_monitor.delete_old_dumps = lambda *a: None
            game_monitor.restore_crashpad = lambda *a: messages.append(True)
            try:
                game_monitor.launch_and_test(G, launch_timeout=0)
            except game_monitor.GameNotTestable as exc:
                assert "CDUMM" in str(exc), exc
                assert messages == [True]
                raise exc.__cause__
            else:
                assert False
        """,
        "location": """
            for p in (X/'src.bin', X/'absent'):
                page._index_path = str(p)
                GameDataPage._open_location(page)
            assert len(messages) == 2, messages
        """,
    }
    _run(tmp_path, Case("process", kind, actions[kind],
                        "deny" if kind == "steam" else "both", prepare=prepare))
