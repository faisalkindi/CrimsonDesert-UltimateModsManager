"""A whole game 2.06+ table a mod ships, as Format 3 intents.

NPC Wardrobe Unlocked ships partprefabdyeslotinfo whole: the 1,703
records of game 2.07.03's table byte for byte, then 872 new ones. Since
game 2.06 CDUMM writes a table only through its Format 3 engine, so the
shipped pair was left out, and with it every dye slot of the mod's 945
items. ``shipped_table_207.translate`` turns such a pair into intents
against the installed game's table; the engine builds exactly the
shipped records from them.

The synthetic tests use game 2.06.1's pinned formationinfo
(``tests/fixtures/vanilla_b27031466``); the game tests need a 2.07.0x
install (CDUMM_GAME_DIR, read only; a macOS copy may be given as the
folder that holds ``packages``).
"""
from __future__ import annotations

import json
import os
import zlib
from pathlib import Path

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.shipped_table_207 import translate
from cdumm.engine.table_lazy_206 import open_lazy

FX = Path(__file__).resolve().parent / "fixtures" / "vanilla_b27031466"
GAME = "game 2.06.1"


def _fx(name: str) -> bytes:
    return zlib.decompress((FX / f"{name}.zlib").read_bytes())


@pytest.fixture(scope="module")
def vanilla() -> tuple[bytes, bytes]:
    return _fx("formationinfo.pabgb"), _fx("formationinfo.pabgh")


def _table(vanilla) -> C.Table:
    lz, why = open_lazy("formationinfo", *vanilla)
    assert lz is not None, why
    return lz.table


def _ship(vanilla, edit) -> tuple[bytes, bytes]:
    """The fixture table with ``edit(table)`` done to it, as a mod would
    ship it whole."""
    t = _table(vanilla)
    edit(t)
    return C.encode_table(t)


def _its(intents: list[dict]) -> list:
    return _parse_intents_block(json.loads(json.dumps(intents)))


def _built(vanilla, shipped) -> E.TableResult:
    its = _its(shipped.intents)
    _val, res = E.dry_run(shipped.target, *vanilla, its, game=GAME)
    return res


def _records(body: bytes, header: bytes, t: C.Table) -> dict:
    f = C.frame_table(body, header, t.fields, t.frame.key_size)
    ks = t.frame.key_size + 4
    return {r.key: (r.name, body[r.span[0] + ks:r.span[0] + r.span[1]])
            for r in f.records}


def test_the_game_table_itself_needs_nothing(vanilla):
    s = translate("formationinfo", *vanilla, *vanilla, game=GAME)
    assert s.why is None and s.intents == [] and s.refused == []
    assert s.same == len(_table(vanilla).records) == 124


def test_appended_changed_and_removed_records_build_the_shipped_table(
        vanilla):
    t0 = _table(vanilla)
    keys = [r.key for r in t0.records]
    changed, gone, last = keys[3], keys[10], keys[-1]

    def edit(t):
        t.set_value(changed, "_absoluteOffset", 1)
        tr = t.tree(keys[5])
        C.list_remove(tr, "_memberDataList", 0)
        t.delete_record(gone)
        src = t.tree(keys[7]).encode()
        t.add_record(9_000_001, "Formation_Shipped_A", src)
        rec = t.add_record(9_000_002, "Formation_Shipped_B", src)
        C.set_value(rec.tree, "_absoluteOffset", 1)

    body, header = _ship(vanilla, edit)
    s = translate("formationinfo", *vanilla, body, header, game=GAME)
    assert s.why is None and s.refused == []
    assert (s.same, s.changed, s.added, s.removed) == (121, 2, 2, 1)
    ops = [i["op"] for i in s.intents]
    assert ops.count("delete_record") == 1 and ops.count("new_record") == 2
    # each added record is copied from the one before it in the shipped
    # body, so it lands where the mod put it
    news = [i for i in s.intents if i["op"] == "new_record"]
    assert [c["source_key"] for c in news] == [last, 9_000_001]
    assert s.identical
    res = _built(vanilla, s)
    assert (res.new_body, res.new_header) == (body, header)
    assert "121 record(s) the same as game 2.06.1's" in s.summary(GAME)


