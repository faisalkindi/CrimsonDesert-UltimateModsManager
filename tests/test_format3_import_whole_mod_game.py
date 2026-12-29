"""``test_format3_import_whole_mod`` on game 2.07.03, with the real import
and the Apply's own build.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
"""
from __future__ import annotations

import copy
import json
import re

import pytest

from cdumm.engine.runtime_apply import installed_dlcs
from tests.test_format3_207_new_item_names_game import (
    DOCK,
    GAME,
    _item,
    lazies,
    tables,
)

__all__ = ["lazies", "tables"]

pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

ITEMS = (1999001, 1999002)
STORE, GROUP = 3101, 17286
WARNING = "CDUMM can't add"


def _mod(lazies, bad: set[int]) -> dict:
    """Two made-up items, each in a shop and an item group, and a price
    change of nothing new; the ``bad`` ones give a docking value whose
    meaning isn't known."""
    clones, rows, groups = [], [], []
    for n, item in enumerate(ITEMS):
        it = copy.deepcopy(_item(lazies, ("docking_child_data", {
            **DOCK, "is_bag_docking": 1 if item in bad else 0})))
        it["new_key"] = item
        it["patches"][0]["new"] = f"Test_Boot_{n}"
        clones.append(it)
        rows.append({
            "op": "array_append", "key": STORE, "entry": "Store_Her_General",
            "field": "stock_data_list", "value": {
                "lookup_a": STORE, "raw_a": 1000000, "raw_b": 1000000,
                "raw_c": 1, "flag_a": 1, "flag_b": 0, "flag_c": 1,
                "sub_data": None, "effect_list": [],
                "value": {"raw_q": item, "disc": 0, "raw_e": 1,
                          "raw_g": 65535,
                          "payload": {"type": "Disc0", "body": item}}}})
        groups.append({"op": "array_append", "key": GROUP, "entry": "",
                       "field": "item_info_list", "value": item})
    return {"modinfo": {"title": "Made up boots"}, "format": 3,
            "format_minor": 1, "targets": [
                {"file": "iteminfo.pabgb", "intents": clones},
                {"file": "storeinfo.pabgb", "intents": rows},
                {"file": "itemgroupinfo.pabgb", "intents": groups}]}


def _import(tmp_path, mod: dict):
    from cdumm.engine.import_handler import import_from_natt_format_3
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    src = tmp_path / "boots.field.json"
    src.write_text(json.dumps(mod), encoding="utf-8")
    db = Database(tmp_path / "t.db")
    db.initialize()
    try:
        res = import_from_natt_format_3(
            src, GAME, db, SnapshotManager(db), tmp_path / "CDMods" / "deltas")
        n = db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()[0]
    finally:
        db.close()
    return res, n


@pytest.mark.parametrize(("bad", "ready", "says"), [
    (set(), 6, None),
    ({ITEMS[1]}, 3, "1 of this mod's 2 new items"),
])
def test_the_import_says_what_the_apply_will_do(tmp_path, lazies, bad, ready,
                                                says):
    res, n = _import(tmp_path, _mod(lazies, bad))
    # never refused whole: what can be applied is imported
    assert res.error is None and n == 1
    if says is None:
        assert res.info == ("Format 3 mod imported: all 6 intent(s) on "
                            "iteminfo.pabgb, storeinfo.pabgb, "
                            "itemgroupinfo.pabgb ready to apply.")
        return
    assert res.info.startswith(WARNING) and says in res.info
    assert res.info.count(WARNING) == 1
    m = re.search(r"imported: (\d+) intent\(s\) ready to apply, (\d+) can't",
                  res.info)
    assert m and (int(m[1]), int(m[2])) == (ready, 6 - ready), res.info
    # the shop row's line says it is the item that is missing
    assert str(ITEMS[1]) in res.info


def test_with_no_item_added_the_rest_of_the_mod_is_still_imported(
        tmp_path, lazies):
    mod = _mod(lazies, set(ITEMS))
    mod["targets"][2]["intents"].append({
        "op": "array_append", "key": GROUP, "entry": "",
        "field": "item_info_list", "value": 1003828})
    res, n = _import(tmp_path, mod)
    assert res.error is None and n == 1
    assert res.info.startswith(
        "CDUMM can't add this mod's 2 new item(s) to the game yet")
    assert "1 intent(s) ready to apply, 6 can't yet" in res.info, res.info


def test_a_text_with_a_broken_character_doesnt_stop_the_import(
        tmp_path, lazies):
    """JSON can hold half a surrogate pair, which no file can: the change
    with it is refused and the others are imported."""
    mod = _mod(lazies, set())
    mod["targets"].append({"file": "stringinfo.pabgb", "intents": [
        {"op": "new_record", "new_key": 5, "template": {
            "key": 5, "is_blocked": 0, "string_key": "",
            "buffer": "half \ud800"}}]})
    res, n = _import(tmp_path, mod)
    assert res.error is None and n == 1
    assert "6 intent(s) ready to apply, 1 can't yet" in res.info, res.info
    assert "broken Unicode character" in res.info
    res.info.encode("utf-8")    # the message itself can be shown and saved


def _group(name: str, item: int) -> dict:
    return {"file": name, "intents": [{
        "op": "array_append", "key": GROUP, "entry": "",
        "field": "item_info_list", "value": item}]}


