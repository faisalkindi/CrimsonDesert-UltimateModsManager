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
* ``elements``: per shape of a plain list's elements
  (``Cls.field[].m4[]``), their number type;

* ``constants``: per list element shape, the members that hold one value
  on every element of the game's table: a new element that doesn't name
  one gets that value, with a note;
* ``whole``: per list element shape that is one struct (``in``), a new
  element names every member of it; a member in ``twins`` is taken from
  the game's elements that hold the same values as it at the members
  listed, when those all agree;

and ``__readers__``: per shared reader (the layout's ``ref`` name), the
same as ``members``, wherever the reader appears.

An entry is a path string, or a dict with ``path``/``view`` and any of
``type`` (declared number type; it replaces the guess from the game's
values), ``transform`` (``fixed24``: n is written as n << 24;
``zero_flag``: a yes (1) is a 0 there and a no (0) any other number;
``disc_tag``: ``"Disc0"`` is tag 0; ``f32bits``: an int is the raw bits
of a float32; ``f32list`` / ``u32list``: a fixed blob given as a list
of float32s / u32s), ``group`` (views of one value that hold one number
together: a write sets every view of the group), ``zero_ok`` (an
unproven name a new element may give as 0: its slot is 0 either way),
``only`` (the values that prove a name: a write of any other is refused,
``why`` saying what isn't known), ``case`` (the name is a member of one
case of a variant: it is known only where the nearest variant above
holds that tag), ``by`` (the tag of a variant below, and what the name is
for each tag it is known for), ``ref`` (the value is a key of that table:
another number is refused, but for 0 where ``none`` says the game holds it),
``whole_only`` (a change that makes the struct the name is in, which the
record didn't have, gives every member of it), ``spread`` (a list of
values that are members of their own: the names they are given to),
``fresh`` (with ``keep_ok``: the value
a name placed by position may give when a mod builds the whole struct),
and ``status``. ``"verified"`` (the default) is checked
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
    # keeps the DropInfo interior opaque). dropset_writer's names below
    # prove pre.m4/m6/m7 are the drop rate and amounts, but that DMM's
    # raw_b/raw_e/raw_f are those three is only DMM's grammar laid over
    # the 2.07 reader, so they stay refused.
    "raw_a": _pos("v.value.v.m1.pre.m3"),
    "raw_b": _pos("v.value.v.m1.pre.m4"),
    "raw_d": _pos("v.value.v.m1.pre.m5"),
    "raw_e": _pos("v.value.v.m1.pre.m6"),
    "raw_f": _pos("v.value.v.m1.pre.m7"),
    "raw_g": _pos("v.value.v.m1.pre.m8"),
}

_ITEM_ONLY = (
    "a drop's item key is proven only on drops of an item (case tag 0: on "
    "game 2.07.03 all 17,288 hold an iteminfo key there, twice); drops of "
    "other kinds hold another kind of key there (tag 4 gives a knowledge, "
    "not an item: all 1,681 hold a knowledgeinfo key) or 0 (tags 7, 15 and "
    "16: trust, gifts, living together), so no item key is written into "
    "them. The mod's author has to copy a drop that gives an item")

#: DMM's clone grammar for a drop's item key (NPC Wardrobe Unlocked):
#: both are the item key, held twice (see ``evidence``)
_DROP_DMM = {
    "raw_at_120": {"path": "v.value.v.m0",
                   "write_when": ["v.value.v.m1.tag", 0],
                   "why": _ITEM_ONLY},
    "variant.lookup": {"path": "v.value.v.m1.value",
                       "write_when": ["v.value.v.m1.tag", 0],
                       "why": _ITEM_ONLY},
    # the drop amounts, signed (see ``evidence``)
    "raw_40": {"path": "v.value.v.m1.pre.m6", "type": "i64"},
    "raw_48": {"path": "v.value.v.m1.pre.m7", "type": "i64"},
}

_DROP_ZERO = (
    "pre.m3 and pre.m5 are 0 on all 11,524 drops of game 2.07.03 whose set "
    "spells its drop out (see raw_56), so 0 is the only value known there "
    "and nothing shows which of the two a name is")
_DROP_TAG = (
    "the export names the drop's case twice, and on every drop it is known "
    "from (items) both are 0, so nothing shows what another value of one "
    "of them would mean")

#: the rest of DMM's names for a whole drop of an item. A set called
#: ``Item(a,b,c,d);`` holds one drop with m0 = a, pre.m8 = b, pre.m6 = c
#: and pre.m7 = d, on 11,524 of 11,524 (see ``evidence``)
_DROP_DMM |= {
    "raw_12": {"path": "v.value.v.m1.pre.m3", "only": [0],
               "why": _DROP_ZERO},
    "raw_16": "v.value.v.m1.pre.m4",
    "raw_32": {"path": "v.value.v.m1.pre.m5", "only": [0],
               "why": _DROP_ZERO},
    "raw_56": {"path": "v.value.v.m1.pre.m8", "type": "u16"},
    # the drop's three conditions: only "none" can be written
    "lookup_4": "v.value.v.m1.pre.m0",
    "lookup_6": "v.value.v.m1.pre.m1",
    "lookup_8": "v.value.v.m1.pre.m2",
    "dispatch_tag": {"path": "v.value.v.m1.tag", "only": [0],
                     "why": _DROP_TAG},
    "variant.tag": {"path": "v.value.v.m1.tag", "only": [0],
                    "why": _DROP_TAG},
}

_CONST_DROP = ("vanilla 1.13 holds one value here on all 3,875 joined drops, "
               "so no 2.07 location can be told apart from another")

