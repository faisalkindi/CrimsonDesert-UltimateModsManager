"""A made-up Journal, and a save that is somewhere in it, for the tests of
the save editor's Journal."""
from __future__ import annotations

import struct
from dataclasses import replace

from cdumm.engine import journal_tables as J
from cdumm.engine import quest_tables as G
from cdumm.engine import quest_work as K
from cdumm.engine import save_items as I
from tests import map_synthetic as P
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X

OBJ = Y.OBJ
MISSION = [
    ("_key", "MissionKey", 0, 4), ("_state", "QuestStateType", 2, 1),
    ("_uiState", "MissionUIState", 2, 1), ("_branchedTime", "uint64", 0, 8),
    ("_completedTime", "uint64", 0, 8), ("_delayedTime", "uint64", 0, 8),
    ("_delayedFromMissionKey", "MissionKey", 0, 4),
    ("_uiPosition", "float3", 0, 12),
    ("_usedTagList", "StringInfoKey", 3, 4),
    ("_completeCount", "uint32", 0, 4),
    ("_overlapTargetList", "uint64", 3, 8), ("_newAlarm", "bool", 0, 1)]
TYPES = [
    *(t for t in P.TYPES if not t[0].startswith(("Quest", "Mission"))),
    ("QuestSaveData", [("_stageStateData", OBJ, 6, 0),
                       ("_missionStateList", OBJ, 6, 0),
                       ("_questStateList", OBJ, 6, 0),
                       ("_questGaugeStateList", OBJ, 6, 0),
                       ("_savedTraceMissionKey", "MissionKey", 0, 4),
                       ("_savedTraceSelfDestinationData", "float3", 0, 12)]),
    ("ContentsMiscSaveData", [("_playerHouseList", OBJ, 6, 0),
                              ("_alertHistorySaveDataList", OBJ, 6, 0)]),
    ("PlayerHouseSaveData", [("_houseKey", "HouseKey", 0, 2)]),
    ("AlertHistorySaveData", [
        ("_alertType", "AlertType", 2, 1),
        ("_knowledgeKey", "KnowledgeKey", 0, 4), ("_level", "uint32", 0, 4),
        ("_toLevel", "uint32", 0, 4), ("_expandVaryCount", "uint16", 0, 2),
        ("_varyValue", "int64", 0, 8), ("_missionKey", "MissionKey", 0, 4),
        ("_itemKey", "ItemKey", 0, 4),
        ("_characterKey", "CharacterKey", 0, 4),
        ("_blockadedFactionInfoKey", "FactionNodeKey", 0, 4),
        ("_levelGimmickSceneObjectKey", "Key", 0, 4),
        ("_sceneObjectUuid", "Uuid", 0, 16),
        ("_generatedLocalTime", "uint64", 0, 8)]),
    ("MissionStateData", MISSION),
    ("QuestStateData", [
        ("_questKey", "QuestKey", 0, 4),
        ("_delayedFromQuestKey", "QuestKey", 0, 4),
        ("_delayTime", "uint64", 0, 8), ("_branchedTime", "uint64", 0, 8),
        ("_completedTime", "uint64", 0, 8),
        ("_state", "QuestStateType", 2, 1)]),
    ("StageStateData", [
        ("_key", "StageKey", 0, 4), ("_completedTime", "uint64", 0, 8),
        ("_branchedTime", "uint64", 0, 8),
        ("_state", "QuestStateType", 2, 1)]),
    ("QuestGaugeStateData", [
        ("_key", "QuestGaugeKey", 0, 4),
        ("_state", "QuestStateType", 2, 1)]),
    ("FactionSaveData", [("_factionNodeElementSaveDataList", OBJ, 6, 0),
                         ("_factionStoredOperationRewardList", OBJ, 6, 0)]),
    ("FactionNodeElementSaveData", [
        ("_ownerFactionKey", "FactionNodeKey", 0, 4),
        ("_factionState", "FactionStateType", 2, 1),
        ("_researchProgress", "uint32", 0, 4),
        ("_blockadingFactionKey", "FactionKey", 0, 4),
        ("_blockadingNodeKey", "FactionNodeKey", 0, 4),
        ("_subBlockadingFactionKeyList", "FactionKey", 3, 4),
        ("_reviveQuestList", "QuestKey", 3, 4),
        ("_blockEventKey", "Key", 0, 4), ("_isBlock", "bool", 0, 1),
        ("_operationKey", "FactionOperationKey", 0, 4),
        ("_isSaveEnabled", "bool", 0, 1)]),
]
START, DONE, PAID = 2267378118, 1503472295, 4104166156

