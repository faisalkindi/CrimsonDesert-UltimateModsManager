"""Regression tests for pathc_handler.py bugs verified against game 2.06.

All fixtures are small synthetic in-memory / tmp_path payloads; none read the
game install.
"""
from __future__ import annotations

import struct
from pathlib import Path

import pytest

from cdumm.archive.pathc_handler import (
    PathcCollisionEntry,
    PathcFile,
    PathcHeader,
    PathcMapEntry,
    add_dds_file,
    create_dds_record,
    get_dds_metadata,
    get_path_hash,
    read_pathc,
    serialize_pathc,
    update_entry,
)

# Real 32-bit hashlittle(..., 0x000C5EDE) collision pairs from 2.06 meta/0.pathc:
_COLL_A1 = "/ui/texture/icon/itemicon_prefab_gimmick_ship_bowdeco_0004.dds"
_COLL_A2 = "/leveldata/rootlevel/sectorlevel/proxylod/sector_-50_-8_3.dds"

_COLL_B1 = "/ui/texture/icon/itemicon_kebail_leather_armor_iii.dds"
_COLL_B2 = "/ui/texture/image/questimage/cd_questimage_quest_node_her_bluemontmanor_rupert_boss.dds"


def _make_collision_pathc() -> PathcFile:
    """Build a minimal synthetic PATHC containing two collision buckets."""
    h_a = get_path_hash(_COLL_A1)
    assert h_a == get_path_hash(_COLL_A2)
    h_b = get_path_hash(_COLL_B1)
    assert h_b == get_path_hash(_COLL_B2)
    assert h_a < h_b

    rec0 = b"DDS " + struct.pack("<I", 124) + bytes(140)
    rec1 = b"DDS " + struct.pack("<I", 124) + b"\x01" + bytes(139)
    rec2 = b"DDS " + struct.pack("<I", 124) + b"\x02" + bytes(139)

    # Collision selectors pack (end << 24) | (start << 16) | 0xFFFF
    sel_a = (2 << 24) | (0 << 16) | 0xFFFF
    sel_b = (4 << 24) | (2 << 16) | 0xFFFF

    collisions = [
        PathcCollisionEntry(0, 0, 65536, 65536, 0, 0, _COLL_A1),
        PathcCollisionEntry(0, 1, 32768, 8192, 2048, 512, _COLL_A2),
        PathcCollisionEntry(0, 0, 65536, 65536, 0, 0, _COLL_B1),
        PathcCollisionEntry(0, 1, 131072, 131072, 0, 0, _COLL_B2),
    ]
    header = PathcHeader(0, 0, 148, 3, 2, len(collisions), 0)
    return PathcFile(
        header=header,
        dds_records=[rec0, rec1, rec2],
        key_hashes=[h_a, h_b],
        map_entries=[
            PathcMapEntry(sel_a, 0, 0, 0, 0),
            PathcMapEntry(sel_b, 0, 0, 0, 0),
        ],
        collision_entries=collisions,
    )


def test_update_entry_preserves_collision_bucket_and_sibling(tmp_path: Path) -> None:
    """Updating one path in a collision bucket must update only that collision
    entry and leave the bucket selector and sibling texture untouched."""
    pathc = _make_collision_pathc()
    orig_selector_a = pathc.map_entries[0].selector

    # Update _COLL_A1 with a new dds_index and m-values (mixed case + no leading /).
    update_entry(
        pathc,
        _COLL_A1.lstrip("/").upper(),
        dds_index=2,
        m=(1111, 2222, 3333, 4444),
    )

    # Bucket selector must still point to collision range [0, 2).
    assert pathc.map_entries[0].selector == orig_selector_a
    # Target collision entry updated:
    assert pathc.collision_entries[0].dds_index == 2
    assert (
        pathc.collision_entries[0].m1,
        pathc.collision_entries[0].m2,
        pathc.collision_entries[0].m3,
        pathc.collision_entries[0].m4,
    ) == (1111, 2222, 3333, 4444)
    # Sibling collision entry untouched:
    assert pathc.collision_entries[1].path == _COLL_A2
    assert pathc.collision_entries[1].dds_index == 1
    assert (
        pathc.collision_entries[1].m1,
        pathc.collision_entries[1].m2,
        pathc.collision_entries[1].m3,
        pathc.collision_entries[1].m4,
    ) == (32768, 8192, 2048, 512)

    # Round-trip through serialize_pathc / read_pathc stays intact.
    out = tmp_path / "0.pathc"
    out.write_bytes(serialize_pathc(pathc))
    rt = read_pathc(out)
    assert rt.map_entries[0].selector == orig_selector_a
    assert rt.collision_entries[0].dds_index == 2
    assert rt.collision_entries[1].dds_index == 1
    assert rt.collision_entries[1].path == _COLL_A2


