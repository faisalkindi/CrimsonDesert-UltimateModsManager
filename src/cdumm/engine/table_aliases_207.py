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
refused by name until a test proves it. The evidence for each verified
entry is in ``evidence``.
"""
from __future__ import annotations

from typing import Any

P = "positional"


def _pos(path: str | None = None, view: tuple[int, str] | None = None,
         **kw: Any) -> dict:
    out: dict = {"status": P}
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
    "raw_a": _pos("v.value.v.m1.pre.m3"),
    "raw_b": _pos("v.value.v.m1.pre.m4"),
    "raw_d": _pos("v.value.v.m1.pre.m5"),
    "raw_e": _pos("v.value.v.m1.pre.m6"),
    "raw_f": _pos("v.value.v.m1.pre.m7"),
    "raw_g": _pos("v.value.v.m1.pre.m8"),
}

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
                    else {**v, "path": f"m0.{v['path']}"})
                for k, v in _DROPINFO.items()}},
        },
        "DyeColorGroupInfo": {
            "members": {"DyeColorGroupInfo._dyeColorDataList[]": {
                "raw_color": _pos("m0"),
                "texture_lookup": _pos("m1"),
            }},
        },
        "EquipInfo": {
            "fields": {"entries": "_list"},
            "members": {"EquipInfo._list[]": {"etl_hashes": _pos("m0")}},
        },
        "InteractionInfo": {
            "views": {},
        },
        "InventoryInfo": {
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
            },
            "views": {
                "ItemInfo._cooltime": {
                    "a": _pos(view=(0, "u64")), "b": _pos(view=(8, "u64")),
                    "c": _pos(view=(16, "u64"))},
                "ItemInfo._maxChargedUseableCount": {
                    "a": _pos(view=(0, "u32")), "b": _pos(view=(4, "u32")),
                    "c": _pos(view=(8, "u32"))},
            },
        },
        "MultiChangeInfo": {
            "views": {"MultiChangeInfo._fixedMaterialDataList[]": {
                "item_info": _pos(view=(0, "u32")),
                "character_info": _pos(view=(4, "u32")),
                "gimmick_info": _pos(view=(8, "u32")),
                "enchant_level": _pos(view=(12, "u16")),
                "coupon_count": _pos(view=(14, "u64")),
                "count": _pos(view=(22, "u64")),
            }},
        },
        "NpcInfo": {
            "views": {
                "NpcInfo._dyeColorGroupDataList[]": {
                    "dye_color_group_key": _pos(view=(0, "u32")),
                    "dye_target_key": _pos(view=(4, "u32"))},
                "NpcInfo._dyeTextureSetDataList[]": {
                    "texture_set_lookup": _pos(view=(0, "u16")),
                    "dye_target_key": _pos(view=(2, "u32"))},
            },
        },
        "SkillInfo": {
            "views": {"SkillInfo._useResourceStatList[]": {
                "a": _pos(view=(0, "u8")), "stat_type": _pos(view=(0, "u8")),
                "b": _pos(view=(1, "u32")), "stat_hash": _pos(view=(1, "u32")),
                "c": _pos(view=(5, "u8")), "flag": _pos(view=(5, "u8")),
                "d": _pos(view=(6, "i64")), "value": _pos(view=(6, "i64")),
                "e": _pos(view=(14, "u32")), "hash2": _pos(view=(14, "u32")),
                "f": _pos(view=(18, "u32")), "hash3": _pos(view=(18, "u32")),
            }},
        },
        "StatusInfo": {
            "fields": {"stat_level_data": _pos("_statLevelData",
                                               transform="fixed24")},
        },
        "StringInfo": {"fields": {"buffer": "_buffer"}},
        "KnowledgeInfo": {"fields": {"isDefault": "_isDefault"}},
        "CharacterInfo": {
            "fields": {
                "upper_chart.group_lookup":
                    _pos("_upperActionChartPackageGroupName"),
                "lower_chart.group_lookup":
                    _pos("_lowerActionChartPackageGroupName"),
                "lookup_25": _pos("_skeletonVariationName"),
                "character_weight": _pos("_defaultActionActionIndex"),
                "default_action_action_index":
                    _pos("_defaultActionActionIndex"),
            },
        },
    },
}

#: Why the verified entries are verified (tests check each on the game's
#: bytes: tests/test_format3_207_storeinfo_game.py,
#: test_the_aliases_evidence_holds_on_the_games_bytes and
#: test_a_drop_sets_item_key_sets_both_copies).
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
}


def aliases_for(build: str) -> dict:
    """The alias tables of layout ``build`` (``{}`` when it has none)."""
    return ALIASES.get(build, {})
