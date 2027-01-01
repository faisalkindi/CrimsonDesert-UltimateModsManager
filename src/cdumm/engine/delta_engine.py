"""Binary delta engine — generates and applies file patches.

Uses two strategies:
- Sparse patch: for same-size files with few byte changes (fast, O(n) scan)
- bsdiff4: for files that change size or have extensive modifications

Sparse patch format:
  b"SPRS" + u32 patch_count + (u64 offset, u32 length, bytes data) * N
"""
import io
import logging
import struct
from collections.abc import Iterator
from pathlib import Path
from typing import BinaryIO

import bsdiff4

logger = logging.getLogger(__name__)

SPARSE_MAGIC = b"SPRS"
FULL_COPY_MAGIC = b"FULL"
ENTRY_MAGIC = b"ENTR"  # Entry-level delta (decompressed content + PAMT metadata)
# Use sparse patch if files are same size and changed bytes < 1% of file
SPARSE_THRESHOLD_RATIO = 0.01
# Always use sparse for files > 500 MB (bsdiff would use too much RAM)
BSDIFF_SIZE_LIMIT = 500 * 1024 * 1024


def generate_delta(vanilla_bytes: bytes, modified_bytes: bytes) -> bytes:
    """Generate a binary delta from vanilla to modified.

    Automatically chooses sparse patch (fast) or bsdiff4 (smaller output)
    based on file characteristics.
    """
    import time
    size_mb = len(vanilla_bytes) / 1048576
    t0 = time.perf_counter()

    if len(vanilla_bytes) == len(modified_bytes):
        # Same size — check how many bytes differ
        ranges = get_changed_byte_ranges(vanilla_bytes, modified_bytes)
        dt = time.perf_counter() - t0
        total_changed = sum(end - start for start, end in ranges)
        logger.info("Byte scan: %.1f MB in %.1fs, %d bytes changed in %d ranges",
                    size_mb, dt, total_changed, len(ranges))

        if total_changed == 0:
            # Identical files
            return _make_sparse_patch([])

        # Use sparse if changes are small or file is too large for bsdiff
        if (total_changed / len(vanilla_bytes) < SPARSE_THRESHOLD_RATIO
                or len(vanilla_bytes) > BSDIFF_SIZE_LIMIT):
            return _make_sparse_patch_from_ranges(vanilla_bytes, modified_bytes, ranges)

    # Different sizes or large changes — use bsdiff4
    # But skip if file is too large (would use too much RAM)
    if len(vanilla_bytes) > BSDIFF_SIZE_LIMIT:
        # For huge files with different sizes, store as full copy
        logger.info("File too large for delta (%.1f MB, size changed), storing full copy",
                    size_mb)
        return FULL_COPY_MAGIC + modified_bytes

    try:
        return bsdiff4.diff(vanilla_bytes, modified_bytes)
    except (MemoryError, OSError, SystemError) as e:
        logger.warning("bsdiff4 failed (%.1f MB file), storing full copy: %s",
                       len(vanilla_bytes) / 1048576, e)
        return FULL_COPY_MAGIC + modified_bytes


class DeltaSourceMismatch(ValueError):
    """A stored bsdiff delta reads more of its source than the file it is
    applied to has: it was made from another version of that file (the
    game's own, or the result of the mods applied before it)."""


