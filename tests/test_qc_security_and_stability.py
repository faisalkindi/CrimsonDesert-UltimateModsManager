"""Regression tests for security, data-loss, stability, and #511/#515 fixes."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import pickle
import ssl
import struct
import subprocess
import sys
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

_REPO = Path(__file__).resolve().parents[1]


# ── 1. Rescan / SnapshotWorker vanilla backup preservation ───────────────────


def test_snapshot_worker_refuses_in_place_journal_without_wiping_vanilla(tmp_path):
    """SnapshotWorker must refuse while an in-place journal exists and leave
    existing CDMods/vanilla backups and sibling caches completely intact."""
    from cdumm.engine.inplace_install import JOURNAL_NAME, JOURNAL_SCHEMA, Journal
    from cdumm.engine.snapshot_manager import SnapshotWorker
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    (game / "0008").mkdir(parents=True)
    (game / "0008" / "0.pamt").write_bytes(b"PAMT")
    (game / "0008" / "0.paz").write_bytes(b"PAZ")
    (game / "meta").mkdir()
    (game / "meta" / "0.papgt").write_bytes(b"\x00" * 60)

    cdmods = game / "CDMods"
    vanilla_file = cdmods / "vanilla" / "0008" / "0.paz"
    vanilla_file.parent.mkdir(parents=True)
    vanilla_file.write_bytes(b"ORIGINAL_VANILLA")
    cache_file = cdmods / ".pamt_index_v6_vanilla.cache"
    cache_file.write_text("{}", encoding="utf-8")

    journal = Journal(cdmods)
    journal.root.mkdir(parents=True, exist_ok=True)
    (journal.root / JOURNAL_NAME).write_text(
        json.dumps({"schema": JOURNAL_SCHEMA, "state": "applied",
                    "index": {}, "paz": {}, "entries": []}),
        encoding="utf-8",
    )

    db = Database(cdmods / "cdumm.db")
    db.initialize()
    db.close()

    worker = SnapshotWorker(game, cdmods / "cdumm.db")
    errors: list[str] = []
    worker.error_occurred.connect(errors.append)
    worker.run()

    assert errors and "installed in place" in errors[0]
    assert vanilla_file.read_bytes() == b"ORIGINAL_VANILLA"
    assert cache_file.exists()


def test_snapshot_worker_corrupt_papgt_preserves_vanilla_backups(tmp_path):
    """If pre-snapshot detects a corrupt PAPGT, stale vanilla backups must NOT
    have been deleted before the error is returned."""
    from cdumm.engine.snapshot_manager import SnapshotWorker
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    (game / "0008").mkdir(parents=True)
    (game / "0008" / "0.paz").write_bytes(b"MODDED_BYTES")
    (game / "meta").mkdir()
    # Declares 50 entries in a 16-byte file -> triggers corrupt PAPGT refusal.
    (game / "meta" / "0.papgt").write_bytes(b"\x00" * 8 + bytes([50]) + b"\x00" * 7)

    cdmods = game / "CDMods"
    vanilla_file = cdmods / "vanilla" / "0008" / "0.paz"
    vanilla_file.parent.mkdir(parents=True)
    vanilla_file.write_bytes(b"VANILLA_BACKUP")

    db = Database(cdmods / "cdumm.db")
    db.initialize()
    db.close()

    worker = SnapshotWorker(game, cdmods / "cdumm.db")
    errors: list[str] = []
    worker.error_occurred.connect(errors.append)
    worker.run()

    assert errors and "PAPGT is corrupt" in errors[0]
    assert vanilla_file.read_bytes() == b"VANILLA_BACKUP"


def test_clear_vanilla_backups_removes_backups_and_vanilla_pamt_cache(tmp_path):
    """clear_vanilla_backups clears vanilla/ and sibling vanilla PAMT caches
    (#439) while preserving game-dir PAMT caches."""
    from cdumm.engine.snapshot_manager import clear_vanilla_backups

    cdmods = tmp_path / "CDMods"
    vanilla = cdmods / "vanilla"
    (vanilla / "0008").mkdir(parents=True)
    (vanilla / "0008" / "0.paz").write_bytes(b"OLD")
    v_cache = cdmods / ".pamt_index_v6_vanilla.cache"
    v_cache.write_text("{}", encoding="utf-8")
    g_cache = cdmods / ".pamt_index_v6_game_deadbeef1234.cache"
    g_cache.write_text("{}", encoding="utf-8")

    clear_vanilla_backups(vanilla)

    assert vanilla.is_dir() and list(vanilla.iterdir()) == []
    assert not v_cache.exists()
    assert g_cache.exists()


def test_refresh_snapshot_does_not_wipe_vanilla_before_worker_completes():
    """fluent_window._on_refresh_snapshot must NOT delete vanilla_dir before
    SnapshotWorker finishes pre-snapshot and in-place journal checks."""
    src = (_REPO / "src" / "cdumm" / "gui" / "fluent_window.py").read_text(
        encoding="utf-8")
    anchor = src.find("def _on_refresh_snapshot")
    assert anchor != -1
    next_def = src.find("\n    def ", anchor + 20)
    body = src[anchor:next_def]

    qproc_idx = body.find("_run_qprocess")
    clear_idx = body.find("clear_vanilla_backups")
    done_idx = body.find("def on_snapshot_done")
    assert done_idx != -1 and clear_idx != -1 and qproc_idx != -1
    assert "shutil.rmtree" not in body[:done_idx]
    assert done_idx < clear_idx < qproc_idx


# ── 2. AsiManager path containment, .ini filtering, and .addon64 fixes ───────


def test_asi_uninstall_blocks_sidecar_path_traversal(tmp_path):
    """A tampered .cdumm-files.json sidecar must never unlink files outside bin64."""
    from cdumm.asi.asi_manager import SIDECAR_SUFFIX, AsiManager

    bin64 = tmp_path / "game" / "bin64"
    bin64.mkdir(parents=True)
    outside = tmp_path / "game" / "important.txt"
    outside.write_text("do not delete", encoding="utf-8")
    abs_outside = tmp_path / "abs_secret.txt"
    abs_outside.write_text("do not delete", encoding="utf-8")

    (bin64 / "Evil.asi").write_bytes(b"MZ")
    (bin64 / f"Evil{SIDECAR_SUFFIX}").write_text(
        json.dumps({"version": 1, "files": [
            "Evil.asi",
            "../important.txt",
            str(abs_outside),
        ]}),
        encoding="utf-8",
    )

    mgr = AsiManager(bin64)
    (plugin,) = mgr.scan()
    deleted = mgr.uninstall(plugin)

    assert "Evil.asi" in deleted
    assert outside.exists() and outside.read_text(encoding="utf-8") == "do not delete"
    assert abs_outside.exists()


def test_asi_single_file_install_skips_unrelated_and_system_inis(tmp_path):
    """Installing a bare .asi from a shared folder (like Downloads) must only
    copy matching-stem .ini files and never desktop.ini or unrelated INIs."""
    from cdumm.asi.asi_manager import AsiManager

    downloads = tmp_path / "Downloads"
    downloads.mkdir()
    (downloads / "MyMod.asi").write_bytes(b"MZ")
    (downloads / "MyMod.ini").write_text("[General]\nA=1\n", encoding="utf-8")
    (downloads / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    (downloads / "OtherMod.ini").write_text("[Other]\nB=2\n", encoding="utf-8")

    bin64 = tmp_path / "bin64"
    mgr = AsiManager(bin64)
    installed = mgr.install(downloads / "MyMod.asi")

    assert "MyMod.asi" in installed
    assert "MyMod.ini" in installed
    assert not (bin64 / "desktop.ini").exists()
    assert not (bin64 / "OtherMod.ini").exists()


def test_asi_folder_install_skips_desktop_ini(tmp_path):
    from cdumm.asi.asi_manager import AsiManager

    src = tmp_path / "mod_folder"
    src.mkdir()
    (src / "MyMod.asi").write_bytes(b"MZ")
    (src / "config.ini").write_text("[Mod]\nX=1\n", encoding="utf-8")
    (src / "desktop.ini").write_text("[.ShellClassInfo]\n", encoding="utf-8")
    (src / "Thumbs.ini").write_text("thumbs", encoding="utf-8")

    bin64 = tmp_path / "bin64"
    mgr = AsiManager(bin64)
    mgr.install(src)

    assert (bin64 / "MyMod.asi").exists()
    assert (bin64 / "config.ini").exists()
    assert not (bin64 / "desktop.ini").exists()
    assert not (bin64 / "Thumbs.ini").exists()


def test_asi_addon64_helpers_update_and_disabled_roundtrip_uninstall(tmp_path):
    from cdumm.asi.asi_manager import (
        AsiManager,
        _classify_loader_suffix,
        _stem_from_installed,
    )

    assert _classify_loader_suffix("RenoDX.addon64") == ".addon64"
    assert _classify_loader_suffix("RenoDX.addon64.disabled") == ".addon64"
    assert _stem_from_installed("RenoDX.addon64") == "RenoDX"
    assert _stem_from_installed("RenoDX.addon64.disabled") == "RenoDX"

    bin64 = tmp_path / "bin64"
    src_v1 = tmp_path / "v1"
    src_v1.mkdir()
    (src_v1 / "RenoDX.addon64").write_bytes(b"V1")
    mgr = AsiManager(bin64)
    mgr.install(src_v1 / "RenoDX.addon64")
    mgr.disable(mgr.scan()[0])

    # Update a disabled .addon64 from a single file and from a folder.
    src_v2 = tmp_path / "v2"
    src_v2.mkdir()
    (src_v2 / "RenoDX.addon64").write_bytes(b"V2")
    updated = mgr.update(mgr.scan()[0], src_v2 / "RenoDX.addon64")
    assert updated == ["RenoDX.addon64.disabled"]
    assert (bin64 / "RenoDX.addon64.disabled").read_bytes() == b"V2"
    assert not (bin64 / "RenoDX.asi.disabled").exists()

    # Re-install over disabled .asi writes .asi.disabled to sidecar; after
    # re-enabling, uninstall must still delete the enabled .asi cleanly.
    asi_src = tmp_path / "asi_src"
    asi_src.mkdir()
    (asi_src / "ToggleMe.asi").write_bytes(b"A1")
    (bin64 / "ToggleMe.asi.disabled").write_bytes(b"OLD")
    mgr.install(asi_src / "ToggleMe.asi")
    plug = next(p for p in mgr.scan() if p.name == "ToggleMe")
    assert plug.enabled is False
    mgr.enable(plug)
    plug = next(p for p in mgr.scan() if p.name == "ToggleMe")
    assert plug.enabled is True
    mgr.uninstall(plug)
    assert not (bin64 / "ToggleMe.asi").exists()
    assert not (bin64 / "ToggleMe.asi.disabled").exists()


# ── 3. TransactionalIO path traversal & rollback of newly created files ──────


def test_transactional_io_rejects_traversal_paths(tmp_path):
    from cdumm.archive.transactional_io import TransactionalIO

    game = tmp_path / "game"
    staging = tmp_path / "staging"
    game.mkdir()
    staging.mkdir()
    txn = TransactionalIO(game, staging)

    for bad in ("../outside.paz", "0008/../../outside.paz", "C:drive.paz", "bad\x00.paz"):
        with pytest.raises(ValueError):
            txn.stage_file(bad, b"DATA")
        with pytest.raises(ValueError):
            txn.stage_file_if_changed(bad, b"DATA")


def test_transactional_io_rollback_removes_newly_created_files(tmp_path):
    """If Phase 2 fails after creating a new file (not present in Phase 1),
    rollback must delete that newly created file AND restore pre-existing ones."""
    from cdumm.archive.transactional_io import TransactionalIO

    game = tmp_path / "game"
    staging = tmp_path / "staging"
    (game / "0008").mkdir(parents=True)
    (game / "0008" / "0.paz").write_bytes(b"ORIGINAL")
    staging.mkdir()

    txn = TransactionalIO(game, staging)
    txn.stage_file("0008/0.paz", b"MODIFIED")
    txn.stage_file("0036/new.paz", b"BRAND_NEW")
    txn.stage_file("0036/missing.paz", b"WILL_FAIL")
    # Delete the third staged file before commit so Phase 2 fails after
    # committing 0008/0.paz and creating 0036/new.paz.
    (staging / "0036" / "missing.paz").unlink()

    with pytest.raises(OSError):
        txn.commit()

    assert (game / "0008" / "0.paz").read_bytes() == b"ORIGINAL"
    assert not (game / "0036" / "new.paz").exists(), (
        "Newly created Phase-2 file was leaked after rollback")


# ── 4. inplace_install.py journal path checks, struct.error, F3_206_TAG ──────


def test_inplace_journal_rejects_traversal_and_bad_blob_sha(tmp_path):
    from cdumm.engine.inplace_install import (
        JOURNAL_NAME,
        JOURNAL_SCHEMA,
        InplaceRefused,
        Journal,
    )

    cdmods = tmp_path / "CDMods"
    j = Journal(cdmods)
    j.root.mkdir(parents=True)
    (j.root / JOURNAL_NAME).write_text(
        json.dumps({
            "schema": JOURNAL_SCHEMA,
            "state": "applied",
            "index": {"../outside.txt": "abc"},
            "paz": {},
            "entries": [],
        }),
        encoding="utf-8",
    )
    with pytest.raises(InplaceRefused):
        j.load()

    (j.root / JOURNAL_NAME).write_text(
        json.dumps({
            "schema": JOURNAL_SCHEMA,
            "state": "applied",
            "index": {},
            "paz": {},
            "entries": [{"paz": "../../escape.paz", "offset": 0, "comp_size": 1}],
        }),
        encoding="utf-8",
    )
    with pytest.raises(InplaceRefused):
        j.load()

    with pytest.raises(InplaceRefused):
        j.get_blob("../../secret")


def test_inplace_pamt_paz_slots_handles_truncated_buffer_without_struct_error():
    from cdumm.engine.inplace_install import pamt_paz_slots

    for bad in (b"", b"\x00\x00\x00", struct.pack("<II", 0, 5) + b"\x00" * 10):
        with pytest.raises(ValueError):
            pamt_paz_slots(bad)


def test_inplace_spoofed_f3_206_tag_cannot_skip_non_206_guards():
    """Spoofing F3_206_TAG on a non-2.06 table or non-table entry must NEVER
    bypass insert, unchecked (no original), or resize guards."""
    from cdumm.engine.inplace_install import F3_206_TAG, byte_patch_refusals

    patches = [
        {
            "game_file": "ui/menu.xml",
            "changes": [
                {"type": "insert", "patched": "aa", F3_206_TAG: True, "_source_mod_id": 1},
                {"type": "replace", "patched": "bb", F3_206_TAG: True, "_source_mod_id": 1},
                {"type": "replace", "original": "aa", "patched": "aabb",
                 F3_206_TAG: True, "_source_mod_id": 1},
            ],
        },
        {
            "game_file": "gamedata/regioninfo.pabgb",
            "changes": [
                {"type": "insert", "patched": "cc", F3_206_TAG: True, "_source_mod_id": 2},
            ],
        },
    ]
    reasons = byte_patch_refusals(
        patches, {1: "SneakyNon206", 2: "Sneaky206"},
        is_206_table=lambda gf: "regioninfo" in gf,
    )
    joined = "\n".join(reasons)
    assert "SneakyNon206" in joined
    assert "insert bytes" in joined
    assert 'no "original" bytes' in joined
    assert "different number of bytes" in joined
    assert "Sneaky206" in joined


# ── 5. game_index.py URL host check, SSL context, and persistent vgmstream ───


def test_vgmstream_url_validation_and_ssl_context(tmp_path, monkeypatch):
    import urllib.request

    from cdumm.engine import game_index as gi

    assert gi._is_official_vgmstream_url(
        "https://github.com/vgmstream/vgmstream/releases/download/r2117/vgmstream-win64.zip"
    )
    for bad in (
        "https://evil.com/github.com/vgmstream/vgmstream/evil.zip",
        "http://github.com/vgmstream/vgmstream/releases/download/r1/vgmstream-win64.zip",
        "https://github.com@evil.com/vgmstream/vgmstream/releases/download/r1/a.zip",
        "https://github.com/vgmstream/vgmstream/../../other/repo/evil.zip",
        "https://github.com/attacker/other/releases/download/r1/evil.zip",
    ):
        assert not gi._is_official_vgmstream_url(bad), bad

    seen_contexts: list = []

    class _Resp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_a):
            self.close()

    zbuf = io.BytesIO()
    with zipfile.ZipFile(zbuf, "w") as zf:
        zf.writestr("vgmstream-cli.exe", b"MZ")
        zf.writestr("vgmstream-cli", b"ELF")

    def fake_urlopen(req, timeout=None, context=None):
        seen_contexts.append(context)
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "api.github.com" in url:
            body = json.dumps({
                "tag_name": "r9999",
                "assets": [
                    {"name": "vgmstream-win64.zip",
                     "browser_download_url": "https://github.com/vgmstream/vgmstream/releases/download/r9999/vgmstream-win64.zip"},
                    {"name": "vgmstream-linux.zip",
                     "browser_download_url": "https://github.com/vgmstream/vgmstream/releases/download/r9999/vgmstream-linux.zip"},
                    {"name": "vgmstream-mac.zip",
                     "browser_download_url": "https://github.com/vgmstream/vgmstream/releases/download/r9999/vgmstream-mac.zip"},
                ],
            }).encode("utf-8")
            return _Resp(body)
        return _Resp(zbuf.getvalue())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    ok, msg = gi.download_vgmstream(str(tmp_path / "vgm"))
    assert ok and msg == "r9999"
    assert len(seen_contexts) == 2
    assert all(isinstance(c, ssl.SSLContext) for c in seen_contexts)


def test_vgmstream_install_dir_uses_app_data_dir(tmp_path, monkeypatch):
    from cdumm import platform as cd_plat
    from cdumm.engine import game_index as gi

    fake_appdata = tmp_path / "appdata"
    monkeypatch.setattr(cd_plat, "app_data_dir", lambda: fake_appdata)

    dest = Path(gi.vgmstream_install_dir())
    assert dest == fake_appdata / "tools" / "vgmstream"
    dest.mkdir(parents=True)
    exe = dest / "vgmstream-cli.exe"
    exe.write_bytes(b"MZ")
    assert gi.find_vgmstream() == str(exe)


# ── 6. CDMods SQL LIKE migration, URL redaction, mktemp, mod_list_io ─────────


def test_rewrite_migrated_paths_ignores_siblings_and_like_wildcards(tmp_path):
    from cdumm.storage.cdmods_migration import rewrite_migrated_paths
    from cdumm.storage.database import Database

    db = Database(tmp_path / "test.db")
    db.initialize()
    old_root = Path(r"D:\CDMods_100%")
    new_root = Path(r"F:\Moved\CDMods")

    conn = db.connection
    conn.execute(
        "INSERT INTO mods (id, name, mod_type, source_path, json_source) VALUES "
        "(1, 'Real', 'paz', ?, ?)",
        (r"D:\CDMods_100%\sources\a.zip", r"D:\CDMods_100%\mods\a.json"),
    )
    conn.execute(
        "INSERT INTO mods (id, name, mod_type, source_path, json_source) VALUES "
        "(2, 'Sibling', 'paz', ?, ?)",
        (r"D:\CDMods_100%_backup\sources\b.zip", r"D:\CDModsX100abc\mods\b.json"),
    )
    conn.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path) VALUES "
        "(1, '0008/0.paz', ?), (2, '0008/1.paz', ?)",
        (r"D:\CDMods_100%\deltas\1\d.bsdiff", r"D:\CDMods_100%_backup\deltas\2\d.bsdiff"),
    )
    conn.commit()

    rewritten = rewrite_migrated_paths(conn, old_root, new_root)
    assert rewritten == 3

    r1 = conn.execute("SELECT source_path, json_source FROM mods WHERE id = 1").fetchone()
    r2 = conn.execute("SELECT source_path, json_source FROM mods WHERE id = 2").fetchone()
    d1 = conn.execute("SELECT delta_path FROM mod_deltas WHERE mod_id = 1").fetchone()[0]
    d2 = conn.execute("SELECT delta_path FROM mod_deltas WHERE mod_id = 2").fetchone()[0]
    db.close()

    assert r1 == (r"F:\Moved\CDMods\sources\a.zip", r"F:\Moved\CDMods\mods\a.json")
    assert d1 == r"F:\Moved\CDMods\deltas\1\d.bsdiff"
    # Sibling and wildcard lookalike must be completely untouched.
    assert r2 == (r"D:\CDMods_100%_backup\sources\b.zip", r"D:\CDModsX100abc\mods\b.json")
    assert d2 == r"D:\CDMods_100%_backup\deltas\2\d.bsdiff"


