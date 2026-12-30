"""The runtime route serves every texture CDUMM prepared as a plain DDS (#458).

A sandbox run of PR #519 on game 2.06.1 found a loose-file texture mod
(``files/0012/ui/texture/cd_worldmap_*.dds``) served with its raw pixel data
but a header, and a staged ``0.pathc`` record, saying the first mip was LZ4
of 758 bytes: ``m=(758, 131072, 0, 0)``. The import repacks the texture as a
Pearl Abyss partial payload and stores the entry decompressed, so the sizes
in the header were stale. A texture-mod folder took the other path and was
served as the LZ4 payload itself.

The Step D live run that worked in game served the mod's own uncompressed
DDS with ``dwReserved1[0..3]`` zero and a staged record of
``m=(0, 0, 0, 0)``. These tests hold both layouts to that form: the served
bytes are the mod's file, the served header's ``[0x20:0x30]`` is zero, and
the staged record and template agree with the served header. A texture
shorter than its own header is refused, never served.
"""
from __future__ import annotations

import os
import struct

import pytest

from cdumm.archive.overlay_builder import (
    _build_dds_partial_payload,
    build_overlay,
    dds_plain_layout,
)
from cdumm.archive.pathc_handler import (
    create_dds_record_from_bytes,
    get_path_hash,
    read_pathc,
)
from cdumm.archive.paz_parse import PazEntry
from cdumm.archive.paz_repack import repack_entry_bytes
from cdumm.engine import runtime_apply as ra
from cdumm.engine.json_patch_handler import decompress_entry

from .test_runtime_apply import (
    _add_entr_mod,
    _add_standalone_paz_mod,
    _build_nested_pamt,
    _make_signed_game,
    _run_apply,
)

MFIELD = slice(0x20, 0x30)