def test_update_entry_appends_new_path_to_collision_bucket_and_shifts_later_buckets(
    monkeypatch,
) -> None:
    """If a new path collides with an existing collision bucket, insert it into
    that bucket and shift all following buckets' [start, end) ranges by +1."""
    pathc = _make_collision_pathc()
    h_a = pathc.key_hashes[0]

    # Force a synthetic third path to hash into bucket A.
    monkeypatch.setattr(
        "cdumm.archive.pathc_handler.get_path_hash",
        lambda _p: h_a,
    )
    update_entry(pathc, "mod/new_colliding_tex.dds", dds_index=2, m=(0, 0, 0, 0))

    # Bucket A grew from [0, 2) to [0, 3); Bucket B shifted from [2, 4) to [3, 5).
    assert pathc.map_entries[0].selector == ((3 << 24) | (0 << 16) | 0xFFFF)
    assert pathc.map_entries[1].selector == ((5 << 24) | (3 << 16) | 0xFFFF)
    assert len(pathc.collision_entries) == 5
    assert pathc.collision_entries[2].path == "/mod/new_colliding_tex.dds"
    assert pathc.collision_entries[2].dds_index == 2
    assert pathc.collision_entries[3].path == _COLL_B1
    assert pathc.collision_entries[4].path == _COLL_B2


def _make_dds_header(
    width: int,
    height: int,
    mips: int,
    fourcc: bytes = b"DXT5",
    *,
    depth: int = 1,
    caps2: int = 0,
    dxgi: int | None = None,
    array_size: int = 1,
) -> bytes:
    """Build a minimal 128-byte (or 148-byte DX10) DDS header."""
    hdr = bytearray(148 if fourcc == b"DX10" else 128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x000A_1007)
    struct.pack_into("<I", hdr, 12, height)
    struct.pack_into("<I", hdr, 16, width)
    struct.pack_into("<I", hdr, 24, depth)
    struct.pack_into("<I", hdr, 28, mips)
    struct.pack_into("<I", hdr, 76, 32)  # pf_size
    struct.pack_into("<I", hdr, 80, 0x4)  # DDPF_FOURCC
    hdr[84:88] = fourcc
    struct.pack_into("<I", hdr, 112, caps2)
    if fourcc == b"DX10":
        struct.pack_into("<5I", hdr, 128, dxgi or 28, 3, 0, array_size, 0)
    return bytes(hdr)


def test_get_dds_metadata_single_mip_ui_sets_both_m1_and_m2() -> None:
    """Non-streamable mips<=5 DDS (e.g. mips==1 UI icons) must report
    (stored_size, orig_size, 0, 0) — never m2==0, which yields orig_size==0
    in the engine's non-streamable DDS reader (0x3d6c934)."""
    dxt5_256 = _make_dds_header(256, 256, mips=1, fourcc=b"DXT5")
    assert get_dds_metadata(dxt5_256) == (65536, 65536, 0, 0)

    dxt1_512 = _make_dds_header(512, 512, mips=1, fourcc=b"DXT1")
    assert get_dds_metadata(dxt1_512) == (131072, 131072, 0, 0)

    # mips==0 also means single mip
    dxt1_128_zero = _make_dds_header(128, 128, mips=0, fourcc=b"DXT1")
    assert get_dds_metadata(dxt1_128_zero) == (8192, 8192, 0, 0)


def test_get_dds_metadata_cubemap_and_volume_and_streamable_2d() -> None:
    """Cubemaps and volumes are non-streamable (m1==m2==total bytes), while
    streamable 2D textures (mips > 5) still report (mip0, mip1, mip2, mip3)."""
    cubemap = _make_dds_header(128, 128, mips=0, fourcc=b"DXT1", caps2=0xFE00)
    assert get_dds_metadata(cubemap) == (49152, 49152, 0, 0)

    volume = _make_dds_header(
        64, 64, mips=7, fourcc=b"DXT5", depth=128, caps2=0x200000
    )
    assert get_dds_metadata(volume) == (599264, 599264, 0, 0)

    streamable = _make_dds_header(1024, 512, mips=11, fourcc=b"DXT1")
    assert get_dds_metadata(streamable) == (262144, 65536, 16384, 4096)


