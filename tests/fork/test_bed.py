from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.fork.bed import assert_only_changed, make_20703_game, tree_state


def test_pin(tmp_path: Path):
    bed = make_20703_game(tmp_path)
    assert (bed.bin64 / "CdummRuntime.asi").is_file()
    assert (bed.bin64 / "DmmRuntime.asi.disabled").is_file()
    state = tree_state(bed.root)
    executable = state["bin64/CrimsonDesert.exe"]
    assert executable["size"] == 326_183_832
    assert len(executable["sha256"]) == 64
    paver = bed.meta / "0.paver"
    from cdumm.engine import runtime_apply
    build = runtime_apply.read_game_build_id(bed.root)
    assert runtime_apply.unsupported_build_message(build) is None
    assert runtime_apply.plugin_build_name(build) == "2.07.03"
    changed = bytearray(paver.read_bytes())
    changed[5] ^= 1
    paver.write_bytes(changed)

    build = runtime_apply.read_game_build_id(bed.root)
    assert runtime_apply.unsupported_build_message(build), "changed paver must be refused"


def test_tree_diff(tmp_path: Path):
    root = tmp_path / "tree"
    root.mkdir()
    (root / "same-size.bin").write_bytes(b"aaaa")
    (root / "attributes.bin").write_bytes(b"same bytes")
    (root / "removed.bin").write_bytes(b"gone")
    (root / "rename-from.bin").write_bytes(b"renamed")
    (root / "deleted-folder").mkdir()
    (root / "deleted-folder" / "child.bin").write_bytes(b"delete me")
    old_runtime = root / "bin64" / "cdumm-old"
    old_runtime.mkdir(parents=True)
    (old_runtime / "old.dll").write_bytes(b"old")
    allowed_runtime = root / "bin64" / "cdumm"
    allowed_runtime.mkdir()
    (allowed_runtime / "allowed.bin").write_bytes(b"allowed")
    before = tree_state(root)

    (root / "same-size.bin").write_bytes(b"bbbb")
    (root / "removed.bin").unlink()
    (root / "rename-from.bin").rename(root / "renamed.bin")
    (root / "deleted-folder" / "child.bin").unlink()
    (root / "deleted-folder").rmdir()
    (root / "empty").mkdir()
    (root / "bin64" / "cdumm").mkdir(exist_ok=True)
    (root / "bin64" / "cdumm" / "new.bin").write_bytes(b"new")
    (root / "same-size.bin").chmod(0o444)
    (root / "attributes.bin").chmod(0o444)
    after = tree_state(root)

    changed = assert_only_changed(
        before, after, files=("same-size.bin", "attributes.bin", "removed.bin", "rename-from.bin",
                              "renamed.bin", "deleted-folder", "deleted-folder/child.bin"),
        subtrees=("empty", "bin64/cdumm"),
    )
    assert changed == {
        "same-size.bin", "attributes.bin", "removed.bin", "rename-from.bin", "renamed.bin",
        "deleted-folder", "deleted-folder/child.bin", "empty",
        "bin64/cdumm/new.bin",
    }
    assert "bin64/cdumm-old/old.dll" not in changed
    with pytest.raises(AssertionError):
        assert_only_changed(before, after, subtrees=("bin64/cdumm",))

    old_case = tmp_path / "only-old-runtime"
    old_path = old_case / "bin64" / "cdumm-old" / "old.dll"
    allowed_path = old_case / "bin64" / "cdumm" / "allowed.bin"
    old_path.parent.mkdir(parents=True)
    allowed_path.parent.mkdir(parents=True)
    old_path.write_bytes(b"old")
    allowed_path.write_bytes(b"allowed")
    old_before = tree_state(old_case)
    old_path.write_bytes(b"changed")
    old_after = tree_state(old_case)
    with pytest.raises(AssertionError) as old_refusal:
        assert_only_changed(old_before, old_after, subtrees=("bin64/cdumm",))
    assert str(old_refusal.value) == (
        "unexpected changed paths: ['bin64/cdumm-old/old.dll']")

    sibling_case = tmp_path / "only-sibling-file"
    allowed_file = sibling_case / "bin64" / "cdumm" / "allowed.bin"
    sibling_file = sibling_case / "bin64" / "cdumm" / "other.bin"
    allowed_file.parent.mkdir(parents=True)
    allowed_file.write_bytes(b"allowed")
    sibling_file.write_bytes(b"before")
    sibling_before = tree_state(sibling_case)
    sibling_file.write_bytes(b"after!")
    sibling_after = tree_state(sibling_case)
    with pytest.raises(AssertionError) as sibling_refusal:
        assert_only_changed(sibling_before, sibling_after, files=("bin64/cdumm/allowed.bin",))
    assert str(sibling_refusal.value) == (
        "unexpected changed paths: ['bin64/cdumm/other.bin']")

    attr_tree = tmp_path / "attribute-only"
    attr_tree.mkdir()
    attr_file = attr_tree / "attributes.bin"
    attr_file.write_bytes(b"same bytes")
    attr_before = tree_state(attr_tree)
    attr_file.chmod(0o444)
    attribute_only = tree_state(attr_tree)
    with pytest.raises(AssertionError) as attr_refusal:
        assert_only_changed(attr_before, attribute_only)
    assert str(attr_refusal.value) == "unexpected changed paths: ['attributes.bin']"


