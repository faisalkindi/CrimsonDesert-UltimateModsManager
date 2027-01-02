"""JSON byte-patch mod format handler.

Detects mods distributed as JSON files containing byte-level patches
against specific game files inside PAZ archives.

Format:
    {
        "name": "...",
        "version": "...",
        "description": "...",
        "author": "...",
        "patches": [
            {
                "game_file": "gamedata/iteminfo.pabgb",
                "changes": [
                    {"offset": 24, "label": "...", "original": "64000000", "patched": "3f420f00"},
                    ...
                ]
            }
        ]
    }

Signature-based dynamic offsets (optional):
    If a patch entry has a "signature" field, the handler searches the
    decompressed file for that hex byte pattern. Change offsets are then
    relative to the END of the signature match instead of absolute.
    This survives game updates that shift data around.

    {
        "game_file": "gamedata/inventory.pabgb",
        "signature": "090000004368617261637465720001",
        "changes": [
            {"offset": 0, "label": "...", "original": "3200", "patched": "b400"},
            {"offset": 2, "label": "...", "original": "f000", "patched": "bc02"}
        ]
    }

Offsets are into the DECOMPRESSED file content. The handler:
1. Finds each target file in the game's PAMT index
2. Extracts and decompresses it from the PAZ
3. Applies all byte patches (absolute or signature-relative)
4. Recompresses and repacks into a PAZ copy
5. Returns modified PAZ files for standard CDUMM delta import
"""

import bisect
import contextlib
import json
import logging
import math
import os
import re
import shutil
import struct
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from cdumm.archive.paz_parse import CHACHA20, parse_pamt, PazEntry
from cdumm.archive.paz_crypto import decrypt, encrypt, lz4_decompress, lz4_compress
from cdumm.archive.paz_repack import repack_entry_bytes, _save_timestamps
from cdumm.archive.table_ext import (
    alias_paths, header_path_for, is_body_path, is_table_path,
    BODY_EXTS, HEADER_EXTS,
)
from cdumm.engine.apply_progress import tick
from cdumm.engine.cdmods_paths import get_cdmods_root
from cdumm.engine.game_source import first_whole_entry
from cdumm.engine.mod_json import (
    load_mod_json, plain_details, stored_name, usable_mod, why_no_mod,
)

if TYPE_CHECKING:
    from cdumm.storage.config import Config

logger = logging.getLogger(__name__)


def _prettify(name: str) -> str:
    """Wrapper to avoid circular import with import_handler."""
    from cdumm.engine.import_handler import prettify_mod_name
    return prettify_mod_name(name)


_PABGB_DATA_TABLE_EXTS = BODY_EXTS + HEADER_EXTS + (".pamt",)


def _should_reject_partial_pabgb(game_file: str, applied: int,
                                  mismatched: int,
                                  patch_data: dict) -> bool:
    """Decide whether a partial-mismatch import on a data-table file
    must be rejected.

    Default behavior: ANY mismatch on .pabgb / .pabgh / .pamt rejects.
    Reason: shipping half-patched data tables crashes the game when
    paired-array fields drift (Kliff Wears Damiane V2 reference case
   , 458/464 patches applied, 6 mismatched, game crashed on splash).

    Opt-in escape: mod author sets `allow_partial_apply: true` at the
    top level of the patch JSON OR inside `modinfo`. Cost-only or
    scalar-only mods (e.g. Refinement Cost Reforged: 7959/7976 verified
    on multichangeinfo.pabgb) can bypass this gate and accept the risk
    that mismatched changes will be skipped.

    Returns True to reject the import, False to allow it through.
    """
    if mismatched <= 0:
        return False
    gf_lower = game_file.lower()
    if not any(gf_lower.endswith(ext) for ext in _PABGB_DATA_TABLE_EXTS):
        return False
    if _allow_partial_apply(patch_data):
        logger.warning(
            "Partial apply allowed for %s: %d/%d patches verified, "
            "%d skipped (mod set allow_partial_apply=true).",
            game_file, applied, applied + mismatched, mismatched)
        return False
    return True


def _allow_partial_apply(patch_data: dict) -> bool:
    """Read the `allow_partial_apply` opt-in flag from either the
    patch JSON top level or its `modinfo` block. Returns False if
    neither is set or the value is not truthy."""
    if not isinstance(patch_data, dict):
        return False
    if patch_data.get("allow_partial_apply") is True:
        return True
    modinfo = patch_data.get("modinfo")
    if isinstance(modinfo, dict) and modinfo.get("allow_partial_apply") is True:
        return True
    return False


# ── Inline value editing helpers ──────────────────────────────────────

_VALUE_FORMATS = {
    "int32_le": ("<i", 4),
    "float32_le": ("<f", 4),
    "int16_le": ("<h", 2),
    "uint8": ("<B", 1),
}


def encode_value(value: int | float, type_str: str) -> str:
    """Convert a Python number to a hex byte string for a PAZ patch.

    >>> encode_value(5, "int32_le")
    '05000000'
    """
    fmt, _ = _VALUE_FORMATS.get(type_str, (None, None))
    if fmt is None:
        raise ValueError(f"Unknown editable_value type: {type_str}")
    return struct.pack(fmt, value).hex()


def decode_value(hex_str: str, type_str: str) -> int | float:
    """Convert a hex byte string back to a Python number.

    >>> decode_value('05000000', 'int32_le')
    5
    """
    fmt, size = _VALUE_FORMATS.get(type_str, (None, None))
    if fmt is None:
        raise ValueError(f"Unknown editable_value type: {type_str}")
    raw = bytes.fromhex(hex_str[:size * 2])
    return struct.unpack(fmt, raw)[0]


def apply_custom_values(changes: list[dict], custom_values: dict) -> list[dict]:
    """Return a copy of changes with 'patched' fields updated for custom values.

    custom_values maps change index (as string) to the user's chosen value.
    """
    if not custom_values:
        return changes
    result = []
    for i, change in enumerate(changes):
        idx_key = str(i)
        if idx_key in custom_values and "editable_value" in change:
            ev = change["editable_value"]
            try:
                new_hex = encode_value(custom_values[idx_key], ev["type"])
                change = {**change, "patched": new_hex}
            except (ValueError, KeyError, struct.error) as e:
                logger.warning("Failed to encode custom value for change %d: %s", i, e)
        result.append(change)
    return result


def detect_json_patch(path: Path) -> dict | None:
    """Check if path contains a JSON byte-patch mod.

    Checks the path itself (if a .json file) or searches one level deep
    in a directory.

    Returns parsed JSON dict if valid, None otherwise. For folders with
    multiple valid JSONs (e.g. Trust Me + Pet Abyss Gear shipped as one
    zip), returns the first, callers that want all of them should use
    :func:`detect_json_patches_all` and import each separately.
    """
    results = detect_json_patches_all(path)
    return results[0] if results else None


