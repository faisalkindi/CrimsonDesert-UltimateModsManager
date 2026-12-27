"""The Journal's tables: made-up ones, and the game's own (skipped without
``CDUMM_GAME_DIR``, a game 2.07.0x folder that is only read)."""
from __future__ import annotations

import struct
from collections import Counter
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm.engine import journal_tables as J
from cdumm.engine import save_items as I
from cdumm.engine.knowledge_rule import early
from cdumm.engine.mod_maker_data import ITEMS, LoadCancelled
from tests.save_editor_synthetic import _record
from tests.test_map_tables import Rows, Table
from tests.test_save_editor_real import cat  # noqa: F401 - a fixture

pytestmark = pytest.mark.save_editor


def test_what_isnt_there():
    assert J.load_journal(None) is None

    class Broken:
        game_dir = "nowhere"
    broken = Broken()
    assert J.load_journal(broken) is None and broken._journal_book is None


def test_the_loading_can_be_stopped(made_up):
    calls = []

    def stop() -> bool:
        calls.append(1)
        return len(calls) > 9
    with pytest.raises(LoadCancelled):
        J.load_journal(made_up, stop)
    assert J.load_journal(made_up) is not None


def test_what_a_test_asks_for():
    know = {"tag": 36, "value": {"m0": 5, "m1": 1, "m3": 0}}
    learned = {"tag": 288, "value": {"tag": 13, "value": b"\7\0\0\0"}}
    assert list(J._asks({"m0": [know, {"tag": 2, "value": learned}]})) == [
        (5, False), (7, True)]
    assert list(J._asks({"tag": 2, "value": {"tag": 2, "value": know}})) \
        == [(5, False)]
    assert not list(J._asks({"tag": 288, "value": {"tag": 9, "value": 7}}))
    assert list(J._asked([know, learned, {"tag": 2, "value": know}])) == [
        (5, J._HAS), (7, J._HEARS), (5, J._NOT)]
    # the shorter test, and something else with the same number
    assert list(J._asks({"tag": 0, "value": {"m0": near(5), "m1": {
        "tag": 2, "value": near(6)}}})) == [(5, False), (6, True)]
    assert not list(J._asks({"tag": 5, "value": {
        "m0": 5, "m1": 1, "m2": 0}}))


# ── made-up tables ─────────────────────────────────────────────────────


def text(i: int) -> dict:
    return {"index": i}


def event(kind: int, condition: int = 0, group: int = 0, one: int = 0
          ) -> dict:
    return {"m0": {"m0": struct.pack("<B8xI", kind, condition), "m4": one,
                   "m6": group}}


def follow(key: int, together: int = 0) -> bytes:
    return struct.pack("<I14xB", key, together)


def mission(name: str, title: int = 0, *, quest: int = 0, goal: int = 0,
            events=(), starts=(), steps=(), pays=(), have: int = 0) -> dict:
    return {
        "": name, "_name#2": text(title), "_desc": text(0),
        "_uiDesc": {"m0": struct.pack("<2I16x", 0, 70)},
        "_completeCount": goal, "_optional": 0, "_existHaveCount": have,
        "_preCheck": 0, "_branchMissionList": list(starts),
        "_challengeEventList": list(events), "_subMissionList": list(steps),
        "_resultDataList": [{"m0": {"m0": 0, "m2": d, "m1": [1]}}
                            for d in pays],
        "_executeStageList": [], "_missionFunctionList": [],
        "_parentQuest": quest}


def quest(name: str, title: int, *tiles: int) -> dict:
    return {"": name, "_name#2": text(title), "_desc": text(0),
            "_stageImagePath": 71, "_missionList": list(tiles),
            "_factionStateData": None}


def know(name: str, title: int = 0, *, default: int = 0, shown: int = 1,
         teaches=()) -> dict:
    return {"": name, "_isDefault": default, "_isShowUI": shown,
            "_uiTextureName": 72, "_knowledgeLevelDataList": [{
                "m8": list(teaches), "m9": [], "m10": text(title),
                "m11": text(0)}]}


def group(name: str, title: int, parent: int = 0, inside=(), groups=(),
          shown: int = 1) -> dict:
    return {"": name, "_isShowUI": shown, "_knowledgeGroupIconPath": 73,
            "_knowledgeGroupName": text(title),
            "_knowledgeGroupUnknownName": text(0),
            "_parentKnowledgeGroupInfo": parent,
            "_knowledgeInfoList": list(inside),
            "_childKnowledgeGroupInfoList": list(groups)}


def knows(key: int) -> dict:
    return {"tag": 36, "value": {"m0": key, "m1": 1, "m3": 0}}


def near(key: int) -> dict:
    """The test that is called just "Knowledge"."""
    return {"tag": 5, "value": {"m0": key, "m1": 1}}


