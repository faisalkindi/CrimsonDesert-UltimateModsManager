"""Names mods use for fields the game 2.07 layout leaves unnamed.

Data for ``table_names_207``. Per layout build, per class:

* ``fields``: a mod's top-level name -> a path (re-resolved by every
  rule, so it may end in a member or view name), when the layout's own
  name isn't reached by ``format3_206._field_index``'s spellings;
* ``members``: per shape (``Cls.field[]`` ...: indices left out, opt and
  variant payloads stepped through) a mod's member name, dotted or not,
  -> a codec sub-path;
* ``views``: per shape of a fixed blob or integer, a name -> ``(offset,
  number type)`` inside its bytes;

and ``__readers__``: per shared reader (the layout's ``ref`` name), the
same as ``members``, wherever the reader appears.

An entry is a path string, or a dict with ``path``/``view`` and any of
``type`` (declared number type; it replaces the guess from the game's
values), ``transform`` (``fixed24``: n is written as n << 24;
``disc_tag``: ``"Disc0"`` is tag 0; ``f32bits``: an int is the raw bits
of a float32), and ``status``. ``"verified"`` (the default) is checked
on the game's bytes by a test; ``"positional"`` is known only by
position (an old writer's grammar laid over the 2.07 layout) and is
refused by name until a test proves it; ``"unprovable"`` and
``"refuted"`` were tested by tools/derive_aliases_207.py (an old
reader's values joined to the game's by key) and are refused, ``why``
saying what the data showed (an entry with no ``path`` has no 2.07
location at all). The evidence for each verified entry is in
``evidence``.
"""
from __future__ import annotations

from typing import Any

P = "positional"


def _pos(path: str | None = None, view: tuple[int, str] | None = None,
         **kw: Any) -> dict:
    out: dict = {"status": P}
    if "why" in kw and "status" not in kw:
        out["status"] = "unprovable"
    if path is not None:
        out["path"] = path
    if view is not None:
        out["view"] = list(view)
    out.update(kw)
    return out


#: DropInfo (the reader the layout calls ``sub_1424B1080``): storeinfo's
#: stock row member m12 and dropsetinfo's ``_list`` element.
_DROPINFO = {
    "raw_q": "v.value.v.m0",
    "item_key": "v.value.v.m0",
    "disc": {"path": "v.value.v.m1.tag", "transform": "disc_tag"},
    "payload.type": {"path": "v.value.v.m1.tag", "transform": "disc_tag"},
    "payload.body": "v.value.v.m1.value",
    "lookup_a": "v.value.v.m1.pre.m0",
    "lookup_b": "v.value.v.m1.pre.m1",
    "lookup_c": "v.value.v.m1.pre.m2",
    # DMM's names: no CDUMM reader names these (storeinfo_native_parser
    # keeps the DropInfo interior opaque), so they're tested through
    # dropset_writer's names below: raw_b sits where its "rates" do,
    # raw_e/raw_f where its min/max values do, each below the bar.
    "raw_a": _pos("v.value.v.m1.pre.m3"),
    "raw_b": _pos("v.value.v.m1.pre.m4"),
    "raw_d": _pos("v.value.v.m1.pre.m5"),
    "raw_e": _pos("v.value.v.m1.pre.m6"),
    "raw_f": _pos("v.value.v.m1.pre.m7"),
    "raw_g": _pos("v.value.v.m1.pre.m8"),
}

_REBALANCED = (
    "on game 2.07 {loc} holds vanilla 1.13's {name} on {all} of the 3,875 "
    "drops of the 837 drop sets both builds have, and on {st} of the "
    "{den} drops whose set the game didn't rebalance (the misses are "
    "whole sets changed, e.g. DropSet_Slave_FavoriteItem_Reward's amounts "
    "doubled): the place is likely but below the 99% bar")
_CONST_DROP = ("vanilla 1.13 holds one value here on all 3,875 joined drops, "
               "so no 2.07 location can be told apart from another")

