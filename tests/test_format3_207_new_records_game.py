"""Records built from their field list alone, on game 2.07.03's tables.

A mod may give a new record whole (``new_record`` with a ``template``
object and no ``source_key``). The proof is the game's own records: each
one turned into such a template and added under a new key has to come out
with the same bytes. The rest checks that nothing is guessed: what is
left out, not placed, of the wrong type or against a rule the game's
records follow refuses the record and says why.

Needs an install: set CDUMM_GAME_DIR to a game 2.07.0x folder (read
only; a macOS copy may be given as the folder that holds ``packages``).
"""
from __future__ import annotations

import copy
import json
import os
import random
from pathlib import Path

import pytest

from cdumm.engine import format3_206 as F
from cdumm.engine import format3_207 as E
from cdumm.engine import record_fields_207 as RF
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import _parse_intents_block
from cdumm.engine.table_lazy_206 import open_lazy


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


GAME = _game_root()
pytestmark = pytest.mark.skipif(
    GAME is None,
    reason="set CDUMM_GAME_DIR to a game 2.07.0x install (read only)")

_BYTES: dict[str, tuple[bytes, bytes]] = {}
_LAZY: dict = {}


def _table(stem: str) -> tuple[bytes, bytes]:
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        _find_pamt_entry,
    )
    if stem not in _BYTES:
        e = _find_pamt_entry(f"{stem}.pabgb", GAME)
        h = _find_pamt_entry(header_path_for(f"{stem}.pabgb"), GAME)
        _BYTES[stem] = (_extract_from_paz(e), _extract_from_paz(h))
    return _BYTES[stem]


def _open(stem: str):
    if stem not in _LAZY:
        lz, why = open_lazy(stem, *_table(stem))
        assert lz is not None, why
        _LAZY[stem] = lz
    return _LAZY[stem]


def _template(lz, key: int) -> dict:
    """The game's record ``key`` as a mod would spell it out, by the
    layout's names; ``RF.NotJson`` when a value of it can't be given."""
    names = lz.field_names()
    layouts = lz.policy.game

    def kind(node):
        return RF.strict_kind(lz, layouts, key, node)
    return {
        (f"#{i}" if F._truncated_twins(lz.cls, n) else n):
        RF.as_json(node, kind)
        for i, (n, node) in enumerate(
            zip(names, lz.tree(key).children, strict=True))}


def _batch(intents, mod: int = 1, start: int = 0):
    return [E.BatchIntent(mod, f"mod {mod}", start + i, it) for i, it in
            enumerate(_parse_intents_block(copy.deepcopy(intents)))]


def _build(stem: str, intents, **kw) -> E.TableResult:
    batch = intents if intents and isinstance(intents[0], E.BatchIntent) \
        else _batch(intents)
    return E.build_table_207(f"{stem}.pabgb", *_table(stem), batch,
                             game="game 2.07.03", **kw)


def _why(res: E.TableResult) -> str:
    assert not res.changes
    assert len(res.refused) == 1, res.refused
    return res.refused[0][1]


def _read(stem: str, res: E.TableResult) -> C.Table:
    lz = _open(stem)
    return C.frame_table(res.new_body, res.new_header, lz.table.fields,
                         lz.table.frame.key_size, table=stem)


def _new(key: int, template: dict, name: str | None = "Test_New") -> dict:
    t = {"key": key, **template}
    if name is not None:
        t["string_key"] = name
    return {"op": "new_record", "new_key": key, "template": t}


def _vanilla(target: str) -> tuple[bytes, bytes]:
    from cdumm.archive.table_ext import header_path_for
    from cdumm.engine.v2_to_format3 import _load_vanilla_table
    return (_load_vanilla_table(GAME, target),
            _load_vanilla_table(GAME, header_path_for(target)))


def _import(tmp_path: Path, mod: dict):
    from cdumm.engine.import_handler import import_from_natt_format_3
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database
    src = tmp_path / "made.field.json"
    src.write_text(json.dumps(mod), encoding="utf-8")
    db = Database(tmp_path / "t.db")
    db.initialize()
    try:
        return import_from_natt_format_3(
            src, GAME, db, SnapshotManager(db),
            tmp_path / "CDMods" / "deltas")
    finally:
        db.close()


# ── the game's own records come out as they are ─────────────────────────