def test_a_renamed_record_is_refused_and_the_rest_still_written(vanilla):
    t0 = _table(vanilla)
    k = t0.records[2].key

    def edit(t):
        t.record(k).name = b"Formation_Renamed"
        t.add_record(9_000_003, "Formation_New", t.tree(k).encode())

    body, header = _ship(vanilla, edit)
    s = translate("formationinfo", *vanilla, body, header, game=GAME)
    assert len(s.refused) == 1 and f"record {k} " in s.refused[0]
    assert "can't rename a record" in s.refused[0]
    assert s.added == 1 and s.changed == 0
    got = _records(_built(vanilla, s).new_body,
                   _built(vanilla, s).new_header, t0)
    assert got[9_000_003][0] == b"Formation_New"
    assert got[k][0] == t0.record(k).name


def test_a_table_made_for_another_build_is_refused(vanilla):
    body, header = vanilla
    # one byte short: the last record no longer reads with the layout
    s = translate("formationinfo", *vanilla, body[:-1], header, game=GAME)
    assert s.intents == [] and s.why
    assert "another game build" in s.why or "doesn't read" in s.why


def test_a_table_the_game_policy_doesnt_list_is_refused(vanilla):
    s = translate("notatable", *vanilla, *vanilla, game=GAME)
    assert s.intents == [] and "can't be written" in s.why


# ── a game 2.07.0x install (CDUMM_GAME_DIR) ──────────────────────────────


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    if not raw:
        return None
    game = Path(raw)
    for root in (game, game / "packages", game / "Contents" / "packages"):
        try:
            paver = (root / "meta" / "0.paver").read_bytes()
        except OSError:
            continue
        return root if paver[:4] == b"\x02\x00\x07\x00" else None
    return None


GAME207 = _game_root()
needs_207 = pytest.mark.skipif(
    GAME207 is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")


@needs_207
def test_npc_wardrobe_shape_on_partprefabdyeslotinfo():
    """The shape NPC Wardrobe Unlocked ships: every record of the game's
    partprefabdyeslotinfo, then new records for other meshes. On 2.07.03
    the table is listed (1,703 records, 3 fields) and the 872 records
    that mod adds build back byte for byte; here 40 new records are made
    from the game's own (a mesh path and sub-mesh names of their own)."""
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        _find_pamt_entry,
    )
    p = "gamedata/binarystaticinfo__/bin/partprefabdyeslotinfo.staticinfobody"
    vb = _extract_from_paz(_find_pamt_entry(p, GAME207))
    vh = _extract_from_paz(_find_pamt_entry(header_path_for(p), GAME207))
    lz, why = open_lazy("partprefabdyeslotinfo", vb, vh)
    assert lz is not None, why
    t = lz.table
    assert len(t.records) == 1703
    assert [n for n, _d in t.fields] == [
        "_isBlocked", "_subMeshList", "_meshFileName"]
    srcs = [r.key for r in t.records[::42]][:40]
    for i, k in enumerate(srcs):
        name = f"cd_test_mesh_{i:04d}"
        rec = t.add_record(4_000_000_000 + i, name, t.tree(k).encode())
        C.set_value(rec.tree, "_meshFileName",
                    f"character/model/test/{name}.pac".encode())
        for sub in rec.tree.child("_subMeshList").children:
            C.set_node(sub.children[0], name.encode())
    body, header = C.encode_table(t)
    s = translate("partprefabdyeslotinfo", vb, vh, body, header,
                  game="game 2.07.03")
    assert s.why is None and s.refused == []
    assert (s.same, s.added, s.changed, s.removed) == (1703, 40, 0, 0)
    assert s.identical
