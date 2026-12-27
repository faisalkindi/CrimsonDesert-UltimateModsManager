"""A made-up skill tree and a save that has learned some of it, for the
tests of the save editor's skills."""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from cdumm.engine import skill_tree as T
from tests import save_editor_synthetic as Y

OBJ = Y.OBJ
#: the types a save has for skills, after the save editor's own
TYPES = [
    *Y.TYPES,
    ("KnowledgeSaveData", [
        ("_list", OBJ, 6, 0), ("_skillLearnSaveDataList", OBJ, 6, 0),
        ("_skillPointSaveDataList", OBJ, 6, 0),
        ("_learnedFollowLearnKnowledge", OBJ, 6, 0)]),
    ("KnowledgeElementSaveData", [
        ("_key", "KnowledgeKey", 0, 4), ("_level", "uint32", 0, 4),
        ("_learnedFieldTime", "uint64", 0, 8), ("_isNewMark", "bool", 0, 1)]),
    ("SkillLearnElementSaveData", [
        ("_knowledgeKey", "KnowledgeKey", 0, 4),
        ("_usedArtifactCount", "int64", 0, 8),
        ("_skillPointOwnerType", "SkillPointOwnerType", 2, 1)]),
    ("SkillPointSaveData", [
        ("_skillPointOwnerType", "SkillPointOwnerType", 2, 1),
        ("_currentSkillPoint", "uint16", 0, 2),
        ("_elapsedSkillPoint", "uint16", 0, 2)]),
    ("FollowLearnElementSaveData", [
        ("_knowledgeKey", "KnowledgeKey", 0, 4),
        ("_learnFromTypeRaw", "uint8", 0, 1)]),
]

#: Kliff's: he starts with SLASH; KICK needs its level 2, THROW needs KICK
SLASH, KICK, THROW, STORY, EXTRA, TRADE, STAMINA = 1, 2, 3, 4, 5, 6, 7
#: Damiane's
AIM, SHOT = 21, 22
#: Oongka's
ROAR = 31
#: what comes with SLASH level 3, KICK and THROW
SPIN, SWEEP, ALONE = 101, 102, 103


def _level(name, cost=1, **more) -> T.Level:
    return T.Level(name, f"What {name} does.", cost, **more)


def book() -> T.SkillBook:
    def know(key, name, *levels, owner=0, default=False):
        return T.Know(key, name, "", default, owner, levels)

    knows = [
        know(SLASH, "Slash", _level("Slash", None), _level("Slash"),
             _level("Slash", 2, links=(SPIN,)), default=True),
        know(KICK, "Kick", _level(
            "Kick", needs=((SLASH, 2),), links=(SWEEP,), variants=(
                T.Variant(700, "Sword Kick", "With a sword.", ""),))),
        know(THROW, "Throw", _level("Throw", needs=((KICK, 1),),
                                    links=(ALONE,))),
        know(STORY, "Old Tale", _level("Old Tale", None, ways=(T.FOUND,))),
        know(EXTRA, "Extra", _level("Extra")),
        know(TRADE, "Trade", _level("Trade", also=("5 \u00d7 Stone",))),
        know(STAMINA, "Stamina", _level("Stamina"), _level("Stamina")),
        know(AIM, "Aim", _level("Aim"), owner=2),
        know(SHOT, "Shot", _level("Shot"), owner=2),
        know(ROAR, "Roar", _level("Roar"), owner=1),
        *(know(k, n, _level(n, None), owner=3) for k, n in (
            (SPIN, "Spin"), (SWEEP, "Sweep"), (ALONE, "Alone"))),
    ]
    line = ((640.0, 330.0),)
    kliff = T.Tree(0, "Kliff", (
        T.Node(1, SLASH, 640, 390, 0, (), (2,)),
        T.Node(2, KICK, 640, 270, 0, ((1, line), (99, ())), (3,)),
        T.Node(3, THROW, 760, 210, 1, ((2, ()),)),
        T.Node(4, STORY, 520, 210, 2, ((2, ()),)),
        T.Node(5, EXTRA, 400, 390, 3, (), (), True),
        T.Node(6, TRADE, 880, 390, 4),
        T.Node(7, STAMINA, 640, 60, T.STAMINA),
    ), (T.Weapon(600, "OneHandSword", "", True),
        T.Weapon(700, "TwoHandSword"), T.Weapon(800, "Fist")))
    damiane = T.Tree(2, "Damiane", (
        T.Node(1, AIM, 640, 390, 0), T.Node(2, SHOT, 640, 270, 0)))
    oongka = T.Tree(1, "Oongka", (T.Node(1, ROAR, 640, 390, 1),))
    return T.SkillBook((kliff, damiane, oongka),
                       {k.key: k for k in knows})


