"""The runtime route serves every texture as a plain uncompressed DDS (#458).

A sandbox run of PR #519 on game 2.06.1 found a loose-file texture mod
(``files/0012/ui/texture/cd_worldmap_*.dds``) served with its raw pixel data
but a header, and a staged ``0.pathc`` record, saying the first mip was LZ4
of 758 bytes: ``m=(758, 131072, 0, 0)``. The import repacks the texture as a
Pearl Abyss partial payload and stores the entry decompressed, so the sizes
in the header were stale. A texture-mod folder took the other path and was
served as the LZ4 payload itself.

The Step D live run that worked in game served the raw uncompressed DDS
with ``dwReserved1[0..3]`` zero and a staged record of ``m=(0, 0, 0, 0)``.
These tests hold both layouts to that form: served bytes are the plain DDS,
the served header's ``[0x20:0x30]`` is zero, and the staged record agrees.
"""
from __future__ import annotations

import os
import struct

import pytest

from cdumm.archive.overlay_builder import _build_dds_partial_payload, build_overlay
from cdumm.archive.pathc_handler import get_path_hash, read_pathc
from cdumm.archive.paz_parse import PazEntry
from cdumm.archive.paz_repack import repack_entry_bytes
from cdumm.engine import runtime_apply as ra
from cdumm.engine.json_patch_handler import decompress_entry

from .test_runtime_apply import (
    _add_entr_mod,
    _add_standalone_paz_mod,
    _make_signed_game,
    _run_apply,
)

MFIELD = slice(0x20, 0x30)


def _dds(width: int, height: int, *, fourcc: bytes = b"DXT1", mips: int = 1,
         dxgi: int | None = None, pixels: bytes | None = None,
         seed: int = 0) -> bytes:
    """A plain uncompressed DDS. Default pixels repeat one 4x4 block so the
    first mip compresses well, like the checkerboard in the sandbox run."""
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x000A_1007)
    struct.pack_into("<I", hdr, 12, height)
    struct.pack_into("<I", hdr, 16, width)
    struct.pack_into("<I", hdr, 28, mips)
    struct.pack_into("<I", hdr, 76, 32)
    struct.pack_into("<I", hdr, 80, 0x4)
    hdr[84:88] = b"DX10" if dxgi is not None else fourcc
    ext = b""
    block = 16 if dxgi is not None else (8 if fourcc == b"DXT1" else 16)
    if dxgi is not None:
        ext = struct.pack("<5I", dxgi, 3, 0, 1, 0)
    if pixels is None:
        total = 0
        w, h = width, height
        for _ in range(mips):
            total += max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block
            w, h = max(1, w // 2), max(1, h // 2)
        unit = bytes((seed + i * 37) & 0xFF for i in range(block))
        pixels = (unit * (total // block + 1))[:total]
    return bytes(hdr) + ext + pixels


def _hs(dds: bytes) -> int:
    return 148 if dds[84:88] == b"DX10" else 128


def _overlay_form(plain: bytes) -> bytes:
    """The PA payload as overlay_builder stores it: zero-padded to the plain
    file's size."""
    partial, _m = _build_dds_partial_payload(plain)
    buf = bytearray(len(plain))
    buf[:min(len(partial), len(plain))] = partial[:len(plain)]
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
    hs = _hs(plain)
    assert served[MFIELD] == bytes(16)
    assert len(served) == len(plain)
    assert served[hs:] == plain[hs:]


# ── runtime_plain_dds on its own ─────────────────────────────────────


CASES = {
    "dxt1_256_1mip": dict(width=256, height=256),
    "dxt5_64_3mips": dict(width=64, height=64, fourcc=b"DXT5", mips=3),
    "bc7_dx10_64_1mip": dict(width=64, height=64, dxgi=98),
    "bc7_dx10_128_4mips": dict(width=128, height=128, dxgi=98, mips=4),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_overlay_payload_decodes_to_the_plain_dds(name):
    plain = _dds(**CASES[name])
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


@pytest.mark.parametrize("name", ["bc7_dx10_64_1mip", "dxt1_256_1mip"])
def test_entr_body_keeps_pixels_and_drops_stale_sizes(name):
    # Single-mip only: the import's repack -> decompress_entry chain drops
    # every mip after the first of a multi-mip LZ4 payload (a 64x64 DXT5
    # with 3 mips comes back 4224 bytes instead of 5504) on every route,
    # before the runtime route sees it. That is a separate import bug.
    plain = _dds(**CASES[name])
    content = _entr_form(plain, "ui/texture/x.dds")
    hs = _hs(plain)
    if content[84:88] != b"DX10":
        # The loose-file import's stale header: LZ4 sizes over raw pixels.
        assert struct.unpack_from("<I", content, 0x20)[0] < len(plain) - hs
        assert content[hs:] == plain[hs:]
    served = ra.runtime_plain_dds(content)
    _assert_plain(served, plain)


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


def test_plain_and_encoder_tagged_textures_are_untouched():
    plain = _dds(64, 64)
    assert ra.runtime_plain_dds(plain) is plain
    tagged = bytearray(plain)
    tagged[0x20:0x28] = b"GIMP-DDS"
    assert ra.runtime_plain_dds(bytes(tagged)) == bytes(tagged)


def test_payload_whose_sizes_do_not_fit_its_header_is_refused():
    from cdumm.archive.paz_crypto import lz4_compress

    plain = _dds(256, 256)  # DXT1 256x256: first mip is 32768 bytes
    payload = bytearray(_overlay_form(plain))
    body = lz4_compress(bytes(65536))  # an LZ4 first mip of the wrong size
    struct.pack_into("<2I", payload, 0x20, len(body), 65536)
    payload[128:128 + len(body)] = body
    with pytest.raises(ValueError, match="do not match"):
        ra.runtime_plain_dds(bytes(payload))


# ── Through ApplyWorker: both mod layouts ────────────────────────────


def _staged_m(game, game_path: str) -> tuple[int, int, int, int]:
    pf = read_pathc(ra.staged_pathc_path(game))
    me = pf.map_entries[pf.key_hashes.index(get_path_hash("/" + game_path))]
    return (me.m1, me.m2, me.m3, me.m4)


def test_loose_file_texture_mod_serves_a_self_consistent_plain_dds(tmp_path):
    """files/NNNN/... layout: imported as an ENTR delta."""
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    game_path = "character/texture/hero_albedo.dds"
    plain = _dds(256, 256)
    content = _entr_form(plain, game_path)
    _add_entr_mod(env["db_path"], env["deltas"], "checker",
                  file_path="0012/0.paz", pamt_dir="0012",
                  entry_path="character/hero_albedo.dds", content=content)

    ok, errors, _ = _run_apply(env)
    assert ok, errors
    served = (ra.files_dir(env["game"]) / game_path).read_bytes()
    _assert_plain(served, plain)
    assert _staged_m(env["game"], game_path) == (0, 0, 0, 0)
    assert struct.unpack_from("<4I", served, 0x20) == _staged_m(env["game"], game_path)


def test_texture_mod_folder_serves_a_self_consistent_plain_dds(tmp_path):
    """<folder>/<Name>/ui/texture layout: imported as a standalone PAZ built
    by the overlay builder, whose DDS entry is the LZ4 partial payload."""
    env = _make_signed_game(tmp_path, include_pathc=True, install_binaries=True)
    game_path = "character/texture/refit_chest_d.dds"
    plain = _dds(256, 256)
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
    assert _staged_m(env["game"], game_path) == (0, 0, 0, 0)