#: tables without a rule for the key or the name of a record
FREE = ["dropsetinfo", "multichangeinfo", "iteminfo", "itemgroupinfo",
        "characterinfo", "interactioninfo", "gimmickinfo", "buffinfo",
        "questinfo", "missioninfo", "knowledgeinfo", "stageinfo",
        "characterchange", "uimaptextureinfo", "vehicleinfo"]


@pytest.mark.parametrize("stem", FREE)
def test_a_game_record_given_whole_is_built_byte_for_byte(stem):
    lz = _open(stem)
    recs = list(lz.table.records)
    random.Random(3).shuffle(recs)
    free = max(r.key for r in recs) + 1
    if free + 40 >= (1 << (8 * lz.table.frame.key_size)) - 1:
        used = {r.key for r in recs}
        free = next(k for k in range(3_100_000_000, 4_000_000_000)
                    if not used & set(range(k, k + 40)))
    want, intents = {}, []
    for r in recs[:900]:
        try:
            t = _template(lz, r.key)
        except RF.NotJson:
            continue            # a condition: can't be given (see below)
        key = free + len(intents)
        # through JSON, as a mod file holds it
        intents.append(json.loads(json.dumps(_new(key, t, f"T_{key}"))))
        want[key] = lz.tree(r.key).encode()
        if len(want) == 25:
            break
    assert len(want) >= 5
    res = _build(stem, intents)
    assert not res.refused, res.refused
    assert not res.notes, res.notes
    assert res.added == set(want)
    t2 = _read(stem, res)
    for key, raw in want.items():
        assert t2.record(key).name == f"T_{key}".encode()
        assert t2.tree(key).encode() == raw
    # the game's own records are as they were
    for r in lz.table.records:
        (a, n), (b, m) = r.span, t2.record(r.key).span
        assert lz.table.body[a:a + n] == t2.body[b:b + m]
    # and the op log builds the same table again (what CDUMM's gate checks
    # before the game may get it)
    ops = sorted((o for v in res.ops.values() for o in v),
                 key=lambda o: o["seq"])
    again = E.build_table_207(
        f"{stem}.pabgb", *_table(stem),
        [E.BatchIntent(o["mod_id"], "", o["seq"],
                       E.intent_from_json(json.loads(json.dumps(
                           o["intent"])))) for o in ops])
    assert (again.new_body, again.new_header) == (
        res.new_body, res.new_header)


def test_the_rules_of_a_table_hold_on_all_of_its_records():
    want = {"skill": (("field", "_skillGroupKey"),),
            "stringinfo": (("text", "_buffer"),),
            "partprefabdyeslotinfo": (("text", "_meshFileName"),),
            "tribeinfo": (("name", "lower"),),
            "npcinfo": (), "storeinfo": (), "dropsetinfo": (),
            "buffinfo": ()}
    for stem, key in want.items():
        lz = _open(stem)
        rules = RF.rules_for(lz)
        assert not rules.refusal
        assert tuple(map(tuple, rules.key)) == key, stem
        for r in lz.table.records[::7]:
            assert rules.broken(r.key, r.name, lz.tree(r.key)) is None


def test_a_table_whose_keys_arent_understood_takes_no_record():
    for stem, says in (("aieventtableinfo", "12 bytes"),
                       ("statchangeinfo", "too few to show")):
        lz = _open(stem)
        assert says in RF.rules_for(lz).refusal
        why = _why(_build(stem, [_new(77, {"is_blocked": 0})]))
        assert "source_key" in why and says in why


# ── a drop set, by the names DMM gives ──────────────────────────────────

SET = 299900101


def _drops(**over) -> dict:
    """A made-up set of two drops as DMM exports one."""
    def drop(item, rate):
        return {"dispatch_tag": 0, "lookup_4": None, "lookup_6": None,
                "lookup_8": None, "raw_12": 0, "raw_16": rate, "raw_32": 0,
                "raw_40": 1, "raw_48": 2, "raw_56": 65535,
                "raw_at_120": item, "variant": {"lookup": item, "tag": 0}}
    out = {"drop_condition_string": 3938836851, "drop_roll_count": 0,
           "drop_roll_type": 0, "drop_tag_name_hash": 0, "is_blocked": 0,
           "is_equal_percent": 0, "nee_slot_count": 0, "need_weight": 0,
           "roll_dice_skip_rate": 0, "original_string": "",
           "total_drop_rate": 1_000_000,
           "list": [drop(1000050, 400_000), drop(1003828, 600_000)]}
    out.update(over)
    return {k: v for k, v in out.items() if v is not ...}


