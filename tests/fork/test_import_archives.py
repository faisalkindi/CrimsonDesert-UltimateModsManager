"""Regression cases for guarded archive imports."""
from types import SimpleNamespace

import pytest

from cdumm import fork_policy as policy


@pytest.mark.parametrize("failure", ["refused", "folder"])
def test_queue_survives_failed_peek(tmp_path, monkeypatch, failure):
    from cdumm.gui import fluent_window as window, preset_picker

    attempts = []

    def refuse(*args):
        attempts.append(args)
        raise policy.PolicyRefusal("cannot list")

    def unreadable(path):
        raise OSError("folder disappeared")

    item = tmp_path / "pack.rar"
    if failure == "refused":
        item.touch()
        monkeypatch.setattr(policy, "run_7zip", refuse)
        assert window._archive_likely_needs_dialog(item) is False
    else:
        item.mkdir()
        monkeypatch.setattr(preset_picker, "find_json_presets", unreadable)

    first, later = tmp_path / "first.zip", tmp_path / "later.zip"
    batches, singles = [], []
    fake = SimpleNamespace(_import_queue=[item, first], _launch_batch_import=batches.append,
                           _import_with_prechecks=singles.append)
    window.CdummWindow._process_next_import(fake)
    assert not fake._import_queue
    assert batches == [[item, first]]
    if failure == "refused":
        assert attempts == [("list", item)] * 2
    fake._import_queue.append(later)
    window.CdummWindow._process_next_import(fake)
    assert singles == [later]


def test_single_precheck_failure_continues_queue(tmp_path, monkeypatch):
    from functools import partial
    from cdumm.gui import fluent_window as window

    first, second = tmp_path / "one.rar", tmp_path / "two.rar"
    calls, shown = [], []

    @window._holds_import_context       # as on the real method: it ends a broken import
    def precheck(self, path):
        calls.append(path)
        if path == first:
            fake._pending_selected_labels = ["first only"]
            raise policy.PolicyRefusal("refused")
        assert fake._pending_selected_labels is None
        fake._process_next_import()

    fake = SimpleNamespace(_import_queue=[first, second], _import_errors=[],
                           _existing_mod_id_map={str(first): 1, str(second): 2},
                           _show_import_errors=shown.extend)
    fake._import_with_prechecks = partial(precheck, fake)
    fake._process_next_import = lambda: window.CdummWindow._process_next_import(fake)
    monkeypatch.setattr(window, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: cb()))
    fake._process_next_import()
    assert calls == [first, second]
    assert shown == ["one.rar: refused"]


@pytest.mark.parametrize("source", [r"\\server\mods\My Mod.rar", r"C:\mods\a.rar"])
def test_archive_read_paths(source, tmp_path, monkeypatch):
    import subprocess
    from pathlib import Path

    calls = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kw: calls.append(cmd))
    policy.run_7zip("list", Path(source))
    policy.run_7zip("extract", Path(source), policy.require_external(tmp_path))
    with pytest.raises(policy.PolicyRefusal):
        policy.run_7zip("extract", Path(source), Path(r"\\server\mods\out"))
    assert [cmd[-1] for cmd in calls] == [source, source]


@pytest.mark.parametrize("source", [
    r"\\?\C:\mods\a.rar", r"\\.\C:\mods\a.rar", "a.rar", r"\a.rar", "C:a.rar",
    r"\\server\mods\..\a.rar", r"\\server\..\a.rar", r"\\server\mods",
    r"\\server\mods\*.rar", r"C:\mods\a?.rar", r"C:\mods\a.rar:stream",
])
def test_invalid_archive_read_paths(source, monkeypatch):
    import subprocess
    from pathlib import Path

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("started 7-Zip"))
    with pytest.raises(policy.PolicyRefusal):
        policy.run_7zip("list", Path(source))