def condition(said: str, *keys: int, no: bool = False) -> dict:
    of = [knows(k) for k in keys]
    return {"": said, "_originalString": said.encode(),
            "_gameCondition": {"tag": 2, "value": of} if no else of}


def learned(key: int) -> dict:
    return {"tag": 288, "value": {"tag": 13, "value": key}}


(CAT, DOG, OLD, SECRET, SKILL, GATE, TOWN, CLUE, HINT, TALE, WARE, HOUSE,
 MANUAL, DISH, COLOUR, SPARE, SEA) = range(1, 18)
SEAL = 303

KNOWLEDGE = {
    CAT: know("Knowledge_Cat", 1), DOG: know("Knowledge_Dog", 2),
    OLD: know("Knowledge_Old", default=1),
    SECRET: know("Knowledge_Secret", shown=0),
    SKILL: know("Knowledge_Skill"), GATE: know("Knowledge_Gate", 3),
    TOWN: know("Knowledge_Town"), CLUE: know("Knowledge_Clue"),
    HINT: know("Knowledge_Hint"), TALE: know("Knowledge_Tale"),
    WARE: know("Knowledge_Ware"), HOUSE: know("Knowledge_House"),
    MANUAL: know("Knowledge_Manual", teaches=(DISH | 1 << 32,)),
    DISH: know("Knowledge_Dish"), COLOUR: know("Knowledge_Colour"),
    SPARE: know("Knowledge_Spare", teaches=(WARE | 1 << 32,))}


@pytest.fixture
def made_up(monkeypatch):
    one = {"_questType": 3, "_stageImagePath": 74}
    base = {
        "questgroupinfo": Table({
            60: {"": "Challenge_Mastery", "_name#2": text(1),
                 "_questList": [100, 101, 999], **one},
            61: {"": "Main", "_name#2": text(2), "_questList": [102],
                 **one, "_questType": 1}}),
        "questinfo": Table({
            100: quest("Challenge_Sword", 3, 200, 201),
            101: quest(J.ABYSS, 4, 202),
            102: quest("Quest_Far", 5, 230)}),
        "missioninfo": Table({
            200: mission("Tile_Sealed", 6, quest=100, steps=(210, 211, 212),
                         pays=(400,)),
            210: mission("Get", 7, quest=100, events=(event(0, 500),),
                         starts=(follow(211, 1),)),
            211: mission("Feat", 8, quest=100, goal=5, have=1,
                         events=(event(122, 0, group=81),),
                         starts=(follow(212),)),
            212: mission("Use", 9, quest=100, events=(event(3, 500),)),
            201: mission("Tile_Open", quest=100, steps=(213,)),
            213: mission("Do", 9, quest=100, pays=(401,)),
            202: mission("Tile_Isle", 10, quest=101, steps=(214, 215)),
            214: mission("Learn", 9, quest=101, events=(event(50, 501),)),
            215: mission("Both", 9, quest=101, events=(
                event(50, 501), event(50, 502))),
            230: mission("Find", 9, quest=102, events=(event(0, 503),))}),
        "conditioninfo": Table({
            500: condition("ItemKey(Sealed_One), parserType:2"),
            501: condition("KnowledgeKey(knowledge_GATE)", GATE),
            502: condition("KnowledgeKey(Knowledge_Cat) && IsNight()", CAT),
            503: condition("CheckKnowledge(Knowledge_Clue)", CLUE),
            504: condition("!CheckKnowledge(Knowledge_Hint)", HINT,
                           no=True),
            505: condition("CheckKnowledge(Knowledge_Dog)", DOG)}),
        "dropsetinfo": Table({
            400: {"": "a", "_originalString":
                  b"Item(Coin, 3);Knowledge(Knowledge_Cat, 1)",
                  "_list": [{"tag": 2, "value": knows(MANUAL)}]},
            401: {"": "b", "_originalString": b"Item(Coin, 1)",
                  "_list": []}}),
        "knowledgeinfo": Table(KNOWLEDGE),
        "knowledgegroupinfo": Table({
            80: group("KnowledgeGroup_Animal", 11, inside=(
                OLD, SECRET, TOWN, CLUE, HINT, WARE, HOUSE, MANUAL, DISH,
                COLOUR, SPARE), groups=(81,)),
            81: group("KnowledgeGroup_Pet", 12, 80, inside=(CAT, DOG)),
            82: group("KnowledgeGroup_Quest", 13, inside=(TALE,)),
            83: group("KnowledgeGroup_Skill", 0, inside=(SKILL,), shown=0),
            84: group("KnowledgeGroup_Empty", 14)}),
        "gameeventhandler": Table({1: {"": "e", "_eventCondition": 505}}),
        "iteminfo": Table({1: {"": "i", "_inventoryChangeData": {
            "flag": 0}}}),
        "skill": Table({1: {"": "s", "_learnKnowledgeInfo": SKILL}}),
        "gimmickgroupinfo": Table({1: {"": "g", "_gimmickAliasDataList": [
            {"m0": struct.pack("<6I", 0, 0, GATE, 0, 0, 0)}]}}),
        "regioninfo": Table({1: {
            "": "r", "_knowledgeInfo": 0,
            "_regionEnterknowledgeInfoList": [TOWN | 2 << 32]}}),
        "storeinfo": Table({1: {"": "s", "_stockDataList": [
            knows(WARE), {"tag": 2, "value": knows(MANUAL)}]}}),
        "housingobjectinfo": Table({1: {
            "": "h", "_unlockKnowledgeInfo": HOUSE}}),
        "multichangeinfo": Table({1: {
            "": "m", "_needKnowledgeInfo": DISH}}),
        "dyecolorgroupinfo": Table({1: {
            "": "d", "_dyeColorDataList": [knows(COLOUR)]}}),
        "uimaptextureinfo": Table({1: {"": "u", "_knowledgeInfo": CAT}})}
    for stem, name in (*J._ASKING, ("statusinfo", "_activeKnowledgeInfo"),
                       ("bankinfo", "_bankLicenseKnowledgeInfo"),
                       ("factionnode", "_knowledgeInfo")):
        base.setdefault(stem, Table({1: {"": "x"}}))
        for r in base[stem].values():
            r.setdefault(name, None)
    records = {
        5: _record("Coin", "Coin", stack=100),
        SEAL: _record("Sealed Artifact", "Sealed_One", stack=1, bag=5,
                      kind=4)}
    records[SEAL][2]["_lookDetailMissionInfo"] = 200
    texts = {i: t for i, t in enumerate(
        ("", "Cat", "Dog", "Gate{x}", "The Abyss", "Far", "First Trial",
         "Obtain it", "Win", "Use it", (
             "Isle of {StaticInfo:Knowledge:Knowledge_Dog#Old Dogs}"),
         "Animals", "Pets", "Quests",
         "Nothing"))}
    monkeypatch.setattr(J, "_Rows", Rows)
    monkeypatch.setattr(J, "_names", lambda t: (
        (k, r[""]) for k, r in t.items()))
    monkeypatch.setattr(J, "_records", lambda t, _fields: t.items())
    monkeypatch.setattr(J, "_key_names", lambda _c: {})
    monkeypatch.setattr(J, "game_texts", lambda _c, *files: {
        f: texts for f in files})
    return SimpleNamespace(
        game_dir=Path("none"), tables={s: (t, None) for s, t in base.items()},
        _strings={70: "tile", 71: "card", 72: "know", 73: "icon",
                  74: "category"},
        entry=lambda _k, key: SimpleNamespace(dlc=False),
        entries=lambda _k: [SimpleNamespace(key=k, internal=r[1], kind=ITEMS)
                            for k, r in records.items()],
        item_title=lambda k: records[k][0],
        item_fields=lambda k, names, **_dlc: {
            n: records[k][2][n] for n in names})


