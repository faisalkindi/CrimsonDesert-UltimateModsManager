"""Tests for the experimental game 2.04+ runtime plugin Apply & Revert route.

Every test runs against synthetic ``tmp_path`` game layouts — no game install
is read or required.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
from pathlib import Path

import pytest

import cdumm.worker_process as wp
from cdumm.archive.papgt_manager import SIGNED_INDEX_MESSAGE
from cdumm.archive.pathc_handler import PathcFile, PathcHeader, read_pathc, serialize_pathc
from cdumm.archive.paz_crypto import encrypt, lz4_compress
from cdumm.engine import runtime_apply as ra
from cdumm.engine.apply_engine import ApplyWorker, RevertWorker
from cdumm.engine.delta_engine import save_entry_delta
from cdumm.engine.snapshot_manager import SnapshotManager, detect_snapshot_drift, hash_file
from cdumm.gui.fluent_window import _compute_post_apply_issues
from cdumm.storage.config import Config
from cdumm.storage.database import Database

from .test_game204_archive_indexes import _compact_pamt
from .test_game204_signed_index_safety import _compact_papgt

# ── Synthetic 2.06 game builders (zero external files) ───────────────


def _make_pe64(
    *,
    pe_timestamp: int = 0x69E9987A,
    size_of_image: int = 0x09AD0000,
    total_size: int = 4096,
) -> bytes:
    """Build a minimal valid PE32+ (64-bit) image header."""
    buf = bytearray(total_size)
    buf[0:2] = b"MZ"
    nt_off = 0x80
    struct.pack_into("<I", buf, 0x3C, nt_off)
    buf[nt_off:nt_off + 4] = b"PE\x00\x00"
    struct.pack_into("<H", buf, nt_off + 4, 0x8664)         # Machine = AMD64
    struct.pack_into("<I", buf, nt_off + 8, pe_timestamp)   # TimeDateStamp
    struct.pack_into("<H", buf, nt_off + 20, 0xF0)          # SizeOfOptionalHeader
    opt = nt_off + 24
    struct.pack_into("<H", buf, opt, 0x20B)                 # PE32+ magic
    struct.pack_into("<I", buf, opt + 56, size_of_image)    # SizeOfImage
    return bytes(buf)


def _make_206_table_header(record_count: int = 3, record_size: int = 12) -> bytes:
    """Build a synthetic game 2.06 key-ordinal table header that satisfies
    ``record_header.looks_key_ordinal``:
    ``[u32 count] + count * ([u32 key][u32 name_len][name][u32 offset][u32 size])``."""
    out = bytearray(struct.pack("<I", record_count))
    for i in range(record_count):
        name = f"rec_{i}".encode("ascii")
        out += struct.pack("<II", 100 + i * 10, len(name)) + name
        out += struct.pack("<II", i * record_size, record_size)
    return bytes(out)


def _make_uncompressed_dds(
    width: int = 64,
    height: int = 64,
    *,
    dx10: bool = True,
    dxgi_format: int = 98,  # BC7_UNORM
    mip_count: int = 1,
    m_vals: tuple[int, int, int, int] = (0, 0, 0, 0),
    pixel_payload: bytes | None = None,
) -> bytes:
    """Build a valid synthetic DDS file (with optional DX10 extended header).

    Without ``pixel_payload`` the body holds every mip the header describes
    (block-compressed: BC1/BC4 8 bytes a 4x4 block, BC2/3/5/6/7 16;
    uncompressed: bytes a pixel), so the runtime route's truncation check
    sees a whole texture."""
    if pixel_payload is None:
        bc8 = (70, 71, 72, 79, 80, 81)
        bc16 = (73, 74, 75, 76, 77, 78, 82, 83, 84, 94, 95, 96, 97, 98, 99)
        # Uncompressed DXGI formats: bytes a pixel.
        texel = {2: 16, 10: 8, 24: 4, 28: 4, 29: 4, 41: 4, 61: 1,
                 87: 4, 88: 4, 91: 4}
        if not dx10 or dxgi_format in bc8:
            block = 8
        elif dxgi_format in bc16:
            block = 16
        elif dxgi_format in texel:
            block = 0
        else:
            raise ValueError(f"no size for DXGI format {dxgi_format}")
        size, w, h = 0, width, height
        for _ in range(max(1, mip_count)):
            if block:
                size += max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block
            else:
                size += w * h * texel[dxgi_format]
            w, h = max(1, w // 2), max(1, h // 2)
        pixel_payload = b"\xAA" * size
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)       # dwSize
    struct.pack_into("<I", hdr, 8, 0x1007)    # dwFlags
    struct.pack_into("<I", hdr, 12, height)
    struct.pack_into("<I", hdr, 16, width)
    struct.pack_into("<I", hdr, 20, len(pixel_payload))
    struct.pack_into("<I", hdr, 28, mip_count)
    struct.pack_into("<4I", hdr, 0x20, *m_vals)  # dwReserved1[0..3]
    struct.pack_into("<I", hdr, 76, 32)       # ddspf.dwSize
    struct.pack_into("<I", hdr, 80, 0x4)      # DDPF_FOURCC
    hdr[84:88] = b"DX10" if dx10 else b"DXT1"
    if dx10:
        ext = struct.pack("<5I", dxgi_format, 3, 0, 1, 0)
        return bytes(hdr) + ext + pixel_payload
    return bytes(hdr) + pixel_payload


def _build_nested_pamt(
    entries: list[tuple[str, bytes]],
    *,
    compress: bool = True,
    encrypt_entries: bool = True,
    names_as_in_game: bool = False,
) -> tuple[bytes, bytes]:
    """Build a legacy-format PAMT + PAZ pair with real folder records so
    ``parse_pamt(..., full_paths=False)`` flattens them to ``top/filename``
    while ``parse_pamt(..., full_paths=True)`` recovers the full VFS path."""
    paz_buf = bytearray()
    recs: list[tuple[int, int, int, int, int]] = []  # node_off, off, csz, osz, flags

    # Build folder tree: each segment carries a trailing '/' so build_path joins
    # them into e.g. 'ui/hud/' -> strip('/') == 'ui/hud'.
    folder_blob = bytearray()
    folder_offsets: dict[str, int] = {}

    def ensure_folder(path: str) -> int:
        if path in folder_offsets:
            return folder_offsets[path]
        if "/" in path:
            parent_path, leaf = path.rsplit("/", 1)
            parent_off = ensure_folder(parent_path)
        else:
            parent_off = 0xFFFFFFFF
            leaf = path
        off = len(folder_blob)
        # The game's own: "act" and "/chart", so a name reads "act/a.paac".
        lb = (("" if parent_off == 0xFFFFFFFF else "/") + leaf
              if names_as_in_game else leaf + "/").encode("utf-8")
        folder_blob.extend(struct.pack("<IB", parent_off, len(lb)) + lb)
        folder_offsets[path] = off
        return off

    # Group entries by folder so each folder gets a contiguous (first, count) range.
    by_folder: dict[str, list[tuple[str, bytes]]] = {}
    for rel, plain in entries:
        parts = rel.strip("/").split("/")
        folder = "/".join(parts[:-1])
        fname = parts[-1]
        by_folder.setdefault(folder, []).append((fname, plain))

    node_blob = bytearray()
    folder_recs: list[tuple[int, int, int, int]] = []  # hash, folder_ref, first, count
    for folder, items in by_folder.items():
        f_ref = ensure_folder(folder) if folder else 0xFFFFFFFF
        first = len(recs)
        for fname, plain in items:
            node_off = len(node_blob)
            nb = fname.encode("utf-8")
            node_blob += struct.pack("<IB", 0xFFFFFFFF, len(nb)) + nb

            offset = len(paz_buf)
            orig_size = len(plain)
            data = lz4_compress(plain) if compress else plain
            if encrypt_entries and fname.lower().endswith((".xml", ".css", ".html", ".js")):
                data = encrypt(data, fname)
            paz_buf += data
            flags = 0 | ((2 if compress else 0) << 16)
            recs.append((node_off, offset, len(data), orig_size, flags))
        if f_ref != 0xFFFFFFFF:
            folder_recs.append((0, f_ref, first, len(items)))

    pamt = bytearray()
    pamt += b"PAMT"
    pamt += struct.pack("<I", 1)              # paz_count = 1
    pamt += b"\x00" * 8                       # hash + zero
    pamt += struct.pack("<II", 0, len(paz_buf))
    pamt += struct.pack("<I", len(folder_blob)) + folder_blob
    pamt += struct.pack("<I", len(node_blob)) + node_blob
    pamt += struct.pack("<I", len(folder_recs))
    for h, f_ref, first, count in folder_recs:
        pamt += struct.pack("<IIII", h, f_ref, first, count)
    pamt += struct.pack("<I", len(recs))
    for node_off, offset, csz, osz, flags in recs:
        pamt += struct.pack("<IIIII", node_off, offset, csz, osz, flags)
    return bytes(pamt), bytes(paz_buf)


def _make_minimal_pathc(dds_paths: list[str], *, record_size: int = 148) -> bytes:
    """Build a minimal valid 2.06-style ``meta/0.pathc`` containing ``dds_paths``."""
    from cdumm.archive.pathc_handler import PathcMapEntry, get_path_hash
    rec0 = b"DDS " + b"\x00" * (record_size - 4)
    pairs = sorted(
        (get_path_hash(p if p.startswith("/") else "/" + p), PathcMapEntry(0, 128, 256, 512, 1024))
        for p in dds_paths
    )
    pf = PathcFile(
        header=PathcHeader(
            unknown0=0,
            unknown1=0,
            dds_record_size=record_size,
            dds_record_count=1,
            hash_count=len(pairs),
            collision_path_count=0,
            collision_blob_size=0,
        ),
        dds_records=[rec0],
        key_hashes=[h for h, _ in pairs],
        map_entries=[me for _, me in pairs],
        collision_entries=[],
    )
    return serialize_pathc(pf)


def _snapshot_tree(game_dir: Path, exclude_prefix: str = "bin64/cdumm") -> dict[str, str]:
    """Return ``{rel_posix: sha256}`` for every game file in ``game_dir``
    outside ``exclude_prefix``, ``CDMods/``, and the installed ASI binaries."""
    out: dict[str, str] = {}
    for p in sorted(game_dir.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(game_dir).as_posix()
        if (rel.startswith((exclude_prefix + "/", "CDMods/"))
                or rel in ("bin64/winmm.dll", "bin64/CdummRuntime.asi")):
            continue
        out[rel] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _make_signed_game(
    tmp_path: Path,
    *,
    include_pathc: bool = True,
    install_binaries: bool = False,
    extra_entries: list[tuple[str, bytes]] | None = None,
) -> dict:
    """Create a complete synthetic signed 2.06 game + DB + snapshot in ``tmp_path``."""
    game = tmp_path / "game"
    (game / "meta").mkdir(parents=True)
    (game / "bin64").mkdir(parents=True)
    (game / "0000").mkdir(parents=True)
    (game / "0008").mkdir(parents=True)
    (game / "0009").mkdir(parents=True)
    (game / "0012").mkdir(parents=True)

    (game / "meta" / "0.papgt").write_bytes(
        _compact_papgt(("0000", "0008", "0009", "0012", "0036"))
    )
    (game / "meta" / "0.paver").write_bytes(b"2.6.0.1")
    (game / "0000" / "0.pamt").write_bytes(_compact_pamt())
    (game / "bin64" / "CrimsonDesert.exe").write_bytes(_make_pe64())

    xml_plain = b"<config><speed>100</speed><label>vanilla</label></config>\n"
    t206_hdr = _make_206_table_header(3)
    t206_body = (
        struct.pack("<II", 100, 1000) + b"\x11\x22\x33\x44"
        + struct.pack("<II", 110, 2000) + b"\x55\x66\x77\x88"
        + struct.pack("<II", 120, 3000) + b"\x99\xaa\xbb\xcc"
    )
    dds_plain = _make_uncompressed_dds(width=32, height=32, dx10=True, m_vals=(1, 2, 3, 4))

    ui_entries: list[tuple[str, bytes]] = [("ui/hud/config.xml", xml_plain)]
    if extra_entries:
        ui_entries.extend(extra_entries)
    pamt8, paz8 = _build_nested_pamt(ui_entries)
    (game / "0008" / "0.pamt").write_bytes(pamt8)
    (game / "0008" / "0.paz").write_bytes(paz8)

    pamt9, paz9 = _build_nested_pamt([
        ("gamedata/binary__/client/bin/testtableinfo.staticinfoheader", t206_hdr),
        ("gamedata/binary__/client/bin/testtableinfo.staticinfobody", t206_body),
    ])
    (game / "0009" / "0.pamt").write_bytes(pamt9)
    (game / "0009" / "0.paz").write_bytes(paz9)

    pamt12, paz12 = _build_nested_pamt([
        ("character/texture/hero_albedo.dds", dds_plain),
    ])
    (game / "0012" / "0.pamt").write_bytes(pamt12)
    (game / "0012" / "0.paz").write_bytes(paz12)

    if include_pathc:
        (game / "meta" / "0.pathc").write_bytes(
            _make_minimal_pathc(["/character/texture/hero_albedo.dds"])
        )

    if install_binaries:
        (game / "bin64" / "winmm.dll").write_bytes(b"FAKE-WINMM-LOADER")
        (game / "bin64" / "CdummRuntime.asi").write_bytes(b"FAKE-CDUMM-RUNTIME-ASI")

    cdmods = tmp_path / "CDMods"
    vanilla = cdmods / "vanilla"
    deltas = cdmods / "deltas"
    vanilla.mkdir(parents=True)
    deltas.mkdir(parents=True)
    db_path = cdmods / "cdumm.db"

    db = Database(db_path)
    db.initialize()
    cfg = Config(db)
    cfg.set("cdmods_path", str(cdmods))
    cfg.set(ra.SETTING_KEY, "true")

    # Seed snapshots for the archive files (matches real CDUMM setup).
    snap = SnapshotManager(db)
    snap_files = [
        "0008/0.paz", "0008/0.pamt",
        "0009/0.paz", "0009/0.pamt",
        "0012/0.paz", "0012/0.pamt",
        "0000/0.pamt", "meta/0.papgt",
    ]
    if include_pathc:
        snap_files.append("meta/0.pathc")
    for rel in snap_files:
        fp = game / rel
        h, sz = hash_file(fp)
        db.connection.execute(
            "INSERT INTO snapshots (file_path, file_hash, file_size, created_at) "
            "VALUES (?, ?, ?, datetime('now'))",
            (rel, h, sz),
        )
    db.connection.commit()
    db.close()

    return {
        "game": game,
        "cdmods": cdmods,
        "vanilla": vanilla,
        "deltas": deltas,
        "db_path": db_path,
        "xml_plain": xml_plain,
        "t206_hdr": t206_hdr,
        "t206_body": t206_body,
        "dds_plain": dds_plain,
        "snap": snap,
    }


def _add_json_mod(
    db_path: Path,
    json_dir: Path,
    name: str,
    payload: dict,
    *,
    enabled: int = 1,
    priority: int = 1,
) -> int:
    jp = json_dir / f"{name}.json"
    jp.write_text(json.dumps(payload), encoding="utf-8")
    db = Database(db_path)
    db.initialize()
    cur = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, json_source) "
        "VALUES (?, 'paz', ?, ?, ?)",
        (name, enabled, priority, str(jp)),
    )
    mod_id = cur.lastrowid
    db.connection.commit()
    db.close()
    return int(mod_id)


def _add_entr_mod(
    db_path: Path,
    deltas_dir: Path,
    name: str,
    *,
    file_path: str,
    pamt_dir: str,
    entry_path: str,
    content: bytes,
    enabled: int = 1,
    priority: int = 1,
    force_inplace: int = 0,
) -> int:
    dp = deltas_dir / f"{name}.entr"
    save_entry_delta(
        content,
        {"pamt_dir": pamt_dir, "entry_path": entry_path, "mod_name": name},
        dp,
    )
    db = Database(db_path)
    db.initialize()
    cur = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, force_inplace) "
        "VALUES (?, 'paz', ?, ?, ?)",
        (name, enabled, priority, force_inplace),
    )
    mod_id = int(cur.lastrowid)
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new, entry_path) "
        "VALUES (?, ?, ?, 0, ?)",
        (mod_id, file_path, str(dp), entry_path),
    )
    db.connection.commit()
    db.close()
    return mod_id


def _run_apply(env: dict) -> tuple[bool, list[str], list[str]]:
    w = ApplyWorker(env["game"], env["vanilla"], env["db_path"])
    finished: list[bool] = []
    errors: list[str] = []
    warnings: list[str] = []
    w.finished.connect(lambda: finished.append(True))
    w.error_occurred.connect(errors.append)
    w.warning.connect(warnings.append)
    w.run()
    return bool(finished), errors, warnings


def _run_revert(env: dict) -> tuple[bool, list[str], list[str]]:
    w = RevertWorker(env["game"], env["vanilla"], env["db_path"])
    finished: list[bool] = []
    errors: list[str] = []
    warnings: list[str] = []
    w.finished.connect(lambda: finished.append(True))
    w.error_occurred.connect(errors.append)
    w.warning.connect(warnings.append)
    w.run()
    return bool(finished), errors, warnings


# ── 1. Settings & mutual exclusion ───────────────────────────────────


def test_setting_default_off_refuses_signed_apply(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("DELETE FROM config WHERE key = ?", (ra.SETTING_KEY,))
    db.connection.commit()
    db.close()

    assert ra.setting_enabled_in_db(env["db_path"]) is False
    ok, errors, _ = _run_apply(env)
    assert not ok
    assert errors == [SIGNED_INDEX_MESSAGE]
    assert "runtime plugin (experimental)" in SIGNED_INDEX_MESSAGE


def test_signed_refusal_leads_with_the_setting_by_its_real_label():
    """A Mac tester read the 2.04+ refusal as "the same old message": it
    opened with the game-version explanation and named the setting midway.
    It now opens with the setting, quoted exactly as Settings shows it."""
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr

    load_translations("en")
    runtime_label = tr("settings.runtime_plugin_signed_installs")
    inplace_label = tr("settings.inplace_signed_installs")
    first = SIGNED_INDEX_MESSAGE.split("\n\n")[0]
    assert first.startswith("To install mods on this game version, turn on")
    assert f'Settings > Game > "{runtime_label}"' in first
    assert "off by default" in first
    assert f'"{inplace_label}"' in SIGNED_INDEX_MESSAGE
    assert "untested" in SIGNED_INDEX_MESSAGE
    # The macOS no-plugin variant names the same (hidden) setting.
    assert f'"{runtime_label}"' in ra.SIGNED_INDEX_MACOS_NO_PLUGIN_MESSAGE


@pytest.mark.parametrize("bundled", [False, True])
def test_signed_refusal_on_macos_matches_what_settings_shows(
        tmp_path, monkeypatch, bundled):
    """On macOS without the dylib, Settings hides the runtime setting, so
    the refusal must not tell the user to turn it on; it says the build
    lacks the plugin. With the dylib it points to the setting as usual.
    Apply and Revert say the same."""
    import cdumm.platform as plat

    env = _make_signed_game(tmp_path, install_binaries=True)
    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("DELETE FROM config WHERE key = ?", (ra.SETTING_KEY,))
    db.connection.commit()
    db.close()
    monkeypatch.setattr(plat, "IS_MACOS", True)
    dylib = tmp_path / "libCdummRuntime.dylib"
    dylib.write_bytes(b"d")
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: dylib if (bundled and macos) else None)

    want = SIGNED_INDEX_MESSAGE if bundled else ra.SIGNED_INDEX_MACOS_NO_PLUGIN_MESSAGE
    assert ra.runtime_route_offered() is bundled
    assert ra.signed_index_message() == want
    ok, errors, _ = _run_apply(env)
    assert not ok and errors == [want]
    ok, errors, _ = _run_revert(env)
    assert not ok and errors == [want]
    if not bundled:
        assert "isn't shown" in want
        assert "CDUMM_MACOS_RUNTIME=1" in want
        assert not want.startswith("To install mods")


def test_signed_refusal_on_windows_never_mentions_the_mac_plugin(monkeypatch):
    import cdumm.platform as plat

    monkeypatch.setattr(plat, "IS_MACOS", False)
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: None)
    assert ra.runtime_route_offered() is True
    assert ra.signed_index_message() == SIGNED_INDEX_MESSAGE
    assert "dylib" not in SIGNED_INDEX_MESSAGE


def test_setting_off_with_existing_manifest_gives_setting_off_message(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    ra.manifest_path(env["game"]).parent.mkdir(parents=True, exist_ok=True)
    ra.manifest_path(env["game"]).write_text("cdumm-runtime-manifest\tv=1\n", encoding="utf-8")

    db = Database(env["db_path"])
    db.initialize()
    Config(db).set(ra.SETTING_KEY, "false")
    db.close()

    ok, errors, _ = _run_apply(env)
    assert not ok
    assert errors == [ra.SETTING_OFF_MESSAGE]


def test_refuses_when_both_runtime_and_inplace_settings_enabled(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    db = Database(env["db_path"])
    db.initialize()
    cfg = Config(db)
    cfg.set(ra.SETTING_KEY, "true")
    cfg.set(ra.INPLACE_SETTING_KEY, "true")
    db.close()

    ok, errors, _ = _run_apply(env)
    assert not ok
    assert errors == [ra.CONFLICT_MESSAGE]
    assert not ra.manifest_path(env["game"]).exists()


def test_refuses_when_inplace_journal_exists(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    journal = env["cdmods"] / ra.INPLACE_JOURNAL_REL
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text('{"state": "applied"}', encoding="utf-8")

    ok, errors, _ = _run_apply(env)
    assert not ok
    assert errors == [ra.INPLACE_JOURNAL_CONFLICT_MESSAGE]
    assert not ra.manifest_path(env["game"]).exists()


# ── 2. PE build ID & manifest header ─────────────────────────────────


def test_read_game_build_id_and_manifest_header(tmp_path):
    env = _make_signed_game(tmp_path)
    bid = ra.read_game_build_id(env["game"])
    assert bid.exe_size == 4096
    assert bid.pe_timestamp == 0x69E9987A
    assert bid.size_of_image == 0x09AD0000
    assert bid.paver_hex == b"2.6.0.1".hex()

    hdr = ra.format_manifest_header(bid)
    assert hdr == (
        "cdumm-runtime-manifest\tv=1\texe_size=4096\t"
        "pe_timestamp=0x69E9987A\tsize_of_image=0x9AD0000\t"
        f"paver={b'2.6.0.1'.hex()}"
    )

    hdr_tex = ra.format_manifest_header(
        bid, pathc_rel="0.pathc", pathc_sha256="ab" * 32, pathc_vanilla_sha256="cd" * 32,
    )
    assert hdr_tex.endswith(f"\tpathc=0.pathc\tpathc_sha256={'ab' * 32}\tpathc_vanilla_sha256={'cd' * 32}")


def test_read_game_build_id_refuses_invalid_pe_and_missing_files(tmp_path):
    g = tmp_path / "bad_game"
    (g / "bin64").mkdir(parents=True)
    (g / "meta").mkdir(parents=True)
    with pytest.raises(ra.RuntimeApplyRefused, match="executable not found"):
        ra.read_game_build_id(g)

    (g / "bin64" / "CrimsonDesert.exe").write_bytes(b"not a pe")
    with pytest.raises(ra.RuntimeApplyRefused, match="version file not found"):
        ra.read_game_build_id(g)

    (g / "meta" / "0.paver").write_bytes(b"2.6.0.1")
    with pytest.raises(ra.RuntimeApplyRefused, match="missing MZ"):
        ra.read_game_build_id(g)

    # PE32 (32-bit magic 0x10B) must be refused
    pe32 = bytearray(_make_pe64())
    struct.pack_into("<H", pe32, 0x80 + 24, 0x10B)
    (g / "bin64" / "CrimsonDesert.exe").write_bytes(bytes(pe32))
    with pytest.raises(ra.RuntimeApplyRefused, match="PE32\\+"):
        ra.read_game_build_id(g)


# ── 3. Full Apply happy path (including size changes) & zero archive writes ──


def test_apply_non_table_json_with_size_change_and_zero_game_writes(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    before = _snapshot_tree(env["game"])

    # Replace "<speed>100</speed>" (18 B) with "<speed>999999</speed>" (21 B) -> size grows!
    orig = b"<speed>100</speed>"
    patched = b"<speed>999999</speed>"
    off = env["xml_plain"].index(orig)
    _add_json_mod(
        env["db_path"],
        env["deltas"],
        "faster_ui",
        {
            "patches": [{
                "game_file": "ui/config.xml",
                "changes": [{
                    "offset": off,
                    "original": orig.hex(),
                    "patched": patched.hex(),
                }],
            }],
        },
    )

    ok, errors, _ = _run_apply(env)
    assert ok, f"unexpected errors: {errors}"
    assert errors == []

    # Served file lives under bin64/cdumm/files/<full hierarchical VFS path>
    served = ra.files_dir(env["game"]) / "ui" / "hud" / "config.xml"
    assert served.is_file()
    expected_body = env["xml_plain"].replace(orig, patched)
    assert served.read_bytes() == expected_body
    assert len(expected_body) != len(env["xml_plain"])  # size changed!

    # Manifest has valid build header and exact entry row
    m_lines = ra.manifest_path(env["game"]).read_text(encoding="utf-8").splitlines()
    assert m_lines[0].startswith("cdumm-runtime-manifest\tv=1\texe_size=4096\t")
    assert "pathc=" not in m_lines[0]
    expected_sha = hashlib.sha256(expected_body).hexdigest()
    assert m_lines[1] == f"ui/hud/config.xml\tui/hud/config.xml\t{len(expected_body)}\t{expected_sha}"

    # Every single game file (PAZ, PAMT, PAPGT, PAVER, PATHC, EXE) is untouched
    assert _snapshot_tree(env["game"]) == before

    # Post-apply verification and snapshot drift see zero issues
    db = Database(env["db_path"])
    db.initialize()
    assert _compute_post_apply_issues(env["game"], db.connection) == []
    drift, mismatches = detect_snapshot_drift(db, env["game"])
    assert not drift and mismatches == []
    db.close()

    # Second Apply hits fast-path and stays clean
    ok2, errors2, _ = _run_apply(env)
    assert ok2 and errors2 == []
    assert _snapshot_tree(env["game"]) == before


def test_apply_installs_bundled_loader_and_plugin(tmp_path, monkeypatch):
    env = _make_signed_game(tmp_path, install_binaries=False)
    fake_loader = tmp_path / "src_winmm.dll"
    fake_plugin = tmp_path / "src_CdummRuntime.asi"
    fake_loader.write_bytes(b"BUNDLED-WINMM")
    fake_plugin.write_bytes(b"BUNDLED-ASI")
    monkeypatch.setattr(ra, "_find_bundled_loader", lambda: fake_loader)
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin", lambda: fake_plugin)

    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "ui_override",
        file_path="0008/0.paz",
        pamt_dir="0008",
        entry_path="ui/config.xml",
        content=b"<config><speed>42</speed></config>",
    )

    ok, errors, _ = _run_apply(env)
    assert ok, f"unexpected errors: {errors}"
    assert (env["game"] / "bin64" / "winmm.dll").read_bytes() == b"BUNDLED-WINMM"
    assert (env["game"] / "bin64" / "CdummRuntime.asi").read_bytes() == b"BUNDLED-ASI"


# ── 4. Atomic ordering proof ─────────────────────────────────────────


def test_apply_renames_manifest_last_and_revert_deletes_manifest_first(tmp_path, monkeypatch):
    env = _make_signed_game(tmp_path, install_binaries=True)
    dds_new = _make_uncompressed_dds(width=64, height=64, dx10=True, m_vals=(0, 0, 0, 0))
    entries = [
        ra.PlannedRuntimeEntry(
            game_path="ui/hud/config.xml",
            pamt_dir="0008",
            entry_path="ui/config.xml",
            body=b"<config/>",
        ),
        ra.PlannedRuntimeEntry(
            game_path="character/texture/hero_albedo.dds",
            pamt_dir="0012",
            entry_path="character/hero_albedo.dds",
            body=dds_new,
        ),
    ]

    replaced: list[str] = []
    real_replace = os.replace

    def spy_replace(src, dst):
        replaced.append(Path(dst).name)
        return real_replace(src, dst)

    monkeypatch.setattr(os, "replace", spy_replace)
    ra.apply_runtime_entries(env["game"], entries)
    monkeypatch.setattr(os, "replace", real_replace)

    assert replaced[-1] == ra.MANIFEST_NAME
    assert "config.xml" in replaced[:-1]
    assert "hero_albedo.dds" in replaced[:-1]
    assert ra.STAGED_PATHC_NAME in replaced[:-1]

    # Now spy on Revert order: manifest.tsv must be deleted FIRST, before 0.pathc and files/
    events: list[str] = []
    real_unlink = Path.unlink
    real_rmtree = shutil.rmtree

    def spy_unlink(self, *args, **kwargs):
        events.append(f"unlink:{self.name}")
        return real_unlink(self, *args, **kwargs)

    def spy_rmtree(path, *args, **kwargs):
        events.append(f"rmtree:{Path(path).name}")
        return real_rmtree(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", spy_unlink)
    monkeypatch.setattr(shutil, "rmtree", spy_rmtree)
    ra.revert_runtime_install(env["game"])

    assert events[0] == f"unlink:{ra.MANIFEST_NAME}"
    assert events.index(f"unlink:{ra.MANIFEST_NAME}") < events.index(f"unlink:{ra.STAGED_PATHC_NAME}")
    assert events.index(f"unlink:{ra.STAGED_PATHC_NAME}") < events.index(f"rmtree:{ra.FILES_SUBDIR}")
    # Plugin and ASI loader remain installed and inert
    assert (env["game"] / "bin64" / "CdummRuntime.asi").is_file()
    assert (env["game"] / "bin64" / "winmm.dll").is_file()


# ── 5. Guard refusal tests (every single guard) ──────────────────────


@pytest.mark.parametrize(
    "bad_change,why",
    [
        ({"offset": 0, "patched": "4142"}, ra.WHY_UNCHECKED),
        ({"offset": 0, "original": "", "patched": "4142"}, ra.WHY_UNCHECKED),
        ({"offset": 0, "original": "zz", "patched": "4142"}, ra.WHY_BAD_BYTES),
        ({"offset": 0, "original": "3c", "patched": "nothex"}, ra.WHY_BAD_BYTES),
        ({"offset": 0, "type": "insert", "patched": "4142"}, ra.WHY_UNCHECKED),
    ],
)
def test_leaves_out_bad_json_byte_patches(tmp_path, bad_change, why):
    env = _make_signed_game(tmp_path, install_binaries=True)
    before = _snapshot_tree(env["game"])
    _add_json_mod(
        env["db_path"],
        env["deltas"],
        "bad_patch",
        {"patches": [{"game_file": "ui/config.xml", "changes": [bad_change]}]},
    )

    # never written, and named; it doesn't stop the other mods
    ok, errors, warnings = _run_apply(env)
    assert ok, errors
    assert ra.left_out("bad_patch", "ui/config.xml", why) in warnings
    assert not ra.files_dir(env["game"]).is_dir() or not any(
        p.is_file() for p in ra.files_dir(env["game"]).rglob("*"))
    after = _snapshot_tree(env["game"])
    assert {k: after.get(k) for k in before} == before


def test_leaves_out_206_table_byte_patch_and_strips_spoofed_f3_tags(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    before = _snapshot_tree(env["game"])
    # Mod tries to patch a 2.06 table AND spoof _f3_206 / _f3_rebuild
    _add_json_mod(
        env["db_path"],
        env["deltas"],
        "spoofed_206",
        {
            "patches": [{
                "game_file": "gamedata/testtableinfo.staticinfobody",
                "changes": [{
                    "offset": 8,
                    "original": "11223344",
                    "patched": "deadbeef",
                    "_f3_206": True,
                    "_f3_rebuild": True,
                }],
            }],
        },
    )

    # never written, and named; it doesn't stop the other mods
    ok, errors, warnings = _run_apply(env)
    assert ok and not errors, errors
    text = "\n".join(warnings)
    assert "spoofed_206" in text and "testtableinfo" in text
    assert not ra.files_dir(env["game"]).is_dir() or not any(
        p.is_file() for p in ra.files_dir(env["game"]).rglob("*"))
    after = _snapshot_tree(env["game"])
    assert {k: after.get(k) for k in before} == before


def test_table_write_refusals_allows_only_exact_f3_206_spans_and_forbids_headers(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    body = bytearray(env["t206_body"])
    body[8:12] = b"\xde\xad\xbe\xef"
    ent = ra.PlannedRuntimeEntry(
        game_path="gamedata/binary__/client/bin/testtableinfo.staticinfobody",
        pamt_dir="0009",
        entry_path="gamedata/testtableinfo.staticinfobody",
        body=bytes(body),
        mods=["my_f3_mod"],
    )

    # Without spans_206 -> refused
    bad = ra.table_write_refusals(env["game"], [ent], {})
    assert len(bad) == 1 and "changes bytes of table 'testtableinfo'" in bad[0]

    # With exact span from format3_206 -> accepted!
    spans = {"testtableinfo": [(8, b"\x11\x22\x33\x44", b"\xde\xad\xbe\xef")]}
    assert ra.table_write_refusals(env["game"], [ent], spans) == []

    # One extra unverified byte -> refused!
    body[12] ^= 0xFF
    ent_extra = ra.PlannedRuntimeEntry(
        game_path=ent.game_path, pamt_dir="0009",
        entry_path=ent.entry_path, body=bytes(body), mods=["my_f3_mod"],
    )
    bad_extra = ra.table_write_refusals(env["game"], [ent_extra], spans)
    assert len(bad_extra) == 1 and "offset 12" in bad_extra[0]

    # Any change to a 2.06 table header -> ALWAYS refused!
    hdr_mod = bytearray(env["t206_hdr"])
    hdr_mod[-1] ^= 0x01
    ent_hdr = ra.PlannedRuntimeEntry(
        game_path="gamedata/binary__/client/bin/testtableinfo.staticinfoheader",
        pamt_dir="0009",
        entry_path="gamedata/testtableinfo.staticinfoheader",
        body=bytes(hdr_mod),
        mods=["hdr_mod"],
    )
    bad_hdr = ra.table_write_refusals(env["game"], [ent_hdr], spans)
    assert len(bad_hdr) == 1 and "header" in bad_hdr[0]


def test_leaves_out_loose_entr_replacement_of_206_table(tmp_path):
    """A table shipped whole that the Format 3 engine can't build is never
    served; the mod is named and doesn't block the Apply."""
    env = _make_signed_game(tmp_path, install_binaries=True)
    body = bytearray(env["t206_body"])
    body[8:12] = b"\xde\xad\xbe\xef"
    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "loose_206_table",
        file_path="0009/0.paz",
        pamt_dir="0009",
        entry_path="gamedata/testtableinfo.staticinfobody",
        content=bytes(body),
    )
    ok, errors, warnings = _run_apply(env)
    assert ok, errors
    assert any("Mod 'loose_206_table': its whole testtableinfo table was "
               "left out" in w for w in warnings)
    assert not list(ra.files_dir(env["game"]).rglob("testtableinfo*"))


