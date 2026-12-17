"""7z and RAR imports must convert CB, loose-file and texture mods in a
folder of their own.

_import_from_extracted (the 7z/RAR path) used to convert into
``tmp_path.parent / "_cb_converted"`` (and ``_lfm_converted`` /
``_tex_converted``). tmp_path is ``CDMods/_import_staging/<uuid>``, so
those folders were shared by every import and only emptied at GUI start.
A second import of the same kind in one session re-scanned the first
mod's converted PAZ dirs and stored them as its own deltas, kept the
first mod's 0.pamt (a 0-byte entry for a file it never touched), and a
second texture mod stacked its PATHC on the first one's.

Each test drives the real import_from_7z / import_from_rar twice on a
synthetic game dir, with the per-process state reset in between, the
way the GUI runs each import in its own worker process.
"""
from __future__ import annotations

import json
import shutil
import struct
from pathlib import Path

import pytest

# ── synthetic game ──────────────────────────────────────────────────────


def _build_pamt(entries, paz_size: int) -> bytes:
    """Minimal one-folder PAMT that parse_pamt accepts, with a valid hash."""
    from cdumm.archive.hashlittle import compute_pamt_hash

    out = bytearray()
    out += b"\x00\x00\x00\x00"
    out += struct.pack("<I", 1)
    out += b"\x00" * 8
    out += struct.pack("<II", 0, paz_size)
    folder = struct.pack("<I", 0xFFFFFFFF) + bytes([4]) + b"root"
    out += struct.pack("<I", len(folder)) + folder
    node_blob = bytearray()
    refs = []
    for name, _off, _size in entries:
        refs.append(len(node_blob))
        nm = name.encode("utf-8")
        node_blob += struct.pack("<I", 0xFFFFFFFF) + bytes([len(nm)]) + nm
    out += struct.pack("<I", len(node_blob)) + node_blob
    out += struct.pack("<I", 0)
    out += struct.pack("<I", len(entries))
    for ref, (_name, off, size) in zip(refs, entries):
        out += struct.pack("<IIIII", ref, off, size, size, 0)
    data = bytes(out)
    return struct.pack("<I", compute_pamt_hash(data)) + data[4:]


def _write_paz_dir(d: Path, files: dict[str, bytes]) -> None:
    d.mkdir(parents=True, exist_ok=True)
    blob = bytearray()
    entries = []
    for name, content in files.items():
        entries.append((name, len(blob), len(content)))
        blob += content
    (d / "0.paz").write_bytes(bytes(blob))
    (d / "0.pamt").write_bytes(_build_pamt(entries, len(blob)))


def _pathc_with(dds_paths) -> bytes:
    from cdumm.archive.pathc_handler import (
        PathcFile,
        PathcHeader,
        PathcMapEntry,
        get_path_hash,
        serialize_pathc,
    )
    pairs = sorted((get_path_hash(p), PathcMapEntry(0, 128, 256, 512, 1024))
                   for p in dds_paths)
    return serialize_pathc(PathcFile(
        header=PathcHeader(unknown0=0, unknown1=0, dds_record_size=148,
                           dds_record_count=1, hash_count=len(pairs),
                           collision_path_count=0, collision_blob_size=0),
        dds_records=[b"DDS " + b"\x00" * 144],
        key_hashes=[h for h, _ in pairs],
        map_entries=[m for _, m in pairs], collision_entries=[]))


def _dds(fill: bytes) -> bytes:
    """64x64 BC7, one mip: 16 x 16 blocks of 16 bytes = 4096 bytes
    after the header (a shorter body is refused as truncated)."""
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x1007)
    struct.pack_into("<I", hdr, 12, 64)
    struct.pack_into("<I", hdr, 16, 64)
    struct.pack_into("<I", hdr, 20, 4096)
    struct.pack_into("<I", hdr, 28, 1)
    struct.pack_into("<I", hdr, 76, 32)
    struct.pack_into("<I", hdr, 80, 0x4)
    hdr[84:88] = b"DX10"
    return bytes(hdr) + struct.pack("<5I", 98, 3, 0, 1, 0) + fill * 4096


VANILLA = {
    "0010": {"x.bin": b"x" * 32, "y.bin": b"y" * 32},
    "0011": {"z.bin": b"z" * 32},
}
# Mod A grows x.bin (appended to the PAZ, so its PAMT row moves) and edits
# z.bin in dir 0011. Mod B edits only y.bin, same size, in place.
MOD_A = {"0010/root/x.bin": b"A" * 48, "0011/root/z.bin": b"Z" * 32}
MOD_B = {"0010/root/y.bin": b"B" * 32}


@pytest.fixture
def env(tmp_path):
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database

    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    for dname, files in VANILLA.items():
        _write_paz_dir(game / dname, files)
    (game / "meta").mkdir()
    (game / "meta" / "0.pathc").write_bytes(
        _pathc_with(["/ui/texture/vanilla.dds"]))
    cdmods = game / "CDMods"
    (cdmods / "deltas").mkdir(parents=True)
    db = Database(cdmods / "cdumm.db")
    db.initialize()
    yield game, db, SnapshotManager(db), cdmods / "deltas"
    db.close()


