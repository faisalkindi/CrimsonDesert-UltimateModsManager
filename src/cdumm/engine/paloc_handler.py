"""`.paloc` localization string tables (GitHub #290).

CDUMM previously treated `.paloc` as an opaque blob -- the only awareness
anywhere was `paz_parse.rewrite_pamt_localization_filename`, which renames
the file inside a PAMT node for language redirects. The contents were never
parsed, so `.cdmod` `localization-patch` components (which append to
individual strings instead of replacing the whole table) could not be
applied.

WIRE FORMAT
-----------

    file   := record*  u32 record_count     <- TRAILER, not a header

    record := u32   tag         # category enum; see below
              u32   reserved    # 0 on every record observed
              u32   key_len
              bytes key         # ASCII DECIMAL STRING, e.g. "42597485641824"
              u32   value_len   # BYTES, not characters
              bytes value       # UTF-8

The keys being decimal *strings* is why a localization-patch ships
``"key": "42597485641824"`` as a string rather than an int.

THE FILE SELF-VERIFIES
----------------------
The 4-byte trailer is the record count. Parse and compare: if they disagree,
the framing is wrong. That check is free, and it is the thing that stops this
decoder from lying the way the iteminfo one did -- a byte-exact round-trip
proves the bytes are PRESERVED, not that they are UNDERSTOOD (#285). Here we
get an independent witness, so we use it.

DO NOT RECOMPUTE `tag`
----------------------
It looks like it could be a length or a checksum. It is not -- measured over
the 187,526 records of the live Ukrainian table:

    tag == value byte length ...  1,049 / 187,526
    tag == value char length ...  2,721 / 187,526
    tag == key length ........      370 / 187,526

38 distinct values, max 52: a category enum. Preserve it verbatim. Had it
been value-derived, carrying it through blindly would have corrupted every
string touched -- and the file would still have parsed clean.

GAME 2.06+: ONE CONTAINER PER STRING TABLE
------------------------------------------
The current game no longer ships one ``localizationstring_<lang>.paloc``
(the 2.06, 2.06.1 and every 2.07 PAMT list the per-language paths below;
the container itself was measured on 2.07.03 only). Each language group
(``0019``-``0033``; ``0033`` is Arabic) holds 45 tables at
``gamedata/stringtable/binary__/<lang>/<name>.paloc`` (``item``, ``quest``,
``ui`` ...), and ``dlc/dlc_01/<group>`` holds one more,
``sequencer.dlc_01.paloc``. Each is ChaCha20-encrypted in its PAZ (key from
the file name, like every other encrypted entry) and, once decrypted, is a
container around the record stream above:

    container := bytes[5]  "paloc"
                 u32       0              # measured 0 on all 690 files
                 u32       body_size      # == len(file) - 512
                 u32       payload_size   # the record stream's length
                 bytes     0 * 495        # header is 512 bytes in all
                 bytes     body           # LZ4 block of the record stream

Measured on every ``.paloc`` in game 2.07.03 (all 15 languages plus the DLC
copies, 690 files): the header layout holds, the LZ4 body decodes to exactly
``payload_size`` bytes, and the record stream parses with its trailer count
and re-serializes byte-identically. Re-compressing the payload does NOT
reproduce the game's LZ4 bytes for 49 of the 91 English/Arabic tables (no
lz4 mode or level does), so :func:`serialize_paloc_file` returns the
original container bytes untouched when no string changed and only
re-compresses when one did. Any valid LZ4 block decodes to the same payload,
but that the game accepts our compressor's output has not been seen in a
game run.
"""
from __future__ import annotations

import logging
import struct
from dataclasses import dataclass

logger = logging.getLogger(__name__)

_HDR = struct.Struct("<III")     # tag, reserved, key_len
_U32 = struct.Struct("<I")

#: Sanity bound. Real keys are short decimal strings; a wild length means the
#: framing has desynced and we must fail loudly rather than allocate.
_MAX_KEY = 128


class PalocError(Exception):
    """The table doesn't parse. Never fall back to 'best effort' -- a
    mis-framed write corrupts every string in the game."""


@dataclass
class PalocEntry:
    tag: int
    reserved: int
    key: str          # decimal string, as stored
    value: str        # UTF-8

    def encode(self) -> bytes:
        k = self.key.encode("utf-8")
        v = self.value.encode("utf-8")
        return (_HDR.pack(self.tag, self.reserved, len(k)) + k
                + _U32.pack(len(v)) + v)