def test_the_gate_refuses_a_206_table_nothing_took_out(tmp_path, monkeypatch):
    """The last check before serving stands on its own: a changed table the
    Format 3 engine didn't build refuses the Apply, however it got there."""
    from cdumm.engine.whole_tables import WholeTables
    monkeypatch.setattr(WholeTables, "takes", lambda self, path: False)
    env = _make_signed_game(tmp_path, install_binaries=True)
    body = bytearray(env["t206_body"])
    body[8:12] = b"\xde\xad\xbe\xef"
    _add_entr_mod(
        env["db_path"], env["deltas"], "loose_206_table",
        file_path="0009/0.paz", pamt_dir="0009",
        entry_path="gamedata/testtableinfo.staticinfobody",
        content=bytes(body))
    ok, errors, _ = _run_apply(env)
    assert not ok
    assert "changes bytes of table 'testtableinfo'" in errors[0]
    assert ra.TABLE_206_WHY in errors[0]
    assert not ra.manifest_path(env["game"]).exists()


def test_no_dlc_target_is_served(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    # 1. DLC in JSON patch
    _add_json_mod(
        env["db_path"],
        env["deltas"],
        "dlc_json",
        {
            "patches": [{
                "game_file": "dlc/dlc_01/ui/hud.xml",
                "changes": [{"offset": 0, "original": "3c", "patched": "3e"}],
            }],
        },
    )
    ok, errors, warnings = _run_apply(env)
    assert ok, errors
    assert warnings == [
        ra.left_out("dlc_json", "dlc/dlc_01/ui/hud.xml", ra.WHY_DLC)]
    assert not list(ra.files_dir(env["game"]).rglob("hud.xml"))

    # 2. DLC in planned entries and staged whole files
    with pytest.raises(ra.RuntimeApplyRefused, match="DLC"):
        ra.plan_runtime_entries(
            env["game"],
            [(b"abc", {"pamt_dir": "dlc/dlc_01/0000", "entry_path": "ui/a.xml"})],
        )
    with pytest.raises(ra.RuntimeApplyRefused, match="DLC"):
        ra.plan_runtime_entries(
            env["game"],
            [],
            staged_whole_files=["dlc/dlc_01/0000/0.paz"],
        )


def test_refuses_whole_archive_edits_pamt_updates_meta_empty_and_ambiguous(tmp_path):
    env = _make_signed_game(
        tmp_path,
        extra_entries=[
            ("ui/a/dup.xml", b"one"),
            ("ui/b/dup.xml", b"two"),
        ],
    )
    with pytest.raises(ra.RuntimeApplyRefused, match="whole archive"):
        ra.plan_runtime_entries(env["game"], [], staged_whole_files=["0008/0.paz"])

    with pytest.raises(ra.RuntimeApplyRefused, match="archive index"):
        ra.plan_runtime_entries(env["game"], [], pamt_updates=["0008"])

    with pytest.raises(ra.RuntimeApplyRefused, match="meta/"):
        ra.plan_runtime_entries(
            env["game"], [(b"x", {"pamt_dir": "", "entry_path": "meta/0.papgt"})]
        )

    with pytest.raises(ra.RuntimeApplyRefused, match="empty"):
        ra.plan_runtime_entries(
            env["game"], [(b"", {"pamt_dir": "0008", "entry_path": "ui/config.xml"})]
        )

    with pytest.raises(ra.RuntimeApplyRefused, match="2 different files"):
        ra.plan_runtime_entries(
            env["game"], [(b"x", {"pamt_dir": "0008", "entry_path": "ui/dup.xml"})]
        )


def test_refuses_missing_loader_when_auto_install_off(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=False)
    (env["game"] / "bin64" / "CdummRuntime.asi").write_bytes(b"ASI")
    db = Database(env["db_path"])
    db.initialize()
    Config(db).set("asi_auto_install_loader", "false")
    db.close()

    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "ui_override",
        file_path="0008/0.paz",
        pamt_dir="0008",
        entry_path="ui/config.xml",
        content=b"<config/>",
    )
    ok, errors, _ = _run_apply(env)
    assert not ok
    assert "No ASI loader" in errors[0]
    assert not ra.manifest_path(env["game"]).exists()