def _drop_build(**over) -> E.TableResult:
    items = {r.key for r in _open("iteminfo").table.records}
    return _build("dropsetinfo", [_new(SET, _drops(**over))],
                  item_keys=lambda: items)


def test_dmms_names_cover_every_field_of_a_drop_set():
    res = _drop_build()
    assert not res.refused, res.refused
    assert not res.notes, res.notes
    v = C.to_py(_read("dropsetinfo", res).tree(SET))
    assert {k: x for k, x in v.items() if k != "_list"} == {
        "_isBlocked": 0, "_dropRollType": 0, "_dropRollCount": 0,
        "_dropConditionString": 3938836851, "_dropTagNameHash": 0,
        "_isEqualPercent": 0, "_neeSlotCount": 0, "_needWeight": 0, "_rollDiceSkipRate": 0,
        "_totalDropRate": 1_000_000, "_originalString": b""}
    drops = [d["m0"]["v"]["value"]["v"] for d in v["_list"]]
    assert [(d["m0"], *(d["m1"]["pre"][f"m{i}"] for i in range(3, 9)))
            for d in drops] == [
        (1000050, 0, 400_000, 0, 1, 2, 65535),
        (1003828, 0, 600_000, 0, 1, 2, 65535)]


def test_the_example_of_the_docs_is_built():
    text = (Path(__file__).resolve().parent.parent / "docs"
            / "FORMAT3_OPS.md").read_text(encoding="utf-8")
    text = text.split("### A record given whole")[1]
    it = json.loads(text.split("```json")[1].split("```")[0])
    res = _build("dropsetinfo", [it])
    assert not res.refused and not res.notes, (res.refused, res.notes)


@pytest.mark.parametrize("name", [None, "", 5])
def test_a_drop_set_needs_a_name(name):
    it = _new(SET, _drops(), None)
    if name is not None:
        it["template"]["string_key"] = name
    assert "name" in _why(_build("dropsetinfo", [it]))


def test_a_name_another_record_has_is_refused():
    held = next(r.name for r in _open("dropsetinfo").table.records if r.name)
    assert "name" in _why(_build(
        "dropsetinfo", [_new(SET, _drops(), held.decode())]))


def test_a_field_with_one_value_on_all_records_may_be_left_out():
    res = _drop_build(is_blocked=..., need_weight=...)
    assert not res.refused, res.refused
    assert res.new_body == _drop_build().new_body
    (note,) = res.notes
    assert "1 new record(s) leave out fields" in note
    assert "_isBlocked" in note and "_needWeight" in note
    # the op log holds the whole record
    (op,) = res.ops[SET]
    assert op["intent"]["clone"]["template"]["_isBlocked"] == 0


@pytest.mark.parametrize(("over", "says"), [
    ({"drop_roll_type": ...}, "missing: _dropRollType"),
    ({"drop_roll_type": ..., "list": ...}, "_dropRollType, _list"),
    ({"unheard_of": 1}, "no field 'unheard_of'"),
    ({"is_blocked": 300}, "300"),
    ({"is_blocked": "0"}, "whole number"),
    ({"drop_roll_count": 1.5}, "1.5"),
    ({"total_drop_rate": 5}, "is the sum of the rates"),
    ({"_isBlocked": 0}, "_isBlocked twice"),
    ({"list[0].raw_16": 5}, "no element 0"),
])
def test_a_set_that_isnt_whole_or_right_is_refused(over, says):
    assert says in _why(_drop_build(**over))


@pytest.mark.parametrize(("name", "says"), [
    ("raw_16", "missing: _list[1]"),
    ("raw_40", "missing: _list[1]"),
    ("raw_56", "missing: _list[1]"),
    ("lookup_6", "missing: _list[1]"),
    ("raw_at_120", "names no item key"), ("variant", "its key twice")])
def test_a_drop_that_isnt_whole_is_refused(name, says):
    t = _drops()
    del t["list"][1][name]
    why = _why(_drop_build(list=t["list"]))
    # named as mods name it, not by the layout's path
    assert says in why and ".m1.pre" not in why