def test_the_challenges(made_up):
    book = J.load_journal(made_up)
    assert J.load_journal(made_up) is book
    assert book.with_dlc is None and book.categories(True) is book.base
    (c,) = book.base
    assert (c.title, c.picture) == ("Cat", "category")
    sword, abyss = c.cards
    assert (sword.name, sword.picture, len(sword.tiles)) == (
        "Challenge_Sword", "card", 2)
    t, free = sword.tiles
    assert (t.title, t.picture, t.sealed, t.dlc) == (
        "First Trial", "tile", True, False)
    assert t.sealed_item.key == SEAL and t.sealed_item.stack == 1
    assert t.rewards == ("3 \u00d7 Coin", "Knowledge: Cat")
    a, b, z = t.steps
    assert a.starts == ((211, True),) and b.starts == ((212, False),)
    assert (a.goal, b.goal, b.kind, z.kind) == (1, 5, J.HAVE, J.PLAIN)
    assert (free.title, free.sealed, free.sealed_item, free.rewards) == (
        "Tile Open", False, None, ("Coin",))
    assert not free.steps[0].bare and a.bare
    (isle,) = abyss.tiles
    assert isle.title == "Isle of Dog"
    # only a step that waits for one thing and nothing else
    assert [s.learns for s in isle.steps] == [GATE, 0]


def test_what_each_piece_is_for(made_up):
    book = J.load_journal(made_up)
    assert book.sorted
    assert {k: e.kind for k, e in book.entries.items()} == {
        CAT: J.READ, DOG: J.READ, OLD: J.DEFAULT, SECRET: J.HIDDEN,
        SKILL: J.SKILL, GATE: J.NEXUS, TOWN: J.AREA, CLUE: J.QUEST,
        HINT: J.ASKED, TALE: J.STORY, WARE: J.SHOP, HOUSE: J.HOUSE,
        MANUAL: J.PARTNER, DISH: J.RECIPE, COLOUR: J.DYE,
        SPARE: J.PARTNER}
    e = book.entries
    assert e[MANUAL].partners == (DISH,)
    assert [k for k in e if e[k].counted] == [CAT, DOG]
    assert book.counts.keys() == {CAT, DOG}
    assert [k for k in e if e[k].on_map] == [CAT]
    assert [k for k in e if e[k].stops] == [MANUAL]
    assert book.wanted == {GATE: (214, 215), CAT: (215,), CLUE: (230,)}
    assert (e[TOWN].level, e[CAT].level) == (1, 1)
    assert e[GATE].name == "Gatex" and e[OLD].name == "Old"