# ── 6. Textures (.dds) with and without vanilla meta/0.pathc ─────────


def test_refuses_dds_when_vanilla_pathc_missing(tmp_path):
    env = _make_signed_game(tmp_path, include_pathc=False, install_binaries=True)
    dds_new = _make_uncompressed_dds(width=64, height=64, dx10=True)
    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "tex_mod",
        file_path="0012/0.paz",
        pamt_dir="0012",
        entry_path="character/hero_albedo.dds",
        content=dds_new,
    )
    ok, errors, _ = _run_apply(env)
    assert not ok
    assert "0.pathc" in errors[0]
    assert not ra.manifest_path(env["game"]).exists()


@pytest.mark.parametrize("word", ["unknown0", "unknown1"])
def test_build_staged_pathc_refuses_nonzero_header_words(tmp_path, word):
    """CdummRuntime refuses a staged 0.pathc whose first two header u32s
    aren't 0 (every vanilla file has 0 there), so CDUMM doesn't stage one."""
    import dataclasses
    env = _make_signed_game(tmp_path, install_binaries=True)
    vp = env["game"] / "meta" / "0.pathc"
    pf = read_pathc(vp)
    ent = ra.PlannedRuntimeEntry(
        game_path="character/texture/hero_albedo.dds", pamt_dir="0012",
        entry_path="character/texture/hero_albedo.dds",
        body=_make_uncompressed_dds(width=64, height=64, dx10=True))
    assert ra.build_staged_pathc(env["game"], [ent])[0][:8] == bytes(8)
    pf.header = dataclasses.replace(pf.header, **{word: 1})
    vp.write_bytes(serialize_pathc(pf))
    with pytest.raises(ra.RuntimeApplyRefused, match="header words 0 and 1"):
        ra.build_staged_pathc(env["game"], [ent])


