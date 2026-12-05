"""Importing a mod must not diff it against another mod's applied folder.

_detect_standalone_mod compared a mod's NNNN/0.pamt only with whatever sat
at game_dir/NNNN. For NNNN >= 0036 that folder is vanilla only if the
snapshot lists it: before hashing, the snapshot deletes every 0036+ folder
except Steam language packs (SnapshotWorker._create_snapshot), so one it
doesn't list was put there later, by a mod. When the PAMT sizes matched,
the new mod was imported as entry patches of the other mod's folder.
Measured at 4d35ed3 with the real import worker and ApplyWorker on a
synthetic legacy install: the fresh import wrote a 0036/0.paz entry row
and a 0036/0.pamt vanilla-size row for the new mod and no folder of its
own. With rows of that shape Apply backs the other mod's PAMT up into
CDMods/vanilla as if it were vanilla, and disabling the other mod deletes
0036/0.pamt, keeps its 0.paz (the new mod's row claims the path) and drops
0036 from the PAPGT, which leaves the new mod's entry row on a 0036/0.paz
that no PAMT or PAPGT entry names any more.

Steam's voice packs (optional PAPGT slots, #395) stay exempt, unless CDUMM
added the slot's 0.pamt itself (the Fix Everything rule, #474). CDUMM's own
converted output (Crimson Browser, loose-file and texture mods) keeps the
old rule: its numbered folder is a copy of the one on disk. A re-import
replaces the installed version, so it is classified like a fresh import.
"""
from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.archive.papgt_manager import encode_papgt_entry_flags

_ENTRY = "character/cc/head.pac"
_LISTED = encode_papgt_entry_flags()  # how Apply lists a mod folder
_VOICE_SLOT = encode_papgt_entry_flags(is_optional=1, lang_type=0x0100)  # 0x00010001


def _paz_pamt(files: dict[str, bytes]) -> tuple[bytes, bytes]:
    """Uncompressed PAZ + PAMT built by CDUMM's own overlay writer,
    which parse_pamt reads back."""
    from cdumm.archive.overlay_builder import build_overlay
    paz, pamt, _entries = build_overlay(
        [(data, {"entry_path": ep, "pamt_dir": "", "compression_type": 0})
         for ep, data in files.items()],
        game_dir=None)
    return paz, pamt


def _write_dir(d: Path, files: dict[str, bytes]) -> tuple[bytes, bytes]:
    paz, pamt = _paz_pamt(files)
    d.mkdir(parents=True, exist_ok=True)
    (d / "0.paz").write_bytes(paz)
    (d / "0.pamt").write_bytes(pamt)
    return paz, pamt


def _build_papgt(entries: list[tuple[str, int]]) -> bytes:
    """Legacy (pre-2.04) PAPGT; the builder from
    tests/test_language_pack_dirs_survive.py."""
    st = bytearray()
    offs = []
    for n, _f in entries:
        offs.append(len(st))
        st += n.encode() + b"\x00"
    body = bytearray()
    for (_n, f), o in zip(entries, offs):
        body += struct.pack("<III", f, o, 0)
    body += struct.pack("<I", len(st)) + st
    header = b"\x01\x02\x03\x04" + b"\x00" * 4 + bytes([len(entries), 0xFF, 0xFF, 0xFF])
    return bytes(header + body)


def _rows(db, mod_id: int) -> list[tuple]:
    return db.connection.execute(
        "SELECT file_path, entry_path, is_new FROM mod_deltas "
        "WHERE mod_id = ? ORDER BY id", (mod_id,)).fetchall()


def _ours(root: Path) -> Path:
    """Human Female: ships 0036 with Orc Male's entry list (so the same
    PAMT size) and different bytes."""
    _write_dir(root / "0036", {_ENTRY: b"HUMANv1-" * 16})
    return root


