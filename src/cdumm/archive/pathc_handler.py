"""PATHC format handler for Crimson Desert texture mods.

Reads and writes meta/0.pathc — the game's texture path index that maps
virtual asset paths (hashed) to DDS template records.

Format:
    Header (7 uint32): unknowns, dds_record_size, dds_record_count,
                        hash_count, collision_path_count, collision_blob_size
    DDS records table (fixed-size records starting with "DDS " magic)
    Hash table (sorted uint32 array for binary search)
    Map entries (20 bytes each: selector + 4 metadata fields)
    Collision entries (24 bytes each) + collision blob (null-terminated strings)

Based on reference tools by 993499094 (NexusMods).
"""

from __future__ import annotations

import bisect
import io
import struct
from dataclasses import dataclass
from pathlib import Path

from cdumm.archive.hashlittle import hashlittle

HASH_INITVAL = 0x000C5EDE

# Block compression sizes by DDS FourCC
_BC_BLOCK_BYTES_BY_FOURCC = {
    b"DXT1": 8, b"ATI1": 8, b"BC4U": 8, b"BC4S": 8,
    b"DXT3": 16, b"DXT5": 16, b"ATI2": 16, b"BC5U": 16, b"BC5S": 16,
}
# Block compression sizes by DXGI format ID
_BC_BLOCK_BYTES_BY_DXGI = {
    70: 8, 71: 8, 72: 8, 73: 16, 74: 16, 75: 16, 76: 16, 77: 16, 78: 16,
    79: 8, 80: 8, 81: 8, 82: 16, 83: 16, 84: 16, 94: 16, 95: 16, 96: 16,
    97: 16, 98: 16, 99: 16,
}
_DXGI_BITS_PER_PIXEL = {
    2: 128, 3: 128, 4: 128,   # R32G32B32A32_*
    10: 64, 11: 64, 12: 64, 13: 64, 14: 64,  # R16G16B16A16_*
    16: 64, 17: 64, 18: 64,   # R32G32_*
    24: 32, 28: 32, 29: 32, 30: 32, 31: 32, 32: 32,
    34: 32, 35: 32, 36: 32, 37: 32, 38: 32,  # R16G16_*
    41: 32, 42: 32, 43: 32,   # R32_*
    49: 16, 50: 16, 51: 16, 52: 16,  # R8G8_*
    54: 16, 56: 16, 57: 16, 58: 16, 59: 16,  # R16_*
    61: 8, 62: 8, 63: 8, 64: 8, 65: 8,       # R8_* / A8_*
    87: 32, 88: 32, 91: 32,   # B8G8R8A8_*
}
# Legacy D3DFMT numeric FourCCs (used by uncompressed 16/32-bit float/int DDS)
_D3DFMT_BITS_PER_PIXEL = {
    36: 64,   # D3DFMT_A16B16G16R16
    110: 64,  # D3DFMT_Q16W16V16U16
    111: 16,  # D3DFMT_R16F
    112: 32,  # D3DFMT_G16R16F
    113: 64,  # D3DFMT_A16B16G16R16F
    114: 32,  # D3DFMT_R32F
    115: 64,  # D3DFMT_G32R32F
    116: 128, # D3DFMT_A32B32G32R32F
}


@dataclass(slots=True)
class PathcHeader:
    unknown0: int
    unknown1: int
    dds_record_size: int
    dds_record_count: int
    hash_count: int
    collision_path_count: int
    collision_blob_size: int


@dataclass(slots=True)
class PathcMapEntry:
    selector: int
    m1: int
    m2: int
    m3: int
    m4: int


@dataclass(slots=True)
class PathcCollisionEntry:
    path_offset: int
    dds_index: int
    m1: int
    m2: int
    m3: int
    m4: int
    path: str = ""


@dataclass(slots=True)
class PathcFile:
    header: PathcHeader
    dds_records: list[bytes]
    key_hashes: list[int]
    map_entries: list[PathcMapEntry]
    collision_entries: list[PathcCollisionEntry]