#: dropset_writer's DropInfo names (dropsetinfo's ``drops[i].<name>``).
_DROP_OLD = {
    "item_key_dup": "v.value.v.m1.value",
    "rates": _pos("v.value.v.m1.pre.m4", why=_REBALANCED.format(
        loc="pre.m4", name="rates", all="98.37%", st="99.51%",
        den="3,281")),
    "min_value": _pos("v.value.v.m1.pre.m6", why=_REBALANCED.format(
        loc="pre.m6", name="min_value", all="95.23%", st="100%",
        den="3,265")),
    "max_amt": _pos("v.value.v.m1.pre.m6", why=_REBALANCED.format(
        loc="pre.m6", name="max_amt (the writer's copy of min_value)",
        all="95.23%", st="100%", den="3,265")),
    "max_value": _pos("v.value.v.m1.pre.m7", why=_REBALANCED.format(
        loc="pre.m7", name="max_value", all="95.23%", st="100%",
        den="3,265")),
    "min_amt": _pos("v.value.v.m1.pre.m7", why=_REBALANCED.format(
        loc="pre.m7", name="min_amt (the writer's copy of max_value)",
        all="95.23%", st="100%", den="3,265")),
    "rates_100": {"status": "refuted", "why": (
        "no location of game 2.07's DropInfo holds vanilla 1.13's "
        "rates_100: the best, pre.m6, agrees on 13.11% of 3,875 drops")},
    "unk4": _pos("v.value.v.m1.tag", why=(
        "the best 2.07 location, the case tag, holds it on 96.34% of 3,875 "
        "joined drops (95.92% of the 3,404 unrebalanced): below the 99% "
        "bar")),
    "unk_post_cond": {"status": "unprovable", "why": (
        "nothing holds it on 99% of 3,875 joined drops (best 92.85%)")},
    "flag": {"status": "unprovable", "why": _CONST_DROP},
    "unk2": {"status": "unprovable", "why": _CONST_DROP},
    "unk3": {"status": "unprovable", "why": _CONST_DROP},
    "unk3_flags": {"status": "unprovable", "why": _CONST_DROP},
    "unk_cond_flag": {"status": "unprovable", "why": _CONST_DROP},
    "extra_u8": {"status": "unprovable", "why": (
        "only 10 of vanilla 1.13's joined drops carry it (< 20)")},
    "extra_u32": {"status": "unprovable", "why": (
        "only 3 of vanilla 1.13's joined drops carry it (< 20)")},
}

_COOLTIME = (
    "the three u64 of game 2.07's _cooltime are equal on every one of the "
    "5,079 items vanilla 2.03 and 2.07 agree on (the 1,723 others were "
    "rebalanced or misread, 98.99% on all 6,802), so a, b and c can't be "
    "told apart")
_CHARGED = (
    "vanilla 2.03 has 6 values here, 42 of 6,802 items off the commonest, "
    "and five unrelated 2.07 places hold them all: ambiguous")
_NO_MULTI = ("no pre-2.06 multichangeinfo is in tests/fixtures (the "
             "writer was laid out on 1.07.00), so no old value can be "
             "joined to 2.07's")
_CONST_STAT = ("vanilla 1.16 holds one value here on all 391 joined "
               "resource stats, so the place can't be told apart")
_FEW_CHARS = ("vanilla 1.13's characterinfo fixture has only 6 records, "
              "too few to prove a place (20 joined values needed)")

_STOCK_ROW = {
    "lookup_a": "m0",
    "raw_a": "m1",
    "raw_b": "m2",
    "raw_c": "m3",
    "low_price_threshold_count": "m4",
    "low_price_threshold_count_116": "m4",
    "raw_d": "m5",
    "raw_e": "m6",
    "order_index_113": "m7",
    "flag_a": "m8",
    "flag_b": "m9",
    "flag_c": "m10",
    "is_restore_item": "m11",
    "value": "m12",
    "lookup_b": "m13",
    "lookup_c": "m14",
    "sub_data": "m15",
    "effect_list": "m18",
}