class _StandIn:
    """The SnapshotManager stand-in other tests pass: get_file_hash only."""

    def get_file_hash(self, rel_path):
        return None


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    """Keep get_cdmods_root(None, ...) off any real pointer file and the
    version stamp off the real exe."""
    from cdumm.engine import cdmods_paths
    from cdumm.engine import import_handler as ih
    monkeypatch.setattr(cdmods_paths, "_APP_DATA_DIR", tmp_path / "_appdata_isolate")
    monkeypatch.setattr("cdumm.engine.version_detector.detect_game_version",
                        lambda _game_dir: "testver")
    ih.clear_assigned_dirs()
    yield
    ih.clear_assigned_dirs()


@pytest.fixture
def env(tmp_path):
    """Legacy-layout game: vanilla 0008 in the snapshot, and Orc Male's
    standalone 0036 applied (on disk, new-file rows, no snapshot row)."""
    from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    _write_dir(game / "0008", {"gamedata/iteminfo.pabgb": b"VANILLA-" * 64})
    (game / "meta").mkdir()
    (game / "meta" / "0.papgt").write_bytes(
        _build_papgt([("0036", _LISTED), ("0008", _LISTED)]))
    deltas = game / "CDMods" / "deltas"
    deltas.mkdir(parents=True)
    db = Database(game / "CDMods" / "cdumm.db")
    db.initialize()
    for rel in ("0008/0.pamt", "0008/0.paz"):
        h, size = hash_file(game / rel)
        db.connection.execute(
            "INSERT INTO snapshots (file_path, file_hash, file_size) "
            "VALUES (?, ?, ?)", (rel, h, size))

    paz, pamt = _write_dir(game / "0036", {_ENTRY: b"ORCMALE-" * 16})
    other = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) "
        "VALUES ('Orc Male', 'paz', 1, 1)").lastrowid
    (deltas / str(other)).mkdir()
    for name, data in (("0.paz", paz), ("0.pamt", pamt)):
        copy = deltas / str(other) / f"0036_{name}.newfile"
        copy.write_bytes(data)
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, is_new) VALUES (?, ?, ?, 0, ?, 1)",
            (other, f"0036/{name}", str(copy), len(data)))
    db.connection.commit()
    yield SimpleNamespace(tmp=tmp_path, game=game, db=db, deltas=deltas,
                          other=other, snapshot=SnapshotManager(db))
    db.close()


def test_same_layout_folder_of_an_applied_mod_is_remapped(env):
    from cdumm.engine.import_handler import _detect_standalone_mod
    remap = _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, env.snapshot)
    assert remap is not None and "0036" in remap, (
        "Orc Male's applied 0036 was taken for vanilla (same PAMT size), so "
        "Human Female would be imported as patches of another mod's folder")
    new = remap["0036"]
    assert new != "0036" and new.isdigit() and len(new) == 4, remap


def test_fresh_import_does_not_patch_another_mods_applied_folder(env):
    from cdumm.engine.import_handler import import_from_folder
    before = _rows(env.db, env.other)
    res = import_from_folder(_ours(env.tmp / "HumanFemale"), env.game,
                             env.db, env.snapshot, env.deltas)
    assert res.error is None, res.error
    assert res.mod_id not in (None, env.other)
    rows = _rows(env.db, res.mod_id)
    assert rows and not [r for r in rows if r[0].startswith("0036/")], (
        f"Human Female's rows target Orc Male's applied 0036: {rows}")
    heads = {fp.split("/", 1)[0] for fp, _entry, _new in rows}
    assert len(heads) == 1, rows
    (d,) = heads
    assert sorted(fp for fp, _entry, _new in rows) == [f"{d}/0.pamt", f"{d}/0.paz"]
    assert all(is_new == 1 and entry is None for _fp, entry, is_new in rows), rows
    assert env.db.connection.execute(
        "SELECT COUNT(*) FROM mod_vanilla_sizes WHERE mod_id = ?",
        (res.mod_id,)).fetchone()[0] == 0
    assert _rows(env.db, env.other) == before


