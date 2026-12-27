"""A made-up map, and a save that has seen a little of it, for the tests of
the save editor's map."""
from __future__ import annotations

import struct

from cdumm.engine import map_tables as M
from cdumm.engine.dlc_gate import DlcAccess
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X

OBJ = Y.OBJ
TYPES = [
    *X.TYPES,
    ("CharacterStatusSaveData", [
        ("_currentRestoreCodeVersionXXX", "uint32", 0, 4)]),
    ("FogSaveData", [("_fogRLESaveData", OBJ, 4, 8)]),
    ("SimpleRunLengthEncodingSaveData", [
        ("_jumpingTable", "uint32", 3, 4), ("_codeList", "uint8", 3, 1),
        ("_lengthList", "uint8", 3, 1)]),
    ("DiscoveredLevelGimmickSceneObjectSaveData", [
        ("_discoveredLevelGimmickSceneObjectSaveDataList", OBJ, 6, 0)]),
    ("LevelGimmickSceneObjectElementSaveData", [
        ("_levelGimmickSceneObjectInfoKey", "Key", 0, 4),
        ("_sceneObjectUuid", "Uuid", 0, 16),
        ("_fogPivotPosition", "float3", 0, 12), ("_isCompleted", "bool", 0, 1)]),
    ("QuestSaveData", [("_questStateList", OBJ, 6, 0),
                       ("_missionStateList", OBJ, 6, 0)]),
    ("MissionStateData", [("_key", "MissionKey", 0, 4),
                          ("_state", "QuestState", 2, 1)]),
    ("QuestStateData", [("_questKey", "QuestKey", 0, 4),
                        ("_state", "QuestState", 2, 1)]),
]

#: types of objects
CHEST, ORE, NEXUS, ISLAND, SEA, WELL, CRESSET = 1, 2, 3, 4, 5, 6, 7
#: knowledge that opens a nexus, and what marks areas
OPEN, HELD, KNOWN, SKY, DEEP = 901, 902, 9999, 903, 904
TOWN, DEN, SHORE, HOME = 911, 912, 913, 914
#: and that names places and factions
CAMP, CLAN, REEF, SECRET = 921, 922, 923, 924
#: and who keeps a shop
TRADER, STALL, FERRY, SPY = 931, 932, 933, 934
#: the quest HELD waits for
QUEST = 500


def uuid(n: int) -> bytes:
    return bytes([n]) * 16


def point(kind: int, n: int, what: str, x: float = 0, dlc: bool = False,
          apart: float = 0, know: int = 0, travel: str = "",
          steps: tuple[int, ...] = (), sometimes: bool = False,
          challenge: int = 0) -> M.Point:
    return M.Point(kind, uuid(n), x, 0.0, 0.0, what, dlc, apart, know,
                   travel, steps, sometimes, challenge)


def land() -> M.Land:
    """The upper half is one region, the lower one another, with a strip of
    the DLC's between them."""
    side, half = M.SIZE, M.SIZE // 2
    return M.Land([(7, side * half - 5), (9, 10), (8, side * half - 5)])


def book() -> M.MapBook:
    hold = (M.Hold("needed by the quest A Long Way", QUEST),)
    return M.MapBook(
        (point(CHEST, 1, "chests"), point(CHEST, 2, "chests"),
         point(CHEST, 3, "chests", dlc=True),
         # the same id, for another type
         point(WELL, 1, "camps"),
         *(point(ORE, 20 + i, "ores", x, apart=30)
           for i, x in enumerate((0, 20, 40, 60, 100))),
         point(NEXUS, 5, "", know=OPEN, travel="ground"),
         point(NEXUS, 6, "", know=HELD, travel="ground"),
         point(NEXUS, 7, "", know=KNOWN, travel="ground"),
         point(ISLAND, 8, "", know=SKY, travel="sky"),
         point(SEA, 9, "", dlc=True, know=DEEP, travel="sea"),
         *(point(CRESSET, n, "ruins", steps=(n, 100 + n),
                 challenge=200 + n)
           for n in (10, 11, 12))),
        (M.Area(TOWN, 2, "Town", 7), M.Area(DEN, 1, "Den", 8),
         M.Area(SHORE, 2, "Shore", 9, True), M.Area(HOME, 2, "Home", 8)),
        (M.Lore(CLAN, 1, "Clan"), M.Lore(CAMP, 2, "Camp"),
         M.Lore(REEF, 2, "Reef", True), M.Lore(SECRET, 1, "Secret")),
        (M.Shop(TRADER), M.Shop(STALL), M.Shop(FERRY, True), M.Shop(SPY)),
        {HELD: hold, DEN: (M.Hold("part of a challenge"),),
         SPY: (M.Hold("the story checks if you know them"),),
         SECRET: (*hold, M.Hold("the story checks if you know them"))},
        land(), {7: "Town", 8: "Home", 9: "Shore"}, frozenset({7, 8}),
        frozenset({9}),
        # SHORE's name wants more than walking in gives; HOME isn't a place
        named={TOWN: 2, DEN: 2, SHORE: 3, CAMP: 2, REEF: 2})


