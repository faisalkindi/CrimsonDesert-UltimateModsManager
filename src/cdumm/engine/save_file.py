"""Crimson Desert's save files (``save.save`` and ``lobby.save``): reading
them, writing them, and telling two of them apart field by field.

Qt-free, and knows nothing about money or items (``save_editor`` does).
The layout of the body was learned from the notes and tests of
https://github.com/geonuz/crimson-desert-save-editor (MIT, by geonuz), and
the container from the game's own program; the code here is CDUMM's own.

The file, version 2 (the only one read; no version 1 file has been seen)::

    0x00  4   "SAVE"
    0x04  u16 version
    0x06  u16 header size, 0x80
    0x08  4   leftovers, like those at 0x4A: 0 in every save of 2.07 seen,
              other values in some of an older game
    0x0C  u32 flags: 2 = the body is an LZ4 block
    0x10  u16 0
    0x12  u32 size of the unpacked body
    0x16  u32 size of the packed body, never more than the unpacked one
    0x1A  16  ChaCha20 counter and nonce, new on every save
    0x2A  32  HMAC-SHA256 of the packed body before it is encrypted
    0x4A  54  leftovers the game neither sets nor reads
    0x80      the packed body, encrypted

The body describes itself. :func:`parse` accounts for every byte of it or
raises, and :meth:`Body.to_bytes` works out every count, address and size
again, so a body that comes back byte for byte is one this code
understands::

    prologue   u16 FFFF, u32 4, 8 zero bytes, u16 format number, u16 0
    types      u16 count; each: text name, u16 field count, then per field:
               text name, text type, u16 kind, u16 size, u32 flags
               (text = u32 length + ASCII)
    blocks     u32 0, u32 count, u32 size of the whole body, prologue
               and types included; each 20 bytes:
               u32 type, 8 x FF, u32 address, u32 size
    block      u16 mask size, mask, u32 0, fields
    object     u16 mask size, mask, u16 type, u8 0, 8-byte id, u32 address
               of the next byte, u32 0, fields, u32 size (from there on)

    kind          absent    present
    0, 2 value    -         the bytes
    1 inline      -         u32 count, items
    3 array       01        00, u32 count, items
    4 object      -         object
    5 object      -         01, object
    6 list        01        00, u32 count, 13 zero bytes, objects
    7 keyed list  01        00, u32 count, 00, u32 next id, 8 zeros, objects
"""
from __future__ import annotations

import hashlib
import hmac
import os
import struct
from collections.abc import Collection, Iterator
from dataclasses import dataclass, field

import lz4.block
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms

#: That of the file. The game's own version numbers inside a save are not
#: compared: for another build the checks of the layout are the only gate.
VERSION = 2
#: the format number in the body's prologue
BODY_FORMAT = 0x0F
HEADER_SIZE = 0x80
FLAG_LZ4 = 2
#: CDUMM's own limit, checked before anything is unpacked (saves are ~3 MB)
MAX_BODY = 64 << 20


class SaveFileError(ValueError):
    """The file is damaged, or isn't a save."""


class UnknownSave(SaveFileError):
    """A whole save, but of a form this code doesn't know."""


# ── the container ──────────────────────────────────────────────────────


def _make_key() -> bytes:
    text = b"^Pearl--#Abyss__@!!PRIVATE_HMAC_SECRET_CHECK"[:32]
    mask = bytes.fromhex("c41b8e730df259a637cc04e9b12f9668"
                         "da107a853e61f9224db80ad75c13ef90")
    # the game clears the last byte
    return bytes(a ^ b for a, b in zip(text, mask))[:31] + b"\0"


_KEY = _make_key()


def _chacha(nonce: bytes, data: bytes) -> bytes:
    return Cipher(algorithms.ChaCha20(_KEY, nonce), None).encryptor(
        ).update(data)


def _tag(packed: bytes) -> bytes:
    return hmac.new(_KEY, packed, hashlib.sha256).digest()


