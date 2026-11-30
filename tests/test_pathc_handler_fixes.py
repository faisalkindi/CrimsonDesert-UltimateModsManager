"""Regression tests for pathc_handler.py bugs verified against game 2.06.

All fixtures are small synthetic in-memory / tmp_path payloads; none read the
game install.
"""
from __future__ import annotations

import struct
from pathlib import Path

from cdumm.archive.pathc_handler import (
    PathcCollisionEntry,
    PathcFile,
    PathcHeader,
    PathcMapEntry,
    get_path_hash,
    read_pathc,
    serialize_pathc,
    update_entry,
)

# Real 32-bit hashlittle(..., 0x000C5EDE) collision pairs from 2.06 meta/0.pathc:
_COLL_A1 = "/ui/texture/icon/itemicon_prefab_gimmick_ship_bowdeco_0004.dds"
_COLL_A2 = "/leveldata/rootlevel/sectorlevel/proxylod/sector_-50_-8_3.dds"

_COLL_B1 = "/ui/texture/icon/itemicon_kebail_leather_armor_iii.dds"
_COLL_B2 = "/ui/texture/image/questimage/cd_questimage_quest_node_her_bluemontmanor_rupert_boss.dds"


def _make_collision_pathc() -> PathcFile:
    """Build a minimal synthetic PATHC containing two collision buckets."""
    h_a = get_path_hash(_COLL_A1)
    assert h_a == get_path_hash(_COLL_A2)
    h_b = get_path_hash(_COLL_B1)
    assert h_b == get_path_hash(_COLL_B2)
    assert h_a < h_b

    rec0 = b"DDS " + struct.pack("<I", 124) + bytes(140)
    rec1 = b"DDS " + struct.pack("<I", 124) + b"\x01" + bytes(139)
    rec2 = b"DDS " + struct.pack("<I", 124) + b"\x02" + bytes(139)

    # Collision selectors pack (end << 24) | (start << 16) | 0xFFFF
    sel_a = (2 << 24) | (0 << 16) | 0xFFFF
    sel_b = (4 << 24) | (2 << 16) | 0xFFFF

    collisions = [
        PathcCollisionEntry(0, 0, 65536, 65536, 0, 0, _COLL_A1),
        PathcCollisionEntry(0, 1, 32768, 8192, 2048, 512, _COLL_A2),
        PathcCollisionEntry(0, 0, 65536, 65536, 0, 0, _COLL_B1),
        PathcCollisionEntry(0, 1, 131072, 131072, 0, 0, _COLL_B2),
    ]
    header = PathcHeader(0, 0, 148, 3, 2, len(collisions), 0)
    return PathcFile(
        header=header,
        dds_records=[rec0, rec1, rec2],
        key_hashes=[h_a, h_b],
        map_entries=[
            PathcMapEntry(sel_a, 0, 0, 0, 0),
            PathcMapEntry(sel_b, 0, 0, 0, 0),
        ],
        collision_entries=collisions,
    )


def test_update_entry_preserves_collision_bucket_and_sibling(tmp_path: Path) -> None:
    """Updating one path in a collision bucket must update only that collision
    entry and leave the bucket selector and sibling texture untouched."""
    pathc = _make_collision_pathc()
    orig_selector_a = pathc.map_entries[0].selector

    # Update _COLL_A1 with a new dds_index and m-values (mixed case + no leading /).
    update_entry(
        pathc,
        _COLL_A1.lstrip("/").upper(),
        dds_index=2,
        m=(1111, 2222, 3333, 4444),
    )

    # Bucket selector must still point to collision range [0, 2).
    assert pathc.map_entries[0].selector == orig_selector_a
    # Target collision entry updated:
    assert pathc.collision_entries[0].dds_index == 2
    assert (
        pathc.collision_entries[0].m1,
        pathc.collision_entries[0].m2,
        pathc.collision_entries[0].m3,
        pathc.collision_entries[0].m4,
    ) == (1111, 2222, 3333, 4444)
    # Sibling collision entry untouched:
    assert pathc.collision_entries[1].path == _COLL_A2
    assert pathc.collision_entries[1].dds_index == 1
    assert (
        pathc.collision_entries[1].m1,
        pathc.collision_entries[1].m2,
        pathc.collision_entries[1].m3,
        pathc.collision_entries[1].m4,
    ) == (32768, 8192, 2048, 512)

    # Round-trip through serialize_pathc / read_pathc stays intact.
    out = tmp_path / "0.pathc"
    out.write_bytes(serialize_pathc(pathc))
    rt = read_pathc(out)
    assert rt.map_entries[0].selector == orig_selector_a
    assert rt.collision_entries[0].dds_index == 2
    assert rt.collision_entries[1].dds_index == 1
    assert rt.collision_entries[1].path == _COLL_A2


def test_update_entry_appends_new_path_to_collision_bucket_and_shifts_later_buckets(
    monkeypatch,
) -> None:
    """If a new path collides with an existing collision bucket, insert it into
    that bucket and shift all following buckets' [start, end) ranges by +1."""
    pathc = _make_collision_pathc()
    h_a = pathc.key_hashes[0]

    # Force a synthetic third path to hash into bucket A.
    monkeypatch.setattr(
        "cdumm.archive.pathc_handler.get_path_hash",
        lambda _p: h_a,
    )
    update_entry(pathc, "mod/new_colliding_tex.dds", dds_index=2, m=(0, 0, 0, 0))

    # Bucket A grew from [0, 2) to [0, 3); Bucket B shifted from [2, 4) to [3, 5).
    assert pathc.map_entries[0].selector == ((3 << 24) | (0 << 16) | 0xFFFF)
    assert pathc.map_entries[1].selector == ((5 << 24) | (3 << 16) | 0xFFFF)
    assert len(pathc.collision_entries) == 5
    assert pathc.collision_entries[2].path == "/mod/new_colliding_tex.dds"
    assert pathc.collision_entries[2].dds_index == 2
    assert pathc.collision_entries[3].path == _COLL_B1
    assert pathc.collision_entries[4].path == _COLL_B2