def changed(made_up, stem: str, field: str, value) -> dict[int, str]:
    """The kinds once one record says something else."""
    for r in made_up.tables[stem][0].values():
        r[field] = value
    return {k: e.kind for k, e in J.load_journal(made_up).entries.items()}


def test_an_area_is_known_as_well_as_from_walking_in(made_up):
    KNOW = made_up.tables["knowledgeinfo"][0]
    KNOW[TOWN] = {**KNOW[TOWN], "_knowledgeLevelDataList":
                  KNOW[TOWN]["_knowledgeLevelDataList"] * 3}
    e = J.load_journal(made_up).entries[TOWN]
    assert (e.kind, e.level) == (J.AREA, 2)


def test_an_area_that_teaches_more(made_up):
    made_up.tables["regioninfo"][0][1].update(
        _knowledgeInfo=TOWN, _regionEnterknowledgeInfoList=[
            TOWN | 2 << 32, CAT | 1 << 32])
    kinds = {k: e.kind for k, e in J.load_journal(made_up).entries.items()}
    assert kinds[TOWN] == J.ASKED and kinds[CAT] == J.AREA


@pytest.mark.parametrize("before, kind", [(0, J.PAPER), (505, J.READ)])
def test_a_paper_that_moves_when_its_read(made_up, before, kind):
    """Unless the game looks whether it is known already."""
    conditions = made_up.tables["conditioninfo"][0]
    conditions[506] = {**condition("KnowledgeKey(Knowledge_Dog)"),
                       "_gameCondition": learned(DOG)}
    kinds = changed(made_up, "iteminfo", "_inventoryChangeData", {
        "flag": 1, "value": {"m0": 50, "m1": before, "m2": 0, "m3": 506,
                             "m4": 2}})
    assert kinds[DOG] == kind


def test_a_paper_that_moves_for_another_reason(made_up):
    kinds = changed(made_up, "iteminfo", "_inventoryChangeData", {
        "flag": 1, "value": {"m0": 12, "m1": 0, "m2": 0, "m3": 505,
                             "m4": 2}})
    assert kinds[DOG] == J.READ


@pytest.mark.parametrize("asks, kind", [
    (condition("CheckKnowledge(Knowledge_House)", HOUSE), J.HOUSE),
    (condition("!CheckKnowledge(Knowledge_House)", HOUSE, no=True), J.ASKED),
    ({**condition("KnowledgeKey(Knowledge_House)"),
      "_gameCondition": learned(HOUSE)}, J.ASKED),
    # the shop that sells what teaches it asks the same
    (condition("!CheckKnowledge(Knowledge_Manual)", MANUAL, no=True),
     J.HOUSE)])
def test_a_condition_that_nobody_says_what_it_is_for(made_up, asks, kind):
    made_up.tables["conditioninfo"][0][507] = asks
    e = J.load_journal(made_up).entries
    assert e[HOUSE].kind == kind and e[MANUAL].kind == J.PARTNER


@pytest.mark.parametrize("stem, field", J._ASKING)
def test_what_can_only_happen_once(made_up, stem, field):
    kinds = changed(made_up, stem, field, [
        knows(CAT), {"tag": 2, "value": knows(COLOUR)}])
    # an event that comes once something is known is never missed
    assert kinds[CAT] == (
        J.READ if stem == "globalgameevent" else J.ASKED)
    assert kinds[COLOUR] == J.ASKED
    assert kinds[DOG] == J.READ


def test_a_rematch_isnt_a_nexus(made_up):
    """It is opened the same way, but it isn't on the map."""
    made_up.tables["gimmickgroupinfo"][0][1]["_gimmickAliasDataList"].append(
        {"m0": struct.pack("<6I", 0, 0, TALE, 0, 0, 0)})
    e = J.load_journal(made_up).entries
    assert (e[GATE].kind, e[TALE].kind) == (J.NEXUS, J.REMATCH)


def test_a_teacher_of_what_isnt_added(made_up):
    KNOW = made_up.tables["knowledgeinfo"][0]
    KNOW[CAT] = know("Knowledge_Cat", 1, teaches=(HINT | 1 << 32,))
    assert J.load_journal(made_up).entries[CAT].kind == J.ASKED