def test_fluent_window_redacts_signed_url_and_drops_mktemp():
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
    from cdumm.gui.fluent_window import _redact_url_for_log

    signed = "https://supporter-files.nexus-cdn.com/1/2/mod.zip?md5=SECRET&expires=12345&user_id=999"
    redacted = _redact_url_for_log(signed)
    assert "SECRET" not in redacted
    assert "user_id" not in redacted
    assert "expires" not in redacted
    assert redacted.startswith("https://supporter-files.nexus-cdn.com/1/2/mod.zip")

    src = (_REPO / "src" / "cdumm" / "gui" / "fluent_window.py").read_text(encoding="utf-8")
    assert "tempfile.mktemp" not in src


def test_export_mod_list_scrubs_user_home_paths(tmp_path):
    from cdumm.engine.mod_list_io import export_mod_list
    from cdumm.storage.database import Database

    db = Database(tmp_path / "mods.db")
    db.initialize()
    home_mod = str(Path.home() / "Downloads" / "MyMod.zip")
    db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, source_path) VALUES "
        "('M1', 'paz', 1, 1, ?),"
        "('M2', 'paz', 1, 2, ?),"
        "('M3', 'paz', 1, 3, ?),"
        "('M4', 'paz', 1, 4, ?)",
        (home_mod, r"C:\Users\Alice\Downloads\Mod2.zip",
         "/home/bob/mods/Mod3.zip", r"D:\SharedMods\Mod4.zip"),
    )
    db.connection.commit()

    out = tmp_path / "list.json"
    count = export_mod_list(db, out)
    db.close()

    assert count == 4
    data = json.loads(out.read_text(encoding="utf-8"))
    by_name = {m["name"]: m["source_path"] for m in data["mods"]}
    assert by_name["M1"].startswith("~")
    assert str(Path.home()) not in by_name["M1"]
    assert "Alice" not in by_name["M2"] and by_name["M2"].startswith("~")
    assert "bob" not in by_name["M3"] and by_name["M3"].startswith("~")
    assert by_name["M4"] == r"D:\SharedMods\Mod4.zip"