def test_cdumm_folder_in_a_voice_pack_slot_is_still_a_mod_folder(env):
    """Before #384 standalone mods were numbered from 0036, so a CDUMM
    folder can sit in a slot the 2.0 PAPGT flags optional. Its 0.pamt is
    a new-file row of a CDUMM mod, which is what tells it from Steam's."""
    from cdumm.archive.papgt_manager import language_pack_dirs
    from cdumm.engine.import_handler import _detect_standalone_mod
    (env.game / "meta" / "0.papgt").write_bytes(
        _build_papgt([("0036", _VOICE_SLOT), ("0008", _LISTED)]))
    assert "0036" in language_pack_dirs(env.game), "fixture: the slot rule alone exempts 0036"
    remap = _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, env.snapshot)
    assert remap is not None and remap.get("0036") not in (None, "0036"), remap


def test_voice_pack_installed_after_the_snapshot_keeps_the_size_rule(env):
    """Steam put a voice pack in slot 0036 after the snapshot: no snapshot
    row and no CDUMM row. It is the game's, so the size rule still decides
    (passes before and after the fix)."""
    from cdumm.engine.import_handler import _detect_standalone_mod
    env.db.connection.execute("DELETE FROM mods WHERE id = ?", (env.other,))
    env.db.connection.commit()
    (env.game / "meta" / "0.papgt").write_bytes(
        _build_papgt([("0036", _VOICE_SLOT), ("0008", _LISTED)]))
    assert _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, env.snapshot) is None


def test_removed_cdumm_folder_in_a_voice_pack_slot_is_still_a_mod_folder(env):
    """Orc Male was removed while still applied, so its rows are gone and
    its 0036 stays on disk until the next Apply undoes it. Its
    pending_reverts record names the slot's 0.pamt, so the folder is still
    CDUMM's, not Steam's voice pack."""
    from cdumm.engine.import_handler import _detect_standalone_mod
    from cdumm.engine.mod_manager import ModManager
    (env.game / "meta" / "0.papgt").write_bytes(
        _build_papgt([("0036", _VOICE_SLOT), ("0008", _LISTED)]))
    env.db.connection.execute("UPDATE mods SET applied = 1 WHERE id = ?", (env.other,))
    env.db.connection.commit()
    ModManager(env.db, env.deltas).remove_mod(env.other)
    assert (env.game / "0036" / "0.pamt").is_file() and _rows(env.db, env.other) == []
    remap = _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, env.snapshot)
    assert remap is not None and remap.get("0036") not in (None, "0036"), (
        "the removed mod's folder was taken for Steam's voice pack, so Human "
        f"Female would be imported as patches of it: {remap}")


def test_on_a_signed_game_the_record_leaves_the_voice_pack_slot_alone(env, monkeypatch):
    """On 2.04+ every folder the signed index lists is the game's and no
    Apply consumes the record, so, as in Fix Everything, the record doesn't
    take the slot out of the voice-pack exemption there: the size rule
    decides."""
    import cdumm.archive.papgt_manager as pm
    from cdumm.engine.import_handler import _detect_standalone_mod
    from cdumm.engine.mod_manager import ModManager
    (env.game / "meta" / "0.papgt").write_bytes(
        _build_papgt([("0036", _VOICE_SLOT), ("0008", _LISTED)]))
    env.db.connection.execute("UPDATE mods SET applied = 1 WHERE id = ?", (env.other,))
    env.db.connection.commit()
    ModManager(env.db, env.deltas).remove_mod(env.other)
    assert env.db.connection.execute(
        "SELECT COUNT(*) FROM pending_reverts WHERE file_path = '0036/0.pamt'"
    ).fetchone()[0] == 1
    monkeypatch.setattr(pm, "game_uses_signed_index", lambda _game_dir: True)
    assert _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, env.snapshot) is None