def test_leaves_out_an_invalid_dds_payload(tmp_path):
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "bad_tex",
        file_path="0012/0.paz",
        pamt_dir="0012",
        entry_path="character/hero_albedo.dds",
        content=b"NOT-A-DDS-FILE",
    )
    ok, errors, warnings = _run_apply(env)
    assert ok, errors
    (msg,) = warnings
    assert msg.startswith("'bad_tex' was installed without ")
    assert msg.endswith(f"hero_albedo.dds: {ra.WHY_NOT_DDS}.")
    assert not list(ra.files_dir(env["game"]).rglob("*.dds"))


def test_apply_dds_builds_staged_pathc_and_leaves_vanilla_pathc_untouched(tmp_path):
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    before = _snapshot_tree(env["game"])
    dds_new = _make_uncompressed_dds(
        width=128, height=128, dx10=True, dxgi_format=98, mip_count=4,
        m_vals=(0, 0, 0, 0),
    )
    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "hd_hero",
        file_path="0012/0.paz",
        pamt_dir="0012",
        entry_path="character/hero_albedo.dds",
        content=dds_new,
    )

    ok, errors, _ = _run_apply(env)
    assert ok, f"unexpected errors: {errors}"

    # Served DDS + staged 0.pathc exist
    served = ra.files_dir(env["game"]) / "character" / "texture" / "hero_albedo.dds"
    assert served.read_bytes() == dds_new
    staged_pathc = ra.staged_pathc_path(env["game"])
    assert staged_pathc.is_file()

    # Staged 0.pathc parses cleanly via fixed pathc_handler and has m=(0,0,0,0)
    pf = read_pathc(staged_pathc)
    assert len(pf.map_entries) == 1
    e = pf.map_entries[0]
    assert (e.m1, e.m2, e.m3, e.m4) == (0, 0, 0, 0)
    assert (e.selector & 0xFFFF) == 1  # appended new 128x128 BC7 template record

    # Manifest references 0.pathc with matching staged & vanilla sha256
    m_lines = ra.manifest_path(env["game"]).read_text(encoding="utf-8").splitlines()
    pathc_sha = hashlib.sha256(staged_pathc.read_bytes()).hexdigest()
    vanilla_pathc_sha = hashlib.sha256((env["game"] / "meta" / "0.pathc").read_bytes()).hexdigest()
    assert f"\tpathc=0.pathc\tpathc_sha256={pathc_sha}\tpathc_vanilla_sha256={vanilla_pathc_sha}" in m_lines[0]

    # Vanilla meta/0.pathc and all archives are byte-identical
    assert _snapshot_tree(env["game"]) == before

    # Post-apply verification passes cleanly
    db = Database(env["db_path"])
    db.initialize()
    assert _compute_post_apply_issues(env["game"], db.connection) == []
    db.close()


# ── 7. Revert, post_apply_issues, Fix Everything & SettingsPage ──────