ALIASES: dict[str, dict] = {
    "2.07": {
        "__readers__": {"sub_1424B1080": _DROPINFO},
        "StoreInfo": {
            "members": {"StoreInfo._stockDataList[]": _STOCK_ROW},
        },
        "DropSetInfo": {
            "fields": {"drops": "_list"},
            # The element is one member, m0: the DropInfo reader.
            "members": {"DropSetInfo._list[]": {
                k: (f"m0.{v}" if isinstance(v, str)
                    else {**v, "path": f"m0.{v['path']}"} if "path" in v
                    else v)
                for k, v in {**_DROPINFO, **_DROP_OLD}.items()}},
        },
        "DyeColorGroupInfo": {
            "members": {"DyeColorGroupInfo._dyeColorDataList[]": {
                "raw_color": {"path": "m0", "type": "u32"},
                "texture_lookup": _pos("m1", status="refuted", why=(
                    "vanilla 1.15's u32 condition key is a condition "
                    "expression on game 2.07 (m1 is cond.logic), so a key "
                    "can't be written there")),
            }},
        },
        "EquipInfo": {
            "fields": {"entries": "_list"},
            "members": {"EquipInfo._list[]": {"etl_hashes": _pos("m0", why=(
                "m0.m0 holds vanilla 1.15's hash list on 92.95% of 156 "
                "joined slots; game 2.07 inserted hashes (777157756, "
                "898743645) into the misses: below the 99% bar"))}},
        },
        "InteractionInfo": {
            "members": {"InteractionInfo._interactionPivotList[]": {
                # the writer's values are a float32's bits
                "raw_b": {"path": "m11", "type": "u32",
                          "transform": "f32bits"},
                "raw_a": _pos("m10", type="u32", transform="f32bits", why=(
                    "m10 holds vanilla 1.15's raw_a on 98.97% of 291 "
                    "joined pivots on game 2.07 (99.66% on 2.06): 3 "
                    "rebalanced (Fish_Docking 1.0 -> 2.25, Animal_Skin): "
                    "below the 99% bar")),
            }},
        },
        "InventoryInfo": {
            # Renames to the layout's own names (the names are the
            # evidence); the values were rebalanced, see ``evidence``.
            "fields": {"default_slots": "_defaultSlotCount",
                       "max_slots": "_maxSlotCount",
                       "need_save_slots": "_needSaveSlotCount"},
        },
        "ItemInfo": {
            "fields": {
                "unk_post_cooltime_a": "_cooltime.b",
                "unk_post_cooltime_b": "_cooltime.c",
                "unk_post_max_charged_a": "_maxChargedUseableCount.b",
                "unk_post_max_charged_b": "_maxChargedUseableCount.c",
                # iteminfo_native_parser's names for layout fields its
                # spelling doesn't reach (derived, see ``evidence``)
                "convert_item_info_by_drop_npc": "_convertItemInfoByDropNPC",
                "equipable_hash": "_equipAbleHash",
                "destroy_effec_info": "_destroyEffectInfo",
                "unk_pre_repair_20_b": "_maxEndurance",
            },
            "views": {
                "ItemInfo._cooltime": {
                    k: _pos(view=(o, "u64"), why=_COOLTIME)
                    for k, o in (("a", 0), ("b", 8), ("c", 16))},
                "ItemInfo._maxChargedUseableCount": {
                    k: _pos(view=(o, "u32"), why=_CHARGED)
                    for k, o in (("a", 0), ("b", 4), ("c", 8))},
            },
        },
        "BuffInfo": {
            "members": {"BuffInfo._buffDataList[]": {
                "leading_lookup": "m0",
                "data.base.name_id": {"path": "m1.value.pre.m0",
                                      "view": [4, "u32"]},
                "data.base.qword_c": {"path": "m1.value.pre.m0",
                                      "view": [26, "u64"]},
                "data.base.category": {"path": "m1.value.pre.m2",
                                       "view": [0, "u32"]},
                "data.base.by58": {"path": "m1.value.pre.m2",
                                   "view": [4, "u8"]},
                "data.base.lookup_b_62": {"path": "m1.value.pre.m4",
                                          "view": [0, "u32"]},
            }},
        },
        "MultiChangeInfo": {
            "views": {"MultiChangeInfo._fixedMaterialDataList[]": {
                k: _pos(view=v, why=_NO_MULTI) for k, v in (
                    ("item_info", (0, "u32")),
                    ("character_info", (4, "u32")),
                    ("gimmick_info", (8, "u32")),
                    ("enchant_level", (12, "u16")),
                    ("coupon_count", (14, "u64")),
                    ("count", (22, "u64")))}},
        },
        "NpcInfo": {
            "views": {
                "NpcInfo._dyeColorGroupDataList[]": {
                    "dye_color_group_key": _pos(view=(0, "u32"), why=(
                        "game 2.07 changed every dyer's colour groups: the "
                        "u64 element holds vanilla 2.03's key on 50% of 20 "
                        "joined elements and no 32-bit place does better")),
                    "dye_target_key": _pos(view=(4, "u32"), why=(
                        "the element is one u64 on game 2.07 and its high "
                        "half never holds vanilla 2.03's target key"))},
                "NpcInfo._dyeTextureSetDataList[]": {
                    "texture_set_lookup": {"view": [0, "u16"]},
                    "dye_target_key": {"view": [2, "u32"]}},
            },
        },
        "SkillInfo": {
            "views": {"SkillInfo._useResourceStatList[]": {
                "a": _pos(view=(0, "u8"), why=_CONST_STAT),
                "stat_type": _pos(view=(0, "u8"), why=_CONST_STAT),
                "b": {"view": [1, "u32"]}, "stat_hash": {"view": [1, "u32"]},
                "c": {"view": [5, "u8"]}, "flag": {"view": [5, "u8"]},
                "d": {"view": [6, "i64"]}, "value": {"view": [6, "i64"]},
                "e": {"view": [14, "u32"]}, "hash2": {"view": [14, "u32"]},
                "f": {"view": [18, "u32"]}, "hash3": {"view": [18, "u32"]},
            }},
        },
        "StatusInfo": {
            # 1.13 stored n << 24; 2.07 stores n itself (no transform)
            "fields": {"stat_level_data": "_statLevelData"},
        },
        "StringInfo": {"fields": {"buffer": "_buffer"}},
        "KnowledgeInfo": {"fields": {"isDefault": "_isDefault"}},
        "CharacterInfo": {
            "fields": {
                "upper_chart.group_lookup":
                    _pos("_upperActionChartPackageGroupName", why=_FEW_CHARS),
                "lower_chart.group_lookup":
                    _pos("_lowerActionChartPackageGroupName", why=_FEW_CHARS),
                "lookup_25": _pos("_skeletonVariationName", why=_FEW_CHARS),
                "character_weight":
                    _pos("_defaultActionActionIndex", why=_FEW_CHARS),
                "default_action_action_index":
                    _pos("_defaultActionActionIndex", why=_FEW_CHARS),
            },
        },
    },
}