#: the cards
SWORD, SEA, ABYSS, PLACES, LATER, GAMES = 11, 12, 13, 14, 15, 16
#: the sealed tiles: one feat, two feats that start together, seven, a feat
#: that counts what the player has, one of the DLC, one with a prize of its
#: steps, and one on a card the game hasn't come to
ONE, TWO, SEVEN, HAVE, DLC, ODD, SOON = 101, 102, 103, 104, 105, 106, 107
#: two of The Abyss, and an ordinary one
FIRST, SECOND, PLACE = 111, 112, 121
#: some that aren't sealed and can be completed (:func:`plain`): two that
#: only count, one that teaches, and one that pays an axe
WIN, RACE, STARS, PRIZE = 131, 132, 133, 134
#: the artifact of a tile, and a step of one
SEAL = 9000


#: the quests: two of the story that are done and going on with one after
#: them; three at Hernand, one of them alone; and one of the DLC
AMBUSH, CAMP, SIEGE, FAVOR, REWARD, FISH, VOYAGE = range(51, 58)
#: the lines that run and are on show, the one followed first
GUARD, SCOUT, WHEAT, SAIL = 5221, 5222, 5411, 5711


def step(tile: int, n: int) -> int:
    return tile * 100 + n


def sealed(key: int, feats: int = 1, *, goal: int = 3, kind: str = J.PLAIN,
           dlc: bool = False, bare: bool = True) -> J.Tile:
    last = step(key, feats + 1)
    axe = K.Thing(Y.AXE, 2, 1, I.Offer(Y.AXE, 1, 0, 0, 0, (), False))
    return J.Tile(
        key, f"Trial {key}", "", "trial", (
            J.Step(step(key, 0), "Obtain the artifact", starts=tuple(
                (step(key, i), True) for i in range(1, feats + 1))),
            *(J.Step(step(key, i), f"Feat {i} of {key}", goal, kind=kind,
                     starts=((last, False),), bare=bare)
              for i in range(1, feats + 1)),
            J.Step(last, "Use the artifact")),
        ("Abyss Artifact",), dlc, True,
        I.Offer(SEAL + key, 1, 0, 0, 0, (), False, dlc=dlc),
        ((axe, 1),) if bare else None)


def nexus(key: int, *knows: int) -> J.Tile:
    """A tile of The Abyss: learn something, then restore it."""
    last = step(key, len(knows))
    return J.Tile(key, f"Isle {key}", steps=(
        *(J.Step(step(key, i), "Activate the nexus", learns=k,
                 starts=((last, True),)) for i, k in enumerate(knows)),
        J.Step(last, "Restore the Abyss", bare=False)),
        rewards=("Abyss Artifact",), play=J.PLACE)


def game(key: int, *rewards: str, gifts: int = 0) -> J.Tile:
    """A tile that isn't sealed: a step, one after it, and one that needn't
    be done. The first pays when it has something to give."""
    axe = K.Thing(Y.AXE, 2, 1, I.Offer(Y.AXE, 1, 0, 0, 0, (), False))
    return J.Tile(key, f"Game {key}", f"Play {key}.", "game", (
        J.Step(step(key, 0), "Win once", bare=not rewards,
               starts=((step(key, 1), False),)),
        J.Step(step(key, 1), "Win twice", 2),
        J.Step(step(key, 2), "Win without a hit", optional=True)),
        rewards, gifts=((axe, gifts),) if gifts else (), play="")