@pytest.mark.parametrize("kind", ["zip", "7z", "rar"])
def test_marker_includes_destination(tmp_path, monkeypatch, kind):
    import zipfile
    from cdumm import fork_archive as archive
    from cdumm.engine.safe_extract import UnsafeArchivePathError
    from tests.fork.test_guard_rar import LISTING, result

    target = tmp_path / "BiN64"
    source = tmp_path / f"pack.{kind}"
    member = "CrimsonDesert.EXE"
    source.touch()

    def list_only(action, *args):
        assert action == "list", "attempted RAR extraction"
        return result(out=LISTING.replace(b"Path = a", b"Path = " + member.encode()))

    monkeypatch.setattr(policy, "run_7zip", list_only)
    with pytest.raises(UnsafeArchivePathError, match="mod manager or the game itself"):
        if kind == "zip":
            with zipfile.ZipFile(source, "w") as zf:
                zf.writestr("Wrapper/" + member, b"sample")
            with zipfile.ZipFile(source) as zf:
                monkeypatch.setattr(zf, "open", lambda *a: pytest.fail("opened ZIP member"))
                archive.unpack_zip(zf, target, strip="Wrapper")
        elif kind == "7z":
            zf = SimpleNamespace(list=lambda: [SimpleNamespace(filename=member)],
                                 extractall=lambda **kw: pytest.fail("extracted 7z"))
            archive.unpack_7z(zf, target)
        else:
            archive.unpack_rar(source, target)
    assert not target.exists()


def test_rar_tail_warning_only():
    from cdumm import fork_archive as archive
    from cdumm.engine.safe_extract import UnsafeArchivePathError
    from tests.fork.test_guard_rar import LISTING

    warning, closing = b"WARNINGS:\nThere are data after the end of archive\n", b"\nWarnings: 1\n"
    header = LISTING.replace(b"Physical Size", warning + b"Physical Size")
    listing = header + closing
    for invalid in (warning + b"Other warning\n", warning * 2, b"WARNINGS:\nOther\n", b"",
                    warning.replace(b"WARNINGS:", b"ERRORS:"), warning.rstrip() + b" \n"):
        with pytest.raises(UnsafeArchivePathError):
            archive._rar_entries(listing.replace(warning, invalid))
    for invalid in (b"", closing * 2, b"\nWarnings: 2\n", closing + b"\nErrors: 1\n"):
        with pytest.raises(UnsafeArchivePathError):
            archive._rar_entries(header + invalid)
    with pytest.raises(UnsafeArchivePathError):
        archive._rar_entries(listing.replace(b"Blocks", warning + b"Blocks"))
    with pytest.raises(UnsafeArchivePathError):
        archive._rar_entries(LISTING.replace(b"Folder", warning + b"Folder") + closing)
    with pytest.raises(UnsafeArchivePathError):
        archive._rar_entries(header + closing + LISTING.partition(b"----------\n")[2])
    assert archive._rar_entries(listing) == archive._rar_entries(LISTING)
    comment = b"Volumes = 1\nComment = \n{\n" + warning + b"}\n"
    assert (archive._rar_entries(LISTING.replace(b"Volumes = 1\n", comment))
            == archive._rar_entries(listing.replace(b"Volumes = 1\n", comment))
            == archive._rar_entries(LISTING))


def test_rar_with_appended_text(tmp_path):
    from tests.fork.rar_fixtures import rar4, rar5
    from tests.fork.test_guard import Case, _run

    samples = [(factory("note.txt") + tail, True) for factory in (rar4, rar5)
               for tail in (b"extra" * 10, bytes(7), bytes(64), factory("DMM.exe"))]
    samples += [(rar5("note.txt")[:-8], False), (rar4("note.txt")[:-4], False),
                (rar5("note.txt")[:-8] + bytes(64), False), (rar4("note.txt")[:-7] + bytes(64), False)]
    _run(tmp_path, Case("rar", "tail", """
        for index, (sample, good) in enumerate(samples):
            src.write_bytes(sample)
            target = X / str(index)
            try:
                P.unpack_rar(src, target)
            except ValueError as exc:
                assert not good and not target.exists(), (index, exc)
            else:
                assert good, index
                assert [f.name for f in target.iterdir()] == ["note.txt"]
                assert (target / "note.txt").read_bytes() == b"hello"
    """, "allow", f"ext(X)\nsrc = X / 'tail.rar'\nsamples = {samples!r}"))