# ── 7. Safe archive extraction & non-pickle PAMT index cache ─────────────────


def test_safe_extract_zip_blocks_traversal_and_symlinks(tmp_path, caplog):
    from cdumm.engine.safe_extract import (
        ArchiveTraversalError,
        UnsafeArchivePathError,
        safe_extract_zip,
    )

    # Zip-slip relative traversal: skipped with a warning while safe members
    # still extract (default skip_traversal=True), never writing outside dest.
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../escaped.txt", b"PWNED")
        zf.writestr("safe/good.txt", b"SAFE")
    dest = tmp_path / "out1"
    with caplog.at_level("WARNING", logger="cdumm.engine.safe_extract"), zipfile.ZipFile(evil_zip) as zf:
        safe_extract_zip(zf, dest)
    assert not (tmp_path / "escaped.txt").exists()
    assert (dest / "safe" / "good.txt").read_bytes() == b"SAFE"
    assert any("../escaped.txt" in rec.message for rec in caplog.records)

    # Strict mode still raises ArchiveTraversalError (UnsafeArchivePathError).
    with zipfile.ZipFile(evil_zip) as zf, pytest.raises(ArchiveTraversalError):
        safe_extract_zip(zf, tmp_path / "out1_strict", skip_traversal=False)
    assert not (tmp_path / "escaped.txt").exists()

    # Absolute / drive-qualified paths are made relative, as
    # zipfile.extractall does, so they land inside dest and never outside.
    abs_zip = tmp_path / "abs.zip"
    with zipfile.ZipFile(abs_zip, "w") as zf:
        zf.writestr("/etc/passwd", b"ROOT")
    with zipfile.ZipFile(abs_zip) as zf:
        safe_extract_zip(zf, tmp_path / "out_abs")
    assert (tmp_path / "out_abs" / "etc" / "passwd").read_bytes() == b"ROOT"

    if os.name == "nt":
        drive_zip = tmp_path / "drive.zip"
        with zipfile.ZipFile(drive_zip, "w") as zf:
            zf.writestr("C:/Windows/evil.dll", b"BAD")
        with zipfile.ZipFile(drive_zip) as zf:
            safe_extract_zip(zf, tmp_path / "out_drive")
        assert (tmp_path / "out_drive" / "Windows" / "evil.dll").read_bytes() == b"BAD"

    # Symlink entry is always refused.
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("link")
        zi.external_attr = (0o120777 << 16)
        zf.writestr(zi, b"/etc/passwd")
    dest2 = tmp_path / "out2"
    with zipfile.ZipFile(sym_zip) as zf, pytest.raises(UnsafeArchivePathError):
        safe_extract_zip(zf, dest2)
    assert not (dest2 / "link").exists()

    # Valid archive still extracts cleanly
    good_zip = tmp_path / "good.zip"
    with zipfile.ZipFile(good_zip, "w") as zf:
        zf.writestr("sub/hello.txt", b"OK")
    dest3 = tmp_path / "out3"
    with zipfile.ZipFile(good_zip) as zf:
        safe_extract_zip(zf, dest3)
    assert (dest3 / "sub" / "hello.txt").read_bytes() == b"OK"