@pytest.fixture(autouse=True)
def _stub_version(monkeypatch):
    monkeypatch.setattr(
        "cdumm.engine.version_detector.detect_game_version", lambda gd: "t")


def _fresh_worker():
    """What a new import worker process starts with. Only the folders on
    disk carry over between two imports."""
    from cdumm.engine import import_handler, json_patch_handler, mod_health_check
    import_handler.clear_assigned_dirs()
    json_patch_handler._pamt_index_cache.clear()
    mod_health_check._cached_vanilla_pamt_tuples.cache_clear()


def _tree(root: Path, files: dict[str, bytes]) -> Path:
    for rel, data in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return root


def _cb_mod(root: Path, mod_id: str, files: dict[str, bytes]) -> Path:
    _tree(root, {f"files/{k}": v for k, v in files.items()})
    (root / "manifest.json").write_text(json.dumps(
        {"format": "crimson_browser_mod_v1", "id": mod_id,
         "files_dir": "files"}))
    return root


def _loose_mod(root: Path, title: str, files: dict[str, bytes]) -> Path:
    _tree(root, {f"files/{k}": v for k, v in files.items()})
    (root / "mod.json").write_text(json.dumps(
        {"modinfo": {"title": title, "version": "1.0"}}))
    return root


def _seven(src: Path, out: Path) -> Path:
    import py7zr
    with py7zr.SevenZipFile(out, "w") as z:
        for f in sorted(src.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(src).as_posix())
    return out


def _rows(db, mod_id):
    return db.connection.execute(
        "SELECT file_path, entry_path, delta_path FROM mod_deltas "
        "WHERE mod_id = ? ORDER BY id", (mod_id,)).fetchall()


def _assert_b_has_only_its_own_change(db, result_b):
    from cdumm.engine.delta_engine import load_entry_delta
    rows = _rows(db, result_b.mod_id)
    assert {(r[0], r[1]) for r in rows} == {("0010/0.paz", "root/y.bin")}, rows
    content, _meta = load_entry_delta(Path(rows[0][2]))
    assert content == b"B" * 32


def _staging_leftovers(game: Path) -> list[str]:
    staging = game / "CDMods" / "_import_staging"
    return sorted(p.name for p in staging.iterdir()) if staging.exists() else []


# ── the 7z / RAR imports ────────────────────────────────────────────────


def test_cb_7z_second_import_stores_only_its_own_change(env, tmp_path):
    from cdumm.engine.import_handler import import_from_7z
    game, db, snap, deltas = env
    a = _seven(_cb_mod(tmp_path / "a", "modA", MOD_A), tmp_path / "A.7z")
    b = _seven(_cb_mod(tmp_path / "b", "modB", MOD_B), tmp_path / "B.7z")

    _fresh_worker()
    ra = import_from_7z(a, game, db, snap, deltas)
    assert ra.error is None, ra.error

    _fresh_worker()
    rb = import_from_7z(b, game, db, snap, deltas)
    assert rb.error is None, rb.error
    _assert_b_has_only_its_own_change(db, rb)
    # The conversion folder went away with the import.
    assert _staging_leftovers(game) == []
    # The converted PAZ copies are not archived as the mod's source.
    src = game / "CDMods" / "sources" / str(rb.mod_id)
    assert (src / "manifest.json").exists()
    assert not (src / "_cb_converted").exists()


def test_loose_file_7z_second_import_stores_only_its_own_change(env, tmp_path):
    from cdumm.engine.import_handler import import_from_7z
    game, db, snap, deltas = env
    a = _seven(_loose_mod(tmp_path / "a", "Loose A", MOD_A), tmp_path / "A.7z")
    b = _seven(_loose_mod(tmp_path / "b", "Loose B", MOD_B), tmp_path / "B.7z")

    _fresh_worker()
    assert import_from_7z(a, game, db, snap, deltas).error is None

    _fresh_worker()
    rb = import_from_7z(b, game, db, snap, deltas)
    assert rb.error is None, rb.error
    _assert_b_has_only_its_own_change(db, rb)
    assert _staging_leftovers(game) == []


