"""A fake Steam depot for ``steam_fetch`` tests: synthetic data only.

:class:`FakeDepot` builds one "game build" the way Steam serves it: a
``0008/0.pamt`` + ``0.paz``/``1.paz`` holding the given tables
(LZ4-compressed like the game's), ``meta/0.paver`` and ``meta/0.papgt``
with the real checksum chain, cut into chunks of uneven sizes, each
encrypted with a random depot key and compressed as VZa, VSZa or zip,
and a zipped manifest with encrypted file names. :class:`CdnServer`
serves the chunks and manifests from 127.0.0.1 and records every
request; :class:`FakeSource` is the signed-in session.

Formats per SteamKit / the MIT ``solsticegamestudios/steam`` fork; no
recorded Steam or game data is used.
"""
from __future__ import annotations

import hashlib
import http.server
import io
import lzma
import os
import struct
import threading
import zipfile
import zlib

import lz4.block

from cdumm.archive.hashlittle import compute_pamt_hash, compute_papgt_hash
from cdumm.steam_fetch.depot import Chunk, ManifestFile, build_manifest, encrypt
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.net import Cdn, Http
from cdumm.steam_fetch.waits import Clock

try:
    from compression import zstd as _zstd

    def _zstd_compress(b: bytes) -> bytes:
        return _zstd.compress(b)
except ImportError:  # Python < 3.14
    try:
        import zstandard as _zs

        def _zstd_compress(b: bytes) -> bytes:
            return _zs.ZstdCompressor().compress(b)
    except ImportError:
        _zstd_compress = None

HAVE_ZSTD = _zstd_compress is not None


def pack_pamt(entries: list[dict], paz_count: int) -> bytes:
    """A pamt ``parse_pamt`` reads (``tests/pamt_synth`` layout), its first
    4 bytes the game's checksum of the rest."""
    out = bytearray(b"\0\0\0\0")
    out += struct.pack("<I", paz_count) + b"\0" * 8
    for i in range(paz_count):
        out += struct.pack("<II", 0, 0)
        if i < paz_count - 1:
            out += struct.pack("<I", 0)
    fname = b"gamedata"
    folder = struct.pack("<I", 0xFFFFFFFF) + bytes([len(fname)]) + fname
    out += struct.pack("<I", len(folder)) + folder
    nodes = bytearray()
    refs = []
    for e in entries:
        refs.append(len(nodes))
        nm = e["name"].encode()
        nodes += struct.pack("<I", 0xFFFFFFFF) + bytes([len(nm)]) + nm
    out += struct.pack("<I", len(nodes)) + nodes
    out += struct.pack("<I", 0)
    out += struct.pack("<I", len(entries))
    for ref, e in zip(refs, entries):
        out += struct.pack("<IIIII", ref, e["offset"], e["comp_size"],
                           e["orig_size"], e["flags"])
    struct.pack_into("<I", out, 0, compute_pamt_hash(bytes(out)))
    return bytes(out)


def pack_papgt(pamt_hash: int) -> bytes:
    names = b"0008\0"
    out = bytearray(b"\x01\x00\x00\x00" + b"\0" * 8)
    out += struct.pack("<III", 0x003FFF00, 0, pamt_hash)
    out += struct.pack("<I", len(names)) + names
    struct.pack_into("<I", out, 4, compute_papgt_hash(bytes(out)))
    return bytes(out)


def vza(plain: bytes) -> bytes:
    lc, lp, pb, dsz = 3, 0, 2, 1 << 16
    raw = lzma.compress(plain, format=lzma.FORMAT_RAW, filters=[{
        "id": lzma.FILTER_LZMA1, "lc": lc, "lp": lp, "pb": pb,
        "dict_size": dsz}])
    props = bytes([(pb * 5 + lp) * 9 + lc]) + struct.pack("<I", dsz)
    return (b"VZa" + b"\0\0\0\0" + props + raw
            + struct.pack("<II", zlib.crc32(plain), len(plain)) + b"zv")


