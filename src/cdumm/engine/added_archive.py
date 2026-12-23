"""Archives a mod adds to a game folder (``0008/1.paz`` beside ``0008/0.pamt``).

The mod's index lists the game's own files, stored in the game's archives,
and the files of the archive it adds. CDUMM never changes a game folder's
index, so an archive added there can't be used where it is. Every file in
it is the mod's though, so it installs like any other pack: as a folder of
its own, with an index that lists only its files (:func:`added_archive_index`).
"""
from __future__ import annotations

import struct


def added_archive_index(
    pamt_bytes: bytes, paz_index: int, paz_size: int,
) -> bytes | None:
    """The part of an index that lists archive ``paz_index``, as the index
    of a folder where that archive is ``0.paz``.

    The name trees and the extension table are kept whole: records refer
    to them by offset. None when the index lists no file in the archive.
    Raises ``ValueError`` when it can't be read.
    """
    from cdumm.archive.hashlittle import compute_pamt_hash
    from cdumm.engine.stale_archive import pamt_paz_table

    table = pamt_paz_table(pamt_bytes)
    try:
        names_start = pos = 16 + (len(table) * 12 - 4 if table else 0)
        for _tree in ("folders", "files"):
            pos += 4 + struct.unpack_from("<I", pamt_bytes, pos)[0]
        names_end = pos
        folder_count = struct.unpack_from("<I", pamt_bytes, pos)[0]
        pos += 4
        folders = [struct.unpack_from("<4I", pamt_bytes, pos + i * 16)
                   for i in range(folder_count)]
        pos += folder_count * 16
        file_count = struct.unpack_from("<I", pamt_bytes, pos)[0]
        pos += 4
        files = [struct.unpack_from("<5I", pamt_bytes, pos + i * 20)
                 for i in range(file_count)]
        pos += file_count * 20
    except struct.error as e:
        raise ValueError(f"PAMT truncated: {e}") from e

    kept_folders: list[tuple[int, ...]] = []
    kept_files: list[tuple[int, ...]] = []
    in_folder: set[int] = set()

    def _keep(indexes) -> int:
        before = len(kept_files)
        for i in indexes:
            *head, flags = files[i]
            if flags & 0xFFFF == paz_index:
                kept_files.append((*head, flags & ~0xFFFF))
        return len(kept_files) - before

    for name_hash, name_ref, first, count in folders:
        if first + count > file_count:
            raise ValueError("PAMT folder lists files past the end of the index")
        in_folder.update(range(first, first + count))
        new_first = len(kept_files)
        kept = _keep(range(first, first + count))
        if kept:
            kept_folders.append((name_hash, name_ref, new_first, kept))
    _keep(i for i in range(file_count) if i not in in_folder)
    if not kept_files:
        return None

    checksum = table[paz_index][0] if paz_index < len(table) else 0
    out = bytearray(pamt_bytes[:4])
    out += struct.pack("<I", 1) + pamt_bytes[8:16]
    out += struct.pack("<II", checksum, paz_size)
    out += pamt_bytes[names_start:names_end]
    out += struct.pack("<I", len(kept_folders))
    out += b"".join(struct.pack("<4I", *f) for f in kept_folders)
    out += struct.pack("<I", len(kept_files))
    out += b"".join(struct.pack("<5I", *f) for f in kept_files)
    out += pamt_bytes[pos:]
    struct.pack_into("<I", out, 0, compute_pamt_hash(bytes(out)))
    return bytes(out)