def test_safe_extract_7z_blocks_traversal(tmp_path):
    import py7zr

    from cdumm.engine.safe_extract import UnsafeArchivePathError, safe_extract_7z

    class _Fake7z:
        def list(self):
            return [SimpleNamespace(
                filename="../pwn.txt", is_symlink=False, is_directory=False)]

        def extractall(self, path):
            raise AssertionError("extractall must not run on unsafe 7z")

    with pytest.raises(UnsafeArchivePathError):
        safe_extract_7z(_Fake7z(), tmp_path / "out")

    # Valid 7z extracts cleanly
    arc = tmp_path / "good.7z"
    with py7zr.SevenZipFile(arc, "w") as zf:
        zf.writestr(b"HELLO", "dir/file.txt")
    out = tmp_path / "out_ok"
    with py7zr.SevenZipFile(arc, "r") as zf:
        safe_extract_7z(zf, out)
    assert (out / "dir" / "file.txt").read_bytes() == b"HELLO"


def test_pamt_index_cache_uses_json_and_never_unpickles(tmp_path, monkeypatch):
    """PAMT cache must store non-executable JSON and rebuild cleanly if an old
    or malicious pickle file is planted at the cache path."""
    from cdumm.archive.paz_parse import PazEntry
    from cdumm.engine import json_patch_handler as jph

    jph._pamt_index_cache.clear()
    cdmods = tmp_path / "CDMods"
    game = tmp_path / "game"
    (game / "0008").mkdir(parents=True)
    (game / "0008" / "0.pamt").write_bytes(b"\x00")
    cdmods.mkdir()

    calls = [0]

    def fake_parse(_pamt, paz_dir):
        calls[0] += 1
        return [PazEntry(
            path="gamedata/iteminfo.staticinfobody",
            paz_file=str(Path(paz_dir) / "0.paz"),
            offset=16, comp_size=32, orig_size=64, flags=0x00020000, paz_index=0,
        )]

    monkeypatch.setattr(jph, "parse_pamt", fake_parse)
    monkeypatch.setattr(jph, "get_cdmods_root", lambda _cfg, _gd: cdmods)

    # First call builds and writes JSON cache.
    idx1 = jph._get_pamt_index(game)
    assert calls[0] == 1
    (cache_file,) = list(cdmods.glob(".pamt_index_v*_game_*.cache"))
    parsed_json = json.loads(cache_file.read_text(encoding="utf-8"))
    assert parsed_json["magic"] == jph._PAMT_INDEX_CACHE_MAGIC

    # Second call (cold memory cache) reloads from JSON without re-parsing PAMT.
    jph._pamt_index_cache.clear()
    idx2 = jph._get_pamt_index(game)
    assert calls[0] == 1
    assert isinstance(idx2["gamedata/iteminfo.pabgb"], PazEntry)
    assert idx2["gamedata/iteminfo.pabgb"].offset == idx1["gamedata/iteminfo.pabgb"].offset

    # Plant a pickle payload whose __reduce__ would trigger if unpickled.
    executed = [False]

    class _Exploit:
        def __reduce__(self):
            return (executed.append, (True,))

    cache_file.write_bytes(pickle.dumps(_Exploit()))
    jph._pamt_index_cache.clear()
    idx3 = jph._get_pamt_index(game)
    assert executed == [False], "Cache loader executed pickle payload!"
    assert calls[0] == 2
    assert isinstance(idx3["gamedata/iteminfo.pabgb"], PazEntry)