def parse_paloc(data: bytes) -> list[PalocEntry]:
    """Parse a .paloc. Raises PalocError if the framing doesn't hold."""
    if len(data) < 4:
        raise PalocError("too short to be a .paloc")

    out: list[PalocEntry] = []
    p = 0
    end = len(data) - 4          # the trailer is not a record
    while p < end:
        if p + _HDR.size > end:
            raise PalocError(f"truncated record header at {p}")
        tag, reserved, klen = _HDR.unpack_from(data, p)
        p += _HDR.size
        if klen > _MAX_KEY or p + klen + 4 > end:
            raise PalocError(f"implausible key_len {klen} at {p}")
        key = data[p:p + klen]
        p += klen
        vlen = _U32.unpack_from(data, p)[0]
        p += 4
        if p + vlen > end:
            raise PalocError(f"value_len {vlen} overruns the table at {p}")
        value = data[p:p + vlen]
        p += vlen
        try:
            out.append(PalocEntry(tag, reserved, key.decode("utf-8"),
                                  value.decode("utf-8")))
        except UnicodeDecodeError as e:
            raise PalocError(f"record {len(out)} is not UTF-8: {e}")

    if p != end:
        raise PalocError(f"records end at {p}, expected {end}")

    declared = _U32.unpack_from(data, end)[0]
    if declared != len(out):
        # The format hands us a witness. Use it.
        raise PalocError(
            f"record count mismatch: the table's trailer says {declared} "
            f"but {len(out)} parsed -- the framing is wrong, refusing")

    logger.debug("paloc: parsed %d records", len(out))
    return out


def serialize_paloc(entries: list[PalocEntry]) -> bytes:
    out = bytearray()
    for e in entries:
        out += e.encode()
    out += _U32.pack(len(entries))       # trailer = record count
    return bytes(out)


# ── game 2.07 container ─────────────────────────────────────────────────

PALOC_MAGIC = b"paloc"
CONTAINER_HEADER_SIZE = 512
_CONTAINER_SIZES = struct.Struct("<III")     # zero, body_size, payload_size
_SIZES_AT = len(PALOC_MAGIC)
_PAD_AT = _SIZES_AT + _CONTAINER_SIZES.size  # 17

#: The ops a ``localization-patch`` may carry. Anything else is refused.
KNOWN_OPS = frozenset({"append", "prefix", "set"})


def is_paloc_container(data: bytes) -> bool:
    """True for a decrypted game-2.07 ``.paloc`` (``paloc`` magic)."""
    return data[:len(PALOC_MAGIC)] == PALOC_MAGIC


@dataclass
class PalocFile:
    """A decoded 2.07 container: its records plus the exact bytes it came
    from, so an unchanged table is written back byte-identically."""

    entries: list[PalocEntry]
    original: bytes
    original_payload: bytes


def _lz4_decompress(body: bytes, size: int) -> bytes:
    from cdumm.archive.paz_crypto import lz4_decompress
    return lz4_decompress(body, size)


def _lz4_compress(payload: bytes) -> bytes:
    from cdumm.archive.paz_crypto import lz4_compress
    return lz4_compress(payload)


def parse_paloc_file(data: bytes) -> PalocFile:
    """Parse a decrypted game-2.07 ``.paloc`` container.

    Every header byte is checked, not carried: a header we don't fully
    understand would be written back verbatim around a re-compressed body,
    which is the "preserved, not understood" trap of #285.
    """
    if len(data) < CONTAINER_HEADER_SIZE:
        raise PalocError(
            f"{len(data)} bytes is shorter than the {CONTAINER_HEADER_SIZE}"
            f"-byte .paloc header")
    if not is_paloc_container(data):
        raise PalocError(
            "no 'paloc' magic -- still encrypted, or not a game-2.07 table "
            "(see decode_paloc_entry)")
    zero, body_size, payload_size = _CONTAINER_SIZES.unpack_from(
        data, _SIZES_AT)
    if zero != 0:
        raise PalocError(
            f"header field at offset {_SIZES_AT} is {zero}, not 0 -- this "
            f"container isn't the layout CDUMM knows")
    if any(data[_PAD_AT:CONTAINER_HEADER_SIZE]):
        raise PalocError(
            "header padding is not all zero -- this container isn't the "
            "layout CDUMM knows")
    body = data[CONTAINER_HEADER_SIZE:]
    if len(body) != body_size:
        raise PalocError(
            f"header says the body is {body_size} bytes but {len(body)} "
            f"follow it")
    try:
        payload = _lz4_decompress(body, payload_size)
    except Exception as e:  # any decode failure is fatal
        raise PalocError(f"LZ4 body doesn't decode: {e}") from e
    if len(payload) != payload_size:
        raise PalocError(
            f"LZ4 body decoded to {len(payload)} bytes, header says "
            f"{payload_size}")
    entries = parse_paloc(payload)
    if serialize_paloc(entries) != payload:
        raise PalocError("record stream doesn't re-serialize byte-identically")
    return PalocFile(entries, bytes(data), payload)