def test_revert_cleans_manifest_pathc_files_and_keeps_asi_binaries(tmp_path):
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    before = _snapshot_tree(env["game"])
    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "hd_hero",
        file_path="0012/0.paz",
        pamt_dir="0012",
        entry_path="character/hero_albedo.dds",
        content=_make_uncompressed_dds(width=64, height=64, dx10=False),
    )

    ok, errors, _ = _run_apply(env)
    assert ok and errors == []
    assert ra.manifest_path(env["game"]).is_file()
    assert ra.staged_pathc_path(env["game"]).is_file()
    assert ra.files_dir(env["game"]).is_dir()

    # Even if user turns the setting OFF before reverting, Revert still works!
    db = Database(env["db_path"])
    db.initialize()
    Config(db).set(ra.SETTING_KEY, "false")
    db.close()

    ok_rev, err_rev, _ = _run_revert(env)
    assert ok_rev and err_rev == []
    assert not ra.manifest_path(env["game"]).exists()
    assert not ra.staged_pathc_path(env["game"]).exists()
    assert not ra.files_dir(env["game"]).exists()
    # CdummRuntime.asi & winmm.dll remain installed (inert without manifest)
    assert (env["game"] / "bin64" / "CdummRuntime.asi").is_file()
    assert (env["game"] / "bin64" / "winmm.dll").is_file()
    assert _snapshot_tree(env["game"]) == before


def test_disabling_all_mods_and_reapplying_clears_manifest(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    mid = _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "ui_override",
        file_path="0008/0.paz",
        pamt_dir="0008",
        entry_path="ui/config.xml",
        content=b"<config><speed>9</speed></config>",
    )
    ok, errors, _ = _run_apply(env)
    assert ok and errors == []
    assert ra.manifest_path(env["game"]).is_file()

    # Disable mod and Apply again -> removes stale manifest cleanly
    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("UPDATE mods SET enabled = 0 WHERE id = ?", (mid,))
    db.connection.commit()
    db.close()

    ok2, errors2, _ = _run_apply(env)
    assert ok2 and errors2 == []
    assert not ra.manifest_path(env["game"]).exists()
    assert not ra.files_dir(env["game"]).exists()


def test_post_apply_issues_detects_tampering_and_build_change(tmp_path):
    env = _make_signed_game(tmp_path, install_binaries=True)
    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "ui_override",
        file_path="0008/0.paz",
        pamt_dir="0008",
        entry_path="ui/config.xml",
        content=b"<config><speed>7</speed></config>",
    )
    ok, errors, _ = _run_apply(env)
    assert ok and errors == []

    db = Database(env["db_path"])
    db.initialize()
    assert _compute_post_apply_issues(env["game"], db.connection) == []

    # Tamper served file -> detected
    served = ra.files_dir(env["game"]) / "ui" / "hud" / "config.xml"
    served.write_bytes(b"<config><speed>8</speed></config>")
    issues = _compute_post_apply_issues(env["game"], db.connection)
    assert any("SHA-256 mismatch" in msg for _, msg in issues)

    # Restore file, bump 0.paver (game update) -> build mismatch detected
    served.write_bytes(b"<config><speed>7</speed></config>")
    (env["game"] / "meta" / "0.paver").write_bytes(b"2.7.0.0")
    issues2 = _compute_post_apply_issues(env["game"], db.connection)
    assert any("different game build" in msg for _, msg in issues2)
    db.close()


@pytest.mark.parametrize("steam_verified", ["0", "1"])
def test_fix_everything_cleans_runtime_manifest_and_keeps_asi(tmp_path, monkeypatch, steam_verified):
    emitted: list[dict] = []
    monkeypatch.setattr(wp, "_emit", emitted.append)
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    before = _snapshot_tree(env["game"])
    _add_entr_mod(
        env["db_path"],
        env["deltas"],
        "hd_hero",
        file_path="0012/0.paz",
        pamt_dir="0012",
        entry_path="character/hero_albedo.dds",
        content=_make_uncompressed_dds(width=64, height=64, dx10=True),
    )
    ok, errors, _ = _run_apply(env)
    assert ok and errors == []
    assert ra.manifest_path(env["game"]).is_file()

    wp._run_fix(
        str(env["game"]),
        str(env["vanilla"]),
        str(env["db_path"]),
        steam_verified=steam_verified,
    )
    assert not ra.manifest_path(env["game"]).exists()
    assert not ra.staged_pathc_path(env["game"]).exists()
    assert not ra.files_dir(env["game"]).exists()
    assert (env["game"] / "bin64" / "CdummRuntime.asi").is_file()
    assert (env["game"] / "bin64" / "winmm.dll").is_file()
    assert _snapshot_tree(env["game"]) == before


def test_settings_page_toggle_default_off_and_mutually_exclusive(tmp_path):
    pytest.importorskip("pytestqt")
    from PySide6.QtWidgets import QApplication

    from cdumm.gui.pages.settings_page import SettingsPage
    from cdumm.i18n import load as load_translations

    load_translations("en")
    _app = QApplication.instance() or QApplication([])
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    cfg = Config(db)

    page = SettingsPage()
    page.set_managers(db=db, game_dir=tmp_path)
    assert page._runtime_plugin_switch.isChecked() is False
    assert cfg.get(ra.SETTING_KEY) is None
    assert ra.setting_enabled_in_db(db.db_path) is False

    # Enable -> persists
    page._runtime_plugin_switch.setChecked(True)
    assert cfg.get(ra.SETTING_KEY) == "true"
    assert ra.setting_enabled_in_db(db.db_path) is True

    # Disable -> persists
    page._runtime_plugin_switch.setChecked(False)
    assert cfg.get(ra.SETTING_KEY) == "false"

    # Mutually exclusive with inplace_signed_installs (both directions)
    cfg.set(ra.INPLACE_SETTING_KEY, "true")
    page._runtime_plugin_switch.setChecked(True)
    assert page._runtime_plugin_switch.isChecked() is False
    assert cfg.get(ra.SETTING_KEY) == "false"

    cfg.set(ra.INPLACE_SETTING_KEY, "false")
    page._runtime_plugin_switch.setChecked(True)
    assert page._runtime_plugin_switch.isChecked() is True
    page._inplace_switch.setChecked(True)
    assert page._inplace_switch.isChecked() is False
    assert cfg.get(ra.INPLACE_SETTING_KEY) == "false"
    db.close()


def _make_fake_arm64_macho(uuid_bytes: bytes) -> bytes:
    """Minimal valid 64-bit plain ARM64 Mach-O header with one LC_UUID command."""
    assert len(uuid_bytes) == 16
    lc_uuid = struct.pack("<2I", 0x1B, 24) + uuid_bytes
    hdr = struct.pack(
        "<8I",
        0xFEED_FACF,   # MH_MAGIC_64
        0x0100_000C,   # CPU_TYPE_ARM64
        0,             # CPU_SUBTYPE_ARM64_ALL (plain ARM64, no PAC)
        2,             # MH_EXECUTE
        1,             # ncmds
        len(lc_uuid),  # sizeofcmds
        0,             # flags
        0,             # reserved
    )
    return hdr + lc_uuid + b"\x00" * 128


def test_macos_native_runtime_apply_verify_and_revert(tmp_path):
    """Native macOS Steam layout stages into packages/cdumm/ with macho_uuid,
    never modifies CrimsonDesert_Steam.app or meta/, verifies cleanly, and
    reverts cleanly."""
    root = tmp_path / "Crimson Desert"
    app_bin = (
        root / "CrimsonDesert_Steam.app" / "Contents" / "MacOS"
        / "CrimsonDesert_Steam"
    )
    app_bin.parent.mkdir(parents=True)
    uuid_bytes = bytes.fromhex("3c7e95b5f3763810a9037641da5502c0")
    macho_bytes = _make_fake_arm64_macho(uuid_bytes)
    app_bin.write_bytes(macho_bytes)

    packages = root / "packages"
    (packages / "meta").mkdir(parents=True)
    paver = bytes.fromhex("0200060001000100000006000000646c635f30310c000000753fe979")
    (packages / "meta" / "0.paver").write_bytes(paver)

    # Minimal valid vanilla 0.pathc for texture staging test.
    dds_new = _make_uncompressed_dds(width=64, height=64, dx10=True)
    vanilla_pathc = _make_minimal_pathc(["character/hero.dds"])
    (packages / "meta" / "0.pathc").write_bytes(vanilla_pathc)

    assert ra.is_macos_game_dir(packages) is True
    assert ra.find_macos_game_binary(packages) == app_bin
    assert ra.runtime_dir(packages) == packages / "cdumm"

    build = ra.read_game_build_id(packages)
    assert build.exe_size == len(macho_bytes)
    assert build.macho_uuid_hex == uuid_bytes.hex()
    assert build.pe_timestamp == 0
    assert build.size_of_image == 0
    assert build.paver_hex == paver.hex()

    fake_dylib = tmp_path / "libCdummRuntime.dylib"
    fake_dylib.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 60)

    entries = [
        ra.PlannedRuntimeEntry(
            game_path="ui/config.xml",
            pamt_dir="0008",
            entry_path="ui/config.xml",
            body=b"<mac-mod/>",
            mods=["mac_ui"],
        ),
        ra.PlannedRuntimeEntry(
            game_path="character/hero.dds",
            pamt_dir="0012",
            entry_path="character/hero.dds",
            body=dds_new,
            mods=["mac_tex"],
        ),
    ]
    res = ra.apply_runtime_entries(packages, entries, plugin_src=fake_dylib)
    assert res["written"] == 2
    assert res["dds"] == 1
    assert res["pathc"] is True
    assert res["binaries"] == {
        "loader": "dyld", "plugin": "installed",
        "plugin_sha256": hashlib.sha256(fake_dylib.read_bytes()).hexdigest(),
    }
    # Mac Steam runs the line's first word as a program, so the line runs
    # launch.sh (which Apply wrote) rather than setting DYLD_INSERT_LIBRARIES.
    launcher = packages / "cdumm" / "launch.sh"
    assert res["macos_launch_options"] == (
        f'"{launcher.resolve().as_posix()}" %command%')
    assert "DYLD_INSERT_LIBRARIES" not in res["macos_launch_options"]
    assert res["macos_launcher"] == "installed"
    assert launcher.read_bytes() == ra.macos_launcher_script().encode()

    # Manifest uses macho_uuid (never pe_timestamp/size_of_image) and stages under packages/cdumm/.
    mpath = packages / "cdumm" / "manifest.tsv"
    assert mpath.is_file()
    header = mpath.read_text(encoding="utf-8").splitlines()[0]
    assert f"macho_uuid={uuid_bytes.hex()}" in header
    assert "pe_timestamp=" not in header
    assert "size_of_image=" not in header
    assert "pathc=0.pathc" in header
    assert "pathc_sha256=" in header
    assert "pathc_vanilla_sha256=" in header
    assert (packages / "cdumm" / "libCdummRuntime.dylib").is_file()
    assert (packages / "cdumm" / "0.pathc").is_file()
    assert not (packages / "bin64").exists()
    assert (packages / "meta" / "0.pathc").read_bytes() == vanilla_pathc
    assert app_bin.read_bytes() == macho_bytes

    assert ra.post_apply_issues(packages) == []

    # Missing dylib is flagged cleanly.
    (packages / "cdumm" / "libCdummRuntime.dylib").unlink()
    issues = ra.post_apply_issues(packages)
    assert len(issues) == 1 and "libCdummRuntime.dylib" in issues[0][1]
    (packages / "cdumm" / "libCdummRuntime.dylib").write_bytes(fake_dylib.read_bytes())
    assert ra.post_apply_issues(packages) == []

    # Revert removes manifest, 0.pathc, and files/ while leaving dylib intact and inert.
    rev = ra.revert_runtime_install(packages)
    assert rev["nothing"] is False
    assert rev["removed_files"] == 2
    assert not mpath.exists()
    assert not (packages / "cdumm" / "0.pathc").exists()
    assert not (packages / "cdumm" / "files").exists()
    assert (packages / "cdumm" / "libCdummRuntime.dylib").is_file()
    # Steam's Launch Options may run launch.sh: Revert never deletes it.
    assert launcher.read_bytes() == ra.macos_launcher_script().encode()
    assert ra.post_apply_issues(packages) == []