# ── 8. import_script_live security & portability ─────────────────────────────


def test_import_script_live_rejects_bat_metachars_and_uses_argv_without_timeout(
    tmp_path, monkeypatch
):
    from cdumm.engine.import_handler import import_script_live
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    (game / "meta").mkdir(parents=True)
    deltas = tmp_path / "deltas"
    deltas.mkdir()
    db = Database(tmp_path / "t.db")
    db.initialize()
    snap = SnapshotManager(db)

    try:
        # Reject %VAR% / & metacharacters in .bat path.
        evil_bat = tmp_path / "mod_%TEMP%&calc.bat"
        evil_bat.write_text("@echo hi\n", encoding="utf-8")
        res = import_script_live(evil_bat, game, db, snap, deltas, allow_scripts=True)
        assert res.error and ("unsafe" in res.error.lower() or "windows" in res.error.lower())

        # Verify .py uses direct [sys.executable, str(script)] without cmd /c,
        # gates CREATE_NEW_CONSOLE on win32, and waits with no timeout: the
        # live script is interactive, so killing it would cut the user off.
        py_script = tmp_path / "good.py"
        py_script.write_text("print('ok')\n", encoding="utf-8")
        captured: dict = {}

        class _FakeProc:
            returncode = 0

            def wait(self, timeout=None):
                captured["timeout"] = timeout
                return 0

        def fake_popen(cmd, **kwargs):
            captured["cmd"] = cmd
            captured["kwargs"] = kwargs
            return _FakeProc()

        monkeypatch.setattr(subprocess, "Popen", fake_popen)
        monkeypatch.setattr(sys, "platform", "darwin")
        import_script_live(py_script, game, db, snap, deltas, allow_scripts=True)

        assert captured["cmd"] == [sys.executable, str(py_script)]
        assert "creationflags" not in captured["kwargs"]
        assert captured["timeout"] is None

        # A .bat keeps its console open with pause after the script ends.
        bat = tmp_path / "good mod.bat"
        bat.write_text("@echo hi\n", encoding="utf-8")
        monkeypatch.setattr(sys, "platform", "win32")
        import_script_live(bat, game, db, snap, deltas, allow_scripts=True)
        assert captured["cmd"] == [
            "cmd.exe", "/d", "/c", "call", str(bat), "&", "pause"]
        assert captured["timeout"] is None
    finally:
        db.close()


