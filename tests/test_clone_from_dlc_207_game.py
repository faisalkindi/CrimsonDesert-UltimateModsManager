"""``clone_record`` of an item only the DLC has, on a real game 2.07.0x.

Needs an install with dlc_01: set CDUMM_GAME_DIR to a game 2.07.0x folder
(read only).
"""
from __future__ import annotations

import pytest

from cdumm import i18n
from cdumm.engine import format3_207 as E
from cdumm.engine import table_codec_206 as C

from .test_format3_207_storeinfo_game import GAME
from .test_match_207_game import batch, build, built, lazies, replayed, table

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

ITEM = 1999001


@pytest.fixture(scope="module")
def tables():
    return lazies("iteminfo")


@pytest.fixture(scope="module")
def source(tables) -> int:
    """An item only the DLC has."""
    base, dlc = tables
    return next(r.key for r in dlc.table.records
                if not base.table.has(r.key))


def copy(source: int, **over) -> dict:
    return {"op": "clone_record", "source_key": source, "new_key": ITEM,
            "patches": [{"path": "string_key", "new": "Test_Item"},
                        {"path": "max_stack_count", "new": 77}], **over}


def alone(mod: list[dict], **kw) -> E.TableResult:
    return E.build_table_207("iteminfo.pabgb", *table("iteminfo"),
                             batch(mod), game="game 2.07.03", **kw)


def test_the_copy_goes_into_the_base_table(tables, source):
    res = build("iteminfo", [copy(source)])
    assert not res.refused, res.refused
    assert res.added == {ITEM}
    want = C.to_py(tables[1].tree(source))
    got = C.to_py(built("iteminfo", res).tree(ITEM))
    assert got.pop("_maxStackCount") == 77
    want.pop("_maxStackCount")
    assert got == want
    assert any("copies of a DLC's own, so they need that DLC "
               "(Test_Item: dlc_01)" in n for n in res.notes), res.notes
    # the DLC's own table stays as it is
    assert replayed("iteminfo", res)[1] == set()


def test_the_log_builds_it_again_without_the_dlc(source):
    res = build("iteminfo", [copy(source)])
    ops = [op for c in res.changes for op in c.get(E.OPS_KEY) or ()]
    again = E.build_table_207("iteminfo.pabgb", *table("iteminfo"), [
        E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                      E.intent_from_json(op["intent"])) for op in ops])
    assert not again.refused, again.refused
    assert (again.new_body, again.new_header) == (
        res.new_body, res.new_header)


def test_a_new_shop_row_or_group_can_name_it(source):
    """The item is in the base table, so what names it goes there too."""
    res = build("itemgroupinfo", [
        {"op": "list_union", "key": 18167, "field": "item_info_list",
         "new": [ITEM]}], failed={}, live_in=lambda t, k: k == ITEM,
        live_any=lambda k: k == ITEM, add_keys={ITEM})
    assert not res.refused, res.refused
    assert ITEM in [n.value for n in built("itemgroupinfo", res).tree(
        18167).child("_itemInfoList").children]


def test_without_the_dlc_it_says_what_is_missing(source):
    res = alone([copy(source)], dlc_copies=list)
    why = res.refused[0][1]
    assert f"no record has the source key {source}" in why
    assert "this mod needs that DLC" in why

    def broken():
        raise OSError("bad archive")
    why = alone([copy(source)], dlc_copies=broken).refused[0][1]
    assert "couldn't read the DLC's" in why


def test_a_record_that_is_nowhere(source):
    res = build("iteminfo", [copy(4000000001)])
    assert res.refused[0][1] == (
        "no record has the source key 4000000001, neither in game 2.07.03's "
        "own table nor in the installed DLC's")


def test_a_copy_needs_a_name_and_a_free_key(source):
    res = build("iteminfo", [copy(source, patches=[])])
    assert "has a name of its own" in res.refused[0][1]
    res = build("iteminfo", [copy(source, new_key=source)])
    assert "already in a DLC copy" in res.refused[0][1]


def test_a_copy_without_a_name_has_its_sources():
    """As a copy of the base table's own record does, where the names of a
    table aren't unique."""
    base, dlc = lazies("localstringinfo")
    src = next(r for r in dlc.table.records
               if r.name and not base.table.has(r.key))
    res = build("localstringinfo", [
        {"op": "clone_record", "source_key": src.key, "new_key": 77777,
         "patches": []}])
    assert not res.refused, res.refused
    assert built("localstringinfo", res).record(77777).name == src.name
    ops = [op for c in res.changes for op in c.get(E.OPS_KEY) or ()]
    again = E.build_table_207(
        "localstringinfo.pabgb", *table("localstringinfo"), [
            E.BatchIntent(op["mod_id"], op["mod_name"], op["seq"],
                          E.intent_from_json(op["intent"])) for op in ops])
    assert (again.new_body, again.new_header) == (
        res.new_body, res.new_header)


def test_a_table_only_the_dlc_has_doesnt_ask_for_the_dlc():
    from cdumm.engine.runtime_apply import dlc_only_pair
    pair = dlc_only_pair(GAME, "managementbuffinfo")
    if pair is None:
        pytest.skip("no dlc_01 in this install")
    res = E.build_table_207(
        "managementbuffinfo.pabgb", *pair, batch([copy(4000000)]),
        game="game 2.07.03", dlc_copies=list)
    assert res.refused[0][1] == "no record has the source key 4000000"


def test_a_mod_cant_give_the_record_itself(source):
    """The log's own key is no way in for bytes nobody checked."""
    res = alone([copy(source, dlc_record={"dlc": "dlc_01", "record": "00"})],
                dlc_copies=list)
    assert "needs that DLC" in res.refused[0][1]


@pytest.mark.parametrize("lang", sorted(
    p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json") if p.stem != "en"))
def test_the_player_reads_it_in_their_language(lang, source):
    texts = [
        alone([copy(source)], dlc_copies=list).refused[0][1],
        ("no record has the source key 5, neither in game 2.07.03's own "
         "table nor in the installed DLC's"),
        ("no record has the source key 5 in game 2.07.03's own table, and "
         "CDUMM couldn't read the DLC's. Let Steam verify the game's files, "
         "then Apply again"),
        ("'My; Mod': 1 new record(s) are copies of a DLC's own, so they need "
         "that DLC (Test_Item: dlc_01)")]
    try:
        i18n.load(lang)
        for text in texts:
            got = i18n.localize(text)
            for word in ("no record", "record(s)", "source key", "need"):
                assert word not in got, got
    finally:
        i18n.load("en")
