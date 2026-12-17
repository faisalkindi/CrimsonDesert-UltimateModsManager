"""A DDS shorter than its own header describes is refused, never served.

The runtime route served a plain (uncompressed) DDS as is once its
``dwReserved1`` sizes were zero, without checking the file held what the
header promised: a 200-byte file whose header described a 128x128 RGBA8
texture with every mip (87,508 bytes) was served, and the game would read
past its end. The import side packed such a file into a texture overlay the
same way. A texture carrying plausible Pearl Abyss sizes in ``dwReserved1``
was served as is with no check at all, so the same 200-byte file with junk
there was served too. And the first import-side fix dropped a short texture
quietly, so a texture pack imported "successfully" without it.

The expected sizes below are worked out by hand from the DDS layout (header,
then every mip of every array slice / cube face / volume slice, rows packed),
not taken from the function under test.
"""
from __future__ import annotations

import struct
import zipfile

import pytest

from cdumm.archive.overlay_builder import dds_plain_layout
from cdumm.archive.pathc_handler import (
    dds_expected_size,
    dds_payload_min_size,
    dds_truncation_reason,
)
from cdumm.engine import runtime_apply as ra
from cdumm.engine.import_handler import import_from_folder, import_from_zip
from cdumm.engine.texture_mod_handler import (
    TruncatedTextureError,
    build_texture_overlay,
)

