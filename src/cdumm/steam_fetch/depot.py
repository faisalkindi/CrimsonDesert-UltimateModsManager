"""Steam depot manifests, chunks and the trimmed "recipe" CDUMM keeps.

A depot manifest (``GET /depot/<depot>/manifest/<gid>/5/<code>``) is a
zip holding ``ContentManifestPayload`` (every file: name, size, chunk
list), ``ContentManifestMetadata`` and a signature, each behind a magic
number. File names are AES-encrypted with the depot key when
``filenames_encrypted`` is set. A chunk (``GET /depot/<depot>/chunk/
<sha1 hex>``) is AES-256 encrypted (an ECB-encrypted IV, then CBC with
PKCS#7 padding) and compressed as VZa (LZMA1), VSZa (zstd) or a zip;
its id is the SHA-1 of its plain bytes, which CDUMM checks.

Formats from SteamKit and the MIT ``solsticegamestudios/steam`` fork
(``steam/core/manifest.py``, ``steam/client/cdn.py``); the tests build
manifests and chunks from these definitions.
"""
from __future__ import annotations

import base64
import bisect
import hashlib
import io
import json
import lzma
import struct
import zipfile
import zlib
from dataclasses import dataclass, field

from cdumm.steam_fetch import pb
from cdumm.steam_fetch.errors import SteamFetchError

__all__ = ["Chunk", "FileRecipe", "Manifest", "Recipe", "decode_chunk",
           "decrypt", "parse_manifest"]

PAYLOAD_MAGIC = 0x71F617D0
METADATA_MAGIC = 0x1F4812BE
SIGNATURE_MAGIC = 0x1B81B817
END_MAGIC = 0x32C415AB


# ── crypto ───────────────────────────────────────────────────────────────


def decrypt(data: bytes, key: bytes) -> bytes:
    """Steam's symmetric decrypt: the first 16 bytes are the IV encrypted
    with AES-256-ECB; the rest is AES-256-CBC with PKCS#7 padding."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import (
        Cipher,
        algorithms,
        modes,
    )
    if len(key) != 32:
        raise SteamFetchError("verify", "the depot key isn't 32 bytes")
    if len(data) < 32 or len(data) % 16:
        raise SteamFetchError("verify", "an encrypted block has a bad size")
    ecb = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    iv = ecb.update(data[:16]) + ecb.finalize()
    cbc = Cipher(algorithms.AES(key), modes.CBC(iv)).decryptor()
    padded = cbc.update(data[16:]) + cbc.finalize()
    un = padding.PKCS7(128).unpadder()
    try:
        return un.update(padded) + un.finalize()
    except ValueError:
        raise SteamFetchError("verify", "a chunk didn't decrypt (wrong depot "
                              "key?)") from None


def encrypt(data: bytes, key: bytes, iv: bytes) -> bytes:
    """The inverse of :func:`decrypt` (tests build chunks with it)."""
    from cryptography.hazmat.primitives import padding
    from cryptography.hazmat.primitives.ciphers import (
        Cipher,
        algorithms,
        modes,
    )
    ecb = Cipher(algorithms.AES(key), modes.ECB()).encryptor()
    head = ecb.update(iv) + ecb.finalize()
    pad = padding.PKCS7(128).padder()
    padded = pad.update(data) + pad.finalize()
    cbc = Cipher(algorithms.AES(key), modes.CBC(iv)).encryptor()
    return head + cbc.update(padded) + cbc.finalize()


# ── chunks ───────────────────────────────────────────────────────────────


def _zstd_decompress(data: bytes, size: int) -> bytes:
    try:
        from compression import zstd  # Python 3.14+
        return zstd.decompress(data)[:size]
    except ImportError:
        pass
    try:
        import zstandard
    except ImportError:
        raise SteamFetchError("decoder", "a chunk is zstd-compressed and "
                              "this CDUMM has no zstd decoder") from None
    return zstandard.ZstdDecompressor().decompress(
        data, max_output_size=size)[:size]


def _lzma1(props: bytes, data: bytes, size: int) -> bytes:
    d = props[0]
    lc, d = d % 9, d // 9
    lp, pb_ = d % 5, d // 5
    dict_size = struct.unpack_from("<I", props, 1)[0]
    flt = {"id": lzma.FILTER_LZMA1, "lc": lc, "lp": lp, "pb": pb_,
           "dict_size": dict_size}
    dec = lzma.LZMADecompressor(lzma.FORMAT_RAW, filters=[flt])
    return dec.decompress(data, max_length=size)


def decompress_chunk(data: bytes) -> bytes:
    """A decrypted chunk's plain bytes (VZa, VSZa or zip)."""
    try:
        if data[:3] == b"VZa":
            if data[-2:] != b"zv":
                raise SteamFetchError("verify", "a VZa chunk has no footer")
            crc, size = struct.unpack_from("<II", data, len(data) - 10)
            out = _lzma1(data[7:12], data[12:-10], size)
            if len(out) != size or zlib.crc32(out) != crc:
                raise SteamFetchError("verify", "a VZa chunk failed its "
                                      "CRC32")
            return out
        if data[:4] == b"VSZa":
            if data[-3:] != b"zsv":
                raise SteamFetchError("verify", "a VSZa chunk has no footer")
            crc = struct.unpack_from("<I", data, 4)[0]
            size = struct.unpack_from("<I", data, len(data) - 11)[0]
            out = _zstd_decompress(data[8:-15], size)
            if len(out) != size or zlib.crc32(out) != crc:
                raise SteamFetchError("verify", "a VSZa chunk failed its "
                                      "CRC32")
            return out
        if data[:2] == b"PK":
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                return zf.read(zf.filelist[0])
    except SteamFetchError:
        raise
    except (lzma.LZMAError, zipfile.BadZipFile, struct.error, IndexError,
            ValueError, OSError) as exc:
        raise SteamFetchError("verify", f"a chunk didn't decompress "
                              f"({type(exc).__name__})") from None
    raise SteamFetchError("verify", "a chunk has an unknown compression")