def bsdiff_min_source_size(delta_bytes: bytes) -> int:
    """The smallest source file a BSDIFF40 patch can have been made from.

    bsdiff copies ``old[oldpos:oldpos + x]`` (plus a difference) for each
    control triple; the bsdiff algorithm only picks spans inside the old
    file, so a real source is at least as long as the furthest span.
    ``bsdiff4.patch`` doesn't check this: it skips source bytes that are
    out of range and returns a wrong file without an error. Raises
    ``ValueError`` for a malformed patch.
    """
    # Read here, not with bsdiff4's own reader: its signature differs
    # between releases.
    import bz2
    try:
        if delta_bytes[:8] != b"BSDIFF40":
            raise ValueError("not a BSDIFF40 patch")
        (size,) = struct.unpack_from("<q", delta_bytes, 8)
        if not 0 <= size <= len(delta_bytes) - 32:
            raise ValueError("cut short")
        control = bz2.decompress(delta_bytes[32:32 + size])
        # numbers are a sign bit and a magnitude, not two's complement
        spans = [v if v < 1 << 63 else (1 << 63) - v for v in
                 struct.unpack(f"<{len(control) // 24 * 3}Q", control)]
    except Exception as e:  # bz2 and struct errors alike
        raise ValueError(f"malformed bsdiff patch: {e}") from e
    oldpos = 0
    need = 0
    for x, y, z in zip(*[iter(spans)] * 3, strict=True):
        if x < 0 or y < 0:
            raise ValueError("malformed bsdiff patch: negative span length")
        if x:
            if oldpos < 0:
                raise ValueError(
                    "malformed bsdiff patch: span before the start of the "
                    "source")
            need = max(need, oldpos + x)
        oldpos += x + z
    return need


def apply_delta(vanilla_bytes: bytes, delta_bytes: bytes,
                allow_raw: bool = False) -> bytes:
    """Apply a delta to vanilla bytes, returning modified bytes.

    ``allow_raw`` permits the legacy raw-replacement interpretation
    for deltas with no recognized magic. Only ``.newfile`` deltas
    (full copies stored by the importer for brand-new files) are
    legitimately magic-less; for anything else an unknown magic means
    a truncated/corrupt delta, and silently substituting its bytes
    for a game file would ship garbage. Raise instead so callers can
    skip that one delta.
    """
    if delta_bytes[:4] == FULL_COPY_MAGIC:
        return delta_bytes[4:]
    if delta_bytes[:4] == SPARSE_MAGIC:
        return _apply_sparse_patch(vanilla_bytes, delta_bytes)
    if delta_bytes[:8] == b"BSDIFF40":
        # bsdiff4 never checks its source: bytes past the end of a too
        # short one are skipped, and the patch "succeeds" with garbage.
        need = bsdiff_min_source_size(delta_bytes)
        if len(vanilla_bytes) < need:
            raise DeltaSourceMismatch(
                f"bsdiff delta reads {need} bytes of its source file but the "
                f"file is {len(vanilla_bytes)} bytes: it was made from "
                f"another version of the file")
        try:
            return bsdiff4.patch(vanilla_bytes, delta_bytes)
        except Exception as e:  # OSError or MemoryError for damaged bytes
            raise ValueError(
                f"malformed bsdiff patch: {e or type(e).__name__}") from e
    if allow_raw:
        # Raw file replacement (.newfile full copies have no magic).
        logger.info("Raw-replacement delta (no magic), using file bytes "
                    "verbatim")
        return delta_bytes
    raise ValueError(
        f"Unknown delta format (magic={delta_bytes[:4].hex()}); the "
        f"delta file is corrupt or truncated")


def apply_delta_from_file(vanilla_bytes: bytes, delta_path: Path) -> bytes:
    """Apply a delta from disk, streaming large sparse patches to avoid OOM.

    Raises ValueError for deltas with an unrecognized magic unless the
    file is a ``.newfile`` raw replacement (the only delta kind the
    importer writes without a magic header).
    """
    import os
    file_size = os.path.getsize(delta_path)

    with open(delta_path, "rb") as f:
        magic = f.read(4)

    if magic == FULL_COPY_MAGIC:
        # Full copy — just return the file contents after the magic
        with open(delta_path, "rb") as f:
            f.seek(4)
            return f.read()

    if magic == SPARSE_MAGIC and file_size > 500 * 1024 * 1024:
        # Stream sparse patches from disk for large deltas
        return _apply_sparse_patch_streaming(vanilla_bytes, delta_path)

    # Small enough to load into memory
    delta_bytes = delta_path.read_bytes()
    return apply_delta(vanilla_bytes, delta_bytes,
                       allow_raw=delta_path.name.endswith(".newfile"))