def read_pathc(path: Path) -> PathcFile:
    """Parse a .pathc file into its component sections."""
    raw = path.read_bytes()
    if len(raw) < 0x1C:
        raise ValueError(f"{path} is too small to be a valid .pathc file.")

    header = PathcHeader(*struct.unpack_from("<7I", raw, 0))
    if header.dds_record_count > 0 and header.dds_record_size == 0:
        raise ValueError(f"{path} has dds_record_size=0 with {header.dds_record_count} record(s).")

    dds_table_off = 0x1C
    hash_table_off = dds_table_off + header.dds_record_size * header.dds_record_count
    map_table_off = hash_table_off + header.hash_count * 4
    collision_table_off = map_table_off + header.hash_count * 20
    collision_blob_off = collision_table_off + header.collision_path_count * 24
    collision_blob_end = collision_blob_off + header.collision_blob_size
    if collision_blob_end > len(raw):
        raise ValueError(
            f"{path} is truncated: header requires {collision_blob_end} bytes, "
            f"file has {len(raw)} bytes."
        )

    dds_records = []
    for i in range(header.dds_record_count):
        off = dds_table_off + i * header.dds_record_size
        dds_records.append(raw[off:off + header.dds_record_size])

    key_hashes = list(struct.unpack_from(f"<{header.hash_count}I", raw, hash_table_off))

    map_entries = []
    for i in range(header.hash_count):
        vals = struct.unpack_from("<IIIII", raw, map_table_off + i * 20)
        map_entries.append(PathcMapEntry(*vals))

    blob = raw[collision_blob_off:collision_blob_end]
    collision_entries = []
    for i in range(header.collision_path_count):
        poff, dds_idx, m1, m2, m3, m4 = struct.unpack_from(
            "<6I", raw, collision_table_off + i * 24)
        if poff >= len(blob):
            raise ValueError(
                f"{path} collision entry {i} path offset {poff} out of bounds "
                f"(blob size {len(blob)})."
            )
        end = blob.find(b"\x00", poff)
        if end == -1:
            raise ValueError(
                f"{path} collision entry {i} at offset {poff} is not NUL-terminated."
            )
        path_str = blob[poff:end].decode("utf-8", errors="replace")
        collision_entries.append(
            PathcCollisionEntry(poff, dds_idx, m1, m2, m3, m4, path_str))

    return PathcFile(header, dds_records, key_hashes, map_entries, collision_entries)


def serialize_pathc(pathc: PathcFile) -> bytes:
    """Serialize a PathcFile back to binary."""
    if len(pathc.key_hashes) != len(pathc.map_entries):
        raise ValueError(
            f"key_hashes ({len(pathc.key_hashes)}) != map_entries ({len(pathc.map_entries)})"
        )
    for i, rec in enumerate(pathc.dds_records):
        if len(rec) != pathc.header.dds_record_size:
            raise ValueError(
                f"dds_records[{i}] length {len(rec)} != dds_record_size "
                f"{pathc.header.dds_record_size}"
            )
    # Rebuild collision blob with fresh offsets
    collision_blob = bytearray()
    collision_rows = []
    for i, entry in enumerate(pathc.collision_entries):
        if "\x00" in entry.path:
            raise ValueError(f"collision_entries[{i}].path contains embedded NUL")
        path_bytes = entry.path.encode("utf-8") + b"\x00"
        poff = len(collision_blob)
        collision_blob.extend(path_bytes)
        collision_rows.append(struct.pack(
            "<6I", poff, entry.dds_index, entry.m1, entry.m2, entry.m3, entry.m4))

    pathc.header.dds_record_count = len(pathc.dds_records)
    pathc.header.hash_count = len(pathc.key_hashes)
    pathc.header.collision_path_count = len(pathc.collision_entries)
    pathc.header.collision_blob_size = len(collision_blob)

    out = io.BytesIO()
    out.write(struct.pack(
        "<7I",
        pathc.header.unknown0, pathc.header.unknown1,
        pathc.header.dds_record_size, pathc.header.dds_record_count,
        pathc.header.hash_count, pathc.header.collision_path_count,
        pathc.header.collision_blob_size))

    for rec in pathc.dds_records:
        out.write(rec)

    if pathc.key_hashes:
        out.write(struct.pack(f"<{len(pathc.key_hashes)}I", *pathc.key_hashes))

    for entry in pathc.map_entries:
        out.write(struct.pack("<IIIII",
                              entry.selector, entry.m1, entry.m2, entry.m3, entry.m4))

    for row in collision_rows:
        out.write(row)

    out.write(collision_blob)

    # PATHC's offset-4 field is NOT a self-hash. Vanilla meta/0.pathc ships
    # with 0x00000000 there, and JMM's SerializePathc (ModManager.cs:5200)
    # writes Unknown1 through as parsed. The "same pattern as PAPGT" stamp
    # this code used to do was the c6b0e39 regression that broke every
    # texture mod since v3.0.0 (RoninWoof, AvariceHnt, Caites reports).
    return out.getvalue()