def is_natt_format_3(path: Path) -> bool:
    """Return True if ``path`` is a field-names Format 3 JSON mod.

    Format 3 is a high-level semantic mod format that uses field
    names + entry keys instead of byte offsets. CDUMM doesn't fully
    support it yet (planned for v3.3); this detector exists so the
    importer can surface a specific 'coming soon' error instead of
    the generic 'unsupported format' message.

    A Format 3 file:
      - is a JSON dict at the top level
      - has ``"format": 3``
      - matches one of two dialects defined by the spec:
          singular: ``"target"`` (string) + ``"intents"`` (list)
          plural:   ``"targets"`` (non-empty list)

    Bug 2026-05-08 (jhs9354 on Nexus, mod 725): the singular-only
    detector silently rejected the plural dialect. Mods that
    bundled multiple .pabgb targets in one file (or shipped a
    sibling file in plural shape) routed past the Format 3 branch
    and fell through as "no recognized format". The plural shape
    is already parsed correctly downstream by
    ``format3_handler.parse_format3_mod_targets``; the detector
    just had to learn about it.
    """
    try:
        if not path.is_file() or path.suffix.lower() != ".json":
            return False
        # utf-8-sig transparently strips a UTF-8 BOM. Without this,
        # Format 3 mods authored in Notepad on Windows (which saves
        # with BOM by default) would be silently misclassified as
        # NOT Format 3. Iteration 10 systematic-debugging finding.
        with open(path, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(data, dict) or data.get("format") != 3:
        return False
    if (isinstance(data.get("target"), str)
            and isinstance(data.get("intents"), list)):
        return True
    targets = data.get("targets")
    if isinstance(targets, list) and len(targets) > 0:
        return True
    return False


def detect_json_patches_all(path: Path) -> list[dict]:
    """Return every valid JSON byte-patch under ``path``.

    Folders that ship multi-part JSON mods (Trust Me's main + Pet Abyss
    Gear, bundled texture packs, etc.) put several independent patch
    files in the same zip. Previously CDUMM only imported the first and
    silently dropped the rest. Callers now iterate this list to create
    one mod row per JSON so the user ends up with everything enabled,
    toggleable per-part, and properly version-tracked.
    """
    # Cache hit: avoid re-walking + re-parsing if a prior call already
    # scanned this path. Drop-time detection + sibling-import both
    # end up here; asset-heavy archives made the walk measurably slow.
    cached = getattr(path, "_cdumm_json_patches_cache", None)
    if cached is not None:
        return cached

    candidates: list[Path] = []
    if path.is_file() and path.suffix.lower() == ".json":
        candidates = [path]
    elif path.is_dir():
        # Walk the whole tree so mods like Gild's Gear that bury batch
        # JSONs in subfolders (Weapons/Sword1/patch.json etc.) get picked
        # up. Skip directories that look like extracted vanilla PAZ
        # content (NNNN-numbered dirs + 'meta') so we don't false-positive
        # on random bytes that happen to parse as JSON.
        import re as _re_nnnn
        _NNNN = _re_nnnn.compile(r"^\d{4}$")
        for p in path.rglob("*.json"):
            rel = p.relative_to(path)
            if any(_NNNN.match(part) or part.lower() == "meta"
                   for part in rel.parts[:-1]):
                continue
            candidates.append(p)

    from cdumm.engine.json_repair import load_json_tolerant

    valid: list[dict] = []
    for candidate in candidates:
        try:
            data = load_json_tolerant(candidate)
            if (isinstance(data, dict)
                    and "patches" in data
                    and isinstance(data["patches"], list)
                    and len(data["patches"]) > 0):
                # Validate at least one patch entry has the required
                # shape, not just patches[0]. Earlier the check was
                # `patches[0] in dict and "game_file" in patches[0]`,
                # which raised TypeError when patches[0] was None or
                # a non-dict (caught by the outer except, dropping
                # the whole file). Now a malformed first entry no
                # longer hides valid sibling entries. Round 10 audit.
                any_valid = False
                for p in data["patches"]:
                    if (isinstance(p, dict)
                            and "game_file" in p
                            and "changes" in p):
                        any_valid = True
                        break
                if any_valid:
                    data["_json_path"] = candidate
                    valid.append(data)
        except Exception:
            continue

    # Dedupe by SHA-256 of the on-disk bytes. Some authors ship a mod
    # zipped inside itself (e.g. CDInventoryExpander v2.5.0 had three
    # nested copies of the same JSON), and the rglob above would
    # otherwise hand back N copies of the identical mod. Keep the
    # shallowest path so the user sees the source closest to the
    # folder they dropped.
    import hashlib as _hashlib
    by_hash: dict[str, dict] = {}
    for patch in valid:
        p = patch["_json_path"]
        try:
            h = _hashlib.sha256(Path(p).read_bytes()).hexdigest()
        except OSError:
            # Unreadable now (race with deletion?), keep it under a
            # unique key so we don't silently drop it.
            by_hash[f"_no_hash_{id(patch)}"] = patch
            continue
        existing = by_hash.get(h)
        if existing is None:
            by_hash[h] = patch
        else:
            ex_p = Path(existing["_json_path"])
            if len(Path(p).parts) < len(ex_p.parts):
                by_hash[h] = patch
    valid = list(by_hash.values())

    # Cache the result on the path object so callers that walk the
    # same archive twice (e.g. _probe_for_json at drop-time + later
    # _import_sibling_json_patches inside the worker) don't each
    # pay an rglob + parse pass on asset-heavy archives. GDS #6.
    try:
        path._cdumm_json_patches_cache = valid   # type: ignore[attr-defined]
    except (AttributeError, TypeError):
        pass
    return valid


#: Bytes sampled when testing whether a stored entry is ciphertext.
#: ChaCha20 is a stream cipher keyed from offset 0, so decrypting a
#: prefix yields the same bytes as the prefix of a full decrypt --
#: verified against a real overlay at 1 KB, 4 KB and 8 KB.
_ENCRYPTION_PROBE_BYTES = 64 * 1024

#: A stored entry is only probed when it looks random. Real game tables
#: are 47-64% zero bytes; ChaCha20 output is about 1 in 256. The gate
#: keeps the probe (and its decrypt) off every ordinary file.
_CIPHERTEXT_MAX_ZERO_FRACTION = 0.05

#: Minimum entropy DROP, in bits/byte, before a decrypt is believed.
#: Measured: genuinely encrypted content falls 3.26-4.29 bits when
#: decrypted, because decryption reveals structure. Nothing else can --
#: "decrypting" plaintext re-randomises it, so the change is 0 or
#: negative: a plaintext game table goes UP 4.29-4.75, and an
#: already-compressed payload stored as-is moves 0.002-0.014 the wrong
#: way, and realistic content never came within 0.7 of the threshold
#: across 42,000 trials.
#:
#: The "never approached from the false side" claim does NOT hold at small
#: sizes, which is why _MIN_PROBE_BYTES below is 1024 rather than 256. On
#: a 256-byte block with a deliberately flat byte histogram -- the worst
#: case for this test -- the drop is ~0.82 on average and crosses 1.0 for
#: roughly 1 key in 1000, because at that size the entropy estimate is
#: noisy enough for the keystream to cancel structure by chance. Measured
#: max drop by size: 256 -> +1.01, 512 -> +0.54, 1024 -> +0.25,
#: 2048 -> +0.12. At 1024 the margin is 4x and nothing fires.
_MIN_ENTROPY_DROP = 1.0

#: Smallest entry the probe will judge. Below this the entropy estimate is
#: too noisy to separate ciphertext from a high-entropy plaintext block:
#: at 256 bytes a flat-histogram block false-fires for about 1 key in
#: 1000. 1024 leaves a 4x margin. Entries smaller than this are simply not
#: examined, which is the pre-existing behaviour for them anyway.
_MIN_PROBE_BYTES = 1024


def _shannon_entropy(data: bytes) -> float:
    """Bits per byte. 8.0 is uniformly random."""
    if not data:
        return 0.0
    counts = Counter(data)
    n = len(data)
    return -sum((c / n) * math.log2(c / n) for c in counts.values())


def _looks_encrypted(raw: bytes, basename: str) -> bool:
    """True when ``raw`` is ciphertext that ``decrypt`` can open.

    Decides by comparison, never by a threshold on ``raw`` alone: a
    stored-uncompressed entry may legitimately BE high-entropy plaintext
    (an already-compressed payload), and that is indistinguishable from
    ciphertext by entropy, zero-fraction or any other property of the
    bytes in isolation. What separates them is what decryption DOES --
    it reveals structure in real ciphertext and adds noise to anything
    else, so the test is directional and cannot fire on plaintext.
    """
    if len(raw) < _MIN_PROBE_BYTES:
        return False                      # too small to measure reliably
    sample = raw[:_ENCRYPTION_PROBE_BYTES]
    if sample.count(0) / len(sample) > _CIPHERTEXT_MAX_ZERO_FRACTION:
        return False                      # far too structured to be cipher
    try:
        opened = decrypt(sample, basename)
    except Exception:                     # noqa: BLE001 - probe only
        return False
    if len(opened) != len(sample):
        return False
    return (_shannon_entropy(sample) - _shannon_entropy(opened)
            >= _MIN_ENTROPY_DROP)


def _reads_as_text(data: bytes) -> bool:
    """Whether ``data`` starts like a text file: UTF-8 without control
    characters, or UTF-16. Zeros at the end fill an archive's slot."""
    head = data[:4096].rstrip(b"\0")
    if head[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return True
    if head[1:2] == b"\0":              # (UTF-16 without its mark)
        head = head[::2]
    try:
        text = head.decode("utf-8")
    except UnicodeDecodeError as exc:
        if exc.start < len(head) - 3:   # (else a character is cut off)
            return False
        text = head[:exc.start].decode("utf-8")
    return bool(text) and not any(
        c < " " and c not in "\t\n\v\f\r" or c == "\x7f" for c in text)


#: From this size on, ciphertext doesn't read as text by chance
_MIN_TEXT_BYTES = 16


def _stored_encrypted(raw: bytes, entry: PazEntry, basename: str) -> bool:
    """Whether the bytes of an uncompressed entry are ciphertext.

    The index says so (``PazEntry.encryption_type``). A mod's own archive
    may say it wrongly, so where the bytes show the opposite, they count.
    """
    if entry._encrypted_override:
        return True
    if entry._encrypted_override is None and entry.encrypted:
        marked = entry.encryption_type == CHACHA20
        if (len(raw) >= _MIN_TEXT_BYTES or not marked) \
                and _reads_as_text(raw):
            return False
        # (decrypting is its own inverse: what looks encrypted after it
        # was plain before)
        return not _looks_encrypted(decrypt(raw, basename), basename)
    # A mod-authored overlay may encrypt any other file, a .pabgb game
    # table, say, which was returned as ciphertext and looked corrupt.
    return _looks_encrypted(raw, basename)


def _dds_rest_after_lz4_first_mip(header: bytes, payload_body: bytes,
                                  m1: int, first_len: int) -> bytes:
    """The raw mips that follow an LZ4 first mip in a DDS partial payload.

    A Pearl Abyss partial payload (``_build_dds_partial_payload``) is the
    header, the first mip as ``m1`` bytes of LZ4, then every later mip (and
    array slice) raw, then CDUMM's zero padding. The LZ4 block decodes to
    the first mip only, so without this the entry lost every later mip: a
    64x64 DXT5 with 3 mips came back 4,224 bytes instead of 5,504.

    Returns the bytes the header says follow the first mip, or ``b""`` when
    the header does not describe a first mip of ``first_len`` bytes or the
    payload is too short to hold the rest (then nothing changes).
    """
    from cdumm.archive.overlay_builder import dds_plain_layout

    layout = dds_plain_layout(header)
    if layout is None or len(header) < 40:
        return b""
    hs, mip_sizes, plain_size = layout
    m2 = struct.unpack_from("<I", header, 36)[0]
    if hs != len(header) or first_len != mip_sizes[0] or m2 != first_len:
        return b""
    rest = plain_size - hs - first_len
    tail = payload_body[m1:m1 + rest]
    return tail if rest > 0 and len(tail) == rest else b""


def _dds_from_per_mip_payload(raw: bytes) -> bytes | None:
    """Decode a DDS stored the way the game's own archives store it, or
    ``None`` when ``raw`` is not that form.

    There ``dwReserved1[k]`` is the stored size of mip ``k`` for each of the
    first four mips: LZ4 when smaller than the mip, plain when equal. Later
    mips are plain. (CDUMM's own payload has the first mip's plain size in
    slot 1 instead, see :func:`_dds_rest_after_lz4_first_mip`.) Reading only
    the first chunk lost every later mip while the header kept describing
    them.

    The result is the whole plain texture. Its sizes are updated to the
    plain ones: the old ones describe chunks that are no longer there.
    """
    from cdumm.archive.pathc_handler import _dds_surface_layout

    layout = _dds_surface_layout(raw)
    if layout is None:
        return None
    hs, mip_sizes, surfaces = layout
    if hs != 128 or surfaces != 1:
        return None        # DX10 (kept as stored), array or cube map
    n = min(4, len(mip_sizes))
    m = struct.unpack_from("<4I", raw, 32)
    if (not 0 < m[0] < mip_sizes[0] or any(m[n:])
            or any(not 0 < m[k] <= mip_sizes[k] for k in range(1, n))):
        return None
    end = hs + sum(m[:n]) + sum(mip_sizes[n:])
    if len(raw) < end or any(raw[end:]):
        return None
    out = bytearray(raw[:hs])
    pos = hs
    for size, stored in zip(mip_sizes, m[:n]):
        chunk = raw[pos:pos + stored]
        pos += stored
        if stored < size:
            try:
                chunk = lz4_decompress(chunk, size)
            except Exception:  # noqa: BLE001 - not LZ4, so not this form
                return None
            if len(chunk) != size:
                return None
        out += chunk
    out += raw[pos:end]
    struct.pack_into("<4I", out, 32, *(mip_sizes + [0, 0, 0])[:4])
    return bytes(out)


def decompress_entry(raw: bytes, entry: PazEntry) -> bytes:
    """Decompress raw PAZ entry bytes based on the entry's compression type.

    Handles type 0x01 (DDS split: 128-byte header + LZ4 body, where an LZ4
    first mip is followed by the later mips raw), type 0x02 (fully LZ4
    compressed), and uncompressed entries.
    Detects encryption automatically and corrects entry._encrypted_override.
    """
    basename = os.path.basename(entry.path)

    if entry.compression_type == 1:
        per_mip = _dds_from_per_mip_payload(raw)
        if per_mip is not None:
            return per_mip
        DDS_HEADER_SIZE = 128
        header = raw[:DDS_HEADER_SIZE]
        compressed_body = raw[DDS_HEADER_SIZE:]
        body_orig_size = entry.orig_size - DDS_HEADER_SIZE

        # The DDS header may store the inner LZ4 compressed size at offset 32.
        # When comp_size == orig_size (padded DDS), the full body includes
        # LZ4 data + zero padding. Use the header field to read only the
        # actual LZ4 bytes, falling back to the full body if not available.
        inner_comp_size = 0
        if len(header) >= 36:
            inner_comp_size = struct.unpack_from("<I", header, 32)[0]
        if inner_comp_size > 0 and inner_comp_size < len(compressed_body):
            lz4_input = compressed_body[:inner_comp_size]
        else:
            lz4_input = compressed_body

        try:
            body = lz4_decompress(lz4_input, body_orig_size)
            if lz4_input is not compressed_body:
                body += _dds_rest_after_lz4_first_mip(
                    header, compressed_body, inner_comp_size, len(body))
        except Exception:
            # Retry with full body (vanilla entries without header field)
            if lz4_input is not compressed_body:
                try:
                    body = lz4_decompress(compressed_body, body_orig_size)
                except Exception:
                    try:
                        decrypted = decrypt(compressed_body, basename)
                        body = lz4_decompress(decrypted, body_orig_size)
                        if not entry._encrypted_override:
                            logger.info("Corrected encrypted flag for %s (DDS split, actually encrypted)",
                                        entry.path)
                            entry._encrypted_override = True
                    except Exception:
                        # All decompression failed, DX10 multi-mip raw passthrough
                        logger.info("DDS %s: returning raw (DX10 multi-mip)", entry.path)
                        return raw
            else:
                try:
                    decrypted = decrypt(compressed_body, basename)
                    body = lz4_decompress(decrypted, body_orig_size)
                    if not entry._encrypted_override:
                        logger.info("Corrected encrypted flag for %s (DDS split, actually encrypted)",
                                    entry.path)
                        entry._encrypted_override = True
                except Exception:
                    # All decompression failed, DX10 multi-mip raw passthrough
                    logger.info("DDS %s: returning raw (DX10 multi-mip)", entry.path)
                    return raw
        return header + body

    # Types 3 (zlib) and 4 (QuickLZ) are declared in the PAMT flags but
    # not implemented anywhere in CDUMM. Falling through used to treat
    # them as raw bytes while the flags still said "compressed", which
    # corrupts the slot on repack. Refuse loudly instead; callers turn
    # this into a per-file error.
    if entry.compression_type in (3, 4):
        raise ValueError(
            f"unsupported compression type {entry.compression_type} "
            f"for {entry.path}")

    if entry.compressed and entry.compression_type == 2:
        if entry._encrypted_override is None \
                and entry.encryption_type == CHACHA20:
            with contextlib.suppress(Exception):    # (marked wrongly)
                result = lz4_decompress(
                    decrypt(raw, basename), entry.orig_size)
                if len(result) == entry.orig_size:
                    entry._encrypted_override = True
                    return result
        try:
            result = lz4_decompress(raw, entry.orig_size)
        except Exception:
            decrypted = decrypt(raw, basename)
            result = lz4_decompress(decrypted, entry.orig_size)
            if not entry._encrypted_override:
                logger.info("Corrected encrypted flag for %s (was False, actually encrypted)",
                            entry.path)
                entry._encrypted_override = True
            return result
        if entry._encrypted_override is None and entry.encrypted:
            # False-positive scenario: an archive without the mark, where
            # PazEntry.encrypted guesses from the extension (.xml / .css /
            # .html / .js), or with a wrong one. This entry decoded
            # with plain LZ4 and NO decryption, so the payload is
            # stored as plaintext and the heuristic guessed wrong.
            # Clear the override so repack does not ChaCha20-encrypt
            # a plaintext slot (the game would then read cipher bytes
            # where it expects plaintext).
            logger.info(
                "Corrected encrypted flag for %s (heuristic said "
                "encrypted, plain LZ4 decode succeeded)", entry.path)
            entry._encrypted_override = False
        return result

    encrypted = _stored_encrypted(raw, entry, basename)
    if encrypted != entry.encrypted:
        logger.info(
            "Corrected encrypted flag for %s (stored uncompressed, %s)",
            entry.path, "content is ChaCha20 ciphertext" if encrypted
            else "content is plain")
    entry._encrypted_override = encrypted
    return decrypt(raw, basename) if encrypted else raw


def _extract_from_paz(entry: PazEntry, paz_path: str | None = None) -> bytes:
    """Read a file entry from its PAZ archive and return decompressed plaintext.

    Args:
        entry: PAMT entry describing the file location and format
        paz_path: override PAZ file path (default: entry.paz_file).
                  Use when reading from a mod's PAZ copy instead of the game file.

    If the PAMT encrypted flag is wrong (file is actually encrypted),
    corrects entry.encrypted so repack_entry_bytes will re-encrypt.

    Handles compression type 0x01 (128-byte DDS header + LZ4 body)
    and type 0x02 (fully LZ4 compressed).
    """
    with open(paz_path or entry.paz_file, "rb") as f:
        f.seek(entry.offset)
        raw = f.read(entry.comp_size)
    return decompress_entry(raw, entry)


# Patterns shorter than this must be UNIQUE in the searched range for
# the simple scan tier to relocate them; >= this length the pattern is
# effectively unique and nearest-match is safe.
_SHORT_PATTERN_UNIQUE_LIMIT = 12


def _pattern_scan(
    data: bytearray,
    original_offset: int,
    original_bytes: bytes,
    vanilla_data: bytes | None = None,
) -> int | None:
    """Find the relocated position of original_bytes in data.

    Delegates to Rust cdumm_native.pattern_scan when available.
    Two-tier approach (matching DMM's pattern scan engine):
    1. Contextual scan: grab a context window from vanilla around the
       original offset, search data for that unique fingerprint.
    2. Simple scan: search for original_bytes directly. Short patterns
       (<4 bytes) limited to ±512 bytes to prevent false matches.

    Returns new offset or None if not found/ambiguous.

    Uniqueness guard for short patterns (<12 bytes): a 4-byte
    ``original`` (a float, a count) recurs thousands of times in a
    data table, and "nearest match to the stale offset" silently
    patches the wrong record. Short patterns therefore must occur
    exactly once in the searched range to relocate; long patterns
    (>=12 bytes) are effectively unique and keep the nearest-match
    behavior.
    """
    try:
        import cdumm_native
        result = cdumm_native.pattern_scan(
            bytes(data), original_offset, original_bytes, vanilla_data)
        if result is not None:
            # Post-condition mirroring the Python fallback's simple-tier
            # uniqueness rule: refuse a short-pattern relocation unless
            # the pattern occurs exactly once in the whole buffer.
            if (result != original_offset
                    and 0 < len(original_bytes)
                    < _SHORT_PATTERN_UNIQUE_LIMIT
                    and bytes(data).count(original_bytes) != 1):
                logger.warning(
                    "Pattern scan (native): short pattern (%dB) is not "
                    "unique in the buffer; refusing relocation from "
                    "0x%X rather than guessing the record",
                    len(original_bytes), original_offset)
                return None
            logger.info("Pattern scan (native): offset 0x%X → 0x%X (delta %+d)",
                        original_offset, result, result - original_offset)
        return result
    except ImportError:
        pass

    # ── Python fallback ──
    data_bytes = bytes(data)

    if vanilla_data and original_offset < len(vanilla_data):
        for ctx_size in (24, 16, 12, 8):
            ctx_start = max(0, original_offset - ctx_size)
            ctx_end = min(len(vanilla_data),
                          original_offset + len(original_bytes) + ctx_size)
            if ctx_end - ctx_start < ctx_size:
                continue
            context = vanilla_data[ctx_start:ctx_end]
            patch_rel = original_offset - ctx_start
            matches = []
            pos = 0
            while True:
                idx = data_bytes.find(context, pos)
                if idx == -1:
                    break
                matches.append(idx)
                pos = idx + 1
            if len(matches) == 1:
                new_offset = matches[0] + patch_rel
                if new_offset + len(original_bytes) <= len(data):
                    logger.info("Pattern scan (contextual, %dB): offset 0x%X → 0x%X (delta %+d)",
                                len(context), original_offset, new_offset,
                                new_offset - original_offset)
                    return new_offset

    pattern = original_bytes
    if not pattern:
        return None  # empty pattern = no relocation possible
    if len(pattern) < 4:
        window = 512
        scan_start = max(0, original_offset - window)
        scan_end = min(len(data_bytes), original_offset + window)
    else:
        scan_start = 0
        scan_end = len(data_bytes)

    best_match = None
    best_dist = float('inf')
    match_count = 0
    pos = scan_start
    while True:
        idx = data_bytes.find(pattern, pos, scan_end)
        if idx == -1:
            break
        match_count += 1
        dist = abs(idx - original_offset)
        if dist < best_dist:
            best_dist = dist
            best_match = idx
        pos = idx + 1

    # Simple-tier uniqueness rule: short patterns must match exactly
    # once in the searched range. Picking the match nearest the stale
    # offset is only safe for long patterns; a short recurring value
    # would silently relocate onto the wrong record.
    if (len(pattern) < _SHORT_PATTERN_UNIQUE_LIMIT
            and match_count > 1):
        logger.warning(
            "Pattern scan (simple): short pattern (%dB) matched %d "
            "times in the searched range; refusing relocation from "
            "0x%X rather than guessing the record",
            len(pattern), match_count, original_offset)
        return None

    if best_match is not None and best_match != original_offset:
        logger.info("Pattern scan (simple): offset 0x%X → 0x%X (delta %+d)",
                     original_offset, best_match, best_match - original_offset)
        return best_match

    return None


def _build_name_offsets_generic(pabgb_bytes: bytes,
                                 pabgh_bytes: bytes,
                                 key_size: int | None = None,
                                 ) -> dict[str, int] | None:
    """Generic name→body-offset resolver for any .pabgb where each entry
    begins with ``entry_key`` (u32 or u16) + ``u32 name_len`` + UTF-8
    ``name``.

    This is the standard PABGB record layout, characterinfo, iteminfo,
    and most other Crimson Desert data tables follow it. Returns a dict
    mapping entry name to the absolute body offset the patch's
    ``rel_offset`` is anchored against (which is the same offset the
    .pabgh index stores, i.e. the start of the record before the key).

    ``key_size`` is an optional hint (2 or 4) from callers that already
    ran ``parse_pabgh_index``. Without a hint the u32 layout is tried
    first; if it yields zero entries, the u16-keyed layout (storeinfo
    and other inventory-style tables: 6-byte index entries, name_len
    at entry offset+2) is retried, so scalar patches on u16-keyed
    tables can still anchor by name instead of dying "unresolvable
    offset".

    Returns None if the formats don't match (caller falls back to
    absolute-offset mode).
    """
    widths: tuple[int, ...] = (key_size,) if key_size in (2, 4) else (4, 2)
    for eid_size in widths:
        result = _build_name_offsets_for_key_width(
            pabgb_bytes, pabgh_bytes, eid_size)
        if result:
            return result
    return None


def _build_name_offsets_for_key_width(
        pabgb_bytes: bytes, pabgh_bytes: bytes,
        eid_size: int) -> dict[str, int] | None:
    """One key-width pass of :func:`_build_name_offsets_generic`.

    .pabgh layout: ``u16 count`` + count x (``key`` of ``eid_size``
    bytes + ``u32 offset``). Entry layout in .pabgb: ``key`` of
    ``eid_size`` bytes + ``u32 name_len`` + name + record fields.
    """
    stride = eid_size + 4
    head = eid_size + 4
    try:
        if len(pabgh_bytes) < 2:
            return None
        count = struct.unpack_from("<H", pabgh_bytes, 0)[0]
        if count == 0 or 2 + count * stride > len(pabgh_bytes) + 16:
            return None
        name_to_offset: dict[str, int] = {}
        for i in range(count):
            pos = 2 + i * stride
            if pos + stride > len(pabgh_bytes):
                break
            # .pabgh stores (key, u32 offset). Offset points at
            # the entry's start in .pabgb. The entry layout:
            #   entry_key (eid_size bytes)
            #   u32 name_len
            #   char[name_len] name
            #   ... (record-specific fields)
            offset = struct.unpack_from(
                "<I", pabgh_bytes, pos + eid_size)[0]
            if offset + head > len(pabgb_bytes):
                continue
            name_len = struct.unpack_from(
                "<I", pabgb_bytes, offset + eid_size)[0]
            if name_len == 0 or name_len > 100_000:
                continue
            name_end = offset + head + name_len
            if name_end > len(pabgb_bytes):
                continue
            try:
                name = pabgb_bytes[offset + head:name_end].decode(
                    "utf-8", errors="strict")
            except (UnicodeDecodeError, ValueError):
                continue
            if not name or any(c == "\x00" for c in name[:1]):
                continue
            # JMM/SWISS Knife export convention: `rel_offset` is anchored
            # AFTER the name string so mods don't have to track per-record
            # name-length shifts. Verified against ExtraSockets: for
            # Scalaphynion_Fabric_Armor with rel=357, expected bytes
            # 03000000 live at record_start+8+name_len+357, not at
            # record_start+357.
            name_to_offset[name] = name_end
        return name_to_offset if name_to_offset else None
    except Exception as e:
        logger.debug("generic name-offset build failed (key_size=%d): %s",
                     eid_size, e)
        return None


def _pabgh_key_size_hint(game_file: str,
                         pabgh_bytes: bytes) -> int | None:
    """Derive the PABGH key width (2 or 4) for ``game_file`` via
    ``parse_pabgh_index``, or None when it can't be determined. Used to
    steer :func:`_build_name_offsets_generic` toward the right entry
    layout (u16-keyed tables like storeinfo put name_len at offset+2).
    """
    try:
        from cdumm.semantic.parser import parse_pabgh_index
        table_name = os.path.basename(game_file).rsplit(".", 1)[0]
        ks, offsets = parse_pabgh_index(pabgh_bytes, table_name)
        if offsets and ks in (2, 4):
            return ks
    except Exception as e:
        logger.debug("pabgh key-size hint failed for %s: %s",
                     game_file, e)
    return None


def _record_offsets_for_v2(game_file: str, pabgh_bytes: bytes
                           ) -> tuple[int, dict[int, int]]:
    """``parse_pabgh_index`` for the record-relative patches of a v2 mod.

    Those patches are measured from a key-first record. A game 2.06
    header gives no offsets: parse_pabgh_index reads one now, and this
    keeps its offsets out of a writer that would misplace every patch.
    """
    from cdumm.semantic.parser import parse_pabgh_index
    from cdumm.semantic.record_header import (
        key_ordinal_refusal,
        looks_key_ordinal,
    )
    table_name = os.path.basename(game_file).rsplit(".", 1)[0]
    key_size, offsets = parse_pabgh_index(pabgh_bytes, table_name)
    if looks_key_ordinal(pabgh_bytes):
        logger.warning("%s", key_ordinal_refusal(os.path.basename(game_file)))
        return key_size, {}
    return key_size, offsets


def _build_name_offsets_for_v2(game_file: str, pabgb_bytes: bytes,
                               pabgh_bytes: bytes,
                               key_size: int | None = None,
                               ) -> dict[str, int] | None:
    """Build a name→body-offset map for v2 entry-anchored patches.

    characterinfo.pabgb uses a dedicated SWISS Knife parser (we extract
    localization metadata + boolean blocks there). For every other
    .pabgb we fall back to the generic resolver, which handles the
    standard ``u32 key + u32 name_len + name`` entry header.

    Returns None when the formats don't match so the caller can log
    a clear error instead of silently applying at offset 0, which was
    the root cause of ExtraSockets and RingEarringGearSockets crashing
    the game: mod patches use ``entry`` + ``rel_offset`` anchored
    against iteminfo.pabgb's body layout, but without a name-offset
    map the apply path treated ``rel_offset`` as absolute and wrote
    to random positions in the file, leaving 217/884 patches failing
    and the rest writing to wrong bytes.

    A game 2.06 header gives None: its records carry no name, and every
    builder here reads one out of the record, key first. All three
    callers (Import, mount, convert) take the refusal from here.
    """
    from cdumm.semantic.record_header import (
        key_ordinal_refusal,
        looks_key_ordinal,
    )
    if looks_key_ordinal(pabgh_bytes):
        logger.warning("%s", key_ordinal_refusal(os.path.basename(game_file)))
        return None
    base = os.path.basename(game_file).lower()
    if base.startswith("characterinfo."):
        try:
            from cdumm.archive.format_parsers.characterinfo_full_parser import (
                build_name_to_body_offset,
            )
            return build_name_to_body_offset(pabgb_bytes, pabgh_bytes)
        except Exception as e:
            logger.warning("v2 name-offset build failed for %s: %s", game_file, e)
            return None
    result = _build_name_offsets_generic(
        pabgb_bytes, pabgh_bytes, key_size=key_size)
    if result is None:
        logger.warning("v2 generic name-offset build failed for %s", game_file)
    return result


def fixup_pabgh_after_inserts(pabgh: bytes,
                              inserts: list[tuple[int, int]]) -> bytes:
    """Shift entry pointers in a .pabgh by the total insert size that falls
    before each entry.

    Ports JMM V9.9.1 ``FixupPabghAfterInserts`` (ModManager.cs:855). Handles
    the two 8-byte-entry pabgh variants (2-byte ushort header and 4-byte uint
    header). The 6-byte-entry variant is left alone, JMM skips it too.

    ``inserts`` is a list of ``(original_offset, size)`` tuples referring to
    absolute byte positions in the PRE-insert .pabgb. Any pabgh pointer at
    or past an insert offset is shifted by that insert's size.

    Returns a new bytes object with the fixups applied (or the input bytes
    unchanged if there's nothing to do or the format doesn't match).
    """
    if not inserts or len(pabgh) < 2:
        return pabgh

    arr = bytearray(pabgh)
    # Format detection mirrors JMM: if ushort header and arr length fits a
    # tail of 8*count plus up to 16 padding bytes, treat as format 2.
    ushort_count = struct.unpack_from("<H", arr, 0)[0]
    fmt2 = (ushort_count > 0
            and 2 + ushort_count * 8 <= len(arr)
            and 2 + ushort_count * 8 >= len(arr) - 16)
    if fmt2:
        entry_count = ushort_count
        header_prefix = 2
    else:
        if len(arr) < 4:
            return pabgh
        entry_count = struct.unpack_from("<I", arr, 0)[0]
        header_prefix = 4

    entry_stride = 8
    max_by_len = (len(arr) - header_prefix) // entry_stride
    if entry_count > max_by_len:
        entry_count = max_by_len

    # Pre-sort inserts ascending so we can early-break.
    sorted_inserts = sorted(inserts, key=lambda x: x[0])
    shifted = 0
    for i in range(entry_count):
        pos = header_prefix + i * entry_stride
        if pos + entry_stride > len(arr):
            break
        ptr = struct.unpack_from("<I", arr, pos + 4)[0]
        delta = 0
        for ins_off, ins_size in sorted_inserts:
            if ins_off <= ptr:
                delta += ins_size
            else:
                break
        if delta:
            struct.pack_into("<I", arr, pos + 4, ptr + delta)
            shifted += 1
    logger.info("PABGH fixup: %d/%d entry offsets shifted (+%d bytes total)",
                shifted, entry_count, sum(sz for _, sz in inserts))
    return bytes(arr)


def _intersects_written_ranges(pos: int, length: int,
                                ranges: list[tuple[int, int]]) -> bool:
    """Return True if [pos, pos+length) overlaps any (start, end) range."""
    end = pos + length
    for start, stop in ranges:
        if pos < stop and start < end:
            return True
    return False


def filter_changes_by_tainted_mods(
    changes: list[dict],
    vanilla: bytes,
    signature: str | None = None,
    name_offsets: dict[str, int] | None = None,
    skipped_out: list | None = None,
) -> list[dict]:
    """All-or-nothing-per-mod gate (Faisal 2026-05-04).

    Group ``changes`` by ``_source_mod_id``. For each tagged mod,
    apply that mod's changes to a scratch copy of ``vanilla`` via
    ``_apply_byte_patches`` , if any change registers a skip, mark
    the whole mod as tainted.

    Return a new changes list with every tainted mod's changes
    removed. For each removed change, append a synthetic skip entry
    to ``skipped_out`` so the per-mod skip count + tooltip reflect
    the full set of dropped changes (not just the trigger mismatch).

    Untagged changes (no ``_source_mod_id``) , chiefly the Format 3
    whole-table merged dispatch , pass through untouched. Per-change
    skip policy still runs against them in the actual apply pass.

    Of a mod that allows a part of its changes (``PARTIAL_TAG``) only those
    that don't fit go.
    """
    by_mod: dict[int, list[dict]] = {}
    for c in changes:
        mid = c.get("_source_mod_id")
        if mid is None:
            continue
        by_mod.setdefault(int(mid), []).append(c)

    # Map each source change dict (by id) to a stable token so the
    # dry-run's real skip entries can be paired back with their
    # originating change. id() is stable for the lifetime of this
    # function call, which is all we need.
    change_to_token: dict[int, str] = {}
    for mid, mod_changes in by_mod.items():
        for i, c in enumerate(mod_changes):
            change_to_token[id(c)] = f"{mid}:{i}"

    # Per-mod dry-run. Tokenized copies carry _dry_run_token so the
    # _record_skip helper inside _apply_byte_patches can stamp it on
    # each real mismatch entry. Originals are NOT mutated.
    tainted_real_skips: dict[int, list[dict]] = {}
    unread: set[int] = set()
    for mid, mod_changes in by_mod.items():
        scratch = bytearray(vanilla)
        test_skipped: list[dict] = []
        tokenized = []
        for c in mod_changes:
            tc = dict(c)
            tc["_dry_run_token"] = change_to_token[id(c)]
            tokenized.append(tc)
        try:
            _apply_byte_patches(
                scratch, tokenized, signature=signature,
                vanilla_data=vanilla, name_offsets=name_offsets,
                skipped_out=test_skipped)
        except Exception:
            tainted_real_skips[mid] = []
            unread.add(mid)
            continue
        if test_skipped:
            tainted_real_skips[mid] = test_skipped

    if not tainted_real_skips:
        return list(changes)

    # Index real skip entries by their dry-run token so the second
    # pass can look up "did this specific change actually mismatch?"
    # in O(1).
    real_by_token: dict[str, dict] = {}
    for entries in tainted_real_skips.values():
        for e in entries:
            tok = e.get("_dry_run_token")
            if tok:
                real_by_token[tok] = e

    clean: list[dict] = []
    for c in changes:
        mid = c.get("_source_mod_id")
        if mid is not None and int(mid) in tainted_real_skips and not (
                c.get(PARTIAL_TAG) and int(mid) not in unread
                and change_to_token.get(id(c)) not in real_by_token):
            if skipped_out is not None:
                tok = change_to_token.get(id(c))
                real = real_by_token.get(tok) if tok else None
                if real is not None:
                    # Trigger entry: keep the real offset/actual/
                    # expected/reason from the dry-run. Strip the
                    # internal token before it escapes.
                    out = {k: v for k, v in real.items()
                           if k != "_dry_run_token"}
                    skipped_out.append(out)
                else:
                    # Drag-along: this change matched vanilla but
                    # gets dropped because a sibling in the same mod
                    # did not. Synthetic entry keeps the badge count
                    # honest.
                    skipped_out.append({
                        "label": c.get("label", "")
                                  or c.get("entry", ""),
                        "expected": c.get("original", ""),
                        "actual": "",
                        "offset": -1,
                        "reason": (
                            "mod skipped: another patch in this mod "
                            "did not match"),
                        "_source_mod_id": int(mid),
                        "_target_file": c.get("_target_file", ""),
                    })
        else:
            clean.append(c)
    return clean


def _rebuild_f3_whole_table(change: dict, current: bytes) -> bytes | None:
    """Re-run a whole-table Format 3 writer against the bytes actually
    in the apply buffer.

    The prebuilt change was generated from vanilla; when the buffer
    diverges from vanilla (contaminated backup, other mods' edits) the
    strict original-bytes compare fails for the FULL table even though
    the intents themselves would apply cleanly. The change carries its
    raw intents under ``_f3_rebuild`` so the writer can rebuild on top
    of whatever is really there. Returns the new table bytes, or None
    when the rebuild is not possible (parse failure, unknown table) so
    the caller falls back to the normal mismatch handling.
    """
    info = change.get("_f3_rebuild") or {}
    table = info.get("table")
    raw_intents = info.get("intents") or []
    if not table or not raw_intents:
        return None
    try:
        from cdumm.engine.format3_handler import Format3Intent
        intents = [
            Format3Intent(entry=r.get("entry", ""), key=r.get("key"),
                          field=r.get("field"), op=r.get("op", "set"),
                          new=r.get("new"), old=r.get("old"))
            for r in raw_intents
        ]
        if table == "iteminfo":
            from cdumm.engine.iteminfo_writer import (
                build_iteminfo_intent_change,
            )
            # Pass the vanilla .pabgh so the rebuild uses index-framed
            # record parsing (the sniff walk swallows large-key
            # records, audit M12) AND so the writer's index pre-flight
            # refuses a size-diverged live buffer, whose prebuilt
            # .pabgh companion in the change stream would no longer
            # track the rebuilt table (release-review finding 3,
            # 2026-06-11). Older changes without the header fall back
            # to the sniff walk, same as before.
            header_hex = info.get("header") or ""
            rebuilt = build_iteminfo_intent_change(
                current, intents,
                vanilla_header=(bytes.fromhex(header_hex)
                                if header_hex else None))
        elif table == "skill":
            from cdumm.engine.skill_writer import build_skill_intent_change
            header_hex = info.get("header") or ""
            rebuilt = build_skill_intent_change(
                current, bytes.fromhex(header_hex), intents)
        else:
            return None
        if not rebuilt:
            return None
        # A rebuild against a SAME-SIZE diverged buffer produces the
        # same record offsets as the prebuilt change, so any companion
        # it emits is byte-identical to the one already riding in the
        # change stream for <table>.pabgh; drop the duplicate. The
        # size-diverged case never reaches here (the writer's index
        # pre-flight refuses it above).
        rebuilt.pop("_pabgh_companion", None)
        patched_hex = rebuilt.get("patched") or ""
        return bytes.fromhex(patched_hex) if patched_hex else None
    except Exception as e:
        logger.warning(
            "whole-table %s rebuild against live buffer failed: %s",
            table, e)
        return None


#: On a change: the ``signature`` of the patch it is from ("" for none).
SIGNATURE_TAG = "_signature"

#: On a change: its mod allows that only a part of its changes is made.
PARTIAL_TAG = "_partial"

#: On a change: where its offset counts from (``_signature_ends`` only).
_BASE = "_offset_base"

NO_SIGNATURE = "the file doesn't have the mod's signature"


def literal_offset(raw: object) -> int:
    """A change's ``offset`` as a number. Mods write it as one, or as text:
    ``30``, ``0x1E``, and what isn't either is hex without the 0x: ``1E``."""
    try:
        return int(raw, 0) if isinstance(raw, str) else int(raw)
    except (ValueError, TypeError, OverflowError):
        return int(str(raw), 16)


def own_signature(patch: dict) -> list[dict]:
    """``patch``'s changes, each marked with the patch's ``signature``, so
    they can be made together with other patches of the same file."""
    sig = str(patch.get("signature") or "")
    return [{**{k: v for k, v in c.items() if k != _BASE},
             SIGNATURE_TAG: sig} if isinstance(c, dict) else c
            for c in patch.get("changes") or []]


def _signed_by(change: dict) -> tuple[str, str]:
    """(mod id, signature) of a marked change."""
    return str(change.get("_source_mod_id")), change[SIGNATURE_TAG]


def _signature_ends(data: bytes, changes: list[dict], **how
                    ) -> dict[tuple, int | None]:
    """Where the offsets of the marked ``changes`` (``SIGNATURE_TAG``) count
    from: ``{(mod id, signature): offset in data}``, None when the
    signature isn't in it.

    That is the end of the signature, or the start of the file when none of
    the mod's changes with that signature fit there and one whose original
    bytes are known does as a plain offset (some mods carry a signature
    their offsets don't count from, #53, #54), or when it isn't hex.
    """
    groups: dict[tuple, list[dict]] = {}
    for c in changes:
        if c.get(SIGNATURE_TAG):
            groups.setdefault(
                _signed_by(c), []).append(
                    {k: v for k, v in c.items() if k != SIGNATURE_TAG})
    out: dict[tuple, int | None] = {}
    for key, own in groups.items():
        try:
            sig = bytes.fromhex(key[1])
        except ValueError:
            logger.warning("Signature %r of mod %s isn't hex: its offsets "
                           "are read as plain ones", key[1][:60], key[0])
            out[key] = 0
            continue
        at = data.find(sig)
        if at < 0:
            logger.error("Signature %s of mod %s isn't in the file "
                         "(%d bytes)", key[1][:40], key[0], len(data))
            out[key] = None
            continue
        out[key] = at + len(sig)
        # made on their own, to see which way of counting fits
        if not _apply_byte_patches(bytearray(data), [
                {**c, _BASE: out[key]} for c in own], **how)[0] \
                and _apply_byte_patches(bytearray(data), [
                    c for c in own if c.get("original")], **how)[0]:
            logger.warning("The offsets of mod %s don't count from its "
                           "signature: read as plain ones", key[0])
            out[key] = 0
    return out


#: What one change does to the file as the game has it: at which offset, how
#: many bytes it takes out there, and the bytes it puts in
Piece = tuple[int, int, bytes]


def places_of(pieces: list[Piece]) -> list[tuple[int, int]] | None:
    """Where ``pieces`` wrote, from start to end. ``None`` when one takes out
    more or fewer bytes than it puts in: what follows has moved then, also
    when another one evens out the file's size."""
    if any(old != len(new) for _, old, new in pieces):
        return None
    return [(at, at + old) for at, old, _ in pieces]


#: What one mod makes of a file: the whole of it, and its pieces
Layer = tuple[bytes, list[Piece]]


def _each_mods(plaintext: bytes, changes: list[dict]
               ) -> dict[int, Layer] | None:
    """What each mod's ``changes`` make of the file by themselves, the best
    mod's last. ``None`` when they can't be put together by place: only one
    mod, one moves bytes, or one doesn't fit."""
    by_mod: dict[int, list[dict]] = {}
    for c in changes:
        mod = c.get("_source_mod_id")
        if mod is None:
            return None
        by_mod.setdefault(int(mod), []).append(c)
    if len(by_mod) < 2:
        return None
    out: dict[int, Layer] = {}
    for mod, its in by_mod.items():
        data = bytearray(plaintext)
        pieces: list[Piece] = []
        skipped: list[dict] = []
        _apply_byte_patches(data, its, vanilla_data=plaintext,
                            skipped_out=skipped, pieces_out=pieces)
        if skipped or places_of(pieces) is None:
            return None
        out[mod] = bytes(data), pieces
    return out


def laid_over(game: bytes, layers: Iterable[Layer], text: bool) -> bytes:
    """``game`` with every mod's pieces, a later layer's over an earlier's.

    Pieces that share no byte all go in. Where two share some, a number both
    change is the later one's with all its bytes, and in a text a word: 200
    and 1000 would make 968. Where the numbers are the file doesn't say. A
    byte both change is taken to be of one number, of at most four bytes, and
    so are four bytes of a piece below that starts earlier.
    Two pieces that start at one place are about the same thing, and there
    the later one's counts as it is.
    """
    from cdumm.engine.runtime_apply import IN_WORD
    out = bytearray(game)
    wrote = [0] * len(game)             # by which layer; 0 is the game
    below: list[tuple[int, bytes, list[tuple[int, int]], int]] = []

    def word(start: int, end: int, a: int, b: int) -> tuple[int, int]:
        """``a`` to ``b`` of a piece, out to whole words"""
        def in_word(i: int) -> bool:
            return any(v[i] in IN_WORD for v in (own, game, out))
        while a > start and in_word(a) and in_word(a - 1):
            a -= 1
        while b < end and in_word(b) and in_word(b - 1):
            b += 1
        return a, b

    def numbers(start: int, end: int, a: int, b: int, its: bytes
                ) -> tuple[int, int]:
        """``a`` to ``b`` of a piece, out to steps of four bytes. What is
        over at its start and as the game has it only shows the place."""
        first = start
        if end - start > 4 and its.startswith(
                game[start:start + (end - start) % 4], start):
            first += (end - start) % 4
        return (start if a < first else first + (a - first) // 4 * 4,
                first if b <= first else
                min(end, first - (first - b) // 4 * 4))

    def reached(a: int, b: int) -> Iterable[tuple[int, bytes, int, int]]:
        """The pieces of the layers below with bytes from ``a`` to ``b``"""
        for layer, its, places, longest in below:
            for i in range(bisect.bisect_left(places, (a - longest, 0)),
                           bisect.bisect_left(places, (b, 0))):
                if places[i][1] > a:
                    yield layer, its, *places[i]

    def both_change(its: bytes, a: int, b: int) -> bool:
        return any(own[i] != game[i] != its[i] for i in range(a, b))

    for layer, (own, pieces) in enumerate(layers, 1):
        mine = sorted({(at, at + old) for at, old, _ in pieces})
        for start, end in mine:
            if not any(wrote[start:end]):
                continue
            parts = [(start, min(end, e))
                     for _, _, s, e in reached(start, end) if s == start]
            b = start
            while b < end:
                if own[b] == game[b]:
                    b += 1
                    continue
                a, b = word(start, end, b, b + 1) if text \
                    else numbers(start, end, b, b + 1, own)
                # Four bytes in a lower piece that starts earlier are one
                # number, also when the two change different bytes of it:
                # 2.0 over 1.0 would make 4.0
                if text or any(
                        both_change(its, max(a, s), min(b, e))
                        or (b - a == 4 and s < start and b <= e
                            and its[a:b] != game[a:b])
                        for _, its, s, e in reached(a, b)):
                    parts.append((a, b))
                else:
                    parts += [(i, i + 1) for i in range(a, b)
                              if own[i] != game[i]]
            for a, b in parts:
                # What is left of a number below goes back to the game's
                for other, its, s, e in reached(a, b):
                    c, d = max(a, s), min(b, e)
                    if text:
                        c, d = word(s, e, c, d)
                    elif its[c:d] != game[c:d]:
                        low, high = numbers(s, e, c, d, its)
                        if end - start >= 4:    # has whole numbers itself
                            low, high = max(low, start), min(high, end)
                        # as far as its changed bytes go on without a gap
                        while c > low and its[c] != game[c] \
                                and its[c - 1] != game[c - 1]:
                            c -= 1
                        while d < high and its[d - 1] != game[d - 1] \
                                and its[d] != game[d]:
                            d += 1
                    for i in range(c, d):
                        if wrote[i] == other:
                            out[i] = own[i]
                out[a:b] = own[a:b]
                wrote[a:b] = [layer] * (b - a)
        for start, end in mine:
            for i in range(start, end):
                if not wrote[i]:
                    out[i], wrote[i] = own[i], layer
        below.append((layer, own, mine,
                      max((e - s for s, e in mine), default=0)))
    return bytes(out)


def _apply_byte_patches(data: bytearray, changes: list[dict],
                        signature: str | None = None,
                        vanilla_data: bytes | None = None,
                        record_offsets: dict[int, int] | None = None,
                        name_offsets: dict[str, int] | None = None,
                        inserts_out: list | None = None,
                        skipped_out: list | None = None,
                        pieces_out: list[Piece] | None = None) -> tuple[int, int, int]:
    """Apply byte patches to decompressed file data.

    If signature is provided, find it in data and treat change offsets
    as relative to the end of the signature match. Otherwise offsets
    are absolute. A change marked with its own patch's signature
    (``own_signature``) counts from that one instead.

    If vanilla_data is provided, enables contextual pattern scan for
    patches whose original bytes don't match at the expected offset
    (game update shifted the data).

    If record_offsets is provided (from pabgh index), changes with
    "record_key" + "relative_offset" resolve their offset via the
    record index instead of using the absolute "offset" field.

    If name_offsets is provided (v2 entry-anchored format, JMM V8+ /
    SWISS Knife style), changes with "entry" name + "rel_offset" resolve
    their offset via the name→body-offset map. This lets mods survive
    game updates that shuffle record keys but keep names stable.

    If ``skipped_out`` is a list, every patch that fails to apply
    appends a dict describing it: ``{label, expected, actual, offset,
    reason}``. Lets callers surface the per-patch skip details to the
    user (JMM-parity UX, JMM v9.9.3 prints these inline; CDUMM
    previously only debug-logged them so users thought silent skips
    meant the mod worked when in fact it didn't fully apply).

    If ``pieces_out`` is a list, every change that was made is added to it
    as a ``Piece`` of the file ``data`` was before.

    Stale-signature fallback: when ``signature`` is provided but every
    patch fails sig-relative AND would succeed against absolute
    offsets, the function falls back to absolute mode. This catches
    mods authored against absolute offsets that left a stale
    ``signature`` field in the JSON (Max Inventory Storage v1.04.02
    is the reference case from issues #54 / #53).

    Returns (applied_count, mismatched_count, relocated_count).
    """
    # Snapshot the original buffer so we can fall back to absolute-
    # offset interpretation if the signature-aware run produces zero
    # applies (mod has a stale signature field).
    _orig_data = bytes(data) if signature else None
    _orig_skipped_len = len(skipped_out) if skipped_out is not None else 0

    def _record_skip(change: dict, offset_val: int | None,
                     actual: bytes | None, reason: str) -> None:
        if skipped_out is None:
            return
        entry = {
            "label": change.get("label") or change.get("entry") or "",
            "expected": change.get("original", ""),
            "actual": actual.hex() if actual is not None else "",
            "offset": offset_val if offset_val is not None else -1,
            "reason": reason,
        }
        # Propagate the originating mod's id when the aggregator tagged
        # the change. Lets the apply pipeline attribute partial-skip
        # results back to a specific mod card for the post-apply badge.
        if "_source_mod_id" in change:
            entry["_source_mod_id"] = change["_source_mod_id"]
        # Same trick for the target game file so persist_skip_summary's
        # tooltip 'file' column can name the asset that failed (e.g.
        # iteminfo.pabgb) instead of leaving it blank.
        if "_target_file" in change:
            entry["_target_file"] = change["_target_file"]
        # Internal: propagate the all-or-nothing dry-run token so the
        # caller can match real mismatch entries back to their source
        # change. The token gets stripped before the entry escapes
        # filter_changes_by_tainted_mods. See H1 fix.
        if "_dry_run_token" in change:
            entry["_dry_run_token"] = change["_dry_run_token"]
        # Whole-table Format 3 changes use _source_mod_ids (plural,
        # list of ints) because one merged change represents many
        # mods. persist_skip_summary fans out per id. H3 fix.
        if "_source_mod_ids" in change:
            entry["_source_mod_ids"] = list(change["_source_mod_ids"])
        skipped_out.append(entry)
    mismatched = 0
    relocated = 0
    base_offset = 0
    if signature:
        try:
            sig_bytes = bytes.fromhex(signature)
        except ValueError as e:
            # Malformed signature (typo, "0x" prefix, odd length).
            # Treat as no signature so absolute offsets apply
            # naturally. Bug from round-5 systematic debugging.
            logger.warning(
                "Malformed signature hex %r (%s), treating as "
                "absent and using absolute offsets.",
                signature[:60], e)
            signature = None
            sig_bytes = None
        else:
            idx = bytes(data).find(sig_bytes)
            if idx < 0:
                logger.error("Signature %s not found in data (%d bytes)",
                             signature[:40] + "..." if len(signature) > 40 else signature,
                             len(data))
                return 0, 0, 0
            base_offset = idx + len(sig_bytes)
            logger.info("Signature found at offset %d, patches relative to %d",
                     idx, base_offset)

    applied = 0
    ends = _signature_ends(
        bytes(data), changes, vanilla_data=vanilla_data,
        record_offsets=record_offsets, name_offsets=name_offsets) \
        if any(c.get(SIGNATURE_TAG) for c in changes) else {}

    def _base_of(change) -> int | None:
        """Where its literal offset counts from, None for a signature the
        file lacks."""
        if _BASE in change:
            return change[_BASE]
        if SIGNATURE_TAG not in change:
            return base_offset
        return ends[_signed_by(change)] if change[SIGNATURE_TAG] else 0

    # Parse and sort all changes by offset (ascending) for single-pass
    # with cumulative delta tracking. This correctly handles interleaved
    # insert+replace ops where inserts shift subsequent offsets.
    def _resolve_all_offsets(change):
        """Return (primary, fallbacks), all resolvable offsets for a change.

        Priority matters for the offset-drift scenario: anchored offsets
        (record_key via pabgh index, entry name via current-game pabgb)
        are computed against the CURRENT game's structure, so they
        survive updates that shift bytes. Literal `offset` values are
        baked in at mod-author time and go stale. Preferring the
        literal would silently patch the wrong record whenever the mod
        ships both and the game has drifted (Codex 2026-04 regression
        report). BUT: if anchored resolves to bytes that don't match
        vanilla (generic name-resolver gets specific formats like
        multichangeinfo.pabgb wrong, the BRCC case), the apply loop
        falls through to the literal fallback. Both paths are always
        returned; the loop picks whichever one verifies.
        """
        resolved: list[int] = []

        # 1. record_key + relative_offset via pabgh index (anchored).
        record_key = change.get("record_key")
        if record_key is not None and record_offsets:
            try:
                key = int(record_key)
            except (ValueError, TypeError, OverflowError):
                key = None
                logger.debug("resolve_offsets: bad record_key %r (entry=%r)",
                             record_key, change.get("entry"))
            if key is not None:
                if key in record_offsets:
                    # record_offsets[key] is the record START. Prefer a
                    # record-start-relative offset (record_rel_offset) so
                    # name-less records resolve correctly; relative_offset /
                    # rel_offset are name_end/payload-relative (correct only
                    # for the entry-name path) and kept as a backward-compat
                    # fallback.
                    rel = change.get("record_rel_offset")
                    if rel is None:
                        rel = change.get("relative_offset")
                    if rel is None:
                        rel = change.get("rel_offset", 0)
                    try:
                        rel = int(rel, 0) if isinstance(rel, str) else int(rel)
                        resolved.append(record_offsets[key] + rel)
                    except (ValueError, TypeError, OverflowError):
                        logger.debug("resolve_offsets: bad relative_offset %r for key %d",
                                     rel, key)
                else:
                    logger.debug("resolve_offsets: record_key %d not in index (entry=%r)",
                                 key, change.get("entry"))

        # 2. v2 entry-anchored: resolve via name→body-offset map.
        entry_name = change.get("entry")
        if entry_name and name_offsets:
            body_offset = name_offsets.get(str(entry_name))
            if body_offset is not None:
                rel = change.get("rel_offset")
                if rel is None:
                    rel = change.get("relative_offset", 0)
                try:
                    rel = int(rel, 0) if isinstance(rel, str) else int(rel)
                    resolved.append(body_offset + rel)
                except (ValueError, TypeError, OverflowError):
                    logger.debug("resolve_offsets: bad rel_offset %r for entry %r",
                                 rel, entry_name)
            else:
                logger.debug("resolve_offsets: entry %r not in name_offsets "
                             "(%d names available)",
                             entry_name, len(name_offsets))

        # 3. Literal numeric `offset`, the stale/stable absolute.
        raw = change.get("offset")
        base = _base_of(change)
        if raw is not None and base is not None:
            try:
                resolved.append(base + literal_offset(raw))
            except ValueError:
                logger.debug("resolve_offsets: bad literal offset %r (entry=%r)",
                             raw, change.get("entry"))

        # One before the file only counts when there is no other
        resolved = [r for r in resolved if r >= 0] or resolved

        # Deduplicate while preserving order.
        seen: set[int] = set()
        uniq: list[int] = []
        for off in resolved:
            if off not in seen:
                seen.add(off)
                uniq.append(off)
        if not uniq:
            return None, []
        return uniq[0], uniq[1:]

    def _parse_offset(change):
        primary, _fallbacks = _resolve_all_offsets(change)
        return primary

    all_changes = []
    for change in changes:
        primary, fallbacks = _resolve_all_offsets(change)
        if primary is None:
            # Unresolvable offset (bad record_key, entry name missing, or
            # malformed offset). Count as mismatched so the import layer
            # reports this as a compatibility failure, not "already applied".
            mismatched += 1
            _record_skip(change, None, None, "unresolvable offset"
                         if _base_of(change) is not None else NO_SIGNATURE)
            logger.warning("Unresolvable offset for change: entry=%r record_key=%r offset=%r",
                           change.get("entry"), change.get("record_key"),
                           change.get("offset"))
            continue
        all_changes.append((primary, change, fallbacks))
    all_changes.sort(key=lambda x: x[0])

    # Track writes as (original-coord position, size_delta) tuples. A
    # single cumulative counter silently over-shifts later patches when
    # an earlier patch's fallback/relocation lands above some subsequent
    # primaries. For each patch, shift is the sum of deltas from writes
    # whose position is strictly BELOW this patch's primary.
    writes: list[tuple[int, int]] = []
    # Track the ORIGINAL-coord byte ranges this apply pass has written
    # to. Fallback-offset resolution must skip any candidate that
    # lands inside one of these ranges, short `original` strings
    # (2-4 bytes: '00 00', 'FF FF', float sentinels) can incidentally
    # match at an earlier patch's write zone and silently undo it. E2.
    written_ranges: list[tuple[int, int]] = []

    def _shift_for(pos: int) -> int:
        return sum(d for w_pos, d in writes if w_pos < pos)

    def _record_write(pos: int, size_delta: int) -> None:
        # Only record NONZERO size deltas. _shift_for sums the deltas of
        # entries below a position, so zero-delta entries contribute
        # nothing to any shift while still costing a scan per lookup;
        # with thousands of same-size replaces (the common case) that
        # turned shift tracking into O(n^2). written_ranges keeps its
        # separate overlap semantics and still records every write.
        if size_delta != 0:
            writes.append((pos, size_delta))

    # (offset before any change, size delta), sorted
    resized: list[tuple[int, int]] = []

    def _noting_pieces():
        for item in all_changes:
            n = len(written_ranges)
            yield item
            if pieces_out is None or len(written_ranges) == n:
                continue
            at, c = landed, item[1]
            for pos, delta in resized:
                if pos < at:
                    at -= delta
            if c.get("type", "replace") == "insert":
                old, new = 0, bytes.fromhex(c["bytes"])
            else:
                new = bytes.fromhex(c["patched"])
                old = len(new) if kept or "original" not in c \
                    else len(bytes.fromhex(c["original"]))
            pieces_out.append((at, old, new))
            if old != len(new):
                bisect.insort(resized, (at, len(new) - old))

    for original_offset, change, fallback_offsets in _noting_pieces():
        offset = original_offset + _shift_for(original_offset)
        # For _noting_pieces: where in ``data`` the change was made, and
        # whether its bytes were there already
        landed, kept = offset, False
        ct = change.get("type", "replace")

        if offset < 0:
            _record_skip(change, offset, None, "offset before the file")
            mismatched += 1
            continue

        if ct == "insert":
            insert_hex = change.get("bytes", "")
            if not insert_hex:
                if "bytes" not in change:
                    _record_skip(change, offset, None,
                                 "missing 'bytes' field")
                    mismatched += 1
                continue
            try:
                insert_bytes = bytes.fromhex(insert_hex)
            except ValueError as e:
                _record_skip(change, offset, None,
                             f"malformed hex in 'bytes': {e}")
                mismatched += 1
                continue
            if offset > len(data):
                _record_skip(
                    change, offset, None,
                    f"offset {offset} exceeds file size {len(data)}")
                mismatched += 1
            else:
                data[offset:offset] = insert_bytes
                if inserts_out is not None:
                    inserts_out.append((original_offset, len(insert_bytes)))
                _record_write(original_offset, len(insert_bytes))
                written_ranges.append(
                    (original_offset, original_offset + len(insert_bytes)))
                applied += 1
        else:
            # Replace
            patched_hex = change.get("patched")
            if not patched_hex:
                logger.warning("Change at offset %d has no 'patched' field, skipping", offset)
                _record_skip(
                    change, offset, None,
                    "missing or empty 'patched' field")
                continue
            try:
                patched_bytes = bytes.fromhex(patched_hex)
            except ValueError as e:
                logger.warning(
                    "Change at offset %d has malformed hex in 'patched' "
                    "(%r): %s, skipping", offset, patched_hex, e)
                _record_skip(change, offset, None,
                             f"malformed hex in 'patched': {e}")
                mismatched += 1
                continue

            original_bytes = None
            if "original" in change:
                try:
                    original_bytes = bytes.fromhex(change["original"])
                except ValueError as e:
                    logger.warning(
                        "Change at offset %d has malformed hex in "
                        "'original' (%r): %s, skipping",
                        offset, change["original"], e)
                    _record_skip(change, offset, None,
                                 f"malformed hex in 'original': {e}")
                    mismatched += 1
                    continue

            # A replace's footprint in the CURRENT buffer is the
            # original's length, not the patched length: replaces
            # support size deltas (the write below replaces old_len
            # bytes with patched_bytes). Bounding on patched length
            # skipped every size-GROWING whole-table Format 3 change
            # before the compare or rebuild could run, socket intents
            # grow iteminfo by ~2 KB, so patched was always longer
            # than the live table (falobos76's v3.3.20 retest, #191).
            replaced_len = (len(original_bytes)
                            if original_bytes is not None
                            else len(patched_bytes))
            if offset + replaced_len > len(data):
                # Mirror image of the growth bug above: the LIVE table
                # can be SHORTER than vanilla (another whole-table mod
                # shrank it), which lands here because original is
                # vanilla-length. A whole-table change spans from its
                # offset to EOF by construction, so rebuild against
                # the real extent before giving up.
                if "_f3_rebuild" in change and offset < len(data):
                    rebuilt = _rebuild_f3_whole_table(
                        change, bytes(data[offset:]))
                    if rebuilt is not None:
                        replaced = len(data) - offset
                        data[offset:] = rebuilt
                        _record_write(
                            original_offset, len(rebuilt) - replaced)
                        written_ranges.append(
                            (original_offset,
                             original_offset + len(rebuilt)))
                        applied += 1
                        logger.info(
                            "Whole-table %s change rebuilt against the "
                            "live buffer (live table shorter than the "
                            "prebuilt original)",
                            change.get("_f3_rebuild", {}).get(
                                "table", "?"))
                        continue
                logger.warning("Patch at offset %d exceeds file size %d, skipping",
                               offset, len(data))
                # Record so the all-or-nothing filter taints the mod
                # and the user sees the skip in the post-apply toast.
                # /systematic-debugging finding 2026-05-05.
                _record_skip(
                    change, offset, None,
                    f"offset {offset} exceeds file size {len(data)}")
                continue

            if original_bytes is not None:
                size_delta = len(patched_bytes) - len(original_bytes)
                actual = data[offset:offset + len(original_bytes)]
                if actual != original_bytes:
                    # Idempotent re-apply.
                    actual_at_patch = data[offset:offset + len(patched_bytes)]
                    if actual_at_patch == patched_bytes:
                        logger.debug("Already patched at %d, keeping as-is", offset)
                        kept = True
                        _record_write(original_offset, size_delta)
                        written_ranges.append(
                            (original_offset,
                             original_offset + len(patched_bytes)))
                        applied += 1
                        continue

                    # Whole-table Format 3 rebuild. The change's
                    # `original` is the full table built from vanilla,
                    # so a single divergent byte anywhere in the
                    # buffer (contaminated vanilla backup, or another
                    # mod's edits already applied) failed the strict
                    # compare and skipped the ENTIRE batched change,
                    # dropping every Format 3 mod on the table at once
                    # (falobos76's v3.3.19 retest, #191). The change
                    # carries its raw intents, so re-run the writer
                    # against the bytes actually in the buffer: the
                    # rebuilt table preserves whatever else is there
                    # and layers the intents on top.
                    if "_f3_rebuild" in change:
                        # Rebuild against the table's REAL extent
                        # (offset to EOF), not the vanilla original's
                        # length: a prior whole-table mod may have
                        # grown the live table, and a vanilla-length
                        # slice would cut it mid-record.
                        replaced = len(data) - offset
                        rebuilt = _rebuild_f3_whole_table(
                            change, bytes(data[offset:]))
                        if rebuilt is not None:
                            new_delta = len(rebuilt) - replaced
                            data[offset:] = rebuilt
                            _record_write(original_offset, new_delta)
                            written_ranges.append(
                                (original_offset,
                                 original_offset + len(rebuilt)))
                            applied += 1
                            logger.info(
                                "Whole-table %s change rebuilt against "
                                "the live buffer (prebuilt original "
                                "mismatched; buffer diverges from "
                                "vanilla)",
                                change.get("_f3_rebuild", {}).get(
                                    "table", "?"))
                            continue
                        logger.warning(
                            "Whole-table rebuild failed for %s; "
                            "falling through to the standard "
                            "mismatch handling",
                            change.get("label", "?"))

                    # Vanilla-remnant check. The mod's 'original' bytes
                    # appear in vanilla, either at original_offset or at
                    # a fallback offset (in case primary was anchored
                    # against current-game, which drifted from vanilla).
                    # If any location matches vanilla, the buffer
                    # divergence is from a prior overlapping write in
                    # this same run; keep going and write patched bytes.
                    remnant_matched = False
                    if vanilla_data is not None:
                        check_positions = [original_offset] + list(fallback_offsets)
                        for van_pos in check_positions:
                            van_end = van_pos + len(original_bytes)
                            if van_end <= len(vanilla_data) and \
                                    vanilla_data[van_pos:van_end] == original_bytes:
                                remnant_matched = True
                                break
                    if remnant_matched:
                        logger.debug(
                            "Overlap at %d: vanilla matches original, writing "
                            "patched bytes over earlier-patch remnant", offset)
                        data[offset:offset + len(original_bytes)] = patched_bytes
                        _record_write(original_offset, size_delta)
                        written_ranges.append(
                            (original_offset,
                             original_offset + len(original_bytes)))
                        applied += 1
                        continue

                    # Fallback-offset resolution. Uniqueness guard: require
                    # exactly one fallback to match (avoid silently patching
                    # the wrong record when short `original` byte strings
                    # recur).
                    # Also reject fallbacks that would overwrite a region
                    # this apply pass already wrote to, short `original`
                    # strings (2-4 bytes like '00 00', 'FF FF', floats)
                    # can incidentally match at an earlier patch's write
                    # zone and silently undo it. E2.
                    viable_fbs: list[int] = []
                    for fb_orig in fallback_offsets:
                        fb_off = fb_orig + _shift_for(fb_orig)
                        if fb_off + len(original_bytes) > len(data):
                            continue
                        if data[fb_off:fb_off + len(original_bytes)] == original_bytes:
                            if _intersects_written_ranges(
                                    fb_orig, len(original_bytes),
                                    written_ranges):
                                logger.debug(
                                    "Fallback offset 0x%X skipped, lands in "
                                    "a range this pass already wrote to",
                                    fb_orig)
                                continue
                            viable_fbs.append(fb_orig)
                    if len(viable_fbs) == 1:
                        fb_orig = viable_fbs[0]
                        fb_off = fb_orig + _shift_for(fb_orig)
                        landed = fb_off
                        data[fb_off:fb_off + len(original_bytes)] = patched_bytes
                        written_ranges.append(
                            (fb_orig, fb_orig + len(original_bytes)))
                        logger.info(
                            "Fallback offset 0x%X matched (primary 0x%X missed) "
                            "for entry=%r", fb_orig, original_offset,
                            change.get("entry"))
                        _record_write(fb_orig, size_delta)
                        applied += 1
                        continue
                    elif len(viable_fbs) > 1:
                        logger.warning(
                            "Fallback offset ambiguous for entry=%r: %d "
                            "candidates match (0x%s), skipping rather than "
                            "patching wrong bytes",
                            change.get("entry"), len(viable_fbs),
                            ", 0x".join(f"{o:X}" for o in viable_fbs))
                        mismatched += 1
                        _record_skip(change, offset, actual,
                                     "ambiguous fallback")
                        continue

                    # Pattern scan drift recovery.
                    new_offset = _pattern_scan(data, offset, original_bytes,
                                               vanilla_data=vanilla_data)
                    if new_offset is not None:
                        if data[new_offset:new_offset + len(original_bytes)] == original_bytes:
                            # Replace the ORIGINAL's length, like the
                            # normal success path: an equal-length
                            # patched slice clobbered bytes beyond the
                            # original region on growing replaces and
                            # left remnants on shrinking ones, while
                            # still recording size_delta in the shift
                            # tracker.
                            landed = new_offset
                            data[new_offset:new_offset
                                 + len(original_bytes)] = patched_bytes
                            # Record the write at the patch's ORIGINAL
                            # sort-key primary, not a reconstructed
                            # `new_offset - _shift_for(new_offset)`. The
                            # approximation could point into the middle
                            # of a later patch's primary and double-
                            # shift it. The sort was done by
                            # original_offset; the shift tracker needs
                            # to agree with that sort order.
                            _record_write(original_offset, size_delta)
                            written_ranges.append(
                                (original_offset,
                                 original_offset + len(original_bytes)))
                            applied += 1
                            relocated += 1
                            continue

                    logger.warning("Original mismatch at %d: expected %s, got %s, skipping patch",
                                   offset, change["original"], actual.hex())
                    mismatched += 1
                    _record_skip(change, offset, actual, "byte mismatch")
                    continue

            # Track size delta for replace ops that change size.
            # `replaced_len` already holds the original's length when
            # one was provided (parsed once, before the bounds check),
            # else the patched length.
            old_len = replaced_len
            data[offset:offset + old_len] = patched_bytes
            _record_write(original_offset, len(patched_bytes) - old_len)
            written_ranges.append(
                (original_offset, original_offset + old_len))
            applied += 1

    # Stale-signature fallback. If a signature was provided AND the
    # signature-aware apply produced zero successes plus at least
    # one mismatch, the mod author likely intended absolute offsets
    # but left a stale `signature` field. Restore the buffer and
    # retry without the signature; if absolute does strictly better,
    # keep that result. (Max Inventory Storage v1.04.02, issues
    # #54 / #53.)
    if (signature
            and applied == 0
            and mismatched > 0
            and _orig_data is not None):
        # Restore data to its pre-apply state for the fallback.
        data[:] = _orig_data
        # Roll back any skipped_out entries the sig-relative pass
        # appended so the absolute pass starts from the caller's
        # original list state.
        if skipped_out is not None and len(skipped_out) > _orig_skipped_len:
            del skipped_out[_orig_skipped_len:]
        # Recurse without signature. Other anchors (record_offsets,
        # name_offsets) stay intact.
        fb_applied, fb_mismatched, fb_relocated = _apply_byte_patches(
            data, changes,
            signature=None,
            vanilla_data=vanilla_data,
            record_offsets=record_offsets,
            name_offsets=name_offsets,
            inserts_out=inserts_out,
            skipped_out=skipped_out,
            pieces_out=pieces_out,
        )
        if fb_applied > 0:
            logger.warning(
                "Stale-signature fallback engaged: signature-relative "
                "apply produced 0/%d patches; absolute apply landed "
                "%d/%d. The mod likely ships a stale `signature` "
                "field; using absolute offsets.",
                applied + mismatched, fb_applied,
                fb_applied + fb_mismatched)
            return fb_applied, fb_mismatched, fb_relocated
        # Absolute also failed, re-restore the sig-relative skip
        # records so the user sees the original failure shape, then
        # return the original (zero-success) result.
        # The buffer claim "never successfully written" was wrong:
        # the absolute pass can mutate `data` via fallback-offset
        # and pattern-scan paths even when its overall return is
        # `applied == 0`, because those write before the final
        # mismatch elsewhere. Restore the buffer to the pre-apply
        # snapshot so the caller doesn't write a corrupted overlay.
        # Round 4 mount-time audit MEDIUM-1.
        data[:] = _orig_data

    return applied, mismatched, relocated


@dataclass
class MadeChanges:
    """What the JSONs of one mod already changed in one game file."""
    #: the file's place in the copy, where the original was
    now: PazEntry
    #: None when the file can't be made again from them
    pieces: list[Piece] | None


@dataclass
class ModJsons:
    """What ``convert_json_patch_to_paz`` did for the JSONs of one mod."""
    #: by ``place_of``
    files: dict[tuple[str, str, int], MadeChanges] = field(
        default_factory=dict)
    #: how often a file was written
    writes: int = 0
    #: what of the current JSON couldn't be made, for the player to read
    lost: list[str] = field(default_factory=list)


def _built(plaintext: bytes, pieces: list[Piece]) -> bytes | None:
    """``plaintext`` with ``pieces``, the later over the earlier. None when
    one that changes the file's length shares bytes with another: nobody can
    say what that should give."""
    data = bytearray(plaintext)
    taken = resized_to = 0
    for at, old, new in sorted(pieces, key=lambda p: p[:2]):
        if at < resized_to or (old != len(new) and at < taken):
            return None
        taken = max(taken, at + old)
        if old != len(new):
            resized_to = at + old
    for at, old, new in pieces:
        if old == len(new):
            data[at:at + old] = new
    out, done = [], 0
    # Of two inserts at one place the later comes first, as the patcher has it
    for at, old, new in sorted(
            (p for p in reversed(pieces) if p[1] != len(p[2])),
            key=lambda p: p[:2]):
        out += [data[done:at], new]
        done = at + old
    return b"".join([*out, data[done:]])


def _joined(before: list[Piece], later: list[Piece]) -> list[Piece]:
    """The pieces of two JSONs, for ``_built``. Where both change the same
    bytes the later one's stays, and what both insert at one place is
    inserted once."""
    theirs = {p[:2] for p in later if p[1]} | {p for p in later if not p[1]}
    return [p for p in before
            if (p[:2] if p[1] else p) not in theirs] + later


def place_of(entry: PazEntry) -> tuple[str, str, int]:
    """Where a file of the game lies: its folder, archive and offset. The
    same in the game and in the backup."""
    paz = Path(entry.paz_file)
    return paz.parent.name, paz.name, entry.offset


def convert_json_patch_to_paz(
    patch_data: dict,
    game_dir: Path,
    work_dir: Path,
    config: "Config | None" = None,
    made: ModJsons | None = None,
) -> Path | None:
    """Convert a JSON patch mod to modified PAZ files.

    IMPORTANT: Always uses VANILLA files as the base, not the current game
    files which may have other mods applied (shifted offsets, changed sizes).

    For each patched game_file:
    1. Find it in vanilla PAMT, extract from vanilla PAZ
    2. Apply byte patches to decompressed content
    3. Recompress/encrypt and write to vanilla PAZ copy in work_dir

    ``made``: for a mod of several JSONs, one for all the calls with its
    ``work_dir``. Each is checked against the game's own file, and a file an
    earlier one changed gets the changes of both.

    Returns work_dir containing modified PAZ files, or None on failure.
    """
    if made is not None and why_no_mod(patch_data) is None and any(
            not p.get("game_file") for p in patch_data.get("patches") or ()):
        made.lost.append("a part of it doesn't name its game file")
    patch_data = usable_mod(patch_data)
    patches = patch_data["patches"]
    # Prefer modinfo.title (JMM spec) over top-level name so log messages
    # and abort errors reference the mod by its real title.
    _mi = patch_data.get("modinfo") if isinstance(
        patch_data.get("modinfo"), dict) else {}
    mod_name = (_mi.get("title") or _mi.get("name")
                or patch_data.get("title")
                or patch_data.get("name") or "unknown")

    # Use vanilla backups if available, fall back to game dir
    vanilla_dir = get_cdmods_root(config, game_dir) / "vanilla"
    if not vanilla_dir.exists():
        vanilla_dir = game_dir
        logger.warning("No vanilla backup dir, using game dir (may have shifted offsets)")
    else:
        logger.info("Using vanilla backups for JSON patch base")
    patches = files_told(game_dir, vanilla_dir)(patch_data)["patches"]

    logger.info("JSON patch mod '%s': %d file(s) to patch", mod_name, len(patches))

    entry_cache: dict[str, PazEntry] = {}

    # Same AIO performance fix as import_json_as_entr, collapse patches
    # that target the same game_file so we don't extract+recompress the
    # same .pabgb 4000 times for a 4000-offset stamina mod.
    grouped: dict[str, dict] = {}
    name_of = file_namer(game_dir, vanilla_dir, as_written=True)
    for _p in patches:
        gf = name_of(_p["game_file"])
        if gf not in grouped:
            grouped[gf] = {"game_file": gf, "changes": own_signature(_p)}
        else:
            grouped[gf]["changes"].extend(own_signature(_p))

    for patch in grouped.values():
        game_file = patch["game_file"]
        changes = patch["changes"]

        if not changes:
            continue

        # Find the PAMT entry using VANILLA PAMT (correct offsets)
        if game_file.lower() not in entry_cache:
            entry = backup_entry(game_file, vanilla_dir, game_dir)
            if entry is None:
                # Fallback to game dir if vanilla doesn't have this directory
                entry = _find_pamt_entry(game_file, game_dir)
            if entry:
                entry_cache[game_file.lower()] = entry

        entry = entry_cache.get(game_file.lower())
        if entry is None:
            logger.error("Could not find '%s' in any PAMT index", game_file)
            return None

        logger.info("Patching %s: %d changes (paz=%s, comp=%d, orig=%d)",
                     game_file, len(changes),
                     os.path.basename(entry.paz_file),
                     entry.comp_size, entry.orig_size)

        # Extract and decompress the file.
        # If the vanilla PAZ backup doesn't exist, fall back to game dir
        # AND re-lookup the entry using the game PAMT (correct offsets for
        # the current game PAZ state, which may have other mods applied).
        try:
            if not os.path.exists(entry.paz_file):
                game_entry = _find_pamt_entry(game_file, game_dir)
                if game_entry:
                    logger.info("Vanilla PAZ not found, using game dir for %s", game_file)
                    entry = game_entry
                    entry_cache[game_file.lower()] = entry
            plaintext = _extract_from_paz(entry)
        except Exception as e:
            # If extraction fails (e.g., offsets wrong from modded PAZ),
            # try game dir with fresh PAMT lookup as last resort
            try:
                game_entry = _find_pamt_entry(game_file, game_dir)
                if game_entry:
                    logger.info("Retrying extraction from game dir for %s", game_file)
                    plaintext = _extract_from_paz(game_entry)
                    entry = game_entry
                    entry_cache[game_file.lower()] = entry
                else:
                    raise
            except Exception:
                logger.error("Failed to extract %s: %s", game_file, e, exc_info=True)
                raise RuntimeError(f"Failed to extract {game_file}: {e}") from e

        # Resolve pabgh record offsets if any change uses record_key OR entry (v2)
        record_offsets = None
        name_offsets = None
        needs_pabgh = any(
            c.get("record_key") is not None or c.get("entry") for c in changes)
        if needs_pabgh:
            pabgh_file = header_path_for(game_file)
            pabgh_entry = entry_cache.get(pabgh_file.lower())
            if pabgh_entry is None:
                pabgh_entry = first_whole_entry(
                    pabgh_file, vanilla_dir, game_dir)
                if pabgh_entry:
                    entry_cache[pabgh_file.lower()] = pabgh_entry
            if pabgh_entry:
                try:
                    pabgh_plain = _extract_from_paz(pabgh_entry)
                    _key_size, record_offsets = _record_offsets_for_v2(
                        game_file, pabgh_plain)
                    logger.info("Loaded pabgh index for %s: %d records",
                                pabgh_file, len(record_offsets))
                    # Also build name→offset map if any change uses the v2 entry form
                    if any(c.get("entry") for c in changes):
                        name_offsets = _build_name_offsets_for_v2(
                            game_file, bytes(plaintext), pabgh_plain,
                            key_size=_key_size)
                        if name_offsets is not None:
                            logger.info("Built v2 name index for %s: %d names",
                                        game_file, len(name_offsets))
                except Exception as e_pabgh:
                    logger.warning("Failed to parse pabgh for %s: %s", pabgh_file, e_pabgh)

        # Apply byte patches
        modified = bytearray(plaintext)
        pieces: list[Piece] = []
        applied, mismatched, relocated_count = _apply_byte_patches(
            modified, changes, vanilla_data=bytes(plaintext),
            record_offsets=record_offsets, name_offsets=name_offsets,
            pieces_out=pieces)
        if relocated_count:
            logger.info("Applied %d/%d patches to %s (mismatched=%d, relocated=%d)",
                         applied, len(changes), game_file, mismatched, relocated_count)
        else:
            logger.info("Applied %d/%d patches to %s (mismatched=%d)",
                         applied, len(changes), game_file, mismatched)

        # #167 (AeGhBrA / jikulopo): if every patch mismatched against
        # this candidate but the PAMT holds another entry that shares
        # the same basename (twin paths, multi-PAMT collisions), retry
        # on the alternates and adopt whichever lands more patches.
        # Paseq files like Skip More Animations' gimmick_craft_stone_repair_01
        # live twice in 0014 with the same stored path but different
        # blobs; the wrong twin produced 0 applied / N mismatched and
        # the partial-table guard below would have aborted the import.
        if mismatched > 0 and applied == 0:
            tried_keys = {(entry.paz_file, entry.offset)}
            candidates: list[PazEntry] = []
            for src_dir in (vanilla_dir, game_dir):
                for cand in _find_pamt_entries(game_file, src_dir):
                    key = (cand.paz_file, cand.offset)
                    if key in tried_keys:
                        continue
                    tried_keys.add(key)
                    candidates.append(cand)
            for cand in candidates:
                if not os.path.exists(cand.paz_file):
                    continue
                try:
                    alt_plain = _extract_from_paz(cand)
                except Exception as e_alt:
                    logger.debug(
                        "#167 retry: skip candidate %s for %s: %s",
                        cand.paz_file, game_file, e_alt)
                    continue
                alt_modified = bytearray(alt_plain)
                alt_pieces: list[Piece] = []
                alt_applied, alt_mis, alt_reloc = _apply_byte_patches(
                    alt_modified, changes,
                    vanilla_data=bytes(alt_plain),
                    record_offsets=record_offsets,
                    name_offsets=name_offsets,
                    pieces_out=alt_pieces)
                if alt_applied > applied:
                    logger.info(
                        "#167 twin-retry: %s now resolves to %s "
                        "(applied %d->%d, mismatched %d->%d)",
                        game_file,
                        os.path.basename(cand.paz_file),
                        applied, alt_applied, mismatched, alt_mis)
                    entry = cand
                    entry_cache[game_file.lower()] = entry
                    plaintext = alt_plain
                    modified = alt_modified
                    applied = alt_applied
                    mismatched = alt_mis
                    relocated_count = alt_reloc
                    pieces = alt_pieces
                    if mismatched == 0:
                        break

        # Strict-abort for data-table files (.pabgb / .pabgh / .pamt) at
        # IMPORT time too: if any patch mismatches, refuse to store a
        # half-patched delta. Kliff Wears Damiane V2 and similar mods
        # ship absolute offsets that drift between game versions, the
        # mount-time guard catches a json_source-driven apply but this
        # path pre-computes deltas during import and the mount guard
        # never fires. Raising makes the import fail cleanly with a
        # user-visible error instead of shipping a crash-causing file.
        # Honors `allow_partial_apply` opt-in via the shared helper.
        if mismatched > 0 and _should_reject_partial_pabgb(
                game_file, applied, mismatched, patch_data):
            logger.error(
                "JSON import: aborting, %d of %d patches mismatched "
                "against vanilla %s. Data tables cannot be partially "
                "applied (causes game crashes). Mod likely built for a "
                "different game version.",
                mismatched, applied + mismatched, game_file)
            raise ValueError(
                f"Mod '{mod_name}' has {mismatched} of "
                f"{applied + mismatched} patches that do not match "
                f"vanilla {game_file}. Shipping a partial data table "
                f"would crash the game on startup. This mod was likely "
                f"built for a different game version, check the mod "
                f"page for an updated release.")

        if made is not None and len(pieces) < len(changes):
            made.lost.append(
                f"{len(changes) - len(pieces)} of {len(changes)} changes to {game_file} "
                f"don't fit the game's file")

        if bytes(modified) == plaintext:
            logger.info("No actual changes after patching %s, skipping", game_file)
            continue

        before = None
        if made is not None:
            before = made.files.get(place_of(entry))
            # What puts in the game's own bytes changes nothing, so it takes
            # nothing back that another JSON changed either
            pieces = [p for p in pieces
                      if plaintext[p[0]:p[0] + p[1]] != p[2]]
            if _built(plaintext, pieces) != modified:
                pieces = None
        if before is not None:
            both = None
            if pieces is not None and before.pieces is not None:
                pieces = _joined(before.pieces, pieces)
                both = _built(plaintext, pieces)
            if both is None:
                raise ValueError(
                    f"its changes to {game_file} can't be put together with "
                    f"those of another JSON of the mod")
            modified = both

        # Repack: compress + encrypt back to PAZ format
        # Use allow_size_change=True because byte patches change the LZ4
        # compression ratio slightly, we'll update PAMT to match.
        try:
            payload, actual_comp, actual_orig = repack_entry_bytes(
                bytes(modified), entry, allow_size_change=True)
        except Exception as e:
            logger.error("Failed to repack %s: %s", game_file, e, exc_info=True)
            return None

        # Copy the PAZ file and write the patched payload
        paz_src = Path(entry.paz_file)
        dir_name = paz_src.parent.name
        paz_dst = work_dir / dir_name / paz_src.name
        if not paz_dst.exists():
            paz_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(paz_src, paz_dst)
            logger.info("Copied PAZ: %s -> %s", paz_src.name, paz_dst)

        new_offset = entry.offset
        if actual_comp > entry.comp_size:
            # Data doesn't fit in the original slot, append to end of PAZ
            # and update offset in PAMT
            restore_ts = _save_timestamps(str(paz_dst))
            with open(paz_dst, "r+b") as fh:
                fh.seek(0, 2)  # seek to end
                new_offset = fh.tell()
                fh.write(payload)
            restore_ts()
            logger.info("Appended %s to end of PAZ at offset %d (was %d, grew %d->%d)",
                        game_file, new_offset, entry.offset, entry.comp_size, actual_comp)
        else:
            # Write patched payload at the original offset
            restore_ts = _save_timestamps(str(paz_dst))
            with open(paz_dst, "r+b") as fh:
                fh.seek(entry.offset)
                fh.write(payload)
            restore_ts()

        # Copy PAMT and update comp_size/offset if they changed
        pamt_src = paz_src.parent / "0.pamt"
        pamt_dst = work_dir / dir_name / "0.pamt"
        if pamt_src.exists() and not pamt_dst.exists():
            pamt_dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(pamt_src, pamt_dst)

        now = before.now if before is not None else entry
        if (actual_comp != now.comp_size or new_offset != now.offset
                or actual_orig != now.orig_size) and pamt_dst.exists():
            # If we appended to PAZ, pass the new file size so PAMT PAZ table is updated
            new_paz_size = None
            if new_offset != entry.offset:
                new_paz_size = new_offset + actual_comp  # end of appended data = new PAZ size
            _update_pamt_record(pamt_dst, now, actual_comp, new_offset,
                                actual_orig, new_paz_size=new_paz_size)
            logger.info("Updated PAMT for %s: comp %d->%d, offset %d->%d%s",
                        game_file, entry.comp_size, actual_comp,
                        entry.offset, new_offset,
                        f", paz_size={new_paz_size}" if new_paz_size else "")
        if made is not None:
            made.writes += 1
            made.files[place_of(entry)] = MadeChanges(
                replace(entry, offset=new_offset, comp_size=actual_comp,
                        orig_size=actual_orig), pieces)

    return work_dir


def _update_pamt_record(pamt_path: Path, entry: PazEntry,
                        new_comp_size: int, new_offset: int,
                        new_orig_size: int,
                        new_paz_size: int | None = None) -> None:
    """Update a file record's sizes and offset in a PAMT binary file.

    PAMT file records are 20 bytes: node_ref(4) + offset(4) + comp_size(4) + orig_size(4) + flags(4).
    Also updates the PAZ size table if new_paz_size is provided.
    """
    data = bytearray(pamt_path.read_bytes())

    # Update PAZ size table if the PAZ file grew (data appended to end)
    if new_paz_size is not None:
        paz_index = entry.paz_index
        paz_count = struct.unpack_from('<I', data, 4)[0]
        if paz_index < paz_count:
            # PAZ table starts at offset 16: [hash(4) + size(4)] per entry,
            # with 4-byte separator between entries (except after the last)
            table_off = 16
            for i in range(paz_index):
                table_off += 8  # hash + size
                if i < paz_count - 1:
                    table_off += 4  # separator
            # table_off now points to hash(4) + size(4) for this PAZ
            size_off = table_off + 4  # skip hash, point to size
            old_size = struct.unpack_from('<I', data, size_off)[0]
            struct.pack_into('<I', data, size_off, new_paz_size)
            logger.debug("Updated PAMT PAZ[%d] size: %d -> %d",
                         paz_index, old_size, new_paz_size)

    # Search for the 16-byte pattern: offset + comp_size + orig_size + flags
    search = struct.pack('<IIII', entry.offset, entry.comp_size, entry.orig_size, entry.flags)

    pos = 0
    found = False
    while pos <= len(data) - 20:
        idx = data.find(search, pos)
        if idx < 0:
            break
        record_start = idx - 4
        if record_start >= 0:
            struct.pack_into('<I', data, idx, new_offset)
            struct.pack_into('<I', data, idx + 4, new_comp_size)
            struct.pack_into('<I', data, idx + 8, new_orig_size)
            found = True
            logger.debug("Patched PAMT record at byte %d: offset %d->%d, comp %d->%d",
                         record_start, entry.offset, new_offset,
                         entry.comp_size, new_comp_size)
            break
        pos = idx + 1

    if not found:
        logger.warning("Could not find PAMT record for %s (offset=0x%X, comp=%d)",
                       entry.path, entry.offset, entry.comp_size)
        return

    # Recompute PAMT hash
    from cdumm.archive.hashlittle import compute_pamt_hash
    new_hash = compute_pamt_hash(bytes(data))
    struct.pack_into('<I', data, 0, new_hash)

    pamt_path.write_bytes(bytes(data))


# Global PAMT index cache: {game_dir_str: {path_lower: PazEntry, basename_lower: PazEntry}}
_pamt_index_cache: dict[str, dict[str, PazEntry]] = {}


_PAMT_INDEX_CACHE_VERSION = "v6"
_PAMT_INDEX_CACHE_MAGIC = "cdumm_pamt_index_v6"


def _index_add_entry(index: dict, e: PazEntry) -> None:
    """Register one PazEntry (and its table aliases, twins, and basename lists)
    into ``index`` using CDUMM's first-seen-wins basename rules."""
    real_ep = e.path.lower().replace("\\", "/")
    for ep in alias_paths(real_ep):
        if ep in index:
            twins_key = "__twins:" + ep
            twins = index.get(twins_key)
            if not isinstance(twins, list):
                twins = [index[ep]]
                index[twins_key] = twins
            twins.append(e)
        # Archives from 0036 on are mods', copies of the game's files
        if ep not in index or is_table_path(ep) \
                or _derive_pamt_dir(e.paz_file) < "0036" \
                or _derive_pamt_dir(index[ep].paz_file) >= "0036":
            index[ep] = e
        bname = ep.rsplit("/", 1)[-1]
        index.setdefault(bname, e)
        bn_key = "__basename_all:" + bname
        bn_list = index.get(bn_key)
        if not isinstance(bn_list, list):
            bn_list = []
            index[bn_key] = bn_list
        bn_list.append(e)


def _save_pamt_index_cache(cache_path: Path, raw_entries: list,
                           folders: list[str] | None = None) -> None:
    """Persist PAMT entries as compact non-executable JSON (atomic replace)."""
    paz_files: list[str] = []
    paz_to_id: dict[str, int] = {}
    packed: list[list] = []
    for e in raw_entries:
        pf = str(e.paz_file)
        pf_id = paz_to_id.get(pf)
        if pf_id is None:
            pf_id = len(paz_files)
            paz_to_id[pf] = pf_id
            paz_files.append(pf)
        enc_ov = getattr(e, "_encrypted_override", None)
        rec = [e.path, pf_id, int(e.offset), int(e.comp_size),
               int(e.orig_size), int(e.flags), int(e.paz_index)]
        if enc_ov is not None:
            rec.append(bool(enc_ov))
        packed.append(rec)
    payload = {
        "magic": _PAMT_INDEX_CACHE_MAGIC,
        "paz_files": paz_files,
        "entries": packed,
    }
    if folders is not None:
        payload["folders"] = folders
    tmp = cache_path.with_name(cache_path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(payload, f, separators=(",", ":"))
    os.replace(tmp, cache_path)


def _base_folders(root: Path) -> list[str]:
    """The game's own archives ``root`` has."""
    return sorted(
        d.name for d in root.iterdir()
        if len(d.name) == 4 and d.name.isdigit() and d.name < "0036"
        and (d / "0.pamt").exists())


def _load_pamt_index_cache(cache_path: Path, folders: list[str] | None = None
                           ) -> dict[str, PazEntry] | None:
    """Load PAMT index from compact JSON cache. Returns None on format mismatch
    (e.g. legacy pickle file) or corruption so caller cleanly rebuilds, and
    when it wasn't made of ``folders``: an archive CDUMM adds to the backup
    keeps the game's date, so the date doesn't tell."""
    with open(cache_path, "r", encoding="utf-8") as f:
        payload = json.load(f)
    if not isinstance(payload, dict) or payload.get("magic") != _PAMT_INDEX_CACHE_MAGIC:
        return None
    paz_files = payload.get("paz_files")
    packed = payload.get("entries")
    if not isinstance(paz_files, list) or not isinstance(packed, list):
        return None
    if folders is not None:
        made_of = payload.get("folders")
        if not isinstance(made_of, list):       # an older version's
            made_of = sorted({d for d in (
                Path(str(p)).parent.name for p in paz_files) if d < "0036"})
        if made_of != folders:
            return None
    index: dict = {}
    for rec in packed:
        tick()
        if not isinstance(rec, list) or len(rec) < 7:
            return None
        pf_id = rec[1]
        if not isinstance(pf_id, int) or not (0 <= pf_id < len(paz_files)):
            return None
        enc_ov = rec[7] if len(rec) > 7 else None
        e = PazEntry(
            path=str(rec[0]),
            paz_file=str(paz_files[pf_id]),
            offset=int(rec[2]),
            comp_size=int(rec[3]),
            orig_size=int(rec[4]),
            flags=int(rec[5]),
            paz_index=int(rec[6]),
            _encrypted_override=enc_ov,
        )
        _index_add_entry(index, e)
    return index


def _retire_superseded_index_caches(cdmods: Path) -> None:
    """Delete PAMT index caches left behind by older cache versions.

    Only files matching CDUMM's own ``.pamt_index*.cache`` naming are
    touched, and only those NOT carrying the current version tag. One
    CDMods root legitimately holds several current-version caches at
    once (``_vanilla`` plus one ``_game_<hash>`` per install), so the
    sweep must key on the version, not on the single filename the
    caller happens to be about to write.
    """
    keep_prefix = f".pamt_index_{_PAMT_INDEX_CACHE_VERSION}_"
    try:
        for old in cdmods.glob(".pamt_index*.cache"):
            if old.name.startswith(keep_prefix):
                continue
            try:
                old.unlink()
                logger.info("Removed superseded PAMT index cache: %s",
                            old.name)
            except OSError as e:
                logger.debug("Could not remove %s: %s", old.name, e)
    except OSError as e:
        logger.debug("PAMT cache sweep failed in %s: %s", cdmods, e)


def _get_pamt_index(game_dir: Path) -> dict[str, PazEntry]:
    """Build or retrieve a cached index of all PAMT entries for a game directory.

    Uses a non-executable JSON disk cache to avoid rebuilding on every
    subprocess without the code-execution risk of pickle deserialization.
    """
    key = str(game_dir)
    if key in _pamt_index_cache:
        return _pamt_index_cache[key]
    if not game_dir.is_dir():
        # CDUMM's backup folder may have been deleted: it holds nothing,
        # and may be made again any time, so this isn't kept.
        return {}

    import time as _time
    # Cache lives under the CDMods root. NOTE: this private cache helper
    # is called with both real game_dir and vanilla_dir. When called
    # with vanilla_dir (= <cdmods>/vanilla), the CDMods root is the
    # parent directly. Otherwise consult get_cdmods_root, which itself
    # honors the cdmods_path override via the pointer file at
    # %LOCALAPPDATA%/cdumm/cdmods_path.txt (set by the settings page on
    # every override write, so this code path is correct even though
    # we have no db handle in scope here).
    if game_dir.name == "vanilla":
        cdmods = game_dir.parent
    else:
        cdmods = get_cdmods_root(None, game_dir)
    cdmods.mkdir(parents=True, exist_ok=True)
    # Per-dir cache filename. Vanilla and game lookups MUST land in
    # separate cache files, otherwise the second caller loads entries
    # built from the first caller's dir and the entry.paz_file paths
    # point at the wrong tree. Bug 2026-05-08 #81 (Democles85): the
    # collision made game_dir lookups return vanilla paths, and the
    # vanilla snapshot was incomplete, so import errored out with
    # "target not found" on a file the live game directory actually
    # contained. Hashing str(game_dir) also keeps two different game
    # installs (test/prod) on the same cdmods root from colliding.
    import hashlib as _hashlib
    _key = "vanilla" if game_dir.name == "vanilla" else (
        "game_" + _hashlib.sha1(str(game_dir).encode("utf-8")).hexdigest()[:12]
    )
    # Cache version bumped to v5 for game 2.04 (#458). v3.17.13 could
    # not read 2.04's compact PAMTs, built an empty index and cached
    # it; the staleness check below never looks at emptiness, so those
    # caches kept serving 0 keys after the reader learned the format.
    # Cache version bumped to v4 on 2026-09-04 for the .pabgb ->
    # .staticinfobody alias keys (see cdumm.archive.table_ext). A v3
    # cache carries only the post-update names, so every mod-declared
    # ".pabgb" lookup missed and Apply ended in APPLY_SILENT_FAILURE.
    # Cache version bumped to v3 on 2026-05-26 when the twin-entry
    # tracking landed (AeGhBrA/jikulopo #167). Older caches only have
    # the single-entry path map; the twin retry path needs the new
    # "__twins:<path>" keys, so the cache must rebuild once.
    # v2 was the first-seen-wins basename fix (paloroycevincent-sketch
    # GitHub #99). Bumping the filename forces a one-time rebuild on
    # the next run.
    cache_path = cdmods / (
        f".pamt_index_{_PAMT_INDEX_CACHE_VERSION}_{_key}.cache")
    # Superseded index caches are never read again and are NOT small:
    # a full live-game index pickles to ~600 MB, the vanilla snapshot
    # to ~340 MB. Earlier bumps left them behind as "harmless
    # leftovers"; at this size that is nearly a gigabyte of dead disk
    # per CDMods root, so retire them when the new version is written
    # (best-effort — a locked or missing file is not an error).
    _retire_superseded_index_caches(cdmods)
    if cache_path.exists():
        try:
            cache_mtime = cache_path.stat().st_mtime
            # Only check vanilla PAMTs (< 0036) for staleness, mod PAMTs
            # change on every Apply and would always invalidate the cache
            stale = False
            for d in game_dir.iterdir():
                if not d.is_dir() or not d.name.isdigit() or len(d.name) != 4:
                    continue
                if int(d.name) >= 36:
                    continue  # skip mod directories
                pamt = d / "0.pamt"
                if pamt.exists() and pamt.stat().st_mtime > cache_mtime:
                    stale = True
                    break
            if not stale:
                t0 = _time.perf_counter()
                index = _load_pamt_index_cache(
                    cache_path, _base_folders(game_dir))
                if index is not None:
                    dt = _time.perf_counter() - t0
                    logger.info("Loaded PAMT index from cache: %d keys in %.2fs", len(index), dt)
                    _pamt_index_cache[key] = index
                    return index
                logger.debug("PAMT cache format mismatch in %s; rebuilding", cache_path.name)
        except Exception as e:
            logger.debug("PAMT cache load failed: %s", e)

    # Build fresh index
    t0 = _time.perf_counter()
    index: dict[str, PazEntry] = {}
    raw_entries: list = []
    base_failed = False
    folders = _base_folders(game_dir)
    for d in sorted(game_dir.iterdir()):
        if not d.is_dir() or not d.name.isdigit():
            continue
        pamt = d / "0.pamt"
        if not pamt.exists():
            continue
        tick()
        try:
            entries = parse_pamt(str(pamt), paz_dir=str(d))
            for e in entries:
                raw_entries.append(e)
                _index_add_entry(index, e)
        except Exception as e:
            logger.warning("PAMT index: could not read %s: %s", pamt, e)
            if int(d.name) < 36:
                base_failed = True
            continue

    dt = _time.perf_counter() - t0
    logger.info("Built PAMT index for %s: %d keys in %.2fs", game_dir, len(index), dt)

    # Persist to disk for next subprocess invocation. An index missing a
    # base archive is not worth keeping: the cache is only rebuilt when a
    # base PAMT changes, so a failed read would be served forever (#458).
    if not base_failed:
        try:
            _save_pamt_index_cache(cache_path, raw_entries, folders)
        except Exception:
            pass

    _pamt_index_cache[key] = index
    return index


def _derive_pamt_dir(paz_file: str | Path) -> str:
    """Return the PAMT directory ('0009', '0002', …) for a PAZ file path.

    When the caller passes a bare filename with no parent (rare, usually
    a bug upstream), Path.parent.name is ''. Overlay entries keyed on
    an empty pamt_dir collide in the overlay builder and misroute at
    write-time, so log a warning rather than returning it silently.
    """
    name = Path(paz_file).parent.name
    if not name:
        logger.warning(
            "_derive_pamt_dir: empty pamt_dir for paz_file=%r, "
            "overlay metadata may be invalid", str(paz_file))
    return name


def _settled_by_path(game_file: str, index: dict) -> PazEntry | None:
    """The file ``game_file`` names when others have the same name: its
    folders say which one (cdumm.archive.same_name). ``None`` when no other
    file has the name, or when the folders don't tell."""
    path = game_file.lower().replace("\\", "/")
    name = path.rsplit("/", 1)[-1]
    same = index.get("__basename_all:" + name)
    if not isinstance(same, list) or len(same) < 2 or path == name:
        return None
    from cdumm.archive.same_name import settle_entry
    chosen = index.get(path)
    if not isinstance(chosen, PazEntry):
        chosen = index[name]
    e = settle_entry(game_file, same, chosen)
    if e is None or is_table_path(name) \
            or _derive_pamt_dir(e.paz_file) < "0036":
        return e
    # Archives from 0036 on are mods', copies of the game's files
    path = _place(e)[1]
    own = [o for o in same if _derive_pamt_dir(o.paz_file) < "0036"
           and _place(o)[1] == path]
    return settle_entry(path, own, own[-1]) if own else e


def _find_pamt_entry(game_file: str, game_dir: Path) -> PazEntry | None:
    """Search all PAMT indices for a specific game file path.

    Uses a cached global index for O(1) lookup instead of scanning
    all directories on every call.
    """
    index = _get_pamt_index(game_dir)
    game_file_lower = game_file.lower().replace("\\", "/")

    settled = _settled_by_path(game_file, index)
    if settled is not None:
        return settled

    # Exact match
    e = index.get(game_file_lower)
    if isinstance(e, PazEntry):
        return e

    # Basename match
    game_basename = game_file_lower.rsplit("/", 1)[-1]
    e = index.get(game_basename)
    if isinstance(e, PazEntry):
        logger.info("Matched '%s' to '%s' by basename", game_file, e.path)
        return e
    return None


def _place(e: PazEntry) -> tuple[str, str]:
    """An entry's archive folder and whole path: what tells a file."""
    from cdumm.archive.same_name import whole_path
    path = e.full_path or whole_path(
        Path(e.paz_file).parent / "0.pamt", e) or e.path
    return _derive_pamt_dir(e.paz_file), re.sub("/{2,}", "/", path).lower()


def _of_that_name(game_file: str, root: Path) -> list[PazEntry]:
    """Every file of the game with the name ``game_file`` ends with.
    Archives from 0036 on are mods', copies of the game's files."""
    name = game_file.lower().replace("\\", "/").rsplit("/", 1)[-1]
    its = _get_pamt_index(root).get("__basename_all:" + name)
    return [e for e in its if _derive_pamt_dir(e.paz_file) < "0036"] \
        if isinstance(its, list) else []


def backup_entry(game_file: str, vanilla_dir: Path,
                 game_dir: Path) -> PazEntry | None:
    """The backup's entry of ``game_file``. The backup can hold only some of
    the archives, so which of several files of one name is meant is for the
    game's index to say: ``None`` when the backup has just another one."""
    e = _find_pamt_entry(game_file, vanilla_dir)
    if e is None or is_table_path(game_file) \
            or len(_of_that_name(game_file, game_dir)) < 2:
        return e
    live = _find_pamt_entry(game_file, game_dir)
    if live is None or _derive_pamt_dir(live.paz_file) >= "0036":
        return e
    place = _place(live)
    if _place(e) == place:
        return e
    return next((b for b in _of_that_name(game_file, vanilla_dir)
                 if _place(b) == place), None)


def files_told(game_dir: Path, vanilla_dir: Path) -> Callable[[dict], dict]:
    """A function giving a mod's document with whole paths for the names
    several of the game's files have and the mod's folders don't settle:
    the file is the one that all of its changes fit, or the most when the
    mod allows a part (``allow_partial_apply``). Of several in different
    archives it is the first archive's.

    Changes the player switched off count too, so that the import and every
    Apply choose the same file. A name stays as the mod wrote it when no
    file fits, when only a few short values of a mod for an older game
    happen to be in another file (``proved``), when the one Apply takes
    anyway fits as well as another, and for data tables, whose patches
    Apply sorts by table.
    """
    from cdumm.engine.game_source import entry_is_whole
    known: dict[tuple[str, str, bool], str | None] = {}
    bodies_of: dict[tuple[str, int], bytes] = {}    # of one name at a time

    def body(e: PazEntry) -> bytes:
        key = (str(e.paz_file), e.offset)
        if key not in bodies_of:
            bodies_of[key] = bytes(_extract_from_paz(e))
        return bodies_of[key]

    def clean(e: PazEntry) -> PazEntry:
        """The backup's entry of the file, if it has one."""
        place = _place(e)
        return next((b for b in _of_that_name(e.path, vanilla_dir)
                     if _place(b) == place and entry_is_whole(b)), e)

    def said(c: dict) -> tuple[int, bytes] | None:
        """The offset of a change and the bytes it expects there."""
        try:
            at, was = literal_offset(c["offset"]), bytes.fromhex(c["original"])
        except (KeyError, TypeError, ValueError):
            return None
        return (at, was) if was else None

    def exact(data: bytes, c: dict) -> int:
        """How many bytes ``c`` expects at its offset, if they are there."""
        its = said(c)
        if its is None or c.get(SIGNATURE_TAG) or its[0] < 0:
            return 0                # not said by the offset alone
        return len(its[1]) if data.startswith(its[1], its[0]) else 0

    def proved(data: bytes, changes: list[dict]) -> bool:
        """Whether changes that were found elsewhere show that ``data`` is
        their file. A short value is soon found in any file."""
        known = []
        for c in changes:
            try:
                sig = bytes.fromhex(c.get(SIGNATURE_TAG) or "")
            except (TypeError, ValueError):
                sig = b""
            if len(sig) >= 4 and sig in data:
                return True
            its = said(c)
            if its is None:
                continue
            known.append(its)
            at, was = its
            if len(set(was)) > 1 and (
                    len(was) >= _SHORT_PATTERN_UNIQUE_LIMIT and was in data
                    or len(was) >= 4 and 0 <= at
                    and data.startswith(was, at)):
                return True
        if len({at for at, _ in known}) < 2 \
                or sum(len(was) for _, was in known) < 8:
            return False
        # all moved by the same distance
        at, was = max(known, key=lambda k: len(k[1]))
        found = data.find(was)
        while found >= 0:
            if all(a + found - at >= 0 and data.startswith(w, a + found - at)
                   for a, w in known):
                return True
            found = data.find(was, found + 1)
        return False

    def which(file: str, changes: list[dict], part: bool) -> str | None:
        first = _find_pamt_entry(file, game_dir)
        its = _of_that_name(file, game_dir)
        short = file.lower().replace("\\", "/")
        its = [e for e in its if e.path.lower() == short] or its
        if first is None or len(its) < 2:
            return None
        bodies = [(e, clean(e)) for e in its]
        fit, most = [], []
        for e, b in bodies:
            data = body(b)
            there = [n for n in (exact(data, c) for c in changes) if n]
            if len(there) == len(changes):
                fit.append(e)
            elif part and (2 * len(there) > len(changes) and sum(there) >= 8
                           or proved(data, changes)):
                most.append((len(_misses(b, changes, data)), e))
        if not fit:
            moved = [(e, b) for e, b in bodies
                     if not _misses(b, changes, body(b))]
            if moved and proved(body(moved[0][1]), changes):
                fit = [e for e, _ in moved]
            elif not moved and most:
                least = min(n for n, _ in most)
                back = clean(first)
                if least < len(_misses(back, changes, body(back))):
                    fit = [e for n, e in most if n == least]
        places = [_place(e) for e in fit]
        if not fit or len(fit) > 1 and (
                _place(first) in places
                or [d for d, _ in places].count(places[0][0]) > 1):
            return None
        back = _find_pamt_entry(places[0][1], game_dir)
        if back is None or (back.paz_file, back.offset) != (
                fit[0].paz_file, fit[0].offset):
            return None             # several files have even that path
        logger.info("'%s' is %s/%s: the changes fit there", file, *places[0])
        return places[0][1]

    def asked(file: str, patches: list[dict], part: bool) -> str | None:
        changes = [c for p in patches for c in own_signature(p)]
        key = (file.lower(), repr(changes), part)
        if key not in known:
            try:
                known[key] = which(file, changes, part)
            except Exception:       # who reads the file says why
                logger.warning("not told which file '%s' is", file,
                               exc_info=True)
                known[key] = None
        return known[key]

    def missed(e: PazEntry, p: dict) -> int:
        return len(_misses(e, own_signature(p), body(e)))

    def sure(data: bytes, p: dict) -> bool:
        """Whether ``p`` shows by itself that ``data`` is its file, and not
        the one other patches of that name are for. Zeros and a value like
        1.0 are at a place by chance."""
        changes = own_signature(p)
        longer = [b for c in changes for b in (
            (said(c) or (0, b""))[1],
            bytes.fromhex(c.get(SIGNATURE_TAG) or ""))
            if len(b) >= _SHORT_PATTERN_UNIQUE_LIMIT and len(set(b)) > 1]
        if any(b in data for b in longer):
            return True
        its = [was for c in changes if exact(data, c)
               and (was := said(c)[1]) and len(set(was)) > 1]
        return sum(map(len, its)) >= 8 or any(
            len(was) >= 4 and 0 not in was for was in its)

    def one_by_one(file: str, patches: list[dict], path: str | None,
                   part: bool) -> dict[int, str]:
        """The files of several patches of one name. ``path``: the one that
        most of their changes fit. A file never gets two names, and without
        ``part`` each patch must fit its file: Apply makes all of a mod's
        changes to a file or none."""
        first = clean(_find_pamt_entry(file, game_dir))
        new = {}
        if path is not None:
            there = clean(_find_pamt_entry(path, game_dir))
            others = [clean(e) for e in _of_that_name(file, game_dir)
                      if _place(e) != _place(there)]

            def fits(e: PazEntry, changes: list[dict]) -> int:
                return sum(exact(body(e), c) > 0 for c in changes)

            for p in patches:
                new[id(p)] = path
                changes = own_signature(p)
                best = fits(there, changes)
                if all(fits(e, changes) < best for e in others) \
                        or not (lost := missed(there, p)):
                    continue        # no other file is asked for long
                own = asked(file, [p], part)
                e = clean(_find_pamt_entry(own, game_dir)) if own else first
                if sure(body(e), p) and missed(e, p) < lost:
                    new[id(p)] = own or _place(e)[1]
            return new
        for p in patches:
            own = asked(file, [p], part)
            if own != _place(first)[1] and missed(first, p):
                if own and not sure(body(clean(
                        _find_pamt_entry(own, game_dir))), p):
                    own = None
                if own is None and not part:
                    return {}
            if own:
                new[id(p)] = own
        if _place(first)[1] in new.values():
            new = {id(p): new.get(id(p), _place(first)[1]) for p in patches}
        return new

    def told(doc: dict) -> dict:
        by_name: dict[str, list[dict]] = {}
        for p in doc.get("patches") or ():
            file = p.get("game_file")
            if file and p.get("changes") and not is_table_path(file) \
                    and len(_of_that_name(file, game_dir)) > 1 \
                    and _settled_by_path(
                        file, _get_pamt_index(game_dir)) is None:
                by_name.setdefault(
                    file.lower().replace("\\", "/"), []).append(p)
        new: dict[int, str] = {}
        part = _allow_partial_apply(doc)
        for file, patches in by_name.items():
            path = asked(file, patches, part)
            if len(patches) > 1 and (part or path is None):
                try:
                    new.update(one_by_one(file, patches, path, part))
                except Exception:       # who reads the files says why
                    logger.warning("not told which files '%s' are", file,
                                   exc_info=True)
            elif path:
                new.update((id(p), path) for p in patches)
            bodies_of.clear()
        if not new:
            return doc
        return {**doc, "patches": [
            {**p, "game_file": new[id(p)]} if id(p) in new else p
            for p in doc["patches"]]}
    return told


def file_namer(*dirs: Path, added: Mapping[str, PazEntry] | None = None,
               as_written: bool = False) -> Callable[[str], str]:
    """A function giving the one name of the file a patch's ``game_file``
    means. Mods write a file with or without its folders, the archive's
    number, capitals or backslashes: ``x.html``, ``0012/ui/x.html``. Names
    are one file's when they lead to the same place in the archives.

    ``dirs``: the game, then the backup, which can hold only some of the
    archives. ``added``: the files archives of mods bring, the mod highest
    in the list first; a patch of such a file is made on that copy, by its
    name there. DLC files keep the name the mod wrote, and so does a file
    that isn't found and a data table, whose patches Apply sorts by table.

    ``as_written``, for a caller that goes on with the name: always one the
    mod wrote, tables too. A name several files answer to stays by itself,
    as the caller tries them all (#167).
    """
    from cdumm.archive.same_name import same_name_entries, whole_path
    from cdumm.engine.runtime_apply import _bare_path, is_dlc_path
    ours: dict[str, tuple[str, PazEntry]] = {}
    known: dict[str, str] = {}
    keys = {_bare_path(a) for a in added or ()}
    first: dict[tuple, str] = {}

    def where(e: PazEntry | None) -> tuple | None:
        return e and (str(e.paz_file), e.offset, e.comp_size, e.path)

    def whole(e: PazEntry) -> str | None:
        path = e.full_path or whole_path(
            Path(e.paz_file).parent / "0.pamt", e)
        # an index can have only the first folder
        return e.path if path and "/" not in path else path

    def flat(path: str) -> str:
        return path.partition("/")[0] + "/" + path.rpartition("/")[2]

    for a, e in (added or {}).items():
        ours.setdefault(_bare_path(whole(e) or a), (a, e))

    def several(given: str, d: Path) -> bool:
        # Archives from 0036 on are mods', copies of the game's files
        return _settled_by_path(given, _get_pamt_index(d)) is None and sum(
            _derive_pamt_dir(e.paz_file) < "0036"
            for e in _find_pamt_entries(given, d)) > 1

    def game_name(given: str, e: PazEntry, d: Path) -> str:
        # An index leaves out folders between the first one and the name,
        # so another file can have the same short path: a mod's new one, or
        # the text file of every other language.
        def leads_back(name: str | None) -> bool:
            return bool(name) and where(_find_pamt_entry(name, d)) == where(e)

        # An index may end its folder's name with a slash: ui//x.html
        short = re.sub("/{2,}", "/", e.full_path or e.path)
        full = whole(e)
        own = ours.get(_bare_path(full))
        if own:
            return own[0]
        if _bare_path(short) not in keys and leads_back(short):
            return short
        return full if leads_back(full) else first.setdefault(where(e), given)

    def find(given: str) -> str:
        if is_dlc_path(given) or not as_written and is_table_path(given):
            return given
        g = _bare_path(given)
        if g in ours and not as_written:
            return ours[g][0]
        near = [(k, o[0]) for k, o in ours.items()
                if k.endswith("/" + g) or flat(k) == g]
        for d in dirs:
            e = _find_pamt_entry(given, d)
            if e is None:
                continue
            if as_written:
                return given if several(given, d) \
                    else first.setdefault(where(e), given)
            its = (_bare_path(e.path), _bare_path(whole(e)))
            if near and "/" in g and g not in its:
                break       # the game only has the name, in another folder
            if near and _settled_by_path(given, _get_pamt_index(d)) is None \
                    and same_name_entries(
                        Path(e.paz_file).parent / "0.pamt", given):
                # Several files have the short name: the mod's, if it has
                # one. Which of two is meant nobody can tell.
                theirs = [a for k, a in near if flat(k) == flat(its[1])]
                if theirs:
                    return theirs[0] if len(theirs) == 1 else given
            return game_name(given, e, d)
        return near[0][1] if near else given

    def name_of(given: str) -> str:
        if given not in known:
            known[given] = find(given)
        return known[given]
    return name_of


def _find_pamt_entries(game_file: str,
                       game_dir: Path) -> list[PazEntry]:
    """Return every PAMT entry that could plausibly match ``game_file``.

    #167 (AeGhBrA, jikulopo): Skip More Animations (Nexus 774) ships
    JSON intents whose ``game_file`` is e.g.
    ``sequencer/binary__/baseseq/gimmickcalledseq/foo.paseq`` but the
    real PAMT in 0014 only stores the basename-only form
    ``sequencer/foo.paseq``, and stores it TWICE under the same path
    (each pointing to a different blob). The old single-entry lookup
    only ever returned one twin, and if its bytes didn't match the
    patch's ``original`` field every change skipped and the file came
    out wrong. The apply loop now iterates this list and picks the
    twin whose bytes actually carry the patch's expected ``original``
    bytes; the leftover candidates remain a free retry pool for any
    future PAMT layout we haven't seen yet.

    The first entry of the returned list is the historical
    single-entry pick, so callers that retain "apply to entry 0"
    semantics never regress for files with a unique location.
    """
    index = _get_pamt_index(game_dir)
    game_file_lower = game_file.lower().replace("\\", "/")
    settled = _settled_by_path(game_file, index)
    if settled is not None and settled.full_path:
        # The mod names the file, so another one of that name isn't it,
        # whatever its bytes are.
        return [settled]
    seen: set[tuple] = set()
    out: list[PazEntry] = []

    def _add(entry: PazEntry) -> None:
        key = (entry.paz_file, entry.offset, entry.comp_size,
               entry.orig_size)
        if key in seen:
            return
        seen.add(key)
        out.append(entry)

    # Exact full-path match wins first.
    e = index.get(game_file_lower)
    if isinstance(e, PazEntry):
        _add(e)
    twins = index.get("__twins:" + game_file_lower)
    if isinstance(twins, list):
        for t in twins:
            _add(t)

    # Basename fallback walks every entry sharing this basename.
    game_basename = game_file_lower.rsplit("/", 1)[-1]
    bn_first = index.get(game_basename)
    if isinstance(bn_first, PazEntry):
        _add(bn_first)
    bn_all = index.get("__basename_all:" + game_basename)
    if isinstance(bn_all, list):
        for t in bn_all:
            _add(t)
    return out


def _dlc_only_row(game_file: str, vanilla_dir: Path, game_dir: Path
                  ) -> tuple[str, str] | None:
    """``(archive, table)`` for the mod_deltas row of a patch to a table
    only a DLC has, by whatever name, else None. The base game's index
    doesn't hold it, and its row must not name a DLC archive (CDUMM never
    changes one), so it goes beside the item table, with no byte range,
    like a Format 3 mod's (``import_handler._row_anchor``)."""
    from cdumm.engine.format3_206 import dlc_only_target
    only = dlc_only_target(game_file) if is_table_path(game_file) else None
    if only is None:
        return None
    beside = (_find_pamt_entry("iteminfo.pabgb", vanilla_dir)
              or _find_pamt_entry("iteminfo.pabgb", game_dir))
    if beside is None:
        return None
    return (f"{_derive_pamt_dir(beside.paz_file)}/{beside.paz_index}.paz",
            only)


def import_json_as_entr(patch_data: dict, game_dir: Path, db, deltas_dir: Path,
                        mod_name: str, existing_mod_id: int | None = None,
                        modinfo: dict | None = None,
                        config: "Config | None" = None) -> dict | None:
    """Import a JSON patch mod as ENTR deltas instead of FULL_COPY PAZ deltas.

    This produces entry-level deltas that compose correctly when multiple
    mods modify different entries in the same PAZ file.

    With ``existing_mod_id`` (update or reimport) the new deltas are built
    in a staging folder and only swapped in once the whole import has
    succeeded. Any failure, returned or raised, leaves the installed mod's
    row, config, deltas and folder untouched (GitHub #479). A row this
    call did not create is never deleted.

    Returns a result dict with mod_id and changed_files, or None on failure.
    """
    try:
        return _import_json_as_entr(
            patch_data, game_dir, db, deltas_dir, mod_name,
            existing_mod_id, modinfo, config)
    finally:
        if existing_mod_id:
            shutil.rmtree(
                deltas_dir / _staging_name(existing_mod_id),
                ignore_errors=True)


def _staging_name(mod_id: int) -> str:
    # Leading dot: never a valid mod id, so a staging folder left behind by
    # a crash is swept up as an orphan by cleanup_orphaned_deltas.
    return f".staging-{mod_id}"


def _swap_in_staged_deltas(db, mod_id: int, deltas_dir: Path,
                           work_dir: Path, final_dir: Path,
                           rows: list[tuple], json_source: str | None,
                           game_ver_hash: str | None) -> None:
    """Replace an installed mod's deltas with the freshly built staged set.

    The old folder is only moved aside until the database commit has
    succeeded, so a failure at any step puts it back and rolls the rows
    back. The mods row itself is never deleted, so its config, profile
    membership and Nexus link survive either way.
    """
    backup = deltas_dir / f".replaced-{mod_id}"
    shutil.rmtree(backup, ignore_errors=True)
    renumbered = _switched_off(db, mod_id) and not _same_patches(
        db, mod_id, work_dir / "source.json")
    moved_old = False
    swapped = False
    try:
        if final_dir.exists():
            os.replace(final_dir, backup)
            moved_old = True
        os.replace(work_dir, final_dir)
        swapped = True
        db.connection.execute(
            "DELETE FROM mod_deltas WHERE mod_id = ?", (mod_id,))
        if game_ver_hash:
            db.connection.execute(
                "UPDATE mods SET game_version_hash = ? WHERE id = ?",
                (game_ver_hash, mod_id))
        if json_source:
            db.connection.execute(
                "UPDATE mods SET json_source = ? WHERE id = ?",
                (json_source, mod_id))
        if renumbered:
            db.connection.execute(
                "UPDATE mods SET disabled_patches = NULL WHERE id = ?",
                (mod_id,))
        from cdumm.steam_fetch.offers import forget_refusals
        forget_refusals(db.connection, mod_id)
        db.connection.executemany(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, entry_path) "
            "VALUES (?, ?, ?, ?, ?, ?)", rows)
        db.connection.commit()
    except BaseException:
        try:
            db.connection.rollback()
        except Exception:
            pass
        # Put the old folder back. If that fails the backup stays on disk
        # (it is the only remaining copy) and is not deleted here.
        try:
            if swapped:
                shutil.rmtree(final_dir, ignore_errors=True)
            if moved_old:
                os.replace(backup, final_dir)
        except Exception:
            logger.error(
                "import_json_as_entr: could not restore the previous "
                "deltas for mod %d; they are kept at %s", mod_id, backup)
        raise
    shutil.rmtree(backup, ignore_errors=True)


def _import_json_as_entr(patch_data: dict, game_dir: Path, db,
                         deltas_dir: Path, mod_name: str,
                         existing_mod_id: int | None,
                         modinfo: dict | None,
                         config: "Config | None") -> dict | None:
    from cdumm.engine.delta_engine import save_entry_delta

    patch_data = usable_mod(patch_data)
    patches = patch_data["patches"]
    modinfo = plain_details(modinfo or patch_data)
    logger.info("import_json_as_entr: starting '%s' (%d patches)", mod_name, len(patches))

    if config is None and db is not None:
        from cdumm.storage.config import Config as _Config
        config = _Config(db)
    vanilla_dir = get_cdmods_root(config, game_dir) / "vanilla"
    if not vanilla_dir.exists():
        vanilla_dir = game_dir
        logger.info("import_json_as_entr: no vanilla dir, using game dir")
    patches = files_told(game_dir, vanilla_dir)(patch_data)["patches"]

    # Create mod entry in DB
    priority = db.connection.execute(
        "SELECT COALESCE(MAX(priority), 0) + 1 FROM mods").fetchone()[0]
    author = modinfo.get("author")
    version = modinfo.get("version")
    description = modinfo.get("description")

    # Stamp with current game version
    game_ver_hash = None
    try:
        from cdumm.engine.version_detector import detect_game_version
        game_ver_hash = detect_game_version(game_dir)
    except Exception:
        pass

    # Update/reimport: build into a staging folder and keep the new rows in
    # memory. The installed mod's rows and folder are not touched until the
    # swap after the loop, so any failure before it leaves them as they were.
    staged = bool(existing_mod_id)
    pending_rows: list[tuple] = []
    pending_json_source: str | None = None
    if existing_mod_id:
        mod_id = existing_mod_id
        final_delta_dir = deltas_dir / str(mod_id)
        work_delta_dir = deltas_dir / _staging_name(mod_id)
        shutil.rmtree(work_delta_dir, ignore_errors=True)
    else:
        cursor = db.connection.execute(
            "INSERT INTO mods (name, mod_type, priority, author, version, description, game_version_hash) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (_prettify(mod_name), "paz", priority, author, version, description, game_ver_hash))
        mod_id = cursor.lastrowid
        final_delta_dir = work_delta_dir = deltas_dir / str(mod_id)

    def _discard_new_row() -> None:
        # Only a row this call created is ever deleted. An existing mod is
        # left exactly as installed; its staging folder is removed by the
        # caller's finally block.
        if not staged:
            db.connection.execute("DELETE FROM mods WHERE id = ?", (mod_id,))
            db.connection.commit()

    # #145 Option Y: also archive the source JSON as json_source so the
    # apply-time aggregator can fold this mod's patches into a single
    # cross-mod pass. Without this, ENTR-imported mods ship as
    # pre-patched overlay bodies that can't combine with other mods'
    # patches when sizes diverge (size-change merge fallback drops one).
    try:
        import json as _json_for_archive
        mod_delta_dir = work_delta_dir
        mod_delta_dir.mkdir(parents=True, exist_ok=True)
        source_json_path = mod_delta_dir / "source.json"
        # Strip internal detector metadata (_json_path = WindowsPath,
        # not JSON-serialisable) before archiving.
        _archivable = {
            k: v for k, v in patch_data.items()
            if not k.startswith("_")
        }
        source_json_path.write_text(
            _json_for_archive.dumps(_archivable), encoding="utf-8")
        _final_source_json = str(final_delta_dir / "source.json")
        if staged:
            pending_json_source = _final_source_json
        else:
            db.connection.execute(
                "UPDATE mods SET json_source = ? WHERE id = ?",
                (_final_source_json, mod_id))
    except Exception as _archive_exc:
        # If archiving fails (disk full, permissions), the mod still
        # works via its ENTR deltas, the aggregator just won't see it.
        logger.warning(
            "import_json_as_entr: json_source archive failed for mod "
            "%d: %s", mod_id, _archive_exc)

    changed_files = []
    # Per-file failures accumulated during the loop. A file ends up
    # here when ALL of its patches mismatched; the GUI surfaces this
    # list as "X of Y files skipped" so users see WHICH file was
    # incompatible without rejecting the whole multi-file mod.
    # Bug from Faisal 2026-04-29: Faster NPC Animations (Instant)
    # ships 116 files; v3.2.4 rejected the whole mod when any single
    # one failed all-mismatch.
    skipped_files: list[dict] = []
    entry_cache: dict[str, PazEntry] = {}
    judged: list = []

    def _tables():
        """What Apply makes of the mod's data table changes, asked once."""
        if not judged:
            from cdumm.engine.format3_apply import judge_table_patches
            try:
                judged.append(judge_table_patches(
                    mod_id, _prettify(mod_name), ("source.json", patch_data),
                    patch_data, game_dir))
            except Exception:
                logger.warning("table changes of '%s' not judged", mod_name,
                               exc_info=True)
                judged.append(None)
        return judged[0]

    # ── AIO performance fix ──────────────────────────────────────────
    # Group patches by game_file BEFORE the per-file extract loop. AIO
    # mods (e.g. 0xNobody's stamina + spirit pack) ship multiple patch
    # entries that all target the same .pabgb. The original per-patch
    # loop re-extracted the same PAZ file once per patch, which on a
    # 4000-offset mod meant decompressing the same file 4000 times and
    # locking the import worker for over a minute. Grouping collapses
    # that to one extract + one delta save per unique game_file.
    plaintext_cache: dict[str, bytes] = {}
    grouped: dict[str, dict] = {}
    name_of = file_namer(game_dir, vanilla_dir, as_written=True)
    for _p in patches:
        gf = _p.get("game_file")
        if not gf or not _p.get("changes"):
            continue
        gf = name_of(gf)
        if gf not in grouped:
            grouped[gf] = {"game_file": gf, "changes": own_signature(_p)}
        else:
            grouped[gf]["changes"].extend(own_signature(_p))
    if len(grouped) < len(patches):
        logger.info(
            "import_json_as_entr: collapsed %d patches into %d unique "
            "game_files (saved %d redundant extracts)",
            len(patches), len(grouped), len(patches) - len(grouped))

    for patch in grouped.values():
        game_file = patch["game_file"]
        changes = patch["changes"]
        if not changes:
            continue

        # A table only a DLC has: Apply builds it from the stored JSON.
        dlc_row = _dlc_only_row(game_file, vanilla_dir, game_dir)
        if dlc_row is not None:
            _row = (mod_id, dlc_row[0], "", None, None, dlc_row[1])
            if staged:
                pending_rows.append(_row)
            else:
                db.connection.execute(
                    "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                    "byte_start, byte_end, entry_path) "
                    "VALUES (?, ?, ?, ?, ?, ?)", _row)
            changed_files.append({
                "file_path": dlc_row[0],
                "entry_path": dlc_row[1],
                "delta_path": "",
            })
            continue

        # Find PAMT entry
        logger.info("import_json_as_entr: looking up '%s' in PAMTs", game_file)
        if game_file.lower() not in entry_cache:
            entry = backup_entry(game_file, vanilla_dir, game_dir)
            if entry is None:
                entry = _find_pamt_entry(game_file, game_dir)
            if entry:
                entry_cache[game_file.lower()] = entry
                logger.info("import_json_as_entr: found '%s' in %s (offset=%d, comp=%d)",
                            game_file, Path(entry.paz_file).parent.name,
                            entry.offset, entry.comp_size)

        entry = entry_cache.get(game_file.lower())
        if entry is None:
            logger.error("Could not find '%s' in any PAMT index", game_file)
            _discard_new_row()
            return None

        # Extract and decompress
        logger.info("import_json_as_entr: extracting '%s' from %s", game_file, entry.paz_file)
        try:
            if not os.path.exists(entry.paz_file):
                logger.info("import_json_as_entr: PAZ not found at %s, trying game dir", entry.paz_file)
                game_entry = _find_pamt_entry(game_file, game_dir)
                if game_entry:
                    entry = game_entry
                    entry_cache[game_file.lower()] = entry
            plaintext = _extract_from_paz(entry)
            logger.info("import_json_as_entr: extracted %d bytes", len(plaintext))
        except Exception as e:
            try:
                game_entry = _find_pamt_entry(game_file, game_dir)
                if game_entry:
                    plaintext = _extract_from_paz(game_entry)
                    entry = game_entry
                    entry_cache[game_file.lower()] = entry
                else:
                    raise
            except Exception:
                logger.error("Failed to extract %s: %s", game_file, e)
                _discard_new_row()
                return None

        # v2 entry-anchored: resolve name→offset map for characterinfo.pabgb etc.
        name_offsets = None
        if any(c.get("entry") for c in changes):
            pabgh_file = header_path_for(game_file)
            pabgh_entry = entry_cache.get(pabgh_file.lower())
            if pabgh_entry is None:
                pabgh_entry = _find_pamt_entry(pabgh_file, game_dir)
                if pabgh_entry:
                    entry_cache[pabgh_file.lower()] = pabgh_entry
            if pabgh_entry:
                try:
                    pabgh_plain = _extract_from_paz(pabgh_entry)
                    name_offsets = _build_name_offsets_for_v2(
                        game_file, bytes(plaintext), pabgh_plain,
                        key_size=_pabgh_key_size_hint(
                            game_file, pabgh_plain))
                    if name_offsets is not None:
                        logger.info("Built v2 name index for %s: %d names",
                                    game_file, len(name_offsets))
                except Exception as e_pabgh:
                    logger.warning("v2 index build failed for %s: %s", pabgh_file, e_pabgh)

        # Apply byte patches
        modified = bytearray(plaintext)
        not_made: list[dict] = []
        applied, mismatched, relocated_count = _apply_byte_patches(
            modified, changes, vanilla_data=bytes(plaintext),
            name_offsets=name_offsets, skipped_out=not_made)
        if relocated_count:
            logger.info("Applied %d/%d patches to %s (mismatched=%d, relocated=%d)",
                         applied, len(changes), game_file, mismatched, relocated_count)
        else:
            logger.info("Applied %d/%d patches to %s (mismatched=%d)",
                         applied, len(changes), game_file, mismatched)

        # #167 follow-up (jikulopo retest of v3.3.14): the v3.3.13 retry
        # block landed in convert_json_patch_to_paz, but Format 3 mods
        # like Skip More Animations come through import_json_as_entr
        # which had no retry at all. With the wrong twin picked, every
        # change mismatched and the file was skipped at import time so
        # the mount-time retry never got a chance to see anything. Walk
        # the basename twins here too and adopt whichever twin lands
        # the most patches.
        if mismatched > 0 and applied == 0:
            tried_keys = {(entry.paz_file, entry.offset)}
            candidates: list[PazEntry] = []
            for src_dir in (vanilla_dir, game_dir):
                for cand in _find_pamt_entries(game_file, src_dir):
                    key = (cand.paz_file, cand.offset)
                    if key in tried_keys:
                        continue
                    tried_keys.add(key)
                    # Another file of that name was asked by files_told.
                    if is_table_path(game_file) \
                            or _place(cand) == _place(entry):
                        candidates.append(cand)
            for cand in candidates:
                if not os.path.exists(cand.paz_file):
                    continue
                try:
                    alt_plain = _extract_from_paz(cand)
                except Exception as e_alt:
                    logger.debug(
                        "#167 import retry: skip candidate %s for %s: %s",
                        cand.paz_file, game_file, e_alt)
                    continue
                alt_modified = bytearray(alt_plain)
                alt_not_made: list[dict] = []
                alt_applied, alt_mis, alt_reloc = _apply_byte_patches(
                    alt_modified, changes,
                    vanilla_data=bytes(alt_plain),
                    name_offsets=name_offsets, skipped_out=alt_not_made)
                if alt_applied > applied:
                    not_made = alt_not_made
                    logger.info(
                        "#167 import twin-retry: %s now resolves to %s "
                        "(applied %d->%d, mismatched %d->%d)",
                        game_file,
                        os.path.basename(cand.paz_file),
                        applied, alt_applied, mismatched, alt_mis)
                    entry = cand
                    entry_cache[game_file.lower()] = entry
                    plaintext = alt_plain
                    modified = alt_modified
                    applied = alt_applied
                    mismatched = alt_mis
                    relocated_count = alt_reloc
                    if mismatched == 0:
                        break

        # Apply doesn't write a game 2.06+ table at the mod's offsets: it
        # translates the changes, and those of a mod for an older game too.
        # So one whose bytes aren't at its offsets here is Apply's to make,
        # from the stored JSON, or to leave out: a part of it never lands.
        if mismatched > 0 and is_table_path(game_file):
            verdict = _tables()
            if verdict is not None and game_file in verdict.files:
                if game_file not in verdict.fits:
                    skipped_files.append({
                        "game_file": game_file,
                        "mismatched": mismatched,
                        "reason": "table_changes_left_out",
                    })
                    continue
                paz = (f"{_derive_pamt_dir(entry.paz_file)}/"
                       f"{entry.paz_index}.paz")
                _row = (mod_id, paz, "", entry.offset,
                        entry.offset + entry.comp_size, entry.path)
                if staged:
                    pending_rows.append(_row)
                else:
                    db.connection.execute(
                        "INSERT INTO mod_deltas (mod_id, file_path, "
                        "delta_path, byte_start, byte_end, entry_path) "
                        "VALUES (?, ?, ?, ?, ?, ?)", _row)
                changed_files.append({
                    "file_path": paz,
                    "entry_path": entry.path,
                    "delta_path": "",
                })
                continue

        # All patches failed for THIS file due to byte mismatch.
        # For a single-file mod, this is a genuine version-incompat
        # rejection. For a multi-file mod, this might be ONE bad
        # file out of many, accumulate it and continue so the
        # other files still apply. Final whole-mod rejection happens
        # post-loop if changed_files stays empty AND every file
        # ended up here.
        if mismatched > 0 and applied == 0 and bytes(modified) == plaintext:
            game_ver = patch_data.get("game_version", "unknown")
            logger.warning(
                "All %d patches mismatched for %s, file skipped "
                "(mod targets game version %s).",
                mismatched, game_file, game_ver)
            skipped_files.append({
                "game_file": game_file,
                "mismatched": mismatched,
                "reason": "all_patches_mismatched",
            })
            continue

        # PARTIAL mismatch on a data-table (.pabgb / .pabgh / .pamt):
        # Shipping half-patched data crashes the game (socket counts vs
        # cost tables drift, entry counts vs entries drift, etc.).
        # Kliff Wears Damiane V2 is the reference case: 458/464 patches
        # apply, 6 miss, a 4.6 MB delta gets stored, user enables it,
        # game crashes on splash. Abort the import with a clear error.
        # Authors of cost-only / scalar-only mods (e.g. Refinement Cost
        # Reforged, 7959/7976 verified) can opt-in via
        # `allow_partial_apply: true` to bypass this gate.
        if mismatched > 0 and _should_reject_partial_pabgb(
                game_file, applied, mismatched, patch_data):
            game_ver = patch_data.get("game_version", "unknown")
            logger.error(
                "JSON import: aborting, %d of %d patches mismatched on "
                "data table %s. Shipping a partial data table crashes "
                "the game. Mod was built for game version %s.",
                mismatched, applied + mismatched, game_file, game_ver)
            _discard_new_row()
            return {"changed_files": [], "version_mismatch": True,
                    "game_file": game_file, "game_version": game_ver,
                    "mismatched": mismatched,
                    "partial_abort": True,
                    "patches_applied": applied,
                    "patches_total": applied + mismatched}

        if bytes(modified) == plaintext:
            # Content unchanged. Could mean: (a) patches had no effect, or
            # (b) game file already has the patched values (mod already applied).
            # For case (b), try to get vanilla content to compare against.
            # If modified differs from vanilla, the mod IS doing something.
            vanilla_content = None
            if applied > 0:
                try:
                    van_entry = backup_entry(
                        game_file, vanilla_dir, game_dir)
                    if van_entry and os.path.exists(van_entry.paz_file):
                        vanilla_content = _extract_from_paz(van_entry)
                except Exception:
                    pass
            if vanilla_content is not None and bytes(modified) != vanilla_content:
                logger.info("Mod already applied to %s, using current content as delta", game_file)
            elif vanilla_content is None and applied > 0:
                logger.info("Mod likely already applied to %s (no vanilla to verify), creating delta", game_file)
            else:
                logger.info("No changes after patching %s, skipping", game_file)
                continue

        # Determine PAZ file path for this entry
        pamt_dir = _derive_pamt_dir(entry.paz_file)
        paz_file_path = f"{pamt_dir}/{entry.paz_index}.paz"

        # Apply makes all of a mod's changes to a file or none. A copy with
        # some of them would be installed in their place, so the card gets
        # none, like a bare .json file's: Apply works from the stored JSON.
        # Unless its author allows a part.
        if (not_made and not is_table_path(game_file)
                and not _allow_partial_apply(patch_data)):
            _row = (mod_id, paz_file_path, "", entry.offset,
                    entry.offset + entry.comp_size, entry.path)
            if staged:
                pending_rows.append(_row)
            else:
                db.connection.execute(
                    "INSERT INTO mod_deltas (mod_id, file_path, "
                    "delta_path, byte_start, byte_end, entry_path) "
                    "VALUES (?, ?, ?, ?, ?, ?)", _row)
            changed_files.append({
                "file_path": paz_file_path,
                "entry_path": entry.path,
                "delta_path": "",
            })
            continue

        # Save as ENTR delta
        metadata = {
            "pamt_dir": pamt_dir,
            "entry_path": entry.path,
            "full_path": entry.full_path,
            "paz_index": entry.paz_index,
            "compression_type": entry.compression_type,
            "flags": entry.flags,
            "vanilla_offset": entry.offset,
            "vanilla_comp_size": entry.comp_size,
            "vanilla_orig_size": entry.orig_size,
            "encrypted": entry.encrypted,
            # the game's file with this mod's patch, not one the mod ships
            "byte_patch": True,
        }

        # Semantic annotation: mark entry path as semantically parseable
        # Full field-level diff requires both .pabgb body + .pabgh header,
        # which are only available at the PAZ level (not individual entries).
        # The semantic engine handles this during Apply/conflict detection.
        try:
            from cdumm.semantic.parser import identify_table_from_path
            sem_table = identify_table_from_path(entry.path)
            if sem_table:
                metadata["semantic_table"] = sem_table
                logger.info("Semantic: %s is parseable table '%s'",
                            entry.path, sem_table)
        except Exception:
            pass

        safe_name = f"{pamt_dir}_{entry.path.replace('/', '_')}.entr"
        delta_path = final_delta_dir / safe_name
        save_entry_delta(bytes(modified), metadata, work_delta_dir / safe_name)

        # DB entry (deferred until the swap when updating an installed mod)
        _row = (mod_id, paz_file_path, str(delta_path),
                entry.offset, entry.offset + entry.comp_size, entry.path)
        if staged:
            pending_rows.append(_row)
        else:
            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                "byte_start, byte_end, entry_path) "
                "VALUES (?, ?, ?, ?, ?, ?)", _row)

        changed_files.append({
            "file_path": paz_file_path,
            "entry_path": entry.path,
            "delta_path": str(delta_path),
        })

        logger.info("ENTR delta: %s in %s (comp=%d, orig=%d)",
                     entry.path, paz_file_path, entry.comp_size, entry.orig_size)

    if not changed_files:
        # No changes produced. Two distinct reasons matter to the user:
        #  (a) ALL files in the mod failed with version mismatches , 
        #      the mod is genuinely incompatible with the current game
        #      build. Surface as version_mismatch so the importer
        #      shows the same banner the single-file path always did.
        #  (b) Mod parsed but produced empty patches (zero changes).
        #      Same removal as before.
        _discard_new_row()
        if skipped_files:
            game_ver = patch_data.get("game_version", "unknown")
            logger.error(
                "All %d files in this mod failed with byte mismatches, "
                "mod targets game version %s.",
                len(skipped_files), game_ver)
            return {
                "changed_files": [],
                "version_mismatch": True,
                "game_file": skipped_files[0].get("game_file", "?"),
                "game_version": game_ver,
                "mismatched": sum(s.get("mismatched", 0)
                                  for s in skipped_files),
                "skipped_files": skipped_files,
            }
        logger.info("Removed empty mod entry %d (no changes)", mod_id)
        return {"mod_id": None, "changed_files": [], "name": mod_name}

    if staged:
        _swap_in_staged_deltas(
            db, mod_id, deltas_dir, work_delta_dir, final_delta_dir,
            pending_rows, pending_json_source, game_ver_hash)

    # Archive JSON source for auto-reimport after game updates
    sources_dir = deltas_dir.parent / "sources" / str(mod_id)
    try:
        if sources_dir.exists():
            shutil.rmtree(sources_dir)
        sources_dir.mkdir(parents=True, exist_ok=True)
        # Copy the original JSON file and any sibling JSONs (for multi-preset mods)
        # Prefer _original_source (set by toggle picker) over _json_path (may be temp file)
        json_path = patch_data.get("_original_source") or patch_data.get("_json_path")
        if json_path and Path(json_path).exists():
            src = Path(json_path)
            if src.is_file():
                # Copy all sibling JSON files so Configure can show all presets
                parent = src.parent
                copied = False
                for sibling in parent.glob("*.json"):
                    shutil.copy2(sibling, sources_dir / sibling.name)
                    copied = True
                if not copied:
                    shutil.copy2(src, sources_dir / src.name)
            elif src.is_dir():
                shutil.copytree(src, sources_dir, dirs_exist_ok=True)
        db.connection.execute(
            "UPDATE mods SET source_path = ? WHERE id = ?",
            (str(sources_dir), mod_id))
        logger.info("Archived JSON source: %s -> %s", mod_name, sources_dir)
    except Exception as e:
        logger.warning("Failed to archive JSON source: %s", e)

    db.connection.commit()
    return {
        "mod_id": mod_id,
        "changed_files": changed_files,
        "name": mod_name,
        "skipped_files": skipped_files,
    }


# ── Mount-time patching (Phase 3) ──────────────────────────────────

def import_json_fast(
    patch_data: dict, game_dir: Path, db, mods_dir: Path,
    mod_name: str, existing_mod_id: int | None = None,
    modinfo: dict | None = None,
    config: "Config | None" = None,
) -> dict | None:
    """Fast-import a JSON mod: store the file + lightweight DB entries only.

    No PAZ extraction, no delta generation, no compression.
    Patches are applied from vanilla at Apply time (mount-time patching).

    Returns result dict with mod_id and entry_paths, or None on failure.
    """
    patch_data = usable_mod(patch_data)
    patches = patch_data["patches"]
    modinfo = {**plain_details(patch_data), **{
        k: v for k, v in plain_details(modinfo).items() if v}}
    logger.info("import_json_fast: '%s' (%d patches)", mod_name, len(patches))

    # Validate: check all game_files exist in PAMTs
    if config is None and db is not None:
        from cdumm.storage.config import Config as _Config
        config = _Config(db)
    vanilla_dir = get_cdmods_root(config, game_dir) / "vanilla"
    if not vanilla_dir.exists():
        vanilla_dir = game_dir

    entry_paths = []
    pamt_dirs = {}
    for patch in files_told(game_dir, vanilla_dir)(patch_data)["patches"]:
        game_file = patch["game_file"]
        dlc_row = _dlc_only_row(game_file, vanilla_dir, game_dir)
        if dlc_row is not None:
            entry_paths.append({
                "entry_path": dlc_row[1], "paz_file_path": dlc_row[0],
                "byte_start": None, "byte_end": None})
            continue
        entry = backup_entry(game_file, vanilla_dir, game_dir)
        if entry is None:
            entry = _find_pamt_entry(game_file, game_dir)
        if entry is None:
            logger.error("import_json_fast: game file '%s' not found in PAMTs", game_file)
            return None
        pamt_dir = _derive_pamt_dir(entry.paz_file)
        paz_file_path = f"{pamt_dir}/{entry.paz_index}.paz"
        entry_paths.append({
            "game_file": game_file,
            "entry_path": entry.path,
            "full_path": entry.full_path,
            "paz_file_path": paz_file_path,
            "pamt_dir": pamt_dir,
            "byte_start": entry.offset,
            "byte_end": entry.offset + entry.comp_size,
        })
        pamt_dirs[game_file] = pamt_dir

    # Store JSON file in CDMods/mods/
    mods_dir.mkdir(parents=True, exist_ok=True)
    _safe_name = stored_name(mod_name)
    json_dest = mods_dir / f"{_safe_name}.json"
    # Two different mods can share a title (a Format 3 mod and a JSON
    # patch mod both called "DropSets Mod"): each keeps its own file, and
    # an update writes the mod's own one (as _persist_format3_mod does).
    if existing_mod_id:
        _row = db.connection.execute(
            "SELECT json_source FROM mods WHERE id = ?",
            (existing_mod_id,)).fetchone()
        _own = _row[0] if _row and _row[0] else None
        if _own and Path(_own).parent == mods_dir:
            json_dest = Path(_own)
    _taken = {r[0] for r in db.connection.execute(
        "SELECT json_source FROM mods WHERE id != ? "
        "AND json_source IS NOT NULL", (existing_mod_id or -1,))}
    _n = 2
    while str(json_dest) in _taken:
        json_dest = mods_dir / f"{_safe_name}_{_n}.json"
        _n += 1
    import json
    json_source_path = patch_data.get("_original_source") or patch_data.get("_json_path")
    if json_source_path and Path(json_source_path).exists():
        import shutil
        try:
            _same = Path(json_source_path).resolve() == json_dest.resolve()
        except OSError:
            _same = False
        try:
            load_mod_json(json_source_path)
            _reads = True
        except ValueError:
            _reads = False
    if json_source_path and Path(json_source_path).exists() and _reads:
        if not _same:
            shutil.copy2(json_source_path, json_dest)
    else:
        # Write from parsed data. The import reads files with comments or
        # a comma too many, which Apply and the screens don't.
        export_data = {k: v for k, v in patch_data.items() if not k.startswith("_")}
        json_dest.write_text(json.dumps(export_data, indent=2), encoding="utf-8")

    # Create/update DB entry
    priority = db.connection.execute(
        "SELECT COALESCE(MAX(priority), 0) + 1 FROM mods").fetchone()[0]
    author = modinfo.get("author")
    version = modinfo.get("version")
    description = modinfo.get("description")

    game_ver_hash = None
    try:
        from cdumm.engine.version_detector import detect_game_version
        game_ver_hash = detect_game_version(game_dir)
    except Exception:
        pass

    if existing_mod_id:
        mod_id = existing_mod_id
        db.connection.execute("DELETE FROM mod_deltas WHERE mod_id = ?", (mod_id,))
        # Clear disabled_patches on reimport, indices may not match new version
        db.connection.execute(
            "UPDATE mods SET json_source = ?, game_version_hash = ?, "
            "disabled_patches = NULL, last_apply_skipped_count = 0, "
            "last_apply_skip_summary = NULL WHERE id = ?",
            (str(json_dest), game_ver_hash, mod_id))
        from cdumm.steam_fetch.offers import forget_refusals
        forget_refusals(db.connection, mod_id)
    else:
        cursor = db.connection.execute(
            "INSERT INTO mods (name, mod_type, priority, author, version, "
            "description, game_version_hash, json_source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_prettify(mod_name), "paz", priority, author, version,
             description, game_ver_hash, str(json_dest)))
        mod_id = cursor.lastrowid

    # Create lightweight mod_deltas rows (for conflict detection + Apply)
    # No actual delta files, just entry_path references
    changed_files = []
    for ep in entry_paths:
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, entry_path) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (mod_id, ep["paz_file_path"], "",
             ep["byte_start"], ep["byte_end"], ep["entry_path"]))
        changed_files.append({
            "file_path": ep["paz_file_path"],
            "entry_path": ep["entry_path"],
            "delta_path": "",
        })

    # Also archive JSON source for Configure/preset picker
    sources_dir = mods_dir.parent / "sources" / str(mod_id)
    try:
        import shutil
        if sources_dir.exists():
            shutil.rmtree(sources_dir)
        sources_dir.mkdir(parents=True, exist_ok=True)
        if json_source_path and Path(json_source_path).exists():
            src = Path(json_source_path)
            if src.is_file():
                # Copy source + siblings only if in a mod-specific folder
                # (not a crowded downloads dir). Limit to 20 files max.
                siblings = list(src.parent.glob("*.json"))
                if len(siblings) <= 20:
                    for sibling in siblings:
                        shutil.copy2(sibling, sources_dir / sibling.name)
                else:
                    shutil.copy2(src, sources_dir / src.name)
            elif src.is_dir():
                shutil.copytree(src, sources_dir, dirs_exist_ok=True)
        db.connection.execute(
            "UPDATE mods SET source_path = ? WHERE id = ?",
            (str(sources_dir), mod_id))
    except Exception as e:
        logger.warning("Failed to archive JSON source: %s", e)

    db.connection.commit()
    if existing_mod_id:
        # The same file again looks like no change to the next Apply, which
        # then wouldn't put back what this took off the card.
        from cdumm.engine.apply_engine import invalidate_apply_fingerprint
        invalidate_apply_fingerprint(game_dir, config)
    logger.info("import_json_fast: stored '%s' (mod_id=%d, %d entries)",
                mod_name, mod_id, len(entry_paths))
    return {"mod_id": mod_id, "changed_files": changed_files, "name": mod_name}