def test_create_dds_record_does_not_leak_pixel_data_into_non_dx10_tail(
    tmp_path: Path,
) -> None:
    """Non-DX10 DDS files have a 128-byte header; bytes [128:148] of the file
    are mip-0 pixels and must be zeroed in the 148-byte PATHC template so
    identical formats deduplicate to one record."""
    hdr = _make_dds_header(256, 256, mips=1, fourcc=b"DXT5")
    dds_a = tmp_path / "icon_a.dds"
    dds_b = tmp_path / "icon_b.dds"
    dds_a.write_bytes(hdr + bytes([0xAA]) * 64)
    dds_b.write_bytes(hdr + bytes([0x55]) * 64)

    rec_a = create_dds_record(dds_a, 148)
    rec_b = create_dds_record(dds_b, 148)
    assert rec_a[128:148] == bytes(20)
    assert rec_a == rec_b

    # Both textures must share a single deduplicated template in PATHC.
    pathc = PathcFile(PathcHeader(0, 0, 148, 0, 0, 0, 0), [], [], [], [])
    idx_a = add_dds_file(pathc, dds_a, "/ui/icon_a.dds")
    idx_b = add_dds_file(pathc, dds_b, "/ui/icon_b.dds")
    assert idx_a == idx_b == 0
    assert len(pathc.dds_records) == 1


def test_create_dds_record_preserves_dx10_extension(tmp_path: Path) -> None:
    """DX10 DDS files have a 148-byte header; bytes [128:148] must be kept."""
    hdr = _make_dds_header(256, 256, mips=1, fourcc=b"DX10", dxgi=98)
    dds = tmp_path / "bc7.dds"
    dds.write_bytes(hdr + bytes([0xFF]) * 64)

    rec = create_dds_record(dds, 148)
    assert rec == hdr
    assert struct.unpack_from("<I", rec, 128)[0] == 98


def test_create_dds_record_clears_dwreserved1_for_deduplication(
    tmp_path: Path,
) -> None:
    """Vanilla PATHC templates always have zeroed dwReserved1[0..10]
    (bytes 0x20..0x4B); TextureHeaderCollection::find overlays m1..m4 into
    [0x20:0x30] at lookup time. Third-party encoder tags or PA mip sizes in
    dwReserved1 must be cleared so identical formats deduplicate."""
    base_hdr = bytearray(_make_dds_header(512, 512, mips=10, fourcc=b"DXT5"))

    hdr_pa = bytearray(base_hdr)
    struct.pack_into("<4I", hdr_pa, 0x20, 37763, 65536, 16384, 4096)

    hdr_nvtt = bytearray(base_hdr)
    hdr_nvtt[0x44:0x4C] = b"NVTT\x00\x00\x02\x00"

    dds_clean = tmp_path / "clean.dds"
    dds_pa = tmp_path / "pa_tagged.dds"
    dds_nvtt = tmp_path / "nvtt_tagged.dds"
    dds_clean.write_bytes(bytes(base_hdr) + bytes(64))
    dds_pa.write_bytes(bytes(hdr_pa) + bytes(64))
    dds_nvtt.write_bytes(bytes(hdr_nvtt) + bytes(64))

    rec_clean = create_dds_record(dds_clean, 148)
    rec_pa = create_dds_record(dds_pa, 148)
    rec_nvtt = create_dds_record(dds_nvtt, 148)

    assert rec_pa[0x20:0x4C] == bytes(44)
    assert rec_nvtt[0x20:0x4C] == bytes(44)
    assert rec_clean == rec_pa == rec_nvtt

    pathc = PathcFile(PathcHeader(0, 0, 148, 0, 0, 0, 0), [], [], [], [])
    i0 = add_dds_file(pathc, dds_clean, "/character/texture/a.dds")
    i1 = add_dds_file(pathc, dds_pa, "/character/texture/b.dds")
    i2 = add_dds_file(pathc, dds_nvtt, "/character/texture/c.dds")
    assert i0 == i1 == i2 == 0
    assert len(pathc.dds_records) == 1