def chunk_kind(data: bytes) -> str:
    return ("VZa" if data[:3] == b"VZa" else "VSZa" if data[:4] == b"VSZa"
            else "zip" if data[:2] == b"PK" else "?")


def decode_chunk(raw: bytes, key: bytes, chunk: Chunk) -> tuple[bytes, str]:
    """``raw`` (as downloaded) -> ``(plain bytes, compression kind)``;
    raises unless its size is ``cb_original`` and its SHA-1 its id."""
    plain = decrypt(raw, key)
    kind = chunk_kind(plain)
    out = decompress_chunk(plain)
    if len(out) != chunk.cb_original:
        raise SteamFetchError("verify", f"chunk {chunk.sha} is {len(out)} "
                              f"bytes, not {chunk.cb_original}")
    if hashlib.sha1(out).hexdigest() != chunk.sha:
        raise SteamFetchError("verify", f"chunk {chunk.sha} failed its SHA-1")
    return out, kind


# ── manifest ─────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Chunk:
    sha: str            # hex SHA-1 of the plain bytes (the chunk id)
    offset: int         # in the file
    cb_original: int
    cb_compressed: int

    def to_list(self) -> list:
        return [self.sha, self.offset, self.cb_original, self.cb_compressed]


@dataclass
class ManifestFile:
    name: str           # as in the manifest (decrypted)
    size: int
    flags: int
    chunks: list[Chunk]

    @property
    def path(self) -> str:
        """Lower-case, ``/``-separated (the Windows depot uses ``\\``)."""
        return self.name.replace("\\", "/").strip("/").lower()


@dataclass
class Manifest:
    depot: int
    gid: int
    creation_time: int
    filenames_encrypted: bool
    files: list[ManifestFile]