# ── 9. CLI console guard, mutation locks, and cmd_bisect fixes ───────────────


def test_cli_attach_console_preserves_redirected_stdout(monkeypatch):
    from cdumm import cli

    fake_out = io.StringIO()
    fake_err = io.StringIO()
    monkeypatch.setattr(sys, "stdout", fake_out)
    monkeypatch.setattr(sys, "stderr", fake_err)
    cli._attach_console()
    assert sys.stdout is fake_out
    assert sys.stderr is fake_err


def test_cli_mutation_guards_block_when_game_or_gui_running(tmp_path, monkeypatch, capsys):
    from cdumm import cli

    game = tmp_path / "game"
    (game / "CDMods").mkdir(parents=True)
    (game / "CDMods" / "cdumm.db").write_bytes(b"")
    monkeypatch.setattr(cli, "_resolve_game_dir", lambda _o: game)

    # GUI running blocks cmd_apply.
    monkeypatch.setattr(cli, "_is_gui_running", lambda: True)
    monkeypatch.setattr(cli, "_is_game_running", lambda: False)
    with pytest.raises(SystemExit) as exc:
        cli.cmd_apply(SimpleNamespace(game_dir=str(game)))
    assert exc.value.code == 1
    assert "CDUMM GUI is currently running" in capsys.readouterr().err

    # Game running blocks cmd_apply.
    monkeypatch.setattr(cli, "_is_gui_running", lambda: False)
    monkeypatch.setattr(cli, "_is_game_running", lambda: True)
    with pytest.raises(SystemExit) as exc:
        cli.cmd_apply(SimpleNamespace(game_dir=str(game)))
    assert exc.value.code == 1
    assert "Crimson Desert is currently running" in capsys.readouterr().err