#: what a Cresset pays besides the bread: something for the quest items that
#: CDUMM can't make
MEMORY = 9500


def cresset(key: int) -> J.Tile:
    """A tile about an Abyss Cresset: one step, whose puzzle is solved."""
    bread = K.Thing(Y.BREAD, 2, 100, I.Offer(Y.BREAD, 100, 0, 0, 0, (), False))
    return J.Tile(
        key, "Precipice", "Look down.", "place",
        (J.Step(step(key, 0), "Obtain the artifact", bare=False),),
        ("Abyss Artifact", "Memories of Hope"),
        gifts=((bread, 1), (K.Thing(MEMORY, I.QUEST_BAG), 1)), play="",
        cresset=True)


def plain(of: J.JournalBook) -> J.JournalBook:
    """The same with a card of those that can be completed without an
    artifact."""
    more = J.Category(4, "Minigame", "cat", (J.Card(
        GAMES, "Challenge_Games", "Advice", "Games", "card", (
            game(WIN), game(RACE), game(STARS, "Knowledge: Deep Blue"),
            game(PRIZE, "Axe", gifts=1))),))
    return replace(of, base=(*of.base, more), with_dlc=(*of.with_dlc, more))


#: a quest item that only another quest gives, and a creature; CDUMM can't
#: make either
SECRET, FLY = Y.STRANGE, Y.FLY
#: the scenes of the first quest, its fights and those of others, and the
#: places they are for: the second place has two
SCENES, FIGHT, OTHER_FIGHT = (811, 812), 901, 902
FORT, TOWN = 71, 72


def works(dlc: bool = False) -> K.Works:
    """What the quests take and give. The first pays bread. The camp takes
    three breads for an axe, teaches a colour, and pays money with a mark
    on its last step. The traitor takes the secret, which the favor gives for two
    spoons. The reward takes a creature and nothing else is in it. The fisher
    has a step without a name that stays open, one that takes a creature, and
    one with two extra goals."""
    def gives(*items: tuple[int, int], marked: bool = False, knows=(),
              trust=()) -> K.Result:
        return K.Result(K.GIVES, (PAID,) if marked else (), items, knows, trust)

    def takes(item: int, n: int = 1, insists: bool = True) -> K.Result:
        return K.Result(K.TAKES, item=item, count=n, insists=insists)

    def goal(key: int, *of: K.Result, extra: bool = False) -> K.Task:
        return K.Task(key, optional=extra, results=of)

    def top(key: int, *goals: K.Task, named: bool = True, starts=(),
            results=()) -> K.Task:
        return K.Task(key, named, False, results, goals, starts)

    def thing(key: int, bag: int, stack: int, *, made: bool = True,
              gift: bool = False) -> K.Thing:
        return K.Thing(key, bag, stack, I.Offer(
            key, stack, 0, 0, 0, (), False) if made else None, gift)

    of = {
        AMBUSH: K.Work((top(511, goal(5111, gives((Y.BREAD, 2)))),),
                       frozenset(SCENES)),
        CAMP: K.Work((
            top(521, goal(5211), starts=(522,)),
            top(522, goal(5221, takes(Y.BREAD, 3), gives((Y.AXE, 1))),
                goal(5222, gives(knows=(COLOUR,))), starts=(523,)),
            top(523, goal(5231), results=(gives((1, 500), marked=True),)))),
        SIEGE: K.Work((top(531, goal(5311, takes(SECRET))),), frozenset(),
                      (K.Gauge(FIGHT, (FORT, TOWN)),)),
        FAVOR: K.Work((top(541, goal(5411, takes(Y.SPOON, 2),
                                     gives((SECRET, 1)))),)),
        REWARD: K.Work((top(551, goal(5511, takes(FLY))),), frozenset(),
                       (K.Gauge(OTHER_FIGHT, (TOWN,)),)),
        FISH: K.Work((
            top(560, named=False, starts=(561, 562)),
            top(561, goal(5611, takes(FLY), gives((1, 9)))),
            top(562, goal(5621, gives((1, 100))),
                goal(5622, gives((Y.OATS, 5), (Y.PAPER, 1),
                                 trust=(("Contribution_Hernand", 600),)),
                     extra=True), goal(5623, extra=True))))}
    if dlc:
        of[VOYAGE] = K.Work((top(571, goal(5711, gives((Y.DLC, 1)))),))
    return K.Works(of, {t.key: t for t in (
        thing(1, 2, 100_000, made=False), thing(Y.BREAD, 2, 100),
        thing(Y.OATS, 2, 100, gift=True), thing(Y.PAPER, 2, 5),
        thing(Y.AXE, 2, 1), thing(Y.SPOON, 5, 100),
        thing(SECRET, 5, 1, made=False), thing(FLY, 2, 1, made=False),
        thing(Y.DLC, 2, 1))}, frozenset((571, 5711)) if dlc else frozenset())