def _apply_sparse_patch_streaming(vanilla_bytes: bytes, delta_path: Path) -> bytes:
    """Apply a sparse patch by streaming entries from disk (low memory)."""
    with open(delta_path, "rb") as f:
        return _patched(vanilla_bytes, f)


# The game's archives hold 32-bit offsets, so no patch reaches past this.
_MAX_FILE = 1 << 32


def sparse_entries(f: BinaryIO) -> Iterator[tuple[int, bytes]]:
    """``(offset, bytes)`` of each entry of the sparse patch in ``f``.
    Raises ``ValueError`` when the patch is cut short or damaged."""
    f.seek(4)  # skip magic
    head = f.read(4)
    if len(head) != 4:
        raise ValueError("the stored patch is cut short")
    for _ in range(struct.unpack("<I", head)[0]):
        entry = f.read(12)
        if len(entry) != 12:
            raise ValueError("the stored patch is cut short")
        offset, length = struct.unpack("<QI", entry)
        if offset + length > _MAX_FILE:
            raise ValueError("the stored patch is damaged")
        data = f.read(length)
        if len(data) != length:
            raise ValueError("the stored patch is cut short")
        yield offset, data


def _patched(vanilla_bytes: bytes, f: BinaryIO) -> bytes:
    result = bytearray(vanilla_bytes)
    for offset, data in sparse_entries(f):
        end = offset + len(data)
        if end > len(result):
            result.extend(b"\x00" * (end - len(result)))
        result[offset:end] = data
    return bytes(result)


def _make_sparse_patch(patches: list[tuple[int, bytes]]) -> bytes:
    """Create a sparse patch: SPRS + count + (offset, length, data) entries."""
    buf = bytearray(SPARSE_MAGIC)
    buf += struct.pack("<I", len(patches))
    for offset, data in patches:
        buf += struct.pack("<QI", offset, len(data))
        buf += data
    return bytes(buf)


def _make_sparse_patch_from_ranges(
    vanilla: bytes, modified: bytes, ranges: list[tuple[int, int]]
) -> bytes:
    """Create sparse patch from changed byte ranges."""
    patches: list[tuple[int, bytes]] = []
    for start, end in ranges:
        if end <= len(modified):
            patches.append((start, modified[start:end]))
    logger.debug("Sparse patch: %d regions, %d bytes changed",
                 len(patches), sum(len(d) for _, d in patches))
    return _make_sparse_patch(patches)


def _apply_sparse_patch(vanilla_bytes: bytes, patch_bytes: bytes) -> bytes:
    """Apply a sparse patch to vanilla bytes. Raises ``ValueError`` when
    the patch is cut short or damaged."""
    return _patched(vanilla_bytes, io.BytesIO(patch_bytes))


def get_changed_byte_ranges(vanilla_bytes: bytes, modified_bytes: bytes) -> list[tuple[int, int]]:
    """Identify contiguous byte ranges that differ between vanilla and modified.

    Returns list of (start, end) tuples where end is exclusive.
    Uses numpy-style chunked comparison for large files (100x faster than Python loop).
    """
    min_len = min(len(vanilla_bytes), len(modified_bytes))

    if min_len == 0:
        if len(modified_bytes) > 0:
            return [(0, len(modified_bytes))]
        if len(vanilla_bytes) > 0:
            return [(0, len(vanilla_bytes))]
        return []

    # XOR the two byte strings — non-zero bytes are differences
    # Process in chunks to avoid creating a 2GB bytearray
    CHUNK = 64 * 1024  # 64 KB chunks
    ranges: list[tuple[int, int]] = []
    in_diff = False
    start = 0

    for chunk_start in range(0, min_len, CHUNK):
        chunk_end = min(chunk_start + CHUNK, min_len)
        v = vanilla_bytes[chunk_start:chunk_end]
        m = modified_bytes[chunk_start:chunk_end]

        # Fast comparison — find first and last difference in chunk
        if v == m:
            # Entire chunk identical
            if in_diff:
                ranges.append((start, chunk_start))
                in_diff = False
            continue

        # Chunk has differences — find exact boundaries
        for i in range(len(v)):
            if v[i] != m[i]:
                if not in_diff:
                    start = chunk_start + i
                    in_diff = True
            else:
                if in_diff:
                    ranges.append((start, chunk_start + i))
                    in_diff = False

    if in_diff:
        ranges.append((start, min_len))

    # Handle size difference
    if len(modified_bytes) > len(vanilla_bytes):
        ranges.append((len(vanilla_bytes), len(modified_bytes)))
    elif len(modified_bytes) < len(vanilla_bytes):
        ranges.append((len(modified_bytes), len(vanilla_bytes)))

    # Coalesce if too many ranges — prevents 100M+ DB rows from PAZ shifts.
    # Merge ranges within a gap that grows until count is manageable.
    MAX_RANGES = 50_000
    if len(ranges) > MAX_RANGES:
        gap = 64
        while len(ranges) > MAX_RANGES and gap < 1_000_000:
            merged: list[tuple[int, int]] = []
            for s, e in ranges:
                if merged and s - merged[-1][1] <= gap:
                    merged[-1] = (merged[-1][0], max(merged[-1][1], e))
                else:
                    merged.append((s, e))
            ranges = merged
            gap *= 4

    return ranges