def test_qt_offscreen(qtbot):
    from PySide6 import QtWidgets

    assert QtWidgets.QApplication.platformName() == "offscreen"
    button = QtWidgets.QPushButton("click")
    hits: list[bool] = []
    button.clicked.connect(lambda: hits.append(True))
    qtbot.addWidget(button)
    button.click()
    qtbot.waitUntil(lambda: hits == [True], timeout=500)


def test_policy_scope():
    from cdumm import fork_policy

    assert os.environ.get("CDUMM_FORK_POLICY") == "1"
    assert fork_policy.enabled()
    observed = []
    for policy in ("0", "1"):
        child_env = os.environ.copy()
        child_env["CDUMM_FORK_POLICY"] = policy
        result = subprocess.run(
            [sys.executable, "-B", "-c",
             (
                 "import json, cdumm, PySide6; from cdumm import fork_policy; "
                 "print(json.dumps({'enabled': fork_policy.enabled(), "
                 "'cdumm': cdumm.__file__, 'qt': PySide6.__file__}))"
             )],
            env=child_env,
            check=True,
            capture_output=True,
            text=True,
            timeout=15,
        )
        observed.append(json.loads(result.stdout.strip()))
    assert [result["enabled"] for result in observed] == [False, True]
    clone_src = Path(__file__).resolve().parents[2] / "src"
    assert all(Path(result["cdumm"]).resolve().is_relative_to(clone_src) for result in observed)
    assert all(Path(result["qt"]).resolve().is_relative_to(Path(sys.prefix)) for result in observed)


def test_external_integration_denials():
    import socket
    import webbrowser

    from PySide6 import QtCore, QtGui, QtNetwork
    with pytest.raises(AssertionError, match="network connections"):
        socket.create_connection(("127.0.0.1", 1))
    with pytest.raises(AssertionError, match="network connections"):
        socket.socket().connect(("127.0.0.1", 1))
    with pytest.raises(AssertionError, match="external process"):
        os.system("ver")
    if hasattr(os, "startfile"):
        with pytest.raises(AssertionError, match="external process"):
            os.startfile("C:/Windows/System32/notepad.exe")
    with pytest.raises(AssertionError, match="open a browser"):
        webbrowser.open("https://example.invalid")
    with pytest.raises(AssertionError, match="external URLs"):
        QtGui.QDesktopServices.openUrl(QtCore.QUrl("https://example.invalid"))
    with pytest.raises(AssertionError, match="network connections"):
        QtNetwork.QTcpSocket().connectToHost("127.0.0.1", 1)
    with pytest.raises(AssertionError, match="network connections"):
        QtNetwork.QUdpSocket().connectToHost("127.0.0.1", 1)
    manager = QtNetwork.QNetworkAccessManager()
    request = QtNetwork.QNetworkRequest(QtCore.QUrl("https://example.invalid"))
    with pytest.raises(AssertionError, match="network connections"):
        manager.get(request)
    with pytest.raises(AssertionError, match="network connections"):
        manager.post(request, b"")
    import winreg
    for name in ("OpenKey", "OpenKeyEx", "CreateKey", "CreateKeyEx", "DeleteKey",
                 "SetValue", "SetValueEx", "DeleteValue", "DeleteKeyEx", "ConnectRegistry"):
        method = getattr(winreg, name, None)
        if method is not None:
            with pytest.raises(AssertionError, match="Windows registry"):
                method()