def test_snapshotted_0036_keeps_the_size_rule(env):
    """A 0036 the snapshot hashed (a pack present at snapshot time) is
    vanilla (passes before and after the fix)."""
    from cdumm.engine.import_handler import _detect_standalone_mod
    from cdumm.engine.snapshot_manager import hash_file
    for rel in ("0036/0.pamt", "0036/0.paz"):
        h, size = hash_file(env.game / rel)
        env.db.connection.execute(
            "INSERT INTO snapshots (file_path, file_hash, file_size) "
            "VALUES (?, ?, ?)", (rel, h, size))
    env.db.connection.commit()
    assert _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, env.snapshot) is None


@pytest.mark.parametrize("which", ["none", "empty", "stand-in"])
def test_without_a_usable_snapshot_the_size_rule_is_unchanged(env, which):
    """Passes before and after the fix."""
    from cdumm.engine.import_handler import _detect_standalone_mod
    from cdumm.engine.snapshot_manager import SnapshotManager
    if which == "none":
        snap = None
    elif which == "empty":
        env.db.connection.execute("DELETE FROM snapshots")
        env.db.connection.commit()
        snap = SnapshotManager(env.db)
    else:
        snap = _StandIn()
    assert _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, snap) is None


def test_a_reimport_moves_off_its_own_applied_folder(env):
    """A re-import replaces the installed version, so it is classified like
    a fresh import: the mod's own applied 0036 is a mod's folder, and the
    new version gets a number of its own instead of becoming patches of
    it. The old folder is recorded for the next Apply to remove."""
    from cdumm.engine.import_handler import _process_extracted_files
    env.db.connection.execute("UPDATE mods SET applied = 1 WHERE id = ?", (env.other,))
    env.db.connection.commit()
    res = _process_extracted_files(
        _ours(env.tmp / "OrcMaleV2"), env.game, env.db, env.snapshot,
        env.deltas, "Orc Male", existing_mod_id=env.other)
    assert res.error is None, res.error
    assert res.mod_id == env.other
    rows = _rows(env.db, env.other)
    numbers = {fp.split("/", 1)[0] for fp, _entry, _new in rows}
    assert len(numbers) == 1 and numbers != {"0036"}, (
        f"the re-import was imported onto its own applied folder: {rows}")
    assert all(is_new == 1 and entry is None for _fp, entry, is_new in rows), rows
    assert sorted(env.db.connection.execute(
        "SELECT file_path, is_new FROM pending_reverts").fetchall()) == [
        ("0036/0.pamt", 1), ("0036/0.paz", 1)]


def _cb_addon(root: Path) -> Path:
    """A Crimson Browser mod that ships one loose file. Only Orc Male's
    applied 0036 has an entry with that name, so the conversion resolves
    it there and copies that folder's PAZ and PAMT into its output."""
    import json
    root.mkdir(parents=True)
    (root / "manifest.json").write_text(json.dumps({
        "format": "crimson_browser_mod_v1", "id": "HeadTweak",
        "files_dir": "files"}), encoding="utf-8")
    f = root / "files" / _ENTRY
    f.parent.mkdir(parents=True)
    f.write_bytes(b"HEADTWK-" * 16)
    return root


def test_converted_output_keeps_the_size_rule(env):
    """CDUMM's conversion writes a copy of the folder it resolved into, so
    a folder of its own would store all of Orc Male's archive under the
    addon and keep it mounted after Orc Male is disabled. Passes before
    and after the fix."""
    from cdumm.engine.import_handler import import_from_folder
    res = import_from_folder(_cb_addon(env.tmp / "HeadTweak"), env.game,
                             env.db, env.snapshot, env.deltas)
    assert res.error is None, res.error
    rows = _rows(env.db, res.mod_id)
    assert rows, "the addon wrote no rows"
    assert not [r for r in rows if r[2]], (
        f"the converted addon was stored as a new folder of its own: {rows}")
    assert {fp.split("/", 1)[0] for fp, _entry, _new in rows} == {"0036"}, rows