#: what :func:`wide_book` has more, Kliff's: FLARE and BLAZE (Damiane's) only
#: come with FIRE, GLIDE is given and brings WIND at level 2, its level 3
#: needs the handed ORDEAL; a quest waits for GRASP; HARDY has a level that
#: needs research; Kliff starts with FEINT though the game also sells it
FLARE, GLIDE, GRASP, HARDY, FEINT, BLAZE = 11, 12, 13, 14, 15, 24
FIRE, WIND, ORDEAL, RESEARCH = 111, 112, 113, 114
#: the step that waits for GRASP
STEP = 7001
#: the place that does the research, and the number of it
PLACE, STUDY = 71, 555


def wide_book() -> T.SkillBook:
    """:func:`book` with what the game teaches without Abyss Links."""
    b = book()

    def know(key, name, *levels, owner=0, default=False):
        b.knows[key] = T.Know(key, name, "", default, owner, levels)
    along = {"ways": (T.LINKED,), "comes_with": (FIRE,)}
    know(FLARE, "Flare", _level("Flare", None, **along))
    know(BLAZE, "Blaze", _level("Blaze", None, **along), owner=2)
    know(GLIDE, "Glide", _level("Glide", None, ways=(T.GIVEN,)),
         _level("Glide", 2, links=(WIND,)),
         _level("Glide", 3, needs=((ORDEAL, 1),)))
    know(GRASP, "Grasp", _level("Grasp", None, ways=(T.FOUND,)))
    know(HARDY, "Hardy", _level("Hardy"),
         _level("Hardy", 2, needs=((RESEARCH, 1),)), _level("Hardy", 3))
    know(FEINT, "Feint", _level("Feint"), _level("Feint", 2), default=True)
    know(FIRE, "Fire", _level("Fire", None, ways=(T.GIVEN,),
                              links=(FLARE, BLAZE)), owner=3)
    for key, name in ((WIND, "Wind"), (ORDEAL, "Ordeal"),
                      (RESEARCH, "Research")):
        know(key, name, _level(name, None), owner=3)
    kliff, damiane, oongka = b.trees
    return T.SkillBook((
        replace(kliff, nodes=(*kliff.nodes, *(
            T.Node(10 + i, k, 300 + 60 * i, 500, 0) for i, k in enumerate(
                (FLARE, GLIDE, GRASP, HARDY, FEINT))))),
        replace(damiane, nodes=(*damiane.nodes,
                                T.Node(3, BLAZE, 760, 390, 0))),
        oongka), b.knows, {GRASP: STEP}, {RESEARCH: (PLACE, STUDY)}, {ORDEAL})


#: knowledge -> (level, when)
KNOWN = {STORY: (1, 50), 9999: (3, 60), SLASH: (2, 100), KICK: (1, 200),
         SWEEP: (1, 200), ALONE: (1, 10)}
#: knowledge -> (Abyss Links, whose)
PAID = {SLASH: (1, 0), KICK: (1, 0)}
#: who -> (left, ever)
POINTS = {0: (3, 5), 1: (0, 0), 2: (1, 1)}


def knowledge(known=None, paid=None, points=None, follow=()) -> tuple:
    if not isinstance(follow, Mapping):
        follow = dict.fromkeys(follow, 25)
    known = KNOWN if known is None else known
    paid = PAID if paid is None else paid
    points = POINTS if points is None else points
    lists = {
        "_list": [("KnowledgeElementSaveData", {
            "_key": k, "_level": lv, "_learnedFieldTime": t})
            for k, (lv, t) in known.items()],
        "_skillLearnSaveDataList": [("SkillLearnElementSaveData", {
            "_knowledgeKey": k, "_usedArtifactCount": n,
            "_skillPointOwnerType": o}) for k, (n, o) in paid.items()],
        "_skillPointSaveDataList": [("SkillPointSaveData", {
            "_skillPointOwnerType": o, "_elapsedSkillPoint": ever,
            **({"_currentSkillPoint": left} if left else {})})
            for o, (left, ever) in points.items()],
        "_learnedFollowLearnKnowledge": [("FollowLearnElementSaveData", {
            "_knowledgeKey": k, "_learnFromTypeRaw": how})
            for k, how in follow.items()]}
    return "KnowledgeSaveData", {k: v for k, v in lists.items() if v}


def save_body(**lists) -> bytes:
    """The bag of the save editor's tests, and skills."""
    return Y.body([
        ("EquipmentSaveData", {}),
        ("InventorySaveData", {
            "_platformUniqueId": 1, "_inventorylist": [
                ("InventoryElementSaveData", {
                    "_inventoryKey": 2, "_itemList": Y.bag_items()})]}),
        knowledge(**lists)], TYPES)


class Catalog(Y.FakeCatalog):
    def __init__(self, more: bool = False):
        self._skill_book = wide_book() if more else book()