def test_dmms_words_for_capitals_in_a_row_are_placed():
    for stem, name, field in (
            ("interactioninfo", "show_ui_intimacy", "_showUIIntimacy"),
            ("iteminfo", "emoji_texture_id", "_emojiTextureID"),
            ("inventory", "inventory_name_ui_text", "_InventoryNameUIText")):
        t = _of(stem)
        t[name] = t.pop(field)
        why = _why(_build(stem, [_new(64001, {**t, "nothing": 1})]))
        assert "nothing" in why and name not in why


def test_a_condition_or_an_unknown_item_is_refused():
    t = _drops()
    t["list"][0]["lookup_4"] = 77
    assert "condition" in _why(_drop_build(list=t["list"]))
    t = _drops()
    t["list"][0].update(raw_at_120=5, variant={"lookup": 5, "tag": 0})
    assert "5" in _why(_drop_build(list=t["list"]))


@pytest.mark.parametrize(("name", "over", "says"), [
    (None, {}, []),
    ("", {"drop_roll_type": ..., "list": ...}, ["_dropRollType, _list"]),
])
def test_a_missing_name_says_where_it_goes_and_what_else_is_missing(
        name, over, says):
    why = _why(_build("dropsetinfo", [_new(SET, _drops(**over), name)]))
    assert "'string_key'" in why
    assert all(s in why for s in says) and ("missing" in why) == bool(says)


# ── a recipe, by the names DMM gives ────────────────────────────────────


def _recipe(**over) -> dict:
    """A made-up recipe that gives ``SET``, as DMM exports one."""
    none = {"category": 0, "default": "", "index": 0}
    out = {"additional_drop_info_list": [], "complete_description": none,
           "condition_list": [], "craft_tag_name": "",
           "craft_tool_info": 28001, "description": none,
           "elemental_material_state_list": [], "elemental_status_info": 0,
           "enchant_recipe_desc": 0, "fixed_material_data_list": [
               {"character_info": 0, "count": 3, "coupon_count": 0,
                "enchant_level": 2, "gimmick_info": 0,
                "item_info": 1003828}],
           "group_string_info": 0, "is_allow_material_item_self_same": 0,
           "is_apply_enchant_level": 1, "is_blocked": 0,
           "is_from_item_info": 1, "is_material_item_only_same_item_no": 1,
           "is_with_sealed_item": 0, "item_consume_type": 3,
           "name": {"category": 7, "index": 77001, "default": "77001"},
           "need_knowledge_info": 0, "recipe_item_group_info_list": [],
           "result_drop_info_list": [SET], "sub_group_string_info": 0}
    out.update(over)
    return out


def _string(v: dict) -> tuple:
    return v["category"], v["index"], v["text"]


def test_dmms_names_cover_every_field_of_a_recipe():
    res = _build("multichangeinfo", [_new(SET, _recipe())])
    assert not res.refused, res.refused
    assert not res.notes, res.notes
    v = C.to_py(_read("multichangeinfo", res).tree(SET))
    assert _string(v["_name#2"]) == (7, 77001, b"77001")
    assert _string(v["_description"]) == (0, 0, b"")
    assert _string(v["_complteDescription"]) == (0, 0, b"")
    assert v["_resultDropInfoList"] == [SET]
    # the game's own spelling gives the same record
    t = _recipe()
    t["complte_description"] = t.pop("complete_description")
    assert _build("multichangeinfo", [_new(SET, t)]).new_body == res.new_body


def test_a_recipes_complete_description_is_its_own_field():
    t = _recipe(complete_description={"category": 7, "index": 77002,
                                      "default": "77002"})
    res = _build("multichangeinfo", [_new(SET, t)])
    assert not res.refused, res.refused
    v = C.to_py(_read("multichangeinfo", res).tree(SET))
    assert _string(v["_complteDescription"]) == (7, 77002, b"77002")
    assert _string(v["_description"]) == (0, 0, b"")
    # both spellings in one record name one field
    t["complte_description"] = t["description"]
    assert "twice" in _why(_build("multichangeinfo", [_new(SET, t)]))