@pytest.mark.parametrize("filename,stem", [
    ("English .zip", "English"), ("Texts v1..zip", "Texts v1"), (" . .zip", "nested"),
])
@pytest.mark.parametrize("existing", [0, 2])
def test_nested_archive_cleans_stem(tmp_path, monkeypatch, filename, stem, existing):
    import zipfile
    from cdumm.engine import safe_extract
    from cdumm.engine.import_handler import _extract_nested_archives

    destinations = []
    unpack = safe_extract.safe_extract_zip

    def record(zf, target):
        destinations.append(target)
        unpack(zf, target)

    monkeypatch.setattr(safe_extract, "safe_extract_zip", record)

    source = tmp_path / filename
    with zipfile.ZipFile(source, "w") as zf:
        zf.writestr("file.json", "{}")
    for i in range(existing):
        (tmp_path / (stem if i == 0 else f"{stem}_{i}")).mkdir()
    _extract_nested_archives(tmp_path)
    target = tmp_path / (stem if existing == 0 else f"{stem}_{existing}")
    assert destinations == [target]
    assert (target / "file.json").read_bytes() == b"{}"
    assert not source.exists()


@pytest.mark.parametrize("failure", ["child", "target", "parent", "locked"])
def test_rollback_directories(tmp_path, monkeypatch, failure):
    import os
    import stat
    from pathlib import Path
    from cdumm import fork_archive as archive

    dest = tmp_path / "new" / "target"
    real_rmdir = os.rmdir

    def locked(path, **kwargs):
        if Path(path).name == "a":
            raise PermissionError("still locked")
        real_rmdir(path, **kwargs)

    def extract(path):
        folder = path / "a"
        folder.mkdir()
        (folder / "note").touch()
        (path / "z").touch()
        if failure == "locked":
            monkeypatch.setattr(os, "rmdir", locked)
        else:
            {"child": folder, "target": path, "parent": path.parent}[failure].chmod(stat.S_IREAD)
        raise ValueError("original extraction error")

    zf = SimpleNamespace(list=lambda: [SimpleNamespace(filename="z")], extractall=extract)
    with pytest.raises(ValueError, match="original extraction error"):
        archive.unpack_7z(zf, dest)
    if failure == "locked":
        assert list(dest.iterdir()) == [dest / "a"]
    else:
        assert not dest.parent.exists()


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("suffix", [".zip", ".7z"])
def test_asi_refusal_reports_archive_and_reason(tmp_path, monkeypatch, batch, suffix):
    import tempfile
    import zipfile
    import py7zr
    from cdumm.asi import asi_manager
    from cdumm.gui import fluent_window as window

    source = tmp_path / ("broken" + suffix)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    if suffix == ".zip":
        with zipfile.ZipFile(source, "w") as zf:
            zf.writestr("sample.asi", b"sample")
            zf.writestr("DMM.exe", b"sample")
    else:
        with py7zr.SevenZipFile(source, "w") as zf:
            zf.writestr(b"sample", "sample.asi")
            zf.writestr(b"sample", "DMM.exe")

    installed, messages = [], []
    mgr = SimpleNamespace(has_loader=lambda: True, contains_asi=lambda p: True,
                          install=installed.append, last_notes=[], last_skipped=[])
    fake = SimpleNamespace(_game_dir=tmp_path, _active_worker=None, _mod_manager=None,
                           _import_queue=[], _show_import_errors=messages.extend)
    fake._process_next_import = lambda: window.CdummWindow._process_next_import(fake)
    monkeypatch.setattr(window, "QTimer", SimpleNamespace(singleShot=lambda ms, cb: cb()))
    monkeypatch.setattr(asi_manager, "AsiManager", lambda *args: mgr)
    monkeypatch.setattr(asi_manager, "asi_supported", lambda p: True)
    monkeypatch.setattr(window, "_has_game_content", lambda p: False)
    monkeypatch.setattr(window, "_is_reshade_preset_pack", lambda p: False)
    monkeypatch.setattr(window.InfoBar, "warning", lambda **kw: messages.append(kw["content"]))
    if batch:
        window.CdummWindow._launch_batch_import(fake, [source])
    else:
        window.CdummWindow._install_asi_mod(fake, source, mgr)
        fake._process_next_import()
    assert installed == []
    assert len(messages) == 1 and source.name in messages[0]
    assert "mod manager or the game itself" in messages[0]
    assert not list(tmp_path.glob("cdumm_*asi_*"))