def test_child_dispatch_rejects_outside_profiles_and_foreign_programs(tmp_path: Path):
    import subprocess

    from PySide6.QtCore import QProcess, QProcessEnvironment

    env_root = tmp_path / "allowed"
    env_root.mkdir()
    child_env = os.environ.copy()
    for name, rel in (("HOME", "Profile"), ("USERPROFILE", "Profile"),
                      ("APPDATA", "Profile/AppData/Roaming"),
                      ("LOCALAPPDATA", "Profile/AppData/Local"),
                      ("TEMP", "Temp"), ("TMP", "Temp"), ("TMPDIR", "Temp")):
        path = env_root / rel
        path.mkdir(parents=True, exist_ok=True)
        child_env[name] = str(path)
    child = subprocess.run([sys.executable, "-B", "-c", "pass"], env=child_env,
                           capture_output=True, text=True, check=False, timeout=15)
    assert child.returncode == 0
    outside = dict(child_env)
    outside["CDUMM_FORK_ALLOWED_ROOT"] = "C:/"
    outside["LOCALAPPDATA"] = "C:/Windows/Temp"
    with pytest.raises(AssertionError, match="unapproved process dispatch"):
        subprocess.Popen([sys.executable, "-B", "-c", "pass"], env=outside)
    with pytest.raises(AssertionError, match="unapproved process dispatch"):
        subprocess.Popen(["C:/Windows/System32/notepad.exe"], env=child_env)

    def qproc(program: str, env: dict[str, str]):
        process = QProcess()
        process.setProgram(program)
        process.setArguments(["-B", "-c", "pass"])
        qenv = QProcessEnvironment()
        for key, value in env.items():
            qenv.insert(key, value)
        process.setProcessEnvironment(qenv)
        process.start()

    with pytest.raises(AssertionError, match="profile variables"):
        qproc(sys.executable, outside)
    with pytest.raises(AssertionError, match="unapproved QProcess program"):
        qproc("C:/Windows/System32/notepad.exe", child_env)


def test_fixture_variants(tmp_path: Path):
    bed = make_20703_game(tmp_path, textures=True, tables=True, mode="dmm")
    assert bed.mode == "dmm"
    assert (bed.root / "0009" / "0.pamt").is_file()
    assert not (bed.root / "0009" / "0.header").exists()
    assert (bed.root / "0012" / "0.pamt").is_file()
    assert (bed.meta / "0.pathc").is_file()
    assert (bed.bin64 / "DmmRuntime.asi").is_file()
    assert (bed.bin64 / "CdummRuntime.asi.disabled").is_file()
    assert bed.stage.parent == bed.source.parent == bed.root.parent
    from cdumm.archive.papgt_manager import read_papgt_entries
    from cdumm.engine.crimson_browser_handler import _pamt_declared_paz_sizes

    for name, textures, tables in (("plain", False, False), ("textures", True, False),
                                   ("tables", False, True), ("both", True, True)):
        variant = make_20703_game(tmp_path / name, textures=textures, tables=tables)
        indexed = {entry[0] for entry in read_papgt_entries(variant.meta / "0.papgt")}
        on_disk = {p.name for p in variant.root.iterdir()
                   if p.is_dir() and (p / "0.pamt").is_file()}
        assert indexed == on_disk
        for folder in indexed:
            pamt = variant.root / folder / "0.pamt"
            assert _pamt_declared_paz_sizes(pamt) == [
                paz.stat().st_size for paz in sorted(pamt.parent.glob("*.paz"))]


