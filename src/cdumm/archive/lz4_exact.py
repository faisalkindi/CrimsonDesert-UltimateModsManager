"""Raw LZ4 blocks of an exact compressed size.

An in-place install (game 2.04+, #458) has to put a modded entry back
into the bytes it came from: the PAMT, which nothing may rewrite on a
signed install, records the entry's compressed size, so the new LZ4
block must be exactly that long and decode to exactly the PAMT's
decompressed size. python-lz4's default mode never lands on the exact
size by chance (0 of 60 one-u32 edits measured on game 2.06 tables).

Two methods, tried in order:

* **window**: keep the stored block's own sequences and re-encode only a
  window of them around the bytes that changed, with the 64 KiB before
  the window as a dictionary, then grow the window's encoding to the
  exact size. Outside the window the block is byte-identical to the
  stored one. If a later match copies bytes that changed, the window
  widens and the encode runs again.
* **whole**: re-encode the whole body at HC level 12 and grow that to the
  exact size.

Growing never changes the decoded bytes: a whole match turns into
literals, or one byte moves from the end of a match to the next
sequence's literals. Every result is decoded twice before it is
returned, by this module's strict decoder (which also enforces the LZ4
end-of-block rules) and by python-lz4. Anything that doesn't fit raises
:class:`NotEncodable`; nothing here guesses.
"""
from __future__ import annotations

import bisect
import struct

_PROTECT_TAIL = 16      # sequences at the end the whole method leaves alone
_FINE_RESERVE = 512     # bytes left for +1 steps after the big steps
_MAX_WINDOW_ATTEMPTS = 40
_DICT_SIZE = 65535


class NotEncodable(ValueError):
    """No LZ4 block of the required size decodes to the body."""


class LZ4Error(ValueError):
    """A block breaks the LZ4 block format (or its end-of-block rules)."""


def _ext_len(v: int) -> int:
    return 0 if v < 15 else (v - 15) // 255 + 1


def _seq_size(ll: int, ml: int, last: bool) -> int:
    n = 1 + _ext_len(ll) + ll
    if not last:
        n += 2 + _ext_len(ml - 4)
    return n


def _total_size(seqs: list[list[int]]) -> int:
    last = len(seqs) - 1
    return sum(_seq_size(s[0], s[2], i == last) for i, s in enumerate(seqs))