def decode(raw: bytes) -> bytes:
    """The body of a whole save file."""
    if len(raw) < HEADER_SIZE or raw[:4] != b"SAVE":
        raise SaveFileError("not a save file")
    version, size, flags, zero, full, packed_size = \
        struct.unpack_from("<HH4xIHII", raw, 4)
    if version != VERSION:
        raise UnknownSave(f"save version {version}")
    if size != HEADER_SIZE or flags != FLAG_LZ4 or zero:
        raise UnknownSave("an unknown save header")
    if not 0 < packed_size <= full <= MAX_BODY:
        raise SaveFileError("bad sizes in the header")
    if len(raw) != HEADER_SIZE + packed_size:
        raise SaveFileError("the file's length doesn't match its header")
    packed = _chacha(raw[0x1A:0x2A], raw[HEADER_SIZE:])
    if not hmac.compare_digest(_tag(packed), raw[0x2A:0x4A]):
        raise SaveFileError("the checksum is wrong")
    try:
        body = lz4.block.decompress(packed, uncompressed_size=full)
    except lz4.block.LZ4BlockError as e:
        raise SaveFileError("the body doesn't unpack") from e
    if len(body) != full:
        raise SaveFileError("the body unpacks to the wrong size")
    return body


def encode(like: bytes, body: bytes) -> bytes:
    """A whole save file holding ``body``, with the header of the save file
    ``like`` (its leftover bytes too) and a new nonce."""
    if not 0 < len(body) <= MAX_BODY:
        raise SaveFileError("bad body size")
    packed = lz4.block.compress(body, store_size=False)
    head = bytearray(like[:HEADER_SIZE])
    struct.pack_into("<II", head, 0x12, len(body), len(packed))
    head[0x1A:0x2A] = nonce = os.urandom(16)
    head[0x2A:0x4A] = _tag(packed)
    return bytes(head) + _chacha(nonce, packed)


def same_header(a: bytes, b: bytes) -> bool:
    """Whether two save files' headers agree in everything but the sizes,
    the nonce and the checksum."""
    return a[:0x12] == b[:0x12] and a[0x4A:HEADER_SIZE] == b[0x4A:HEADER_SIZE]


# ── the body ───────────────────────────────────────────────────────────

_u16 = struct.Struct("<H")
_u32 = struct.Struct("<I")
NO_ID = b"\xff" * 8
MAX_DEPTH = 64


@dataclass(frozen=True)
class FieldDef:
    name: str
    type: str
    kind: int
    size: int
    flags: int


@dataclass(frozen=True)
class TypeDef:
    name: str
    fields: tuple[FieldDef, ...]
    index: dict[str, int] = field(compare=False, repr=False)

    @property
    def mask_size(self) -> int:
        return (len(self.fields) + 7) // 8


@dataclass
class ObjList:
    items: list[Obj]
    next_id: int = 0


@dataclass
class Obj:
    """One object. values[i] is None when field i is absent, else
    bytes (kinds 0-3), Obj (4, 5) or ObjList (6, 7)."""
    type: TypeDef
    values: list
    id: bytes = NO_ID

    def raw(self, name: str):
        return self.values[self.type.index[name]]

    def has(self, name: str) -> bool:
        return name in self.type.index and self.raw(name) is not None

    def int(self, name: str, default: int | None = None) -> int | None:
        v = self.values[self.type.index[name]] if name in self.type.index else None
        return default if v is None else int.from_bytes(v, "little")

    def list(self, name: str) -> list[Obj]:
        v = self.raw(name)
        return [] if v is None else v.items

    def bytes_for(self, name: str, value: int) -> bytes:
        """``value`` as the field ``name`` stores it."""
        d = self.type.fields[self.type.index[name]]
        if d.kind not in (0, 2) or not 0 <= value < 1 << (8 * d.size):
            raise UnknownSave(f"{value} does not fit {self.type.name}.{name}")
        return value.to_bytes(d.size, "little")

    def walk(self) -> Iterator[Obj]:
        yield self
        for v in self.values:
            if isinstance(v, Obj):
                yield from v.walk()
            elif isinstance(v, ObjList):
                for o in v.items:
                    yield from o.walk()