def normalize_path(path_str: str) -> str:
    """Normalize a virtual path for hashing: forward slashes, leading /."""
    path = path_str.replace("\\", "/").strip().lstrip("/").strip("/")
    return "/" + path


def get_path_hash(path_str: str) -> int:
    """Hash a virtual path for PATHC lookup."""
    return hashlittle(normalize_path(path_str).lower().encode("utf-8"), HASH_INITVAL)


def get_dds_metadata(data: bytes) -> tuple[int, int, int, int]:
    """Extract PATHC m1..m4 size metadata from a DDS file header.

    For streamable 2D textures (caps2 == 0, depth <= 1, mips > 5,
    array_size <= 1), returns (mip0_size, mip1_size, mip2_size, mip3_size).

    For non-streamable textures (mips <= 5 such as single-mip UI icons,
    cubemaps, volumes, or texture arrays), the engine's DDS reader interprets
    m1 as stored_size and m2 as orig_size (not mip0/mip1), so an uncompressed
    DDS must report (total_bytes, total_bytes, 0, 0) rather than leaving
    m2 == 0.
    """
    if len(data) < 128 or data[:4] != b"DDS ":
        return (0, 0, 0, 0)

    _hsize, _flags, height, width, pitch, depth, raw_mips = struct.unpack_from(
        "<7I", data, 4
    )
    mips = min(max(1, raw_mips), 32)
    _pf_size, pf_flags, pf_fourcc, pf_rgb_bits = struct.unpack_from("<4I", data, 76)
    caps2 = struct.unpack_from("<I", data, 112)[0]
    fourcc = struct.pack("<I", pf_fourcc)

    dxgi = None
    array_size = 1
    if fourcc in (b"DX10", b"GLI1") and len(data) >= 148:
        dxgi, _dim, _misc, arr, _misc2 = struct.unpack_from("<5I", data, 128)
        array_size = max(1, arr)

    block_bytes = _BC_BLOCK_BYTES_BY_FOURCC.get(fourcc)
    if block_bytes is None and dxgi is not None:
        block_bytes = _BC_BLOCK_BYTES_BY_DXGI.get(dxgi)

    bpp = 0
    if block_bytes is None:
        if dxgi is not None:
            bpp = _DXGI_BITS_PER_PIXEL.get(dxgi, 0)
        if bpp == 0 and (pf_flags & 0x4):
            bpp = _D3DFMT_BITS_PER_PIXEL.get(pf_fourcc, 0)
        # DDPF_RGB (0x40), DDPF_LUMINANCE (0x20000), DDPF_ALPHA (0x2) and
        # DDPF_YUV (0x200) all carry the bit count in dwRGBBitCount. The
        # game's grayscale masks are L8/L16 (DDPF_LUMINANCE).
        if bpp == 0 and (pf_flags & (0x40 | 0x20000 | 0x2 | 0x200)):
            bpp = pf_rgb_bits

    def _slice_size(w: int, h: int, mip_idx: int) -> int:
        if block_bytes:
            return max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block_bytes
        if bpp > 0:
            return ((w * bpp + 7) // 8) * h
        if mip_idx == 0 and pitch > 0:
            # DDSD_PITCH (0x8) stores bytes per scanline, whereas DDSD_LINEARSIZE
            # (0x80000) stores the whole top-level surface size.
            if (_flags & 0x8) and not (_flags & 0x80000):
                return pitch * h
            return pitch
        return 0

    is_streamable_2d = (
        caps2 == 0 and depth <= 1 and raw_mips > 5 and array_size <= 1
    )
    if not is_streamable_2d:
        faces = 6 if (caps2 & 0x200) else 1
        curr_w, curr_h = max(1, width), max(1, height)
        curr_d = max(1, depth) if not (caps2 & 0x200) else 1
        total = 0
        for i in range(mips):
            total += _slice_size(curr_w, curr_h, i) * curr_d * faces * array_size
            curr_w = max(1, curr_w // 2)
            curr_h = max(1, curr_h // 2)
            curr_d = max(1, curr_d // 2)
        total &= 0xFFFFFFFF
        return (total, total, 0, 0)

    sizes = []
    curr_w, curr_h = max(1, width), max(1, height)
    for i in range(min(4, mips)):
        sizes.append(_slice_size(curr_w, curr_h, i) & 0xFFFFFFFF)
        curr_w, curr_h = max(1, curr_w // 2), max(1, curr_h // 2)

    while len(sizes) < 4:
        sizes.append(0)
    return tuple(sizes)


# Uncompressed DXGI formats the size check knows besides
# _DXGI_BITS_PER_PIXEL (kept separate so PATHC records stay as they are).
_DXGI_EXTRA_BITS_PER_PIXEL = {
    1: 128,                          # R32G32B32A32_TYPELESS
    6: 96, 7: 96, 8: 96,             # R32G32B32_*
    9: 64, 15: 64,                   # R16G16B16A16 / R32G32 TYPELESS
    19: 64, 20: 64, 21: 64, 22: 64,  # R32G8X24 / D32_FLOAT_S8X24
    23: 32, 25: 32, 26: 32, 27: 32,  # R10G10B10A2, R11G11B10, R8G8B8A8
    33: 32, 39: 32, 40: 32,          # R16G16 / R32 TYPELESS, D32_FLOAT
    44: 32, 45: 32, 46: 32, 47: 32,  # R24G8 / D24S8
    48: 16, 53: 16, 55: 16, 60: 8,   # R8G8 / R16 TYPELESS, D16, R8
    67: 32,                          # R9G9B9E5_SHAREDEXP
    85: 16, 86: 16,                  # B5G6R5, B5G5R5A1
    89: 32, 90: 32, 92: 32, 93: 32,  # B8G8R8A8 / B8G8R8X8 variants
    115: 16,                         # B4G4R4A4
}


def _dds_surface_layout(data: bytes) -> tuple[int, list[int], int] | None:
    """Return ``(header_size, mip_sizes, surfaces)`` for a DDS header.

    ``mip_sizes`` are the packed byte sizes of every mip of one surface
    (each holding all its volume slices); ``surfaces`` is the number of
    array slices times cube faces. ``None`` when the bytes are not a DDS
    or the pixel format cannot be sized (see :func:`dds_expected_size`).
    """
    if len(data) < 128 or data[:4] != b"DDS ":
        return None
    height, width = struct.unpack_from("<II", data, 12)
    depth, raw_mips = struct.unpack_from("<II", data, 24)
    mips = min(max(1, raw_mips), 32)
    pf_flags, pf_fourcc, pf_rgb_bits = struct.unpack_from("<3I", data, 80)
    caps2 = struct.unpack_from("<I", data, 112)[0]
    fourcc = data[84:88]

    is_dx10 = fourcc in (b"DX10", b"GLI1")
    if is_dx10 and len(data) < 148:
        return None
    header_size = 148 if is_dx10 else 128
    block_bytes = 0
    bpp = 0
    faces = 1
    arrays = 1
    volume = False
    if is_dx10:
        dxgi, dim, misc, arr = struct.unpack_from("<4I", data, 128)
        block_bytes = _BC_BLOCK_BYTES_BY_DXGI.get(dxgi, 0)
        if not block_bytes:
            bpp = (_DXGI_BITS_PER_PIXEL.get(dxgi)
                   or _DXGI_EXTRA_BITS_PER_PIXEL.get(dxgi, 0))
        volume = dim == 4  # D3D10_RESOURCE_DIMENSION_TEXTURE3D
        if not volume:
            arrays = max(1, arr)
            if misc & 0x4:  # D3D11_RESOURCE_MISC_TEXTURECUBE
                faces = 6
    else:
        if pf_flags & 0x4:  # DDPF_FOURCC
            block_bytes = _BC_BLOCK_BYTES_BY_FOURCC.get(fourcc, 0)
            if not block_bytes:
                bpp = _D3DFMT_BITS_PER_PIXEL.get(pf_fourcc, 0)
        elif pf_flags & (0x40 | 0x20000 | 0x2):
            # DDPF_RGB / DDPF_LUMINANCE / DDPF_ALPHA: dwRGBBitCount.
            bpp = pf_rgb_bits if pf_rgb_bits % 8 == 0 else 0
        if caps2 & 0x200:  # DDSCAPS2_CUBEMAP
            faces = (caps2 & 0xFC00).bit_count() or 6
        volume = bool(caps2 & 0x200000)  # DDSCAPS2_VOLUME
    if not block_bytes and not bpp:
        return None

    w, h = max(1, width), max(1, height)
    d = max(1, depth) if volume else 1
    mip_sizes: list[int] = []
    for _ in range(mips):
        if block_bytes:
            size = max(1, (w + 3) // 4) * max(1, (h + 3) // 4) * block_bytes
        else:
            size = ((w * bpp + 7) // 8) * h
        mip_sizes.append(size * d)
        w, h, d = max(1, w // 2), max(1, h // 2), max(1, d // 2)
    return header_size, mip_sizes, faces * arrays


def dds_expected_size(data: bytes) -> int | None:
    """Return the smallest size a DDS file can have and still hold every
    byte its header describes: the header (128, or 148 with a DX10/GLI1
    extension) plus every mip of every array slice, cube face and volume
    slice. Rows are packed (no pitch padding), as the DDS format stores them.

    Returns ``None`` when the bytes are not a DDS or the pixel format is one
    this check cannot size (packed 2x1 formats such as YUY2/RGBG, unknown
    FourCCs/DXGI formats): the caller then cannot say the file is short.
    A volume depth is only counted for a volume texture (DDSCAPS2_VOLUME,
    or a DX10 TEXTURE3D), a partial cube map counts the faces it flags.
    """
    layout = _dds_surface_layout(data)
    if layout is None:
        return None
    header_size, mip_sizes, surfaces = layout
    return header_size + sum(mip_sizes) * surfaces


def dds_payload_min_size(
    data: bytes, m: tuple[int, int, int, int],
) -> int | None:
    """Return the smallest size a Pearl Abyss payload (a DDS whose
    ``dwReserved1[0..3]`` holds the sizes ``m``, not all zero) can have.

    In the game's own payloads ``m[k]`` is the stored (maybe LZ4) size of
    mip ``k`` for the first ``min(4, mips)`` mips and every later byte is
    stored plain, so the payload is the plain size minus those mips plus
    ``m``: that held for 240,533 of the 240,535 type-1 DDS entries of the
    game's 2.07 install, and the other two store the whole surface plain under
    ``m1 == m2 == plain size - header``. Past one surface (arrays, cube
    maps) only the first surface's ``m`` is counted, and sizes no layout
    explains only require the header and the first chunk ``m1``.
    """
    if m == (0, 0, 0, 0) or len(data) < 128 or data[:4] != b"DDS ":
        return None
    layout = _dds_surface_layout(data)
    header_size = 148 if data[84:88] in (b"DX10", b"GLI1") else 128
    if layout is None:
        return header_size + m[0]
    header_size, mip_sizes, surfaces = layout
    plain = header_size + sum(mip_sizes) * surfaces
    n = min(4, len(mip_sizes))
    if m[0] == m[1] == plain - header_size:
        return plain
    if all(m[k] <= mip_sizes[k] for k in range(n)):
        if surfaces == 1:
            return plain - sum(mip_sizes[:n]) + sum(m[:n])
        return header_size + sum(m[:n])
    return header_size + m[0]


def dds_truncation_reason(
    data: bytes, m: tuple[int, int, int, int] = (0, 0, 0, 0),
) -> str | None:
    """Return why ``data`` is a DDS shorter than its own header describes,
    or ``None`` when it is long enough (longer is fine: some tools pad) or
    cannot be sized (see :func:`dds_expected_size`).

    ``m`` is the Pearl Abyss sizes the caller reads the texture with
    (``dwReserved1[0..3]`` when they are plausible): all zero means a plain
    DDS, anything else a payload sized by :func:`dds_payload_min_size`.
    """
    if m == (0, 0, 0, 0):
        need = dds_expected_size(data)
        what = ("header + every mip of every array slice and cube face")
    else:
        need = dds_payload_min_size(data, m)
        what = (f"header + every mip, with the Pearl Abyss sizes "
                f"{m[0]}/{m[1]}/{m[2]}/{m[3]} it carries")
    if need is None or len(data) >= need:
        return None
    return (
        f"truncated texture: the file holds {len(data)} bytes but its DDS "
        f"header describes {need} ({what}), so the game would read past "
        f"its end")


def create_dds_record_from_bytes(
    data: bytes, record_size: int, source_name: str = "<bytes>",
) -> bytes:
    """Create a normalized DDS template record from raw DDS bytes.

    Copies only the real header bytes (148 for DX10/GLI1, 128 for standard
    DDS, zero-padding any remaining tail) and clears ``dwReserved1[0..10]``
    (``[0x20:0x4C]``) so pixel bytes, encoder tags, and per-texture PA sizes
    never pollute template deduplication.
    """
    if not data.startswith(b"DDS "):
        raise ValueError(f"Not a valid DDS file: {source_name}")
    # A valid DDS file must include the magic + 124-byte DDS_HEADER =
    # 128 bytes minimum. Truncated DDS bodies would otherwise emit a
    # zero-padded record that dedupes against unrelated zeroed records
    # from other malformed DDS files via add_dds_file's content-hash
    # match, corrupting their PATHC entries. Round 8 audit catch (F2.1).
    if len(data) < 128:
        raise ValueError(
            f"DDS file too small ({len(data)} bytes, need >= 128 for "
            f"the standard header): {source_name}"
        )
    fourcc = data[84:88]
    header_size = 148 if fourcc in (b"DX10", b"GLI1") else 128
    if header_size == 148 and len(data) < 148:
        raise ValueError(
            f"Extended DX10/GLI1 DDS file too small ({len(data)} bytes, "
            f"need >= 148): {source_name}"
        )
    record = bytearray(record_size)
    to_copy = min(len(data), header_size, record_size)
    record[:to_copy] = data[:to_copy]
    # Clear dwReserved1[0..10] (file offsets 0x20..0x4B). Vanilla PATHC
    # templates always store zeros here (TextureHeaderCollection::find overlays
    # per-texture m1..m4 into 0x20..0x2F at lookup time); leaving encoder tags
    # (e.g. NVTT) or PA mip sizes in the template breaks deduplication.
    res_end = min(0x4C, record_size)
    if res_end > 0x20:
        record[0x20:res_end] = bytes(res_end - 0x20)
    return bytes(record)


def create_dds_record(dds_path: Path, record_size: int) -> bytes:
    """Create a DDS template record from a DDS file."""
    return create_dds_record_from_bytes(
        dds_path.read_bytes(), record_size, str(dds_path),
    )


def update_entry(pathc: PathcFile, virtual_path: str, dds_index: int,
                 m: tuple[int, int, int, int] = (0, 0, 0, 0)) -> None:
    """Add or update a hash table entry for a virtual path.

    Preserves collision buckets (selector low 16 bits == 0xFFFF): updates the
    matching PathcCollisionEntry in place or inserts into the bucket and shifts
    later buckets' [start, end) ranges by +1 instead of clobbering the selector
    and breaking the sibling texture sharing that 32-bit hash.
    """
    if not (0 <= dds_index < 0xFFFF):
        raise ValueError(
            f"dds_index {dds_index} out of range (must be 0..65534; 0xFFFF is "
            f"reserved for the collision-bucket sentinel)"
        )
    target_hash = get_path_hash(virtual_path)
    idx = bisect.bisect_left(pathc.key_hashes, target_hash)

    selector = 0xFFFF0000 | dds_index

    if idx < len(pathc.key_hashes) and pathc.key_hashes[idx] == target_hash:
        entry = pathc.map_entries[idx]
        if (entry.selector & 0xFFFF) == 0xFFFF:
            norm_path = normalize_path(virtual_path).lower()
            coll_start = (entry.selector >> 16) & 0xFF
            coll_end = (entry.selector >> 24) & 0xFF
            for ci in range(coll_start, min(coll_end, len(pathc.collision_entries))):
                ce = pathc.collision_entries[ci]
                if normalize_path(ce.path).lower() == norm_path:
                    ce.dds_index = dds_index & 0xFFFF
                    ce.m1 = m[0]
                    ce.m2 = m[1]
                    ce.m3 = m[2]
                    ce.m4 = m[3]
                    return
            # New path colliding with an existing collision bucket: insert at
            # coll_end and bump every following bucket's [start, end) by +1.
            if len(pathc.collision_entries) >= 255:
                raise ValueError(
                    "PATHC collision table is full (max 255 entries for 8-bit "
                    "selector bounds)"
                )
            insert_at = min(coll_end, len(pathc.collision_entries))
            pathc.collision_entries.insert(
                insert_at,
                PathcCollisionEntry(
                    0, dds_index & 0xFFFF, m[0], m[1], m[2], m[3], norm_path
                ),
            )
            entry.selector = ((insert_at + 1) << 24) | (coll_start << 16) | 0xFFFF
            for other_idx, other in enumerate(pathc.map_entries):
                if other_idx == idx or (other.selector & 0xFFFF) != 0xFFFF:
                    continue
                o_start = (other.selector >> 16) & 0xFF
                o_end = (other.selector >> 24) & 0xFF
                if o_start >= insert_at:
                    other.selector = (
                        ((o_end + 1) << 24) | ((o_start + 1) << 16) | 0xFFFF
                    )
            return

        # Update existing normal entry
        entry.selector = selector
        entry.m1 = m[0]
        entry.m2 = m[1]
        entry.m3 = m[2]
        entry.m4 = m[3]
    else:
        # Insert new entry at sorted position
        pathc.key_hashes.insert(idx, target_hash)
        pathc.map_entries.insert(idx, PathcMapEntry(selector, *m))


def add_dds_file(pathc: PathcFile, dds_path: Path, virtual_path: str) -> int:
    """Add a single DDS file to the PATHC index.

    Creates or deduplicates the DDS record, computes metadata,
    and updates the hash table entry.

    Returns the DDS record index used.
    """
    dds_data = dds_path.read_bytes()
    dds_rec = create_dds_record_from_bytes(
        dds_data, pathc.header.dds_record_size, str(dds_path),
    )
    m = get_dds_metadata(dds_data)

    # Deduplicate: reuse existing record if identical
    try:
        dds_idx = pathc.dds_records.index(dds_rec)
    except ValueError:
        if len(pathc.dds_records) >= 0xFFFF:
            raise ValueError(
                "PATHC DDS template table reached the 65,535-entry 16-bit limit"
            ) from None
        pathc.dds_records.append(dds_rec)
        dds_idx = len(pathc.dds_records) - 1

    update_entry(pathc, virtual_path, dds_idx, m)
    return dds_idx


def add_folder_recursive(pathc: PathcFile, folder_path: Path) -> list[str]:
    """Add all .dds files from a folder to the PATHC index.

    Virtual paths are derived from relative paths within the folder.
    Returns list of virtual paths that were added.
    """
    added = []
    for dds_file in sorted(folder_path.rglob("*.dds")):
        rel = dds_file.relative_to(folder_path)
        vpath = "/" + rel.as_posix()
        try:
            add_dds_file(pathc, dds_file, vpath)
            added.append(vpath)
        except Exception:
            continue
    return added