def test_names_ok_rejects_unsafe_7z(tmp_path):
    import py7zr
    from cdumm import fork_archive as archive

    source = tmp_path / "bad.7z"
    with py7zr.SevenZipFile(source, "w") as zf:
        zf.writestr(b"sample", "DMM.exe")
    assert archive.names_ok(source) is False


def test_rar_time_limits(tmp_path, monkeypatch):
    import subprocess

    limits = []
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: limits.append(kwargs.get("timeout")))
    policy.run_7zip("list", tmp_path / "input.rar")
    policy.run_7zip("extract", tmp_path / "input.rar", policy.require_external(tmp_path))
    assert limits == [8, 120]


def test_rar_timeout_becomes_import_error(tmp_path, monkeypatch):
    import subprocess
    from cdumm import fork_archive as archive
    from cdumm.engine.safe_extract import UnsafeArchivePathError

    def expired(*args):
        raise subprocess.TimeoutExpired("extract", 120)

    monkeypatch.setattr(policy, "run_7zip", expired)
    with pytest.raises(UnsafeArchivePathError, match="7-Zip took too long"):
        archive._run_rar("extract", tmp_path / "input.rar", tmp_path)


def test_rollback_removes_read_only_file(tmp_path):
    import stat
    from cdumm import fork_archive as archive

    dest = tmp_path / "out"
    dest.mkdir()
    file = dest / "sample.txt"
    file.write_bytes(b"partial")
    file.chmod(stat.S_IREAD)
    archive._rollback(dest, True, [])
    assert list(dest.iterdir()) == []


def _stored_folder(folder):
    """What the importer keeps of a card, some of it nowhere else."""
    import stat

    files = {"_game_files/0008/only copy.bin": b"only copy", "one.json": b"{}"}
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (folder / "one.json").chmod(stat.S_IREAD)
    return files


def _tree(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in folder.rglob("*") if p.is_file()}


def _rescue_source(root, monkeypatch, how):
    """An archive the start-up scan unpacks again, and what is wrong with it."""
    import zipfile
    from cdumm import fork_process
    from tests.fork.test_guard_rar import result

    source = root / ("pack.rar" if how == "refused" else "pack.zip")
    if how == "refused":
        # Reading the list is allowed, unpacking is not: the real refusal without the hook.
        source.write_bytes(b"sample")
        monkeypatch.setattr(fork_process.subprocess, "run", lambda *a, **kw: result())
        return source
    if how == "no zip":
        source.write_bytes(b"not a zip")
        return source
    with zipfile.ZipFile(source, "w") as zf:
        zf.writestr("new/a.txt", "new")
        zf.writestr("b.txt", "second")
    if how == "bad crc":
        source.write_bytes(source.read_bytes().replace(b"second", b"sEcond", 1))
    return source


@pytest.mark.parametrize("how", ["refused", "no zip", "bad crc"])
def test_failed_rescue_keeps_stored_folder(tmp_path, monkeypatch, how):
    from cdumm.engine.configurable_scanner import _rescue_archive

    source = _rescue_source(tmp_path, monkeypatch, how)
    stored = _stored_folder(tmp_path / "sources" / "5")
    if how == "refused":
        with pytest.raises(policy.PolicyRefusal):
            _rescue_archive(source, tmp_path / "sources" / "5")
    else:
        assert _rescue_archive(source, tmp_path / "sources" / "5") is None
    assert _tree(tmp_path / "sources" / "5") == stored
    assert [p.name for p in (tmp_path / "sources").iterdir()] == ["5"]


