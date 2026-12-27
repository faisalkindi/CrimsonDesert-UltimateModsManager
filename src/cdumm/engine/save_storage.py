"""The camp's Private Storage in a save: how big it is, whether the player has
it, and what goes in it.

Qt-free; ``save_editor`` does the rest. It is one more list of items next to
the bag, stored the same way, and the player opens it at his camp.

HOW BIG IT IS (game 2.07.03)
----------------------------
The game's table gives it 240 slots, and 1,000 at the most. Each level of the
camp sets a variable in the save, and adds slots of its own (:data:`EXTRA`).
The program counts the highest level that is on, whether or not those below it
are. A save the game wrote says so: levels 0 to 2 are on in it, which is 440.

The save has the list from the start, long before there is a camp. So the
player has it when he learned of it (:data:`KNOWN`), or when something is in
it.
"""
from __future__ import annotations

import struct
from collections.abc import Collection
from typing import Any
from weakref import WeakKeyDictionary

from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine.item_origins import asked_for
from cdumm.engine.mod_maker_data import Catalog, MakerError
from cdumm.i18n import tr

__all__ = ["EXTRA", "HARD_END", "KEPT", "KNOWN", "STORAGE", "goes_there",
           "levels_on", "size", "stores", "table_size", "why_not"]

#: InventoryKey of the Private Storage
STORAGE = 8
#: the knowledge that comes with it
KNOWN = 1004143
#: the camp's variables, from level 0 on, and the slots each adds
_LEVELS = tuple(range(1000004, 1000010))
EXTRA = (0, 100, 200, 300, 400, 760)
#: the program has no place for a slot from here on
HARD_END = 1460
#: _categoryInfo and _itemType of what stays in the bag when CDUMM makes room.
#: The game may look for it there by itself: papers, maps, keys and what
#: brings you back to life, ammunition, what special mounts use, and what
#: adds to the character.
_AT_HAND = I.PAPER_CATEGORIES | {I.AMMO, I.FOR_GOOD, I.SPACE}
_AT_HAND_TYPES = I.PAPER_TYPES | I.SPECIAL_TYPES
#: that many slots are left to the game when CDUMM makes room in the bag
KEPT = 10

_NONE_YET = "save.save.storage_none_yet"
_UNKNOWN = "save.save.storage_size_unknown"
_VARIABLES = {"_gamePlayVariableKey": (0, 4), "_currentVariable": (0, 1)}


def __getattr__(name: str) -> str:
    """``NONE_YET`` is the text for a player without the storage."""
    if name != "NONE_YET":
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return tr(_NONE_YET)


def levels_on(body: F.Body, of: Collection[int] = _LEVELS
              ) -> set[int] | None:
    """The camp's variables (or others: ``of``) that are on, None when they
    are stored in a way that isn't known. A save from before the camp has no
    such block."""
    out: set[int] = set()
    for b in body.blocks:
        if b.type.name != "GamePlayVariableSaveData":
            continue
        for x in b.list("_gamePlayVariableElementSaveData"):
            has = {f.name: (f.kind, f.size) for f in x.type.fields}
            if any(has.get(n) != w for n, w in _VARIABLES.items()):
                return None
            if x.int("_currentVariable", 0) \
                    and x.int("_gamePlayVariableKey") in of:
                out.add(x.int("_gamePlayVariableKey"))
    return out


def size(body: F.Body, catalog: Catalog | None,
         without: Collection[int] = ()) -> int | None:
    """How many slots it has in this save, None when that can't be told.
    ``without`` these levels of the camp, that is."""
    room = I.room_of(catalog, STORAGE) if catalog is not None else None
    if room is None:
        return None
    names = catalog.record_names("gameplayvariableinfo")
    on = levels_on(body)
    if on is None or any(names.get(k) != f"BaseCamp_Lv{i}"
                         for i, k in enumerate(_LEVELS)):
        return None
    more = max((n for k, n in zip(_LEVELS, EXTRA, strict=True)
                if k in on and k not in without), default=0)
    return min(room[0] + more, room[1], HARD_END)


def table_size(catalog: Catalog | None, level: int) -> int | None:
    """The slots that the game's table and this level of the camp give."""
    room = I.room_of(catalog, STORAGE) if catalog is not None else None
    return room and room[0] + EXTRA[_LEVELS.index(level)]


def _chest(body: F.Body) -> list[F.Obj]:
    return [x for x in body.block("InventorySaveData").list("_inventorylist")
            if x.int("_inventoryKey") == STORAGE]


def why_not(body: F.Body, slots: int | None) -> str:
    """Why nothing can be put in it, or "". ``slots`` is its :func:`size`."""
    got = _chest(body)
    if len(got) != 1:
        return tr(_UNKNOWN if got else _NONE_YET)
    if not got[0].list("_itemList") and not any(
            x.int("_key") == KNOWN for b in body.blocks
            if b.type.name == "KnowledgeSaveData" for x in b.list("_list")):
        return tr(_NONE_YET)
    return "" if slots else tr(_UNKNOWN)


def goes_there(record: dict[str, Any]) -> bool:
    """Whether the game's record of an item (``FIELDS``) lets it in: the bag
    is its home, and this is among the others it can be in."""
    homes = struct.unpack_from("<12H",
                               record["_itemPushInventoryContentsType"])
    return homes[0] == I.BAG and STORAGE in homes


class _Tables:
    """What the game's tables say about all items, read once."""

    def __init__(self, catalog: Catalog):
        #: the names of the groups of items, and the same with the DLC's
        self.groups = catalog.record_names("itemgroupinfo")
        self.with_dlc = self.groups | (
            catalog.record_names("itemgroupinfo", dlc=True)
            if catalog.has_dlc else {})
        self.asked_for = asked_for(catalog)


_tables: WeakKeyDictionary[Catalog, _Tables] = WeakKeyDictionary()


def _is_free(catalog: Catalog, key: int, dlc: bool, r: dict[str, Any]
             ) -> bool:
    """Whether nothing in the game may want this in the bag: no condition
    names it or asks for its group, and no quest and no special mount has to
    do with it."""
    if (of := _tables.get(catalog)) is None:
        of = _tables[catalog] = _Tables(catalog)
    if key in I.LEFT_ALONE or r["_categoryInfo"] in _AT_HAND \
            or r["_itemType"] in _AT_HAND_TYPES \
            or of.asked_for is None or key in of.asked_for:
        return False
    names = [(of.with_dlc if dlc else of.groups).get(g)
             for g in r["_itemGroupInfoList"]]
    return not any(n is None or "Quest" in n or n == I.SPECIAL_MOUNT
                   or n.lower() in of.asked_for for n in names)


def stores(catalog: Catalog | None, key: int) -> tuple[bool, int, bool]:
    """:func:`goes_there` for the item ``key``, its biggest stack, and
    whether CDUMM may move it there without being asked for this one."""
    if catalog is None:
        return False, 1, False
    fields = ("_itemPushInventoryContentsType", "_maxStackCount",
              "_categoryInfo", "_itemType", "_itemGroupInfoList")
    dlc = I.comes_with_dlc(catalog, key)
    try:
        r = catalog.item_fields(key, fields, dlc=True) if dlc \
            else catalog.item_fields(key, fields)
    except MakerError:
        r = None
    if r is None:
        return False, 1, False
    goes = goes_there(r)
    return goes, max(1, r["_maxStackCount"]), (
        goes and _is_free(catalog, key, dlc, r))