@pytest.mark.parametrize("raises", ["has_snapshot", "language_pack_dirs"])
def test_an_error_in_the_check_keeps_the_size_rule(env, monkeypatch, raises):
    """The check never fails an import: any error falls back to the old
    rule (passes before and after the fix)."""
    import sqlite3

    from cdumm.engine.import_handler import _detect_standalone_mod

    if raises == "has_snapshot":
        class _Broken(_StandIn):
            def has_snapshot(self):
                raise sqlite3.OperationalError("database is locked")
        snap = _Broken()
    else:
        def _boom(*_a, **_k):
            raise OSError("PAPGT unreadable")
        monkeypatch.setattr("cdumm.archive.papgt_manager.language_pack_dirs", _boom)
        snap = env.snapshot
    assert _detect_standalone_mod(
        _ours(env.tmp / "HumanFemale"), env.game, snap) is None


# Live 2.0 placeholder slots (flags as in tests/test_papgt_cd20_placeholder_entries.py)
_CD20_SLOTS = [("0036", 0x00008001), ("0037", 0x00010001), ("0038", 0x00000401),
               ("0039", 0x00080001), ("0040", 0x00002001)]


@pytest.fixture
def env20(env):
    """The same game on a 2.0 layout: optional voice-pack slots 0036-0040
    with no folders on disk, so CDUMM numbers standalone folders from 0041.
    Orc Male's applied folder moves to 0041 (rows and folder)."""
    import shutil
    (env.game / "0036").rename(env.game / "0041")
    shutil.move(str(env.deltas / str(env.other)), str(env.tmp / "_orc_deltas"))
    (env.deltas / str(env.other)).mkdir()
    for name in ("0.paz", "0.pamt"):
        old = env.tmp / "_orc_deltas" / f"0036_{name}.newfile"
        new = env.deltas / str(env.other) / f"0041_{name}.newfile"
        shutil.copy2(old, new)
        env.db.connection.execute(
            "UPDATE mod_deltas SET file_path = ?, delta_path = ? "
            "WHERE mod_id = ? AND file_path = ?",
            (f"0041/{name}", str(new), env.other, f"0036/{name}"))
    env.db.connection.commit()
    papgt = _build_papgt(_CD20_SLOTS + [("0041", _LISTED), ("0008", _LISTED)])
    (env.game / "meta" / "0.papgt").write_bytes(papgt)
    (env.game / "CDMods" / "vanilla" / "meta").mkdir(parents=True)
    (env.game / "CDMods" / "vanilla" / "meta" / "0.papgt").write_bytes(
        _build_papgt(_CD20_SLOTS + [("0008", _LISTED)]))
    return env


def _ours_at(root: Path, number: str) -> Path:
    _write_dir(root / number, {_ENTRY: b"HUMANv1-" * 16})
    return root


def test_2_0_layout_author_folder_on_an_applied_0041_is_remapped(env20):
    """On 2.0 the case needs an author who ships the number another mod was
    applied at (here 0041): the slots 0036-0040 are reserved."""
    from cdumm.engine.import_handler import _detect_standalone_mod
    remap = _detect_standalone_mod(
        _ours_at(env20.tmp / "HumanFemale", "0041"), env20.game, env20.snapshot)
    assert remap is not None and "0041" in remap, remap
    new = remap["0041"]
    assert new.isdigit() and int(new) > 41, remap


def test_2_0_layout_fresh_import_gets_its_own_folder(env20):
    from cdumm.engine.import_handler import import_from_folder
    before = _rows(env20.db, env20.other)
    res = import_from_folder(_ours_at(env20.tmp / "HumanFemale", "0041"),
                             env20.game, env20.db, env20.snapshot, env20.deltas)
    assert res.error is None, res.error
    rows = _rows(env20.db, res.mod_id)
    heads = {fp.split("/", 1)[0] for fp, _entry, _new in rows}
    assert len(heads) == 1 and int(next(iter(heads))) > 41, rows
    assert all(is_new == 1 and entry is None for _fp, entry, is_new in rows), rows
    assert env20.db.connection.execute(
        "SELECT COUNT(*) FROM mod_vanilla_sizes WHERE mod_id = ?",
        (res.mod_id,)).fetchone()[0] == 0
    assert _rows(env20.db, env20.other) == before