@dataclass
class Body:
    """A whole body. ``blocks`` and the objects in them may be changed."""

    prologue: bytes
    types: tuple[TypeDef, ...]
    blocks: list[Obj]

    def block(self, name: str) -> Obj:
        found = [b for b in self.blocks if b.type.name == name]
        if len(found) != 1:
            raise UnknownSave(f"expected one {name}, found {len(found)}")
        return found[0]

    def to_bytes(self) -> bytes:
        return _Writer(self).run()


class _Reader:
    def __init__(self, d: bytes):
        self.d, self.p = d, 0

    def take(self, n: int) -> bytes:
        if n < 0 or self.p + n > self.end:
            raise UnknownSave(f"the data ends early at {self.p}")
        self.p += n
        return self.d[self.p - n:self.p]

    def u16(self) -> int:
        return _u16.unpack(self.take(2))[0]

    def u32(self) -> int:
        return _u32.unpack(self.take(4))[0]

    def expect(self, want: bytes, what: str) -> None:
        at = self.p
        if self.take(len(want)) != want:
            raise UnknownSave(f"unexpected {what} at {at}")

    def text(self) -> str:
        n = self.u32()
        if n > 512:
            raise UnknownSave(f"a name is too long at {self.p}")
        try:
            return self.take(n).decode("ascii")
        except UnicodeDecodeError as e:
            raise UnknownSave("a name is not plain text") from e

    def run(self, only: Collection[str] | None = None) -> Body:
        self.end = len(self.d)
        prologue = self.take(18)
        if prologue[:14] != b"\xff\xff\x04" + bytes(11) or prologue[16:] != b"\0\0":
            raise UnknownSave("not a save body")
        if _u16.unpack_from(prologue, 14)[0] != BODY_FORMAT:
            raise UnknownSave("an unknown body format")
        types = []
        for _ in range(self.u16()):
            name = self.text()
            fields = tuple(FieldDef(self.text(), self.text(), self.u16(), self.u16(),
                                    self.u32()) for _ in range(self.u16()))
            index = {f.name: i for i, f in enumerate(fields)}
            if len(index) != len(fields):
                raise UnknownSave(f"{name} names a field twice")
            types.append(TypeDef(name, fields, index))
        self.types = tuple(types)
        self.expect(bytes(4), "block table")
        count, total = self.u32(), self.u32()
        if total != len(self.d) or count * 20 > len(self.d):
            raise UnknownSave("the body size does not match")
        table = []
        for _ in range(count):
            t = self.u32()
            self.expect(NO_ID, "block id")
            table.append((t, self.u32(), self.u32()))
        blocks = []
        for t, at, size in table:
            if at != self.p or at + size > len(self.d):
                raise UnknownSave(f"a block does not follow the last one at {self.p}")
            self.end = at + size
            td = self._type(t)
            if only is not None and td.name not in only:
                self.p = self.end
                continue
            mask = self._mask(td)
            self.expect(bytes(4), "block header")
            blocks.append(Obj(td, self._fields(td, mask, 0)))
            if self.p != self.end:
                raise UnknownSave(f"{td.name} has bytes left over at {self.p}")
        self.end = len(self.d)
        if self.p != self.end:
            raise UnknownSave("bytes left over after the last block")
        return Body(prologue, self.types, blocks)

    def _type(self, t: int) -> TypeDef:
        if t >= len(self.types):
            raise UnknownSave(f"unknown type {t}")
        return self.types[t]

    def _mask(self, td: TypeDef) -> int:
        mask = int.from_bytes(self.take(td.mask_size), "little") \
            if self.u16() == td.mask_size else -1
        if mask < 0 or mask >> len(td.fields):
            raise UnknownSave(f"bad {td.name} header at {self.p}")
        return mask

    def _object(self, keyed: bool, depth: int) -> Obj:
        if depth > MAX_DEPTH:
            raise UnknownSave("objects are nested too deeply")
        n = _u16.unpack_from(self.d, self.p)[0] if self.p + 2 <= self.end else 0
        at = self.p + 2 + n
        if at + 2 > self.end:
            raise UnknownSave(f"the data ends early at {self.p}")
        td = self._type(_u16.unpack_from(self.d, at)[0])
        mask = self._mask(td)
        self.p += 2
        self.expect(b"\0", "object header")
        ident = self.take(8)
        if not keyed and ident != NO_ID:
            raise UnknownSave(f"unexpected object id at {self.p}")
        if self.u32() != self.p:
            raise UnknownSave(f"bad object address at {self.p}")
        start = self.p
        self.expect(bytes(4), "object header")
        values = self._fields(td, mask, depth)
        if self.p - start != self.u32():
            raise UnknownSave(f"bad {td.name} size at {self.p}")
        return Obj(td, values, ident)

    def _fields(self, td: TypeDef, mask: int, depth: int) -> list:
        out = []
        for i, f in enumerate(td.fields):
            k = f.kind
            if not mask >> i & 1:
                if k in (3, 6, 7):
                    self.expect(b"\1", f"empty {td.name}.{f.name}")
                out.append(None)
            elif k in (0, 2):
                if not f.size:
                    raise UnknownSave(f"{td.name}.{f.name} has no size")
                out.append(self.take(f.size))
            elif k in (1, 3):
                if k == 3:
                    self.expect(b"\0", f"{td.name}.{f.name}")
                if not f.size:
                    raise UnknownSave(f"{td.name}.{f.name} has no size")
                out.append(self.take(self.u32() * f.size))
            elif k in (4, 5):
                if k == 5:
                    self.expect(b"\1", f"{td.name}.{f.name}")
                out.append(self._object(False, depth + 1))
            elif k in (6, 7):
                self.expect(b"\0", f"{td.name}.{f.name}")
                n = self.u32()
                self.expect(b"\0", "list header")
                next_id = self.u32()
                self.expect(bytes(8), "list header")
                if k == 6 and next_id:
                    raise UnknownSave(f"unexpected list id at {self.p}")
                if n * 18 > self.end - self.p:
                    raise UnknownSave(f"a list is too long at {self.p}")
                out.append(ObjList([self._object(k == 7, depth + 1) for _ in range(n)],
                                   next_id))
            else:
                raise UnknownSave(f"{td.name}.{f.name} has unknown kind {k}")
        return out