def test_what_a_challenge_counts_one_by_one(made_up):
    """Three of the game's challenges name each thing they count, not the
    group it is in."""
    steps = made_up.tables["missioninfo"][0]
    assert not J.load_journal(made_up).entries[DISH].counted
    del made_up._journal_book, made_up._shared_reads
    steps[211]["_challengeEventList"] += [
        event(122), event(122, one=DISH), event(122, one=9999)]
    steps[214]["_challengeEventList"].append(event(50, one=COLOUR))
    book = J.load_journal(made_up)
    assert book.counts == {CAT: (211,), DOG: (211,), DISH: (211,)}
    assert book.entries[DISH].counted
    # one that is only waited for isn't counted
    assert book.wanted[COLOUR] == (214,) and not book.entries[COLOUR].counted


def test_when_a_mission_shows_its_goal(made_up):
    """The condition for what a mission shows asks for knowledge too, also
    when a step elsewhere waits for the same."""
    kinds = {k: e.kind for k, e in J.load_journal(made_up).entries.items()}
    assert not {kinds[k] for k in (CAT, DOG, COLOUR)} & {J.ASKED}
    del made_up._journal_book, made_up._shared_reads
    tables = {s: t for s, (t, _dlc) in made_up.tables.items()}
    tables["conditioninfo"][506] = condition("Near || Knowledge(X)") | {
        "_gameCondition": {"tag": 0, "value": {"m0": 1, "m1": near(COLOUR)}}}
    for step, shown in ((230, 506), (213, 502)):
        tables["missioninfo"][step]["_uiDesc"] = {
            "m0": struct.pack("<2I8x2I", 0, 70, shown, 0)}
    e = J.load_journal(made_up).entries
    assert e[COLOUR].kind == e[CAT].kind == J.ASKED and e[DOG].kind == J.READ


@pytest.mark.parametrize("people_first", [True, False])
def test_the_people_go_by_the_same_knowledge(made_up, people_first):
    """It is read once, whoever comes first."""
    made_up.reads = 0
    real = J._Knowledge.read

    def read(self, book):
        made_up.reads += 1
        real(self, book)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(J._Knowledge, "read", read)
        first = J.load_knowledge(made_up) if people_first else None
        book = J.load_journal(made_up)
        got = J.load_knowledge(made_up)
    assert made_up.reads == 1 and first in (None, got)
    assert got.sorted and got.base is None and book.base
    assert got.entries is book.entries and got.wanted is book.wanted
    # the names are there for the challenges' texts
    assert book.base[0].cards[1].tiles[0].title == "Isle of Dog"


def test_the_groups(made_up):
    book = J.load_journal(made_up)
    assert book.tops == (80, 82)                    # one has nothing in it
    assert book.groups[80].groups == (81,)
    assert SECRET not in book.groups[80].entries
    assert book.groups[82].story and not book.groups[81].story
    assert 83 not in book.groups


@pytest.mark.parametrize("stem", ["storeinfo", "itemuseinfo", "bankinfo"])
def test_no_knowledge_is_offered_without_every_table(made_up, stem):
    made_up.tables[stem] = (Table({1: {"": "x"}}), None)    # no such field
    book = J.load_journal(made_up)
    assert not book.sorted and book.entries and book.base
    assert {e.kind for e in book.entries.values()} == {J.ASKED}
    assert all(early(book, k, lambda _s: None).why for k in book.entries)


def test_each_half_does_without_the_other(made_up):
    kept = made_up.tables["questgroupinfo"]
    made_up.tables["questgroupinfo"] = (Table({1: {"": "x"}}), None)
    book = J.load_journal(made_up)
    assert book.base is None and book.entries and book.sorted
    del made_up._journal_book, made_up._shared_reads
    made_up.tables["questgroupinfo"] = kept
    made_up.tables["knowledgegroupinfo"] = (Table({1: {"": "x"}}), None)
    book = J.load_journal(made_up)
    assert book.entries is None and len(book.base) == 1


def test_the_dlcs_record_wins(made_up):
    base = {k: v[0] for k, v in made_up.tables.items()}
    more = {s: Table() for s in base}
    more["questgroupinfo"] = Table({
        60: base["questgroupinfo"][60],
        62: {**base["questgroupinfo"][60], "_questList": [103]}})
    more["questinfo"] = Table({
        101: quest(J.ABYSS, 4, 202, 220), 103: quest("Challenge_Sea", 1)})
    more["missioninfo"] = Table({
        220: {**base["missioninfo"][200], "": "Sea"}})
    more["knowledgeinfo"] = Table({
        SEA: know("Knowledge_Sea"), CAT: know("Knowledge_Cat", 2)})
    more["knowledgegroupinfo"] = Table({
        81: group("KnowledgeGroup_Pet", 12, 80, inside=(CAT, SEA))})
    made_up.tables = {s: (t, more[s]) for s, t in base.items()}
    book = J.load_journal(made_up)
    assert [len(c.cards) for c in book.base] == [2]
    assert [len(c.cards) for c in book.with_dlc] == [2, 1]
    assert [len(c.tiles) for c in book.with_dlc[0].cards] == [2, 2]
    sea = book.with_dlc[0].cards[1].tiles[1]
    # its artifact is the other tile's, so it is only shown
    assert sea.dlc and sea.sealed and sea.sealed_item is None
    assert book.with_dlc[0].cards[0].tiles[0].sealed_item
    assert book.with_dlc[1].cards[0].dlc
    assert book.entries[SEA].dlc and book.entries[SEA].kind == J.READ
    assert not book.entries[CAT].dlc and book.entries[CAT].name == "Cat"
    assert book.groups[81].entries == (CAT, DOG, SEA)