def _failing_moves(monkeypatch, steps, error, times=99):
    """Let the named moves of a swap fail: the old folder aside, the new one in, the old one back,
    and its copy in when that failed."""
    import os

    replace, seen = os.replace, []

    def failing(src, dst):
        step = "aside" if str(dst).endswith("-old") else {
            "old": "back", "copy": "copy in"}.get(str(src).rpartition("-")[2], "in")
        seen.append(step)
        if step in steps and seen.count(step) <= times:
            raise error
        replace(src, dst)

    monkeypatch.setattr(os, "replace", failing)
    return seen


@pytest.mark.parametrize("error", [PermissionError("in use"), policy.PolicyRefusal("refused")],
                         ids=["locked", "refused"])
@pytest.mark.parametrize("steps", ["aside", "in", "in, back"])
def test_failed_swap_keeps_stored_folder(tmp_path, monkeypatch, steps, error):
    """Also when the old folder can't be moved back: then a copy of it takes its place."""
    from cdumm.engine.configurable_scanner import _rescue_archive

    source = _rescue_source(tmp_path, monkeypatch, "good")
    stored = _stored_folder(tmp_path / "sources" / "5")
    seen = _failing_moves(monkeypatch, steps, error)
    if isinstance(error, OSError):
        assert _rescue_archive(source, tmp_path / "sources" / "5") is None
    else:
        with pytest.raises(policy.PolicyRefusal):
            _rescue_archive(source, tmp_path / "sources" / "5")
    assert set(seen) == {"aside": {"aside"}, "in": {"aside", "in", "back"},
                         "in, back": {"aside", "in", "back", "copy in"}}[steps]
    assert _tree(tmp_path / "sources" / "5") == stored
    assert [p.name for p in (tmp_path / "sources").iterdir()] == ["5"]


def test_swap_waits_for_a_folder_in_use(tmp_path, monkeypatch):
    """A virus scanner holds what was just written for a moment."""
    from cdumm.engine.configurable_scanner import _rescue_archive

    source = _rescue_source(tmp_path, monkeypatch, "good")
    _stored_folder(tmp_path / "sources" / "5")
    seen = _failing_moves(monkeypatch, "aside, in", PermissionError("in use"), times=2)
    assert _rescue_archive(source, tmp_path / "sources" / "5") == tmp_path / "sources" / "5"
    assert seen == ["aside"] * 3 + ["in"] * 3
    assert _tree(tmp_path / "sources") == {"5/new/a.txt": b"new", "5/b.txt": b"second"}


def test_rescue_takes_the_place_of_the_stored_folder(tmp_path, monkeypatch):
    """As upstream does: what only the old folder held is gone after a rescue that worked."""
    import os
    from cdumm.engine.configurable_scanner import _rescue_archive
    from cdumm.engine.mod_manager import ModManager
    from cdumm.storage.database import Database

    source = _rescue_source(tmp_path, monkeypatch, "good")
    sources = tmp_path / "sources"
    _stored_folder(sources / "5")
    replace, beside = os.replace, set()

    def record(src, dst):
        assert _tree(sources / "5") or beside, "the old folder went before the new one was ready"
        beside.update(p.name for p in sources.iterdir() if p.name != "5")
        replace(src, dst)

    monkeypatch.setattr(os, "replace", record)
    assert _rescue_archive(source, sources / "5") == sources / "5"
    assert _tree(sources) == {"5/new/a.txt": b"new", "5/b.txt": b"second"}
    assert [p.name for p in sources.iterdir()] == ["5"]

    # What a crash leaves is no mod's folder: the start-up clean-up takes it away.
    assert len(beside) == 2 and all(name.startswith(".5-") for name in beside)
    db = Database(tmp_path / "library.db")
    db.initialize()
    db.connection.execute("INSERT INTO mods (id, name, mod_type, priority) VALUES (5, 'a', 'paz', 1)")
    db.connection.commit()
    for name in beside:
        _stored_folder(sources / name)
    ModManager(db, tmp_path / "deltas").cleanup_orphaned_deltas()
    db.close()
    assert _tree(sources) == {"5/new/a.txt": b"new", "5/b.txt": b"second"}


