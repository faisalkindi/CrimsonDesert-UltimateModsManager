"""New item uses on a real game 2.07.0x.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only).
"""
from __future__ import annotations

import collections
import struct

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.table_lazy_206 import open_lazy

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

#: a necklace's item use, in a group
NECKLACE_USE = 1010084


def opened(stem: str):
    lz, why = open_lazy(stem, *table(stem))
    assert lz is not None, why
    return lz


def build(stem: str, *mods, **kw) -> E.TableResult:
    return E.build_table_207(f"{stem}.pabgb", *table(stem), batch(*mods),
                             game="game 2.07.03", **kw)


def after(lz, res) -> C.Table:
    assert not res.refused, res.refused
    return C.frame_table(res.new_body, res.new_header, lz.table.fields,
                         lz.table.frame.key_size, table=res.stem)


def clone(src: int, new: int, **patches) -> dict:
    return {"op": "clone_record", "source_key": src, "new_key": new,
            "patches": [{"path": "string_key", "new": f"My_{new}"}, *(
                {"path": p, "new": v} for p, v in patches.items())]}


def use(t, key: int) -> bytes:
    return C.to_py(t.tree(key))["_itemUseInfoData"]["value"]["m0"]


def test_the_group_is_shared_by_uses_of_one_kind():
    lz = opened("itemuseinfo")
    got = collections.Counter(
        struct.unpack_from("<I", use(lz, r.key), 14)[0]
        for r in lz.table.records)
    assert got.most_common(1)[0][0] == 0
    assert len(got) == 8


def test_a_new_item_use_in_no_group():
    lz = opened("itemuseinfo")
    old = use(lz, NECKLACE_USE)
    assert old[14:] != bytes(4)
    res = build("itemuseinfo", [clone(NECKLACE_USE, 1960001,
                                      **{"base.group_id": 0})])
    assert use(after(lz, res), 1960001) == old[:14] + bytes(4)
    assert not any("base.group_id" in n for n in res.notes), res.notes


def test_a_group_of_the_mods_own_is_refused():
    res = build("itemuseinfo", [clone(NECKLACE_USE, 1960001,
                                      **{"base.group_id": 5})])
    assert "group_id can only be one of 0, 41248863, " in \
        res.refused[0][1]


def test_every_group_of_the_games_own_is_taken():
    lz = opened("itemuseinfo")
    groups = sorted({struct.unpack_from("<I", use(lz, r.key), 14)[0]
                     for r in lz.table.records})
    old = use(lz, NECKLACE_USE)
    res = build("itemuseinfo", [
        clone(NECKLACE_USE, 1960001 + i, **{"base.group_id": g})
        for i, g in enumerate(groups)])
    t = after(lz, res)
    for i, g in enumerate(groups):
        assert use(t, 1960001 + i) == old[:14] + struct.pack("<I", g)
    # five of them are the equipment types of those names
    types = opened("equiptypeinfo")
    assert {types.entry_name(g) for g in groups if types.table.has(g)} == {
        "Necklace", "Earring", "Ring", "Helm", "BackPack"}