def save_delta(delta_bytes: bytes, delta_path: Path) -> None:
    """Save delta bytes to disk."""
    delta_path.parent.mkdir(parents=True, exist_ok=True)
    delta_path.write_bytes(delta_bytes)
    fmt = "sparse" if delta_bytes[:4] == SPARSE_MAGIC else "bsdiff4"
    logger.debug("Delta saved: %s (%d bytes, %s)", delta_path, len(delta_bytes), fmt)


def load_delta(delta_path: Path) -> bytes:
    """Load delta bytes from disk."""
    return delta_path.read_bytes()


# ── Entry-level deltas ──────────────────────────────────────────────
# Stores decompressed file content + PAMT entry metadata.
# Used by script mods so different entries in the same PAZ compose correctly.
#
# Format:
#   ENTR (4 bytes magic)
#   metadata_len (4 bytes LE)
#   metadata JSON (metadata_len bytes)
#   decompressed_content (rest of file)

def save_entry_delta(content: bytes, metadata: dict, delta_path: Path) -> None:
    """Save an entry-level delta (decompressed content + PAMT entry info)."""
    import json
    meta_json = json.dumps(metadata, separators=(",", ":")).encode("utf-8")
    buf = bytearray(ENTRY_MAGIC)
    buf += struct.pack("<I", len(meta_json))
    buf += meta_json
    buf += content
    delta_path.parent.mkdir(parents=True, exist_ok=True)
    delta_path.write_bytes(bytes(buf))
    logger.debug("Entry delta saved: %s (%d bytes content, entry=%s)",
                 delta_path, len(content), metadata.get("entry_path", "?"))


def load_entry_delta(delta_path: Path) -> tuple[bytes, dict]:
    """Load an entry-level delta. Returns (decompressed_content, metadata)."""
    import json
    raw = delta_path.read_bytes()
    if raw[:4] != ENTRY_MAGIC:
        raise ValueError(f"Not an entry delta: {delta_path}")
    meta_len = struct.unpack_from("<I", raw, 4)[0]
    metadata = json.loads(raw[8:8 + meta_len])
    content = raw[8 + meta_len:]
    return content, metadata


def load_entry_meta(delta_path: Path) -> dict:
    """The metadata of an entry-level delta, without reading its content."""
    import json
    with open(delta_path, "rb") as f:
        head = f.read(8)
        if len(head) < 8 or head[:4] != ENTRY_MAGIC:
            raise ValueError(f"Not an entry delta: {delta_path}")
        return json.loads(f.read(struct.unpack_from("<I", head, 4)[0]))


def is_entry_delta(delta_path: Path) -> bool:
    """Check if a delta file is an entry-level delta."""
    try:
        with open(delta_path, "rb") as f:
            return f.read(4) == ENTRY_MAGIC
    except OSError:
        return False
