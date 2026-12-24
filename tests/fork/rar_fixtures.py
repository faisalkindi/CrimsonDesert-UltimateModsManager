"""Tiny stored RARs. No external archiver or copyrighted sample data needed."""
from struct import pack
from zlib import crc32


def _block4(kind, flags, body=b""):
    header = pack("<BHH", kind, flags, len(body) + 7) + body
    return pack("<H", crc32(header) & 0xffff) + header


def rar4(*names, flags=0, volume=False, symlink=False, corrupt=False, comment=""):
    data = b"Rar!\x1a\x07\x00" + _block4(0x73, int(volume), bytes(6))
    if comment:
        raw = comment.encode()
        header = pack("<IIBIIBBHI", len(raw), len(raw), 2, crc32(raw), 0, 20, 0x30, 3, 0)
        data += _block4(0x7a, 0x8000, header + b"CMT") + raw
    for name in names:
        raw = name.encode("ascii")
        payload = b"target" if symlink else b"hello"
        header = pack("<IIBIIBBHI", len(payload), len(payload), 3 if symlink else 2,
                      crc32(payload) ^ corrupt, 0, 20, 0x30, len(raw),
                      0o120777 if symlink else 0x20)
        data += _block4(0x74, 0x8000 | flags, header + raw) + payload
    return data + _block4(0x7b, 0)


def _v(n):
    return bytes([n]) if n < 128 else bytes([128 | (n & 127)]) + _v(n >> 7)


def _block5(body):
    header = _v(len(body)) + body
    return pack("<I", crc32(header)) + header


def encrypted_header5():
    return b"Rar!\x1a\x07\x01\x00" + _block5(bytes([4, 0, 0, 0, 15]) + bytes(16)) + bytes(48)


def rar5(*names, link=0, encrypted=False, volume=False, corrupt=False, solid=False, comment="",
         readonly=False):
    """``corrupt``: True for every member, or the name of one."""
    data = b"Rar!\x1a\x07\x01\x00" + _block5(bytes([1, 0, int(volume) | 4 * solid]))
    if comment:
        raw = comment.encode()
        header = bytes([3, 2]) + _v(len(raw)) + bytes([4]) + _v(len(raw)) + bytes([0])
        header += pack("<I", crc32(raw)) + b"\x00\x00\x03CMT"
        data += _block5(header) + raw
    for name in names:
        raw = name.rstrip("/").encode()
        folder = name.endswith("/")
        payload = b"" if folder or link else b"hello"
        extra = b""
        if link:
            extra = bytes([5, link, 0, 6]) + b"target"
        if encrypted:
            extra = bytes([1, 0, 0, 15]) + bytes(32)
        if extra:
            extra = _v(len(extra)) + extra
        header = bytes([2, 2 | bool(extra)])
        if extra:
            header += _v(len(extra))
        header += bytes([len(payload), 4 | folder, len(payload), (16 if folder else 32) | readonly])
        header += pack("<I", crc32(payload) ^ (corrupt in (True, name)))
        header += bytes([0, 0]) + _v(len(raw)) + raw
        data += _block5(header + extra) + payload
    return data + _block5(bytes([5, 0, 0]))