def _sections(data: bytes) -> tuple[bytes, bytes]:
    if data[:2] == b"PK":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                data = zf.read(zf.filelist[0])
        except zipfile.BadZipFile:
            raise SteamFetchError("verify", "the manifest isn't a valid "
                                  "zip") from None
    try:
        magic, ln = struct.unpack_from("<II", data, 0)
        if magic != PAYLOAD_MAGIC:
            raise SteamFetchError("verify", "the manifest has no payload")
        payload = data[8:8 + ln]
        pos = 8 + ln
        magic, ln = struct.unpack_from("<II", data, pos)
        if magic != METADATA_MAGIC:
            raise SteamFetchError("verify", "the manifest has no metadata")
        meta = data[pos + 8:pos + 8 + ln]
    except struct.error:
        raise SteamFetchError("verify", "the manifest is truncated") from None
    return payload, meta


def _decrypt_name(name: bytes, key: bytes) -> str:
    try:
        raw = base64.b64decode(name.strip(), validate=False)
        return decrypt(raw, key).rstrip(b"\x00").decode("utf-8")
    except (ValueError, SteamFetchError):
        raise SteamFetchError("verify", "a manifest file name didn't "
                              "decrypt (wrong depot key?)") from None


def parse_manifest(data: bytes, key: bytes | None = None) -> Manifest:
    """A depot manifest (zipped or not). Encrypted file names are
    decrypted with ``key`` (required then)."""
    payload, meta = _sections(data)
    try:
        m = pb.decode(meta)
        enc = bool(m.int(4))
        files = []
        for f in pb.decode(payload).msgs(1):
            name_raw = f.bytes(1)
            if enc:
                if key is None:
                    raise SteamFetchError("verify", "the manifest's names "
                                          "are encrypted and no key was "
                                          "given")
                name = _decrypt_name(name_raw, key)
            else:
                name = name_raw.decode("utf-8", "replace")
            chunks = [Chunk(c.bytes(1).hex(), c.int(3), c.int(4), c.int(5))
                      for c in f.msgs(6)]
            chunks.sort(key=lambda c: c.offset)
            files.append(ManifestFile(name, f.int(2), f.int(3), chunks))
    except pb.DecodeError:
        raise SteamFetchError("verify", "the manifest doesn't decode") \
            from None
    return Manifest(m.int(1), m.int(2), m.int(3), enc, files)


def build_manifest(depot: int, gid: int, files: list[ManifestFile],
                   key: bytes | None = None, *, zipped: bool = True,
                   iv: bytes = b"\x00" * 16) -> bytes:
    """A manifest in Steam's format (tests and tools)."""
    def name(f: ManifestFile) -> bytes:
        b = f.name.encode("utf-8")
        if key is None:
            return b
        return base64.b64encode(encrypt(b, key, iv))
    payload = pb.encode([(1, pb.encode([
        (1, name(f)), (2, f.size), (3, f.flags),
        *[(6, pb.encode([(1, bytes.fromhex(c.sha)), (2, pb.fixed32(0)),
                         (3, c.offset), (4, c.cb_original),
                         (5, c.cb_compressed)])) for c in f.chunks],
    ])) for f in files])
    meta = pb.encode([(1, depot), (2, gid), (3, 0), (4, key is not None)])
    sig = pb.encode([(1, b"")])
    raw = (struct.pack("<II", PAYLOAD_MAGIC, len(payload)) + payload
           + struct.pack("<II", METADATA_MAGIC, len(meta)) + meta
           + struct.pack("<II", SIGNATURE_MAGIC, len(sig)) + sig
           + struct.pack("<I", END_MAGIC))
    if not zipped:
        return raw
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("z", raw)
    return buf.getvalue()


# ── recipe ───────────────────────────────────────────────────────────────

#: The files of a build CDUMM may need, relative to the game root.
WANTED = ("meta/0.paver", "meta/0.papgt", "0008/0.pamt")


