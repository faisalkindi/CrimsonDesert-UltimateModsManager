"""Exercise the real process boundaries with synthetic operations and paths."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from textwrap import dedent, indent
from unittest.mock import Mock

import pytest

_RUN = "36eadf82-d5ea-4cea-b44c-cc154f04139f"
_SRC = Path(__file__).resolve().parents[2] / "src"
_SETUP = """
import sys
from pathlib import Path
from unittest.mock import Mock
from cdumm import fork_policy as policy, worker_process as worker

emit = worker._emit
def deny(label='stopped'):
    policy.refuse(label, event='open', paths=('Mühle/日本', 'out'))

def swallow(label='stopped'):
    try:
        deny(label)
    except policy.PolicyRefusal:
        pass

swallow('before this run')
"""


def _child(root, script, *, run_id=None, policy="1"):
    env = {k: v for k, v in os.environ.items() if not k.startswith("CDUMM_")}
    for name, folder in (("HOME", "home"), ("USERPROFILE", "home"),
                         ("APPDATA", "roam"), ("LOCALAPPDATA", "local"),
                         ("TEMP", "temp"), ("TMP", "temp"), ("TMPDIR", "temp")):
        (root / folder).mkdir(exist_ok=True)
        env[name] = str(root / folder)
    env.update(CDUMM_FORK_POLICY=policy, PYTHONPATH=str(_SRC),
               QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8")
    if run_id is not None:
        env["CDUMM_RUN_ID"] = run_id
    return subprocess.run(
        [sys.executable, "-B", "-c", _SETUP + dedent(script)], cwd=root,
        env=env, capture_output=True, encoding="utf-8", timeout=30,
    )


def _worker(root, body, *, command="apply", code=1, setup="", **env):
    script = (dedent(setup) + "\ndef operation(*args, **kwargs):\n"
              + indent(dedent(body), "    ")
              + f"\nworker._run_{command} = operation\n"
              + f"worker.worker_main([{command!r}, 'a', 'b', 'c', 'd'])\n")
    proc = _child(root, script, **env)
    assert proc.returncode == code, (proc.stdout, proc.stderr)
    return [json.loads(line) for line in proc.stdout.splitlines()]


@pytest.mark.parametrize("run_id", [_RUN, None, "not-a-uuid"])
def test_stream_then_single_done(tmp_path, run_id):
    events = [
        {"type": "progress", "pct": 55, "msg": "Mühle 日本"},
        {"type": "warning", "msg": "warning"},
        {"type": "activity", "cat": "test", "msg": "reading", "detail": "x"},
        {"type": "batch_start", "total": 1},
        {"type": "batch_progress", "index": 0, "total": 1, "name": "a"},
        {"type": "batch_item", "index": 0, "name": "a", "error": "bad"},
    ]
    lines = _worker(tmp_path, f"""
        emit(dict(type="done", count=4))
        for i, event in enumerate({events!r}, 1):
            emit(event)
            assert pipe.flushes == i
    """, setup="""
        class Stream:
            flushes = 0
            write = sys.stdout.write
            def flush(self):
                self.flushes += 1
                sys.__stdout__.flush()
        sys.stdout = pipe = Stream()
    """, run_id=run_id, code=0)
    tag = {"run_id": _RUN} if run_id == _RUN else {}
    assert lines == [event | tag for event in events + [{"type": "done", "count": 4, "ok": True}]]


@pytest.mark.parametrize("command", ["apply", "import", "snapshot"])
def test_swallowed_refusals(tmp_path, command):
    line, = _worker(tmp_path, """
        swallow()
        emit(dict(type='done'))
        swallow('again')
    """, command=command, run_id=_RUN)
    assert line == {"type": "error", "run_id": _RUN, "msg": "CDUMM: stopped\nCDUMM: again",
                    "blocked": [{"sequence": seq, "event": "open",
                                 "paths": ["Mühle/日本", "out"], "message": "CDUMM: " + label}
                                for seq, label in [(2, "stopped"), (3, "again")]]}


@pytest.mark.parametrize("command", ["apply", "revert", "snapshot", "fix"])
def test_error_then_done(tmp_path, command):
    line, = _worker(tmp_path, """
        emit(dict(type='error', msg='first'))
        emit(dict(type='error', msg='second'))
        emit(dict(type='done'))
    """, command=command)
    assert line == {"type": "error", "msg": "first\nsecond", "blocked": []}


@pytest.mark.parametrize(("body", "reason"), [
    ("emit(dict(type='done'))\nraise ValueError('late')", "late"),
    ("emit(dict(type='done', ok=None))", "unsuccessful"),
    ("emit(dict(type='done'))\nemit(dict(type='error', msg='later'))", "later"),
    ("emit(dict(type='done'))\nemit(dict(type='done'))", "multiple"),
    ("emit(dict(type='done', value=Path('bad')))", "serializ"),
    ("emit(dict(type='done', value=float('nan')))", "serializ"),
    ("pass", "done"),
    ("sys.exit(0)", "done"),
    ("emit(dict(type='done'))\nsys.exit(3)", "3"),
    ("sys.exit('early')", "early"),
], ids=["exception", "null_ok", "late_error", "two_done", "path", "nan", "nothing",
        "exit_zero", "exit_three", "exit_text"])
def test_failed_terminal(tmp_path, body, reason):
    line, = _worker(tmp_path, body)
    assert line["type"] == "error" and line["blocked"] == []
    assert reason in line["msg"].lower()


def test_order_of_causes(tmp_path):
    line, = _worker(tmp_path, """
        emit(dict(type='error', msg='first'))
        swallow()
        emit(dict(type='error', msg='last'))
    """)
    assert line["msg"] == "first\nCDUMM: stopped\nlast"


def test_probe_failure(tmp_path):
    line, = _worker(tmp_path, """
        emit(dict(type='done', ok=False, errors={'probe': 'bad'}))
        sys.exit(1)
    """, command="self_check", run_id=_RUN)
    assert line == {"type": "done", "run_id": _RUN, "ok": False, "errors": {"probe": "bad"}}


@pytest.mark.parametrize("command", ["apply", "self_check"])
@pytest.mark.parametrize("after_first", [False, True])
def test_broken_pipe_stops_writes(tmp_path, command, after_first):
    lines = _worker(tmp_path, """
        emit(dict(type='progress', pct=10))
        emit(dict(type='warning', msg='warn'))
        emit(dict(type='done', ok=True))
        if pipe.attempts != limit + 1:
            sys.exit(9)
    """, command=command, setup=f"""
        limit = {int(after_first)}
        class Pipe:
            attempts = 0
            def write(self, data):
                self.attempts += 1
                if self.attempts == limit + 1:
                    raise BrokenPipeError()
                sys.__stdout__.write(data)
            flush = sys.__stdout__.flush
        sys.stdout = pipe = Pipe()
    """, run_id=_RUN)
    assert lines == ([{"type": "progress", "pct": 10, "run_id": _RUN}] if after_first else [])


@pytest.mark.parametrize("refused", [True, False])
def test_real_batch(tmp_path, refused):
    proc = _child(tmp_path, f"""
        handler = Mock()
        handler.detect_format.return_value = 'zip'
        def load(path, *args):
            if {refused} and path.name == 'one':
                deny()
            raise ValueError('bad mod')
        handler.import_from_zip = load
        sys.modules['cdumm.engine.import_handler'] = handler
        sys.modules['cdumm.engine.snapshot_manager'] = Mock()
        sys.modules['cdumm.storage.database'] = Mock()
        Path('paths').write_text('one\\ntwo', encoding='utf-8')
        worker.worker_main(['import_batch', 'paths', 'game', 'db', 'deltas'])
    """)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    lines = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [line["type"] for line in lines[:-1]] == [
        "batch_start", "batch_progress", "batch_item", "batch_progress", "batch_item"]
    assert lines[2]["error"] == ("CDUMM: stopped\nMühle/日本\nout" if refused else "bad mod")
    assert [r["sequence"] for r in lines[2].get("blocked", [])] == [2] * refused
    assert lines[4]["error"] == "bad mod" and "blocked" not in lines[4]
    assert lines[-1] == {"type": "done", "ok": True, "batch_total": 2}


def test_policy_off(tmp_path):
    assert _worker(tmp_path, """
        swallow()
        emit(dict(type='error', msg='old'))
        emit(dict(type='done'))
    """, code=0, policy="0", run_id=_RUN) == [{"type": "error", "msg": "old"}, {"type": "done"}]


@pytest.mark.parametrize(("action", "exit_code"), [
    ("return", 1), ("sys.exit(0)", 1), ("sys.exit(3)", 3),
    ("raise RuntimeError('failure')", 1), ("deny('direct')", 1),
    ("raise ValueError('two\\r\\nlines')", 1),
])
def test_cli_json(tmp_path, action, exit_code):
    proc = _child(tmp_path, f"""
        from cdumm import cli
        def command(args):
            assert args.json
            print('{{"mods":[]}}')
            swallow('first')
            swallow('second')
            {action}
        cli.cmd_list_mods = command
        sys.argv = ['cdumm', 'list-mods', '--json']
        cli.main()
    """)
    assert proc.returncode == exit_code, proc.stderr
    assert json.loads(proc.stdout) == {"mods": []}
    labels = ["first", "second"]
    if action.startswith("deny"):
        labels.append("direct")
    lines = proc.stderr.splitlines()
    if action.startswith("raise RuntimeError"):
        assert lines.pop() == "RuntimeError: failure"
    if action.startswith("raise ValueError"):
        assert lines.pop() == r"ValueError: two\r\nlines"
    assert len(lines) == len(labels), lines
    for line, label in zip(lines, labels):
        assert label in line and "Mühle/日本" in line and "out" in line


@pytest.mark.parametrize(("policy", "expected"), [("1", 2), ("0", 0)])
def test_bisect(tmp_path, policy, expected):
    proc = _child(tmp_path, """
        from cdumm import cli
        cli.cmd_bisect = lambda args: swallow()
        sys.argv = ['cdumm', 'bisect', 'start']
        cli.main()
    """, policy=policy)
    assert proc.returncode == expected, proc.stderr
    assert ("CDUMM: stopped" in proc.stderr) == bool(expected)


def test_silent_apply_fails_before_launch(tmp_path):
    proc = _child(tmp_path, """
        from cdumm import cli
        engine = Mock()
        engine.ApplyWorker.return_value.run.side_effect = swallow
        sys.modules['cdumm.engine.apply_engine'] = engine
        sys.modules['cdumm.storage.database'] = Mock()
        cli._resolve_game_dir = lambda arg: Path.cwd()
        cli.get_cdmods_root = cli._cdmods_root = lambda *args: Path.cwd()
        cli._enforce_mutation_guards = lambda **kwargs: None
        Path('cdumm.db').touch()
        cli._macos_launch_options_check = lambda *args: sys.exit(9)
        sys.argv = ['cdumm', 'launch-game']
        cli.main()
    """)
    assert proc.returncode == 1, proc.stderr
    assert "not launching" in proc.stderr and "CDUMM: stopped" in proc.stderr
    assert "Apply complete" not in proc.stderr


def test_maker_only_chosen_file(tmp_path):
    from cdumm.engine.mod_maker import _write_text
    chosen = tmp_path / "draft"
    sibling = tmp_path / "draft.tmp"
    sibling.write_bytes(b"other")
    _write_text(chosen, "Mühle 日本")
    assert chosen.read_bytes() == "Mühle 日本".encode()
    assert sibling.read_bytes() == b"other"
    with pytest.raises(UnicodeEncodeError):
        _write_text(chosen, "\ud800")
    assert chosen.read_bytes() == "Mühle 日本".encode()


@pytest.mark.parametrize("existing", [True, False])
def test_maker_draft_survives_full_disk(monkeypatch, tmp_path, existing):
    """The autosaved draft is replaced whole. The export (above) keeps to its one file."""
    import errno
    from cdumm.engine.mod_maker import Draft, save_draft

    path = tmp_path / "own data" / "draft.json"
    draft = Draft(None)
    draft.name = "old " * 1300
    if existing:
        path.parent.mkdir()
        assert save_draft(draft, path)
        old = path.read_bytes()
        assert len(old) > 5000

    def full(self, data, *args, **kwargs):
        with open(self, "wb") as stream:
            stream.write((data if isinstance(data, bytes) else data.encode())[:100])
        raise OSError(errno.ENOSPC, "disk full")

    draft.name = "new " * 1300
    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", full)
        patch.setattr(Path, "write_bytes", full)
        assert save_draft(draft, path) is False
    if existing:
        assert path.read_bytes() == old
    assert list(path.parent.iterdir()) == ([path] if existing else [])
    assert save_draft(draft, path)
    assert b"new new" in path.read_bytes()


def test_maker_refusal(monkeypatch, tmp_path):
    from cdumm import fork_policy
    from cdumm.engine.mod_maker import MakerError, _write_text
    monkeypatch.setattr(Path, "open", Mock(side_effect=fork_policy.PolicyRefusal("denied")))
    with pytest.raises(MakerError, match="denied"):
        _write_text(tmp_path / "draft", "data")


def test_default_export_dir(tmp_path, monkeypatch):
    from cdumm.storage.config import default_export_dir
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    documents = tmp_path / "Documents"
    assert default_export_dir() == documents
    assert not documents.exists()
    folder = documents / "CDUMM"
    folder.mkdir(parents=True)
    assert default_export_dir() == folder
    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    folder.rmdir()
    assert default_export_dir() == folder and folder.is_dir()


@pytest.mark.parametrize("error", [
    sqlite3.OperationalError("database is locked"),
    sqlite3.OperationalError("no such table: config"),
    sqlite3.ProgrammingError("Cannot operate on a closed database."),
    ValueError("invalid folder"),
])
def test_export_lookup_fallback(tmp_path, monkeypatch, error):
    from cdumm.storage.config import default_export_dir
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db = Mock()
    db.connection.execute.side_effect = error
    assert default_export_dir(db) == tmp_path / "Documents"
    assert not (tmp_path / "Documents").exists()


def test_export_lookup_refusal(tmp_path, monkeypatch):
    from cdumm import fork_policy
    from cdumm.storage.config import default_export_dir
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    db = Mock()
    db.connection.execute.side_effect = fork_policy.PolicyRefusal("denied")
    with pytest.raises(fork_policy.PolicyRefusal, match="denied"):
        default_export_dir(db)


def test_refusal_before_exit(tmp_path):
    line, = _worker(tmp_path, "swallow()\nsys.exit(0)")
    assert line["type"] == "error" and line["msg"] == "CDUMM: stopped"
    assert line["blocked"][0]["sequence"] == 2


def test_repeated_errors(tmp_path):
    line, = _worker(tmp_path, """
        emit(dict(type="error", msg="failed"))
        emit(dict(type="error", msg="failed"))
    """)
    assert line["msg"] == "failed\nfailed"


def test_false_done_outside_probe(tmp_path):
    line, = _worker(tmp_path, "emit(dict(type='done', ok=False))")
    assert line["type"] == "error"


def test_refusal_during_setup(tmp_path):
    line, = _worker(tmp_path, "emit(dict(type='done'))", setup="""
        from cdumm import platform
        platform.app_data_dir = deny
    """)
    assert line["blocked"][0]["message"] == "CDUMM: stopped"


def test_exit_in_setup(tmp_path):
    line, = _worker(tmp_path, "emit(dict(type='done'))", setup="""
        from cdumm import platform
        platform.app_data_dir = lambda: sys.exit(0)
    """)
    assert line["type"] == "error" and "done" in line["msg"]


def test_closed_stdout_after_progress(tmp_path):
    lines = _worker(tmp_path, """
        emit(dict(type='progress', pct=5))
        pipe.close()
        emit(dict(type='done'))
    """, command="self_check", setup="pipe = sys.stdout")
    assert lines == [{"type": "progress", "pct": 5}]


@pytest.mark.parametrize("legacy", [False, True])
def test_batch_preset_picker_stdout(tmp_path, legacy):
    proc = _child(tmp_path, f"""
        if {legacy}:
            sys.stdout.reconfigure(encoding="ascii", errors="strict")
            sys.stderr.reconfigure(encoding="ascii", errors="strict")
        def operation(*args):
            from cdumm.gui.preset_picker import has_labeled_changes
            print("diagnostic \\U0001f4e2")
            emit(dict(type="done", batch_total=1))
        worker._run_batch_import = operation
        worker.worker_main(["import_batch", "a", "b", "c", "d"])
    """, run_id=_RUN)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    if legacy:
        assert r"diagnostic \U0001f4e2" in proc.stderr
    assert [json.loads(line) for line in proc.stdout.splitlines()] == [
        {"type": "done", "batch_total": 1, "ok": True, "run_id": _RUN}]


_BATCH = """
from cdumm.engine import import_handler as ih
from cdumm.storage.database import Database