@pytest.mark.parametrize("said, kind, got", [
    (b"Item(Coin, 3)", 0, [(5, 3)]), (b"Item(COIN);Item(Coin,2)", 0,
                                      [(5, 1), (5, 2)]),
    (b"Item(Coin, 3)", 1, None), (b"Item(Coin, 3);Coin(2)", 0, None),
    (b"Item(Other, 3)", 0, None), (b"Item(Coin, x)", 0, None),
    (b"", 0, None)])
def test_what_a_sealed_challenge_pays(made_up, said, kind, got):
    """Only things for the bag, all of them known, or it can't be said."""
    made_up.tables["dropsetinfo"][0][400]["_originalString"] = said
    made_up.tables["missioninfo"][0][200]["_resultDataList"][0]["m0"][
        "m0"] = kind
    one, other = J.load_journal(made_up).base[0].cards[0].tiles
    assert (one.gifts and [(x.key, n) for x, n in one.gifts]) == got
    assert other.gifts is None              # it isn't sealed


@pytest.mark.parametrize("change", [
    {"_itemType": 5}, {"_itemChargeType": 0}, {"_maxStackCount": 2},
    {"_itemPushInventoryContentsType": struct.pack("<12H", 2, *[8] * 11)},
    {"_isPreorderItem": 1}, {"_maxEndurance": 9},
    {"_lookDetailMissionInfo": 201},
    {"_dropDefaultData": {"flag": 1, "value": {
        "m0": 0, "m1": [], "m3": {"tag": 18}, "m4": 1, "m5": 0}}}])
def test_an_artifact_that_isnt_like_the_games_own(made_up, change):
    fields = made_up.item_fields
    made_up.item_fields = lambda k, names, **_dlc: {
        **fields(k, names), **{n: v for n, v in change.items()
                               if k == SEAL and n in names}}
    t = J.load_journal(made_up).base[0].cards[0].tiles[0]
    assert t.sealed and t.sealed_item is None


def _tile(book: J.JournalBook) -> J.Tile:
    return book.base[0].cards[0].tiles[1]


_KNOWS, _COIN = b"Knowledge(Knowledge_Cat, 1)", b"Item(Coin, 2)"


@pytest.mark.parametrize("waits, pays, own, more, play", [
    ([22, 22, 122], b"", None, {}, ""),         # it just counts
    ([0, 11, 122], b"", None, {}, ""),
    ([29], _KNOWS, None, {}, ""),               # and teaches something
    ([99], _COIN, None, {}, ""),                # or pays for the bag
    ([], b"", None, {}, J.UNSURE),
    ([200], b"", None, {}, J.UNSURE),           # who knows what that is
    ([22], b"Buff(Cat, 1)", None, {}, J.UNSURE),
    ([22], b"Item(Other, 1)", None, {}, J.UNSURE),
    ([22], b"", 0, {}, J.OWN),
    ([29], b"", 3, {}, J.UNSURE), ([50], b"", 3, {}, J.PLACE),
    ([29], b"", 4, {}, J.PLACE), ([24], b"", None, {}, J.PLACE),
    ([17], b"", None, {}, J.PLACE),
    ([0], _KNOWS, None, {}, J.ANIMAL), ([45], b"", None, {}, J.ANIMAL),
    ([22], b"", None, {"_executeStageList": [b""]}, J.ANIMAL),
    ([22], b"", None, {"_missionFunctionList": [1]}, J.UNSURE)])
def test_what_can_be_done_without_an_artifact(
        made_up, waits, pays, own, more, play):
    rows = made_up.tables["missioninfo"][0]
    rows[213] |= {"_challengeEventList": [event(k) for k in waits], **more,
                  "_resultDataList": rows[213]["_resultDataList"]
                  if pays else []}
    made_up.tables["dropsetinfo"][0][401]["_originalString"] = pays
    if own is not None:
        rows[201]["_resultDataList"] = [{"m0": {"m0": own, "m2": 401,
                                                "m1": [1]}}]
    t = _tile(J.load_journal(made_up))
    assert (t.play, t.plain, t.sealed) == (play, not play, False)
    if play:
        assert t.gifts is None
    else:
        assert [(x.key, n) for x, n in t.gifts] == (
            [(5, 2)] if pays == _COIN else [])