@pytest.mark.parametrize("covered", [False, True])
def test_the_dlcs_copy_given_first_costs_only_itself(tmp_path, covered):
    """No row could be made for the DLC's copy, so nothing of the mod was
    imported."""
    copy_ = _group("itemgroupinfo.dlc_01.pabgb", 1003828)
    if covered:     # in part
        copy_["intents"] += _group("", 200998)["intents"]
        other = _group("itemgroupinfo.pabgb", 1003828)
    else:
        other = {"file": "iteminfo.pabgb", "intents": [{
            "op": "set", "key": 200998, "field": "max_stack_count",
            "new": 7}]}
    res, n = _import(tmp_path, {
        "modinfo": {"title": "m"}, "format": 3, "targets": [copy_, other]})
    assert res.error is None and n == 1
    assert "1 intent(s) ready to apply, 1 can't yet" in res.info, res.info
    assert "only for the DLC's own copy of itemgroupinfo.pabgb" in res.info


def test_the_dlcs_copy_alone_sends_nobody_to_offset_json(tmp_path):
    res, n = _import(tmp_path, {
        "modinfo": {"title": "m"}, "format": 3,
        "targets": [_group("itemgroupinfo.dlc_01.pabgb", 1003828)]})
    assert n == 0 and "only for the DLC's own copy" in res.error
    assert "works in CDUMM today" not in res.error
    assert "can't be installed into this game version's" in res.error


def _alone(stem: str, *intents: dict) -> dict:
    return {"modinfo": {"title": "m"}, "format": 3, "targets": [
        {"file": f"{stem}.pabgb", "intents": list(intents)}]}


@pytest.mark.parametrize("n", [1, 2])
def test_a_mod_of_drops_copied_from_a_knowledge_alone(tmp_path, n):
    """The Apply writes them as drops of the item, but the import refused
    the mod before it looked at the game's items."""
    res, rows = _import(tmp_path, _alone("dropsetinfo", *(
        {"op": "clone_record", "source_key": 175122, "new_key": 1990400 + i,
         "patches": [{"path": "string_key", "new": f"My_Set_{i}"},
                     {"path": "list[0].variant.lookup", "new": 200998},
                     {"path": "list[0].raw_at_120", "new": 200998}]}
        for i in range(n))))
    assert res.error is None and rows == 1, res.error
    assert f"all {n} intent(s) on dropsetinfo.pabgb ready to apply" \
        in res.info


def test_a_drop_of_no_item_alone_is_not_imported(tmp_path):
    res, rows = _import(tmp_path, _alone("dropsetinfo", {
        "op": "clone_record", "source_key": 175122, "new_key": 1990400,
        "patches": [{"path": "list[0].variant.lookup", "new": 5},
                    {"path": "list[0].raw_at_120", "new": 5}]}))
    assert rows == 0 and "none of the 1 intent(s) can be applied" in res.error


@pytest.mark.parametrize(("stem", "intent", "says"), [
    ("equipslotinfo", {"op": "set", "key": 1, "new": [12345],
                       "field": "entries[2].etl_hashes"},
     "is a key of equiptypeinfo on game 2.07.03, and 12345 isn't one"),
    ("inventory", {"op": "list_append", "key": 1,
                   "field": "pushable_item_type_list",
                   "new": {"item_group": 50001, "item_type": 5}},
     "is a key of itemgroupinfo on game 2.07.03, and 50001 isn't one"),
    ("characterinfo", {"op": "set", "key": 1, "field": "lookup_22",
                       "new": 3511542393},
     "names a text game 2.07.03 doesn't have any more (3511542393)"),
    ("characterinfo", {"op": "set", "key": 1, "field": "lookup_25",
                       "new": 3511542393},
     "names a text game 2.07.03 doesn't have any more (3511542393)"),
])
def test_a_number_that_is_no_key_isnt_called_ready(tmp_path, stem, intent,
                                                   says):
    """Such a mod has one table and adds nothing, so only the Apply looked
    the number up."""
    res, rows = _import(tmp_path, _alone(stem, intent))
    assert rows == 1        # (another mod may add that record)
    assert "0 intent(s) ready to apply, 1 can't yet" in res.info
    if "any more" in says and not installed_dlcs(GAME):
        # (without the DLC it can't be told from one of the DLC's)
        says = "isn't in game 2.07.03 without its DLC (3511542393)"
    assert says in res.info


def test_a_look_of_the_dlc_on_a_game_without_it(tmp_path, monkeypatch):
    """It isn't called one of an older version."""
    from cdumm.engine import runtime_apply as ra
    look = 340165831
    mod = _alone("characterinfo", {"op": "set", "key": 1, "new": look,
                                   "field": "lookup_22"})
    if installed_dlcs(GAME):
        (tmp_path / "with").mkdir()
        assert "ready to apply." in _import(tmp_path / "with", mod)[0].info
    monkeypatch.setattr(ra, "installed_dlcs", lambda _game: [])
    monkeypatch.setattr(ra, "dlc_copy_keys", lambda _game, _stem: set())
    res, _rows = _import(tmp_path, mod)
    assert f"isn't in game 2.07.03 without its DLC ({look})" in res.info
    assert "any more" not in res.info