def test_macos_real_2061_copy_build_id_if_present():
    mac_pkgs = Path(r"D:\Projects\cd-game-copies\2.06.1-macos\packages")
    if not (mac_pkgs / "meta" / "0.paver").is_file():
        pytest.skip("local macOS 2.06.1 copy not present")
    assert ra.is_macos_game_dir(mac_pkgs) is True
    b = ra.read_game_build_id(mac_pkgs)
    assert b.exe_size == 164_892_656
    assert b.macho_uuid_hex == "3c7e95b5f3763810a9037641da5502c0"
    assert b.paver_hex == "0200060001000100000006000000646c635f30310c000000753fe979"


def test_security_shell_quoting_and_manifest_path_escape_checks(tmp_path):
    """Shell-injection characters in macOS paths are refused for the Steam
    Launch Options line (Mac Steam's handling of $ and backquotes inside
    its double quotes is unproven), and manifest.tsv path traversal
    entries are caught by post_apply_issues."""
    tricky_root = tmp_path / "My $HOME `id` Game"
    app_bin = (
        tricky_root / "CrimsonDesert_Steam.app" / "Contents" / "MacOS"
        / "CrimsonDesert_Steam"
    )
    app_bin.parent.mkdir(parents=True)
    uuid_bytes = bytes.fromhex("3c7e95b5f3763810a9037641da5502c0")
    app_bin.write_bytes(_make_fake_arm64_macho(uuid_bytes))
    packages = tricky_root / "packages"
    (packages / "meta").mkdir(parents=True)
    (packages / "meta" / "0.paver").write_bytes(b"\x02\x00\x06\x00")
    (packages / "cdumm" / "files").mkdir(parents=True)
    (packages / "cdumm" / "libCdummRuntime.dylib").write_bytes(b"\xcf\xfa\xed\xfe")

    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.macos_steam_launch_options(packages)
    assert "$HOME `id`" in str(ei.value)

    # Tampered manifest.tsv with path traversal must be flagged by post_apply_issues.
    b = ra.read_game_build_id(packages)
    hdr = ra.format_manifest_header(
        b,
        pathc_rel="../meta/0.paver",
        pathc_sha256="0" * 64,
        pathc_vanilla_sha256="0" * 64,
    )
    (packages / "cdumm" / "manifest.tsv").write_text(
        hdr + "\nui/a.xml\t../../meta/0.paver\t4\t-\n",
        encoding="utf-8",
    )
    issues = ra.post_apply_issues(packages)
    msgs = "\n".join(m for _, m in issues)
    assert "escapes runtime dir" in msgs
    assert "escapes files dir" in msgs


def test_extract_dds_reserved_m_strips_encoder_tags_and_preserves_pa_sizes():
    """GIMP-DDS / NVTT ASCII tags in dwReserved1[0..3] must zero to (0,0,0,0),
    while genuine PA-compressed DDS sizes are preserved."""
    base = bytearray(2048)
    base[:4] = b"DDS "

    # GIMP-DDS ASCII tag at 0x20..0x30
    gimp = bytearray(base)
    gimp[0x20:0x28] = b"GIMP-DDS"
    assert ra._extract_dds_reserved_m(bytes(gimp)) == (0, 0, 0, 0)

    # NVTT ASCII tag at 0x20..0x24
    nvtt = bytearray(base)
    nvtt[0x20:0x24] = b"NVTT"
    assert ra._extract_dds_reserved_m(bytes(nvtt)) == (0, 0, 0, 0)

    # Implausible m1 > file size
    huge = bytearray(base)
    struct.pack_into("<4I", huge, 0x20, 50_000_000, 0, 0, 0)
    assert ra._extract_dds_reserved_m(bytes(huge)) == (0, 0, 0, 0)

    # Genuine PA-compressed sizes (stored=512, orig=1024 on 2048-byte file)
    pa = bytearray(base)
    struct.pack_into("<4I", pa, 0x20, 512, 1024, 0, 0)
    assert ra._extract_dds_reserved_m(bytes(pa)) == (512, 1024, 0, 0)


def test_post_apply_issues_backslash_rel_path_and_macho_bounds(tmp_path):
    """Backslash rel_path entries verify cleanly across platforms, and
    _read_macho_uuid rejects oversized or truncated load commands cleanly."""
    root = tmp_path / "mac"
    app_bin = root / "CrimsonDesert_Steam.app" / "Contents" / "MacOS" / "CrimsonDesert_Steam"
    app_bin.parent.mkdir(parents=True)
    uuid_bytes = bytes.fromhex("3c7e95b5f3763810a9037641da5502c0")
    app_bin.write_bytes(_make_fake_arm64_macho(uuid_bytes))
    packages = root / "packages"
    (packages / "meta").mkdir(parents=True)
    (packages / "meta" / "0.paver").write_bytes(b"\x02\x00\x06\x00")
    (packages / "cdumm" / "files" / "ui").mkdir(parents=True)
    (packages / "cdumm" / "libCdummRuntime.dylib").write_bytes(b"\xcf\xfa\xed\xfe")
    # A macOS runtime Apply writes launch.sh too; post_apply flags it missing.
    ra.install_macos_launcher(packages)
    served = packages / "cdumm" / "files" / "ui" / "a.xml"
    served.write_bytes(b"data")

    b = ra.read_game_build_id(packages)
    hdr = ra.format_manifest_header(b)
    (packages / "cdumm" / "manifest.tsv").write_text(
        hdr + "\nui/a.xml\tui\\a.xml\t4\t-\n",
        encoding="utf-8",
    )
    assert ra.post_apply_issues(packages) == []

    # Oversized sizeofcmds (> 256 KiB) refused cleanly without unbounded read.
    bad_size = tmp_path / "bad_size_macho"
    bad_size.write_bytes(struct.pack("<8I", 0xFEED_FACF, 0x0100_000C, 0, 2, 1, 0x10_0000, 0, 0))
    with pytest.raises(ra.RuntimeApplyRefused, match="oversized"):
        ra._read_macho_uuid(bad_size)

    # Truncated load commands refused cleanly (not raw struct.error).
    trunc = tmp_path / "trunc_macho"
    trunc.write_bytes(struct.pack("<8I", 0xFEED_FACF, 0x0100_000C, 0, 2, 2, 64, 0, 0) + b"\x1b\x00\x00\x00")
    with pytest.raises(ra.RuntimeApplyRefused, match="no LC_UUID"):
        ra._read_macho_uuid(trunc)


# ── 8. Standalone & whole-PAZ archive unpacking (refit / mesh / tex) ─


def _add_standalone_paz_mod(
    db_path: Path,
    deltas_dir: Path,
    name: str,
    *,
    dir_name: str,
    pamt_bytes: bytes | None,
    paz_bytes: bytes,
    pathc_bytes: bytes | None = None,
    priority: int = 1,
) -> int:
    mod_dir = deltas_dir / f"standalone_{name}_{dir_name}"
    mod_dir.mkdir(parents=True, exist_ok=True)
    paz_dp = mod_dir / f"{dir_name}_0.paz.newfile"
    paz_dp.write_bytes(paz_bytes)
    db = Database(db_path)
    db.initialize()
    cur = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) "
        "VALUES (?, 'paz', 1, ?)",
        (name, priority),
    )
    mod_id = int(cur.lastrowid)
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
        "VALUES (?, ?, ?, 1)",
        (mod_id, f"{dir_name}/0.paz", str(paz_dp)),
    )
    if pamt_bytes is not None:
        pamt_dp = mod_dir / f"{dir_name}_0.pamt.newfile"
        pamt_dp.write_bytes(pamt_bytes)
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
            "VALUES (?, ?, ?, 1)",
            (mod_id, f"{dir_name}/0.pamt", str(pamt_dp)),
        )
    if pathc_bytes is not None:
        pc_dp = mod_dir / "meta_0.pathc.full"
        pc_dp.write_bytes(b"FULL" + pathc_bytes)
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) "
            "VALUES (?, 'meta/0.pathc', ?, 0)",
            (mod_id, str(pc_dp)),
        )
    db.connection.commit()
    db.close()
    return mod_id


def test_apply_standalone_paz_refit_and_texture_mod_with_pathc_delta(tmp_path):
    """Standalone NNNN/0.paz + NNNN/0.pamt mods (armor/body refits, loose
    texture overlays, CrimsonForge packs) unpack cleanly to runtime files,
    including comp_type=1 DDS textures and bundled meta/0.pathc deltas,
    without modifying any game archive or index."""
    from cdumm.archive.overlay_builder import build_overlay

    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    before = _snapshot_tree(env["game"])

    mesh_body = b"PAC_REFIT_MESH_DATA" * 32
    dds_body = _make_uncompressed_dds(
        width=64, height=64, dx10=True, dxgi_format=98, mip_count=1,
        pixel_payload=b"\x55" * 4096,
    )
    paz_bytes, pamt_bytes, _ = build_overlay(
        [
            (mesh_body, {"entry_path": "character/armor/refit_chest.pac", "pamt_dir": "0041", "compression_type": 2}),
            (dds_body, {"entry_path": "character/texture/refit_chest_d.dds", "pamt_dir": "0041", "compression_type": 1}),
        ],
        game_dir=env["game"],
        vanilla_pathc_path=env["game"] / "meta" / "0.pathc",
    )
    dummy_pathc = (env["game"] / "meta" / "0.pathc").read_bytes()
    _add_standalone_paz_mod(
        env["db_path"],
        env["deltas"],
        "Legion_Refit",
        dir_name="0041",
        pamt_bytes=pamt_bytes,
        paz_bytes=paz_bytes,
        pathc_bytes=dummy_pathc,
    )

    ok, errors, _ = _run_apply(env)
    assert ok, f"unexpected errors: {errors}"

    # Decompressed mesh and DDS served in bin64/cdumm/files/
    served_mesh = ra.files_dir(env["game"]) / "character" / "armor" / "refit_chest.pac"
    served_dds = ra.files_dir(env["game"]) / "character" / "texture" / "refit_chest_d.dds"
    assert served_mesh.read_bytes() == mesh_body
    assert served_dds.read_bytes().startswith(b"DDS ")

    # Staged 0.pathc built with the new refit texture registered
    staged_pathc = ra.staged_pathc_path(env["game"])
    assert staged_pathc.is_file()
    pf = read_pathc(staged_pathc)
    assert len(pf.map_entries) == 2  # vanilla hero_albedo + new refit_chest_d

    # Zero game archives or vanilla meta/0.pathc modified
    assert _snapshot_tree(env["game"]) == before

    # Post-apply verification passes cleanly
    db = Database(env["db_path"])
    db.initialize()
    assert _compute_post_apply_issues(env["game"], db.connection) == []
    db.close()