def test_fixture_cdumm_readers_and_speed_import(tmp_path: Path, monkeypatch,
                                               _restore_cached_paths):
    from cdumm.archive.papgt_manager import read_papgt_entries
    from cdumm.engine.crimson_browser_handler import _pamt_declared_paz_sizes
    from cdumm.engine.import_handler import detect_format, import_from_folder
    from cdumm.storage.config import Config
    from cdumm.storage.database import Database
    from tests.fork.bed import write_speed_patch

    bed = make_20703_game(tmp_path)
    entries = read_papgt_entries(bed.meta / "0.papgt")
    listed = {entry[0] for entry in entries}
    actual = {p.name for p in bed.root.iterdir() if p.is_dir() and (p / "0.pamt").is_file()}
    assert listed == actual == {"0008"}
    for name in listed:
        pamt = bed.root / name / "0.pamt"
        assert _pamt_declared_paz_sizes(pamt) == [p.stat().st_size for p in sorted(pamt.parent.glob("*.paz"))]

    from cdumm import cli
    from cdumm.engine import cdmods_paths
    cli.APP_DATA_DIR = bed.app_data
    cdmods_paths._APP_DATA_DIR = bed.app_data
    assert cli._resolve_game_dir() == bed.root
    assert cdmods_paths.read_cdmods_path_pointer() == bed.library
    db = Database(bed.database)
    db.initialize()
    config = Config(db)
    assert {k: config.get(k) for k in ("game_directory", "cdmods_path", "runtime_plugin_signed_installs", "inplace_signed_installs")} == {
        "game_directory": str(bed.root), "cdmods_path": str(bed.library),
        "runtime_plugin_signed_installs": "true", "inplace_signed_installs": "false"}
    db.close()
    assert (bed.app_data / ".wizard_done").is_file()
    from cdumm import platform
    from cdumm.storage import game_finder
    monkeypatch.setenv("LOCALAPPDATA", str(bed.app_data.parent))
    assert platform.app_data_dir() == bed.app_data
    assert game_finder.find_game_directories() == []
    assert _restore_cached_paths["app_data_dir"] == 1
    assert _restore_cached_paths["find_game_directories"] == 1

    patch = write_speed_patch(bed)
    assert detect_format(patch) == "folder"
    game_before, dmm_before, save_before = map(tree_state, (bed.root, bed.dmm, bed.save_root.parent))
    db = Database(bed.database)
    db.initialize()
    from cdumm.engine.snapshot_manager import SnapshotManager
    result = import_from_folder(patch, bed.root, db, SnapshotManager(db), bed.deltas)
    assert result is not None and result.error is None
    # CDUMM imports cards disabled by default. Enable the imported card through
    # its database model so the subsequent assertions exercise the enabled state.
    db.connection.execute("UPDATE mods SET enabled = 1 WHERE id = ?", (result.mod_id,))
    db.connection.commit()
    rows = db.connection.execute("SELECT id, enabled FROM mods").fetchall()
    assert len(rows) == 1 and rows[0][1] == 1
    from cdumm.engine.delta_engine import load_entry_delta
    delta_paths = db.connection.execute("SELECT delta_path FROM mod_deltas").fetchall()
    contents = [load_entry_delta(Path(row[0]))[0] for row in delta_paths]
    assert contents == [b"<config><speed>7</speed><label>vanilla</label></config>\n"]
    assert tree_state(bed.root) == game_before
    assert tree_state(bed.dmm) == dmm_before
    assert tree_state(bed.save_root.parent) == save_before
    db.close()