@dataclass
class FileRecipe:
    size: int
    chunks: list[Chunk]
    _offs: list[int] = field(default_factory=list, repr=False)

    def chunks_for(self, start: int, end: int) -> list[Chunk]:
        """The chunks covering ``[start, end)``; raises when the chunk
        list leaves a gap there or ``end`` is past the file."""
        if end > self.size or start < 0 or start > end:
            raise SteamFetchError("verify", f"bytes {start}-{end} are "
                                  f"outside the file ({self.size} bytes)")
        if not self._offs:
            self._offs = [c.offset for c in self.chunks]
        if start == end:
            return []
        i = max(bisect.bisect_right(self._offs, start) - 1, 0)
        out = []
        pos = start
        while pos < end:
            if i >= len(self.chunks):
                raise SteamFetchError("verify", "the manifest's chunks don't "
                                      "cover the bytes CDUMM needs")
            c = self.chunks[i]
            if c.offset > pos or c.offset + c.cb_original <= pos:
                raise SteamFetchError("verify", "the manifest's chunks don't "
                                      "cover the bytes CDUMM needs")
            out.append(c)
            pos = c.offset + c.cb_original
            i += 1
        return out


@dataclass
class Recipe:
    """The few files of one build CDUMM needs, by path under the game
    root (``meta/0.paver``, ``0008/0.pamt``, ``0008/<n>.paz``), with
    their chunk lists. Stored in the bank as ``recipe.<os>.json`` so a
    later table of the same build needs no manifest download."""

    depot: int
    gid: int
    root: str
    files: dict[str, FileRecipe]

    @classmethod
    def from_manifest(cls, man: Manifest) -> Recipe:
        by = {f.path: f for f in man.files}
        roots = []
        for p in by:
            if p.endswith("meta/0.paver"):
                r = p[:-len("meta/0.paver")]
                if (not r or r.endswith("/")) and r + "0008/0.pamt" in by:
                    roots.append(r)
        # The game folder can hold its DLC's: the 2.07.03 macOS copy has
        # packages/dlc/dlc_01/ (own meta/0.paver and 0008/0.pamt) inside
        # packages/. A root that sits in another root's dlc/ folder is
        # that DLC, not a second game; any other second root (a whole
        # copy of the game) is still refused.
        roots = [r for r in roots
                 if not any(o != r and r.startswith(o)
                            and r[len(o):].startswith("dlc/")
                            for o in roots)]
        if len(roots) != 1:
            raise SteamFetchError("layout", "CDUMM doesn't recognise the "
                                  "layout of this build's files")
        root = roots[0]
        files = {}
        for p, f in by.items():
            if not p.startswith(root):
                continue
            rel = p[len(root):]
            if rel in WANTED or (rel.startswith("0008/")
                                 and rel.endswith(".paz")):
                files[rel] = FileRecipe(f.size, list(f.chunks))
        return cls(man.depot, man.gid, root, files)

    def file(self, rel: str) -> FileRecipe:
        got = self.files.get(rel)
        if got is None:
            raise SteamFetchError("layout", f"this build has no {rel}")
        return got

    def to_json(self) -> str:
        return json.dumps({
            "format": "cdumm-steam-recipe/1", "depot": self.depot,
            "gid": str(self.gid), "root": self.root,
            "files": {p: {"size": f.size,
                          "chunks": [c.to_list() for c in f.chunks]}
                      for p, f in sorted(self.files.items())}},
            separators=(",", ":"))

    @classmethod
    def from_json(cls, text: str) -> Recipe:
        d = json.loads(text)
        if d.get("format") != "cdumm-steam-recipe/1":
            raise ValueError("not a recipe")
        return cls(int(d["depot"]), int(d["gid"]), d.get("root", ""),
                   {p: FileRecipe(int(f["size"]),
                                  [Chunk(c[0], int(c[1]), int(c[2]),
                                         int(c[3])) for c in f["chunks"]])
                    for p, f in d["files"].items()})
