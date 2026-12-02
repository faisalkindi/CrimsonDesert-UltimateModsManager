"""Game 2.06's table frame, for code that writes table bytes.

A 2.06 table (``record_header.KEY_ORDINAL``) is framed like this::

    .pabgh  [count : u8, u16 or u32]
            count x [key : key_size][u32 name_len][name][u32 offset][u32 size]
    .pabgb  [key : key_size][u32 ordinal][payload]

``record_header`` decides whether a table reads that way. This module is
the part a writer needs on top: the frame as one value (``Frame206``),
where each record's payload starts, and the header rebuilt or patched
from new record positions. It is pure: no I/O, and nothing here raises
on bad bytes; anything that doesn't frame exactly is None.

Measured on Steam build 26949954 (game 2.06, ``0.paver`` 2.6.0.1), on
the 135 base tables: the header rebuilt from ``(key, name, offset,
size)`` is byte-identical on 135 of 135, patching only the offset and
size of a copy of the header gives the same bytes as a rebuild on 135 of
135, and the u32 after the key is the record's position in offset order
on 311,436 of 311,436 records. On the DLC copies of those tables that
u32 is the position on only 914 of 238,965 records, and what it is there
is not established, so ``is_frame_206`` is False for them.
"""
from __future__ import annotations

import struct
from collections.abc import Mapping
from dataclasses import dataclass

from cdumm.semantic.record_header import (
    IndexEntry,
    _body_fits,
    _read_206,
    parse_key_ordinal_index,
)

#: The u32 after the key in a 2.06 record.
ORDINAL_SIZE = 4

_COUNT_WIDTHS = (1, 2, 4)


@dataclass(frozen=True)
class Frame206:
    """A 2.06 table's header, decoded.

    ``entries`` are in offset order, which is also header order on every
    2.06 table measured (135 of 135).
    """

    count_width: int
    key_size: int
    entries: tuple[IndexEntry, ...]

    def by_key(self) -> dict[int, IndexEntry]:
        return {e.key: e for e in self.entries}


def parse_header_206(header: bytes, body: bytes,
                     key_size: int | None = None) -> Frame206 | None:
    """``header`` and ``body`` as one 2.06 frame, or None.

    With ``key_size`` (a layout's), exactly one count width has to read
    the header whole with keys of that width, and the body has to agree:
    the records tile it from offset 0 to its end, and each opens with its
    header's key. Without it, ``record_header.parse_key_ordinal_index``
    decides, which also needs exactly one key width to fit. Anything
    else, including two widths that both fit, is None.
    """
    if key_size is None:
        idx = parse_key_ordinal_index(header, body)
        if idx is None:
            return None
        return Frame206(idx.count_width, idx.key_size, idx.entries)
    hits = []
    for cw in _COUNT_WIDTHS:
        got = _read_206(header, cw, key_size)
        if got is not None and _body_fits(body, key_size, got):
            hits.append((cw, got))
    if len(hits) != 1:
        return None
    return Frame206(hits[0][0], key_size, hits[0][1])


def payload_start(frame: Frame206, entry: IndexEntry) -> int:
    """Body offset of the record's first payload byte (``_isBlocked`` in
    every 2.04.08 layout): after the key and the u32."""
    return entry.offset + frame.key_size + ORDINAL_SIZE


def ordinal(body: bytes, frame: Frame206, entry: IndexEntry) -> int:
    """The u32 that follows the record's key."""
    return struct.unpack_from("<I", body, entry.offset + frame.key_size)[0]


def ordinals_are_positions(body: bytes, frame: Frame206) -> bool:
    """True when each record's u32 is its position in offset order."""
    return all(ordinal(body, frame, e) == i
               for i, e in enumerate(frame.entries))


def is_frame_206(body: bytes, header: bytes,
                 key_size: int | None = None) -> bool:
    """True when the pair frames as a 2.06 base table: one frame fits
    (``parse_header_206``) and every record's u32 is its position.

    That second rule holds on every base table measured and on almost no
    DLC record, so a writer that requires this never writes a DLC copy.
    """
    frame = parse_header_206(header, body, key_size)
    return frame is not None and ordinals_are_positions(body, frame)


def build_header_206(frame: Frame206, *, header_order: tuple[int, ...]
                     | None = None) -> bytes:
    """The .pabgh for ``frame``: the count, then per entry its key, name
    length, name, offset and size, with no padding.

    Entries go in ``header_order`` (keys) when given, else offset order;
    the two are the same on every 2.06 table measured.
    """
    by_key = frame.by_key()
    keys = header_order if header_order is not None else tuple(
        e.key for e in frame.entries)
    out = bytearray(len(keys).to_bytes(frame.count_width, "little"))
    for k in keys:
        e = by_key[k]
        out += e.key.to_bytes(frame.key_size, "little")
        out += struct.pack("<I", len(e.name)) + e.name
        out += struct.pack("<II", e.offset, e.size)
    return bytes(out)


def patch_header_206(header: bytes, frame: Frame206,
                     new_pos: Mapping[int, tuple[int, int]]) -> bytes | None:
    """A copy of ``header`` with each entry's offset and size replaced by
    ``new_pos[key] = (offset, size)``.

    The count, keys, names and their order stay byte for byte. None when
    the header doesn't walk as ``frame`` says, or when a key of the
    header is missing from ``new_pos``, so a header is never left half
    updated.
    """
    out = bytearray(header)
    ks = frame.key_size
    if len(header) < frame.count_width:
        return None
    count = int.from_bytes(header[:frame.count_width], "little")
    if count != len(frame.entries):
        return None
    p = frame.count_width
    for _ in range(count):
        if p + ks + 4 > len(header):
            return None
        key = int.from_bytes(header[p:p + ks], "little")
        nlen = struct.unpack_from("<I", header, p + ks)[0]
        q = p + ks + 4 + nlen
        if q + 8 > len(header) or key not in new_pos:
            return None
        off, size = new_pos[key]
        struct.pack_into("<II", out, q, off, size)
        p = q + 8
    if p != len(header):
        return None
    return bytes(out)