def importer(path, game_dir, db, snapshot, deltas_dir, existing_mod_id=None):
    result = ih.ModImportResult(path.stem)
    if path.stem == "two":
        refuse_item(result)
    if not result.error:
        cur = db.connection.execute(
            "INSERT INTO mods (name, mod_type, priority) VALUES (?, 'paz', 1)", (path.stem,))
        db.connection.commit()
        result.mod_id = cur.lastrowid
    return result

ih.import_from_zip = importer
"""
_REFUSE_ITEM = {
    "raised": "deny()",
    "swallowed": "swallow()",
    "returned": """
        try:
            deny()
        except Exception as exc:
            result.error = f"Failed to extract zip: {exc}"
    """,
    "twice": "swallow()\nswallow()\ndeny('other')",
    "many": "for i in range(30): swallow(f'number {i}')\nresult.error = 'nothing left'",
}


def _batch_args(root, command, names=("one", "two", "three")):
    import zipfile

    paths = [root / f"{name}.zip" for name in names]
    for path in paths:
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("a.txt", "a")
    listing = root / "batch.txt"
    listing.write_text("\n".join(f"{i}\t{p}" if command == "reimport_batch" else str(p)
                                 for i, p in enumerate(paths, 1)), encoding="utf-8")
    return [command, str(listing), str(root), str(root / "library.db"), str(root)]


@pytest.mark.parametrize("command", ["import_batch", "reimport_batch"])
@pytest.mark.parametrize("how", _REFUSE_ITEM)
def test_refused_batch_item(tmp_path, command, how):
    """One refused item is one failure with its paths, and the run still ends with done."""
    proc = _child(tmp_path, dedent(_BATCH) + "\ndef refuse_item(result):\n"
                  + indent(dedent(_REFUSE_ITEM[how]), "    ")
                  + f"\nworker.worker_main({_batch_args(tmp_path, command)!r})\n", run_id=_RUN)
    lines = [json.loads(line) for line in proc.stdout.splitlines()]
    assert lines[-1] == {"type": "done", "batch_total": 3, "ok": True, "run_id": _RUN}, lines[-1]
    assert proc.returncode == 0
    first, refused, third = [line for line in lines if line["type"] == "batch_item"]
    assert first["error"] is None and third["error"] is None
    assert "blocked" not in first and "blocked" not in third
    shown = refused["error"].splitlines()
    paths = ["Mühle/日本", "out"]
    assert shown[:4] == {
        "raised": ["CDUMM: stopped", *paths],
        "swallowed": ["CDUMM: stopped", *paths],
        "returned": ["Failed to extract zip: CDUMM: stopped", *paths],
        "twice": ["CDUMM: stopped", *paths, "CDUMM: other"],
        "many": ["nothing left", "CDUMM: number 0", *paths],
    }[how]
    assert len(shown) == {"twice": 6, "many": 12}.get(how, 3)
    if how == "many":
        assert shown[-1] == "... and 80 more lines"
    records = refused["blocked"]
    assert len(records) == {"twice": 3, "many": 30}.get(how, 1)
    assert records[0] == {"sequence": 2, "event": "open", "paths": paths,
                          "message": "CDUMM: number 0" if how == "many" else "CDUMM: stopped"}


@pytest.mark.parametrize("command", ["import_batch", "reimport_batch"])
@pytest.mark.parametrize("where", ["initialize", "close"])
def test_refusal_outside_batch_items(tmp_path, command, where):
    proc = _child(tmp_path, dedent(_BATCH) + dedent(f"""
        refuse_item = lambda result: deny('item')
        real = Database.{where}
        def outside(self):
            swallow('outside')
            real(self)
        Database.{where} = outside
        worker.worker_main({_batch_args(tmp_path, command)!r})
    """), run_id=_RUN)
    assert proc.returncode == 1, proc.stderr
    lines = [json.loads(line) for line in proc.stdout.splitlines()]
    errors = [line["error"] for line in lines if line["type"] == "batch_item"]
    assert errors == [None, "CDUMM: item\nMühle/日本\nout", None]
    assert lines[-1]["type"] == "error" and lines[-1]["msg"] == "CDUMM: outside"
    assert [r["message"] for r in lines[-1]["blocked"]] == ["CDUMM: outside"]


def test_refusal_between_batch_items(tmp_path):
    lines = _worker(tmp_path, """
        for i in range(2):
            swallow(f'before {i}')
            emit(dict(type='batch_progress', index=i, total=2, name='a'))
            emit(dict(type='progress', pct=1, msg='reading'))
            emit(dict(type='batch_item', index=i, name='a', error='bad'))
        emit(dict(type='done', batch_total=2))
    """)
    assert [line for line in lines if line["type"] == "batch_item"] == [
        {"type": "batch_item", "index": i, "name": "a", "error": "bad"} for i in range(2)]
    assert lines[-1]["msg"] == "CDUMM: before 0\nCDUMM: before 1"


def test_prints_go_to_stderr(tmp_path):
    proc = _child(tmp_path, """
        import atexit
        def operation(*args):
            print("ordinary print")
            emit(dict(type="done"))
            print("during cleanup")
            atexit.register(print, "at exit")
        worker._run_apply = operation
        worker.worker_main(["apply", "a", "b", "c", "d"])
    """)
    assert proc.returncode == 0, (proc.stdout, proc.stderr)
    assert "ordinary print" in proc.stderr and "during cleanup" in proc.stderr
    assert json.loads(proc.stdout) == {"type": "done", "ok": True}


@pytest.mark.parametrize("change", ["sys.stdout.close()", "sys.stdout = io.StringIO()"])
def test_operation_changes_stdout(tmp_path, change):
    lines = _worker(tmp_path, f"""
        import io
        {change}
        emit(dict(type="progress", pct=5))
        emit(dict(type="done"))
    """, code=0)
    assert lines == [{"type": "progress", "pct": 5}, {"type": "done", "ok": True}]


@pytest.mark.parametrize("setup", [
    "sys.stderr = None", "sys.stderr.close()", "sys.stderr = sys.stdout",
    "sys.stderr = Mock(closed=False)\nsys.stderr.write.side_effect = BrokenPipeError",
])
def test_unusable_stderr(tmp_path, setup):
    lines = _worker(tmp_path, """
        print("diagnostic", flush=True)
        sys.stdout.write("more text")
        emit(dict(type="done"))
    """, setup=setup, code=0)
    assert lines == [{"type": "done", "ok": True}]


def test_keyboard_interrupt_after_done(tmp_path):
    line, = _worker(tmp_path, "emit(dict(type='done'))\nraise KeyboardInterrupt()")
    assert line["type"] == "error" and "KeyboardInterrupt" in line["msg"]