def test_apply_overlapping_standalone_paz_mods_respects_priority(tmp_path):
    """Two standalone PAZ mods targeting the same VFS path resolve by CDUMM
    load-order priority (lowest priority number wins) instead of refusing."""
    env = _make_signed_game(tmp_path, install_binaries=True)
    pamt_hi, paz_hi = _build_nested_pamt([("character/body/female.pac", b"HI_PRIO_MESH")])
    pamt_lo, paz_lo = _build_nested_pamt([("character/body/female.pac", b"LO_PRIO_MESH")])

    _add_standalone_paz_mod(
        env["db_path"], env["deltas"], "Refit_Winner",
        dir_name="0041", pamt_bytes=pamt_hi, paz_bytes=paz_hi, priority=1,
    )
    _add_standalone_paz_mod(
        env["db_path"], env["deltas"], "Refit_Base",
        dir_name="0042", pamt_bytes=pamt_lo, paz_bytes=paz_lo, priority=5,
    )

    ok, errors, _ = _run_apply(env)
    assert ok, f"unexpected errors: {errors}"
    served = ra.files_dir(env["game"]) / "character" / "body" / "female.pac"
    assert served.read_bytes() == b"HI_PRIO_MESH"


def test_apply_modified_vanilla_paz_whole_file_unpacks_changed_and_added_entries(tmp_path):
    """A whole-archive FULL_COPY delta on a vanilla PAZ (0008/0.paz + 0008/0.pamt)
    diffs against vanilla and serves only changed and newly added entries."""
    env = _make_signed_game(
        tmp_path,
        install_binaries=True,
        extra_entries=[("ui/hud/untouched.xml", b"<stay>vanilla</stay>")],
    )
    before = _snapshot_tree(env["game"])

    # Build a modified 0008 archive: config.xml changed, untouched.xml same, extra_mesh.pac added.
    mod_pamt, mod_paz = _build_nested_pamt([
        ("ui/hud/config.xml", b"<hud><fov>110</fov></hud>"),
        ("ui/hud/untouched.xml", b"<stay>vanilla</stay>"),
        ("character/extra_mesh.pac", b"ADDED_MESH_BYTES"),
    ])
    paz_dp = env["deltas"] / "0008_0.paz.full"
    paz_dp.write_bytes(b"FULL" + mod_paz)
    pamt_dp = env["deltas"] / "0008_0.pamt.full"
    pamt_dp.write_bytes(b"FULL" + mod_pamt)

    db = Database(env["db_path"])
    db.initialize()
    cur = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) VALUES ('WholePazMod', 'paz', 1, 1)"
    )
    mid = int(cur.lastrowid)
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) VALUES (?, '0008/0.paz', ?, 0)",
        (mid, str(paz_dp)),
    )
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) VALUES (?, '0008/0.pamt', ?, 0)",
        (mid, str(pamt_dp)),
    )
    db.connection.commit()
    db.close()

    ok, errors, _ = _run_apply(env)
    assert ok, f"unexpected errors: {errors}"

    fdir = ra.files_dir(env["game"])
    assert (fdir / "ui" / "hud" / "config.xml").read_bytes() == b"<hud><fov>110</fov></hud>"
    assert (fdir / "character" / "extra_mesh.pac").read_bytes() == b"ADDED_MESH_BYTES"
    assert not (fdir / "ui" / "hud" / "untouched.xml").exists()
    assert _snapshot_tree(env["game"]) == before


def test_standalone_paz_safety_guards_hold_for_206_table_missing_pamt_and_pathc_only(tmp_path):
    """Fail-closed invariants remain intact after PAZ unpacking:
    1) Unverified 2.06 data table inside a standalone PAZ is never served.
    2) Standalone PAZ without sibling 0.pamt is never served.
    3) A mod modifying ONLY meta/0.pathc without any .dds changes nothing.
    Each is left out by name.
    """
    # 1. Pre-baked 2.06 table inside standalone 0041/0.paz
    env1 = _make_signed_game(tmp_path / "case1", install_binaries=True)
    pamt1, paz1 = _build_nested_pamt([("gamedata/iteminfo.staticinfobody", b"FAKE_TABLE")])
    _add_standalone_paz_mod(
        env1["db_path"], env1["deltas"], "BadTablePaz",
        dir_name="0041", pamt_bytes=pamt1, paz_bytes=paz1,
    )
    ok, errors, warnings = _run_apply(env1)
    assert ok, errors
    assert any("'BadTablePaz': its whole iteminfo table was left out" in w
               for w in warnings)
    assert not list(ra.files_dir(env1["game"]).rglob("iteminfo*"))

    # 2. Standalone PAZ with no sibling 0.pamt
    env2 = _make_signed_game(tmp_path / "case2", install_binaries=True)
    _add_standalone_paz_mod(
        env2["db_path"], env2["deltas"], "NoPamtPaz",
        dir_name="0041", pamt_bytes=None, paz_bytes=b"ORPHAN_PAZ",
    )
    ok, errors, warnings = _run_apply(env2)
    assert ok, errors
    assert warnings == [
        ra.left_out("NoPamtPaz", "0041/0.paz", ra.WHY_ARCHIVE)]

    # 3. Mod editing ONLY meta/0.pathc without any .dds
    env3 = _make_signed_game(tmp_path / "case3", include_pathc=True, install_binaries=True)
    pc_dp = env3["deltas"] / "only_pathc.full"
    pc_dp.write_bytes(b"FULL" + (env3["game"] / "meta" / "0.pathc").read_bytes())
    db = Database(env3["db_path"])
    db.initialize()
    cur = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) VALUES ('PathcOnly', 'paz', 1, 1)"
    )
    mid = int(cur.lastrowid)
    db.connection.execute(
        "INSERT INTO mod_deltas (mod_id, file_path, delta_path, is_new) VALUES (?, 'meta/0.pathc', ?, 0)",
        (mid, str(pc_dp)),
    )
    db.connection.commit()
    db.close()
    ok, errors, warnings = _run_apply(env3)
    assert ok, errors
    (msg,) = warnings
    assert msg.endswith(f"meta/0.pathc: {ra.WHY_WHOLE_FILE}.")
    assert not ra.staged_pathc_path(env3["game"]).exists()


def test_settings_runtime_plugin_copy_and_conflict_message():
    """Settings > Game descriptions stay accurate for Windows + macOS 2.06+
    and the mutual-exclusion warning works in both toggle directions."""
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr

    load_translations("en")
    rt_desc = tr("settings.runtime_plugin_signed_installs_desc")
    assert "CdummRuntime.asi in bin64/cdumm/" not in rt_desc
    assert "cdumm/" in rt_desc
    assert "Revert to Vanilla" in rt_desc
    assert "Recommended for the current game" in rt_desc

    conflict_body = tr("settings.runtime_plugin_conflict_body")
    assert "Turn off the other" in conflict_body
    assert "Turn off the in-place" not in conflict_body


def test_convert_texture_mod_strips_numbered_paz_dir_prefix(tmp_path):
    """Loose .dds texture mods packaged under 0012/ or files/0009/ must strip
    the PAZ directory prefix so PATHC and the runtime manifest use real VFS paths."""
    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.texture_mod_handler import convert_texture_mod, detect_texture_mod

    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    dds = _make_uncompressed_dds(width=64, height=64, dx10=True, mip_count=1)
    mod_dir = tmp_path / "tex_pack"
    f1 = mod_dir / "0012" / "ui" / "texture" / "icon" / "a.dds"
    f2 = mod_dir / "files" / "0009" / "character" / "texture" / "b.dds"
    f1.parent.mkdir(parents=True)
    f2.parent.mkdir(parents=True)
    f1.write_bytes(dds)
    f2.write_bytes(dds)

    info = detect_texture_mod(mod_dir)
    assert info is not None
    work_dir = tmp_path / "out"
    work_dir.mkdir()
    converted = convert_texture_mod(info, env["game"], work_dir)
    assert converted is not None

    pamts = list(converted.glob("*/0.pamt"))
    assert len(pamts) == 1
    entries = parse_pamt(str(pamts[0]), paz_dir=str(pamts[0].parent), full_paths=True)
    paths = sorted(ra.normalize_game_path(e.path) for e in entries)
    assert paths == ["character/texture/b.dds", "ui/texture/icon/a.dds"]


def test_runtime_route_reads_live_paz_without_lazy_vanilla_backup_or_warning(tmp_path):
    """On the runtime plugin route, resolve_vanilla_source reads the
    hash-verified live PAZ directly without copying gigabyte archives into
    CDMods/vanilla or emitting 'Vanilla backup missing' warnings."""
    env = _make_signed_game(tmp_path, install_binaries=True)
    # Remove vanilla backups so resolver must use hash-verified live PAZ.
    shutil.rmtree(env["vanilla"])
    env["vanilla"].mkdir()

    _add_json_mod(
        env["db_path"],
        env["deltas"],
        "ui_patch",
        {
            "patches": [{
                "game_file": "ui/hud/config.xml",
                "changes": [{
                    "offset": 0,
                    "original": b"<hud>".hex(),
                    "patched": b"<HUD>".hex(),
                }],
            }],
        },
    )
    ok, errors, warnings = _run_apply(env)
    assert ok, f"unexpected errors: {errors}"
    assert not any("Vanilla backup missing" in w for w in warnings), warnings
    assert not list(env["vanilla"].rglob("*.paz"))


def _make_fake_macos_steam_game(root: Path, folder_name: str = "Crimson Desert") -> tuple[Path, Path]:
    """Create a minimal macOS Steam library layout under ``root`` and return
    ``(packages_dir, userdata_dir)``."""
    steam_root = root / "Steam"
    game_root = steam_root / "steamapps" / "common" / folder_name
    exe = game_root / "CrimsonDesert_Steam.app" / "Contents" / "MacOS" / "CrimsonDesert_Steam"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"\xcf\xfa\xed\xfe" + b"\x00" * 64)
    packages = game_root / "packages"
    (packages / "cdumm").mkdir(parents=True)
    (packages / "cdumm" / ra.MACOS_PLUGIN_FILENAME).write_bytes(b"dylib")
    userdata = steam_root / "userdata"
    userdata.mkdir(parents=True)
    return packages, userdata


def _vdf_escape(val: str) -> str:
    return val.replace("\\", "\\\\").replace('"', '\\"')


def _write_localconfig(userdata: Path, acct: str, apps_body: str) -> Path:
    cfg = userdata / acct / "config" / "localconfig.vdf"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        '// Steam localconfig\n'
        '"UserLocalConfigStore"\n'
        '{\n'
        '    "Software"\n'
        '    {\n'
        '        "Valve"\n'
        '        {\n'
        '            "Steam"\n'
        '            {\n'
        '                "apps"\n'
        '                {\n'
        f'{apps_body}\n'
        '                }\n'
        '            }\n'
        '        }\n'
        '    }\n'
        '}\n',
        encoding="utf-8",
    )
    return cfg