def test_get_dds_metadata_d3dfmt_float_and_ddsd_pitch_formats() -> None:
    """D3DFMT float FourCCs (113=A16B16G16R16F, 116=A32B32G32R32F) and
    DDSD_PITCH (0x8) row-pitch headers must report pitch * height rather than
    one scanline."""
    # D3DFMT_A16B16G16R16F (113 = 0x71): 64x64, 64 bpp -> 32768 bytes
    hdr_113 = bytearray(128)
    hdr_113[0:4] = b"DDS "
    struct.pack_into("<7I", hdr_113, 4, 124, 0x2100F, 64, 64, 512, 1, 1)
    struct.pack_into("<3I", hdr_113, 76, 32, 0x4, 113)
    assert get_dds_metadata(bytes(hdr_113)) == (32768, 32768, 0, 0)

    # D3DFMT_A32B32G32R32F (116 = 0x74): 22x20, 128 bpp -> 7040 bytes
    hdr_116 = bytearray(128)
    hdr_116[0:4] = b"DDS "
    struct.pack_into("<7I", hdr_116, 4, 124, 0x2100F, 20, 22, 352, 1, 1)
    struct.pack_into("<3I", hdr_116, 76, 32, 0x4, 116)
    assert get_dds_metadata(bytes(hdr_116)) == (7040, 7040, 0, 0)

    # Unknown FourCC with DDSD_PITCH (0x8) and no DDSD_LINEARSIZE -> pitch * h
    hdr_pitch = bytearray(128)
    hdr_pitch[0:4] = b"DDS "
    struct.pack_into("<7I", hdr_pitch, 4, 124, 0x100F, 16, 32, 128, 1, 1)
    struct.pack_into("<3I", hdr_pitch, 76, 32, 0x4, 0x12345678)
    assert get_dds_metadata(bytes(hdr_pitch)) == (2048, 2048, 0, 0)


def test_live_texture_mod_handler_cleans_non_dx10_tail_and_dwreserved1(
    tmp_path: Path,
) -> None:
    """Live builder texture_mod_handler.build_texture_overlay must zero
    bytes [128:148] for non-DX10 DDS files and clear dwReserved1[0..10] so
    different textures of the same format deduplicate cleanly."""
    from cdumm.engine.texture_mod_handler import build_texture_overlay

    game_dir = tmp_path / "game"
    (game_dir / "meta").mkdir(parents=True)
    empty_pathc = PathcFile(PathcHeader(0, 0, 148, 0, 0, 0, 0), [], [], [], [])
    (game_dir / "meta" / "0.pathc").write_bytes(serialize_pathc(empty_pathc))

    hdr_a = bytearray(_make_dds_header(128, 128, mips=1, fourcc=b"DXT5"))
    hdr_a[0x44:0x4C] = b"NVTT\x00\x00\x02\x00"
    hdr_b = bytearray(_make_dds_header(128, 128, mips=1, fourcc=b"DXT5"))
    struct.pack_into("<4I", hdr_b, 0x20, 999, 999, 0, 0)

    tex_a = tmp_path / "tex_a.dds"
    tex_b = tmp_path / "tex_b.dds"
    tex_a.write_bytes(bytes(hdr_a) + bytes([0xAA]) * 16384)
    tex_b.write_bytes(bytes(hdr_b) + bytes([0x55]) * 16384)

    out_dir = tmp_path / "overlay_out"
    res = build_texture_overlay(
        [("ui/icon_a.dds", tex_a), ("ui/icon_b.dds", tex_b)],
        game_dir=game_dir,
        work_dir=out_dir,
    )
    assert res is not None
    _target_dir, added = res
    assert added == 2

    staged = read_pathc(out_dir / "meta" / "0.pathc")
    assert len(staged.dds_records) == 1
    rec = staged.dds_records[0]
    assert rec[128:148] == bytes(20)
    assert rec[0x20:0x4C] == bytes(44)


def test_live_apply_engine_update_pathc_for_overlay_cleans_template_and_preserves_collision(
    tmp_path: Path,
) -> None:
    """Live builder ApplyWorker._update_pathc_for_overlay must clear
    dwReserved1 / non-DX10 tail and preserve collision buckets when updating
    a colliding texture."""
    from types import SimpleNamespace

    from cdumm.archive.transactional_io import TransactionalIO
    from cdumm.engine.apply_engine import ApplyWorker

    game_dir = tmp_path / "game"
    (game_dir / "meta").mkdir(parents=True)
    pathc = _make_collision_pathc()
    (game_dir / "meta" / "0.pathc").write_bytes(serialize_pathc(pathc))

    hdr = bytearray(_make_dds_header(256, 256, mips=1, fourcc=b"DXT5"))
    hdr[0x44:0x4C] = b"NVTT\x00\x00\x02\x00"
    dds_bytes = bytes(hdr) + bytes([0x77]) * 65536

    rel_a1 = _COLL_A1.lstrip("/")
    dir_a1, fname_a1 = rel_a1.rsplit("/", 1)
    worker = ApplyWorker(game_dir, tmp_path / "vanilla", tmp_path / "cdumm.db")
    worker._overlay_entries = [(
        dds_bytes,
        {"entry_path": rel_a1, "pamt_dir": "0012"},
    )]
    oe = SimpleNamespace(
        filename=fname_a1,
        dir_path=dir_a1,
        dds_m_values=(0, 0, 0, 0),
    )

    staging = tmp_path / "staging"
    staging.mkdir()
    txn = TransactionalIO(game_dir, staging)
    worker._update_pathc_for_overlay(txn, [oe])

    staged_file = staging / "meta" / "0.pathc"
    assert staged_file.is_file()
    out = read_pathc(staged_file)
    # Collision bucket preserved: sibling _COLL_A2 untouched, _COLL_A1 updated
    assert out.collision_entries[1].path == _COLL_A2
    assert out.collision_entries[1].m1 == 32768
    assert (out.collision_entries[0].m1, out.collision_entries[0].m2) == (0, 0)
    new_rec = out.dds_records[out.collision_entries[0].dds_index]
    assert new_rec[128:148] == bytes(20)
    assert new_rec[0x20:0x4C] == bytes(44)