def _result(does: int, *marks: int) -> dict:
    return {"m0": {"m0": does, "m2": 401, "m1": list(marks)}}


def _stage(when: int) -> bytes:
    return bytes(23) + bytes([when])


_FOUND, _PAY = _result(3, J.START), _result(0)
_SOLVED = {"_challengeEventList": [event(29)]}


@pytest.mark.parametrize("step, tile, pays, play", [
    ({}, {}, b"Item(Coin, 2)", ""),
    ({"_resultDataList": [_FOUND, _result(4), _result(0, 9)]}, {}, _COIN, ""),
    ({"_executeStageList": [_stage(1)]}, {}, _COIN, ""),
    # it goes with the quest items, and CDUMM can't make it
    ({}, {}, b"Item(Memory, 1)", ""),
    ({}, {}, b"Buff(Cat, 1)", J.UNSURE), ({}, {}, _KNOWS, J.UNSURE),
    # the game has noted that mark when the step began
    ({"_resultDataList": [_result(3, J.START, 9), _result(0, 9)]}, {}, _COIN,
     J.UNSURE),
    ({"_resultDataList": [_result(3, J.START, 9), _result(0, 9, 8)]}, {},
     _COIN, ""),
    ({"_resultDataList": [_FOUND, _PAY, _result(1)]}, {}, _COIN, J.UNSURE),
    ({"_challengeEventList": [event(29), event(22)]}, {}, _COIN, J.UNSURE),
    ({"_executeStageList": [_stage(0)]}, {}, _COIN, J.UNSURE),
    ({"_missionFunctionList": [1]}, {}, _COIN, J.UNSURE),
    ({}, {"_missionFunctionList": [1]}, _COIN, J.UNSURE),
    ({}, {"_resultDataList": [_result(4)]}, _COIN, J.UNSURE),
    ({}, {"_resultDataList": [_PAY]}, _COIN, J.OWN)])
def test_a_cressets_challenge(made_up, step, tile, pays, play):
    """It can be completed when the game does and pays all of it later."""
    rows = made_up.tables["missioninfo"][0]
    rows[213] |= {**_SOLVED, "_resultDataList": [_FOUND, _PAY], **step}
    rows[201] |= tile
    made_up.tables["dropsetinfo"][0][401]["_originalString"] = pays
    memory = _record("Memory", "Memory", stack=1, bag=I.QUEST_BAG)
    entries, fields, title = (made_up.entries, made_up.item_fields,
                              made_up.item_title)
    made_up.entries = lambda k: [*entries(k), SimpleNamespace(
        key=6, internal="Memory", kind=ITEMS)]
    made_up.item_title = lambda k: "Memory" if k == 6 else title(k)
    made_up.item_fields = lambda k, names, **dlc: {
        n: memory[2][n] for n in names} if k == 6 else fields(k, names, **dlc)
    t = _tile(J.load_journal(made_up))
    assert (t.play, t.plain, t.cresset, t.sealed) == (
        play, not play, True, False)
    want = None if play else [(6, 1)] if b"Memory" in pays else [(5, 2)]
    assert (t.gifts and [(x.key, n) for x, n in t.gifts][:1]) == want


def test_a_later_step_of_a_cresset_starts_no_scene(made_up):
    rows = made_up.tables["missioninfo"][0]
    rows[201]["_subMissionList"] = [213, 210]
    rows[213] |= {**_SOLVED, "_resultDataList": [_FOUND, _PAY]}
    rows[210] |= {**_SOLVED, "_executeStageList": [_stage(1)]}
    made_up.tables["dropsetinfo"][0][401]["_originalString"] = _COIN
    assert _tile(J.load_journal(made_up)).play == J.UNSURE


# ── the game's own ─────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def real(cat):  # noqa: F811
    book = J.load_journal(cat)
    assert book is not None and J.load_journal(cat) is book
    return book