def vsza(plain: bytes) -> bytes:
    crc = zlib.crc32(plain)
    return (b"VSZa" + struct.pack("<I", crc) + _zstd_compress(plain)
            + struct.pack("<II", crc, len(plain)) + b"\0\0\0\0" + b"zsv")


def zipped(plain: bytes) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("z", plain)
    return buf.getvalue()


CODECS = {"VZa": vza, "VSZa": vsza, "zip": zipped}


class FakeDepot:
    """One build of one OS depot."""

    def __init__(self, tables: dict[str, tuple[bytes, bytes]], *,
                 depot: int = 3321461, gid: int = 1234567890123456789,
                 paver: bytes = b"\x01\x00\x04\x00\x02\x00" + b"\0" * 22,
                 root: str = "", sep: str = "\\", key: bytes | None = None,
                 codecs: tuple[str, ...] = ("VZa", "zip", "VSZa"),
                 chunk: int = 4096, bad_pamt: bool = False,
                 encrypt_names: bool = True, filler: int = 30000):
        self.depot = depot
        self.gid = gid
        self.key = key or os.urandom(32)
        self.code = 987654321987654321
        self.codecs = [c for c in codecs if c != "VSZa" or HAVE_ZSTD]
        self.chunk = chunk
        rnd = hashlib.sha256(b"filler").digest()
        filler_bytes = (rnd * (filler // 32 + 1))[:filler]
        # 0.paz: filler, then each body; 1.paz: each header
        paz = [bytearray(filler_bytes), bytearray(filler_bytes[:777])]
        entries = [{"name": "unrelated.pabgb", "offset": 0,
                    "comp_size": 1000, "orig_size": 1000, "flags": 0}]
        for stem, (body, header) in sorted(tables.items()):
            for i, (data, ext) in enumerate(((body, ".pabgb"),
                                             (header, ".pabgh"))):
                comp = lz4.block.compress(data, store_size=False)
                entries.append({"name": stem + ext, "offset": len(paz[i]),
                                "comp_size": len(comp),
                                "orig_size": len(data), "flags": i | 2 << 16})
                paz[i] += comp
                paz[i] += filler_bytes[:513]
        self.pamt = pack_pamt(entries, 2)
        if bad_pamt:
            self.pamt = b"\xde\xad\xbe\xef" + self.pamt[4:]
        self.papgt = pack_papgt(compute_pamt_hash(self.pamt))
        self.paver = paver
        rels = {"meta/0.paver": self.paver, "meta/0.papgt": self.papgt,
                "0008/0.pamt": self.pamt, "0008/0.paz": bytes(paz[0]),
                "0008/1.paz": bytes(paz[1]),
                "bin64/CrimsonDesert.exe": b"MZ" + b"\0" * 5000}
        self.files = {root + r.replace("/", sep): d for r, d in rels.items()}
        self.objects: dict[str, bytes] = {}
        mfiles = []
        n = 0
        for name, data in self.files.items():
            chunks = []
            pos = 0
            while pos < len(data):
                # uneven chunk sizes: the offsets are never aligned
                size = min(self.chunk + (n % 3) * 517 - (n % 2) * 1000,
                           len(data) - pos)
                plain = data[pos:pos + size]
                sha = hashlib.sha1(plain).hexdigest()
                enc = encrypt(CODECS[self.codecs[n % len(self.codecs)]](plain),
                              self.key, os.urandom(16))
                self.objects[f"depot/{depot}/chunk/{sha}"] = enc
                chunks.append(Chunk(sha, pos, len(plain), len(enc)))
                pos += size
                n += 1
            mfiles.append(ManifestFile(name, len(data), 0, chunks))
        self.manifest = build_manifest(
            depot, gid, mfiles, self.key if encrypt_names else None)
        self.objects[f"depot/{depot}/manifest/{gid}/5/{self.code}"] = \
            self.manifest
        self.chunks_total = sum(len(f.chunks) for f in mfiles)


class FakeClock(Clock):
    """Pauses take no time; ``slept`` lists them."""

    def __init__(self):
        self.t = 1000.0
        self.slept: list[float] = []
        self.lock = threading.Lock()

    def now(self) -> float:
        with self.lock:
            return self.t

    def sleep(self, seconds, stopped=lambda: False):
        if stopped():
            raise SteamFetchError("cancelled")
        with self.lock:
            self.t += seconds
            self.slept.append(seconds)


class _Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        srv = self.server
        path = self.path.lstrip("/")
        with srv.lock:
            srv.requests.append(path)
            fail = srv.fail_next.pop(path, 0)
            if fail:
                srv.fail_next[path] = fail - 1
            how = srv.sick if srv.sick is not None \
                and path.startswith(srv.sick_for) else None
        data = srv.objects.get(path)
        if fail or how is not None:
            if how == "silent":
                srv.closing.wait(20)
                return
            if how == "trickle":
                self.send_response(200)
                self.send_header("Content-Length", "100000")
                self.end_headers()
                try:
                    while not srv.closing.wait(0.05):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                except OSError:
                    pass
                return
            self.send_response(how or 503)
            for k, v in srv.sick_headers.items():
                self.send_header(k, v)
            self.end_headers()
            return
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        if path in srv.corrupt:
            data = data[:-16] + bytes(16)
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        cut = srv.cut.get(path)
        self.wfile.write(data[:cut])
        if cut is not None:
            self.close_connection = True

    def log_message(self, *a):
        pass


class CdnServer:
    """Serves ``objects`` (path -> bytes) on 127.0.0.1."""

    def __init__(self):
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.srv.objects = {}
        self.srv.requests = []
        self.srv.fail_next = {}
        self.srv.corrupt = set()
        self.srv.cut = {}            # path -> bytes sent before it hangs up
        #: how every request under ``sick_for`` fails: an HTTP status,
        #: "silent" or "trickle"; None: it doesn't
        self.srv.sick = None
        self.srv.sick_for = ""
        self.srv.sick_headers = {}
        self.srv.closing = threading.Event()
        self.srv.lock = threading.Lock()
        self.thread = threading.Thread(target=self.srv.serve_forever,
                                       daemon=True)
        self.thread.start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.srv.server_address[1]}"

    @property
    def requests(self) -> list[str]:
        return self.srv.requests

    def add(self, depot: FakeDepot) -> None:
        self.srv.objects.update(depot.objects)

    def close(self) -> None:
        self.srv.closing.set()
        self.srv.shutdown()
        self.srv.server_close()


class FakeSource:
    """A signed-in session over fake depots (``DepotSource``)."""

    def __init__(self, server: CdnServer, depots: list[FakeDepot], *,
                 app: int = 3321460, deny: set[int] = frozenset(),
                 also: list[CdnServer] = ()):
        """``also``: more content servers with the same files."""
        self.app = app
        self.clock = FakeClock()
        self.servers = [server, *also]
        self.server = server
        self.keys = {d.depot: d.key for d in depots}
        self.codes = {(d.depot, d.gid): d.code for d in depots}
        self.deny = set(deny)
        self.code_calls = 0
        self.key_calls = 0
        self._cdn = None
        for d in depots:
            for s in self.servers:
                s.add(d)

    def depot_key(self, depot: int) -> bytes:
        self.key_calls += 1
        if depot in self.deny or depot not in self.keys:
            raise SteamFetchError("access", f"depot {depot}: Steam said "
                                  f"AccessDenied")
        return self.keys[depot]

    def manifest_code(self, depot: int, gid: int) -> int:
        self.code_calls += 1
        code = self.codes.get((depot, gid))
        if code is None:
            raise SteamFetchError("nocode", f"manifest {gid}")
        return code

    def cdn(self) -> Cdn:
        if self._cdn is None:
            self._cdn = Cdn([s.url for s in self.servers],
                            Http(timeout=10, allow_http=True),
                            clock=self.clock)
        return self._cdn

    def close(self) -> None:
        pass