def _clean_up(root, mods=(5,)):
    """The clean-up of a start, with these mods in the library."""
    from cdumm.engine.mod_manager import ModManager
    from cdumm.storage.database import Database

    db = Database(root / "library.db")
    db.initialize()
    db.connection.execute("DELETE FROM mods")
    for mid in mods:
        db.connection.execute("INSERT INTO mods (id, name, mod_type, priority, json_source) "
                              "VALUES (?, 'a', 'paz', 1, 'x')", (mid,))
    db.connection.commit()
    ModManager(db, root / "deltas").cleanup_orphaned_deltas()
    db.close()


@pytest.fixture
def crashed_swap(tmp_path, monkeypatch):
    """The process ends between the two moves of a rescue."""
    from tests.fork.test_reports import _child

    source = _rescue_source(tmp_path, monkeypatch, "good")
    sources = tmp_path / "sources"
    stored = _stored_folder(sources / "5")
    proc = _child(tmp_path, f"""
        import os
        from cdumm.engine.configurable_scanner import _rescue_archive
        replace = os.replace
        def crash(src, dst):
            if Path(dst).name == '5':
                os._exit(7)
            replace(src, dst)
        os.replace = crash
        _rescue_archive(Path({str(source)!r}), Path({str(sources / "5")!r}))
    """)
    assert proc.returncode == 7, proc.stderr
    assert not (sources / "5").exists() and len(list(sources.iterdir())) == 2
    return sources, stored


def test_start_puts_a_crashed_swap_back(tmp_path, crashed_swap):
    sources, stored = crashed_swap
    for _ in range(2):
        _clean_up(tmp_path)
        assert _tree(sources / "5") == stored
        assert [p.name for p in sources.iterdir()] == ["5"]


def test_start_keeps_a_crashed_swap_in_use(tmp_path, monkeypatch, crashed_swap):
    """What can't be moved back yet is not deleted either."""
    sources, stored = crashed_swap
    with monkeypatch.context() as patch:
        _failing_moves(patch, "back", PermissionError("in use"))
        _clean_up(tmp_path)
    left, = sources.iterdir()
    assert left.name.endswith("-old") and _tree(left) == stored
    _clean_up(tmp_path)
    assert _tree(sources / "5") == stored and len(list(sources.iterdir())) == 1


@pytest.mark.parametrize("why", ["mod removed", "folder there", "policy off"])
def test_start_removes_other_leftovers(tmp_path, monkeypatch, crashed_swap, why):
    sources, _ = crashed_swap
    if why == "policy off":
        monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    if why == "folder there":
        (sources / "5").mkdir()
        (sources / "5" / "b.txt").write_bytes(b"second")
    _clean_up(tmp_path, mods=() if why == "mod removed" else (5,))
    assert _tree(sources) == ({"5/b.txt": b"second"} if why == "folder there" else {})


def test_rescue_policy_off(tmp_path, monkeypatch):
    from cdumm.engine.configurable_scanner import _rescue_archive

    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    source = _rescue_source(tmp_path, monkeypatch, "no zip")
    stored = tmp_path / "sources" / "5"
    stored.mkdir(parents=True)
    (stored / "one.json").write_text("{}", encoding="utf-8")
    assert _rescue_archive(source, stored) is None
    assert not stored.exists()


