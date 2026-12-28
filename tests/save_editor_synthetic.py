"""Made-up save files for the save editor's tests, put together byte by byte
from the format's description (``save_file``'s docstring) without using its
writer. No real save is in the repository: they are private.
"""
from __future__ import annotations

import struct
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_file as F

OBJ, PTR = "ReflectObject", "ReflectObjectPtr"
TYPES: list[tuple[str, list[tuple[str, str, int, int]]]] = [
    ("LobbySaveData", [
        ("_slotSaveData", OBJ, 4, 8), ("_gameSaveVersion", "uint32", 0, 4),
        ("_generateNo", "int64", 0, 8),
        ("_additionalResourceKeyList", "uint32", 3, 4)]),
    ("SlotSaveData", [
        ("_characterKey", "CharacterKey", 0, 4),
        ("_generatedTime", "Ctc64", 0, 8),
        ("_customDisplayName", "staticstringA", 1, 1)]),
    ("InventorySaveData", [
        ("_inventorylist", OBJ, 6, 0),
        ("_platformUniqueId", "PlatformUniqueKey", 0, 4)]),
    ("InventoryElementSaveData", [
        ("_inventoryKey", "InventoryKey", 0, 2),
        ("_varyExpandSlotCount", "TInventorySlotNo", 0, 2),
        ("_itemList", OBJ, 6, 0)]),
    ("ItemSaveData", [
        ("_saveVersion", "uint32", 0, 4), ("_itemNo", "ItemNo", 0, 8),
        ("_itemKey", "ItemKey", 0, 4), ("_slotNo", "TItemSlotNo", 0, 2),
        ("_stackCount", "TStackCount", 0, 8),
        ("_enchantLevel", "TEnchantLevel", 0, 2),
        ("_endurance", "TEndurance", 0, 2),
        ("_maxSocketCount", "TSocketSlotNo", 0, 1),
        ("_validSocketCount", "TSocketSlotNo", 0, 1),
        ("_socketSaveDataList", OBJ, 6, 0),
        ("_transferredItemKey", "ItemKey", 0, 4),
        ("_maxChargeUseableCount", "uint32", 0, 4),
        ("_chargedUseableCount", "TickCount64", 0, 8),
        ("_coolTimePerCharge", "TickCount64", 0, 8),
        ("_timeWhenPushItem", "Ctc64", 0, 8),
        ("_characterConversionData", PTR, 5, 8),
        ("_isNewMark", "bool", 0, 1)]),
    ("ItemSocketSaveData", [("_currentEndurance", "TEndurance", 0, 2),
                            ("_itemKey", "ItemKey", 0, 4)]),
    ("EquipmentSaveData", [
        ("_list", OBJ, 6, 0), ("_useItemSaveList", OBJ, 6, 0)]),
    ("EquipElementSaveData", [
        ("_item", OBJ, 4, 8), ("_occupiedSlotNo", "TEquipSlotNo", 0, 2)]),
    ("UseItemReserveSlotElementSaveData", [
        ("_reserveItemNo", "ItemNo", 0, 8), ("_reserveItem", OBJ, 4, 8)]),
    ("StoreSaveData", [
        ("_storeSoldItemDataList", OBJ, 7, 0), ("_flags", "uint16", 3, 2),
        ("_absent", OBJ, 7, 0)]),
    ("GamePlayVariableSaveData", [
        ("_gamePlayVariableElementSaveData", OBJ, 6, 0)]),
    ("GamePlayVariableElementSaveData", [
        ("_gamePlayVariableKey", "GamePlayVariableKey", 0, 4),
        ("_currentVariable", "bool", 0, 1)]),
]
NUMBER = {name: i for i, (name, _f) in enumerate(TYPES)}
NO_NUMBER = (1 << 64) - 1