def serialize_paloc_file(pf: PalocFile) -> bytes:
    """Write a container back. Unchanged records give the original bytes
    exactly; changed records give a freshly compressed body."""
    payload = serialize_paloc(pf.entries)
    if payload == pf.original_payload:
        return pf.original
    body = _lz4_compress(payload)
    header = bytearray(CONTAINER_HEADER_SIZE)
    header[:len(PALOC_MAGIC)] = PALOC_MAGIC
    _CONTAINER_SIZES.pack_into(header, _SIZES_AT, 0, len(body), len(payload))
    return bytes(header) + body


def decode_paloc_entry(raw: bytes, file_name: str) -> tuple[bytes, bool]:
    """Turn a ``.paloc`` entry as stored in its PAZ into the decrypted
    container. Returns ``(plaintext, was_encrypted)``.

    Decides by the magic, not by guessing from entropy: the generic
    ``_looks_encrypted`` probe misses some of these (measured: it returned
    ciphertext for 159 of the 690 tables in game 2.07.03).
    """
    if is_paloc_container(raw):
        return raw, False
    from cdumm.archive.paz_crypto import decrypt
    opened = decrypt(raw, file_name.replace("\\", "/").rsplit("/", 1)[-1])
    if is_paloc_container(opened):
        return opened, True
    raise PalocError(
        f"{file_name}: neither the stored bytes nor their decryption start "
        f"with the 'paloc' magic")


def _apply_to_entries(entries: list[PalocEntry], changes: list[dict]
                      ) -> tuple[int, list[str]]:
    by_key: dict[str, list[PalocEntry]] = {}
    for e in entries:
        by_key.setdefault(e.key, []).append(e)

    applied = 0
    missing: list[str] = []
    for ch in changes:
        key = str(ch.get("key", ""))
        op = ch.get("op", "append")
        if op not in KNOWN_OPS:
            raise PalocError(
                f"unknown localization op {op!r} on key {key} -- refusing "
                f"rather than guessing what it means")
        hits = by_key.get(key)
        if not hits:
            missing.append(key)
            continue
        for e in hits:
            if op == "append":
                e.value = e.value + str(ch.get("suffix", ""))
            elif op == "set":
                e.value = str(ch.get("value", ""))
            else:
                e.value = str(ch.get("prefix", "")) + e.value
        applied += 1
    return applied, missing


def apply_changes(data: bytes, changes: list[dict]) -> tuple[bytes, int, list]:
    """Apply a localization-patch's ``changes[]`` to a .paloc.

    ``data`` is either a decrypted game-2.07 container (``paloc`` magic) or
    a bare record stream; the result has the same shape.

    Returns ``(new_bytes, n_applied, missing_keys)``.

    A key the table doesn't have is REPORTED, not silently ignored: a patch
    that matches nothing would otherwise install clean and change nothing --
    the failure shape of #259 / #275 / #278 / #285.
    """
    if is_paloc_container(data):
        pf = parse_paloc_file(data)
        applied, missing = _apply_to_entries(pf.entries, changes)
        out = serialize_paloc_file(pf)
    else:
        entries = parse_paloc(data)
        applied, missing = _apply_to_entries(entries, changes)
        out = serialize_paloc(entries)

    if missing:
        logger.warning(
            "paloc: %d of %d change(s) target keys this table doesn't have "
            "(e.g. %s)", len(missing), len(changes), missing[:3])

    return out, applied, missing