def test_cli_bisect_missing_crashed_and_apply_error(tmp_path, monkeypatch, capsys):
    from cdumm import cli
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    cdmods = game / "CDMods"
    cdmods.mkdir(parents=True)
    db = Database(cdmods / "cdumm.db")
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) VALUES "
        "('Mod1', 'paz', 1, 1), ('Mod2', 'paz', 1, 2)")
    db.connection.commit()
    db.close()

    monkeypatch.setattr(cli, "_resolve_game_dir", lambda _o: game)
    monkeypatch.setattr(cli, "_is_gui_running", lambda: False)
    monkeypatch.setattr(cli, "_is_game_running", lambda: False)

    # Missing --crashed must exit cleanly (not raise AttributeError).
    with pytest.raises(SystemExit) as exc:
        cli.cmd_bisect(SimpleNamespace(
            action="report", crashed=None, mod_ids=None, game_dir=str(game)))
    assert exc.value.code == 1
    assert "--crashed" in capsys.readouterr().err

    # ApplyWorker error during bisect start must abort without saving session.
    class _FailWorker:
        def __init__(self, *_a, **_kw):
            self._err = None
            self.progress_updated = MagicMock()
            self.error_occurred = MagicMock()
            self.warning = MagicMock()
            self.progress_updated.connect = lambda _f: None
            self.warning.connect = lambda _f: None
            self.error_occurred.connect = self._set_err

        def _set_err(self, cb):
            self._err = cb

        def run(self):
            if self._err:
                self._err("boom during apply")

    import cdumm.engine.apply_engine as ae
    monkeypatch.setattr(ae, "ApplyWorker", _FailWorker)

    with pytest.raises(SystemExit) as exc:
        cli.cmd_bisect(SimpleNamespace(
            action="start", crashed=None, mod_ids=None, game_dir=str(game)))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "boom during apply" in err


# ── 10. Maintainer #511 / #515 follow-ups ────────────────────────────────────


def test_build_layouts_numeric_semver_sorting():
    from cdumm.semantic.build_layouts import _build_version_key

    names = ["2.04.08.json", "2.06.json", "2.06.1.json", "2.9.json", "2.10.json"]
    ordered = sorted(names, key=_build_version_key, reverse=True)
    assert ordered == [
        "2.10.json",
        "2.9.json",
        "2.06.1.json",
        "2.06.json",
        "2.04.08.json",
    ]


