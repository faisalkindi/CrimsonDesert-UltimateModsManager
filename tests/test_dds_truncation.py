"""A DDS shorter than its own header describes is refused, never served.

The runtime route served a plain (uncompressed) DDS as is once its
``dwReserved1`` sizes were zero, without checking the file held what the
header promised: a 200-byte file whose header described a 128x128 RGBA8
texture with every mip (87,508 bytes) was served, and the game would read
past its end. The import side packed such a file into a texture overlay the
same way.

The expected sizes below are worked out by hand from the DDS layout (header,
then every mip of every array slice / cube face / volume slice, rows packed),
not taken from the function under test.
"""
from __future__ import annotations

import struct

import pytest

from cdumm.archive.overlay_builder import dds_plain_layout
from cdumm.archive.pathc_handler import (
    dds_expected_size,
    dds_truncation_reason,
    read_pathc,
)
from cdumm.engine import runtime_apply as ra
from cdumm.engine.texture_mod_handler import build_texture_overlay

from .test_runtime_apply import (
    _add_standalone_paz_mod,
    _build_nested_pamt,
    _make_signed_game,
    _run_apply,
)
from .test_texture_import_keeps_vfs_root import (
    _make_game,
    _map_entry,
    _pamt_paths,
)

DDPF_ALPHAPIXELS = 0x1
DDPF_FOURCC = 0x4
DDPF_RGB = 0x40


def _header(width: int, height: int, *, mips: int = 1, fourcc: bytes = b"",
            rgb_bits: int = 0, dxgi: int | None = None, dim: int = 3,
            misc: int = 0, array_size: int = 1, caps2: int = 0,
            depth: int = 0) -> bytes:
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x000A_1007)
    struct.pack_into("<I", hdr, 12, height)
    struct.pack_into("<I", hdr, 16, width)
    struct.pack_into("<I", hdr, 24, depth)
    struct.pack_into("<I", hdr, 28, mips)
    struct.pack_into("<I", hdr, 76, 32)
    if dxgi is not None:
        struct.pack_into("<I", hdr, 80, DDPF_FOURCC)
        hdr[84:88] = b"DX10"
    elif fourcc:
        struct.pack_into("<I", hdr, 80, DDPF_FOURCC)
        hdr[84:88] = fourcc
    else:
        struct.pack_into("<I", hdr, 80, DDPF_RGB | DDPF_ALPHAPIXELS)
        struct.pack_into("<I", hdr, 88, rgb_bits)
        struct.pack_into("<4I", hdr, 92, 0xFF0000, 0xFF00, 0xFF, 0xFF000000)
    struct.pack_into("<I", hdr, 112, caps2)
    ext = b""
    if dxgi is not None:
        ext = struct.pack("<5I", dxgi, dim, misc, array_size, 0)
    return bytes(hdr) + ext


def _full(header: bytes, size: int) -> bytes:
    body = bytes((i * 37) & 0xFF for i in range(size - len(header)))
    return header + body