def item(key: int, no: int, count: int = 1, slot: int = 0, level: int = 0,
         **more) -> tuple[str, dict]:
    values = {"_saveVersion": 1, "_itemNo": no, "_itemKey": key,
              "_slotNo": slot, "_stackCount": count, "_endurance": 65535,
              "_socketSaveDataList": [("ItemSocketSaveData", {}),
                                      ("ItemSocketSaveData", {"_itemKey": 7})]}
    if level:
        values["_enchantLevel"] = level
    return "ItemSaveData", {**values, **more}


class _Builder:
    def __init__(self, types=TYPES):
        self.o, self.types = bytearray(), types
        self.number = {name: i for i, (name, _f) in enumerate(types)}

    def text(self, s: str) -> None:
        self.o += struct.pack("<I", len(s)) + s.encode()

    def mask(self, name: str, values: dict) -> list:
        fields = self.types[self.number[name]][1]
        assert values.keys() <= {f[0] for f in fields}
        size = (len(fields) + 7) // 8
        bits = sum(1 << i for i, f in enumerate(fields) if f[0] in values)
        self.o += struct.pack("<H", size) + bits.to_bytes(size, "little")
        return fields

    def fields(self, fields: list, values: dict) -> None:
        for name, _type, kind, size in fields:
            v = values.get(name)
            if v is None:
                self.o += b"\1" if kind in (3, 6, 7) else b""
            elif kind in (0, 2):
                self.o += v.to_bytes(size, "little")
            elif kind in (1, 3):
                self.o += (b"\0" if kind == 3 else b"") \
                    + struct.pack("<I", len(v) // size) + v
            elif kind in (4, 5):
                self.o += b"\1" if kind == 5 else b""
                self.object(*v)
            else:
                next_id = 9 if kind == 7 else 0
                self.o += b"\0" + struct.pack("<IBIQ", len(v), 0, next_id, 0)
                for i, x in enumerate(v):
                    self.object(*x, no=i if kind == 7 else NO_NUMBER)

    def object(self, name: str, values: dict, no: int = NO_NUMBER) -> None:
        fields = self.mask(name, values)
        self.o += struct.pack("<HBQ", self.number[name], 0, no)
        self.o += struct.pack("<I", len(self.o) + 4)
        start = len(self.o)
        self.o += bytes(4)
        self.fields(fields, values)
        self.o += struct.pack("<I", len(self.o) - start)

    def run(self, blocks: list[tuple[str, dict]]) -> bytes:
        self.o += struct.pack("<HIQHH", 0xFFFF, 4, 0, 0x0F, 0)
        self.o += struct.pack("<H", len(self.types))
        for name, fields in self.types:
            self.text(name)
            self.o += struct.pack("<H", len(fields))
            for f, t, kind, size in fields:
                self.text(f)
                self.text(t)
                self.o += struct.pack("<HHI", kind, size, 0)
        self.o += struct.pack("<II", 0, len(blocks))
        table = len(self.o)
        self.o += bytes(4 + 20 * len(blocks))
        for i, (name, values) in enumerate(blocks):
            at = len(self.o)
            fields = self.mask(name, values)
            self.o += bytes(4)
            self.fields(fields, values)
            struct.pack_into("<IQII", self.o, table + 4 + 20 * i,
                             self.number[name], NO_NUMBER, at, len(self.o) - at)
        struct.pack_into("<I", self.o, table, len(self.o))
        return bytes(self.o)


def body(blocks: list[tuple[str, dict]], types=TYPES) -> bytes:
    return _Builder(types).run(blocks)


HEADER = struct.pack("<4sHHII", b"SAVE", 2, 0x80, 0, 2) + bytes(0x3A) \
    + b"left over memory, not to be touched" + bytes(19)
assert len(HEADER) == 0x80

#: the bag's items, by what the fake table below says of them
OATS, SWORD, HIDE, ARTIFACT, PEARL_HAT, QUEST, DLC, PAPER, TWIN, RING = \
    18, 200, 740003, 75001, 303, 1319, 1004949, 4001, 77, 88


def bag_items() -> list[tuple[str, dict]]:
    return [
        item(OATS, 18, 10),
        item(1, 58, 34567, 1),
        item(SWORD, 92, 1, 2, 2),
        item(HIDE, 86, 130, 3),
        item(ARTIFACT, 44, 55, 4),
        item(PEARL_HAT, 60, 1, 5),
        item(QUEST, 61, 3, 6),
        item(DLC, 62, 4, 7),
        item(PAPER, 63, 1, 8),
        item(TWIN, 70, 5, 9), item(TWIN, 70, 6, 10),
        item(RING, 71, 1, 11),
        item(SWORD, 93, 1, 13, _isNewMark=1),
        item(OATS, 19, 100, 12, _characterConversionData=(
            "ItemSocketSaveData", {"_itemKey": 5})),
    ]


def chest(items=(), listed: bool = True) -> tuple[str, dict]:
    """The Private Storage as one of the save's lists of items. A save from
    before the camp has it without a list."""
    return "InventoryElementSaveData", {
        "_inventoryKey": 8, **({"_itemList": list(items)} if listed else {})}


#: the key of the first level of the camp, among the game's variables
LEVEL_0 = 1000004


def camp(**levels: int) -> tuple[str, dict]:
    """The block with the levels of the camp: ``camp(lv0=1, lv2=0)``. Others
    of the game's variables go by their key: ``camp(v1000056=1)``."""
    return "GamePlayVariableSaveData", {"_gamePlayVariableElementSaveData": [
        ("GamePlayVariableElementSaveData", {
            "_gamePlayVariableKey": int(k[1:]) if k[1:].isdigit()
            else LEVEL_0 + int(k[2:]),
            "_currentVariable": on}) for k, on in levels.items()]}


#: the types with the level of the contribution, for :func:`reached`
LEVELS = [
    ("SubLevelSaveData", [("_list", OBJ, 6, 0)]),
    ("SubLevelElementSaveData", [
        ("_key", "SubLevelKey", 0, 4), ("_maxAchievedLevel", "TLevel", 0, 4),
        ("_level", "TLevel", 0, 4), ("_experience", "TExperience", 0, 8)])]
FUNDS, FOOD, TIMBER, STONE, WEAPONS, POINTS = 11, 12, 13, 14, 15, 1000658


def purse(*rows: tuple[int, int]) -> tuple[str, dict]:
    """The list with the camp's resources: each an item and how many. It is
    one of the ``places``."""
    return "InventoryElementSaveData", {
        "_inventoryKey": 1, "_itemList": [
            item(key, 3000 + i, n, i, _timeWhenPushItem=100 + i, _isNewMark=1)
            for i, (key, n) in enumerate(rows)]}


def reached(*levels: int) -> tuple[str, dict]:
    """The block with the level of the contribution, which is there once. The
    types are ``LEVELS``."""
    return "SubLevelSaveData", {"_list": [
        ("SubLevelElementSaveData", {"_key": 601, "_level": 77})] + [
        ("SubLevelElementSaveData", {"_key": 600, "_level": n % (1 << 32)})
        for n in levels]}


def camp_records() -> dict:
    """The camp's resources in the game's item table. FakeCatalog has other
    things under these numbers, so a catalog takes these in for itself."""
    names = {FUNDS: "Camp Funds", FOOD: "Camp Food", TIMBER: "Camp Timber",
             STONE: "Camp Stone", WEAPONS: "Camp Weapons"}
    return {k: _record(n, stack=9 * 10**18, bag=1, money=1, category=60008)
            for k, n in names.items()} | {POINTS: _record(
                "Greymane Contribution", stack=9 * 10**18, bag=1, money=1,
                category=60001)}


def save_body(items=None, worn_level: int = 1, types=TYPES, places=(),
              more=()) -> bytes:
    """A small save: the character's bag second in the list, a shop with an
    old copy of the first sword, and a quick slot with a copy of the ring.
    ``places`` go before the bag, like :func:`chest`, and ``more`` blocks at
    the end."""
    items = bag_items() if items is None else items
    return body([
        ("EquipmentSaveData", {
            "_list": [
                ("EquipElementSaveData", {
                    "_item": item(SWORD, 90, 1, 0, worn_level)}),
                ("EquipElementSaveData", {
                    "_item": ("ItemSaveData", {"_itemNo": NO_NUMBER})})],
            "_useItemSaveList": [
                ("UseItemReserveSlotElementSaveData", {
                    "_reserveItemNo": 71, "_reserveItem": item(RING, 71)})]}),
        ("InventorySaveData", {
            "_platformUniqueId": 1, "_inventorylist": [
                ("InventoryElementSaveData", {
                    "_inventoryKey": 5, "_itemList": [item(1, 5, 777)]}),
                *places,
                ("InventoryElementSaveData", {
                    "_inventoryKey": 2, "_varyExpandSlotCount": 190,
                    "_itemList": items}),
                ("InventoryElementSaveData", {"_inventoryKey": 3})]}),
        ("StoreSaveData", {
            "_storeSoldItemDataList": [
                item(SWORD, 92, 1, 0, 2 if types is TYPES else 0)],
            "_flags": b"\1\0\2\0"}),
        *more], types)


def lobby_body(name: str = "Before the bridge", when: int = 1700000000,
               counter: int = 5000) -> bytes:
    return body([("LobbySaveData", {
        "_slotSaveData": ("SlotSaveData", {
            "_characterKey": 1, "_generatedTime": when,
            "_customDisplayName": name.encode()}),
        "_gameSaveVersion": 1, "_generateNo": counter,
        "_additionalResourceKeyList": struct.pack("<I", 1)})])


def stored_as(field: str, kind: int, size: int) -> list:
    """The types, with this field of another kind: a game to come."""
    return [(n, [(f, t, kind, size) if f == field else (f, t, k, s)
                 for f, t, k, s in fields]) for n, fields in TYPES]


def odd_saves() -> dict[str, bytes]:
    """Whole bodies whose list or date isn't stored as it is known."""
    return {
        "save": body([("InventorySaveData", {"_inventorylist": b"\1"})],
                     stored_as("_inventorylist", 3, 1)),
        "lobby": body([("LobbySaveData", {"_slotSaveData": ("SlotSaveData", {
            "_generatedTime": ("ItemSocketSaveData", {})})})],
            stored_as("_generatedTime", 5, 8))}


def write_slot(folder: Path, *, save: bytes | None = None,
               lobby: bytes | None = None) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "save.save").write_bytes(
        F.encode(HEADER, save_body() if save is None else save))
    (folder / "lobby.save").write_bytes(
        F.encode(HEADER, lobby_body() if lobby is None else lobby))
    return folder