@pytest.mark.parametrize("kind", ["rar", "zip"])
def test_startup_scan_survives_refusal(tmp_path, monkeypatch, kind):
    """A refused archive leaves its own card alone and the library unlocked."""
    import json
    import sqlite3
    from cdumm import fork_archive as archive
    from cdumm.engine.configurable_scanner import scan_configurable_mods
    from cdumm.storage.database import Database

    empty, two = tmp_path / "empty", tmp_path / "two"
    source = tmp_path / f"pack.{kind}"
    for folder in (empty, two):
        folder.mkdir()
    for name in ("one", "two"):
        patch = {"patches": [{"game_file": "a/b.pabgb", "changes": []}]}
        (two / f"{name}.json").write_text(json.dumps(patch), encoding="utf-8")
    if kind == "zip":
        import zipfile
        with zipfile.ZipFile(source, "w") as zf:
            zf.writestr("a.txt", "a")
    else:
        source.touch()

    def refuse(*args, **kwargs):
        policy.refuse("cannot unpack", event="open", paths=(str(source),))

    monkeypatch.setattr(archive, f"unpack_{kind}", refuse)
    db = Database(tmp_path / "library.db")
    db.initialize()
    for mod_id, configurable, path in ((1, 1, empty), (2, 1, source), (3, 0, two)):
        db.connection.execute(
            "INSERT INTO mods (id, name, mod_type, priority, configurable, source_path) "
            "VALUES (?, ?, 'paz', ?, ?, ?)", (mod_id, f"mod {mod_id}", mod_id, configurable, str(path)))
    db.connection.commit()
    stored = _stored_folder(tmp_path / "sources" / "2")

    stats = None
    try:
        stats = scan_configurable_mods(db, tmp_path / "sources")
    except Exception as exc:  # the window logs it and goes on
        raised = exc
    assert db.connection.in_transaction is False
    assert stats is not None, raised
    assert stats["errors"] == 1
    assert db.connection.execute(
        "SELECT id, configurable, source_path FROM mods ORDER BY id").fetchall() == [
            (1, 0, str(empty)), (2, 1, str(source)), (3, 1, str(two))]
    assert _tree(tmp_path / "sources") == {f"2/{name}": data for name, data in stored.items()}
    other = sqlite3.connect(tmp_path / "library.db", timeout=1.5)
    other.execute("INSERT INTO mods (name, mod_type, priority) VALUES ('later', 'paz', 9)")
    other.commit()
    other.close()
    db.close()


def _refused_parts():
    """Bytes of inner archives the member check refuses, and the file inside."""
    import io
    import zipfile
    import py7zr

    plugin, extra = io.BytesIO(), io.BytesIO()
    with zipfile.ZipFile(plugin, "w") as zf:
        for name in ("thing.asi", "thing.ini", "Readme.txt", "README.txt"):
            zf.writestr(name, "sample")
    with py7zr.SevenZipFile(extra, "w") as zf:
        zf.writestr(b"sample", "notes.")
    return {"plugin.zip": plugin.getvalue(), "extra.7z": extra.getvalue()}


@pytest.mark.parametrize("name", ["plugin.zip", "extra.7z"])
@pytest.mark.parametrize("wrapped", [False, True])
def test_refused_inner_archive_ends_import(tmp_path, name, wrapped):
    import zipfile
    from cdumm.engine.import_handler import _extract_nested_archives
    from cdumm.engine.safe_extract import UnsafeArchivePathError

    data = _refused_parts()[name]
    (tmp_path / "main.paz").write_bytes(b"sample")
    if wrapped:
        with zipfile.ZipFile(tmp_path / "wrapper.zip", "w") as zf:
            zf.writestr(name, data)
    else:
        (tmp_path / name).write_bytes(data)
    with pytest.raises(UnsafeArchivePathError) as err:
        _extract_nested_archives(tmp_path)
    assert str(err.value).startswith(f"{name}: ") and str(err.value).count(name) == 1
    assert not list(tmp_path.rglob("thing.*")) and not list(tmp_path.rglob("notes*"))


@pytest.mark.parametrize("locked", [False, True])
def test_broken_inner_archive(tmp_path, monkeypatch, caplog, locked):
    """Upstream skips a broken part. What can't be removed must not be imported."""
    import zipfile
    from cdumm.engine import safe_extract
    from cdumm.engine.import_handler import _extract_nested_archives

    (tmp_path / "part.zip").write_bytes(b"not a zip")
    handles = []
    if locked:
        def partial(archive):
            handles.append(open(tmp_path / "part" / "half.paz", "wb"))
            raise zipfile.BadZipFile("Bad CRC-32")
        monkeypatch.setattr("cdumm.engine.import_handler._open_zip_utf8", partial)
    try:
        if locked:
            with pytest.raises(safe_extract.UnsafeArchivePathError, match=r"^part\.zip: Bad CRC-32$"):
                _extract_nested_archives(tmp_path)
        else:
            _extract_nested_archives(tmp_path)
            assert not (tmp_path / "part").exists()
            assert "Skipping corrupt nested archive part.zip" in caplog.text
    finally:
        for handle in handles:
            handle.close()