def test_the_games_challenges(real):
    assert [len(c.cards) for c in real.base] == [9, 10, 3, 5, 5, 3]
    base = [t for c in real.base for q in c.cards for t in q.tiles]
    assert len(base) == 377 and not any(t.dlc for t in base)
    assert all(t.title and t.steps and t.picture for t in base)
    if real.with_dlc is None:
        pytest.skip("this game has no DLC")
    tiles = [t for c in real.with_dlc for q in c.cards for t in q.tiles]
    assert len(tiles) == 444 and sum(t.dlc for t in tiles) == 67
    assert sum(t.sealed for t in tiles) == 159
    sealed = [t for t in tiles if t.sealed_item]
    assert len(sealed) == 159 and sum(t.dlc for t in sealed) == 18
    assert all(t.sealed_item.dlc == t.dlc for t in sealed)
    # what they pay is things for the bag and nothing else
    assert all(t.gifts and all(x.bag == I.BAG for x, _n in t.gifts)
               and len(t.rewards) <= len(t.gifts) for t in sealed)
    # the others that can be completed, and why the rest can't
    assert not any(t.play for t in sealed)
    free = [t for t in tiles if not t.sealed]
    assert Counter(t.play for t in free if not t.dlc) == {
        "": 136, J.PLACE: 63, J.ANIMAL: 27, J.OWN: 10}
    assert Counter(t.play for t in free if t.dlc) == {
        "": 35, J.ANIMAL: 4, J.UNSURE: 10}
    assert [bool(t.gifts) for t in free if t.plain and not t.cresset] \
        == [False] * 35 + [True] * 6
    assert all(t.gifts is None for t in free if t.play)
    # each has an item of its own, and no step of one pays or plays
    assert len({t.sealed_item.key for t in sealed}) == 159
    assert all(s.bare for t in sealed for s in t.steps)
    assert not any("{" in t.title or "<" in t.title for t in tiles)
    first = Counter(tuple(sorted({s.kind for s in t.steps if s.key in dict(
        t.steps[0].starts)})) for t in sealed if not t.dlc)
    assert first == {(J.PLAIN,): 121, (J.HAVE,): 14, (J.PRE,): 6}
    (abyss,) = [q for c in real.base for q in c.cards if q.name == J.ABYSS]
    assert sum(1 for t in abyss.tiles for s in t.steps
               if s.learns and s.bare) == 39


def test_the_games_cressets_pay_everything(real):
    """Each pays an artifact, and what else it says is for the bag, but for
    some memories, which are quest items."""
    tiles = [t for c in (real.with_dlc or real.base) for q in c.cards
             for t in q.tiles if t.cresset]
    assert Counter(t.dlc for t in tiles) == (
        {False: 101, True: 29} if real.with_dlc else {False: 101})
    assert not any(t.play or t.sealed for t in tiles)
    assert all(len(t.gifts) == len(t.rewards) for t in tiles)
    (artifact, _n), = Counter(t.gifts[0][0].key for t in tiles).items()
    assert all(sum(n for x, n in t.gifts if x.key == artifact) == 1
               for t in tiles)
    base = [t for t in tiles if not t.dlc]
    assert Counter(x.bag for t in base for x, _n in t.gifts) == {
        I.BAG: 101 + 4, I.QUEST_BAG: 6}
    assert all(x.bag == I.BAG for t in tiles if t.dlc for x, _n in t.gifts)
    # and they are alone on their cards
    for card in (q for c in (real.with_dlc or real.base) for q in c.cards):
        assert len({t.cresset for t in card.tiles}) == 1


def test_the_games_knowledge(real):
    assert real.sorted
    kinds = Counter(e.kind for e in real.entries.values())
    assert kinds == {
        J.SKILL: 681, J.NEXUS: 735, J.AREA: 968, J.DEFAULT: 334,
        J.HIDDEN: 1317, J.QUEST: 195, J.ASKED: 247, J.STORY: 507,
        J.PAPER: 236, J.REMATCH: 80, J.SHOP: 112, J.HOUSE: 112,
        J.PARTNER: 100, J.RECIPE: 442, J.DYE: 59, J.READ: 1514}
    # in a new game, where no step has started
    rule = {k: early(real, k, lambda _s: None) for k in real.entries}
    offered = [e for k, e in real.entries.items() if not rule[k].why]
    assert len(offered) == 4112
    # the islands that a challenge waits to see found, ten of them, and
    # counts from before it can be started
    islands = [k for k, of in real.wanted.items() if 1005024 in of]
    assert len(islands) == 18
    assert all("later challenge" in rule[k].many for k in islands)
    assert not any(early(real, k, {1005024: 5}.get).why for k in islands)
    # none of them is something a step of a quest or challenge waits for
    assert not [e.key for e in offered if real.wanted.get(e.key)]
    assert all(e.name and "{" not in e.name for e in offered)
    assert not any(rule[p].why for e in offered for p in e.partners)
    # everything outside the Map's and the Skills' part has a card
    assert all(e.group in real.groups for e in offered)
    assert len(real.tops) == 13
    # those that name each thing: witches, tavern owners, rare things
    for one, step in ((1000779, 4294966628), (2147483519, 4294966638),
                      (1001346, 4294966642)):
        assert step in real.counts[one] and real.entries[one].counted
        assert not rule[one].why
    assert len([k for k, of in real.counts.items() if {
        4294966628, 4294966638, 4294966642} & set(of)]) == 20
    # every step that counts a group also looks at what is known when it
    # starts, so only one that runs can be left without enough to learn
    counting = {s for of in real.counts.values() for s in of}
    steps = [s for c in real.with_dlc or real.base for q in c.cards
             for t in q.tiles for s in t.steps if s.key in counting]
    assert steps and all(s.kind == J.HAVE for s in steps)