def quests(dlc: bool = False) -> G.QuestBook:
    def made(key: int, title: str, *steps: tuple[str, ...], **more
             ) -> G.Quest:
        return G.Quest(key, f"Quest_{title}", title, f"About {title}.",
                       "quest", steps=tuple(G.QuestStep(
                           key * 10 + i, name, f"How to {name}.",
                           objectives=tuple(G.Objective(
                               key * 100 + i * 10 + n, line)
                               for n, line in enumerate(lines, 1)))
                           for i, (name, *lines) in enumerate(steps, 1)),
                       **more)

    def story(chapter: int) -> dict:
        return {"story": True, "chapter": f"Chapter {chapter}",
                "chapter_title": f"Part {chapter}"}

    hernand = {"region": "Hernand", "faction": "The Guild"}
    of = [
        made(AMBUSH, "Ambush", ("Fight", "Win the fight"), **story(1)),
        made(CAMP, "A New Camp", ("Pitch the tents", "Find some wood"),
             ("Keep watch", "Stand guard", "Send a scout"),
             ("Leave the hills", "Walk to the city"), **story(2)),
        made(SIEGE, "The Traitor Falls", ("Storm the gate",
                                          "Break the gate"), **story(3)),
        made(FAVOR, "A Favor", ("Grind the wheat", "Bring the wheat"),
             **hernand),
        made(REWARD, "A Reward", ("Meet the guild", "Knock"), **hernand),
        made(FISH, "The Lone Fisher", ("Catch a fish", "Cast the line"),
             untraced=True, **hernand)]
    if dlc:
        of.append(made(VOYAGE, "Voyage", ("Leave the harbour", "Set sail"),
                       dlc=True, region="Great Ocean"))
    return G.QuestBook({q.key: q for q in of}, (
        G.Link(AMBUSH, CAMP, G.STARTS), G.Link(CAMP, SIEGE),
        G.Link(AMBUSH, FAVOR), G.Link(FAVOR, REWARD, part=True),
        G.Link(SIEGE, REWARD, whole=False)), {
            s.key: s.title for q in of for s in (
                *q.steps, *(o for x in q.steps for o in x.objectives))},
        works(dlc))


#: knowledge: two creatures a challenge counts, a recipe that teaches a
#: dish, a colour, and what can't be added
CAT, DOG, RECIPE, DISH, COLOUR, HERO, CLUE, SHOP, WHALE = range(3001, 3010)
#: the groups: creatures with a group in it, manuals, and the story
CREATURES, PETS, MANUALS, TALES = 31, 32, 33, 34


