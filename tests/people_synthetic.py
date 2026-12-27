"""Made-up people, and a save that has met some of them, for the tests of the
save editor's people."""
from __future__ import annotations

from cdumm.engine import journal_tables as J
from cdumm.engine import people_links as L
from cdumm.engine import people_tables as P
from tests import map_synthetic as M
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X

OBJ = Y.OBJ
_COUNTERS = ("_gimmickEventDailyCountData", "_actionFrameEventDailyCountData",
             "_talkEventDailyCountData", "_presentDailyCountData")
_PEOPLE = [
    ("FriendlySaveData", [("_friendlyDataList", OBJ, 6, 0)]),
    ("FriendlyElementSaveData", [
        ("_characterKey", "CharacterKey", 0, 4), ("_levelData", OBJ, 4, 8),
        ("_threatRewarded", "bool", 0, 1),
        ("_nextFeedTime", "uint64", 0, 8)]),
    ("ExperienceLevelSaveData", [
        ("_level", "uint32", 0, 4), ("_exp", "int64", 0, 8),
        *((n, OBJ, 4, 8) for n in _COUNTERS)]),
    ("FriendlyDailyCountSaveData", [
        ("_lastUpdateTime", "uint64", 0, 8), ("_dailyCount", "uint32", 0, 4)]),
    ("FieldNPCSaveData", [
        ("_fieldNpcSaveDataKey", "Key", 0, 4),
        ("_characterKey", "CharacterKey", 0, 4), ("_friendly", OBJ, 4, 8),
        ("_isGiftRewardGranted", "bool", 0, 1)]),
]
TYPES = [*M.TYPES, *_PEOPLE]

#: people by their entry in the codex
(ANNA, BRAM, CARLA, DORIS, EMIL, FRITZ, GERDA, HANS, ILSE, JAKOB) = range(
    7001, 7011)
#: and by their character, tens apart for those there are two of
C = {k: (k - 7000) * 10 for k in range(ANNA, JAKOB + 1)}
LENA = 990                                  # Trust, but no entry
HORSE, HEN, STONE, ALONE = 501, 502, 503, 504
GUILD, CREW, BAND = 31, 32, 33
RECIPE, SECRET = 801, 802
HUNT, FEAST, SEEK = 601, 602, 603
SMITHY, TAVERN, HARBOUR = 41, 42, 43


def trust(key: int, low: int = P.MOST) -> P.Need:
    return P.Need(P.TRUST, key=C.get(key, key), low=low, high=P.MOST)


def _not(need: P.Need) -> P.Need:
    return P.Need(P.NOT, (need,))


def knowledge(people: list[P.Person]) -> J.JournalBook:
    """What the game uses their entries for: a quest waits for Doris, and a
    challenge counts Emil."""
    return J.JournalBook(entries={p.key: J.Entry(
        p.key, p.name, kind=J.QUEST if p.key == DORIS else J.READ,
        dlc=p.dlc, levels=p.tells) for p in people if p.key > 0},
        sorted=True, wanted={DORIS: (SEEK,)}, counts={EMIL: (FEAST,)})


