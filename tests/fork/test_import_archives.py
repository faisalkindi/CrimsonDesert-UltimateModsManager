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
    from cdumm.gui import fluent_window as window

    first, second = tmp_path / "one.rar", tmp_path / "two.rar"
    calls, shown = [], []

    def precheck(path):
        calls.append(path)
        if path == first:
            fake._pending_selected_labels = ["first only"]
            raise policy.PolicyRefusal("refused")
        assert fake._pending_selected_labels is None
        fake._process_next_import()

    fake = SimpleNamespace(_import_queue=[first, second], _import_errors=[],
                           _existing_mod_id_map={str(first): 1, str(second): 2},
                           _import_with_prechecks=precheck, _show_import_errors=shown.extend)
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

    warning = b"WARNINGS:\nThere are data after the end of archive\n"
    listing = LISTING.replace(b"Physical Size", warning + b"Physical Size")
    for invalid in (warning + b"Other warning\n", warning * 2, b"WARNINGS:\nOther\n",
                    warning.replace(b"WARNINGS:", b"ERRORS:"), warning.rstrip() + b" \n"):
        with pytest.raises(UnsafeArchivePathError):
            archive._rar_entries(listing.replace(warning, invalid))
    with pytest.raises(UnsafeArchivePathError):
        archive._rar_entries(LISTING.replace(b"Folder", warning + b"Folder"))
    assert archive._rar_entries(listing) == archive._rar_entries(LISTING)


def test_rar_with_appended_text(tmp_path):
    from tests.fork.rar_fixtures import rar4, rar5
    from tests.fork.test_guard import Case, _run

    samples = [factory("note.txt") + b"extra" * 10 for factory in (rar4, rar5)]
    _run(tmp_path, Case("rar", "tail", """
        for index, sample in enumerate(samples):
            src.write_bytes(sample)
            target = X / str(index)
            P.unpack_rar(src, target)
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


def test_rar_extraction_timeout(tmp_path, monkeypatch):
    import subprocess

    options = {}
    monkeypatch.setattr(subprocess, "run", lambda cmd, **kwargs: options.update(kwargs))
    policy.run_7zip("extract", tmp_path / "input.rar", policy.require_external(tmp_path))
    assert options.get("timeout") == 120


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