def unfit_note(patch_data: dict, game_dir: Path, db, mod_id: int | None,
               told: Iterable[str] = ()) -> str:
    """What Apply will leave out of a byte patch that was just imported as
    ``mod_id`` because it can't be done in the game's file, for the import's
    message. Apply makes all of a mod's changes to a file or none. Data
    tables aren't looked at: ``byte_patch_note`` tells about those.
    ``told``: files the player reads about already. Only reads."""
    from cdumm.archive.papgt_manager import game_uses_signed_index
    from cdumm.engine.apply_engine import collect_paz_dir_overrides
    from cdumm.archive.same_name import same_name_entries
    from cdumm.engine.game_source import (
        GameFileError, GameSource, entry_is_whole,
    )
    from cdumm.engine.runtime_apply import same_file, take_unsafe_byte_patches
    from cdumm.storage.config import Config as _Config
    vanilla_dir = get_cdmods_root(_Config(db), game_dir) / "vanilla"
    name_of = file_namer(game_dir, vanilla_dir, as_written=True)
    game = GameSource(game_dir, vanilla_dir, db)
    off = _switched_off(db, mod_id)
    files: dict[str, list[dict]] = {}
    at = 0
    told_apart = files_told(game_dir, vanilla_dir)
    for p in told_apart(usable_mod(patch_data))["patches"]:
        changes = [c for n, c in enumerate(own_signature(p), at)
                   if n not in off]
        at += len(p["changes"])
        if changes and not is_table_path(p["game_file"]):
            files.setdefault(name_of(p["game_file"]), []).extend(changes)

    # Where the files are that the import kept a patched copy of: every
    # change fitted there, or the author allows a part.
    copied = set(db.connection.execute(
        "SELECT file_path, byte_start FROM mod_deltas WHERE mod_id = ? "
        "AND delta_path != '' AND entry_path IS NOT NULL", (mod_id,)))
    signed = game_uses_signed_index(game_dir)
    of_mods: list[str] | None = None

    partial = _allow_partial_apply(patch_data)
    in_part: list[str] = []

    def kept(file: str, its: PazEntry) -> PazEntry | None:
        """The file ``its``, if the import kept a patched copy of it."""
        return next((
            e for d in (vanilla_dir, game_dir) if copied
            for e in _find_pamt_entries(file, d)
            if (f"{_derive_pamt_dir(e.paz_file)}/{e.paz_index}.paz",
                e.offset) in copied and _place(e) == _place(its)
            and entry_is_whole(e)), None)

    def told_of(out: list[dict], changes: list[dict]) -> str:
        why = out[0]["reason"]
        if why == "byte mismatch":
            why = "the game has other bytes there"
        return (f"{len(out)} of {len(changes)} change(s) "
                f"(at offset {out[0]['offset']}: {why})")

    def partly(file: str, e: PazEntry, out: list[dict],
               changes: list[dict]) -> str | None:
        """The author allows the mod without the changes ``out``."""
        if _settled_by_path(file, _get_pamt_index(game_dir)) is None \
                and same_name_entries(
                    Path(e.paz_file).parent / "0.pamt", file):
            return ("the game has that file name in several folders, "
                    "and the mod doesn't say which one it means")
        in_part.append(f"- {file}: {told_of(out, changes)}")
        return None

    def problem(file: str, changes: list[dict]) -> str | None:
        nonlocal of_mods
        entry = first_whole_entry(file, vanilla_dir, game_dir)
        if entry is None:
            return None
        # This game version's Apply takes no change it can't check either.
        left = take_unsafe_byte_patches(
            {"patches": [{"game_file": file, "changes": changes}]},
            lambda _file: False) if signed else []
        unsafe = left[0][2] if left else None
        if (copy := kept(file, entry)) is not None:
            if partial and not unsafe and (out := _misses(copy, changes)):
                return partly(file, copy, out, changes)
            return unsafe
        if not _misses(entry, changes):
            return unsafe
        # The patch is made on the copy of a mod that brings the file.
        if of_mods is None:
            of_mods = [name for path, o in collect_paz_dir_overrides(
                db, names_only=True).items() for name in (path, o["short"])]
        if any(same_file(f, file) for f in of_mods):
            return unsafe
        # The game's archive can have another mod's bytes in it: only its
        # own file tells. Hashing one takes a while, so not before.
        try:
            entry = game.entry(file)
        except GameFileError as e:
            logger.info("not checked whether the changes to %s fit: %s",
                        file, e)
            return unsafe
        if entry is None or not (out := _misses(entry, changes)):
            return unsafe
        if partial and not unsafe and len(out) < len(changes):
            return partly(file, entry, out, changes)
        return told_of(out, changes)

    lines: list[str] = []
    for file in sorted(files.keys() - set(told)):
        try:
            why = problem(file, files[file])
        except Exception:
            logger.warning("not checked whether the changes to %s fit",
                           file, exc_info=True)
            continue
        if why:
            lines.append(f"- {file}: {why}")

    def shown(lines: list[str]) -> str:
        if len(lines) > 4:
            logger.info("changes that don't fit: %s", "; ".join(lines))
            more = f"- and {len(lines) - 4} more file(s), in the log"
            return "\n".join([*lines[:4], more])
        return "\n".join(lines)

    notes = []
    if lines:
        notes.append(
            f"CDUMM leaves out everything this mod changes in {len(lines)} "
            f"game file(s), because not all of it can be done there. The mod "
            f"needs an update from its author:\n" + shown(lines))
    if in_part:
        notes.append("Some changes of this mod don't fit the game. Its "
                     "author allows it to be installed without them:\n"
                     + shown(in_part))
    return "\n".join(notes)


