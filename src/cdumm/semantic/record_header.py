"""The two fields every .pabgb record opens with: its key and its name.

Up to game 2.03 a record starts key first::

    [key : key_size bytes][u32 name_len][name : name_len bytes] ...

Game 2.04 writes the same two fields name first::

    [u32 name_len][name : name_len bytes][key : key_size bytes] ...

Nothing after them moved, and no record changed size. The byte that
followed the name before (skipped as a NUL by some readers, read as
``_isBlocked`` by the tables that model it) now follows the key.

Measured on Steam build 26448710 (game 2.04): all 137 game-data tables,
313,496 of 313,496 records, are name first, and all 139,325 records of
the 29 committed pre-2.04 fixture tables are key first. The oracle is
each table's own .pabgh index: the key read out of the body must equal
the index's key for that record's offset. Swapping the two fields back,
and changing nothing else, makes storeinfo (440 of 440 stores, 0 stock
lists mis-round-tripped) and statusgroupinfo (9 of 9 records) read again.

The order is decided once per table, never per record. A record can fit
both readings: formationinfo's record 1 on that build is named ``1``
and has key 1, so read key first it is a key of 1 followed by a
305-byte name. No table mixes the two orders, so the order that fits
every record is the table's order, and that settles such a record.

Game 2.06 (``KEY_ORDINAL``) moves the name out of the record and into
the .pabgh, and gives every record its size there::

    .pabgh  [count : u8, u16 or u32]
            count x [key : key_size][u32 name_len][name][u32 offset][u32 size]
    .pabgb  [key : key_size][u32 ordinal] ...

On base tables the u32 after the key is the record's position in offset
order. On DLC tables it isn't, on most records, and what it is there is
not established, so nothing here reads it. Measured on Steam build
26949954 (game 2.06, ``0.paver`` 2.6.0.1): on 135 of 135 base tables
exactly one count width and key width use up the whole header, the
records tile the body end to end, and the key read out of the body
equals the header's key, on 311,436 of 311,436 records. A 2.06 table is
read as one by exactly that rule (``parse_key_ordinal_index`` and
``table_header_order``), and no weaker one: the header has to parse
whole under one framing, and the body has to agree with it on every
record. Refusing is held to less: a writer refuses any table whose
header reads as a 2.06 one at all (``writer_refusal``).
"""
from __future__ import annotations

import struct
from dataclasses import dataclass

KEY_FIRST = "key_first"
NAME_FIRST = "name_first"
KEY_ORDINAL = "key_ordinal"

#: Same bound ``parser._parse_entry_header`` and
#: ``format3_apply._payload_offset`` put on a name.
MAX_NAME_LEN = 500

#: Bound on a name in a 2.06 header. ``MAX_NAME_LEN`` is too tight there:
#: conditioninfo's longest name on 2.06 is 1,031 bytes (every other
#: table's is at most 241). This only rules out nonsense; what decides
#: a 2.06 header is the whole header parsing and the records tiling.
MAX_HEADER_NAME_LEN = 0x10000

#: Count widths a 2.06 header opens with. All three are in use on 2.06:
#: u16 on 112 base tables, u32 on 22, u8 on 1 (gamestartinfo).
_COUNT_WIDTHS = (1, 2, 4)

#: Largest key width tried on a 2.06 header, the bound
#: ``parser._PABGH_MAX_KEY`` puts on a pre-2.06 one.
_MAX_KEY = 32

#: The u32 after the key in a 2.06 record.
_ORDINAL_SIZE = 4


def _key_width(key_size: int) -> int:
    return key_size if key_size > 0 else 4


def header_end(data: bytes, offset: int, key_size: int,
               order: str) -> int | None:
    """Offset of the first byte after the key and name, or None.

    None when the two fields don't fit inside ``data`` under ``order``,
    or the name is longer than ``MAX_NAME_LEN``. Under ``KEY_ORDINAL``
    the record holds no name, and this is the first byte after the key
    and the u32 that follows it.
    """
    ks = _key_width(key_size)
    if offset < 0:
        return None
    if order == KEY_ORDINAL:
        end = offset + ks + _ORDINAL_SIZE
        return end if end <= len(data) else None
    if order == NAME_FIRST:
        if offset + 4 > len(data):
            return None
        nlen = struct.unpack_from("<I", data, offset)[0]
    else:
        if offset + ks + 4 > len(data):
            return None
        nlen = struct.unpack_from("<I", data, offset + ks)[0]
    end = offset + 4 + nlen + ks
    if nlen > MAX_NAME_LEN or end > len(data):
        return None
    return end


