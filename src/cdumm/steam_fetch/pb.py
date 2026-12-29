"""A minimal protobuf wire codec for the few Steam messages CDUMM sends.

No ``protobuf`` dependency and no generated code: a message is built
from ``(field number, value)`` pairs and read back into a
:class:`Fields` map of field number -> list of raw values. Field numbers
are facts of Steam's interface (SteamKit's and the MIT
``solsticegamestudios/steam`` fork's ``.proto`` files); the tests pin
every one CDUMM uses.

Wire types: 0 varint, 1 fixed64, 2 length-delimited, 5 fixed32.
"""
from __future__ import annotations

import struct
from collections.abc import Iterable

__all__ = ["DecodeError", "Fields", "decode", "encode", "fixed32",
           "fixed64", "message", "sint"]


class DecodeError(ValueError):
    """The bytes aren't a protobuf message."""


class fixed64(int):
    """An int to write as wire type 1 (``fixed64``)."""


class fixed32(int):
    """An int to write as wire type 5 (``fixed32``)."""


class sint(int):
    """A negative ``int32``/``int64`` (written as a 10-byte varint)."""


def _varint(n: int) -> bytes:
    if n < 0:
        n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(data: bytes, pos: int) -> tuple[int, int]:
    shift = 0
    n = 0
    while True:
        if pos >= len(data):
            raise DecodeError("truncated varint")
        b = data[pos]
        pos += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, pos
        shift += 7
        if shift > 63:
            raise DecodeError("varint too long")


def encode(fields: Iterable[tuple[int, object]]) -> bytes:
    """``fields`` as a message. Values: ``bool``/``int`` (varint),
    :class:`fixed64`, :class:`fixed32`, ``str``/``bytes`` (length
    delimited), a nested message as ``bytes``. ``None`` is skipped."""
    out = bytearray()
    for num, v in fields:
        if v is None:
            continue
        if isinstance(v, fixed64):
            out += _varint(num << 3 | 1) + struct.pack("<Q", int(v)
                                                       & (1 << 64) - 1)
        elif isinstance(v, fixed32):
            out += _varint(num << 3 | 5) + struct.pack("<I", int(v)
                                                       & 0xFFFFFFFF)
        elif isinstance(v, (bool, int)):
            out += _varint(num << 3) + _varint(int(v))
        elif isinstance(v, str):
            b = v.encode("utf-8")
            out += _varint(num << 3 | 2) + _varint(len(b)) + b
        elif isinstance(v, (bytes, bytearray, memoryview)):
            b = bytes(v)
            out += _varint(num << 3 | 2) + _varint(len(b)) + b
        else:
            raise TypeError(f"field {num}: can't encode {type(v).__name__}")
    return bytes(out)


message = encode


class Fields(dict):
    """Field number -> every value seen for it, in order (varints and
    fixed ints as ``int``, length-delimited as ``bytes``)."""

    def first(self, num: int, default=None):
        got = self.get(num)
        return got[0] if got else default

    def int(self, num: int, default: int = 0) -> int:
        v = self.first(num)
        return default if v is None else int(v)

    def signed(self, num: int, default: int = 0) -> int:
        """An ``int32``/``int64`` varint (two's complement)."""
        v = self.first(num)
        if v is None:
            return default
        v = int(v)
        return v - (1 << 64) if v >= 1 << 63 else v

    def bytes(self, num: int, default: bytes = b"") -> bytes:
        v = self.first(num)
        return default if v is None else bytes(v)

    def str(self, num: int, default: str = "") -> str:
        v = self.first(num)
        return default if v is None else bytes(v).decode("utf-8", "replace")

    def msg(self, num: int) -> Fields:
        v = self.first(num)
        return decode(bytes(v)) if v is not None else Fields()

    def msgs(self, num: int) -> list[Fields]:
        return [decode(bytes(v)) for v in self.get(num, [])]


def decode(data: bytes) -> Fields:
    """Every field of one message (unknown ones included)."""
    out = Fields()
    pos = 0
    n = len(data)
    while pos < n:
        key, pos = _read_varint(data, pos)
        num, wt = key >> 3, key & 7
        if num == 0:
            raise DecodeError("field number 0")
        if wt == 0:
            v, pos = _read_varint(data, pos)
        elif wt == 1:
            if pos + 8 > n:
                raise DecodeError("truncated fixed64")
            v = struct.unpack_from("<Q", data, pos)[0]
            pos += 8
        elif wt == 2:
            ln, pos = _read_varint(data, pos)
            if pos + ln > n:
                raise DecodeError("truncated length-delimited field")
            v = data[pos:pos + ln]
            pos += ln
        elif wt == 5:
            if pos + 4 > n:
                raise DecodeError("truncated fixed32")
            v = struct.unpack_from("<I", data, pos)[0]
            pos += 4
        else:
            raise DecodeError(f"wire type {wt} unsupported")
        out.setdefault(num, []).append(v)
    return out