def test_the_game_has_no_text_where_a_string_has_no_index():
    seen = 0
    for stem in ("multichangeinfo", "npcinfo", "missioninfo"):
        lz = _open(stem)
        at = [i for i, (_n, d) in enumerate(lz.table.fields)
              if d.rsplit("/", 1)[-1] == "LocalizableString"]
        for r in lz.table.records:
            for i in at:
                cat, idx, text = (c.value for c in
                                  lz.tree(r.key).children[i].children)
                if int(idx) == 0:
                    assert (int(cat), bytes(text)) == (0, b"")
                    seen += 1
                else:
                    assert bytes(text) == str(int(idx)).encode()
    assert seen > 50_000


@pytest.mark.parametrize("bad", [
    {"category": 0, "index": 0, "default": "0"},
    {"category": 7, "index": 0, "default": ""},
    {"category": 0, "index": 0, "default": "words"}])
def test_a_string_without_an_index_has_no_text(bad):
    why = _why(_build("multichangeinfo",
                      [_new(SET, _recipe(complete_description=bad))]))
    assert "no text" in why


# ── a set refused by the last check ─────────────────────────────────────


def _late() -> dict:
    """A set whose second drop holds two item keys, which shows only when
    its list is built."""
    t = _drops()
    t["list"][1]["variant"] = {"tag": 0, "lookup": 720}
    return t


def _gate(res: E.TableResult) -> list[str]:
    """What the check before the game may get the table says of it."""
    from cdumm.engine import runtime_apply as RA
    from cdumm.engine.json_patch_handler import _find_pamt_entry
    eb = _find_pamt_entry("dropsetinfo.pabgb", GAME)
    eh = _find_pamt_entry("dropsetinfo.pabgh", GAME)
    files = [{"game_file": eb.path, "changes": res.changes}]
    if res.header_change:
        files.append({"game_file": eh.path, "changes": [res.header_change]})
    ops = RA.f3_206_ops(json.loads(json.dumps(files)))
    header = res.new_header or _table("dropsetinfo")[1]
    return RA.table_write_refusals(GAME, [
        RA.PlannedRuntimeEntry(eb.path, "0008", eb.path, res.new_body, ["B"]),
        RA.PlannedRuntimeEntry(eh.path, "0008", eh.path, header, ["B"]),
    ], None, ops)


@pytest.mark.parametrize("op", ["new_record", "clone_record"])
def test_a_set_refused_late_leaves_nothing_and_stops_no_other_mod(op):
    lz = _open("dropsetinfo")
    bad = _new(SET, _late())
    if op == "clone_record":
        src = next(r.key for r in lz.table.records
                   if len(lz.tree(r.key).child("_list").children) == 2)
        bad = {"op": op, "new_key": SET, "source_key": src,
               "new_name": "Test_New",
               "patches": [{"path": "list", "new": _late()["list"]}]}
    other = {"op": "set", "key": lz.table.records[5].key,
             "field": "drop_roll_count", "new": 3}
    good = _new(SET + 1, _drops(), "Test_Other")
    for more in ([other], [other, good]):
        res = _build("dropsetinfo", _batch([bad]) + _batch(more, 2, 1))
        ((bi, why),) = res.refused
        assert bi.mod_id == 1 and "holds its key twice" in why
        assert res.added == ({SET + 1} if good in more else set())
        # as if the refused mod weren't there
        alone = _build("dropsetinfo", _batch(more, 2, 1))
        assert (res.new_body, res.new_header) == (
            alone.new_body, alone.new_header)
        assert not _gate(res)


def test_a_recipe_for_a_set_refused_late_is_left_out(tmp_path):
    from cdumm.engine.format3_apply import check_whole_mod
    mod = {"format": 3, "modinfo": {"title": "Made up"}, "targets": [
        {"file": "dropsetinfo.pabgb", "intents": [_new(SET, _late())]},
        {"file": "multichangeinfo.pabgb", "intents": [
            {"op": "clone_record", "new_key": SET + 1, "source_key":
             _open("multichangeinfo").table.records[0].key,
             "patches": [{"path": "string_key", "new": "Test_Recipe"},
                         {"path": "result_drop_info_list",
                          "new": [SET]}]}]}]}
    p = tmp_path / "m.field.json"
    p.write_text(json.dumps(mod), encoding="utf-8")
    found = check_whole_mod(p, "Made up", _vanilla, GAME)       # the Apply
    assert all(why for stem in ("dropsetinfo", "multichangeinfo")
               for _i, why in found[stem])
    res = _import(tmp_path, mod)
    assert res.error is None or "none of the" in res.error
    assert res.error or "0 intent(s) ready to apply, 2 can't yet" in res.info