OPEN_DLC = DlcAccess(1, "The DLC", "", True)
SHUT_DLC = DlcAccess(1, "The DLC", "Not here.", True)


def runs(bits: bytes) -> tuple[str, dict]:
    """A map as the game keeps it."""
    from cdumm.engine import save_map as W
    return "SimpleRunLengthEncodingSaveData", dict(
        zip(("_jumpingTable", "_codeList", "_lengthList"), W.pack(bits)))


def seen(size: int = M.SIZE) -> bytes:
    """A map with its first and last few pixels uncovered."""
    out = bytearray(size * size // 8)
    out[:3], out[-2:] = b"\xff\x0f\x80", b"\x01\x03"
    return bytes(out)


def save_body(*, old: bool = False, bits: bytes | None = None,
              quests: dict[int, int] | None = None, places=((CHEST, 1),
                                                            (ORE, 20)),
              steps: dict[int, int] | None = None, marks=(),
              types=TYPES, leave_out: str = "", **lists) -> bytes:
    """The bag and the skills of the other tests, and a map. ``marks`` are
    places that were come across, with what else is known of them."""
    bits = seen(M.OLD_SIZE if old else M.SIZE) if bits is None else bits
    blocks = [
        ("CharacterStatusSaveData",
         {} if old else {"_currentRestoreCodeVersionXXX": 40}),
        ("EquipmentSaveData", {}),
        ("FogSaveData", {"_fogRLESaveData": runs(bits)} if bits else {}),
        ("DiscoveredLevelGimmickSceneObjectSaveData", {
            "_discoveredLevelGimmickSceneObjectSaveDataList": [
                ("LevelGimmickSceneObjectElementSaveData", {
                    "_levelGimmickSceneObjectInfoKey": k,
                    "_sceneObjectUuid": int.from_bytes(uuid(n), "little"),
                    **more}) for k, n, more in (
                        *((k, n, {"_isCompleted": 1}) for k, n in places),
                        *marks)]}),
        ("InventorySaveData", {
            "_platformUniqueId": 1, "_inventorylist": [
                ("InventoryElementSaveData", {
                    "_inventoryKey": 2, "_itemList": Y.bag_items()})]}),
        ("QuestSaveData", {"_questStateList": [
            ("QuestStateData", {"_questKey": k, "_state": s})
            for k, s in (quests or {QUEST: 2}).items()],
            "_missionStateList": [
                ("MissionStateData", {"_key": k, "_state": s})
                for k, s in (steps or {}).items()]}),
        X.knowledge(**lists)]
    return Y.body([b for b in blocks if b[0] != leave_out], types)


class Catalog(X.Catalog):
    def __init__(self):
        super().__init__()
        self._map_book = book()


# ── the file with the objects ──────────────────────────────────────────


def text(s: str) -> bytes:
    return struct.pack("<I", len(s.encode())) + s.encode()


def an_object(kind: int, n: int, *, drop: int = 0, gimmick: int = 0,
              x: float = 1.5, linked: int = 0, again: int | None = None,
              part: int = 0, alias: str = "") -> bytes:
    return (struct.pack("<I", linked) + bytes(20 * linked)
            + text("object/a.prefab") + text("Caf\u00e9") + text(alias)
            + uuid(n) + bytes(16)
            + struct.pack("<10f", x, 2, 3, 0, 0, 0, 1, 1, 1, 1)
            + struct.pack("<10f3f", *[0] * 13)
            + struct.pack("<8IB", kind if again is None else again, 0, part, 0,
                          drop, gimmick, 0, 0, 0)
            + struct.pack("<I", 2) + text("Node") + text("root"))


def objects(*groups: tuple[int, list[bytes]]) -> bytes:
    return struct.pack("<I", len(groups)) + b"".join(
        struct.pack("<II", kind, len(got)) + b"".join(got)
        for kind, got in groups)