def decode_block(src: bytes, orig_size: int,
                 prefix: bytes = b"") -> tuple[bytes, list[list[int]]]:
    """Strictly decode a raw LZ4 block; return ``(body, sequences)``.

    ``prefix`` is dictionary bytes the block may reference. Each sequence
    is ``[literal_len, offset, match_len]`` (the last one has no match).
    Raises :class:`LZ4Error` on anything python-lz4 would reject, and
    also when a match starts in the last 12 bytes or reaches into the
    last 5, which the LZ4 block format forbids.
    """
    src = bytes(src)
    n = len(src)
    out = bytearray(prefix)
    end_size = len(prefix) + orig_size
    seqs: list[list[int]] = []
    ip = 0
    try:
        while True:
            if ip >= n:
                raise LZ4Error("input ends where a token is due")
            token = src[ip]
            ip += 1
            ll = token >> 4
            if ll == 15:
                while True:
                    b = src[ip]
                    ip += 1
                    ll += b
                    if b != 255:
                        break
            if ll > n - ip:
                raise LZ4Error("literal run overruns the block")
            out += src[ip:ip + ll]
            ip += ll
            if ip == n:
                if token & 0x0F:
                    raise LZ4Error("last sequence has a match length")
                seqs.append([ll, 0, 0])
                break
            if len(out) > end_size - 12:
                raise LZ4Error("match starts inside the last 12 bytes")
            off = src[ip] | (src[ip + 1] << 8)
            ip += 2
            if off == 0 or off > len(out):
                raise LZ4Error(f"bad match offset {off}")
            ml = token & 0x0F
            if ml == 15:
                while True:
                    b = src[ip]
                    ip += 1
                    ml += b
                    if b != 255:
                        break
            ml += 4
            start = len(out)
            if start + ml > end_size - 5:
                raise LZ4Error("match reaches into the last 5 bytes")
            s = start - off
            if off >= ml:
                out += out[s:s + ml]
            else:
                pat = bytes(out[s:start])
                out += (pat * (ml // off + 1))[:ml]
            seqs.append([ll, off, ml])
    except IndexError:
        raise LZ4Error("block is truncated") from None
    if len(out) != end_size:
        raise LZ4Error(
            f"decoded {len(out) - len(prefix)} bytes, expected {orig_size}")
    return bytes(out[len(prefix):]), seqs


def _put_ext(out: bytearray, v: int) -> None:
    while v >= 255:
        out.append(255)
        v -= 255
    out.append(v)


def _serialize(seqs: list[list[int]], body: bytes) -> bytes:
    out = bytearray()
    pos = 0
    last = len(seqs) - 1
    for i, (ll, off, ml) in enumerate(seqs):
        if i == last:
            out.append(min(ll, 15) << 4)
            if ll >= 15:
                _put_ext(out, ll - 15)
            out += body[pos:pos + ll]
            pos += ll
            continue
        if ml < 4 or not 1 <= off <= 65535:
            raise LZ4Error(f"sequence {i}: bad match {off}/{ml}")
        m = ml - 4
        out.append((min(ll, 15) << 4) | min(m, 15))
        if ll >= 15:
            _put_ext(out, ll - 15)
        out += body[pos:pos + ll]
        pos += ll
        out += struct.pack("<H", off)
        if m >= 15:
            _put_ext(out, m - 15)
        pos += ml
    if pos != len(body):
        raise LZ4Error(f"sequences cover {pos} bytes, body has {len(body)}")
    return bytes(out)


def _grow(seqs: list[list[int]], need: int, lo: int, hi: int) -> int:
    """Grow the encoding by exactly ``need`` bytes using pairs (i, i+1)
    with ``lo <= i < hi``. Returns the bytes still missing (0 = done)."""
    i = lo
    while need > _FINE_RESERVE and i + 1 <= hi and i + 1 < len(seqs) - 1:
        ll, _off, ml = seqs[i]
        ll2, off2, ml2 = seqs[i + 1]
        merged = ll + ml + ll2
        d = (_seq_size(merged, ml2, False) - _seq_size(ll, ml, False)
             - _seq_size(ll2, ml2, False))
        if 0 < d <= need:
            seqs[i:i + 2] = [[merged, off2, ml2]]
            hi -= 1
            need -= d
            continue
        i += 1
    for i in range(lo, min(hi, len(seqs) - 2)):
        while need > 0:
            m = seqs[i][2] - 4
            ll2 = seqs[i + 1][0]
            if (m >= 1 and _ext_len(m - 1) == _ext_len(m)
                    and _ext_len(ll2 + 1) == _ext_len(ll2)):
                seqs[i][2] -= 1
                seqs[i + 1][0] += 1
                need -= 1
            else:
                break
        if need == 0:
            break
    return need


def _compress(data: bytes, dictionary: bytes = b"") -> bytes:
    import lz4.block as lzb
    kw = {"store_size": False}
    if dictionary:
        kw["dict"] = dictionary
    try:
        return lzb.compress(data, mode="high_compression", compression=12,
                            **kw)
    except TypeError:  # an lz4 build without HC + dict
        return lzb.compress(data, **kw)


def _whole(body: bytes, target: int) -> bytes | None:
    start = _compress(body)
    if len(start) > target:
        return None
    out, seqs = decode_block(start, len(body))
    if out != body:
        return None
    lim = len(seqs) - 1 - _PROTECT_TAIL
    if _grow(seqs, target - len(start), 0, lim):
        return None
    return _serialize(seqs, body)


def _window(stored_seqs: list[list[int]], body: bytes, target: int,
            e0: int, e1: int) -> bytes | None:
    """Re-encode the stored sequences around ``body[e0:e1]`` only."""
    import lz4.block as lzb
    pos = [0]
    for ll, _o, ml in stored_seqs:
        pos.append(pos[-1] + ll + ml)
    n = len(stored_seqs)
    k = 2
    i0 = max(0, bisect.bisect_right(pos, e0) - 1 - k)
    i1 = min(n - 1, bisect.bisect_right(pos, e1 - 1) - 1 + k)
    for _attempt in range(_MAX_WINDOW_ATTEMPTS):
        p0, p1 = pos[i0], pos[i1 + 1]
        to_end = i1 >= n - 2
        if to_end:
            i1 = n - 1
            p1 = pos[n]
        win = body[p0:p1]
        dic = body[max(0, p0 - _DICT_SIZE):p0]
        try:
            wblob = _compress(win, dic)
            _out, wseqs = decode_block(wblob, len(win), prefix=dic)
        except LZ4Error:
            return None
        if to_end:
            comb = [list(s) for s in stored_seqs[:i0]] + wseqs
            hi = (len(comb) - 1 - _PROTECT_TAIL
                  if len(wseqs) > _PROTECT_TAIL + 2 else len(comb) - 2)
        else:
            nxt = list(stored_seqs[i1 + 1])
            nxt[0] += wseqs[-1][0]
            comb = ([list(s) for s in stored_seqs[:i0]] + wseqs[:-1] + [nxt]
                    + [list(s) for s in stored_seqs[i1 + 2:]])
            hi = i0 + len(wseqs) - 1
        need = target - _total_size(comb)
        if need >= 0 and not _grow(comb, need, i0, hi):
            blob = _serialize(comb, body)
            try:
                dec = lzb.decompress(blob, uncompressed_size=len(body))
            except Exception:  # noqa: BLE001 - any decoder refusal: widen
                dec = None
            if dec == body:
                return blob
            if dec is not None and len(dec) == len(body):
                # A later stored match copies changed bytes: widen the
                # window to cover the first byte that came out wrong.
                q = next(j for j in range(len(body)) if dec[j] != body[j])
                qi = bisect.bisect_right(pos, q) - 1
                i1 = min(n - 1, max(i1, qi) + k)
                continue
        k *= 2
        i0 = max(0, i0 - k)
        i1 = min(n - 1, i1 + k)
    return None


def verify_block(blob: bytes, body: bytes) -> None:
    """Raise :class:`NotEncodable` unless both decoders give ``body``."""
    import lz4.block as lzb
    try:
        strict, _seqs = decode_block(blob, len(body))
    except LZ4Error as e:
        raise NotEncodable(f"strict decoder refused the block: {e}") from e
    if strict != body:
        raise NotEncodable("strict decoder gave different bytes")
    try:
        lib = lzb.decompress(blob, uncompressed_size=len(body))
    except Exception as e:
        raise NotEncodable(f"python-lz4 refused the block: {e}") from e
    if lib != body:
        raise NotEncodable("python-lz4 gave different bytes")


def encode_exact(body: bytes, target: int,
                 stored_blob: bytes | None = None) -> bytes:
    """Return a raw LZ4 block of exactly ``target`` bytes that decodes to
    ``body``, checked by two decoders.

    ``stored_blob`` is the block the entry holds now. When it decodes to
    a body of the same length, the window method is tried first, so the
    result differs from it only near the bytes that changed; a body equal
    to the stored one returns the stored block itself.
    """
    body = bytes(body)
    if target <= 0 or not body:
        raise NotEncodable("an empty body or target can't be encoded")
    blob = None
    if stored_blob is not None:
        try:
            old, seqs = decode_block(stored_blob, len(body))
        except LZ4Error:
            old, seqs = None, None
        if old is not None and len(stored_blob) == target:
            if old == body:
                blob = bytes(stored_blob)
            else:
                e0 = next(i for i in range(len(body)) if old[i] != body[i])
                e1 = next(i for i in range(len(body) - 1, -1, -1)
                          if old[i] != body[i]) + 1
                blob = _window(seqs, body, target, e0, e1)
    if blob is None:
        blob = _whole(body, target)
    if blob is None:
        raise NotEncodable(
            f"no LZ4 encoding of {len(body):,} bytes fits exactly "
            f"{target:,} bytes")
    if len(blob) != target:
        raise NotEncodable(
            f"encoder produced {len(blob):,} bytes, needed {target:,}")
    verify_block(blob, body)
    return blob