def test_macos_steam_launch_options_configured_valid_variants(tmp_path):
    """The exact line (VDF-escaped quotes), extra game arguments, a second
    Steam account, an unquoted path and auto-discovered Steam userdata all
    detect configured Launch Options without ever modifying
    localconfig.vdf. Mac Steam runs the line's first word as a program, so
    the line starts launch.sh rather than setting DYLD_INSERT_LIBRARIES."""
    packages, userdata = _make_fake_macos_steam_game(tmp_path)
    exact_opts = ra.macos_steam_launch_options(packages)
    launcher = ra.macos_launcher_path(packages).resolve()
    assert exact_opts == f'"{launcher.as_posix()}" %command%'

    # 1. Exact output from macos_steam_launch_options() (auto-discovered userdata).
    vdf = _write_localconfig(
        userdata,
        "12345678",
        f'                    "730" {{ "LaunchOptions" "-novid" }}\n'
        f'                    "3321460"\n'
        f'                    {{\n'
        f'                        "Cloud" {{ "enabled" "1" }}\n'
        f'                        "LaunchOptions" "{_vdf_escape(exact_opts)}"\n'
        f'                    }}',
    )
    assert '\\"' in vdf.read_text(encoding="utf-8")  # stored VDF-escaped
    before_bytes = vdf.read_bytes()
    assert ra.macos_steam_launch_options_configured(packages, app_id="3321460") is True
    assert vdf.read_bytes() == before_bytes

    # 2. Trailing game flag, lowercase key.
    flag_opts = f'"{launcher.as_posix()}" %command% -windowed'
    _write_localconfig(
        userdata,
        "12345678",
        f'                    "3321460" {{ "launchoptions" "{_vdf_escape(flag_opts)}" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is True

    # 3. Multiple Steam accounts (first has no line, second is configured).
    multi_pkgs, multi_ud = _make_fake_macos_steam_game(tmp_path / "multi")
    _write_localconfig(multi_ud, "11111111", '                    "3321460" { "LastPlayed" "1" }')
    multi_opts = ra.macos_steam_launch_options(multi_pkgs)
    _write_localconfig(
        multi_ud,
        "22222222",
        f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(multi_opts)}" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        multi_pkgs, steam_userdata_root=multi_ud, app_id="3321460",
    ) is True

    # 4. Unquoted POSIX path without spaces. Built under a folder known to
    # have none (tmp_path can: pytest's basetemp may sit under a path with
    # spaces), since an unquoted value with a space is split by the shell.
    import tempfile
    bases = [Path(tempfile.gettempdir()), Path.home()]
    base = next((b for b in bases if b.is_dir() and not any(
        c.isspace() for c in str(b.resolve()))), None)
    if base is None:
        pytest.skip("no folder without spaces for the unquoted-path case")
    ns_root = Path(tempfile.mkdtemp(prefix="cdumm_ns_", dir=base))
    try:
        nospace_pkgs, nospace_ud = _make_fake_macos_steam_game(ns_root, folder_name="CrimsonDesert")
        nospace_launcher = ra.macos_launcher_path(nospace_pkgs).resolve()
        assert not any(c.isspace() for c in nospace_launcher.as_posix())
        unquoted = f"{nospace_launcher.as_posix()} %command%"
        _write_localconfig(
            nospace_ud,
            "999",
            f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(unquoted)}" }}',
        )
        assert ra.macos_steam_launch_options_configured(
            nospace_pkgs, steam_userdata_root=nospace_ud, app_id="3321460",
        ) is True
    finally:
        shutil.rmtree(ns_root, ignore_errors=True)


def test_macos_steam_launch_options_configured_rejects_missing_or_broken(tmp_path):
    """Missing %command%, wrong ordering, a word before launch.sh, a wrong
    launch.sh path, CDUMM's old DYLD_INSERT_LIBRARIES line, wrong AppID,
    and missing VDF files are cleanly distinguished."""
    packages, userdata = _make_fake_macos_steam_game(tmp_path)
    exact_opts = ra.macos_steam_launch_options(packages)
    launcher = ra.macos_launcher_path(packages).resolve().as_posix()
    dylib = (ra.runtime_dir(packages) / ra.MACOS_PLUGIN_FILENAME).resolve()

    # Empty userdata -> None (unverified).
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is None

    # Only another app (730) has our LaunchOptions -> False.
    _write_localconfig(
        userdata,
        "123",
        f'                    "730" {{ "LaunchOptions" "{_vdf_escape(exact_opts)}" }}\n'
        f'                    "3321460" {{ "LastPlayed" "1" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is False

    # Missing %command% -> False.
    no_cmd = exact_opts.replace(" %command%", "")
    _write_localconfig(
        userdata,
        "123",
        f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(no_cmd)}" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is False

    # %command% BEFORE launch.sh -> False.
    reversed_opts = f'%command% "{launcher}"'
    _write_localconfig(
        userdata,
        "123",
        f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(reversed_opts)}" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is False

    # A word before launch.sh: Mac Steam runs that word instead -> False.
    env_first = f'MTL_HUD_ENABLED=1 "{launcher}" %command%'
    _write_localconfig(
        userdata,
        "123",
        f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(env_first)}" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is False

    # Wrong launch.sh path -> False.
    wrong_path = '"/Users/other/packages/cdumm/launch.sh" %command%'
    _write_localconfig(
        userdata,
        "123",
        f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(wrong_path)}" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is False

    # CDUMM's old line for this very install -> False (Mac Steam can't run
    # it), and reported as the old line.
    old_line = f"DYLD_INSERT_LIBRARIES='{dylib}' %command%"
    _write_localconfig(
        userdata,
        "123",
        f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(old_line)}" }}',
    )
    state = ra.macos_launch_options_state(
        packages, steam_userdata_root=userdata, app_id="3321460")
    assert state.configured is False
    assert state.old == (userdata / "123" / "config" / "localconfig.vdf",)

    # Unbalanced quotes -> False (must not raise).
    _write_localconfig(
        userdata,
        "123",
        f'                    "3321460" {{ "LaunchOptions" "\\"{launcher} %command%" }}',
    )
    assert ra.macos_steam_launch_options_configured(
        packages, steam_userdata_root=userdata, app_id="3321460",
    ) is False


def test_macos_launch_options_prompt_and_settings_card(tmp_path, monkeypatch):
    """Verify the macOS Steam Launch Options prompt and Settings card behave
    correctly when Launch Options are missing vs configured."""
    QtWidgets = pytest.importorskip("PySide6.QtWidgets")
    app = QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
    assert app is not None

    from cdumm.gui import fluent_window as fw_mod
    from cdumm.gui.pages import settings_page as sp_mod
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr

    load_translations("en")
    packages, userdata = _make_fake_macos_steam_game(tmp_path)
    (ra.manifest_path(packages)).write_text("cdumm-runtime-manifest\tv=1\n", encoding="utf-8")
    # A macOS runtime Apply writes launch.sh, which the line runs.
    assert ra.install_macos_launcher(packages) == "installed"
    exact_opts = ra.macos_steam_launch_options(packages)

    # 1. Settings card on macOS updates status for unverified / missing / configured and copies.
    # The card shows only when this build carries the dylib (tester builds);
    # tests/test_runtime_macos_gate.py covers the build without it.
    monkeypatch.setattr(sp_mod, "IS_MACOS", True)
    bundled = tmp_path / "bundled" / ra.MACOS_PLUGIN_FILENAME
    bundled.parent.mkdir()
    bundled.write_bytes(b"dylib")
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: bundled if macos else None)
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    try:
        page = sp_mod.SettingsPage()
        page.set_managers(db=db, game_dir=packages)
        assert not page._macos_launch_opts_card.isHidden()
        assert page._macos_launch_opts_card.button.isEnabled()
        assert page._macos_launch_opts_card.contentLabel.text() == tr(
            "settings.macos_steam_launch_options_unverified"
        )

        # Missing in localconfig.vdf -> missing subtitle.
        _write_localconfig(userdata, "100", '                    "3321460" { "LastPlayed" "1" }')
        page.refresh()
        assert page._macos_launch_opts_card.contentLabel.text() == tr(
            "settings.macos_steam_launch_options_missing"
        )

        # Clicking Copy puts exact Launch Options on clipboard.
        monkeypatch.setattr(sp_mod.InfoBar, "success", lambda *a, **kw: None)
        page._on_copy_macos_launch_options()
        assert QtWidgets.QApplication.clipboard().text() == exact_opts

        # Configured in localconfig.vdf -> configured subtitle.
        _write_localconfig(
            userdata,
            "100",
            f'                    "3321460" {{ "LaunchOptions" "{_vdf_escape(exact_opts)}" }}',
        )
        page.refresh()
        assert page._macos_launch_opts_card.contentLabel.text() == tr(
            "settings.macos_steam_launch_options_configured"
        )
        page.close()
    finally:
        db.close()

    # 2. FluentWindow._prompt_macos_steam_launch_options:
    #    - returns True silently when configured;
    #    - prompts and copies when missing (blocks launch when Copy clicked before_launch=True);
    #    - returns True when user chooses Launch Anyway.
    monkeypatch.setattr(fw_mod, "IS_MACOS", True)
    monkeypatch.setattr(fw_mod.InfoBar, "success", lambda *a, **kw: None)

    class _DummyWindow:
        _game_dir = packages

    shown: list[tuple[str, str]] = []
    next_exec = [1]

    class _FakeBtn:
        def __init__(self) -> None:
            self.text = ""

        def setText(self, t: str) -> None:
            self.text = t

    class _FakeMsgBox:
        def __init__(self, title: str, body: str, parent=None) -> None:
            shown.append((title, body))
            self.yesButton = _FakeBtn()
            self.cancelButton = _FakeBtn()

        def exec(self) -> int:
            return next_exec[0]

    monkeypatch.setattr(fw_mod, "MessageBox", _FakeMsgBox)

    # Configured -> zero dialog.
    assert fw_mod.CdummWindow._prompt_macos_steam_launch_options(_DummyWindow(), before_launch=True) is True
    assert shown == []

    # Missing -> before_launch=True + Copy clicked -> copies & returns False (do not launch vanilla).
    _write_localconfig(userdata, "100", '                    "3321460" { "LastPlayed" "1" }')
    QtWidgets.QApplication.clipboard().setText("")
    next_exec[0] = 1
    assert fw_mod.CdummWindow._prompt_macos_steam_launch_options(_DummyWindow(), before_launch=True) is False
    assert len(shown) == 1
    assert exact_opts in shown[0][1]
    assert QtWidgets.QApplication.clipboard().text() == exact_opts

    # Missing -> before_launch=True + Launch Anyway clicked -> returns True.
    next_exec[0] = 0
    assert fw_mod.CdummWindow._prompt_macos_steam_launch_options(_DummyWindow(), before_launch=True) is True

    # Missing -> before_launch=False (after Apply) + Copy clicked -> copies & returns True.
    QtWidgets.QApplication.clipboard().setText("")
    next_exec[0] = 1
    assert fw_mod.CdummWindow._prompt_macos_steam_launch_options(_DummyWindow(), before_launch=False) is True
    assert QtWidgets.QApplication.clipboard().text() == exact_opts