from .test_runtime_apply import (
    _add_standalone_paz_mod,
    _build_nested_pamt,
    _make_signed_game,
    _run_apply,
)
from .test_texture_import_keeps_vfs_root import (
    UI_ICON,
    _make_game,
    _write,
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


# ── Pearl Abyss payloads (dwReserved1 sizes kept) ────────────────────


def _with_m(data: bytes, m: tuple[int, int, int, int]) -> bytes:
    out = bytearray(data)
    struct.pack_into("<4I", out, 0x20, *m)
    return bytes(out)


def test_payload_size_matches_a_vanilla_shaped_payload():
    """0000/object/01_nature/cliff/cd_sea/...impostor_color.dds of the 2.07
    install: DXT1 1024x1024, 11 mips (128 + 699,064 plain), stored as 277,740
    bytes with m = (102836, 131072, 32768, 8192): the first mip LZ4'd to
    102,836 bytes, mips 1-3 plain, the rest plain."""
    header = _header(1024, 1024, mips=11, fourcc=b"DXT1")
    assert dds_expected_size(header) == 128 + 699064
    m = (102836, 131072, 32768, 8192)
    # 699192 - (524288 + 131072 + 32768 + 8192) + (102836 + 131072 +
    # 32768 + 8192) = 277740
    assert dds_payload_min_size(_with_m(header, m), m) == 277740
    body = _with_m(header, m) + bytes(277740 - 128)
    assert dds_truncation_reason(body, m) is None
    reason = dds_truncation_reason(body[:-1], m)
    assert reason and "holds 277739 bytes" in reason
    assert "describes 277740" in reason


def test_payload_size_of_a_whole_surface_payload():
    """0000/object/texture/__envmap.dds shape: a cube whose m1 == m2 ==
    every byte past the header, stored plain: DXT5 128x64 cube, one mip,
    8192 x 6 = 49152."""
    header = _header(128, 64, fourcc=b"DXT5", caps2=0x200 | 0xFC00)
    m = (49152, 49152, 0, 0)
    assert dds_payload_min_size(_with_m(header, m), m) == 128 + 49152


def test_payload_sizes_no_layout_explains_still_need_the_first_chunk():
    header = _header(64, 64, fourcc=b"DXT1")  # one mip of 2048
    m = (3000, 5000, 0, 0)  # bigger than the mip: no known layout
    assert dds_payload_min_size(_with_m(header, m), m) == 128 + 3000


def test_runtime_refuses_the_200_byte_texture_with_pa_sizes(tmp_path):
    """The reviewer's bypass: the reported 200-byte RGBA8 file with
    dwReserved1 = (150, 16, 0, 0), which reads as Pearl Abyss sizes, so it
    was served as is. Its first four mips stored in 150 + 16 + 0 + 0 bytes
    still leave 87508 - 87040 + 166 = 634 bytes to hold."""
    env = _make_signed_game(tmp_path, include_pathc=True,
                            install_binaries=True)
    game_path = "ui/texture/short_pa.dds"
    header, size = CASES["rgba8_128_8mips"]
    m = (150, 16, 0, 0)
    body = _with_m(_full(header, size)[:200], m)
    assert ra._extract_dds_reserved_m(body) == m
    _add_plain_texture_mod(env, "shortpa", game_path, body)

    ok, errors, _ = _run_apply(env)
    assert not ok
    joined = "\n".join(errors)
    assert game_path in joined and "shortpa" in joined
    assert "holds 200 bytes" in joined and "describes 634" in joined
    assert not (ra.files_dir(env["game"]) / game_path).exists()


@pytest.mark.parametrize("cut", [0, 1])
def test_runtime_pa_payload_served_whole_refused_short(tmp_path, cut):
    """RGBA8 128x128 x 8 mips whose first mip is stored in 150 bytes and
    mips 1-3 plain: 87508 - 65536 + 150 = 22122 bytes, served as is when
    whole, refused one byte short."""
    env = _make_signed_game(tmp_path, include_pathc=True,
                            install_binaries=True)
    game_path = "ui/texture/pa_rgba.dds"
    header, _size = CASES["rgba8_128_8mips"]
    m = (150, 16384, 4096, 1024)
    body = _with_m(_full(header, 22122), m)[:22122 - cut]
    _add_plain_texture_mod(env, "pa", game_path, body)

    ok, errors, _ = _run_apply(env)
    served = ra.files_dir(env["game"]) / game_path
    if cut:
        assert not ok
        assert "describes 22122" in "\n".join(errors)
        assert not served.exists()
    else:
        assert ok, errors
        assert served.read_bytes() == body


# ── Import side (texture overlay) ─────────────────────────────────────


GOOD = "ui/texture/icon/good.dds"
SHORT = "ui/texture/icon/short.dds"


def test_texture_overlay_refuses_a_mod_with_a_truncated_dds(tmp_path):
    """One short texture refuses the whole overlay, naming it, instead of
    packing the mod without it; nothing is written."""
    game, db, _snap, _deltas = _make_game(tmp_path)
    db.close()
    header, size = CASES["bc7_dx10_128x64_4mips"]
    src = tmp_path / "src"
    src.mkdir()
    (src / "good.dds").write_bytes(_full(header, size))
    (src / "short.dds").write_bytes(_full(header, size)[:-1])

    work = tmp_path / "work"
    with pytest.raises(TruncatedTextureError) as exc:
        build_texture_overlay(
            [(GOOD, src / "good.dds"), (SHORT, src / "short.dds")], game,
            work)
    assert len(exc.value.reasons) == 1
    assert exc.value.reasons[0].startswith(SHORT + ": truncated texture")
    assert f"holds {size - 1} bytes" in str(exc.value)
    assert GOOD not in str(exc.value)
    assert not list(work.glob("[0-9][0-9][0-9][0-9]/0.pamt"))
    assert not (work / "meta" / "0.pathc").exists()


def test_texture_overlay_of_only_truncated_dds_is_refused(tmp_path):
    game, db, _snap, _deltas = _make_game(tmp_path)
    db.close()
    header, _size = CASES["bc1_256_9mips"]
    src = tmp_path / "src"
    src.mkdir()
    (src / "short.dds").write_bytes(header)
    with pytest.raises(TruncatedTextureError):
        build_texture_overlay([(SHORT, src / "short.dds")], game,
                              tmp_path / "work")


def _mod_rows(db) -> int:
    return db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()[0]


@pytest.mark.parametrize("kind", ["folder", "zip"])
def test_texture_pack_with_a_short_dds_fails_its_import(tmp_path, kind):
    """End to end: the pack's import fails with an error naming the short
    texture, and no mod is added (the bug: it imported without it)."""
    game, db, snap, deltas = _make_game(tmp_path)
    header, size = CASES["bc7_dx10_128x64_4mips"]
    short_path = "ui/texture/icon/short.dds"
    try:
        if kind == "folder":
            mod = tmp_path / "src" / "Icons"
            _write(mod / UI_ICON, _full(header, size))
            _write(mod / short_path, _full(header, size)[:-1])
            res = import_from_folder(mod, game, db, snap, deltas)
        else:
            zp = tmp_path / "src" / "Icons.zip"
            zp.parent.mkdir(parents=True)
            with zipfile.ZipFile(zp, "w") as zf:
                zf.writestr(UI_ICON, _full(header, size))
                zf.writestr(short_path, _full(header, size)[:-1])
            res = import_from_zip(zp, game, db, snap, deltas)
        mods = _mod_rows(db)
    finally:
        db.close()
    assert res is not None and res.error
    assert short_path in res.error
    assert f"holds {size - 1} bytes" in res.error
    assert UI_ICON not in res.error
    assert mods == 0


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


def test_cb_mod_with_a_short_new_dds_is_refused_not_raised(tmp_path, caplog):
    """A Crimson Browser mod's new DDS goes through the same overlay: the
    conversion is refused (None, so the import aborts as for any overlay
    failure) with the per-file reason in the log, and does not raise."""
    from unittest.mock import patch

    from cdumm.archive.paz_parse import PazEntry
    from cdumm.engine.crimson_browser_handler import convert_to_paz_mod

    rel = "ui/texture/image/customizeimage/new_short.dds"
    mod = tmp_path / "CB Mod"
    header, _size = CASES["bc1_256_9mips"]
    _write(mod / "files" / "0012" / rel, header)
    game_dir = tmp_path / "game"
    _write(game_dir / "0012" / "0.pamt", b"PAMT")
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    other = PazEntry(path="ui/other.dds",
                     paz_file=str(game_dir / "0012" / "0.paz"), offset=0,
                     comp_size=16, orig_size=16, flags=0, paz_index=0)

    with patch("cdumm.engine.crimson_browser_handler.parse_pamt",
               return_value=[other]), caplog.at_level("ERROR"):
        result = convert_to_paz_mod(
            {"_base_dir": mod, "files_dir": "files", "id": "cb-short"},
            game_dir, work_dir)
    assert result is None
    assert rel in caplog.text and "truncated texture" in caplog.text