def test_cb_rar_second_import_stores_only_its_own_change(
        env, tmp_path, monkeypatch):
    """import_from_rar shares _import_from_extracted with 7z. Only the
    external extractor is replaced: it copies the prepared tree."""
    from cdumm.engine import import_handler
    game, db, snap, deltas = env
    trees = {
        "A.rar": _cb_mod(tmp_path / "a", "modA", MOD_A),
        "B.rar": _cb_mod(tmp_path / "b", "modB", MOD_B),
    }

    def fake_extract(archive_path, dest):
        # Falls off the end: None is _extract_rar's "no error".
        shutil.copytree(trees[Path(archive_path).name], dest,
                        dirs_exist_ok=True)

    monkeypatch.setattr(import_handler, "_find_7z", lambda: "7z")
    monkeypatch.setattr(import_handler, "_extract_rar", fake_extract)

    _fresh_worker()
    ra = import_handler.import_from_rar(
        tmp_path / "A.rar", game, db, snap, deltas)
    assert ra.error is None, ra.error

    _fresh_worker()
    rb = import_handler.import_from_rar(
        tmp_path / "B.rar", game, db, snap, deltas)
    assert rb.error is None, rb.error
    _assert_b_has_only_its_own_change(db, rb)
    assert _staging_leftovers(game) == []


def test_texture_7z_second_import_registers_only_its_own_texture(
        env, tmp_path):
    from cdumm.archive.pathc_handler import get_path_hash, read_pathc
    from cdumm.engine.delta_engine import apply_delta_from_file
    from cdumm.engine.import_handler import import_from_7z
    game, db, snap, deltas = env
    vanilla_pathc = (game / "meta" / "0.pathc").read_bytes()
    a = _seven(_tree(tmp_path / "a", {
        "TexA/ui/texture/tex_a.dds": _dds(b"\x11")}), tmp_path / "A.7z")
    b = _seven(_tree(tmp_path / "b", {
        "TexB/ui/texture/tex_b.dds": _dds(b"\x22")}), tmp_path / "B.7z")

    _fresh_worker()
    ra = import_from_7z(a, game, db, snap, deltas)
    assert ra.error is None, ra.error
    a_dirs = {r[0].split("/")[0] for r in _rows(db, ra.mod_id)} - {"meta"}

    _fresh_worker()
    rb = import_from_7z(b, game, db, snap, deltas)
    assert rb.error is None, rb.error
    rows = _rows(db, rb.mod_id)
    b_dirs = {r[0].split("/")[0] for r in rows} - {"meta"}
    # B ships its own overlay dir and nothing from A's.
    assert b_dirs and not (b_dirs & a_dirs), (a_dirs, b_dirs)

    pathc_rows = [r for r in rows if r[0] == "meta/0.pathc"]
    assert pathc_rows, rows
    out = tmp_path / "b.pathc"
    out.write_bytes(apply_delta_from_file(vanilla_pathc, Path(pathc_rows[0][2])))
    keys = set(read_pathc(out).key_hashes)
    assert get_path_hash("/ui/texture/tex_b.dds") in keys
    assert get_path_hash("/ui/texture/tex_a.dds") not in keys
    assert get_path_hash("/ui/texture/vanilla.dds") in keys
    assert _staging_leftovers(game) == []


# ── the converters refuse a work dir that already holds output ──────────


def test_convert_to_paz_mod_refuses_a_non_empty_work_dir(env, tmp_path):
    from cdumm.engine.crimson_browser_handler import convert_to_paz_mod, detect_crimson_browser
    game, _db, _snap, _deltas = env
    manifest = detect_crimson_browser(_cb_mod(tmp_path / "b", "modB", MOD_B))
    assert manifest is not None
    work = tmp_path / "work"
    (work / "0010").mkdir(parents=True)
    stale = work / "0010" / "0.pamt"
    stale.write_bytes(b"earlier conversion")

    assert convert_to_paz_mod(manifest, game, work) is None
    assert stale.read_bytes() == b"earlier conversion"
    assert sorted(p.name for p in work.rglob("*")) == ["0.pamt", "0010"]

    # The same mod converts normally into an empty folder.
    fresh = tmp_path / "fresh"
    fresh.mkdir()
    assert convert_to_paz_mod(manifest, game, fresh) == fresh
    assert (fresh / "0010" / "0.pamt").exists()


def test_convert_texture_mod_refuses_a_non_empty_work_dir(env, tmp_path):
    from cdumm.engine.texture_mod_handler import convert_texture_mod, detect_texture_mod
    game, _db, _snap, _deltas = env
    info = detect_texture_mod(_tree(tmp_path / "b", {
        "TexB/ui/texture/tex_b.dds": _dds(b"\x22")}))
    assert info is not None
    work = tmp_path / "work"
    (work / "meta").mkdir(parents=True)
    stale = work / "meta" / "0.pathc"
    # A valid PATHC from an earlier texture conversion, which the
    # overlay would otherwise read and add to.
    earlier = _pathc_with(["/ui/texture/vanilla.dds", "/ui/texture/tex_a.dds"])
    stale.write_bytes(earlier)

    assert convert_texture_mod(info, game, work) is None
    assert stale.read_bytes() == earlier
    assert sorted(p.name for p in work.rglob("*")) == ["0.pathc", "meta"]

    fresh = tmp_path / "fresh"
    assert convert_texture_mod(info, game, fresh) == fresh
    assert (fresh / "meta" / "0.pathc").exists()