def read_header(data: bytes, offset: int, key_size: int,
                order: str) -> tuple[int, bytes, int] | None:
    """``(key, name_bytes, end)`` of the record at ``offset``, or None.

    Under ``KEY_ORDINAL`` the name is ``b""``: it isn't in the record.
    ``KeyOrdinalIndex.names`` has it.
    """
    end = header_end(data, offset, key_size, order)
    if end is None:
        return None
    ks = _key_width(key_size)
    if order == KEY_ORDINAL:
        return int.from_bytes(data[offset:offset + ks], "little"), b"", end
    if order == NAME_FIRST:
        nlen = struct.unpack_from("<I", data, offset)[0]
        return (int.from_bytes(data[end - ks:end], "little"),
                bytes(data[offset + 4:offset + 4 + nlen]), end)
    return (int.from_bytes(data[offset:offset + ks], "little"),
            bytes(data[offset + ks + 4:end]), end)


# ── game 2.06's header ──────────────────────────────────────────────────

@dataclass(frozen=True)
class IndexEntry:
    """One record as a 2.06 .pabgh lists it."""

    key: int
    name: bytes
    offset: int
    size: int


class KeyOrdinalIndex(dict):
    """A 2.06 .pabgh: ``{key: offset}``, like every index, plus the rest.

    It is the dict ``parse_pabgh_index`` returns for a 2.06 header, so
    every caller that only wants offsets keeps working. ``entries`` holds
    the records in offset order, with the names and sizes the header
    gives them. ``table_header_order`` reads ``KEY_ORDINAL`` off this
    type, after checking the body against it.
    """

    def __init__(self, count_width: int, key_size: int,
                 entries: tuple[IndexEntry, ...]):
        super().__init__((e.key, e.offset) for e in entries)
        self.count_width = count_width
        self.key_size = key_size
        self.entries = entries

    def names(self) -> dict[int, str]:
        """``{key: name}`` as the header gives them. A name that isn't
        UTF-8 is ``""``, as the record-header readers have it."""
        out: dict[int, str] = {}
        for e in self.entries:
            try:
                out[e.key] = e.name.decode("utf-8")
            except UnicodeDecodeError:
                out[e.key] = ""
        return out


def _read_206(header: bytes, count_width: int,
              key_size: int) -> tuple[IndexEntry, ...] | None:
    """The entries of ``header`` read as a 2.06 header, or None.

    None unless the count and its entries use up the header exactly,
    every name is at most ``MAX_HEADER_NAME_LEN`` bytes, no key repeats,
    and the records tile from offset 0 with no gap or overlap, each big
    enough to hold its key and the u32 after it. Returned in offset order.
    """
    if len(header) < count_width:
        return None
    count = int.from_bytes(header[:count_width], "little")
    if count == 0:
        return None
    p = count_width
    out: list[IndexEntry] = []
    for _ in range(count):
        if p + key_size + 4 > len(header):
            return None
        nlen = struct.unpack_from("<I", header, p + key_size)[0]
        q = p + key_size + 4 + nlen
        if nlen > MAX_HEADER_NAME_LEN or q + 8 > len(header):
            return None
        off, size = struct.unpack_from("<II", header, q)
        out.append(IndexEntry(
            int.from_bytes(header[p:p + key_size], "little"),
            bytes(header[p + key_size + 4:q]), off, size))
        p = q + 8
    if p != len(header) or len({e.key for e in out}) != count:
        return None
    out.sort(key=lambda e: e.offset)
    pos = 0
    for e in out:
        if e.offset != pos or e.size < key_size + _ORDINAL_SIZE:
            return None
        pos += e.size
    return tuple(out)


def _body_fits(body: bytes, key_size: int,
               entries: tuple[IndexEntry, ...]) -> bool:
    """The body is what the 2.06 header says: the last record ends where
    the body does, and every record opens with its header's key."""
    if not entries:
        return False
    last = entries[-1]
    if last.offset + last.size != len(body):
        return False
    return all(body[e.offset:e.offset + key_size]
               == e.key.to_bytes(key_size, "little") for e in entries)


def _key_ordinal_candidates(header: bytes
                            ) -> list[tuple[int, int, tuple[IndexEntry, ...]]]:
    """Every ``(count_width, key_size, entries)`` that reads ``header``
    whole as a 2.06 header."""
    out = []
    for cw in _COUNT_WIDTHS:
        for ks in range(1, _MAX_KEY + 1):
            got = _read_206(header, cw, ks)
            if got is not None:
                out.append((cw, ks, got))
    return out


def looks_key_ordinal(header: bytes) -> bool:
    """True when some framing reads ``header`` whole as a 2.06 header.

    Header only, so weaker than ``parse_key_ordinal_index``; it is what
    the writers' refusal goes on, so that a 2.06 table whose body doesn't
    agree with its header is refused too. 0 of the 50 committed fixture
    headers (pre-2.04 and 2.04.08) read as one.
    """
    return bool(_key_ordinal_candidates(header))