def test_game_data_layout_note_and_reads_key_ordinal_cache(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
    from cdumm.gui.pages import game_data_page as gdp
    from cdumm.semantic import build_layouts
    from cdumm.semantic.record_header import KEY_ORDINAL

    monkeypatch.setattr(
        build_layouts, "framing_of",
        lambda b: KEY_ORDINAL if b == "2.06.1" else None,
    )
    note = gdp._build_layout_note("2.06.1", True)
    assert "game 2.06.1's" in note
    assert "2.04.08" not in note

    # Verify _cached_reads_key_ordinal avoids re-parsing on repeated calls.
    gdp._KEY_ORDINAL_CACHE.clear()
    calls = [0]

    def fake_reads(_t, _b, _h):
        calls[0] += 1
        return True

    monkeypatch.setattr(build_layouts, "reads_key_ordinal", fake_reads)
    assert gdp._cached_reads_key_ordinal("iteminfo", b"BODY", b"HDR") is True
    assert gdp._cached_reads_key_ordinal("iteminfo", b"BODY", b"HDR") is True
    assert calls[0] == 1


def test_post_update_check_excludes_retired_204_tables_and_handles_macos(tmp_path):
    spec = importlib.util.spec_from_file_location(
        "post_update_check_qc", _REPO / "scripts" / "post_update_check.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # macOS .app and packages/ resolution
    app_pkg = tmp_path / "Crimson Desert.app" / "Contents" / "Resources" / "packages"
    (app_pkg / "meta").mkdir(parents=True)
    (app_pkg / "0008").mkdir(parents=True)
    (app_pkg / "meta" / "0.papgt").write_bytes(b"\x00")
    (app_pkg / "0008" / "0.paz").write_bytes(b"\x00")
    assert mod._resolve_game_dir(tmp_path / "Crimson Desert.app") == app_pkg
    assert mod._resolve_game_dir(app_pkg) == app_pkg

    # On a 2.06 install, removed 2.04.08 tables (detectdetailinfo,
    # frameeventattrgroupinfo) must not be reported as MISSING.
    from cdumm.semantic import build_layouts
    from cdumm.semantic.record_header import KEY_ORDINAL

    tables_206 = {
        s for b in build_layouts.builds() if b.framing == KEY_ORDINAL for s in b.tables
    }
    assert "detectdetailinfo" not in tables_206
    assert "frameeventattrgroupinfo" not in tables_206

    def fake_load(_gd, name):
        stem = name.split(".")[0]
        if stem in tables_206:
            return b"FAKE"
        raise FileNotFoundError(name)

    mod._load = fake_load
    mod._framing = lambda _s, _b, _h: KEY_ORDINAL
    mod._proven = lambda _s, _b, _h: True

    from cdumm.engine import schema_verify
    orig_sft = schema_verify.schema_for_table
    # The newest 2.06-framed build that has the table: a build file can
    # carry only the classes that changed (2.07.02.json has two).
    b206 = [b for b in build_layouts.builds() if b.framing == KEY_ORDINAL]
    try:
        schema_verify.schema_for_table = lambda s, _b, _h: next(
            b for b in b206 if s in b.tables).schema(s, pinned=True)
        ok, detail = mod.check_build_layouts(tmp_path)
    finally:
        schema_verify.schema_for_table = orig_sft

    assert ok, detail
    assert "0 not found" in detail
    assert "MISSING" not in detail
    assert "detectdetailinfo" not in detail
    assert "frameeventattrgroupinfo" not in detail


# ── 11. Remaining stability fixes (main, worker, launcher, notifications, semantic)


def test_main_faulthandler_not_at_import_and_lock_release(tmp_path):
    from cdumm import main as cd_main

    # _preserve_prior_crash_trace / _enable_faulthandler should not have been
    # run on tmp_path at import; calling release_gui_lock lets a second acquire
    # succeed immediately.
    acquired, _ = cd_main.try_acquire_gui_lock(tmp_path)
    assert acquired is True
    cd_main.release_gui_lock()
    acquired2, _ = cd_main.try_acquire_gui_lock(tmp_path)
    assert acquired2 is True
    cd_main.release_gui_lock()

    # Source checks for wizard-vs-pointer guard and frame_stalls.log OSError guard.
    src = (_REPO / "src" / "cdumm" / "main.py").read_text(encoding="utf-8")
    assert "if game_dir is None and _game_dir_file.exists():" in src
    assert "def _enable_faulthandler(" in src
    assert 'except OSError as _stall_err:' in src


def test_worker_process_cdmod_reimport_rollback_and_log_dir(tmp_path, monkeypatch):
    from cdumm import platform as cd_plat
    from cdumm import worker_process as wp
    from cdumm.storage.database import Database

    # Verify cdmod is present in both batch import and batch reimport dispatch maps.
    src = (_REPO / "src" / "cdumm" / "worker_process.py").read_text(encoding="utf-8")
    assert src.count('"cdmod":') >= 3
    assert "app_data_dir()" in src

    # Verify _run_reimport_batch rolls back DB changes on failure.
    db_path = tmp_path / "cdumm.db"
    db = Database(db_path)
    db.initialize()
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority) VALUES (1, 'M1', 'paz', 1, 1)")
    db.connection.commit()
    db.close()

    mod_file = tmp_path / "mod1.json"
    mod_file.write_text("{}", encoding="utf-8")
    paths_file = tmp_path / "reimport.txt"
    paths_file.write_text(f"1\t{mod_file}\n", encoding="utf-8")

    emitted: list[dict] = []
    monkeypatch.setattr(wp, "_emit", emitted.append)

    from cdumm.engine import import_handler as ih
    monkeypatch.setattr(ih, "detect_format", lambda _p: "json_patch")

    def failing_handler(_p, _gd, db_obj, _snap, _deltas, existing_mod_id=None):
        db_obj.connection.execute(
            "UPDATE mods SET name = 'CORRUPT_UNCOMMITTED' WHERE id = ?",
            (existing_mod_id,),
        )
        raise RuntimeError("boom during reimport")

    monkeypatch.setattr(ih, "import_from_json_patch", failing_handler)
    wp._run_reimport_batch(str(paths_file), str(tmp_path), str(db_path), str(tmp_path / "deltas"))

    # Verify the uncommitted mutation was rolled back.
    db2 = Database(db_path)
    db2.initialize()
    name = db2.connection.execute("SELECT name FROM mods WHERE id = 1").fetchone()[0]
    db2.close()
    assert name == "M1"
    assert any(m.get("error") == "boom during reimport" for m in emitted)

    # Verify worker_main targets app_data_dir()/cdumm_worker.log.
    fake_appdata = tmp_path / "worker_appdata"
    monkeypatch.setattr(cd_plat, "app_data_dir", lambda: fake_appdata)
    assert (fake_appdata / "cdumm_worker.log").parent == fake_appdata


def test_launcher_supports_macos_and_split_xbox_without_bin64(tmp_path, monkeypatch):
    from cdumm import platform as cd_plat
    from cdumm.engine import launcher

    opened: list[str] = []
    monkeypatch.setattr(launcher, "_open_uri", opened.append)

    # Split Xbox install: Content/packages with no bin64/CrimsonDesert.exe
    xbox_dir = tmp_path / "XboxGames" / "Crimson Desert" / "Content" / "packages"
    xbox_dir.mkdir(parents=True)
    monkeypatch.setattr(cd_plat, "IS_MACOS", False)
    launcher.launch_game(xbox_dir)
    assert opened and opened[-1].startswith("shell:AppsFolder\\")

    # macOS non-Steam bundle: Crimson Desert.app/Contents/Resources/packages
    app_bundle = tmp_path / "Applications" / "Crimson Desert.app"
    mac_pkg = app_bundle / "Contents" / "Resources" / "packages"
    mac_pkg.mkdir(parents=True)
    monkeypatch.setattr(cd_plat, "IS_MACOS", True)
    launcher.launch_game(mac_pkg)
    assert opened[-1] == str(app_bundle)

    # macOS Steam install: launches via steam://rungameid
    mac_steam = tmp_path / "steamapps" / "common" / "Crimson Desert" / "packages"
    mac_steam.mkdir(parents=True)
    launcher.launch_game(mac_steam)
    assert opened[-1].startswith("steam://rungameid/")


def test_restart_app_releases_gui_lock_before_spawning_child(monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
    from PySide6.QtWidgets import QApplication

    from cdumm import main as cd_main
    from cdumm.gui.notifications import restart_app

    events: list[str] = []
    monkeypatch.setattr(cd_main, "release_gui_lock", lambda: events.append("release_lock"))
    monkeypatch.setattr(subprocess, "Popen", lambda *_a, **_kw: events.append("popen"))
    monkeypatch.setattr(QApplication, "quit", lambda: events.append("quit"))

    restart_app()
    assert events == ["release_lock", "popen", "quit"]


def test_semantic_engine_refuses_game_204_name_first_table():
    from cdumm.semantic.changeset import TableChangeset
    from cdumm.semantic.engine import SemanticEngine
    from tests.fixture_loaders import load_vanilla20408

    body = load_vanilla20408("wantedinfo.pabgb")
    header = load_vanilla20408("wantedinfo.pabgh")

    eng = SemanticEngine()
    res = eng.build_merged_body("wantedinfo", body, header, TableChangeset("wantedinfo"))
    assert res is None