def _misses(entry: PazEntry, changes: list[dict],
            data: bytes | None = None) -> list[dict]:
    """The changes that can't be made in ``entry``, with the reasons.
    ``data``: what it holds, if that was read already."""
    if data is None:
        data = _extract_from_paz(entry)
    out: list[dict] = []
    _apply_byte_patches(bytearray(data), changes,
                        vanilla_data=bytes(data), skipped_out=out)
    return out


def _switched_off(db, mod_id: int | None) -> set[int]:
    """The places of the changes the player has switched off."""
    row = db.connection.execute(
        "SELECT disabled_patches FROM mods WHERE id = ?",
        (mod_id,)).fetchone()
    try:
        return set(json.loads(row[0])) if row and row[0] else set()
    except (ValueError, TypeError):
        return set()


def _same_patches(db, mod_id: int, new: Path) -> bool:
    """Whether the installed mod's changes are those of ``new``. The changes
    the player switched off are places in that list."""
    row = db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mod_id,)).fetchone()
    try:
        old, now = (load_mod_json(p)["patches"] for p in (Path(row[0]), new))
    except Exception:  # noqa: BLE001 - not known to be the same
        return False
    return old == now


class VanillaSourceUnavailable(Exception):
    """Raised by a vanilla-source resolver when no safe source exists.

    ``safe`` means either the vanilla backup is present, or the live
    PAZ has been hash-verified against the snapshot fingerprint. When
    neither holds, the patch must be skipped, applying against modded
    bytes would produce a corrupt overlay.
    """