def book() -> P.PeopleBook:
    people = [
        P.Person(ANNA, "Anna", ("Anna bakes in Oldtown.",
                                 "Anna left Oldtown."), "anna", "Bakers",
                 "The North", "Oldtown", (GUILD,), (C[ANNA],), "Bakery"),
        P.Person(BRAM, "Bram", ("He leads the guild.",), "", "Nobles",
                 "The North", "", (GUILD,), (C[BRAM],)),
        P.Person(CARLA, "Carla", (), "", "Smiths", "The North", "Oldtown",
                 (BAND, CREW), (C[CARLA],), "Smithy"),
        P.Person(DORIS, "Doris", (), "", "Smiths", "The North", "Oldtown",
                 (), (C[DORIS],)),
        P.Person(EMIL, "Emil", (), "", "Hunters", "", "", (GUILD,),
                 (C[EMIL],)),
        P.Person(FRITZ, "Fritz", (), "", "Hunters", "The South", "",
                 (GUILD,), (C[FRITZ],)),
        P.Person(GERDA, "Gerda", (), "", "Sailors", "The Sea", "", (),
                 (C[GERDA],), dlc=True),
        # there are two of him, and one was met
        P.Person(HANS, "Hans", (), "", "Guards", "The South", "", (),
                 (C[HANS], C[HANS] + 1)),
        P.Person(ILSE, "Ilse", (), "", "Guards", "The South", "", (),
                 (C[ILSE], C[ILSE] + 1)),
        # without Trust
        P.Person(JAKOB, "Jakob", (), "", "Ghosts", "The South", "", (),
                 (C[JAKOB],)),
        P.Person(-LENA, "Lena", who=(LENA,))]
    chars = [P.Character(k, p.name, start=30 if p.key == CARLA else 0,
                         gift=p.key in (ANNA, FRITZ, HANS), dlc=p.dlc,
                         gives={ANNA: "Pie", HANS: "The Tongs"}.get(
                             p.key, ""), only=p.key == HANS,
                         waits=(HUNT,) if p.key == FRITZ else (),
                         love=p.key == ANNA, trust=p.key != JAKOB)
             for p in people for k in p.who]
    crowd = {HORSE: P.Character(HORSE, "Horse", owned=True),
             HEN: P.Character(HEN, "Hen", unique=False, where="The North"),
             ALONE: P.Character(ALONE, "Somebody Alone", shop="A stall")}

    def ware(item, name, shop, need, dlc=False):
        return P.Ware(item, name, shop, {
            SMITHY: "Smithy", TAVERN: "Tavern", HARBOUR: "Harbour"}[shop],
            need, dlc)
    wares = {
        C[ANNA]: (
            ware(1, "Bread", TAVERN, trust(ANNA, P.SOME)),
            ware(2, "Cake Recipe", TAVERN, P.Need(P.ALL, (
                trust(ANNA), _not(P.Need(P.KNOWS, key=RECIPE, low=1))))),
            ware(3, "Map", TAVERN, P.Need(P.ALL, (
                P.Need(P.ANY, (trust(EMIL), trust(ANNA))),
                P.Need(P.KNOWS, key=SECRET, low=1)))),
            ware(4, "Medal", TAVERN, P.Need(P.ALL, (
                trust(ANNA), P.Need(P.QUEST, key=HUNT),
                P.Need(P.MISSION, key=FEAST), P.Need(P.OTHER)))),
            ware(5, "Pearl", HARBOUR, trust(ANNA), True)),
        C[CARLA]: (ware(6, "Hammer", SMITHY, trust(CARLA)),
                   ware(6, "Hammer", SMITHY, trust(CARLA, P.SOME), True),
                   ware(7, "Anvil", SMITHY, trust(CARLA), True)),
    }
    ties = (
        L.Tie(BRAM, ANNA, L.FAMILY, "save.people.tie_father", above=True),
        L.Tie(ANNA, CARLA, L.FRIEND, "save.people.tie_friend"),
        L.Tie(ANNA, EMIL, L.RIVAL, "save.people.tie_rival"),
        L.Tie(CARLA, ANNA, L.RIVAL, "save.people.tie_betrayed", sure=False),
        L.Tie(ANNA, HANS, L.KNOWN, "save.people.tie_knows", told_by=EMIL),
        # what comes later
        L.Tie(CARLA, BRAM, L.RIVAL, "save.people.tie_threatens", told_by=CARLA, level=2),
        L.Tie(ANNA, FRITZ, L.FRIEND, "save.people.tie_friend", dlc=True),
        L.Tie(ANNA, GERDA, L.FRIEND, "save.people.tie_friend", dlc=True),
    )
    return P.PeopleBook(
        {p.key: p for p in people}, {c.key: c for c in chars},
        {GUILD: P.Faction(GUILD, "The Guild", "", BRAM),
         CREW: P.Faction(CREW, "The Crew"),
         BAND: P.Faction(BAND, "The Band", "", CARLA, told_at=2)}, ties, wares,
        frozenset({SMITHY, HARBOUR}), {RECIPE: "Cake Recipe",
                                       SECRET: "The Hidden Door"},
        {HUNT: "The Long Hunt"}, {FEAST: "The Feast"},
        knowledge=knowledge(people),
        sellers=frozenset({EMIL}), more=crowd.get)


def level(value: int | None) -> tuple[str, dict]:
    """A Trust, with its counters as the game leaves them."""
    out = {"_level": 0, **{n: ("FriendlyDailyCountSaveData", {})
                           for n in _COUNTERS}}
    if value is not None:
        out["_exp"] = value & (1 << 64) - 1
    return "ExperienceLevelSaveData", out


#: character -> Trust, as the save begins
TRUST = {C[ANNA]: 20, C[BRAM]: 100, C[HANS] + 1: None, C[FRITZ]: 5,
         HORSE: 80, ALONE: -10}
#: number, character, Trust and whether the gift was given
FIELD = ((1, C[ANNA], 20, 0), (2, C[BRAM], 100, 1), (3, HEN, 7, 0),
         (4, HEN, None, 0), (5, STONE, 0, 0))
KNOWN = {ANNA: (1, 11), BRAM: (1, 12), CARLA: (1, 13), HANS: (1, 14),
         ILSE: (1, 15), JAKOB: (1, 16), FRITZ: (1, 17)}


def save_body(*, trust=None, field=FIELD, quests=None, missions=None,
              known=None, types=TYPES, leave_out: tuple[str, ...] = (),
              people=None) -> bytes:
    """The bag, skills and map of the other tests, and people."""
    trust = TRUST if trust is None else trust
    if people is None:
        people = [("FriendlyElementSaveData", {
            "_characterKey": k, "_levelData": level(v)})
            for k, v in trust.items()]
    blocks = [
        ("EquipmentSaveData", {}),
        ("CharacterStatusSaveData", {"_currentRestoreCodeVersionXXX": 40}),
        ("FogSaveData", {"_fogRLESaveData": M.runs(M.seen())}),
        ("DiscoveredLevelGimmickSceneObjectSaveData", {}),
        *(("FieldNPCSaveData", {
            "_fieldNpcSaveDataKey": n, "_characterKey": k,
            "_friendly": level(v), **({"_isGiftRewardGranted": g} if g
                                      else {})})
          for n, k, v, g in field),
        ("FriendlySaveData", {"_friendlyDataList": people} if people else {}),
        ("InventorySaveData", {
            "_platformUniqueId": 1, "_inventorylist": [
                ("InventoryElementSaveData", {
                    "_inventoryKey": 2, "_itemList": Y.bag_items()})]}),
        ("QuestSaveData", {
            "_questStateList": [
                ("QuestStateData", {"_questKey": k, "_state": s})
                for k, s in (quests or {HUNT: 2}).items()],
            "_missionStateList": [
                ("MissionStateData", {"_key": k, "_state": s})
                for k, s in (missions or {FEAST: 5}).items()]}),
        X.knowledge(known={**X.KNOWN, **(KNOWN if known is None else known)})]
    return Y.body([b for b in blocks if b[0] not in leave_out], types)


class Catalog(M.Catalog):
    def __init__(self):
        super().__init__()
        self._people_book = book()