def test_refused_inner_archive_policy_off(tmp_path, monkeypatch, caplog):
    from cdumm.engine.import_handler import _extract_nested_archives

    monkeypatch.setenv("CDUMM_FORK_POLICY", "0")
    from cdumm.engine import safe_extract

    def refuse(*args):
        raise safe_extract.UnsafeArchivePathError("unsafe")

    monkeypatch.setattr(safe_extract, "safe_extract_zip", refuse)
    (tmp_path / "plugin.zip").write_bytes(_refused_parts()["plugin.zip"])
    _extract_nested_archives(tmp_path)
    assert "Skipping corrupt nested archive plugin.zip: unsafe" in caplog.text


@pytest.mark.parametrize("batch", [False, True])
@pytest.mark.parametrize("name", ["plugin.zip", "extra.7z"])
def test_worker_names_refused_inner_archive(tmp_path, name, batch):
    """Through the real worker: no card, and the reason with the part's name."""
    import sqlite3
    import zipfile
    from tests.fork.bed import make_20703_game, write_speed_patch
    from tests.fork.conftest import WorkerFailure, run_worker

    bed = make_20703_game(tmp_path)
    patch = write_speed_patch(bed)
    source = bed.source / "Speed Pack.zip"
    with zipfile.ZipFile(source, "w") as zf:
        for file in patch.rglob("*"):
            if file.is_file():
                zf.write(file, file.relative_to(patch).as_posix())
        zf.writestr(name, _refused_parts()[name])
    first = source
    if batch:
        first = tmp_path / "batch.txt"
        first.write_text(str(source), encoding="utf-8")
    try:
        lines = run_worker(bed, "import_batch" if batch else "import",
                           first, bed.root, bed.database, bed.deltas)
        status = 0
    except WorkerFailure as failure:
        lines, status = failure.lines, failure.status
    con = sqlite3.connect(bed.database)
    try:
        assert con.execute("SELECT name FROM mods").fetchall() == []
    finally:
        con.close()
    if batch:
        text, = [line["error"] for line in lines if line["type"] == "batch_item"]
        assert status == 0 and lines[-1]["type"] == "done"
    else:
        text = lines[-1]["msg"]
        assert status == 1 and lines[-1]["type"] == "error"
    assert text.startswith(name + ": ")
    assert "game file" not in str(lines)


@pytest.mark.parametrize("inner", [False, True])
def test_worker_imports_a_7z_with_its_root_folder(tmp_path, inner):
    """As Windows' tar.exe packs it, dropped alone or inside a zip. Through the real worker."""
    import sqlite3
    import zipfile

    import py7zr

    from tests.fork.bed import make_20703_game, write_speed_patch
    from tests.fork.conftest import run_worker

    bed = make_20703_game(tmp_path)
    patch = write_speed_patch(bed)
    source = bed.source / "Speed.7z"
    with py7zr.SevenZipFile(source, "w") as zf:
        zf.writeall(patch, ".")
    if inner:
        with zipfile.ZipFile(bed.source / "Speed.zip", "w") as zf:
            zf.write(source, "Voices.7z")
        source = bed.source / "Speed.zip"
    lines = run_worker(bed, "import", source, bed.root, bed.database, bed.deltas)
    assert lines[-1]["type"] == "done"
    con = sqlite3.connect(bed.database)
    try:
        assert con.execute("SELECT name FROM mods").fetchall() == [("Speed",)]
        assert con.execute("SELECT COUNT(*) FROM mod_deltas").fetchone()[0] > 0
    finally:
        con.close()
    assert len(list((bed.deltas.parent / "sources" / "1").rglob("0.paz"))) == 1