# name -> (header, total file size worked out by hand)
CASES = {
    # 64x64 / 32 / 16 / 8 / 4 / 2 / 1 blocks... of 8 bytes:
    # 32768 + 8192 + 2048 + 512 + 128 + 32 + 8 + 8 + 8 = 43704
    "bc1_256_9mips": (_header(256, 256, mips=9, fourcc=b"DXT1"),
                      128 + 43704),
    # 32x16, 16x8, 8x4, 4x2 blocks of 16 bytes: 8192 + 2048 + 512 + 128
    "bc7_dx10_128x64_4mips": (_header(128, 64, mips=4, dxgi=98),
                              148 + 10880),
    # 128x128x4 + 64x64x4 + ... + 1x1x4 = 87380 (the reported ~87 KB case)
    "rgba8_128_8mips": (_header(128, 128, mips=8, rgb_bits=32),
                        128 + 87380),
    # Non-power-of-two DXGI R8G8B8A8_UNORM: 100x50, 50x25, 25x12 (x4 bytes)
    "rgba8_dx10_100x50_3mips": (_header(100, 50, mips=3, dxgi=28),
                                148 + 20000 + 5000 + 1200),
    # Legacy cube map, all six faces: (2048 + 512 + 128) x 6
    "bc1_cube_64_3mips": (_header(64, 64, mips=3, fourcc=b"DXT1",
                                  caps2=0x200 | 0xFC00),
                          128 + 2688 * 6),
    # DX10 cube array: 8x8 blocks x 16 bytes x 6 faces x 2 cubes
    "bc7_dx10_cube_array2_32": (_header(32, 32, dxgi=98, misc=0x4,
                                        array_size=2),
                                148 + 1024 * 6 * 2),
    # DX10 array of 6: (4096 + 1024 + 256 + 64 + 16 + 16 + 16) x 6
    "bc7_dx10_array6_64_7mips": (_header(64, 64, mips=7, dxgi=98,
                                         array_size=6),
                                 148 + 5488 * 6),
    # Volume 32x32x4: 1024 x 4 slices, then 256 x 2 slices
    "dxt5_volume_32x4_2mips": (_header(32, 32, mips=2, fourcc=b"DXT5",
                                       caps2=0x200000, depth=4),
                               128 + 4096 + 512),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_expected_size_matches_the_hand_count(name):
    header, size = CASES[name]
    assert dds_expected_size(header) == size
    full = _full(header, size)
    assert dds_expected_size(full) == size
    assert dds_truncation_reason(full) is None


@pytest.mark.parametrize("name", [n for n in sorted(CASES)
                                  if dds_plain_layout(CASES[n][0])])
def test_expected_size_agrees_with_the_overlay_layout(name):
    """For block-compressed formats the overlay builder's own layout gives
    the same size (a second, independent count)."""
    header, size = CASES[name]
    assert dds_plain_layout(_full(header, size))[2] == size


@pytest.mark.parametrize("name", sorted(CASES))
def test_one_byte_short_is_truncated(name):
    header, size = CASES[name]
    short = _full(header, size)[:-1]
    reason = dds_truncation_reason(short)
    assert reason is not None
    assert f"holds {size - 1} bytes" in reason and f"describes {size}" in reason


@pytest.mark.parametrize("name", sorted(CASES))
def test_header_only_is_truncated(name):
    header, _size = CASES[name]
    assert dds_truncation_reason(header) is not None


@pytest.mark.parametrize("name", sorted(CASES))
def test_padded_file_is_fine(name):
    header, size = CASES[name]
    assert dds_truncation_reason(_full(header, size) + bytes(4096)) is None
    assert dds_truncation_reason(_full(header, size + 17)) is None


@pytest.mark.parametrize("header", [
    _header(64, 64, fourcc=b"YUY2"),          # packed 2x1, unknown here
    _header(64, 64, dxgi=68),                 # R8G8_B8G8, packed 2x1
    _header(64, 64, dxgi=999),                # unknown DXGI
    b"DDS " + bytes(124),                     # no pixel format at all
    b"NOTADDS" + bytes(200),
    _header(64, 64, dxgi=98)[:140],           # DX10 header cut short
])
def test_formats_it_cannot_size_are_not_called_truncated(header):
    assert dds_expected_size(header) is None
    assert dds_truncation_reason(header) is None


# ── Runtime route ────────────────────────────────────────────────────


def _add_plain_texture_mod(env: dict, name: str, game_path: str,
                           body: bytes, dir_name: str = "0041",
                           priority: int = 1) -> None:
    pamt, paz = _build_nested_pamt([(game_path, body)], compress=False,
                                   encrypt_entries=False)
    _add_standalone_paz_mod(env["db_path"], env["deltas"], name,
                            dir_name=dir_name, pamt_bytes=pamt,
                            paz_bytes=paz, priority=priority)


def test_runtime_refuses_the_reported_200_byte_rgba8_texture(tmp_path):
    env = _make_signed_game(tmp_path, include_pathc=True,
                            install_binaries=True)
    game_path = "ui/texture/short_rgba.dds"
    header, size = CASES["rgba8_128_8mips"]
    body = _full(header, size)[:200]
    _add_plain_texture_mod(env, "shorty", game_path, body)

    ok, errors, _ = _run_apply(env)
    assert not ok
    joined = "\n".join(errors)
    assert game_path in joined and "shorty" in joined
    assert "truncated texture" in joined
    assert "holds 200 bytes" in joined and f"describes {size}" in joined
    assert not (ra.files_dir(env["game"]) / game_path).exists()


@pytest.mark.parametrize("name", ["rgba8_128_8mips", "bc1_256_9mips",
                                  "bc7_dx10_array6_64_7mips"])
def test_runtime_refuses_a_plain_texture_one_byte_short(tmp_path, name):
    env = _make_signed_game(tmp_path, include_pathc=True,
                            install_binaries=True)
    game_path = "ui/texture/one_short.dds"
    header, size = CASES[name]
    _add_plain_texture_mod(env, "oneshort", game_path,
                           _full(header, size)[:-1])

    ok, errors, _ = _run_apply(env)
    assert not ok
    joined = "\n".join(errors)
    assert game_path in joined and "truncated texture" in joined
    assert not (ra.files_dir(env["game"]) / game_path).exists()


@pytest.mark.parametrize("extra", [0, 256])
def test_runtime_serves_a_whole_or_padded_plain_texture(tmp_path, extra):
    env = _make_signed_game(tmp_path, include_pathc=True,
                            install_binaries=True)
    game_path = "ui/texture/whole_rgba.dds"
    header, size = CASES["rgba8_128_8mips"]
    body = _full(header, size) + bytes(extra)
    _add_plain_texture_mod(env, "whole", game_path, body)

    ok, errors, _ = _run_apply(env)
    assert ok, errors
    served = (ra.files_dir(env["game"]) / game_path).read_bytes()
    assert served == body


# ── Import side (texture overlay) ─────────────────────────────────────


GOOD = "ui/texture/icon/good.dds"
SHORT = "ui/texture/icon/short.dds"


def test_texture_overlay_skips_a_truncated_dds(tmp_path):
    game, db, _snap, _deltas = _make_game(tmp_path)
    db.close()
    header, size = CASES["bc7_dx10_128x64_4mips"]
    src = tmp_path / "src"
    src.mkdir()
    (src / "good.dds").write_bytes(_full(header, size))
    (src / "short.dds").write_bytes(_full(header, size)[:-1])

    work = tmp_path / "work"
    result = build_texture_overlay(
        [(GOOD, src / "good.dds"), (SHORT, src / "short.dds")], game, work)
    assert result is not None
    _target, registered = result
    assert registered == 1
    pamts = list(work.glob("[0-9][0-9][0-9][0-9]/0.pamt"))
    assert len(pamts) == 1
    paths = [p.lower() for p in _pamt_paths(pamts[0])]
    assert GOOD in paths and SHORT not in paths
    pathc = read_pathc(work / "meta" / "0.pathc")
    assert _map_entry(pathc, GOOD) is not None
    assert _map_entry(pathc, SHORT) is None


def test_texture_overlay_of_only_truncated_dds_fails(tmp_path):
    game, db, _snap, _deltas = _make_game(tmp_path)
    db.close()
    header, _size = CASES["bc1_256_9mips"]
    src = tmp_path / "src"
    src.mkdir()
    (src / "short.dds").write_bytes(header)
    assert build_texture_overlay([(SHORT, src / "short.dds")], game,
                                 tmp_path / "work") is None


def test_texture_overlay_keeps_a_padded_dds(tmp_path):
    game, db, _snap, _deltas = _make_game(tmp_path)
    db.close()
    header, size = CASES["bc1_256_9mips"]
    src = tmp_path / "src"
    src.mkdir()
    (src / "good.dds").write_bytes(_full(header, size) + bytes(64))
    result = build_texture_overlay([(GOOD, src / "good.dds")], game,
                                   tmp_path / "work")
    assert result is not None and result[1] == 1