def test_pathc_bounds_sentinel_and_mips_hardening(tmp_path):
    """read_pathc rejects truncated counts/unterminated collision strings,
    update_entry rejects 0xFFFF sentinel overflow, get_dds_metadata caps
    crafted mip counts, and serialize_pathc validates lengths and NULs."""
    # 1. Truncated header counts must raise ValueError immediately (no huge alloc).
    bad_counts = tmp_path / "bad_counts.pathc"
    bad_counts.write_bytes(struct.pack("<7I", 0, 0, 148, 10_000_000, 0, 0, 0))
    with pytest.raises(ValueError, match="truncated"):
        read_pathc(bad_counts)

    # 2. Unterminated collision string raises ValueError instead of silent "".
    raw = bytearray(serialize_pathc(_make_collision_pathc()))
    raw[-1] = ord("x")
    bad_coll = tmp_path / "bad_coll.pathc"
    bad_coll.write_bytes(bytes(raw))
    with pytest.raises(ValueError, match="NUL-terminated"):
        read_pathc(bad_coll)

    # 3. 0xFFFF dds_index must be refused so it never becomes a collision sentinel.
    pathc = _make_collision_pathc()
    with pytest.raises(ValueError, match="0xFFFF"):
        update_entry(pathc, "/texture/overflow.dds", 0xFFFF, (0, 0, 0, 0))

    # 4. Crafted raw_mips = 0xFFFFFFFF finishes fast (capped at 32, no CPU DoS).
    crafted_dds = bytearray(_make_dds_header(64, 64, mips=1, fourcc=b"DXT5"))
    struct.pack_into("<I", crafted_dds, 28, 0xFFFF_FFFF)
    # Mark caps2 non-zero (cubemap) so it hits the non-streamable mip loop.
    struct.pack_into("<I", crafted_dds, 112, 0x200)
    m = get_dds_metadata(bytes(crafted_dds))
    assert m[0] > 0 and m[0] == m[1]

    # 5. serialize_pathc rejects mismatched key_hashes/map_entries and NUL in path.
    bad_ser = _make_collision_pathc()
    bad_ser.collision_entries[0].path = "/bad\x00path.dds"
    with pytest.raises(ValueError, match="embedded NUL"):
        serialize_pathc(bad_ser)



def _luminance_header(width: int, height: int, mips: int, bits: int) -> bytes:
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    # Same flags as the game's own L8/L16 headers in meta/0.pathc.
    struct.pack_into("<7I", hdr, 4, 124, 0x2100F, height, width,
                     width * bits // 8, 0, mips)
    struct.pack_into("<4I", hdr, 76, 32, 0x20000, 0, bits)
    struct.pack_into("<I", hdr, 92, (1 << bits) - 1)
    return bytes(hdr)


def test_get_dds_metadata_luminance_reports_every_mip() -> None:
    """L8/L16 (DDPF_LUMINANCE) textures carry their bit count like RGB ones.
    Values match the game's own 0.pathc entries for these headers (m2..m4;
    its m1 is the compressed size of the first mip)."""
    assert get_dds_metadata(_luminance_header(512, 512, 10, 8)) == (
        262144, 65536, 16384, 4096)
    assert get_dds_metadata(_luminance_header(512, 512, 10, 16)) == (
        524288, 131072, 32768, 8192)
    assert get_dds_metadata(_luminance_header(256, 64, 9, 8)) == (
        16384, 4096, 1024, 256)
    # Non-streamable (4 mips): whole surface, 64 + 16 + 4 + 1 bytes.
    assert get_dds_metadata(_luminance_header(8, 8, 4, 8)) == (85, 85, 0, 0)