VITALITY = 19996
#: things only the game's tables have, to add
BREAD, AXE, GEM, FEAST, BRICK = 501, 502, 503, 504, 505
#: and ones that can't be
FLY, SPOON, GIFT, RIDDLE, STRANGE, NAMELESS, HONOR, POUCH, LURE, POTION = \
    range(601, 611)
#: kinds of new ones: with a time to recharge of its own, with several uses,
#: one that wears out, one that things can be put in, one with something in
#: it, one that is odd, and a live fish
HELM, SHIELD, DAGGER, CHEST, FULL, ODD, FISH = range(701, 708)


def _levels(n: int) -> dict:
    return {"flag": 1, "value": [{"m0": {"m0": i}} for i in range(n)]}


def _record(name: str, internal: str = "", *, stack: int = 100, cap: int = 0,
            preorder: int = 0, category: int = 3601, levels: int = 0,
            bag: int = 2, money: int = 0, kind: int = 31, timed: int = 0,
            cooldown: int = 1000, new: tuple | None = None, group: int = 1,
            shared: int = 1, charge: int = 2, uses: tuple = (1, 1, 1),
            wear: int = 65535, holds: tuple = (), inside: int = 18
            ) -> tuple[str, str, dict]:
    return name, internal or name.replace(" ", "_"), {
        "_maxStackCount": stack, "_applyMaxStackCap": cap,
        "_isPreorderItem": preorder, "_categoryInfo": category,
        "_moneyTypeDefine": {"flag": money},
        "_enchantDataList": _levels(levels) if levels else {"flag": 0},
        "_itemPushInventoryContentsType": struct.pack("<12H", bag, *[8] * 11),
        "_itemType": kind, "_itemChargeType": 0 if timed else charge,
        "_maxChargedUseableCount": struct.pack("<3I", *uses),
        "_sharedCoolTimeGroupNameHash": 77 if timed and shared else 0,
        "_sealableItemInfoList": {"flag": 1, "value": list(holds)}
        if holds else {"flag": 0},
        "_sealableCharacterInfoList": {"flag": 0},
        "_sealableGimmickInfoList": {"flag": 1, "value": []},
        "_sealableGimmickTagList": {"flag": 0},
        "_sealableTribeInfoList": {"flag": 0},
        "_maxEndurance": wear, "_isHousingOnly": 0, "_useImmediately": 0,
        "_cooltime": {"flag": 1, "value": struct.pack("<3Q", *[cooldown] * 3)}
        if timed else {"flag": 0},
        "_dropDefaultData": {"flag": 0} if new is None else {
            "flag": 1, "value": {"m0": new[0], "m1": list(new[1]),
                                 "m3": {"tag": inside}, "m4": new[2],
                                 "m5": 0}},
        "_itemGroupInfoList": [group],
        "_itemIconList": [], "_itemDesc": {"index": 0}, "_itemMemo": b"",
        "_prefabDataList": [], "_gimmickInfo": 0, "_priceList": [],
        "_emojiTextureID": 3938836851, "_inspectDataList": {"flag": 0}}