def book() -> J.JournalBook:
    def card(key: int, name: str, title: str, *tiles: J.Tile) -> J.Card:
        return J.Card(key, name, "Advice", title, "card", tiles,
                      all(t.dlc for t in tiles))

    base = (
        J.Category(1, "Exploration", "cat", (
            card(ABYSS, J.ABYSS, "The Abyss", nexus(FIRST, P.OPEN),
                 nexus(SECOND, P.SKY, P.KNOWN)),
            card(PLACES, "Challenge_Places", "Secret Places",
                 cresset(PLACE)))),
        J.Category(2, "Mastery", "cat", (
            card(SWORD, "Challenge_Sword", "Sword", sealed(ONE),
                 sealed(TWO, 2), sealed(SEVEN, 7),
                 sealed(HAVE, kind=J.HAVE), sealed(ODD, bare=False)),
            card(LATER, "Challenge_Later", "Later", sealed(SOON)))))

    def entry(key: int, name: str, group: int, kind: str, **more) -> J.Entry:
        return J.Entry(key, name, "know", (f"About {name}.",), group,
                       kind=kind, **more)

    entries = [
        entry(CAT, "Lynx", PETS, J.READ, counted=True, on_map=True),
        entry(DOG, "Dog", PETS, J.READ, counted=True),
        entry(WHALE, "Whale", CREATURES, J.READ, dlc=True),
        entry(RECIPE, "Stew Manual", MANUALS, J.PARTNER, partners=(DISH,),
              stops=True),
        entry(DISH, "Stew", MANUALS, J.RECIPE),
        entry(COLOUR, "Deep Blue", MANUALS, J.DYE),
        entry(SHOP, "Trade Permit", MANUALS, J.SHOP),
        entry(HERO, "The Traitor", TALES, J.STORY),
        entry(CLUE, "A Clue", TALES, J.QUEST)]
    return J.JournalBook(
        base, (*base, J.Category(3, "Charting the Unknown", "cat", (
            card(SEA, "Challenge_Sea", "Voyage", sealed(DLC, dlc=True)),))),
        {e.key: e for e in entries},
        {g.key: g for g in (
            J.Group(CREATURES, "Creatures", "", "icon", 0, (PETS,),
                    (WHALE,)),
            J.Group(PETS, "Pets", "Unknown Animals", "icon", CREATURES, (),
                    (CAT, DOG)),
            J.Group(MANUALS, "Crafting Manuals", "", "icon", 0, (),
                    (RECIPE, DISH, COLOUR, SHOP)),
            J.Group(TALES, "Quests", "", "icon", 0, (), (HERO, CLUE),
                    True))},
        (CREATURES, MANUALS, TALES), True, {CLUE: (step(PLACE, 0),)},
        quests(), quests(True),
        {k: (step(HAVE, 1),) for k in (CAT, DOG)})


def tags(*of: int) -> bytes:
    return struct.pack(f"<{len(of)}I", *of)


#: a step or a tile that waits, that runs and is on show, and a finished one
WAITS = {"_state": 2, "_newAlarm": 0}
RUNS = {"_state": 2, "_uiState": 1, "_branchedTime": 700,
        "_usedTagList": tags(START), "_newAlarm": 0}
ENDED = {"_state": 5, "_uiState": 1, "_completedTime": 800,
         "_usedTagList": tags(START, DONE)}


def rows(**more: dict | None) -> dict[int, dict]:
    """The rows of a save: all sealed tiles wait for their artifact.
    ``more`` are other fields for one of them, or None for no row, by its
    number after an underscore."""
    out: dict[int, dict] = {}
    for c in (c for g in book().with_dlc for c in g.cards):
        for t in c.tiles:
            out[t.key] = dict(WAITS)
            if t.sealed:
                out[t.steps[0].key] = {**WAITS, "_uiState": 1}
            else:
                out |= {s.key: dict(RUNS) for s in t.steps}
    # the game runs what the player hasn't met too, but doesn't show it
    out |= {511: dict(ENDED), 5111: dict(ENDED), 521: dict(ENDED),
            5211: dict(ENDED), 522: dict(RUNS), GUARD: dict(RUNS),
            SCOUT: dict(RUNS), 541: dict(RUNS), WHEAT: dict(RUNS),
            531: dict(WAITS), 5311: dict(WAITS), 571: dict(RUNS),
            SAIL: dict(RUNS)}
    for name, fields in more.items():
        key = int(name[1:])
        if fields is None:
            out.pop(key, None)
        else:
            out[key] = {**out.get(key, {}), **fields}
    return out