def process_json_patches_for_overlay(
    mod_id: int, json_source: str, game_dir: Path,
    disabled_indices: list[int] | None = None,
    custom_values: dict | None = None,
    vanilla_source_resolver=None,
    errors_out: list[str] | None = None,
    skipped_out: list[dict] | None = None,
    config: "Config | None" = None,
) -> list[tuple[bytes, dict]]:
    """Process a JSON mod's patches at Apply time (mount-time patching).

    Reads the stored JSON, extracts each target from vanilla PAZ,
    applies byte patches with pattern scan, and returns overlay entries.

    If disabled_indices is provided, individual changes at those flat
    indices are skipped (per-patch toggle feature).

    ``vanilla_source_resolver`` is an optional callable that takes a
    game-relative file path and returns a :class:`PazEntry` pointing at
    a known-clean (vanilla or hash-verified live) PAZ. Raising
    :class:`VanillaSourceUnavailable` causes the patch to be skipped
    with a logged error. When not supplied, the legacy inline lookup
    is used, the caller in apply_engine.py normally provides a
    resolver so the live-PAZ fallback can self-heal after a missing
    vanilla backup.

    ``errors_out`` is an optional mutable list the function will append
    user-facing error strings to, used to surface partial-apply aborts
    (Kliff Wears Damiane style mods that mismatch against the current
    game version) via InfoBar without crashing the game on a half-
    patched data table.

    Returns list of (decompressed_content, metadata) tuples ready for
    the overlay builder.
    """
    import json
    json_path = Path(json_source)
    if not json_path.exists():
        logger.error("JSON source not found: %s", json_source)
        return []

    # utf-8-sig matches the BOM-tolerant readers elsewhere in this
    # module so user-edited mod JSONs from Notepad don't fail apply.
    patch_data = json.loads(json_path.read_text(encoding="utf-8-sig"))
    patches = patch_data.get("patches", [])
    if not patches:
        return []

    vanilla_dir = get_cdmods_root(config, game_dir) / "vanilla"
    if not vanilla_dir.exists():
        vanilla_dir = game_dir

    overlay_entries = []
    disabled = set(disabled_indices) if disabled_indices else set()
    flat_idx = 0  # global index across all patches' changes

    # GitHub #105 pitonpp instrumentation: log how many patches we are
    # about to process so a bundle that produces APPLY_SILENT_FAILURE
    # can be cross-referenced against the early-exit branches below.
    logger.info(
        "mount-time: process_json_patches_for_overlay entering with "
        "%d patch group(s) from synth %s", len(patches),
        Path(json_source).name)

    for patch in patches:
        tick()
        game_file = patch["game_file"]
        all_changes = patch.get("changes", [])
        if not all_changes:
            logger.info(
                "mount-time: patch group %r has no changes, skipping",
                game_file)
            continue

        # Filter out disabled changes (per-patch toggle)
        if disabled:
            changes = []
            for c in all_changes:
                if flat_idx not in disabled:
                    changes.append(c)
                flat_idx += 1
        else:
            changes = all_changes
            flat_idx += len(all_changes)

        # Apply custom values (inline editing) to patched bytes
        if custom_values:
            changes = apply_custom_values(changes, custom_values)

        if not changes:
            continue

        # Find entry in PAMT, prefer vanilla backup over game dir.
        # When the caller supplied a resolver, it's responsible for
        # deciding vanilla vs live (with hash verification) so the
        # bytes we get back are always safe to treat as vanilla.
        if vanilla_source_resolver is not None:
            try:
                entry = vanilla_source_resolver(game_file)
            except VanillaSourceUnavailable as e:
                logger.error("mount-time: %s", e)
                continue
            try:
                plaintext = _extract_from_paz(entry)
            except Exception as e:
                logger.error("mount-time: failed to extract '%s': %s",
                             game_file, e)
                continue
            vanilla_ref = bytes(plaintext)
        else:
            entry = first_whole_entry(game_file, vanilla_dir, game_dir)
            from_vanilla = entry is not None and Path(
                entry.paz_file).is_relative_to(vanilla_dir)
            if entry is None:
                logger.error("mount-time: game file '%s' not found",
                             game_file)
                continue
            try:
                plaintext = _extract_from_paz(entry)
            except Exception as e:
                logger.error("mount-time: failed to extract '%s': %s",
                             game_file, e)
                continue
            # For pattern scan: only trust as vanilla if actually vanilla
            vanilla_ref = bytes(plaintext) if from_vanilla else None

        # v2 entry-anchored: build name→offset map when any change uses `entry`
        name_offsets = None
        any_entry_anchored = any(c.get("entry") for c in changes)
        if any_entry_anchored:
            pabgh_file = header_path_for(game_file)
            pabgh_entry = None
            if vanilla_source_resolver is not None:
                try:
                    pabgh_entry = vanilla_source_resolver(pabgh_file)
                except VanillaSourceUnavailable:
                    pabgh_entry = None
            else:
                pabgh_entry = first_whole_entry(
                    pabgh_file, vanilla_dir, game_dir)
            if pabgh_entry:
                try:
                    pabgh_plain = _extract_from_paz(pabgh_entry)
                    name_offsets = _build_name_offsets_for_v2(
                        game_file, bytes(plaintext), pabgh_plain,
                        key_size=_pabgh_key_size_hint(
                            game_file, pabgh_plain))
                    # GitHub #105 pitonpp diagnostic: when this lookup
                    # silently mismatches on macOS, mount-time can't
                    # resolve any entry-anchored change. Log the index
                    # state so the next bundle pins the failure stage.
                    if name_offsets is None:
                        logger.warning(
                            "mount-time: v2 index for %r built but "
                            "_build_name_offsets returned None "
                            "(plaintext=%d bytes, pabgh=%d bytes)",
                            game_file, len(plaintext), len(pabgh_plain))
                    else:
                        logger.info(
                            "mount-time: v2 index for %r ready "
                            "(%d named offsets across %d entry-anchored "
                            "changes)", game_file, len(name_offsets),
                            sum(1 for c in changes if c.get("entry")))
                except Exception as e_pabgh:
                    logger.warning("mount-time: v2 index build failed for %s: %s",
                                   pabgh_file, e_pabgh)
            else:
                logger.warning(
                    "mount-time: companion pabgh %r not found in "
                    "vanilla or game dir; %d entry-anchored change(s) "
                    "for %r cannot be applied without an entry "
                    "offset map (#105 pitonpp macOS diagnostic)",
                    pabgh_file,
                    sum(1 for c in changes if c.get("entry")),
                    game_file)

        # All-or-nothing per mod (Faisal 2026-05-04): if any of a
        # mod's changes mismatch vanilla, drop EVERY change from that
        # mod for this Apply. Coordinated multi-patch mods (max value
        # + drain rate + regen rate) leave the game in a worse state
        # when partially applied than when fully skipped.
        signature = patch.get("signature")
        # #167 follow-up (jikulopo retest on v3.3.13): the tainted-mod
        # guard runs BEFORE _apply_byte_patches, so the post-apply
        # twin-retry that shipped in v3.3.13 never fired for
        # gimmick_craft_stone_repair_01 and its two siblings: the
        # guard saw every change mismatch the wrong twin's bytes,
        # dropped all 6 changes, and the code below skipped the file
        # before any retry could happen. Try the alternate twins HERE
        # too, using a temp skipped buffer so the wrong-twin skips
        # don't leak into skipped_out if a twin actually matches.
        _pre_filter_changes = list(changes)
        _pre_filter_count = len(_pre_filter_changes)
        _tmp_skipped: list = []
        changes = filter_changes_by_tainted_mods(
            changes, bytes(plaintext), signature=signature,
            name_offsets=name_offsets, skipped_out=_tmp_skipped)
        if not changes and _pre_filter_count > 0 and vanilla_source_resolver is None:
            tried_keys = {(entry.paz_file, entry.offset)}
            for src_dir in (vanilla_dir, game_dir):
                for cand in _find_pamt_entries(game_file, src_dir):
                    key = (cand.paz_file, cand.offset)
                    if key in tried_keys:
                        continue
                    tried_keys.add(key)
                    if not os.path.exists(cand.paz_file):
                        continue
                    try:
                        alt_plain = _extract_from_paz(cand)
                    except Exception as e_alt:
                        logger.debug(
                            "#167 pre-filter retry: skip %s: %s",
                            cand.paz_file, e_alt)
                        continue
                    alt_skipped: list = []
                    alt_changes = filter_changes_by_tainted_mods(
                        list(_pre_filter_changes), bytes(alt_plain),
                        signature=signature,
                        name_offsets=name_offsets,
                        skipped_out=alt_skipped)
                    if len(alt_changes) > len(changes):
                        logger.info(
                            "#167 mount-time pre-filter twin-retry: %s "
                            "now resolves to %s (kept %d/%d vs %d/%d)",
                            game_file,
                            os.path.basename(cand.paz_file),
                            len(alt_changes), _pre_filter_count,
                            len(changes), _pre_filter_count)
                        entry = cand
                        plaintext = alt_plain
                        vanilla_ref = bytes(plaintext)
                        changes = alt_changes
                        _tmp_skipped = alt_skipped
                        if len(changes) == _pre_filter_count:
                            break
                if len(changes) == _pre_filter_count:
                    break
        # Commit whichever skipped_out entries belong to the winning
        # candidate (empty list when a twin matched cleanly).
        if _tmp_skipped and skipped_out is not None:
            skipped_out.extend(_tmp_skipped)
        if not changes:
            # Every contributing mod was tainted , nothing left to
            # apply for this target. The synthetic skip entries are
            # already in skipped_out.
            #
            # Hint added for jikulopo / IliyaBrook (GitHub #167 / #182):
            # this message used to be the only signal users had that
            # their mod was being rejected, and it reads like a CDUMM
            # bug. The most common real cause is that the mod's
            # ``original`` bytes do not match the current vanilla
            # bytes, usually because either another mod has already
            # rewritten those offsets, the game patched the file in a
            # version bump, or a previous half-finished apply left a
            # different state behind. The actionable hint lets users
            # try Steam Verify Integrity before opening an issue.
            logger.info(
                "mount-time: %r had all %d change(s) filtered out by "
                "tainted-mod guard, skipping (no overlay entry emitted). "
                "Hint: the mod's expected vanilla bytes do not match "
                "this install. Most often that means either another "
                "enabled mod is also touching this file, the game "
                "patched it in a version update, or a previous apply "
                "left the file in a non-vanilla state. Try Steam "
                "Verify Integrity on this game file, then reapply.",
                game_file, len(all_changes))
            continue

        # Apply byte patches with pattern scan against vanilla. Also capture
        # inserts so we can shift a companion .pabgh (JMM parity).
        # #105 pitonpp macOS diagnostic: log the shape of the first
        # few changes so future bundles surface whether the changes
        # carry entry-anchored or absolute-offset fields, and whether
        # `original` / `patched` hex strings are present and non-empty.
        # This is the input contract for _apply_byte_patches; if it
        # gets unexpected shapes, applied=0 silently.
        try:
            _shape_sample = [
                {k: (v[:24] + "..." if isinstance(v, str) and len(v) > 24 else v)
                 for k, v in c.items()
                 if k in ("entry", "rel_offset", "offset", "original",
                          "patched", "_target_file")}
                for c in changes[:3]
            ]
            logger.info(
                "mount-time: _apply_byte_patches input for %r: %d "
                "change(s), entry-anchored=%s, name_offsets=%s, "
                "first 3 shapes=%s",
                game_file, len(changes), any_entry_anchored,
                "ready" if name_offsets is not None else "None",
                _shape_sample)
        except Exception as _e_diag:
            logger.debug("change-shape diagnostic failed: %s", _e_diag)
        modified = bytearray(plaintext)
        inserts_out: list[tuple[int, int]] = []
        pieces: list[Piece] = []
        # Each mod's changes are made on the game's file, and a better mod's
        # go over a worse one's. Made one after the other, the later place
        # would win, not the better mod.
        layers = None if is_table_path(game_file) or signature \
            else _each_mods(bytes(plaintext), changes)
        if layers:
            from cdumm.engine.runtime_apply import is_text_path
            modified = bytearray(laid_over(
                bytes(plaintext), layers.values(), is_text_path(game_file)))
            pieces = [p for _, its in layers.values() for p in its]
            applied, mismatched, relocated = len(pieces), 0, 0
        else:
            applied, mismatched, relocated = _apply_byte_patches(
                modified, changes, signature=signature,
                vanilla_data=vanilla_ref, name_offsets=name_offsets,
                inserts_out=inserts_out, skipped_out=skipped_out,
                pieces_out=pieces)

        # #167 (AeGhBrA / jikulopo): when every patch missed against
        # the first PAMT pick AND the resolver wasn't doing the
        # selection itself, try the basename twins before giving up.
        # 0014 holds two entries with the same stored "sequencer/foo.paseq"
        # path but different blobs; without retry the apply path picks
        # whichever copy parse_pamt walked last and silently skips
        # every change.
        if (applied == 0 and mismatched > 0
                and vanilla_source_resolver is None):
            tried_keys = {(entry.paz_file, entry.offset)}
            for src_dir in (vanilla_dir, game_dir):
                for cand in _find_pamt_entries(game_file, src_dir):
                    key = (cand.paz_file, cand.offset)
                    if key in tried_keys:
                        continue
                    tried_keys.add(key)
                    if not os.path.exists(cand.paz_file):
                        continue
                    try:
                        alt_plain = _extract_from_paz(cand)
                    except Exception as e_alt:
                        logger.debug(
                            "#167 mount-time retry: skip %s: %s",
                            cand.paz_file, e_alt)
                        continue
                    alt_modified = bytearray(alt_plain)
                    alt_inserts: list[tuple[int, int]] = []
                    alt_pieces: list[Piece] = []
                    alt_applied, alt_mis, alt_reloc = _apply_byte_patches(
                        alt_modified, changes, signature=signature,
                        vanilla_data=bytes(alt_plain),
                        name_offsets=name_offsets,
                        inserts_out=alt_inserts,
                        skipped_out=skipped_out, pieces_out=alt_pieces)
                    if alt_applied > applied:
                        logger.info(
                            "#167 mount-time twin-retry: %s now resolves "
                            "to %s (applied %d->%d, mismatched %d->%d)",
                            game_file,
                            os.path.basename(cand.paz_file),
                            applied, alt_applied, mismatched, alt_mis)
                        entry = cand
                        plaintext = alt_plain
                        modified = alt_modified
                        applied = alt_applied
                        mismatched = alt_mis
                        relocated = alt_reloc
                        inserts_out = alt_inserts
                        pieces = alt_pieces
                        if mismatched == 0:
                            break
                if mismatched == 0 and applied > 0:
                    break

        if applied == 0 and mismatched > 0:
            logger.warning("mount-time: all patches mismatched for '%s' (game update?)",
                          game_file)
            if errors_out is not None:
                errors_out.append(
                    f"{Path(json_source).stem}: all {mismatched} patches "
                    f"mismatched against vanilla {game_file}. The mod "
                    f"was built for a different game version.")
            continue

        # Strict-abort for data-table files (.pabgb / .pabgh / .pamt):
        # these formats mix inserts with cumulative-offset tracking and
        # replaces that encode counts/sizes elsewhere. Shipping a
        # partially-applied data table is how Kliff Wears Damiane style
        # mods crash the game before the main menu. Better to refuse
        # the apply and tell the user the mod is incompatible than to
        # ship a half-patched iteminfo.pabgb.
        # Mod authors who know their patch set is independent of paired
        # count fields can opt-in via `allow_partial_apply: true`. The
        # decision lives in `_should_reject_partial_pabgb` so all three
        # rejection sites (import-time strict check, ENTR import,
        # mount-time apply) share the same opt-in semantics. Bug from
        # Faisal 2026-04-29: the apply-time guard was hardcoded to
        # always reject, so the import-time opt-in didn't help in
        # practice.
        if mismatched > 0 and _should_reject_partial_pabgb(
                game_file, applied, mismatched, patch_data):
            logger.error(
                "mount-time: aborting overlay for '%s', %d of %d patches "
                "mismatched against vanilla. Data tables cannot be partially "
                "applied (causes game crashes). Mod likely built for a "
                "different game version.",
                game_file, mismatched, applied + mismatched)
            if errors_out is not None:
                mod_name = Path(json_source).stem
                errors_out.append(
                    f"{mod_name} skipped: {mismatched} of "
                    f"{applied + mismatched} patches don't match vanilla "
                    f"{game_file}. Shipping a partial data table would "
                    f"crash the game. This mod was likely built for a "
                    f"different game version, check the mod page for an "
                    f"updated release.")
            continue

        # Loud-error fallback (see review Option C): even for non-data-
        # table files, any patch that mismatched vanilla means the mod
        # is shipping a half-patched file. The game may still crash
        # (LeoBodnar's prefab case). Surface it to the user via
        # errors_out so a post-apply InfoBar names the mod + file.
        # Unlike the data-table case above, we don't abort, partial
        # patches on prefabs etc. sometimes work, and refusing to ship
        # them would break mods that already work today. The user sees
        # the warning and can disable/reorder if the game crashes.
        if mismatched > 0 and errors_out is not None:
            mod_name = Path(json_source).stem
            errors_out.append(
                f"{mod_name}: {mismatched} of {applied + mismatched} "
                f"patches did not match vanilla {game_file}. Another "
                f"mod may have already modified this file. If the "
                f"game crashes or this mod has no effect, try "
                f"disabling it or changing load order.")

        if bytes(modified) == plaintext:
            # GitHub #105 pitonpp diagnostic: this branch fired silently
            # at DEBUG level before, masking macOS apply failures that
            # produced no byte diff. Promote to INFO with the change
            # count so a bundle named this branch can be distinguished
            # from "all patches mismatched" (which is a different bug
            # signature).
            logger.info(
                "mount-time: %r produced no byte diff after applying "
                "%d change(s) (%d relocated, %d inserts). No overlay "
                "entry emitted.",
                game_file, applied, relocated, len(inserts_out))
            continue

        pamt_dir = _derive_pamt_dir(entry.paz_file)
        metadata = {
            "entry_path": entry.path,
            "full_path": entry.full_path,
            "pamt_dir": pamt_dir,
            "compression_type": entry.compression_type,
            "_patch_of": game_file,
            "_places": places_of(pieces),
            "_layers": layers,
        }
        # JMM parity: preserve the vanilla's encryption state on the overlay
        # so the game's VFS decoder treats the bytes the same way it would
        # have treated the original PAZ entry. Pass the vanilla flags ushort
        # verbatim, JMM writes it into the overlay PAMT unchanged.
        if getattr(entry, "encrypted", False):
            metadata["encrypted"] = True
            metadata["crypto_filename"] = entry.path.rsplit("/", 1)[-1]
            metadata["vanilla_flags"] = entry.flags & 0xFFFF

        overlay_entries.append((bytes(modified), metadata))
        logger.info("mount-time: patched '%s' (%d applied, %d relocated, %d inserts)",
                    game_file, applied, relocated, len(inserts_out))

        # JMM FixupPabghAfterInserts: if we inserted bytes into a .pabgb,
        # the companion .pabgh must have its entry pointers shifted so the
        # game can still find each blob. Emit the fixed .pabgh as an extra
        # overlay entry so it overrides vanilla at load time.
        if inserts_out and is_body_path(game_file):
            pabgh_file = header_path_for(game_file)
            pabgh_entry_for_fixup = None
            if vanilla_source_resolver is not None:
                try:
                    pabgh_entry_for_fixup = vanilla_source_resolver(pabgh_file)
                except VanillaSourceUnavailable:
                    pabgh_entry_for_fixup = None
            else:
                pabgh_entry_for_fixup = first_whole_entry(
                    pabgh_file, vanilla_dir, game_dir)
            if pabgh_entry_for_fixup is None:
                logger.warning(
                    "mount-time: inserts into %s but no companion .pabgh found, "
                    "overlay will ship vanilla .pabgh, game may read stale offsets",
                    game_file,
                )
            else:
                try:
                    pabgh_plain = _extract_from_paz(pabgh_entry_for_fixup)
                    fixed_pabgh = fixup_pabgh_after_inserts(
                        bytes(pabgh_plain), inserts_out)
                    pabgh_pamt_dir = _derive_pamt_dir(
                        pabgh_entry_for_fixup.paz_file)
                    overlay_entries.append((fixed_pabgh, {
                        "entry_path": pabgh_entry_for_fixup.path,
                        "pamt_dir": pabgh_pamt_dir,
                        "compression_type": pabgh_entry_for_fixup.compression_type,
                    }))
                    logger.info(
                        "mount-time: emitted fixed .pabgh companion for %s (%d inserts)",
                        pabgh_file, len(inserts_out),
                    )
                except Exception as e_fix:
                    logger.error(
                        "mount-time: PABGH fixup failed for %s: %s",
                        pabgh_file, e_fix, exc_info=True,
                    )

    # GitHub #105 pitonpp instrumentation: final tally so a bundle that
    # produces APPLY_SILENT_FAILURE can pin whether this function
    # silently returned no entries (and which branch ate them) vs the
    # caller dropping them after they were emitted.
    logger.info(
        "mount-time: process_json_patches_for_overlay returning %d "
        "overlay entr%s for synth %s",
        len(overlay_entries),
        "y" if len(overlay_entries) == 1 else "ies",
        Path(json_source).name)
    return overlay_entries