def _dds(width: int, height: int, *, fourcc: bytes = b"DXT1", mips: int = 1,
         dxgi: int | None = None, pixels: bytes | None = None,
         seed: int = 0, array_size: int = 1, cube: bool = False,
         depth: int = 0) -> bytes:
    """A plain uncompressed DDS. Default pixels repeat one 4x4 block so the
    first mip compresses well, like the checkerboard in the sandbox run."""
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    flags = 0x000A_1007 | (0x800000 if depth > 1 else 0)
    struct.pack_into("<I", hdr, 8, flags)
    struct.pack_into("<I", hdr, 12, height)
    struct.pack_into("<I", hdr, 16, width)
    struct.pack_into("<I", hdr, 24, depth)
    struct.pack_into("<I", hdr, 28, mips)
    struct.pack_into("<I", hdr, 76, 32)
    struct.pack_into("<I", hdr, 80, 0x4)
    hdr[84:88] = b"DX10" if dxgi is not None else fourcc
    caps2 = (0xFE00 if cube else 0) | (0x200000 if depth > 1 else 0)
    struct.pack_into("<I", hdr, 112, caps2)
    ext = b""
    if dxgi is not None:
        ext = struct.pack("<5I", dxgi, 3, 0, array_size, 0)
    if pixels is None:
        total = dds_plain_layout(bytes(hdr) + ext)[2] - len(hdr) - len(ext)
        block = 8 if (dxgi is None and fourcc == b"DXT1") else 16
        unit = bytes((seed + i * 37) & 0xFF for i in range(block))
        pixels = (unit * (total // block + 1))[:total]
    return bytes(hdr) + ext + pixels


def _hs(dds: bytes) -> int:
    return 148 if dds[84:88] == b"DX10" else 128


def _overlay_form(plain: bytes) -> bytes:
    """The PA payload as overlay_builder stores it: zero-padded to the plain
    file's size."""
    partial, _m = _build_dds_partial_payload(plain)
    buf = bytearray(max(len(plain), len(partial)))
    buf[:len(partial)] = partial
    return bytes(buf)


def _entr_form(plain: bytes, game_path: str) -> bytes:
    """What a loose-file texture import stores in its ENTR delta: the mod
    file repacked as a PA payload (paz_repack), then decompressed again."""
    entry = PazEntry(path=game_path, paz_file="", offset=0,
                     comp_size=len(plain), orig_size=len(plain),
                     flags=1 << 16, paz_index=0)
    payload, comp, orig = repack_entry_bytes(plain, entry, allow_size_change=True)
    stored = PazEntry(path=game_path, paz_file="", offset=0, comp_size=comp,
                      orig_size=orig, flags=1 << 16, paz_index=0)
    return decompress_entry(payload, stored)


def _assert_plain(served: bytes, plain: bytes) -> None:
    """The served texture is the mod's own file, header included."""
    assert served[MFIELD] == bytes(16)
    assert len(served) == len(plain)
    assert served == plain


# ── runtime_plain_dds on its own ─────────────────────────────────────


CASES = {
    "dxt1_256_1mip": {"width": 256, "height": 256},
    "dxt5_64_3mips": {"width": 64, "height": 64, "fourcc": b"DXT5", "mips": 3},
    "dxt5_128_4mips": {"width": 128, "height": 128, "fourcc": b"DXT5",
                       "mips": 4},
    "bc7_dx10_64_1mip": {"width": 64, "height": 64, "dxgi": 98},
    "bc7_dx10_128_4mips": {"width": 128, "height": 128, "dxgi": 98, "mips": 4},
}

# Several slices per mip: the padding check has to count all of them.
SLICED = {
    "bc7_array2_64_1mip": {"width": 64, "height": 64, "dxgi": 98,
                           "array_size": 2},
    "bc7_array6_64_7mips": {"width": 64, "height": 64, "dxgi": 98, "mips": 7,
                            "array_size": 6},
    "dxt1_cube_64_3mips": {"width": 64, "height": 64, "mips": 3, "cube": True},
    "dxt5_volume_32x4_2mips": {"width": 32, "height": 32, "fourcc": b"DXT5",
                               "mips": 2, "depth": 4},
}


@pytest.mark.parametrize("name", sorted(CASES) + sorted(SLICED))
def test_overlay_payload_decodes_to_the_plain_dds(name):
    plain = _dds(**{**CASES, **SLICED}[name])
    assert len(plain) == dds_plain_layout(plain)[2]
    payload = _overlay_form(plain)
    m = struct.unpack_from("<4I", payload, 0x20)
    assert 0 < m[0] < m[1]  # first mip really is LZ4 in this payload
    _assert_plain(ra.runtime_plain_dds(payload), plain)


@pytest.mark.parametrize("name", sorted(CASES))
def test_unpadded_payload_decodes_to_the_plain_dds(name):
    plain = _dds(**CASES[name])
    partial, _m = _build_dds_partial_payload(plain)
    assert len(partial) < len(plain)
    _assert_plain(ra.runtime_plain_dds(partial), plain)


@pytest.mark.parametrize("name", sorted(CASES))
def test_entr_body_keeps_every_mip_and_drops_stale_sizes(name):
    plain = _dds(**CASES[name])
    content = _entr_form(plain, "ui/texture/x.dds")
    hs = _hs(plain)
    # The import now keeps every mip (it used to keep only the first).
    assert len(content) == len(plain)
    assert content[hs:] == plain[hs:]
    if content[84:88] != b"DX10":
        # The loose-file import's stale header: LZ4 sizes over raw pixels.
        assert struct.unpack_from("<I", content, 0x20)[0] < len(plain) - hs
    _assert_plain(ra.runtime_plain_dds(content), plain)


def test_decompress_entry_keeps_the_mips_after_an_lz4_first_mip():
    # 64x64 DXT5, 3 mips: 4,096 + 1,024 + 256 bytes after the header.
    plain = _dds(64, 64, fourcc=b"DXT5", mips=3)
    assert len(plain) == 128 + 5376
    content = _entr_form(plain, "ui/texture/x.dds")
    assert len(content) == len(plain)
    assert content[128:] == plain[128:]


def test_entr_body_truncated_by_an_older_import_is_refused():
    # What CDUMM's import stored before the decompress_entry fix: the header
    # and the first mip only. Serving it would let the game read the three
    # later mips past the end of the file.
    plain = _dds(128, 128, fourcc=b"DXT5", mips=4)
    full = _entr_form(plain, "ui/texture/x.dds")
    truncated = full[:128 + 128 * 128]
    with pytest.raises(ValueError, match="header describes"):
        ra.runtime_plain_dds(truncated)


def test_raw_first_mip_and_multichunk_payloads_only_lose_their_sizes():
    noise = os.urandom(64 * 64)  # BC7 64x64 first mip that will not compress
    raw_first = _dds(64, 64, dxgi=98, pixels=noise)
    payload = _overlay_form(raw_first)
    m = struct.unpack_from("<4I", payload, 0x20)
    assert m[0] == m[1] == 4096
    _assert_plain(ra.runtime_plain_dds(payload), raw_first)

    multichunk = _dds(64, 64, fourcc=b"DXT1", mips=7)
    payload = _overlay_form(multichunk)
    m = struct.unpack_from("<4I", payload, 0x20)
    assert m[0] > m[1]  # per-mip raw sizes
    _assert_plain(ra.runtime_plain_dds(payload), multichunk)


def test_repack_header_edits_are_undone():
    # The repack forces depth 0 -> 1 and writes a format tag at offset 124.
    # The served file goes back to the mod's values, as Step D served them.
    plain = _dds(256, 256)
    for body in (_overlay_form(plain), _entr_form(plain, "ui/texture/x.dds")):
        assert struct.unpack_from("<I", body, 24)[0] == 1
        served = ra.runtime_plain_dds(body)
        assert struct.unpack_from("<I", served, 24)[0] == 0
        assert served[124:128] == bytes(4)
    # A real volume texture keeps its depth.
    volume = _dds(32, 32, fourcc=b"DXT5", mips=2, depth=4)
    served = ra.runtime_plain_dds(_overlay_form(volume))
    assert struct.unpack_from("<I", served, 24)[0] == 4


def test_plain_textures_are_untouched_and_encoder_tags_are_zeroed():
    plain = _dds(64, 64)
    assert ra.runtime_plain_dds(plain) is plain
    tagged = bytearray(plain)
    tagged[0x20:0x28] = b"GIMP-DDS"
    served = ra.runtime_plain_dds(bytes(tagged))
    assert served == plain  # header now agrees with the record's m=0
    assert ra._extract_dds_reserved_m(served) == (0, 0, 0, 0)


def test_payload_whose_sizes_do_not_fit_its_header_is_refused():
    from cdumm.archive.paz_crypto import lz4_compress

    plain = _dds(256, 256)  # DXT1 256x256: first mip is 32768 bytes
    payload = bytearray(_overlay_form(plain))
    body = lz4_compress(bytes(65536))  # an LZ4 first mip of the wrong size
    struct.pack_into("<2I", payload, 0x20, len(body), 65536)
    payload[128:128 + len(body)] = body
    with pytest.raises(ValueError, match="do not match"):
        ra.runtime_plain_dds(bytes(payload))


def test_payloads_cdumm_did_not_make_are_served_as_they_are():
    # An RGBA texture (no BC layout) carrying PA sizes, and a BC texture
    # whose sizes match no CDUMM layout: neither is claimed plain. They are
    # served unchanged, so the record takes the same m as the header.
    rgba = bytearray(_dds(16, 16))
    rgba[84:88] = bytes(4)
    struct.pack_into("<I", rgba, 80, 0x41)
    struct.pack_into("<I", rgba, 88, 32)
    struct.pack_into("<4I", rgba, 0x20, 100, 1024, 0, 0)
    odd = bytearray(_dds(256, 256))
    struct.pack_into("<4I", odd, 0x20, 9000, 7000, 5, 0)
    for body in (bytes(rgba), bytes(odd)):
        served = ra.runtime_plain_dds(body)
        assert served is body
        assert ra._extract_dds_reserved_m(served) == struct.unpack_from(
            "<4I", served, 0x20)


# ── Through ApplyWorker: both mod layouts ────────────────────────────


def _staged(game, game_path: str):
    pf = read_pathc(ra.staged_pathc_path(game))
    me = pf.map_entries[pf.key_hashes.index(get_path_hash("/" + game_path))]
    return (me.m1, me.m2, me.m3, me.m4), pf.dds_records[me.selector & 0xFFFF]


def _assert_record_matches(game, game_path: str, served: bytes) -> None:
    m, template = _staged(game, game_path)
    assert m == (0, 0, 0, 0)
    assert struct.unpack_from("<4I", served, 0x20) == m
    assert template == create_dds_record_from_bytes(served, len(template))


def test_loose_file_texture_mod_serves_a_self_consistent_plain_dds(tmp_path):
    """files/NNNN/... layout: imported as an ENTR delta."""
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    game_path = "character/texture/hero_albedo.dds"
    plain = _dds(128, 128, fourcc=b"DXT5", mips=4)
    content = _entr_form(plain, game_path)
    _add_entr_mod(env["db_path"], env["deltas"], "checker",
                  file_path="0012/0.paz", pamt_dir="0012",
                  entry_path="character/hero_albedo.dds", content=content)

    ok, errors, _ = _run_apply(env)
    assert ok, errors
    served = (ra.files_dir(env["game"]) / game_path).read_bytes()
    _assert_plain(served, plain)
    _assert_record_matches(env["game"], game_path, served)


def test_texture_mod_folder_serves_a_self_consistent_plain_dds(tmp_path):
    """<folder>/<Name>/ui/texture layout: imported as a standalone PAZ built
    by the overlay builder, whose DDS entry is the LZ4 partial payload."""
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    game_path = "character/texture/refit_chest_d.dds"
    plain = _dds(128, 128, fourcc=b"DXT5", mips=4)
    paz_bytes, pamt_bytes, _ = build_overlay(
        [(plain, {"entry_path": game_path, "pamt_dir": "0041",
                  "compression_type": 1})],
        game_dir=env["game"],
        vanilla_pathc_path=env["game"] / "meta" / "0.pathc",
    )
    _add_standalone_paz_mod(env["db_path"], env["deltas"], "checker_tex",
                            dir_name="0041", pamt_bytes=pamt_bytes,
                            paz_bytes=paz_bytes)

    ok, errors, _ = _run_apply(env)
    assert ok, errors
    served = (ra.files_dir(env["game"]) / game_path).read_bytes()
    _assert_plain(served, plain)
    _assert_record_matches(env["game"], game_path, served)


def test_a_losing_mods_bad_texture_does_not_block_the_apply(tmp_path):
    """Only the texture that is served is checked: a lower-priority mod's
    truncated copy of the same path loses and is never looked at."""
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    game_path = "character/texture/shared_d.dds"
    plain = _dds(128, 128, fourcc=b"DXT5", mips=4)
    paz_bytes, pamt_bytes, _ = build_overlay(
        [(plain, {"entry_path": game_path, "pamt_dir": "0041",
                  "compression_type": 1})],
        game_dir=env["game"],
        vanilla_pathc_path=env["game"] / "meta" / "0.pathc",
    )
    _add_standalone_paz_mod(env["db_path"], env["deltas"], "winner",
                            dir_name="0041", pamt_bytes=pamt_bytes,
                            paz_bytes=paz_bytes, priority=1)
    truncated = _entr_form(plain, game_path)[:128 + 128 * 128]
    pamt_lo, paz_lo = _build_nested_pamt([(game_path, truncated)],
                                         compress=False, encrypt_entries=False)
    _add_standalone_paz_mod(env["db_path"], env["deltas"], "loser",
                            dir_name="0042", pamt_bytes=pamt_lo,
                            paz_bytes=paz_lo, priority=5)

    ok, errors, _ = _run_apply(env)
    assert ok, errors
    served = (ra.files_dir(env["game"]) / game_path).read_bytes()
    _assert_plain(served, plain)

    # Swap the priorities: the truncated copy would win, so it is left out
    # by name and the good one served.
    env2 = _make_signed_game(tmp_path / "b", include_pathc=True,
                             install_binaries=True)
    _add_standalone_paz_mod(env2["db_path"], env2["deltas"], "winner",
                            dir_name="0041", pamt_bytes=pamt_bytes,
                            paz_bytes=paz_bytes, priority=5)
    _add_standalone_paz_mod(env2["db_path"], env2["deltas"], "loser",
                            dir_name="0042", pamt_bytes=pamt_lo,
                            paz_bytes=paz_lo, priority=1)
    ok, errors, warnings = _run_apply(env2)
    assert ok, errors
    (msg,) = warnings
    assert game_path in msg and "'loser'" in msg and ra.WHY_TEXTURE in msg
    _assert_plain(
        (ra.files_dir(env2["game"]) / game_path).read_bytes(), plain)