#: dropset_writer's DropInfo names (dropsetinfo's ``drops[i].<name>``).
_DROP_OLD = {
    "item_key_dup": "v.value.v.m1.value",
    # proven by the sum/order oracle (see ``evidence``); the legacy
    # crossed pair (#491) goes where the old writer put its bytes
    "rates": "v.value.v.m1.pre.m4",
    # signed: trust losses hold negative amounts (see ``evidence``)
    "min_value": {"path": "v.value.v.m1.pre.m6", "type": "i64"},
    "max_amt": {"path": "v.value.v.m1.pre.m6", "type": "i64"},
    "max_value": {"path": "v.value.v.m1.pre.m7", "type": "i64"},
    "min_amt": {"path": "v.value.v.m1.pre.m7", "type": "i64"},
    "rates_100": {"status": "refuted", "derived": ["rates", 10000], "why": (
        "the slot after the rate, pre.m5, is 0 on every one of game "
        "2.07's 19,468 drops, while vanilla 1.13's rates_100 was the rate "
        "/ 10,000 (3,784 of 3,941 joined drops); no 2.07 location holds "
        "it (best pre.m6, 13.60%), so a write would change nothing the "
        "game reads as a rate")},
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

_MULTI_ZERO = (
    "a material's 30 bytes hold 0 at @4 and at @8 on all 58,718 materials of "
    "game 2.07.03, so nothing shows which of the two is the gimmick and "
    "which the character")
_REWARD = {
    "drop_set_info": {"view": [0, "u32"], "ref": "dropsetinfo"},
    "reward_tag_type_flag": {"view": [4, "u32"]},
    "repeat_count": {"view": [8, "u32"]},
}

_DROP_CHANCE = (
    "the game's own torches and lanterns that never drop hold 0 there, and "
    "no other value a mod gives has shown which of an equipment's seven "
    "rates each of these names is")
#: A character's equipment, 64 bytes: {u32 item, u32 drop set (one of the
#: two is 0), seven i64 rates}
_EQUIP_ITEM = {
    "equip_item_info": {"view": [0, "u32"], "ref": "iteminfo", "none": [0]},
    "p0": {"view": [8, "i64"], "only": [0], "why": _DROP_CHANCE},
    "p1": {"view": [16, "i64"], "only": [0], "why": _DROP_CHANCE},
}

_PIVOT_ZERO = ("the only value a mod has shown for it, and the one the "
               "game's pivots hold there when they have none")
#: an interaction's pivot in DMM's names (see ``evidence``). tag_b, vec_b
#: and tag_c would be m3 to m5, but nothing shows it.
_PIVOT = {
    "pivot_key_name_116": "m0",
    "tag_a": "m1",
    "vec_a": {"path": "m2", "transform": "f32list"},
    "vec_c": {"path": "m6", "transform": "f32list"},
    # 8 bytes, all ones when the pivot has no radius: written whole
    "target_goto_offset_radius": {"path": "m7", "only": [0], "why": (
        "no mod has shown yet how another radius is given")},
    "vec_e": {"spread": ["vec_e.0", "vec_e.1", "vec_e.2"]},
    **{f"vec_e.{i}": {"path": f"m{13 + i}", "type": "f32"}
       for i in range(3)},
    "raw_e_3": {"path": "m16", "type": "u32", "transform": "f32bits"},
    **{n: {"path": f"m{17 + i}", "only": [0], "why": _PIVOT_ZERO}
       for i, n in enumerate(("raw_f", "raw_f_1", "raw_g", "raw_g_1"))},
}

#: a vehicle's 16 seats: a u64 each, the number of the empty text in its
#: low half and the seat's bone in its high half; these are all the game's
#: vehicles hold (base and DLC)
_SEAT_BONES = [b << 32 | 0xEAC5E173 for b in (
    0xEAC5E173, 0xF882D467, 0xC392443C, 0xFEC912B8, 0x8B92AE0A, 0x8B811CD9,
    0x9C86528B, 0xC9DCB77F, 0x9A34FB70, 0x064907F6, 0x02D3CB21, 0x673EAD63,
    0x7C0DC294, 0x4BB8ACB2, 0x31A05E84, 0xE19AE7B8, 0x0D2975BE)]

#: ItemPriceInfo, 20 bytes: {u32 key, {u64 price, u32 sym_no, u32
#: item_info_wrapper}} (iteminfo_native_parser's names; DMM nests the
#: last three under ``price`` the same way)
_PRICE = {
    "key": {"view": [0, "u32"]},
    "price.price": {"view": [4, "u64"]},
    "price.sym_no": {"view": [12, "u32"]},
    "price.item_info_wrapper": {"view": [16, "u32"]},
}

#: EnchantStatChange, 12 bytes: {u32 stat, i64 change_mb}
_STAT = {"stat": {"view": [0, "u32"]}, "change_mb": {"view": [4, "i64"]}}
#: the same change in levels, 5 bytes
_STAT_LEVEL = {"stat": {"view": [0, "u32"]}, "change_mb": {"view": [4, "i8"]}}

_PREFAB_FLAGS = (
    "the PrefabData element ends in three u8 (m6, m7, m8). CDUMM's old "
    "reader calls m6 is_craft_material (100% of 12,534 joined elements of "
    "vanilla 2.03, 69 set on game 2.07.03) and DMM's export calls m6 "
    "use_gimmick_prefab and m7 is_craft_material; the only mod that names "
    "them (NPC Wardrobe Unlocked) writes 0 to both, so its data can't "
    "settle it. Only 0 is written (a new element's bytes there are 0 "
    "whichever slot the name is)")

#: DockingChildData's names (iteminfo_native_parser's order, then DMM's
#: two after it) whose 2.07 slot holds one value on every joined item,
#: or few others: placed by the reader's order of widths only
_DOCK_KEEP = {
    "character_key": "m1", "item_key": "m2",
    "attach_child_socket_name": "m4", "docking_equip_slot_no": "m6",
    "spawn_distance_level": "m7", "send_damage_to_parent": "m9",
    "is_body_part": "m10", "docking_type": "m11", "is_npc_only": "m14",
    "is_sync_break_parent": "m16", "hit_part": "m17",
    "detected_by_npc": "m18", "is_bag_docking": "m19",
    "enable_collision": "m20",
    "disable_collision_with_other_gimmick": "m21",
    "docking_slot_key": "m22", "inherit_summoner": "m23",
    "summon_tag_name_hash": "m24",
    # DMM's names of m14 (the old reader's is_npc_only) and of the
    # members the old reader doesn't have
    "player_condition": "m14", "owner_condition": "m15",
    "animation_root_bone_name": "m25",
}

#: What a mod that gives an item a whole docking block (all 27 members)
#: may put in each of those slots: the value all 452 blocks of game
#: 2.07.03 hold there. m13, m18 and m20 hold 1 on 37, 4 and 17 of them;
#: 0 is safe there whichever of the names is whose, since then all of
#: them are 0.
_DOCK_FRESH: dict[str, Any] = {
    "m1": 0, "m2": 0, "m4": "", "m6": 0xFFFF, "m7": 0xFFFFFFFF, "m9": 0,
    "m10": 0, "m11": 0, "m13": 0, "m14": 0, "m15": 0, "m16": 0, "m17": 0,
    "m18": 0, "m19": 0, "m20": 0, "m21": 1, "m22": "", "m23": 0,
    "m24": [0, 0, 0, 0], "m25": "",
}
_DOCK_CONST = (
    "the old reader's order of widths places it (its values agree there on "
    "392 of 392 items joined to vanilla 2.03; DMM's inherit_summoner and "
    "summon_tag_name_hash follow docking_slot_key as m23 and m24 follow "
    "m22), but the slot holds one value on all of them (detected_by_npc: "
    "4 set), so no value tells it from the other constant slots; only the "
    "value the slot already holds is taken")

_YES_NO = {"only": [0, 1], "why": "it is a yes or no"}
_SLOT_NONE = "no equipment slot of game 2.07.03 holds another value there"
#: An equipment slot of a character in DMM's names (the element is one
#: member, m0; see ``evidence``). m21, _changeableEquipSlot, has none.
_EQUIP_SLOT = {
    "etl_hashes": {"path": "m0.m0", "ref": "equiptypeinfo"},
    "name_hash": "m0.m1",
    "slot_index": "m0.m2",
    "field_u64": {"path": "m0.m3", "type": "u64"},
    "name_hash_2": {"path": "m0.m4", "only": [3938836851],
                    "why": _SLOT_NONE},
    "fields_u32": {"spread": [f"fields_u32.{i}" for i in range(4)], "why": (
        "it is four values; give them together in a new slot")},
    **{f"fields_u32.{i}": {"path": f"m0.m{5 + i}", "type": "u32"}
       for i in range(4)},
    "complex_u8": {"path": "m0.m9.category", "only": [0],
                   "why": _SLOT_NONE},
    "complex_u64": {"path": "m0.m9.index", "only": [0], "why": _SLOT_NONE},
    "complex_blob": {"path": "m0.m9.text", "only": [[]], "why": _SLOT_NONE},
    "tail_pad_u32": {"path": "m0.m10", "ref": "equiptypeinfo", "none": [0]},
    "slot_name_hash_116": {"path": "m0.m11", "type": "u32"},
    "dyeing_field_a_113": {"path": "m0.m12", "type": "u32"},
    "dyeing_field_b_113": {"path": "m0.m13", "type": "u16"},
    "is_hide_equip_in_dyeing_process_113": {"path": "m0.m14", **_YES_NO},
    **{f"tail_byte_{6 + i}": {"path": f"m0.m{15 + i}", **_YES_NO}
       for i in range(5)},
    "equip_save_type_204": {"path": "m0.m20", "only": [0, 1, 2],
                            "why": _SLOT_NONE},
}

#: _itemPushInventoryContentsType's twelve u16: which slot of the twelve
#: is which kind of push isn't shown, so only the two DMM's exports set
#: are named, and only with a value an item of the game holds there
#: an element of the inventory's two item type lists, {u16 item group or 0,
#: u8 item type} (see ``evidence``)
_PUSHABLE = {"item_group": {"view": [0, "u16"], "ref": "itemgroupinfo",
                            "none": [0]},
             "item_type": {"view": [2, "u8"]}}
_PUSHABLE_VIEWS = {"InventoryInfo._pushableItemTypeList[]": _PUSHABLE,
                   "InventoryInfo._excludedItemTypeList[]": _PUSHABLE}

_PUSH_ONLY = "no item of game 2.07.03 holds another value there"
_PASSIVE = ("it is empty on every enchant level of game 2.07.03, so nothing "
            "shows what the game does with one")

_DYE_SLOT = (
    "each of a sub-mesh's three dye slots is 0 to 11, or 255 for none, on "
    "all 6,955 sub-meshes of game 2.07.03")
_DYE_FLAG = "it is 0 or 1 on all 6,955 sub-meshes of game 2.07.03"
#: A sub-mesh of partprefabdyeslotinfo: m1's three bytes are its dye
#: slots, m5's byte k says whether dye slot k has grime (a byte is set
#: only for a slot the sub-mesh uses, on all 6,955) and m5's last byte is
#: 255 everywhere. That places use_dye_grime_3 to _11, and leaves slots 0
#: to 2 for flag_d to flag_f. The letters a to c and d to f follow the
#: order of the bytes; the game's data can't show the order within those
#: two threes, so the Apply says so (``letters``).
_DYE_SUBMESH = {
    "name": "m0",
    **{f"flag_{c}": {"path": "m1", "view": [i, "u8"],
                     "only": [*range(12), 255], "why": _DYE_SLOT}
       for i, c in enumerate("abc")},
    "texture_a": "m2", "texture_b": "m3", "texture_c": "m4",
    **{n: {"path": "m5", "view": [i, "u8"], "only": [0, 1],
           "why": _DYE_FLAG}
       for i, n in enumerate(("flag_d", "flag_e", "flag_f",
                              *(f"use_dye_grime_{k}"
                                for k in range(3, 12))))},
    "flag_g_112": {"path": "m5", "view": [12, "u8"], "only": [255], "why": (
        "it is 255 on all 6,955 sub-meshes of game 2.07.03")},
    "model_property_list": "m6",
}

_SPAWN_RAW = (
    "DMM's raw_a..raw_g name bytes of game 2.07's spawn element that no "
    "CDUMM reader and no mod's values place: the element is a 38-byte "
    "block and five lists (the first, of 15-member spline elements, is "
    "DMM's spline_list); on 2.07.03's 164 elements the block has four "
    "bytes that ever hold 1 (@4, @8, @33, @35: raw_a and raw_b's where "
    "== 1 fits each) and one float in raw_e's guard range (50.0 @16, on "
    "61), and BrizMod gives only guards and factors, no value to join")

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

def _buff_body(cases: dict[int, dict]) -> dict:
    """A name of a skill buff's body: its place by the buff's kind."""
    return {"path": "m0.value.value", "by": ["m0.value.tag", cases],
            "why": "the body's fields differ per buff kind"}


_LEVEL = {"experience": {"path": "m0", "view": [4, "u64"]}}

#: the members every skill buff has, in the order they are read
_BUFF_BASE = (
    "id", "name_id", "flags_a", "flags_b", "qword_a", "qword_b", "qword_c",
    "asset_path", "category", "by58", "lookup_a_60", "lookup_b_62",
    "lookup_c_64", "lookup_d_66", "by68", "by69", "lookup_88", "lookup_90",
    "carray_u16", "u32_at128", "u32_at72", "u32_at76", "u32_at80",
    "u32_at84", "carray_u32", "by132", "u32_at136")
_STATUS = {"view": [0, "u32"], "ref": "statusinfo"}
_SUMMON = "m0.value.value.m0"
#: a buff of a skill's level (see ``evidence``)
_SKILL_BUFF = {
    "absent_flag": {"path": "m0.tag", "only": [0],
                    "why": "every buff of the game's skills is there"},
    **{f"base.{n}": f"m0.value.pre.m{i}" for i, n in enumerate(_BUFF_BASE)},
    "variant.body.f00": _buff_body({
        3: _STATUS, 5: _STATUS, 12: _STATUS,
        79: {"view": [0, "u32"], "ref": "buffinfo"}}),
    "variant.body.f01": _buff_body({
        3: {"view": [4, "i64"]}, 12: {"view": [4, "i64"]},
        79: {"view": [4, "i32"]}}),
    "variant.body.f01.field_0": _buff_body({5: {"view": [4, "i64"]}}),
    "variant.body.f01.field_8": _buff_body({5: {"view": [12, "i64"]}}),
    # a summon's names are its offsets in the game's memory
    "variant.body.u32_24": _buff_body({
        10: {"path": f"{_SUMMON}.m2", "ref": "characterinfo"}}),
    "variant.body.u32_40": _buff_body({
        10: {"path": f"{_SUMMON}.m4", "view": [8, "u32"]}}),
    "variant.body.u8_64": _buff_body({
        10: {"path": f"{_SUMMON}.m9", "only": [0, 1, 2]}}),
    "variant.body.u64_72": _buff_body({
        10: {"path": f"{_SUMMON}.m12", "type": "u64"}}),
}

#: a skill resource-stat element (u8, u32, u8, i64, u32, u32) and a
#: 28-byte buff value (u32 key, i64 value, i64 min, i64 max), as
#: [offset, width] (see ``evidence``: SkillInfo._buff_data_raw)
_STAT22 = [[0, 1], [1, 4], [5, 1], [6, 8], [14, 4], [18, 4]]
_BUFF28 = [[0, 4], [4, 8], [12, 8], [20, 8]]

ALIASES: dict[str, dict] = {
    "2.07": {
        "__readers__": {
            "sub_1424B1080": _DROPINFO,
            # a condition's nodes, wherever a condition is (see
            # condition_tree_207)
            "cond.logic": {"tree": {
                "path": "v.value.m0.value.m0", "when": ["v.tag", 1],
                "why": "the game has no condition there to change"}},
        },
        "StoreInfo": {
            "members": {"StoreInfo._stockDataList[]": _STOCK_ROW},
        },
        "DropSetInfo": {
            "fields": {
                "drops": "_list",
                # a count: a u32, 0..9 on game 2.07.03's 15,421 sets, so a
                # negative value isn't wrapped into a huge count (the type
                # holds for every name of the field: drop_roll_count, ...)
                "_dropRollCount": {"path": "_dropRollCount", "type": "u32"},
                # DMM's text condition; only the empty one (see
                # ``evidence``)
                "drop_condition_string": {"path": "_dropConditionString",
                                          "transform": "empty_hash"},
            },
            # The element is one member, m0: the DropInfo reader.
            "members": {"DropSetInfo._list[]": {
                k: (f"m0.{v}" if isinstance(v, str)
                    else {**v, "path": f"m0.{v['path']}",
                          **({"write_when": [f"m0.{v['write_when'][0]}",
                                             v["write_when"][1]]}
                             if "write_when" in v else {})}
                    if "path" in v else v)
                for k, v in {**_DROPINFO, **_DROP_OLD, **_DROP_DMM}.items()}},
            # A whole-list set in DMM's export names five members of
            # each drop: a drop this set already holds (same key) keeps
            # the game's other bytes, and a new item drop is completed
            # as every 2.07 item drop is (see ``evidence``)
            "list_sets": {"DropSetInfo._list[]": {
                "key": ["m0.v.value.v.m0", "item_key"]}},
            "new_elements": {"DropSetInfo._list[]": {
                "tag": "m0.v.value.v.m1.tag",
                "key": "m0.v.value.v.m0",
                "payload": "m0.v.value.v.m1.value",
                "name": "item_key",
                "fill": ["m0.v.value.v.m1.pre.m8", 65535],
                "count_field": "_dropRollCount",
                "why": ("65,535 on all 5,387 drops of the sets with more "
                        "than one drop or a roll count; 0..10 on 11,785 "
                        "one-drop unrolled sets, 65,535 on 2,296")}},
            # the set's total is the sum of its drops' rates (see
            # ``evidence``): a mod that changes the rates doesn't set it
            "totals": {"_totalDropRate": ["_list", "m0.v.value.v.m1.pre.m4"]},
        },
        "GimmickInfo": {
            # DMM groups the fields after the gimmick's body as "tail."
            "fields": {"tail.drop_info_data_list": "_dropInfoDataList",
                       "tail.buyable_drop_item": "_buyableDropItem"},
            # the element's m0 is the DropInfo reader dropsetinfo's drops
            # use (sub_141C4D390 -> s708), so its amounts are the same
            "members": {"GimmickInfo._dropInfoDataList[]": {
                "min_value": {"path": "m0.v.m1.pre.m6", "type": "i64"},
                "max_value": {"path": "m0.v.m1.pre.m7", "type": "i64"},
            }, "GimmickInfo._buyableDropItem": {
                "min_value": {"path": "v.m1.pre.m6", "type": "i64"},
                "max_value": {"path": "v.m1.pre.m7", "type": "i64"},
            }},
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
            "members": {"EquipInfo._list[]": _EQUIP_SLOT},
            # a new slot names every member but m21, which it takes from
            # the game's slots with the same m1 and m8
            "whole": {"EquipInfo._list[]": {
                "in": "m0", "twins": {"m21": ["m1", "m8"]},
                "own": ["m1", "m2", "m11"]}},
        },
        "InteractionInfo": {
            "fields": {"cond_data_list": "_interactionConditionDataList"},
            "members": {"InteractionInfo._interactionConditionDataList[]": {
                "cond_a": "m1.m0", "cond_b": "m1.m1",
            }, "InteractionInfo._interactionPivotList[]": {
                # the writer's values are a float32's bits
                "raw_b": {"path": "m11", "type": "u32",
                          "transform": "f32bits"},
                # proven through game 2.06 (see ``evidence``)
                "raw_a": {"path": "m10", "type": "u32",
                          "transform": "f32bits"},
                **_PIVOT,
            }},
        },
        "AIDialogStringInfo": {
            "fields": {"dialog_map": "_aiDialogTextList"},
            "members": {
                "AIDialogStringInfo._aiDialogTextList[]": {
                    "outer_key": {"path": "m0", "ref": "dialogvoiceinfo",
                                  "none": [0]},
                    "localized_entries": "m1"},
                "AIDialogStringInfo._aiDialogTextList[].m1[]": {
                    "inner_key": "m0.m0",
                    "condition_keys": "m0.m1",
                    "flag": {"path": "m0.m2", "only": [0], "why": (
                        "every line of the game's dialogs holds 0 there")},
                    "lookup": {"path": "m0.m3", "type": "u32"},
                    "text": "m0.m4"}},
            # a new line names all of its values
            "whole": {"AIDialogStringInfo._aiDialogTextList[].m1[]": {
                "in": "m0", "twins": {}}},
        },
        "InventoryInfo": {
            # Renames to the layout's own names (the names are the
            # evidence); the values were rebalanced, see ``evidence``.
            "fields": {"default_slots": "_defaultSlotCount",
                       "max_slots": "_maxSlotCount",
                       "need_save_slots": _pos("_needSaveSlotCount", why=(
                           "vanilla 1.15's u16 is 0 on all 20 records, "
                           "game 2.07's 8-bit _needSaveSlotCount holds 0 "
                           "on only 25% of them: the old value proves "
                           "nothing about the place"))},
            "views": _PUSHABLE_VIEWS,
        },
        "ItemInfo": {
            "fields": {
                # the old scalar names of the a/b/c triplets
                "cooltime": "_cooltime.a",
                "cooltime.a": "_cooltime.a",
                "cooltime.b": "_cooltime.b",
                "cooltime.c": "_cooltime.c",
                "max_charged_useable_count": "_maxChargedUseableCount.a",
                "max_charged_useable_count.a": "_maxChargedUseableCount.a",
                "max_charged_useable_count.b": "_maxChargedUseableCount.b",
                "max_charged_useable_count.c": "_maxChargedUseableCount.c",
                "unk_post_cooltime_a": "_cooltime.b",
                "unk_post_cooltime_b": "_cooltime.c",
                "unk_post_max_charged_a": "_maxChargedUseableCount.b",
                "unk_post_max_charged_b": "_maxChargedUseableCount.c",
                # iteminfo_native_parser's names for layout fields its
                # spelling doesn't reach (derived, see ``evidence``)
                "convert_item_info_by_drop_npc": "_convertItemInfoByDropNPC",
                "equipable_hash": "_equipAbleHash",
                # an old yes or no the game keeps as a number
                "is_important_item": {"path": "_lostItemRecoveryType",
                                      "transform": "zero_flag"},
                "destroy_effec_info": "_destroyEffectInfo",
                "unk_pre_repair_20_b": "_maxEndurance",
                "push_inventory_type_0_116":
                    "_itemPushInventoryContentsType.type_0",
                "push_inventory_type_2_116":
                    "_itemPushInventoryContentsType.type_2",
            },
            # iteminfo_native_parser's DropDefaultData, the names DMM's
            # socket mods write (derived, see ``evidence``)
            "members": {
                "ItemInfo._dropDefaultData": {
                    "drop_enchant_level": "m0",
                    "socket_item_list": "m1",
                    "add_socket_material_item_list": "m2",
                    "default_sub_item": "m3",
                    "socket_valid_count": "m4",
                    "use_socket": "m5",
                },
                # EnchantData: the element is one member, m0
                "ItemInfo._enchantDataList[]": {
                    "level": "m0.m0",
                    "enchant_stat_data": "m0.m1",
                    "buy_price_list": "m0.m2",
                    "equip_buffs": "m0.m3",
                    "equip_passive_buffs": {"path": "m0.m4", "only": [[]],
                                            "why": _PASSIVE},
                    "item_effect_info": "m0.m5",
                    "unk_u32_112": {"path": "m0.m5", "only": [0], "why": (
                        "it is the enchant level's item effect, and no "
                        "level of game 2.07.03 has one")},
                },
                "ItemInfo._enchantDataList[].m0.m1": {
                    "max_stat_list": "m0",
                    "regen_stat_list": "m1",
                    "stat_list_static": "m2",
                    "stat_list_static_level": "m3",
                },
                "ItemInfo._patternDescriptionDataList[]": {
                    "pattern_description_info": "m0",
                    "param_string_list": "m1",
                },
                # the same reader's four lists follow the two numbers
                "ItemInfo._sharpnessData": {
                    "max_sharpness": {"path": "m0", "whole_only": True},
                    "craft_tool_info": {
                        "path": "m1", "only": [40000, 40001], "why": (
                            "no item of game 2.07.03 names another craft "
                            "tool there"), "whole_only": True},
                    **{f"stat_data.{name}": {"path": f"m{2 + i}",
                                             "whole_only": True}
                       for i, name in enumerate((
                           "max_stat_list", "regen_stat_list",
                           "stat_list_static", "stat_list_static_level"))},
                },
                # LocalizableString: DMM's "default" is the text
                # (only text equal to str(index): see ``evidence``)
                "ItemInfo._itemName": {"default": {
                    "path": "text", "check": "text_is_index"}},
                "ItemInfo._itemDesc": {"default": {
                    "path": "text", "check": "text_is_index"}},
                # DockingChildData: the names whose values vary are proven
                # (see ``evidence``); the others hold one value on every
                # item and take only that value
                "ItemInfo._dockingChildData": {
                    "gimmick_info_key": "m0",
                    "attach_parent_socket_name": "m3",
                    "docking_tag_name_hash": {"path": "m5",
                                              "transform": "u32list"},
                    "is_item_equip_docking_gimmick": "m8",
                    "is_summoner_team": "m12",
                    # below the bar: only the value m13 holds is taken
                    "is_player_only": _pos("m13", keep_ok=True,
                                           fresh=_DOCK_FRESH["m13"], why=(
                        "m13 holds the old reader's is_player_only on 392 of "
                        "392 items joined to vanilla 2.03, but only 35 are "
                        "off the commonest value, under the 50 a two-valued "
                        "flag needs (the next best slot holds 357 of 392), "
                        "so only the value m13 already holds is taken")),
                    **{name: _pos(path, keep_ok=True, why=_DOCK_CONST,
                                  fresh=_DOCK_FRESH[path],
                                  **({"transform": "u32list"}
                                     if path == "m24" else {}))
                       for name, path in _DOCK_KEEP.items()},
                    # the last value the game reads (see ``evidence``)
                    "use_cool_time": {"path": "m26", "only": [0, 1],
                                      "why": "it is a yes or no",
                                      "whole_only": True},
                },
                "ItemInfo._itemIconList[]": {
                    "icon_path": "m0.m0",
                    "unk_a": "m0.m1",
                    "highlight_icon_path": "m0.m1",
                    "check_exist_sealed_data": {
                        "path": "m0.m2", "only": [0, 1],
                        "why": "it is a yes or no"},
                    "gimmick_state_list": "m0.m3",
                    "check_usable": {"path": "m0.m4", "only": [0, 1],
                                     "why": "it is a yes or no"},
                },
                "ItemInfo._prefabDataList[]": {
                    "scale": {"path": "m0", "transform": "f32list"},
                    "prefab_names": "m1",
                    "animation_path_list": "m2",
                    "equip_slot_list": "m3",
                    "tribe_gender_list": "m4",
                    # the element's one 4-byte member
                    "unk_prefab_hash": "m5",
                    "docking_prefab_switch_name": "m5",
                    "prefab_data_type": "m8",
                    "unk_flag_c": "m8",
                    "use_gimmick_prefab": _pos("m6", zero_ok=True,
                                               slots=["m6", "m7"],
                                               why=_PREFAB_FLAGS),
                    "is_craft_material": _pos("m7", zero_ok=True,
                                              slots=["m6", "m7"],
                                              why=_PREFAB_FLAGS),
                    "unk_flag_b": "m7",
                },
            },
            # A whole-list set in DMM's PrefabData export, which lists the
            # elements whose m8 isn't 3 and names four members: the hidden
            # elements stay as they are, and a new element takes the
            # members it doesn't name from the game's element of the same
            # prefab (see ``evidence``)
            # the member older exports don't have: one value on every
            # element (_dockingPrefabSwitchName, "no name")
            "constants": {"ItemInfo._prefabDataList[]": {"m5": 3938836851}},
            "list_sets": {"ItemInfo._prefabDataList[]": {
                "hidden": ["m8", 3],
                "unless_named": ["prefab_data_type", "unk_flag_c", "m8",
                                 "scale", "m0", "unk_prefab_hash",
                                 "docking_prefab_switch_name", "m5"],
                "template": ["m1", "prefab_names"],
            }},
            "views": {
                # the 12-byte SocketMaterialItem: {u32 item, u64 value}
                "ItemInfo._dropDefaultData.m2[]": {
                    "item": {"view": [0, "u32"]},
                    "value": {"view": [4, "u64"]},
                },
                "ItemInfo._priceList[]": _PRICE,
                "ItemInfo._enchantDataList[].m0.m2[]": _PRICE,
                "ItemInfo._enchantDataList[].m0.m1.m0[]": _STAT,
                "ItemInfo._enchantDataList[].m0.m1.m1[]": _STAT,
                "ItemInfo._enchantDataList[].m0.m1.m2[]": _STAT,
                "ItemInfo._enchantDataList[].m0.m1.m3[]": _STAT_LEVEL,
                "ItemInfo._sharpnessData.m2[]": _STAT,
                "ItemInfo._sharpnessData.m3[]": _STAT,
                "ItemInfo._sharpnessData.m4[]": _STAT,
                "ItemInfo._sharpnessData.m5[]": _STAT_LEVEL,
                "ItemInfo._itemPushInventoryContentsType": {
                    "type_0": {"view": [0, "u16"], "why": _PUSH_ONLY,
                               "only": [1, 2, 3, 4, 5, 9, 13, 14]},
                    "type_2": {"view": [4, "u16"], "why": _PUSH_ONLY,
                               "only": [1, 2, 3, 8, 13, 255]},
                },
                "ItemInfo._enchantDataList[].m0.m3[]": {
                    "buff": {"view": [0, "u32"]},
                    "level": {"view": [4, "u32"]},
                },
                "ItemInfo._equipPassiveSkillList[]": {
                    "skill": {"view": [0, "u32"]},
                    "level": {"view": [4, "u32"]},
                },
                # one value held three times (see ``evidence``): a set of
                # any of a/b/c sets all three
                "ItemInfo._cooltime": {
                    k: {"view": [o, "u64"], "group": "abc"}
                    for k, o in (("a", 0), ("b", 8), ("c", 16))},
                "ItemInfo._maxChargedUseableCount": {
                    k: {"view": [o, "u32"], "group": "abc"}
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
                # the body's fields differ per buff kind. 104:
                # VaryCustomIntInGameContentsBuffData (old tag 105); 12:
                # {u32 statusinfo key, i64 amount, 16 bytes} (see ``evidence``)
                "data.variant.body.f00": {
                    "path": "m1.value.value.v",
                    "by": ["m1.value.tag", {
                        104: {"view": [0, "u8"]},
                        12: {"view": [0, "u32"], "ref": "statusinfo"}}],
                    "why": "the body's fields differ per buff kind"},
                "data.variant.body.f01": {
                    "path": "m1.value.value.v",
                    "by": ["m1.value.tag", {
                        104: {"view": [1, "u32"]},
                        12: {"view": [4, "i64"]}}],
                    "why": "the body's fields differ per buff kind"},
            }},
        },
        "ItemUseInfo": {
            "fields": {"base.group_id": "_itemUseInfoData.value.m0.group_id"},
            "views": {"ItemUseInfo._itemUseInfoData.m0": {"group_id": {
                "view": [14, "u32"], "only": [
                    0, 41248863, 1833778307, 1963713749, 2168897676,
                    2241146584, 2298217877, 2834073798],
                "why": ("those are the groups the game's own item uses are "
                        "in, and 0 is no group")}}},
        },
        "MultiChangeInfo": {
            "views": {"MultiChangeInfo._fixedMaterialDataList[]": {
                "item_info": {"view": [0, "u32"]},
                "gimmick_info": {"view": [4, "u32"], "only": [0],
                                 "why": _MULTI_ZERO},
                "character_info": {"view": [8, "u32"], "only": [0],
                                   "why": _MULTI_ZERO},
                "count": {"view": [12, "u64"]},
                "coupon_count": {"view": [20, "u64"]},
                "enchant_level": {"view": [28, "u16"]}}},
        },
        "NpcInfo": {
            "views": {
                # one u64 on 2.07: the old {u32 key, u32 target} packed
                "NpcInfo._dyeColorGroupDataList[]": {
                    "dye_color_group_key": {"view": [0, "u32"]},
                    "dye_target_key": {"view": [4, "u32"]}},
                "NpcInfo._dyeTextureSetDataList[]": {
                    "texture_set_lookup": {"view": [0, "u16"]},
                    "dye_target_key": {"view": [2, "u32"]}},
            },
        },
        "QuestInfo": {
            # the struct's only condition
            "members": {"QuestInfo._factionStateData": {
                "player_condition_info": "m1"}},
        },
        "SkillInfo": {
            # DMM writes buff_level_list[level][buff]
            "levels": {"SkillInfo._buffLevelList[]": "m0"},
            "members": {"SkillInfo._buffLevelList[].m0[]": _SKILL_BUFF},
            "cased": {"SkillInfo._buffLevelList[].m0[]": {
                "case": "base.tag", "kind": "variant.type",
                "present": "m0.tag", "tag": "m0.value.tag",
                "optional": ["absent_flag"],
                "cases": {79: "ChangeBuffLevelBuffData"}}},
            # DMM's raw hex of a run of the record ('old' -> 'new'): each
            # change is placed by the bytes around it (see ``evidence``)
            "raw_fields": {"_buff_data_raw": {
                "context": 12,
                # where a change is looked for when the bytes around it
                # reach into something the game changed: a cost, or a buff
                # (whose kind's number may have moved, and whose empty
                # condition was a number in older versions)
                "parts": {
                    "_useResourceStatList[]": {"number": [6, 8]},
                    "_useDriverResourceStatList[]": {"number": [6, 8]},
                    "_buffLevelList[].m0[]": {
                        "text": "m0.value.pre.m7",
                        "free": "m0.value.tag",
                        "was": ["m0.value.pre.m10", "00", "48feffff"]}},
                # the numbers of the fixed blobs a raw change lands in, by
                # the blob's place (variant cases as @tag) and width:
                # [offset, width] each (see ``evidence``)
                "numbers": {
                    f"{place}#{w}": parts
                    for place, w, parts in (
                        ("_useResourceStatList[]", 22, _STAT22),
                        ("_useDriverResourceStatList[]", 22, _STAT22),
                        ("_buffLevelList[].m0[].m0@0@12", 28, _BUFF28),
                        ("_buffLevelList[].m0[].m0@0@21", 28, _BUFF28))},
            }},
            "views": {"SkillInfo._useResourceStatList[]": {
                # constant (3), proven by the element's byte identity
                "a": {"view": [0, "u8"]}, "stat_type": {"view": [0, "u8"]},
                "b": {"view": [1, "u32"]}, "stat_hash": {"view": [1, "u32"]},
                "c": {"view": [5, "u8"]}, "flag": {"view": [5, "u8"]},
                "d": {"view": [6, "i64"]}, "value": {"view": [6, "i64"]},
                "e": {"view": [14, "u32"]}, "hash2": {"view": [14, "u32"]},
                "f": {"view": [18, "u32"]}, "hash3": {"view": [18, "u32"]},
                "lookup_b": {"view": [1, "u32"]},
                "lookup_e": {"view": [14, "u32"]},
                "lookup_f": {"view": [18, "u32"]},
            }},
        },
        "SubLevelInfo": {
            "fields": {f"exp_{c}": f"_exp.exp_{c}" for c in "abc"},
            "views": {"SubLevelInfo._exp": {
                f"exp_{c}": {"view": [8 * i, "u64"]}
                for i, c in enumerate("abc")}},
        },
        "VehicleInfo": {
            "fields": {f"vehicle_seat_data_{i:02}":
                       f"_vehicleSeatDataList.seat_{i}" for i in range(16)},
            "views": {"VehicleInfo._vehicleSeatDataList": {
                f"seat_{i}": {"view": [8 * i, "u64"], "only": _SEAT_BONES,
                              "why": "it names the bone a rider sits on"}
                for i in range(16)}},
        },
        "MissionInfo": {
            # DMM shows a branch's wait as execute_stage_list[n].raw_b
            "moved": {"_executeStageList": {
                "members": ["raw_b"], "to": "_branchMissionList"}},
            "views": {"MissionInfo._branchMissionList[]": {
                "raw_b": {"view": [12, "u32"]}}},
            # DMM's UI description names, by the kind of key each slot
            # holds (see ``evidence``)
            "members": {"MissionInfo._uiDesc": {
                "lookup_b": {"path": "m0", "view": [16, "u32"]},
                "list_a": "m1",
                "flag_a": {"path": "m6", "view": [0, "u8"],
                           "only": [0, 1, 2, 3, 4], "why": (
                               "it is the kind of the mission on the map")},
            }},
        },
        "SpawningPoolAutoSpawnInfo": {
            "members": {
                "SpawningPoolAutoSpawnInfo._spawnList[]": {
                    name: {"status": "unprovable", "why": _SPAWN_RAW}
                    for name in ("raw_a", "raw_b", "raw_c", "raw_d",
                                 "raw_e", "raw_f", "raw_g", "spline_list")},
            },
        },
        "StatusInfo": {
            # 1.13 stored n << 24; 2.07 stores n itself (no transform)
            "fields": {"stat_level_data": "_statLevelData"},
        },
        "StringInfo": {
            "fields": {"buffer": "_buffer"},
            # beyond the rules every table's new records are held to
            # (``record_fields_207``)
            "new_record": {"only": {"_isBlocked": [0]}},
        },
        "PartPrefabDyeSlotInfo": {
            "members": {
                "PartPrefabDyeSlotInfo._subMeshList[]": _DYE_SUBMESH},
            "new_record": {
                "only": {"_isBlocked": [0]},
                "letters": (
                    "_subMeshList", ["flag_a", "flag_b", "flag_c", "flag_d",
                                     "flag_e", "flag_f"])},
        },
        "KnowledgeInfo": {"fields": {"isDefault": "_isDefault"}},
        "CharacterInfo": {
            # what a character gives for a present or a piece of news (see
            # ``evidence``)
            "members": {
                "CharacterInfo._characterFriendlyItemDataList[]": {
                    "reward_friendly": {"path": "m2", "view": [4, "i64"]},
                    "reward_affinity": {"path": "m2", "view": [12, "i64"]}},
                "CharacterInfo._characterFriendlyKnowledgeDataList.v": {
                    **{f"knowledge_list_{i}": f"m{i}" for i in range(2)},
                    "knowledge_list_2": {"path": "m2", "only": [[]], "why": (
                        "it is empty on every character of the game, so "
                        "what it holds isn't known")}},
                # (a level by its index, and one a list op reaches)
                "CharacterInfo._characterLevelDataList[]": _LEVEL,
                "CharacterInfo._characterLevelDataList.v.v[]": _LEVEL,
            },
            "views": {**{
                f"CharacterInfo._characterFriendlyKnowledgeDataList.v.m{i}[]":
                {"reward_friendly": {"view": [9, "i64"]},
                 "reward_affinity": {"view": [17, "i64"]}}
                for i in range(2)
            },
                # (an element by its index, and one of the whole list)
                "CharacterInfo._characterRewardDataList[]": _REWARD,
                "CharacterInfo._characterRewardDataList.v.v[]": _REWARD,
                "CharacterInfo._equipItemInfoList[]": _EQUIP_ITEM,
                "CharacterInfo._equipItemInfoList.v[]": _EQUIP_ITEM},
            # DMM's character-copy names, proven by the values the mods copy
            # (Damian's and Kliff's own, see ``evidence``)
            "fields": {
                "upper_chart.group_lookup":
                    "_upperActionChartPackageGroupName",
                "lower_chart.group_lookup":
                    "_lowerActionChartPackageGroupName",
                "lookup_24": "_skeletonName",
                "character_weight": "_defaultActionActionIndex",
                "default_action_action_index": "_defaultActionActionIndex",
                "f36": "_gender",
                **{name: {"path": "_skeletonVariationName",
                          "ref": "stringinfo", "none": [3938836851],
                          "gone": True}
                   for name in ("lookup_25", "_skeletonVariationName")},
                **{name: {"path": "_appearanceName", "ref": "stringinfo",
                          "gone": True}
                   for name in ("lookup_22", "_appearanceName")},
                "flag_c": {"status": "unprovable", "why": (
                    "the one mod that names it gives 2, Damian's value in "
                    "three fields Kliff holds otherwise on game 2.07.03 "
                    "(_gender, _skillPointOwnerType, _playerIndex). The "
                    "mod's own note calls it a 'u8 gender enum', but that "
                    "is its author's label, and CDUMM's 1.07.00 writer "
                    "(characterinfo_writer) reads flag_c and the gender "
                    "byte (7.6's f36, block+66) at two different places, "
                    "so which 2.07 field it is isn't shown")},
            },
            # DMM 7.6's export renamed the action-chart slots to the
            # names of other fields (appearance_name, character_prefab_path
            # are real 2.07 fields too). It is told by names only it uses:
            # lookup_24 and f36 are in all three 7.6 mods and not in the
            # older export (which names those values skeleton_name and
            # flag_c); a mod that names either uses 7.6's names throughout
            "grammars": {"dmm76": {
                "markers": ["lookup_24", "f36"],
                "fields": {
                    "skeleton_name": "_characterGamePlayDataName",
                    "appearance_name": "_upperActionChartPackageGroupName",
                    "character_prefab_path":
                        "_lowerActionChartPackageGroupName",
                },
            }},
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
    "DropSetInfo._list[] raw_16, raw_56": (
        "11,524 of 2.07.03's sets are called Item(a,b,c,d); and hold one "
        "drop: its item is a, pre.m8 is b, pre.m6 is c and pre.m7 is d on "
        "every one. b is the enchant level: a refining recipe takes an item "
        "at level n (the material's enchant_level) and gives a set with the "
        "same item at level n + 1 (81 recipes go from 0 straight to a "
        "level from 2 to 10). pre.m4 is the rate, the "
        "1,000,000 each such set's _totalDropRate holds"),
    "MultiChangeInfo._fixedMaterialDataList[]": (
        "on 2.07.03's 58,718 materials @0 is 0 or an item; @12 is above 0 "
        "and @20 is 0 on the 54,666 that name an item, and @12 is 0 and @20 "
        "is 1 on the 4,052 that name none (the coupons); @28 is 0 to 10, "
        "the item's enchant level, which the recipe raises (see raw_56)"),
    "StringInfo, PartPrefabDyeSlotInfo new_record": (
        "a record's key is the hash (hashlittle, 0xC5EDE) of its text: "
        "_buffer on 33,866 of 33,866 strings, _meshFileName on 1,703 of "
        "1,703 dye slot records; no string has a name, and every dye slot "
        "record is called what its mesh file is"),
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
    "DropSetInfo._list[] (list_sets, new_elements)": (
        "measured on game 2.07.03 dropsetinfo: the four DropSets mods' "
        "'drops' sets name item_key, rates, rates_100, min_amt and "
        "max_amt only, and 3,726 of 3,783 (27647318), 3,600 of 3,741 "
        "(mod-5x) and 3,080 of 3,218 (v6) of their drops name a key the "
        "set already holds (520 of 27647318's are drops of other kinds: "
        "tag 4, 1, 6, 9, ...), so those are built from the set's own drop. "
        "A new item drop (case tag 0) is completed as all 17,288 of 2.07's "
        "are: its key twice (m0 and the case payload) and pre.m8 = 65,535 "
        "(all 5,387 drops of sets with more than one drop or a roll count; "
        "one-drop unrolled sets hold 0..10 on 11,785 and 65,535 on 2,296, "
        "so a new drop there is refused). pre.m3 and pre.m5 are 0 and the "
        "conditions pre.m0..m2 absent on 17,288, 17,288, 17,173, 16,507 and "
        "17,288 item drops, the bytes a new element starts with"),
    "DropSetInfo._list[].rates/min_value/max_value": (
        "derived, sum/order oracle (tools/derive_aliases_207.py "
        "oracle_dropset; tests/test_table_aliases_207_oracles.py): on game "
        "2.07 the m4 of a set's drops add up to _totalDropRate on 15,417/"
        "15,417 sets and m6 <= m7 on 19,468/19,468 drops; on vanilla 1.13 "
        "the rates add up to 1,000,000 on 14,099/14,571 sets and min <= max "
        "on 17,920/17,920 drops. Joined by set name and item key (3,941 "
        "drops): rates = pre.m4 on 98.40% (no other int above 0%), min = "
        "pre.m6 and max = pre.m7 on 95.31% (crossed: 67.4%); on the sets "
        "whose min and max all hold, rates = m4 on 99.89% of 3,549; on the "
        "sets whose rates all hold, min/max = m6/m7 on 99.69% of 3,520. "
        "The misses are whole sets the game rebalanced (39 and 32 sets, "
        "e.g. DropSet_*_FavoriteItem_Reward)"),
    "InteractionInfo._interactionConditionDataList": (
        "joined to the mods made with DMM on game 2.07.03, base and dlc_01 "
        "tables: at the entry Lace Veil gives, m1.m0 is the condition it "
        "extends, CheckEquipItem(1000806, 65535) alone, on 24 of 24 "
        "interactions, and no other entry of those lists checks an item, "
        "so cond_a = m1.m0; at the entry Spouse Overhaul gives, m1.m1 is "
        "the && whose left side it changes on 28 of 28 (24 of them only in "
        "the DLC table) and m1.m0 is empty, so cond_b = m1.m1"),
    "QuestInfo._factionStateData.player_condition_info": (
        "m1 is the only condition in the struct; on the 4 quests Spouse "
        "Overhaul changes (all in the DLC table) it holds the mod's own "
        "CompleteQuest and CompleteMission calls, with one more check the "
        "mod takes out"),
    "InteractionInfo._interactionPivotList[].raw_a": (
        "derived, chain oracle through game 2.06 (the committed fixture "
        "vanilla_b26949954, byte-equal to the 2.06 install's): m10 holds "
        "vanilla 1.15's raw_a on 290/291 joined pivots of 2.06 (19 values, "
        "next best member 14.09%); 2.06 vs 2.07: 666/666 pivots with the "
        "same members and widths, 664/666 equal whole (SmallAnimal_Skin "
        "1.5 -> 2.0 and Animal_Skin 1.7 -> 2.0 at m10). On 2.07 itself "
        "288/291"),
    "NpcInfo._dyeColorGroupDataList[]": (
        "derived: the old 8-byte element {u32 dye_color_group_key, u32 "
        "dye_target_key} equals game 2.07's u64 element byte for byte on "
        "20/20 joined elements in 11 records (joined by name; keys were "
        "renumbered); dye_color_group_key @0 holds 10 values on 100% of 20. "
        "Thin: the 10 non-zero target keys all come from one NPC "
        "(Oliver_649), so @4 rests on the byte identity"),
    "SkillInfo._useResourceStatList[].a": (
        "derived, identity oracle: the 22-byte element skillinfo_parser "
        "reads (u8, u32, u8, i64, u32, u32) equals game 2.07's element "
        "byte for byte on 388/391 joined elements (58 distinct), the 3 "
        "others differing only in d's bytes 6-13; byte 0 (constant 3) is "
        "a/stat_type"),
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
    "CharacterInfo._characterFriendlyItemDataList[]": (
        "game 2.07.03: a trust mod lists, per position in each list, every "
        "value the game holds there except 100, for reward_friendly and "
        "reward_affinity apart. m2's i64 @4 and @12 hold exactly those "
        "values (over 0, 100 left out) at every one of its 336 list "
        "positions of the item and knowledge lists, base and DLC records "
        "together; with the two names swapped 3 of 336 fit. In the "
        "knowledge lists (m0, m1 = knowledge_list_0, _1; m2 is empty on "
        "every character) they are the element's i64 @9 and @17. The executable names "
        "_rewardFriendly before _rewardAffinity"),
    "SkillInfo._useResourceStatList[].lookup_b/_e/_f": (
        "game 2.07.03: DMM's longer names of b, e and f. A stamina mod "
        "writes the element's three whole-number keys back as they are "
        "beside the cost it changes: 1000026, 1000064 and 1000037 for "
        "lookup_b, lookup_e and lookup_f, which are b, e and f on all 9 "
        "skills it names"),
    "GimmickInfo._buyableDropItem": (
        "game 2.07.03: the field is COptional<sub_141C4D390>, the reader of "
        "_dropInfoDataList's elements, so its amounts are pre.m6 and pre.m7 "
        "there too; present on 254 gimmicks, an item drop on every one, and "
        "both amounts equal. DMM shows it as a list of at most one"),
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
    "ItemInfo.is_important_item": (
        "derived: game 2.07.03 has no such field (the name isn't in its "
        "program). Joined by key, vanilla 2.03 (b25116796) vs game 2.07.03, "
        "6,802 items: the old flag is 1 on exactly the 654 whose "
        "_lostItemRecoveryType is 0, and 0 on exactly the others (2 on "
        "6,147; 1 on ShinyStone_02 alone). So 1 is written as 0, and 0 as "
        "2, or as what the item holds when that isn't 0"),
    "ItemInfo._dropDefaultData": (
        "derived: iteminfo_native_parser's DropDefaultData (u16 "
        "drop_enchant_level, u32 list socket_item_list, list of {u32 item, "
        "u64 value} add_socket_material_item_list, SubItem default_sub_item, "
        "u8 socket_valid_count, u8 use_socket) is the 2.07 layout's parts "
        "m0..m5 member for member; joined by key, vanilla 2.03 (b25116796) "
        "vs game 2.07.03, 1,054 items: m0 99.91%, m1 100%, m2 (item @0 u32, "
        "value @4 u64) 99.91% (6 list lengths, 8 values), m4 100% (5 "
        "values, 250 off the commonest), m5 99.91% (2 values, 247 off); "
        "socket_valid_count crossed onto m5 holds on 29.41%. "
        "tests/test_format3_207_dmm_names_game.py"),
    "ItemInfo lists": (
        "derived: iteminfo_native_parser on vanilla 2.03 (b25116796) vs game "
        "2.07.03, joined by key and elements by position. EnchantData (one "
        "member m0): level = m0.m0 100% of 13,876 (11 values); "
        "enchant_stat_data = m0.m1, its four lists m0..m3 100%/100%/99.92%/"
        "99.92% with {stat @0 u32, change_mb @4 i64} (i8 in the last); "
        "buy_price_list = m0.m2 99.93% byte for byte as 20-byte {u32 key, "
        "u64 price, u32 sym_no, u32 item_info_wrapper} (2,816 values), the "
        "same element as _priceList[] (key 100%, item_info_wrapper 100%, "
        "price 97.81% of 10,271: rebalanced prices); equip_buffs = m0.m3 "
        "100% as u64 {buff @0 u32, level @4 u32} (212 values; m0.m4, the "
        "other list of u64, is empty on every 2.07.03 element and holds them "
        "on 83.85%); item_effect_info = m0.m5 by the layout only (the "
        "element's one u32, after the lists, where the old reader has its "
        "one u32; it is 0 on all 13,876 joined elements in both builds, so "
        "no value confirms it). _equipPassiveSkillList[] "
        "{skill @0 u32, level @4 u32} 99.93% of 6,802 (148 values). "
        "_prefabDataList[] 12,534 elements: scale m0 (3 f32) 100%, "
        "prefab_names m1 99.36%, animation_path_list m2 100% (empty or "
        "[645631404]; 68 not empty), equip_slot_list m3, "
        "tribe_gender_list m4 99.98%; unk_prefab_hash = m5 by the layout "
        "only (the element's one u32, as in the old reader; it is "
        "3938836851 on every element of both builds), and DMM's "
        "docking_prefab_switch_name is the same u32 (NPC Wardrobe writes "
        "that constant there); unk_flag_b m7 "
        "100% (90 set), unk_flag_c = DMM's prefab_data_type m8 100% (4 "
        "values; NPC Wardrobe's elements agree with the vanilla element of "
        "the same prefab on 1,889 of 2,083, and m8 is the only u8 that "
        "ever holds 3, which 945 of its elements give). _itemIconList[] "
        "icon_path m0.m0 99.63% of 6,964 (4,973 values), unk_a m0.m1 99.71% "
        "(6,944 of 6,964; 13 old values, 141 elements agree on the second "
        "commonest). _dropDefaultData.default_sub_item = m3: the same "
        "{tag, value} on all 1,054 joined items (tag 18 on 1,050, four item "
        "keys). tests/test_format3_207_dmm_names_game.py"),
    "ItemInfo._cooltime/_maxChargedUseableCount": (
        "game 2.07.03: the three u64 of _cooltime are equal on all 7,073 "
        "items, and so are the three u32 of _maxChargedUseableCount (1 on "
        "7,031, then 3, 10, 5, 20, 30); vanilla 2.03's old a/b/c can't be "
        "told apart on 2.07 (equal on the 5,079 items both builds agree on), "
        "so a, b and c are one group: a set of any one sets all three (so "
        "the equality the game holds on every item stays), and a mod giving "
        "two of them different values has none of them written, in any "
        "order. In the corpus, My_ItemBuffs, Oh_My_Thief, Combat God's "
        "Plate Gloves, Better_Unique_Gears, True Thief Gloves and "
        "enable.field set all three to one value; Ultimate_Lantern_Reborn "
        "v1.1 names only cooltime (7 items), which sets all three"),
    "ItemUseInfo.base.group_id": (
        "a u32 at 14 of the 18 bytes before the use's conditions, the last "
        "of the exe's reads there (0x27959b0): u8 x 4, a flag, a u32 key, "
        "u8 x 2, u32. 0 on 10,120 of 10,200 records (dlc_01 11,359 of "
        "11,439); the other 80 hold one of 7 numbers, and each number is on "
        "item uses of one kind of equipment (helms, backpacks, cloaks, "
        "necklaces, earrings, rings), so it groups them. Five of the 7 are "
        "the equiptypeinfo keys of just that kind: 41248863 (Necklace, 8 "
        "uses), 2168897676 (Earring, 2), 2834073798 (Ring, 2), 1963713749 "
        "(Helm, 14) and 1833778307 (BackPack, 16). The other two are "
        "2298217877 (11 uses of cloaks) and 2241146584 (27 of helms). A "
        "mod's new uses give their own kind's number or 0. A number no use "
        "of the game holds would be a group nothing knows"),
    "EquipInfo._list[]": (
        "game 2.07.03's 259 slots of 22 characters. etl_hashes = m0: the "
        "slot's only list; all its 111 different values are equiptypeinfo "
        "keys. slot_index = m2 is the slot's place in the list on all 259. "
        "A mod that gives three characters five more slots copies them "
        "from Kliff's slots 12, 13, 17, 18 and 20 in 20 names: each value "
        "is what those slots hold at the member of its name here, but for "
        "the index and is_hide_equip_in_dyeing_process_113, which is 0 "
        "there on purpose: the mod's match picks slots that hold 1, and "
        "m14 is 1 on Kliff's 12, 13 and 20 (the only three it matches) "
        "while m16, the byte the executable calls "
        "_isHideEquipInDyeingProcess, is 0 on two of them. The executable "
        "calls m0 _equipTypeList, m2 _equipSlotNo, m5 to m8 "
        "_idleActionHash, _changeActionHash, _socketCombinationHash and "
        "_equipSlotName, m10 _mustEquipTypeInfo, m20 _equipSaveType and "
        "m21 _changeableEquipSlot"),
    "BuffInfo._buffDataList[] kind 12": (
        "game 2.07.03: the 28-byte body holds a statusinfo key at @0 on "
        "171 of 171 buffs of kind 12 (265 of 265 in the DLC's copy). A "
        "stamina mod copies BuffLevel_StaminaUseDecreaseRate's elements "
        "with f00 1000037 and 1000046, the two statuses the elements hold "
        "at @0, and f01 the amount, the i64 at @4"),
    "ItemInfo names by the executable": (
        "the 2.07.03 executable names each member in the message it logs "
        "when that member's read fails, so its code gives the members' "
        "names in the order they are read. ItemIconData: _iconPath, "
        "_highlightIconPath, _checkExistSealedData, _gimmickStateList, "
        "_checkUsable = m0..m4. DockingChildData ends with "
        "_animationRootBoneName, _useCoolTime = m25, m26 (1 on all 452 "
        "items with one). EnchantData: _equipBuffs, _equipPassiveBuffs, "
        "_itemEffectInfo = m3, m4, m5. ItemInfo_SharpnessData: "
        "_maxSharpness, _craftToolInfo, _statData = m0, m1 and the reader "
        "EnchantStatData uses (the same function), m2..m5. PrefabData: "
        "_scale, _prefabNames, _animationPathList, _equipSlotList, "
        "_tribeGenderList, _dockingPrefabSwitchName = m0..m5. "
        "ItemInfo_PatternDescriptionData: _patternDescriptionInfo, "
        "_paramStringList = m0, m1 (m0 is a patterndescriptioninfo key on "
        "every item with one)"),
    "ItemInfo._itemPushInventoryContentsType": (
        "twelve u16. An item mod that copies 5,852 items sets "
        "push_inventory_type_2_116 to 8 on exactly the 970 whose source "
        "holds 255 in slot 2, and names it on none of the 4,882 whose "
        "source holds 8 there already; no other slot tells the two groups "
        "apart. 168 of the 970 hold 5 in slot 0 and the mod sets "
        "push_inventory_type_0_116 to 2 on just those: N is the slot"),
    "ItemInfo._dockingChildData": (
        "derived: iteminfo_native_parser's DockingChildData on vanilla 2.03 "
        "vs game 2.07.03, 392 items joined by key: gimmick_info_key = m0 "
        "(100%, 118 values), attach_parent_socket_name = m3 (100%, 19), "
        "docking_tag_name_hash = m5 (100%, 31; next best m24 17.6%). The "
        "other 19 old names hold one or two values on every joined item and "
        "fit several places, so they stay unnamed"),
    "DropSetInfo._list[].raw_at_120/variant.lookup": (
        "DMM's names for a drop's item key: on game 2.07.03 every one of "
        "the 11,524 drop sets named Item(K,a,b,c); holds K at both "
        "v.value.v.m0 and the case payload v.value.v.m1.value, and NPC "
        "Wardrobe Unlocked's 10,292 drop-set clones give raw_at_120 == "
        "variant.lookup == the item key of the name (9,450) or of the "
        "drop (842); a set of either copy sets both, so the two names "
        "write the same bytes"),
    "DropSetInfo._list[] amounts are signed": (
        "game 2.07.03 holds pre.m6 = pre.m7 = 0xFFFFFFFFFFFFFF38 (-200) on "
        "DropSet_Friendly_Threat and 0xFFFFFFFFFFFFFFF6 (-10) on "
        "DropSet_Affinity_Start_Fail_Common and DropSet_Propose_Fail_Common, "
        "the trust a threat or a failed proposal takes away, so the amounts "
        "are i64: add/scale and where read them signed"),
    "DropSetInfo._list[].raw_at_120 on other drops": (
        "the 11,524 Item(...) drops prove raw_at_120/variant.lookup, and "
        "all 17,288 drops of case tag 0 hold an iteminfo key at m0; tags "
        "1, 3, 4, 5, 6 and 9 hold their own key twice too, but not an item "
        "key (tag 4: 605 of 1,681 aren't iteminfo keys), and tags 7, 15 "
        "and 16 hold 0, so a write is refused on every tag but 0 (NPC "
        "Wardrobe's 24 clones of DropSet_Faction_Varnia_Soldier, a tag-4 "
        "drop, are refused); a read, as BrizMod's where raw_at_120 = 0, is "
        "fine"),
    "DropSetInfo._list[].raw_40/raw_48": (
        "DMM's names for a drop's amounts, pre.m6 and pre.m7 (dropset_"
        "writer's min_value/max_value): NPC Trust Gain's four variants set "
        "DropSet_Friendly_Talk's raw_40 and raw_48 to 10/25/50/100, 2x, "
        "5x, 10x and 20x of the 5 and 5 game 2.07.03 holds in pre.m6 and "
        "pre.m7 (pre.m4 is 1,000,000 and pre.m5 0 there); raw_40 is the "
        "lower offset, and m6 is read before m7"),
    "GimmickInfo._dropInfoDataList[]": (
        "game 2.07.03: the element's m0 is COptional<sub_141C4D390>, the "
        "same reader as dropsetinfo's drops (sub_1424B1080 -> "
        "COptional<sub_141C4D390> -> s708), so min_value/max_value are "
        "pre.m6/pre.m7 there too; m6 <= m7 on all 6,492 elements. "
        "tail.drop_info_data_list is DMM's name for _dropInfoDataList "
        "(the same words)"),
    "MultiChangeInfo._fixedMaterialDataList[].item_info": (
        "game 2.07.03: the u32 @0 of the 30-byte material element is an "
        "iteminfo key on 54,666 of 58,718 elements (1,376 values) and 0 on "
        "the rest; @4 and @8 are 0 on every element, so only item_info is "
        "named"),
    "ItemInfo._itemName/_itemDesc.default": (
        "DMM's default is the LocalizableString's text: on game 2.07.03 the "
        "text is str(index) on all 7,073 items' _itemName, and NPC Wardrobe "
        "Unlocked's 945 clones give default == str(index) for name and "
        "description. Only that value is proven, so a default that isn't "
        "str(index) once the batch is applied (words such as 'Fancy "
        "Sword') is refused: the shown words come from the string table"),
    "CharacterInfo._characterRewardDataList.drop_set_info": (
        "game 2.07.03: the first u32 of every one of the 20,479 reward "
        "elements is a dropsetinfo key. The element is {u32, u32, u32}: "
        "DMM's order drop_set_info, reward_tag_type_flag, repeat_count is "
        "the order of the bytes, the second holds sets of flags (1, 1033, "
        "2048, 4, 1025, ...) and the third is a count, 1 on every element"),
    "CharacterInfo._characterLevelDataList[].experience": (
        "game 2.07.03: the level struct's 36-byte m0 opens with the level's "
        "number (u32, one more than its place on all 8,563 levels); the "
        "u64 after it is the only other number of 8 bytes there, and a mod "
        "that lowers the experience of 52 mounts brings the same level "
        "down by the same factor on nearly all of them"),
    "SubLevelInfo._exp": (
        "game 2.07.03: 28 bytes, three u64 (DMM's exp_a, exp_b, exp_c in "
        "order) and a u32. A mod's 77 new values are a fifth of the game's "
        "own there, exactly, on every one"),
    "CharacterInfo._equipItemInfoList[]": (
        "game 2.07.03, base and DLC: 64 bytes, {u32 item, u32 drop set, 7 "
        "i64 rates}; item and drop set are never both given. The first two "
        "rates (DMM's p0 and p1) are 0 together or not at all, 0 on 2,035 "
        "elements (2,192 in the DLC's copy), and the first is never above "
        "the second. No mod gives them another value than 0, 'never "
        "drops', so only 0 is taken; the other five have no known name"),
    "CharacterInfo looks (lookup_22, lookup_25)": (
        "game 2.07.03: _appearanceName is a stringinfo key on every "
        "character and _skeletonVariationName is one or the empty text's "
        "number (756 characters, 906 in the DLC's copy). The "
        "character-copy mods' 3511542393 is neither: it named a text of an "
        "older version"),
    "MissionInfo._branchMissionList[].raw_b": (
        "game 2.07.03: 19 bytes, a u32 at 12. DMM's exports show it as "
        "execute_stage_list[n].raw_b: a mod that takes the waits away "
        "sets it on missions whose _executeStageList is empty, for exactly "
        "the branches that hold a wait (86,400, 259,200) and not for the "
        "one that holds 0. 873 "
        "missions (986 in the DLC's copy) fill both lists: there the name "
        "could mean either, so it is refused"),
    "MissionInfo._uiDesc.flag_a": (
        "game 2.07.03: byte 0 of the 6-byte m6, the executable's _uiType, "
        "holds 0 to 4, a value the game has at least 10 times each. The "
        "QuestGiversOnMap mod gives 1 to 55 missions that hold 0"),
    "VehicleInfo._vehicleSeatDataList": (
        "game 2.07.03, base and DLC: 128 bytes, 16 u64 (DMM's "
        "vehicle_seat_data_00 to _15). The low half of every one is the "
        "empty text's number; the high half is one of 17 values"),
    "InteractionInfo._interactionPivotList[] (DMM's names)": (
        "game 2.07.03: DMM's members in the layout's order. The texts m0 "
        "and m1, the 12-byte vectors m2 and m6, m7 (8 bytes, all ones for "
        "none), the numbers m10 and m11 proven before, the three floats "
        "m13 to m15 with the one after them, and the four u32 at the end "
        "of the run, of which only 0 is taken. tag_b, vec_b and tag_c "
        "would be m3 to m5, but no mod shows it"),
    "AIDialogStringInfo._aiDialogTextList": (
        "game 2.07.03: a voice (dialogvoiceinfo) and its lines {voice "
        "again, conditions, u8, u32, text}. The voice of a line is the one "
        "it is listed under and the u8 is 0 on all 22,298 lines (28,174 in "
        "the DLC's copy); no voice is listed twice in a record"),
    "SkillInfo._buffLevelList[].m0[]": (
        "game 2.07.03: every level is a struct holding only its list of "
        "buffs. A buff is {present, kind, 27 members, body}, and DMM's "
        "base.* are the 27 in the order they are read. The u32 that opens "
        "the body is a statusinfo key on every buff of kinds 3, 5 and 12 "
        "and a buffinfo key on every one of kind 79; kind 79's i32 after "
        "it is below 0 on 114 buffs of the two copies. Kind 10 (a summon) is named by its "
        "offsets in the game's memory: u32_24 is a characterinfo key on "
        "all of them"),
    "SkillInfo._buff_data_raw.parts": (
        "game 2.07.03: the kind of a buff may have another number, and its "
        "empty condition is one byte now and FFFFFE48 in older versions. "
        "Which buff of the record a buff of the region is, is read from the "
        "region's own list (the levels and how many buffs each has), so a "
        "region that starts below that list, or a list the game changed, "
        "places nothing on a skill with more than one level"),
    "ItemInfo._dockingChildData flags": (
        "iteminfo_native_parser's DockingChildData on vanilla 2.03 joined "
        "to game 2.07.03's 27-member struct by key: its first 15 names are "
        "m0..m14 and its last 7 m16..m22 by width, and all 22 hold the old "
        "value on 392 of 392 joined items. Three two-valued flags vary: "
        "is_item_equip_docking_gimmick = m8 (143 off the commonest; the "
        "next slot that could take its values holds them on 272), "
        "is_summoner_team = m12 (131 off). is_player_only fits m13 on 392 "
        "of 392 but only 35 off the commonest, under the 50 bar for two "
        "values, so like the names that hold one value on every item it "
        "takes only the value its slot already holds"),
    "DropSetInfo._dropConditionString": (
        "dropset_writer's drop_condition_string is '' on all 14,575 drop "
        "sets of vanilla 1.13; game 2.07.03 holds a u32 there, 0xEAC5E173 "
        "on all 15,421 sets (the value 2.07 tables hold where a text hash "
        "has no text: PrefabData's m5 on 12,933 elements, characterinfo's "
        "_characterPrefabPath), so '' is written as 0xEAC5E173"),
    "DropSetInfo._list[].rates_100": (
        "in the four DropSets mods that rebuild drops, rates_100 == rates "
        "/ 10,000 on every element (3,831, 3,831, 3,789 and 3,266); 2.07 "
        "has no slot for it (see the entry), so a new element's rates_100 "
        "that is rates / 10,000 is left out and any other value refused"),
    "CharacterInfo character-copy names": (
        "the character-copy mods give Kliff Damian's values; on game "
        "2.07.03 each is held by one field only: 1767116530 "
        "(upper_chart.group_lookup, and appearance_name in DMM 7.6's "
        "export) by _upperActionChartPackageGroupName (3 records), "
        "3755051597 (lower_chart.group_lookup, character_prefab_path) by "
        "_lowerActionChartPackageGroupName (5), 2831867940 (skeleton_name "
        "in the older export, lookup_24 in 7.6's) by _skeletonName (945), "
        "1287066785 (default_action_action_index, character_weight) by "
        "_defaultActionActionIndex (6) and 3000129643 (skeleton_name in "
        "7.6's export) by _characterGamePlayDataName (6). The Glide "
        "override mod's appearance_name and character_prefab_path are "
        "Kliff's own two chart values. f36 is _gender: the old writer's "
        "label for that byte, and Damian holds 2 where Kliff holds 1"),
    "MissionInfo._uiDesc": (
        "game 2.07.03, 6,872 missions: the u32 @16 of _uiDesc's 24-byte m0 "
        "is a conditioninfo key on 1,247 of its 1,247 non-zero values "
        "(@20: 11 of 37, m3's halves 115 of 208 and 41 of 44), so it is "
        "QuestGiversOnMap's lookup_b, a condition (the mod writes 0 or "
        "1002472, CompleteQuest(Quest_IntroHernand)); the list m1 holds "
        "stageinfo keys (1,337 of 1,337 values) and m2 none (458), so "
        "list_a, a list of stage keys, is m1"),
    "ItemInfo._prefabDataList (DMM's export)": (
        "game 2.07.03: 5,936 prefab elements have m8 = 3 (3,655 of them "
        "share their prefab with another element of the item), and 5,612 "
        "of the 6,051 non-empty lists end in one; enable.field's lists are "
        "the item's elements "
        "whose m8 isn't 3, prefab for prefab, on 2,403 of 2,484 items "
        "(2,801 of 2,858 elements found in their own list), so DMM's "
        "export leaves those out. Of Female.Armor.Module's 165 elements, "
        "23 are the item's own and 140 another item's prefab whose game "
        "elements agree on every member the mod doesn't name (2 nowhere)"),
    "SkillInfo._buff_data_raw": (
        "DMM's raw hex of a run of a skill record: the old bytes don't "
        "occur whole in any game 2.07.03 record (the layout grew), but of "
        "the 483 changed runs in skill_inf_stamina and Mission Efficiency, "
        "426 are found once with 12 bytes of their own context on each "
        "side and lie inside one value (296 in _useResourceStatList's "
        "22-byte elements, 123 in _buffLevelList, 6 in "
        "_useDriverResourceStatList, 1 elsewhere); 55 have no such "
        "context and 2 more than one place, and those intents are refused"),
    "SkillInfo._buff_data_raw.numbers": (
        "game 2.07.03's skill table: the 22-byte elements of "
        "_useResourceStatList (406) and _useDriverResourceStatList (6) "
        "are skillinfo_parser's (u8, u32, u8, i64, u32, u32) (both lists "
        "read cnt * 22 there; byte 0 is 3 on all 412, every one of the "
        "355 negative values at @6 has its high bytes 0xFF). The 28-byte "
        "buff values of case 12 (729) and case 21 (190): u32 @0 holds 39 "
        "and 3 keys (1000075, ...); @4 is an i64, its 136 negative values "
        "all with bytes 8-11 0xFF and the 783 others 0; @12 and @20 are "
        "i64 (-2147483648000 and 2147483647000 on all 729 of case 12). "
        "Of the 3 skill mods' 456 placed runs, 296 are at @6 of a 22-byte "
        "element, 6 of a driver one, 153 at @4 of a case-12 value; the "
        "1 in a 13-byte case-49 value has no proven layout"),
    "BuffInfo._buffDataList[]": (
        "derived, _vendor.buffinfo_parser on vanilla 1.15 vs game 2.07, "
        "elements joined by position, 100% of 2,679 each: leading_lookup "
        "= m0 (97 values), data.base.name_id = pre.m0 @4 u32 (113), "
        "data.base.qword_c = pre.m0 @26 u64 (3, 349 off the commonest), "
        "data.base.category = pre.m2 @0 u32 (177), data.base.by58 = "
        "pre.m2 @4 u8 (2 values, 145 off), data.base.lookup_b_62 = pre.m4 "
        "@0 u32 (37); pre is m1.value.pre"),
    "BuffInfo._buffDataList[].data.variant.body.f00/f01 (tag 104)": (
        "buffinfo_parser's tag-105 body (VaryCustomIntInGameContentsBuffData"
        ": u8 f00, u32 f01) on vanilla 1.15 vs game 2.07.03, elements "
        "joined by position: every one of the 38 elements 2.07.03 holds as "
        "tag 104 was tag 105, with a 5-byte body; f00 = byte 0 (5 values) "
        "and f01 = u32 @1 (10 values) on 38 of 38. Other tags' bodies "
        "aren't named"),
    "StringInfo._buffer": (
        "derived: _buffer equals vanilla 1.15's buffer on all 28,845 "
        "joined records"),
    "InventoryInfo": (
        "names only: vanilla 1.15 vs game 2.07 _defaultSlotCount agrees on "
        "95% and _maxSlotCount on 90% of 20 records (100% of the 18 not "
        "rebalanced: PearlCharacter 20 -> 100, Housing_Collecting 1000 -> "
        "1400); need_save_slots is refused (0 on every 1.15 record, 2.07's "
        "8-bit _needSaveSlotCount agrees on 25%)"),
    "InventoryInfo._pushableItemTypeList[], _excludedItemTypeList[]": (
        "the 2.07.03 exe reads InventoryPushableData as _itemGroup, 2 "
        "bytes, then _itemType, 1 byte; on all 79 elements of the base "
        "table and the DLC's copy the first is 0 or an itemgroupinfo key "
        "(18793, on Housing_Collecting in the DLC, is a DLC one)"),
}


def _exe(*names: str) -> dict[str, Any]:
    """The members m0, m1, ... of a struct by the names the 2.07.03 exe
    gives its fields, in the order its reader takes them, with and without
    the leading underscore. ``name:f32`` declares the number type."""
    out: dict[str, Any] = {}
    for i, name in enumerate(names):
        name, _, ntype = name.partition(":")
        for n in (name, name[1:]):
            out[n] = {"path": f"m{i}", "type": ntype} if ntype else f"m{i}"
    return out


#: FactionManagementInfo's customer and worker rows (the exe's SpawnData).
#: _spawnDataKey is a hash: read as float32s its values are 1e-33 to 1e18
#: apart, so none is one.
_SPAWN_DATA = _exe(
    "_orderList", "_costPerStatList", "_costDefaultValueList",
    "_visitTagList", "_summonTagList", "_spawnGimmickTagList",
    "_spawnDataKey:u32", "_operationKey", "_useStatInfo", "_condition",
    "_orderStartCondition", "_characterGroupInfoList",
    "_characterInfoList", "_spawnRate", "_summonCount", "_spawnSocketTag",
    "_destinationSocketTag", "_displayName", "_useFriendly",
    "_ignoreLevelSummonCount", "_isWorker")

#: a branch of a customer's or worker's order (FactionManagementOrder-
#: BranchData). The order's other members have no name in the exe.
_ORDER_BRANCH = _exe("_conditionInfo", "_branchOrderKey:u32", "_event")

#: a name list of NpcNameInfo (the exe's NpcNameListData, NpcNameData)
_NPC_NAMES = _exe("_useJobInfoList", "_nameList")
_NPC_NAME = _exe("_genderType", "_name", "_nameDataSaveIndex")

#: Layout 2.07.02 holds InventoryInfo and FactionNodeInfo, whose list
#: elements it reshaped (their top-level fields are 2.07's, field for
#: field and width for width, so 2.07's top-level renames hold there), and
#: the tables 2.07 has no layout for. Those tables' member names are the
#: exe's own, read statically. The snake_case ones are CDUMM's, for a
#: member the exe has no name for but whose meaning its reader and the
#: game's values show (each entry says how).
ALIASES["2.07.02"] = {
    "InventoryInfo": ALIASES["2.07"]["InventoryInfo"],
    "DyeingColorPalleteInfo": {"members": {
        "DyeingColorPalleteInfo._dyeingColorGroupList[]":
            _exe("_name", "_targetList"),
        "DyeingColorPalleteInfo._dyeingColorGroupList[].m1[]":
            _exe("_meshPath", "_primitiveName"),
    }},
    # _summonTagList holds hashes: its 16 values on game 2.07.03 read as
    # float32s from 2e-33 to 4e34, so none is one.
    "FactionManagementInfo": {"elements": {
        "FactionManagementInfo._customerDataList[].m4[]": "u32",
        "FactionManagementInfo._workerDataList[].m4[]": "u32",
    }, "members": {
        "FactionManagementInfo._spawnSocketDataList[]":
            _exe("_tagString", "_socketPrefix", "_roadGroupType",
                 "_isGateSocket"),
        "FactionManagementInfo._customerDataList[]": _SPAWN_DATA,
        "FactionManagementInfo._workerDataList[]": _SPAWN_DATA,
        "FactionManagementInfo._customerDataList[].m0[].m13[]":
            _ORDER_BRANCH,
        "FactionManagementInfo._workerDataList[].m0[].m13[]": _ORDER_BRANCH,
        # m0-m2 are the three numbers of _scoreList
        "FactionManagementInfo._needsDataList[]": {
            k: v for k, v in _exe(
                "", "", "", "_needTagList", "_catchGimmickInfo",
                "_itemInfo", "_itemGroupInfo", "_needsRate",
                "_defaultSelectOnOpenSlot").items() if k},
        # on all 110 levels _traffic reads as 0.79 to 2.15 and
        # _housingPresetRefundRate as 0.5 to 2.0, in steps of a hundredth
        "FactionManagementInfo._levelDataList[]":
            _exe("_defaultNeedsList", "_levelRewardDataList", "_level",
                 "_openNeedsSlotCount", "_openWorkerSlotCountList",
                 "_traffic:f32", "_housingPresetRefundRate:f32",
                 "_minManagementScore", "_minCustomerSummonCount",
                 "_maxCustomerSummonCount", "_levelConditionList",
                 "_countConditionList"),
        "FactionManagementInfo._levelDataList[].m1[]":
            _exe("_achivementRewardList", "_rewardTag"),
        # CDUMM's names. The exe reads two u32 per row: a worker's
        # _spawnDataKey (all 8 keys are one) and 1 or 2
        "FactionManagementInfo._levelDataList[].m4[]": {
            "worker_spawn_data_key": {"path": "m0", "type": "u32"},
            "open_slot_count": {"path": "m1", "type": "u32"}},
        # CDUMM's names. Two u32 per row: a _needTagList hash and a
        # localstringinfo key, on 109 of 109
        "FactionManagementInfo._managementGimmickTagNameList[]": {
            "need_tag": {"path": "m0", "type": "u32"},
            "name_local_string_info": {"path": "m1", "type": "u32"}},
        "FactionManagementInfo._levelDataList[].m10[]":
            _exe("_conditionInfo", "_conditionMessage"),
        "FactionManagementInfo._levelDataList[].m11[]":
            _exe("_countType", "_completeCount", "_completeMessage",
                 "_gameEventExecuteData"),
        "FactionManagementInfo._levelDataList[].m11[].m3":
            _exe("_gameEventType", "_playerCondition", "_targetCondition",
                 "_eventCondition"),
        # m0-m2 are the three numbers of _scorePercentList; _minCheckTier
        # is 1.0, 0.0, -1.0, -2.0 or the lowest float32 on all 90
        "FactionManagementInfo._scoreDataList[]": {
            k: v for k, v in _exe(
                "", "", "", "_scoreTextLocalStringInfo",
                "_factionManagementInfo", "_conditionInfo",
                "_scoreDataCssClass", "_minCheckTier:f32",
                "_isValid").items() if k},
        "FactionManagementInfo._tierDataList[]":
            _exe("_tier", "_minStatValue"),
        "FactionManagementInfo._managementGimmickDataList[]":
            _exe("_gimmickInfo", "_tagList"),
    }},
    "ManagementBuffInfo": {"members": {
        # CDUMM's name: all 24 values are managementneedssynergyinfo keys,
        # and the exe looks each up in the table its synergy UI uses
        "ManagementBuffInfo._buffWrapper.pre": {"needs_synergy_info": "m1"},
        # buff kind 1's rows are the exe's FactionManagementOverride-
        # SpawnData. Kind 3's names are CDUMM's: the exe reads the first
        # number with its _buffInfo reader, and the second runs 1 to 5
        "ManagementBuffInfo._buffWrapper[]": {
            **{k: {"path": v, "case": 1} for k, v in _exe(
                "_characterInfoList", "_characterGroupInfoList",
                "_spawnRate", "_summonCount", "_condition").items()},
            "buff_info": {"path": "m0", "case": 3},
            "level": {"path": "m1", "case": 3}},
    }},
    "ManagementNeedsSynergyInfo": {"members": {
        "ManagementNeedsSynergyInfo._bonusDataList[]":
            _exe("_count", "_managementBuffInfoList"),
    }},
    "NpcNameInfo": {"members": {
        shape: names
        for part in ("_npcFirstNameData", "_npcLastNameData",
                     "_npcNodeNameData")
        for shape, names in ((f"NpcNameInfo.{part}", _NPC_NAMES),
                             (f"NpcNameInfo.{part}.m1[]", _NPC_NAME))
    }},
}


def aliases_for(build: str) -> dict:
    """The alias tables of layout ``build`` (``{}`` when it has none)."""
    return ALIASES.get(build, {})