#: how a place is that somebody holds
_TAKEN = {"_factionState": 3, "_researchProgress": 7,
          "_blockadingFactionKey": 4, "_blockadingNodeKey": 5,
          "_subBlockadingFactionKeyList": tags(4, 6),
          "_reviveQuestList": tags(8), "_blockEventKey": 9, "_isBlock": 1,
          "_isSaveEnabled": 1}
HELD = {FORT: _TAKEN, TOWN: _TAKEN, 73: _TAKEN}


def save_body(*, missions: dict[int, dict] | None = None,
              quests: dict[int, int] | None = None, held=(),
              counter_items=(), types=TYPES, tracked: int | None = GUARD,
              alerts=(), more=(), fights=(), places=None, scenes=(),
              chest=(), houses=(), waiting=(), **lists) -> bytes:
    """The bag, the skills and the map of the other tests, quest items
    (``held``: item key and slot), the Journal's rows, the ``fights`` and
    their ``places``, ``more`` blocks, and more ``scenes`` with their state.
    A quest is its state, or all of its fields. ``chest`` is the Private
    Storage (``save_editor_synthetic.chest``), if there is one. ``houses``
    are the HouseKeys of the player's, and ``waiting`` rewards of jobs."""
    missions = rows() if missions is None else missions
    quests = {P.QUEST: 2, SWORD: 2, SEA: 2, ABYSS: 2, PLACES: 2, LATER: 1,
              GAMES: 2, AMBUSH: 5, CAMP: 2, SIEGE: 2, FAVOR: 2} \
        if quests is None else quests
    seen = P.seen()
    return Y.body([
        ("CharacterStatusSaveData", {"_currentRestoreCodeVersionXXX": 40}),
        ("EquipmentSaveData", {}),
        ("FogSaveData", {"_fogRLESaveData": P.runs(seen)}),
        ("DiscoveredLevelGimmickSceneObjectSaveData", {
            "_discoveredLevelGimmickSceneObjectSaveDataList": []}),
        ("InventorySaveData", {
            "_platformUniqueId": 1, "_inventorylist": [
                ("InventoryElementSaveData", {
                    "_inventoryKey": 5, "_itemList": [
                        Y.item(key, 4000 + slot, 1, slot)
                        for key, slot in held]}),
                ("InventoryElementSaveData", {
                    "_inventoryKey": 2, "_itemList": [
                        *Y.bag_items(), *counter_items]}), *chest]}),
        ("QuestSaveData", {
            "_stageStateData": [("StageStateData", {
                "_key": k, "_completedTime": 900 - i})
                for i, k in enumerate((1, *SCENES))] + [
                ("StageStateData", {"_key": k, "_state": s})
                for k, s in scenes],
            "_questGaugeStateList": [
                ("QuestGaugeStateData", {"_key": k, "_state": s})
                for k, s in dict(fights).items()],
            "_missionStateList": [
                ("MissionStateData", {"_key": k, **v})
                for k, v in missions.items()],
            "_questStateList": [
                ("QuestStateData", {"_questKey": k, **(
                    s if isinstance(s, dict) else {"_state": s})})
                for k, s in quests.items()],
            **({"_savedTraceMissionKey": tracked}
               if tracked is not None else {})}),
        ("ContentsMiscSaveData", {"_playerHouseList": [
            ("PlayerHouseSaveData", {"_houseKey": k}) for k in houses],
            "_alertHistorySaveDataList": [
            ("AlertHistorySaveData", a) for a in alerts]}),
        ("FactionSaveData", {"_factionNodeElementSaveDataList": [
            ("FactionNodeElementSaveData", {"_ownerFactionKey": k, **v})
            for k, v in (HELD if places is None else places).items()],
            "_factionStoredOperationRewardList": list(waiting)}),
        *more, X.knowledge(**lists)], types)


class Catalog(P.Catalog):
    def __init__(self):
        super().__init__()
        self._journal_book = book()
