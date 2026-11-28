"""Exact-size raw LZ4 blocks for in-place installs (#458).

An in-place install has to put a modded entry back into exactly the
bytes it came from, so the LZ4 block has to be exactly the stored size.
These are property tests over synthetic bodies (no game install): every
block ``encode_exact`` returns has the target size and decodes to the
body under both the strict decoder and python-lz4.
"""
from __future__ import annotations

import random
import struct
import zlib
from pathlib import Path

import lz4.block as lzb
import pytest

from cdumm.archive.lz4_exact import (
    LZ4Error,
    NotEncodable,
    decode_block,
    encode_exact,
    verify_block,
)

FIXTURES = Path(__file__).parent / "fixtures" / "vanilla_b26949954"


def _table_body(name: str) -> bytes:
    return zlib.decompress((FIXTURES / f"{name}.zlib").read_bytes())


def _structured(rng: random.Random, n: int) -> bytes:
    """Compressible bytes shaped like a game table: repeated records with
    small varying fields."""
    words = [b"Knowledge_", b"Item_", b"\x00\x00\x00\x00", b"\x01\x00",
             b"Region", b"\xff\xff\xff\xff", b"_Desc", b"\x00" * 7]
    out = bytearray()
    while len(out) < n:
        out += rng.choice(words)
        out += struct.pack("<I", rng.randrange(0, 300))
    return bytes(out[:n])


def _stored(body: bytes) -> bytes:
    return lzb.compress(body, store_size=False)


def _edit(body: bytes, rng: random.Random, count: int) -> bytes:
    """``count`` random u32s, each +1 (a typical value edit)."""
    b = bytearray(body)
    for _ in range(count):
        off = rng.randrange(0, len(b) - 4) & ~3
        old = struct.unpack_from("<I", b, off)[0]
        struct.pack_into("<I", b, off, (old + 1) & 0xFFFFFFFF)
    return bytes(b)


CASES = [(seed, size, edits)
         for seed in range(6)
         for size, edits in ((2_000, 1), (40_000, 1), (40_000, 30),
                             (150_000, 3))]


@pytest.mark.parametrize("seed,size,edits", CASES)
def test_exact_size_and_two_decoders_agree(seed, size, edits):
    rng = random.Random(seed * 1000 + size + edits)
    vanilla = _structured(rng, size)
    stored = _stored(vanilla)
    edited = _edit(vanilla, rng, edits)
    assert edited != vanilla
    blob = encode_exact(edited, len(stored), stored_blob=stored)
    assert len(blob) == len(stored)
    assert decode_block(blob, len(edited))[0] == edited
    assert lzb.decompress(blob, uncompressed_size=len(edited)) == edited


@pytest.mark.parametrize("seed", range(4))
def test_an_edit_in_the_last_bytes_fits(seed):
    rng = random.Random(seed)
    vanilla = _structured(rng, 30_000)
    stored = _stored(vanilla)
    b = bytearray(vanilla)
    b[-1 - seed] ^= 0x5A
    edited = bytes(b)
    blob = encode_exact(edited, len(stored), stored_blob=stored)
    assert len(blob) == len(stored)
    verify_block(blob, edited)


@pytest.mark.parametrize("table", ["regioninfo.pabgb", "vehicleinfo.pabgb",
                                   "statusgroupinfo.pabgb"])
def test_real_2_06_table_one_u32_edit(table):
    """Real 2.06 table bodies (committed zlib fixtures)."""
    vanilla = _table_body(table)
    stored = _stored(vanilla)
    rng = random.Random(table)
    for _ in range(3):
        edited = _edit(vanilla, rng, 1)
        blob = encode_exact(edited, len(stored), stored_blob=stored)
        assert len(blob) == len(stored)
        verify_block(blob, edited)


def test_window_method_keeps_the_stored_block_outside_the_edit():
    rng = random.Random(7)
    vanilla = _structured(rng, 200_000)
    stored = _stored(vanilla)
    b = bytearray(vanilla)
    b[100_000] ^= 0x11
    blob = encode_exact(bytes(b), len(stored), stored_blob=stored)
    diff = [i for i in range(len(stored)) if blob[i] != stored[i]]
    assert diff, "the edit must change the block"
    # A whole re-encode rewrites most of the block; the window method
    # changes a small span around the edit.
    assert len(diff) < len(stored) // 20
    assert blob[:diff[0]] == stored[:diff[0]]


def test_whole_method_without_a_stored_block():
    rng = random.Random(3)
    body = _structured(rng, 50_000)
    target = len(_stored(body)) + 40
    blob = encode_exact(body, target)
    assert len(blob) == target
    verify_block(blob, body)


def test_unchanged_body_returns_the_stored_block():
    rng = random.Random(1)
    body = _structured(rng, 10_000)
    stored = _stored(body)
    assert encode_exact(body, len(stored), stored_blob=stored) == stored


def test_python_lz4_default_mode_does_not_hit_the_exact_size():
    """Why a dedicated encoder exists: re-compressing an edited body the
    default way lands on another size (measured 0 of 60 on 2.06)."""
    rng = random.Random(11)
    misses = 0
    for _ in range(10):
        vanilla = _structured(rng, 40_000)
        stored = _stored(vanilla)
        edited = _edit(vanilla, rng, 5)
        misses += len(_stored(edited)) != len(stored)
    assert misses >= 5