def test_the_import_looks_up_a_new_sets_items(tmp_path):
    t = _drops()
    for d in t["list"]:
        d.update(raw_at_120=777777777, variant={"lookup": 777777777, "tag": 0})
    for tpl, says in ((t, "0 intent(s) ready to apply, 1 can't yet"),
                      (_drops(), "all 1 intent(s)")):
        res = _import(tmp_path, {
            "format": 3, "modinfo": {"title": "Made up"}, "targets": [
                {"file": "dropsetinfo.pabgb", "intents": [_new(SET, tpl)]}]})
        assert res.error is None and says in res.info
        assert ("777777777 isn't an item" in res.info) == (tpl is t)


# ── what a table's records show ─────────────────────────────────────────


def _of(stem: str) -> dict:
    lz = _open(stem)
    for r in lz.table.records[len(lz.table.records) // 2:]:
        try:
            return _template(lz, r.key)
        except RF.NotJson:
            continue
    raise AssertionError(stem)


def test_a_skills_group_is_the_skill_itself():
    t = _of("skill")
    why = _why(_build("skill", [_new(900001, t)]))
    assert "_skillGroupKey" in why and "900001" in why
    t["_skillGroupKey"] = 900001
    assert not _build("skill", [_new(900001, t)]).refused


def test_a_key_that_is_the_hash_of_the_name_has_to_be():
    from cdumm.archive.hashlittle import hashlittle
    t = _of("tribeinfo")
    why = _why(_build("tribeinfo", [_new(900001, t, "Test_New")]))
    assert "hash of its name" in why
    key = hashlittle(b"test_new", 0xC5EDE)
    assert not _build("tribeinfo", [_new(key, t, "Test_New")]).refused


def test_a_value_only_the_dlc_varies_is_no_constant():
    t = _of("questinfo")
    del t["_isSave"]
    assert "missing: _isSave" in _why(_build("questinfo",
                                             [_new(900001, t)]))


@pytest.mark.parametrize(("stem", "field"), [
    ("itemgroupinfo", "_isGroupItemLockable"),
    ("effectinfo", "_targetColorLerpType"),
    ("faction", "_isEmptyMisc")])
def test_a_deleted_record_still_counts_as_the_games(stem, field):
    lz = _open(stem)
    T = lz.table
    i = lz.field_names().index(field)
    vals = {r.key: T.vanilla_field(r, i).encode() for r in T.records}
    most = max(set(vals.values()), key=list(vals.values()).count)
    odd = [k for k, v in vals.items() if v != most]
    t = _of(stem)
    del t[field]
    key = max(vals) + 3
    drop = [{"op": "delete_record", "key": k} for k in odd]
    # measured first with the record gone, then without the deleting mod
    RF._CONST.clear()
    RF._RULES.clear()
    RF._SHARES.clear()
    for first in (drop, []):
        res = _build(stem, [*first, _new(key, t)])
        ((bi, why),) = res.refused
        assert bi.intent.op == "new_record" and f"missing: {field}" in why


def test_the_rules_are_the_games_whatever_a_mod_deletes():
    lz, _why_not = open_lazy("tribeinfo", *_table("tribeinfo"))
    T = lz.table
    RF._RULES.clear()
    RF._SHARES.clear()
    want, shares = RF.rules_for(lz), RF._shares(lz)
    for r in list(T.records)[2:]:
        T.delete_record(r.key)
    RF._RULES.clear()
    RF._SHARES.clear()
    assert RF.rules_for(lz) == want and RF._shares(lz) == shares


@pytest.mark.parametrize("stem", [
    "iteminfo", "questinfo", "gimmickinfo", "characterinfo", "knowledgeinfo",
    "faction", "factionnode", "statusinfo", "interactioninfo", "buffinfo"])
def test_every_constant_may_be_left_out(stem):
    """Whatever its value is: the hash of an empty text, a number of
    unknown type, ..."""
    lz = _open(stem)
    names = lz.field_names()
    const = RF.constant_fields(lz, list(range(len(names))))
    t = _of(stem)
    short = {k: v for k, v in t.items()
             if k not in {names[i] for i in const}}
    assert len(short) < len(t)
    key = 64001
    whole, res = (_build(stem, [_new(key, x)]) for x in (t, short))
    assert not whole.refused and not res.refused, res.refused
    assert res.new_body == whole.new_body
    assert len(res.notes) == 1
    (op,) = res.ops[key]
    again = E.build_table_207(f"{stem}.pabgb", *_table(stem), [
        E.BatchIntent(1, "", 0, E.intent_from_json(json.loads(json.dumps(
            op["intent"]))))])
    assert not again.refused and again.new_body == res.new_body


def test_the_fields_the_dlc_varies_are_the_listed_ones():
    """``VARIES_IN_DLC`` against the game's own DLC copies."""
    from cdumm.engine.runtime_apply import dlc_copy_tables
    from cdumm.engine.table_lazy_206 import open_lazy_dlc
    for stem in ("questinfo", "globalgameevent", "minigamedatainfo",
                 "npcinfo", "itemgroupinfo", "dropsetinfo"):
        lz = _open(stem)
        names = lz.field_names()
        const = RF.constant_fields(lz, list(range(len(names))))
        for dlc, body, header in dlc_copy_tables(GAME, stem):
            dl, why = open_lazy_dlc(stem, dlc, body, header, *_table(stem))
            assert dl is not None, why
            for r in dl.table.records:
                for i, node in const.items():
                    assert dl.table.vanilla_field(r, i).encode() \
                        == node.encode(), (stem, names[i], r.key)


def test_a_whole_number_isnt_taken_where_the_game_holds_a_float():
    for stem in ("vehicleinfo", "gimmickinfo", "characterinfo"):
        t = _of(stem)
        fld = next((k for k, v in t.items() if isinstance(v, float)
                    and v == int(v) and v), None)
        if fld is None:
            continue
        t[fld] = int(t[fld])
        assert "floating-point" in _why(_build(stem, [_new(64001, t)]))
        return
    pytest.fail("no table has such a field")


@pytest.mark.parametrize(("value", "says"), [
    (1e40, "too large"), (-1e40, "too large"),
    (float("inf"), "finite"), (float("nan"), "finite")])
def test_a_number_no_float32_holds_is_refused(value, says):
    from cdumm.engine.import_handler import validate_format3_target
    fld = "_checkDistanceToGround"
    new = _new(64001, {**_of("vehicleinfo"), fld: value})
    held = _open("vehicleinfo").table.records[3].key
    good = {"op": "set", "key": held, "field": fld, "new": 2.5}
    res = _build("vehicleinfo", _batch([good]) + _batch([new], 2, 1))
    ((bi, why),) = res.refused
    assert bi.mod_id == 2 and fld in why and says in why
    # the other mod's change goes in as if this one weren't there
    assert res.new_body == _build("vehicleinfo", [good]).new_body
    out = validate_format3_target("vehicleinfo.pabgb",
                                  _parse_intents_block([new]), GAME)
    assert not out.supported and fld in out.skipped[0][1]


def test_a_plain_set_of_too_large_a_number_costs_only_itself():
    recs = _open("vehicleinfo").table.records
    fld = "_checkDistanceToGround"
    good, bad = ({"op": "set", "key": recs[i].key, "field": fld, "new": v}
                 for i, v in ((3, 2.5), (4, 1e40)))
    res = _build("vehicleinfo", [good, bad])
    ((bi, why),) = res.refused
    assert bi.intent.key == recs[4].key and "too large" in why
    assert res.new_body == _build("vehicleinfo", [good]).new_body


# ── the key ─────────────────────────────────────────────────────────────


def test_a_key_has_to_be_free():
    t = _drops()
    held = _open("dropsetinfo").table.records[0].key
    assert "already in the table" in _why(
        _build("dropsetinfo", [_new(held, t)]))
    for key in (0, 0xFFFFFFFF):
        assert "none" in _why(_build("dropsetinfo", [_new(key, t)]))
    assert "isn't its new_key" in _why(_build("dropsetinfo", [
        {"op": "new_record", "new_key": SET, "template": {**t, "key": 5}}]))


def test_a_key_only_a_dlc_copy_holds_is_taken():
    clone = {"op": "clone_record", "new_key": SET, "patches": [],
             "source_key": _open("dropsetinfo").table.records[0].key}
    for it in (_new(SET, _drops()), clone):
        assert "already in a DLC copy" in _why(_build(
            "dropsetinfo", [it], dlc_keys=lambda: {SET}))


def test_two_mods_that_add_one_key_get_one_record():
    one, two = _new(SET, _drops()), _new(SET, _drops(drop_tag_name_hash=9))
    res = _build("dropsetinfo", _batch([one]) + _batch([two], 2, 1))
    ((bi, why),) = res.refused
    # (the mod with the higher priority wins, as with a copied record)
    assert bi.mod_id == 1 and "'mod 2' adds record" in why
    assert res.new_body == _build("dropsetinfo", [two]).new_body


def test_a_table_in_key_order_stays_in_key_order():
    lz = _open("categorygroupinfo")
    keys = [r.key for r in lz.table.records]
    assert keys == sorted(keys)
    key = next(k for k in range(keys[3], keys[-1]) if k not in keys)
    res = _build("categorygroupinfo",
                 [_new(key, _template(lz, keys[3]))])
    assert not res.refused, res.refused
    got = [r.key for r in _read("categorygroupinfo", res).records]
    assert got == sorted([*keys, key])


# ── together with the mod's other tables ────────────────────────────────


@pytest.mark.parametrize("whole", [True, False])
def test_a_change_that_needs_a_refused_record_is_left_out(tmp_path, whole):
    """The import's check of a whole mod: a recipe that gives the new drop
    set is only ready when the set is."""
    from cdumm.engine.format3_apply import check_whole_mod
    from cdumm.engine.import_handler import validate_format3_target
    drop = _new(SET, _drops(**({} if whole else {"list": ...})))
    recipe = {"op": "clone_record", "new_key": SET + 1, "source_key":
              _open("multichangeinfo").table.records[0].key,
              "patches": [{"path": "string_key", "new": "Test_Recipe"},
                          {"path": "result_drop_info_list", "new": [SET]}]}
    p = tmp_path / "m.field.json"
    p.write_text(json.dumps({
        "format": 3, "modinfo": {"title": "Made up"}, "targets": [
            {"file": "dropsetinfo.pabgb", "intents": [drop]},
            {"file": "multichangeinfo.pabgb", "intents": [recipe]}]}),
        encoding="utf-8")

    found = check_whole_mod(p, "Made up", _vanilla, GAME)
    whys = [why for stem in ("dropsetinfo", "multichangeinfo")
            for _i, why in found[stem]]
    assert [w is None for w in whys] == [whole, whole], whys
    # and the table alone, as the import first counts it
    out = validate_format3_target(
        "dropsetinfo.pabgb", _parse_intents_block([drop]), GAME)
    assert (len(out.supported), len(out.skipped)) == (
        (1, 0) if whole else (0, 1))
    if not whole:
        assert "missing: _list" in out.skipped[0][1]


def test_a_shop_given_whole_keeps_its_save_slots_its_own():
    lz = _open("storeinfo")
    for r in lz.table.records:
        try:
            t = _template(lz, r.key)
        except RF.NotJson:
            continue
        if len(t["_stockDataList"]) > 1:
            break
    rows = t["_stockDataList"]
    assert f"row 0 names store {r.key}" in _why(
        _build("storeinfo", [_new(65000, t)]))
    for row in rows:
        row["m0"] = 65000
    assert not _build("storeinfo", [_new(65000, t)]).refused
    # a restore mark needs the store's own, and an item that has no other
    assert t["_hasRestoreItem"] == 0
    rows[0]["m11"] = 1
    assert "_hasRestoreItem is 0" in _why(
        _build("storeinfo", [_new(65000, t)]))
    t["_hasRestoreItem"] = 1
    assert not _build("storeinfo", [_new(65000, t)]).refused
    both = _build("storeinfo", _batch([_new(65000, t)]) + _batch([_new(
        65001, {**t, "_stockDataList": [{**x, "m0": 65001} for x in rows]},
        "Test_Second")], 2, 1))
    ((bi, why),) = both.refused
    assert bi.mod_id == 2 and "two rows with is_restore_item 1" in why
    rows[1]["m6"] = rows[0]["m6"]
    assert "slot" in _why(_build("storeinfo", [_new(65000, t)]))