def parse_key_ordinal_index(header: bytes, body: bytes | None = None
                            ) -> KeyOrdinalIndex | None:
    """``header`` as a 2.06 index, when exactly one framing reads it.

    Without ``body`` the header alone has to settle the count width and
    key width; on 132 of the 135 2.06 base tables it does. On the other
    three (autospawnfilterinfo, keymap, statchangeinfo, one record each)
    a second framing reads the header whole too, and only the body tells
    them apart, so pass it whenever it's to hand. Ambiguous is None: an
    index nobody can pin down isn't guessed at.

    With ``body``, a framing counts only if the body agrees with it
    (``_body_fits``). ``table_header_order`` checks that again whichever
    way the index was made.
    """
    cands = _key_ordinal_candidates(header)
    if body is not None:
        cands = [c for c in cands if _body_fits(body, c[1], c[2])]
    if len(cands) != 1:
        return None
    return KeyOrdinalIndex(*cands[0])


# ── deciding a table's order ────────────────────────────────────────────

def _fits(data: bytes, offset: int, key_size: int, order: str,
          index_key: int) -> bool:
    got = read_header(data, offset, key_size, order)
    return got is not None and got[0] == index_key


def table_header_order(body: bytes, offsets: dict[int, int],
                       key_size: int) -> str | None:
    """The order every record of a table fits, checked against its index.

    ``offsets`` is ``parse_pabgh_index``'s ``{key: offset}``. A 2.06
    index (``KeyOrdinalIndex``) is ``KEY_ORDINAL`` when the body agrees
    with it on every record and None otherwise: its offsets come from a
    header no older order has, so neither older order is tried on it.

    For any other index, key first wins when both fit every record, since
    that is how every pre-2.04 table reads and an empty table has nothing
    to decide on. Returns None when neither order fits every record;
    callers then keep the key-first reading they always had.
    """
    if isinstance(offsets, KeyOrdinalIndex):
        if (offsets.key_size == key_size
                and _body_fits(body, key_size, offsets.entries)):
            return KEY_ORDINAL
        return None
    if all(_fits(body, off, key_size, KEY_FIRST, key)
           for key, off in offsets.items()):
        return KEY_FIRST
    if all(_fits(body, off, key_size, NAME_FIRST, key)
           for key, off in offsets.items()):
        return NAME_FIRST
    return None


def _order(body: bytes, header: bytes, table: str) -> str | None:
    # parser imports this module, so it can't be imported at the top.
    from cdumm.semantic.parser import parse_pabgh_index
    try:
        key_size, offsets = parse_pabgh_index(header, table, body=body)
    except Exception:  # noqa: BLE001 -- the writer's own index read reports it
        return None
    return table_header_order(body, offsets, key_size)


def is_name_first(body: bytes, header: bytes, table: str) -> bool:
    """True when ``table_header_order`` reads ``body`` as name first.

    ``header`` is the table's own .pabgh and ``table`` its name, which the
    index parse uses as a tiebreak.

    The table writers only know the key-first layout, so each one asks
    ``writer_refusal`` before it places a byte, and refuses a name-first
    table outright (#493). Without it they refused game 2.04 only where a
    key-first read happened to fail on its bytes: on 2.04.08 that is 13
    of the 15, and two (stringinfo, storeinfo) wrote.

    False when the index doesn't parse, or when neither order fits every
    record. The writer then does whatever it did before.
    """
    return _order(body, header, table) == NAME_FIRST


def name_first_refusal(table: str) -> str:
    """What a writer says when it refuses a name-first ``table``."""
    return (f"{table}: game 2.04 isn't supported for this table yet (its "
            f"records open name first), so nothing was written")


def key_ordinal_refusal(table: str) -> str:
    """What a writer says when it refuses a 2.06-framed ``table``."""
    return (f"{table}: this game version isn't supported for this table yet "
            f"(its .pabgh now holds the record names and sizes, and each "
            f"record opens with its key and a u32), so nothing was written")


def writer_refusal(body: bytes, header: bytes, table: str) -> str | None:
    """Why a key-first writer must not write ``table``, or None.

    ``table`` is the table's name, as ``is_name_first`` takes it. A table
    whose .pabgh reads as a 2.06 header (``looks_key_ordinal``) is refused
    whether or not its body agrees with that header: no writer knows the
    2.06 framing, and a header that is 2.06 but a body that isn't is not
    something to write into either. A name-first table is refused as
    ``is_name_first`` decides it. None otherwise, and the writer does
    what it did before.
    """
    if looks_key_ordinal(header):
        return key_ordinal_refusal(f"{table}.pabgb")
    if is_name_first(body, header, table):
        return name_first_refusal(f"{table}.pabgb")
    return None