def test_target_below_the_best_encoding_is_refused():
    rng = random.Random(5)
    body = bytes(rng.randrange(256) for _ in range(4_000))  # incompressible
    with pytest.raises(NotEncodable):
        encode_exact(body, 1_000)


def test_compact_block_with_a_random_patch_is_refused():
    """A block of zeros compresses to a few dozen bytes; 400 random bytes
    in the middle can't fit back into it."""
    vanilla = bytes(8_192)
    stored = _stored(vanilla)
    rng = random.Random(9)
    b = bytearray(vanilla)
    b[4_000:4_400] = bytes(rng.randrange(256) for _ in range(400))
    with pytest.raises(NotEncodable):
        encode_exact(bytes(b), len(stored), stored_blob=stored)


def test_empty_inputs_are_refused():
    with pytest.raises(NotEncodable):
        encode_exact(b"", 10)
    with pytest.raises(NotEncodable):
        encode_exact(b"abc", 0)


def test_strict_decoder_rejects_what_the_format_forbids():
    body = b"A" * 64
    blob = _stored(body)
    with pytest.raises(LZ4Error):
        decode_block(blob[:-1], len(body))          # truncated
    with pytest.raises(LZ4Error):
        decode_block(blob, len(body) + 1)           # wrong size
    # Hand-made block: 8 literals then a match that runs to the very end,
    # which python-lz4 accepts but the LZ4 block format forbids.
    bad = bytes([0x80 | 0x0F]) + b"ABCDEFGH" + struct.pack("<H", 8) + bytes([1])
    with pytest.raises(LZ4Error):
        decode_block(bad, 8 + 4 + 15 + 1)


# Hand-made blocks that each break exactly one end-of-block or offset rule
# and are otherwise well formed, so only that rule can refuse them. Each
# decodes to 20 bytes: a first sequence with a match, then the last
# literals.

def test_strict_decoder_refuses_a_match_starting_in_the_last_12_bytes():
    # 9 literals (the match starts at 9 > 20 - 12), match 1/4 ends at 13,
    # 7 last literals.
    blob = (bytes([0x90]) + b"ABCDEFGHI" + struct.pack("<H", 1)
            + bytes([0x70]) + b"JKLMNOP")
    with pytest.raises(LZ4Error, match="last 12 bytes"):
        decode_block(blob, 20)


def test_strict_decoder_refuses_a_match_reaching_into_the_last_5_bytes():
    # 4 literals, match 4/12 ends at 16 > 20 - 5, 4 last literals.
    blob = (bytes([0x48]) + b"ABCD" + struct.pack("<H", 4)
            + bytes([0x40]) + b"WXYZ")
    with pytest.raises(LZ4Error, match="last 5 bytes"):
        decode_block(blob, 20)


def test_strict_decoder_refuses_an_offset_before_the_output():
    # 4 literals, then a match 6 back (only 4 bytes exist) of length 8,
    # 8 last literals. A decoder without the check copies the wrong
    # bytes and still yields 20 of them.
    blob = (bytes([0x44]) + b"ABCD" + struct.pack("<H", 6)
            + bytes([0x80]) + b"STUVWXYZ")
    with pytest.raises(LZ4Error, match="bad match offset 6"):
        decode_block(blob, 20)


def test_the_hand_made_blocks_are_otherwise_valid():
    """Control: the same shapes with legal values decode."""
    ok = (bytes([0x80]) + b"ABCDEFGH" + struct.pack("<H", 1)
          + bytes([0x80]) + b"IJKLMNOP")
    assert decode_block(ok, 20)[0] == b"ABCDEFGH" + b"HHHH" + b"IJKLMNOP"


def test_encode_exact_refuses_an_encoder_result_of_the_wrong_size(
        monkeypatch):
    from cdumm.archive import lz4_exact
    body = b"hello world " * 100
    blob = _stored(body)
    monkeypatch.setattr(lz4_exact, "_whole", lambda b, t: blob + b"\0")
    with pytest.raises(NotEncodable, match="encoder produced"):
        encode_exact(body, len(blob))


def test_encode_exact_verifies_what_the_encoder_returns(monkeypatch):
    from cdumm.archive import lz4_exact
    body = b"hello world " * 100
    other = b"HELLO WORLD " * 100
    blob = _stored(other)
    monkeypatch.setattr(lz4_exact, "_whole", lambda b, t: blob)
    with pytest.raises(NotEncodable):
        encode_exact(body, len(blob))


def test_verify_block_needs_the_strict_decoder_to_agree(monkeypatch):
    from cdumm.archive import lz4_exact
    body = b"hello world " * 100
    blob = _stored(body)
    monkeypatch.setattr(lz4_exact, "decode_block",
                        lambda b, n: (b"x" * n, []))
    with pytest.raises(NotEncodable, match="strict decoder gave"):
        verify_block(blob, body)


def test_verify_block_needs_python_lz4_to_agree(monkeypatch):
    body = b"hello world " * 100
    blob = _stored(body)
    monkeypatch.setattr(lzb, "decompress",
                        lambda b, uncompressed_size: b"x" * uncompressed_size)
    with pytest.raises(NotEncodable, match="python-lz4 gave"):
        verify_block(blob, body)


def test_verify_block_catches_a_wrong_body():
    body = b"hello world " * 100
    blob = _stored(body)
    with pytest.raises(NotEncodable):
        verify_block(blob, body[:-1] + b"!")