class FakeCatalog:
    """What the editor asks of a ``mod_maker_data.Catalog``."""

    #: slots the bag starts with; the save above adds 190
    slots = 50
    chest_slots = 240
    names_read = True
    #: there is none, so the DLC isn't installed either
    game_dir = Path("a game")
    has_dlc = False
    _roots = ()

    records: ClassVar[dict] = {
        1: _record("Copper", stack=100_000, money=1),
        OATS: _record("Oats"),
        SWORD: _record("Sydmon Sword", stack=1, levels=11, kind=56),
        HIDE: _record("Long Hair Hide"),
        ARTIFACT: _record("Abyss Artifact", stack=10),
        PEARL_HAT: _record("Kairos Helm", stack=1, preorder=1, levels=11),
        QUEST: _record("Replenishing Arrows", bag=5),
        PAPER: _record("Prison Key", stack=5, category=4001),
        TWIN: _record("Barley"),
        RING: _record("Old Ring", stack=1, levels=11),
        9: _record("Haven for Pets", "Pet_Slot_Expansion_2_1"),
        10: _record("Refinement Token", stack=10, cap=1),
        11: _record("Plain Gloves", stack=1, levels=1),
        12: _record("Hernand Bond", money=1),
        VITALITY: _record("Vitality of the Abyss", stack=5, category=2701),
        BREAD: _record("Bread", timed=1, kind=19),
        AXE: _record("Old Axe", stack=1, levels=11, kind=56,
                     new=(2, (GEM, OATS), 3)),
        GEM: _record("Keen Gem", stack=1, kind=74),
        FEAST: _record("Slow Feast", timed=1, kind=19, cooldown=60_000),
        BRICK: _record("Brick", stack=1),
        FLY: _record("Fruit Fly", stack=1, kind=26),
        SPOON: _record("Silver Spoon"),
        GIFT: _record("Twitch Gift"),
        RIDDLE: _record("Riddle Mask", stack=1, group=2),
        STRANGE: _record("Strange Hat", stack=1, kind=14),
        NAMELESS: _record("NAMELESS_THING"),
        HONOR: _record("Medal", group=3),
        POUCH: _record("Coin Pouch", category=2001),
        13: _record("Broken Coin", category=3201, group=4),
        LURE: _record("Lure", timed=1, category=3201),
        POTION: _record("Potion", kind=41),
        HELM: _record("Shadow Helm", stack=1, levels=11, kind=24, timed=1,
                      shared=0, cooldown=10_000, new=(3, (DAGGER,), 1)),
        SHIELD: _record("Ringing Shield", stack=1, levels=11, kind=33,
                        charge=1, uses=(3, 3, 3)),
        DAGGER: _record("Worn Dagger", stack=1, kind=12, wear=100),
        CHEST: _record("Seed Chest", stack=1, kind=17, holds=(OATS,)),
        FULL: _record("Full Chest", stack=1, new=(0, (), 0), inside=0),
        ODD: _record("Odd Hourglass", stack=1, uses=(1, 2, 3)),
        FISH: _record("Red Bream", stack=1, kind=16),
    }
    #: what only the DLC's table has
    more: ClassVar[dict] = {
        DLC: _record("Ship Bell", stack=1, levels=11, kind=25)}
    #: what no shop sells and no list drops, and what only a store list does
    nowhere: ClassVar[set] = {SPOON}
    promoted: ClassVar[set] = {GIFT}

    def item_fields(self, key, names, dlc=False):
        r = (self.records | self.more if dlc else self.records).get(key)
        return None if r is None else {n: r[2][n] for n in names}

    def entry(self, _kind, key):
        if key == DLC:
            return SimpleNamespace(internal="Ship_Bell", dlc=True)
        r = self.records.get(key)
        return None if r is None else SimpleNamespace(internal=r[1],
                                                      dlc=False)

    def entries(self, kind):
        return tuple(D.Entry(kind, k, r[0], r[1], k,
                             f"{r[0]}\n{r[1]}".casefold())
                     for k, r in sorted(self.records.items(),
                                        key=lambda kr: kr[1][0])) \
            + (D.Entry(kind, DLC, "Ship Bell", "Ship_Bell", DLC,
                       "ship bell\ndlc", True),)

    def search(self, kind, text):
        words = text.casefold().split()
        return [e for e in self.entries(kind)
                if all(w in e.search for w in words)]

    def is_named(self, key):
        return self.names_read and key != NAMELESS

    def item_text(self, number):
        return f"What {number} is." if number else ""

    def item_groups(self):
        return {}

    def equip_type_name(self, key):
        return ""

    def item_sources(self, dlc=False):
        if dlc:
            return {k: {"Store_Port"} for k in self.more}
        return {k: {"Purchase_Reward_1"} if k in self.promoted else
                {"Item(1,2,3);"} if k in self.nowhere else {"Store_Her"}
                for k in self.records}

    def record_names(self, stem, dlc=False):
        if stem == "gameplayvariableinfo":
            return {LEVEL_0 + i: f"BaseCamp_Lv{i}" for i in range(6)}
        return {1: "ItemGroup_Main", 2: "ItemGroup_ETC_Quest_Equip",
                3: "ItemGroup_Equip_contributionitem", 4: "ItemGroup_money"}

    def other_fields(self, stem, key, names):
        assert stem == "inventory"
        room = {2: (self.slots, 240), 8: (self.chest_slots, 1000)}[key]
        room = dict(zip(("_defaultSlotCount", "_maxSlotCount"), room,
                        strict=True))
        return {n: room[n] for n in names}

    def item_title(self, key):
        r = self.records.get(key)
        return f"Item {key}" if r is None else r[0]


def throw_away(page) -> None:
    """Close a page and free it now. A closed page stays in memory with its
    save and its pictures, and every later test on the page gets slower."""
    from PySide6.QtCore import QCoreApplication, QEvent
    page.close()
    page.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