class _Writer:
    def __init__(self, doc: Body):
        self.doc, self.o = doc, bytearray()
        self.number = {id(t): i for i, t in enumerate(doc.types)}

    def run(self) -> bytes:
        o, doc = self.o, self.doc

        def text(s: str) -> None:
            o.extend(_u32.pack(len(s)) + s.encode("ascii"))

        o += doc.prologue + _u16.pack(len(doc.types))
        for t in doc.types:
            text(t.name)
            o += _u16.pack(len(t.fields))
            for f in t.fields:
                text(f.name)
                text(f.type)
                o += struct.pack("<HHI", f.kind, f.size, f.flags)
        o += struct.pack("<II", 0, len(doc.blocks))
        table = len(o)
        o += bytes(4 + 20 * len(doc.blocks))
        for i, b in enumerate(doc.blocks):
            at = len(o)
            self._mask(b)
            o += bytes(4)
            self._fields(b)
            struct.pack_into("<I8sII", o, table + 4 + 20 * i,
                             self.number[id(b.type)], NO_ID, at, len(o) - at)
        _u32.pack_into(o, table, len(o))
        return bytes(o)

    def _mask(self, x: Obj) -> None:
        m = sum(1 << i for i, v in enumerate(x.values) if v is not None)
        n = x.type.mask_size
        self.o += _u16.pack(n) + m.to_bytes(n, "little")

    def _object(self, x: Obj) -> None:
        o = self.o
        self._mask(x)
        o += _u16.pack(self.number[id(x.type)]) + b"\0" + x.id
        o += _u32.pack(len(o) + 4)
        start = len(o)
        o += bytes(4)
        self._fields(x)
        o += _u32.pack(len(o) - start)

    def _fields(self, x: Obj) -> None:
        o = self.o
        for f, v in zip(x.type.fields, x.values, strict=True):
            k = f.kind
            if v is None:
                if k in (3, 6, 7):
                    o += b"\1"
            elif k in (0, 2):
                if len(v) != f.size:
                    raise UnknownSave(f"{x.type.name}.{f.name} has the wrong size")
                o += v
            elif k in (1, 3):
                if len(v) % f.size:
                    raise UnknownSave(f"{x.type.name}.{f.name} has the wrong size")
                if k == 3:
                    o += b"\0"
                o += _u32.pack(len(v) // f.size) + v
            elif k in (4, 5):
                if k == 5:
                    o += b"\1"
                self._object(v)
            else:
                o += b"\0" + _u32.pack(len(v.items)) + b"\0" + _u32.pack(v.next_id) + bytes(8)
                for y in v.items:
                    self._object(y)


def parse(body: bytes) -> Body:
    """The objects of ``body``; raises :class:`UnknownSave` unless every
    byte of it is accounted for."""
    return _Reader(body).run()


def read_blocks(body: bytes, names: Collection[str]) -> list[Obj]:
    """Only the blocks of these types, to look at (much quicker)."""
    return _Reader(body).run(names).blocks


#: ends the path of an object only the second body has, and only the first
NEW, GONE = "new object", "gone object"


def differences(a: Body, b: Body, new: Collection[tuple] = (),
                gone: Collection[tuple] = ()) -> dict[tuple, tuple]:
    """Every place where ``b`` isn't the same as ``a``: the path to it
    (block number, then field names and list positions) and both values.

    ``new`` says where in ``b`` objects were put in that ``a`` doesn't have
    (paths that end in a list position). Each is a difference of its own,
    ``(*path, NEW)``, with the whole object as the second value, and what
    follows it is compared with what followed that place in ``a``: the list
    positions in all other paths are ``a``'s. ``gone`` says in the same way
    which objects of ``a`` were taken out: ``(*path, GONE)``, with the object
    as the first value."""
    added: dict[tuple, set[int]] = {}
    taken: dict[tuple, set[int]] = {}
    for paths, by_list in ((new, added), (gone, taken)):
        for path in paths:
            by_list.setdefault(path[:-1], set()).add(path[-1])
    out: dict[tuple, tuple] = {}
    if (a.prologue, a.types) != (b.prologue, b.types):
        out[("types",)] = (None, None)
        return out
    if len(a.blocks) != len(b.blocks):
        out[("blocks",)] = (len(a.blocks), len(b.blocks))
    of_a = {id(t): i for i, t in enumerate(a.types)}
    of_b = {id(t): i for i, t in enumerate(b.types)}

    def walk(x: Obj, y: Obj, at: tuple) -> None:
        if (of_a[id(x.type)], x.id) != (of_b[id(y.type)], y.id):
            out[(*at, "type or id")] = (x.id, y.id)
            return
        for f, v, w in zip(x.type.fields, x.values, y.values):
            if isinstance(v, Obj) and isinstance(w, Obj):
                walk(v, w, (*at, f.name))
            elif isinstance(v, ObjList) and isinstance(w, ObjList):
                more = added.get((*at, f.name), ())
                less = taken.get((*at, f.name), ())
                kept, old = [], []
                for i, p in enumerate(v.items):
                    if i in less:
                        out[(*at, f.name, i, GONE)] = (p, None)
                    else:
                        kept.append((i, p))
                for i, q in enumerate(w.items):
                    if i in more:
                        out[(*at, f.name, i, NEW)] = (None, q)
                    else:
                        old.append(q)
                if (len(kept), v.next_id) != (len(old), w.next_id):
                    out[(*at, f.name, "length or next id")] = (
                        len(v.items), len(w.items))
                for (i, p), q in zip(kept, old):
                    walk(p, q, (*at, f.name, i))
            elif v != w:
                out[(*at, f.name)] = (v, w)

    for i, (x, y) in enumerate(zip(a.blocks, b.blocks)):
        walk(x, y, (i,))
    return out