#: Why the verified entries are verified (tests check each on the game's
#: bytes: tests/test_format3_207_storeinfo_game.py,
#: test_the_aliases_evidence_holds_on_the_games_bytes and
#: test_a_drop_sets_item_key_sets_both_copies; the derived ones in
#: tests/test_table_aliases_207_derived.py). "Derived" entries come
#: from tools/derive_aliases_207.py: the old reader's values joined to
#: game 2.07's by record key or name (list elements by position, drops
#: by item key) and every 2.07 location scored; verified = one location
#: (or copies of it) holds >= 99% of >= 20 joined values, >= 3 distinct
#: values with >= 10 off the commonest (>= 50 for a two-valued field),
#: and its width fits.
evidence = {
    "StoreInfo._stockDataList[]": (
        "on every stock row of 2.07.03's 441 stores m0 equals the store key, "
        "m5 the row's position, and the flags m9/m10 count to "
        "_sellableStockCount/_buyableStockCount; head order as "
        "storeinfo_native_parser.py reads it"),
    "DropSetInfo._list[]": (
        "the element of 2.07's _list is one member, m0, the DropInfo reader "
        "(s709); on 2.07.03 all 17,288 case-0 drops of 19,468 hold the item "
        "key twice, as storeinfo's rows do"),
    "sub_1424B1080": (
        "on every case-0 DropInfo of storeinfo the u64 at v.value.v.m0 "
        "equals the u32 case payload (the item key twice, as DMM's rows "
        "write raw_q and payload.body)"),
    "DropSetInfo._list[].item_key_dup": (
        "derived: dropset_writer's item_key_dup is the case payload "
        "(m0.v.value.v.m1.value) on 100% of 3,860 joined drops of vanilla "
        "1.13 vs game 2.07 (1,551 values); it equals item_key's m0 wherever "
        "both exist"),
    "StatusInfo._statLevelData": (
        "derived: vanilla 1.13's 16 u64 per record are n << 24 (all "
        "divisible); game 2.07's _statLevelData holds n itself on 100% of "
        "64 joined values (43 distinct), so the old fixed24 was wrong"),
    "InteractionInfo._interactionPivotList[].raw_b": (
        "derived: interactioninfo_writer's raw_b (a float's bits) is m11 on "
        "100% of 291 joined pivots of vanilla 1.15 vs game 2.07 (12 "
        "values, 76 off the commonest)"),
    "DyeColorGroupInfo._dyeColorDataList[].raw_color": (
        "derived: m0 on 100% of 1,090 joined colours of vanilla 2.03 vs "
        "game 2.07 (1,084 distinct)"),
    "NpcInfo._dyeTextureSetDataList[]": (
        "derived: texture_set_lookup @0 u16 and dye_target_key @2 u32 hold "
        "vanilla 2.03's values on 100% of the 20 joined elements (10 and "
        "11 distinct)"),
    "SkillInfo._useResourceStatList[]": (
        "derived: b/stat_hash @1 u32 (7 values), c/flag @5 u8 (2 values, "
        "102 off the commonest), e/hash2 @14 and f/hash3 @18 u32 (3 values "
        "each) on 100% of 391 joined elements of vanilla 1.16 vs game "
        "2.07; d/value @6 i64 on 99.23% (36 values)"),
    "KnowledgeInfo._isDefault": (
        "derived: knowledgeinfo_writer's is_default is _isDefault on 100% "
        "of 6,214 joined records of vanilla 1.15 vs game 2.07 (562 set)"),
    "ItemInfo": (
        "derived, vanilla 2.03 (b25116796) vs game 2.07, 6,802 items: "
        "convert_item_info_by_drop_npc = _convertItemInfoByDropNPC (100%, "
        "456 off the commonest), equipable_hash = _equipAbleHash (100%, "
        "190), destroy_effec_info = _destroyEffectInfo (99.97%, 680), "
        "unk_pre_repair_20_b = _maxEndurance (100%, 7 values, 122); the "
        "2.03 reader's own max_endurance holds what 2.07 has at "
        "_maxEndurance on only 11.1%"),
    "BuffInfo._buffDataList[]": (
        "derived, _vendor.buffinfo_parser on vanilla 1.15 vs game 2.07, "
        "elements joined by position, 100% of 2,679 each: leading_lookup "
        "= m0 (97 values), data.base.name_id = pre.m0 @4 u32 (113), "
        "data.base.qword_c = pre.m0 @26 u64 (3, 349 off the commonest), "
        "data.base.category = pre.m2 @0 u32 (177), data.base.by58 = "
        "pre.m2 @4 u8 (2 values, 145 off), data.base.lookup_b_62 = pre.m4 "
        "@0 u32 (37); pre is m1.value.pre"),
    "StringInfo._buffer": (
        "derived: _buffer equals vanilla 1.15's buffer on all 28,845 "
        "joined records"),
    "InventoryInfo": (
        "names only: vanilla 1.15 vs game 2.07 _defaultSlotCount agrees on "
        "95% and _maxSlotCount on 90% of 20 records (100% of the 18 not "
        "rebalanced: PearlCharacter 20 -> 100, Housing_Collecting 1000 -> "
        "1400); need_save_slots is 0 on every 1.15 record and 2.07's "
        "8-bit _needSaveSlotCount agrees on 25%, so its value isn't "
        "proven"),
}


def aliases_for(build: str) -> dict:
    """The alias tables of layout ``build`` (``{}`` when it has none)."""
    return ALIASES.get(build, {})
