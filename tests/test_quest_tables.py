"""The game's quests and the links between them: made-up tables, and the
game's own (skipped without ``CDUMM_GAME_DIR``)."""
from __future__ import annotations

import struct
from collections import Counter

import pytest

from cdumm.engine import quest_layout as L
from cdumm.engine import quest_tables as Q
from cdumm.engine.quest_tables import MUST, PLACE, STARTS, Link
from tests.test_journal_tables import (
    real,  # noqa: F401 - a fixture
    text,
)
from tests.test_map_tables import Rows, Table
from tests.test_save_editor_real import cat  # noqa: F401 - a fixture

pytestmark = pytest.mark.save_editor


class Loader:
    """What ``read_quests`` asks of the Journal's loader."""

    def __init__(self, tables: dict):
        self.tables = {s: t if isinstance(t, tuple) else (Table(t), None)
                       for s, t in tables.items()}
        self.names = {"Knowledge_Guild": "The Guild",
                      "Knowledge_Hernand_RegionName": "Hernand town"}
        self.key_of = {"knowledge_guild": 70}

    def go_on(self):
        pass

    def rows(self, stem):
        return Rows(self, stem)

    @staticmethod
    def read(table, _fields):
        return table.items()

    @staticmethod
    def string(n):
        return f"picture {n}" if n else ""

    @staticmethod
    def title(v):
        return v["index"] or ""

    text = title


def after(key: int, condition: int = 0, together: int = 0) -> bytes:
    return struct.pack("<2I10xB", key, condition, together)


def is_(kind: int, key: int, **more) -> dict:
    return {"tag": 3, "value": {"tag": kind, "value": {"m0": key, **more}}}


def no(test: dict) -> dict:
    return {"tag": 2, "value": test}


def quest(name: str, title: str, *steps: int, group: int = 0, starts=(),
          said_by=(), needs=(), first: int = 0, story: bool = False,
          again: int = 0, faction: int = 0, picture: int = 0) -> dict:
    return {
        "": name, "_name#2": text(title), "_desc": text(0),
        "_stageImagePath": picture, "_missionList": list(steps),
        "_questGroupInfo": group, "_questCategory": 13 if story else 0,
        "_isRepeatable": again, "_factionInfo": faction,
        "_startMission": first or (steps[0] if steps else 0),
        "_branchDataList": list(starts), "_executorQuestList": list(said_by),
        "_factionStateData": {"m1": list(needs)} if needs else None}


def mission(name: str, title: str, of: int, *lines: int, parent: int = 0,
            starts=(), optional: int = 0) -> dict:
    return {
        "": name, "_name#2": text(title), "_desc": text(f"About {title}"),
        "_uiDesc": {"m0": struct.pack("<2I16x", 0, 9)},
        "_optional": optional, "_parentMissionInfo": parent,
        "_parentQuest": of, "_subMissionList": list(lines),
        "_branchMissionList": list(starts)}


def said(what: str) -> dict:
    return {"": what, "_originalString": what.encode()}


def paper(*tests: dict) -> dict:
    return {"": "b", "_boardDataGroupList": [
        {"m0": {"m6": [{"m2": list(tests)}]}}]}


@pytest.fixture
def tables() -> dict:
    """Ambush starts Village and Camp; Camp also needs a step of Village.
    Favor, Mill and Farm are for the guild, which is at Hernand."""
    quests = {
        1: quest("Quest_Intro", "Ambush", 11, group=1000, story=True,
                 starts=(after(2), after(3, 50))),
        2: quest("Quest_Village", "Village", 21, 22, group=1001, story=True),
        3: quest("Quest_Camp", "Camp", 31, group=1001, story=True),
        4: quest("Quest_Node_Her_Mill", "Favor", 41, faction=80,
                 needs=(is_(70, 2), no(is_(70, 9)))),
        5: quest("Quest_Guild_Mill", "Favor", 51, faction=80,
                 needs=(is_(281, 1, m1=60, m2=2),)),
        6: quest("Quest_Guild_Farm", "Tales", 61, 62, faction=80,
                 needs=(is_(36, 7),), said_by=(3,)),
        7: quest("Challenge_Win", "Win", 71, group=6000),
        8: quest("Func_Check", "Check", 81),
        9: quest("Quest_Nameless", "Nameless", 91),
        10: quest("Quest_Node_Dem_Ruin", "Ruin", 101, needs=(
            is_(70, 7), is_(281, 1, m1=61, m2=2)))}
    missions = {
        11: mission("Fight", "Fight", 1, 12),
        12: mission("Fight_1", "Win the fight", 1, parent=11),
        21: mission("Walk", "Walk", 2, 23, starts=(after(22),)),
        22: mission("Talk", "Talk", 2, optional=1),
        23: mission("Walk_1", "", 2, parent=21, starts=(after(32),)),
        31: mission("Rest", "Rest", 3, 32),
        32: mission("Rest_1", "Lie down", 3, parent=31),
        41: mission("Grind", "Grind wheat", 4),
        51: mission("Sweep", "Sweep floors", 5),
        61: mission("Seed", "Seed", 6), 62: mission("Reap", "Reap", 6),
        71: mission("Won", "Won", 7), 81: mission("On", "On", 8),
        91: mission("Off", "", 9), 101: mission("Dig", "Dig", 10)}
    return {
        "questinfo": quests, "missioninfo": missions,
        "questgroupinfo": {
            1000: {"": "Prologue", "_name#2": text("Night"),
                   "_questList": [1]},
            1001: {"": "Chapter_1", "_name#2": text("Day"),
                   "_questList": [3, 2]}},
        "conditioninfo": {50: said(
            "CompleteMission(walk) && Quest_Village && !CompleteQuest("
            "Quest_Guild_Farm)")},
        "board": {1: paper(is_(74, 32), no(is_(72, 61))),
                  2: paper(is_(72, 41), no(is_(72, 62)))},
        "faction": {80: {"": "Faction_Guild", "_knowledgeInfo": 70}},
        "factionnode": {60: {"": "Node_Mill", "_factionBlockadingDataList": [
            {"m0": {"m0": [no(is_(72, 41))], "m9": 0}}]}}}


def pairs(book) -> dict[tuple[int, int], tuple]:
    return {(k.before, k.after): (k.how, k.part, k.whole)
            for k in book.links}


def test_the_quests(tables):
    b = Q.read_quests(Loader(tables), False)
    # the story first, in the game's order; no challenges or bookkeeping
    assert list(b.quests) == [1, 3, 2, 4, 5, 6, 10]
    q = b.quests[2]
    assert (q.title, q.story, q.chapter, q.chapter_title, q.region) == (
        "Village", True, "Chapter 1", "Day", "")
    # it has no text and no picture of its own; those of a step stay there
    assert (q.about, q.picture) == ("", "")
    assert [(s.about, s.picture) for s in q.steps] == [
        ("About Walk", "picture 9"), ("About Talk", "picture 9")]
    assert [(s.title, s.optional, [o.title for o in s.objectives])
            for s in q.steps] == [("Walk", False, []), ("Talk", True, [])]
    assert b.names[71] == "Won" and 91 not in b.names
    # two with one title are told apart by what is different
    assert [b.quests[k].title for k in (4, 5, 6)] == [
        "Favor (The Guild, Grind wheat)", "Favor (The Guild, Sweep floors)",
        "Tales"]
    assert [b.quests[k].region for k in (4, 5, 6, 10)] == [
        "Hernand town"] * 3 + ["Demeniss"]
    assert b.regions == ("Hernand town", "Demeniss")


def test_what_follows_what(tables):
    b = Q.read_quests(Loader(tables), False)
    assert pairs(b) == {
        (1, 2): (STARTS, False, True), (1, 3): (STARTS, False, True),
        # by a condition as a whole, and by a step
        (2, 3): (MUST, False, True),
        (2, 4): (MUST, False, True),
        # one of Farm's steps waits for each of these
        (3, 6): (STARTS, False, True), (4, 6): (MUST, True, False),
        # the mill is free once the wheat is ground
        (4, 5): (PLACE, True, True)}
    assert [k.after for k in b.after(1)] == [2, 3]
    assert [k.before for k in b.before(6)] == [3, 4]
    assert b.quests[6].untraced and not b.quests[5].untraced
    # nothing says what frees this place, and a challenge isn't in the tree
    assert b.quests[10].untraced
    assert b.quests[10].challenges == ("Win",)
    assert b.quests[6].bit_by_bit and not b.quests[4].bit_by_bit


def test_with_the_dlc(tables):
    base = dict(tables)
    base["questinfo"] = {**tables["questinfo"],
                         12: quest("Quest_Sea", "")}
    dlc = {"questinfo": {12: quest("Quest_Sea", "Sea", 121),
                         4: quest("Quest_Node_Her_Mill", "Old Favor", 41)},
           "missioninfo": {
               121: mission("Sail", "Sail", 12, 122),
               122: mission("Sail_1", "Set sail", 12, parent=121)}}
    load = Loader({s: (Table(t), Table(dlc[s]) if s in dlc else None)
                   for s, t in base.items()})
    b = Q.read_quests(load, False)
    assert 12 not in b.quests and "Favor" in b.quests[4].title
    b = Q.read_quests(load, True)
    assert b.quests[12].dlc and b.quests[12].steps[0].objectives[0].dlc
    assert not b.quests[4].dlc and b.quests[4].title == "Old Favor"


# ── places ─────────────────────────────────────────────────────────────


def links(*of) -> list[Link]:
    return [k if isinstance(k, Link) else Link(*k) for k in of]


def test_which_links_get_a_line():
    def ends(*of):
        return {(k.before, k.after) for k in L.drawn(links(*of))}
    # the longer way says as much
    assert ends((1, 2), (2, 3), (1, 3)) == {(1, 2), (2, 3)}
    # but not when it ends in some steps only, as 1000509 by way of 1000004
    # to 10011000
    some = Link(2, 3, whole=False)
    assert ends((1, 2), some, (1, 3)) == {(1, 2), (2, 3), (1, 3)}
    assert ends((1, 2), (2, 3), Link(1, 3, whole=False)) == {
        (1, 2), (2, 3)}
    # a place that a mere step frees is only told in words
    assert ends(Link(1, 2, PLACE), Link(1, 3, PLACE, True)) == {(1, 2)}


def test_places():
    keys = [1, 2, 3, 4, 5, 6, 7, 8]
    p = L.arrange(keys, links((1, 2), (1, 3), (2, 4), (3, 4), (4, 5), (1, 5),
                              (6, 7)), card=100, row=50, columns=3)
    assert p.at.keys() == set(keys)
    at = p.at
    assert at[1][1] < at[2][1] == at[3][1] < at[4][1] < at[5][1]
    # a diamond is even, and what only follows stands right below
    assert at[1][0] == at[4][0] == at[5][0] == (at[2][0] + at[3][0]) / 2
    assert at[6][0] == at[7][0]
    assert at[8][1] > p.loose >= max(at[5][1], at[7][1])
    spots = list(at.values())
    assert not any(abs(a[0] - b[0]) < 100 and abs(a[1] - b[1]) < 50
                   for i, a in enumerate(spots) for b in spots[:i])
    assert all(50 <= x <= p.width - 50 and 25 <= y <= p.height - 25
               for x, y in spots)
    for w in p.wires:
        assert w.points[0] == at[w.link.before]
        assert w.points[-1] == at[w.link.after]
        assert all(b[1] > a[1] for a, b in zip(w.points, w.points[1:]))


def test_nothing_to_place():
    p = L.arrange([], [], card=100, row=50)
    assert not p.at and not p.wires and p.height == 0 and p.loose is None
    p = L.arrange([5, 5], links((5, 6)), card=100, row=50)
    assert p.at == {5: (50, 25)} and p.loose == 0


# ── the game's own ─────────────────────────────────────────────────────


def test_the_games_quests(real):  # noqa: F811
    b = real.quests(False)
    story = [q for q in b.quests.values() if q.story]
    assert (len(story), len(b.quests)) == (40, 275)
    assert [q.title for q in story[:3]] == [
        "Ambush", "The Great Unknown", "Trials of Kindness"]
    assert [q.chapter for q in story[:3]] == [
        "Prologue", "Prologue", "Chapter 1"]
    assert not any(q.dlc for q in b.quests.values())
    assert max(Counter(q.title for q in b.quests.values()).values()) == 1
    assert all(q.title and q.steps and "{" not in q.title
               and (q.picture or any(s.picture for s in q.steps))
               for q in b.quests.values())
    assert set(b.regions) == {
        "Hernand", "Crimson Desert", "Pailune", "Demeniss", "Delesyia",
        "Neutral lands", "Calphade", Q.OTHER}


def test_the_games_links(real):  # noqa: F811
    b = real.quests(False)
    got = {(k.before, k.after) for k in b.links}
    assert {(10001, 1000123), (1000009, 1000180), (1000509, 10011000),
            (1000620, 1000686)} <= got
    assert sum(b.quests[k.before].story and b.quests[k.after].story
               for k in b.links) == 51
    assert len(b.links) == 329
    lines = {(k.before, k.after) for k in L.drawn(b.links)}
    assert (1000509, 10011000) in lines
    assert (1000597, 1000093) in got - lines
    assert {k for k, q in b.quests.items() if q.untraced} >= {
        1000335, 1000657, 1000021}
    assert [q.challenges for q in b.quests.values()
            if q.title == "???"] == [("The Abyss",)]


def test_the_games_quests_with_the_dlc(real):  # noqa: F811
    b = real.quests_dlc
    if b is None:
        pytest.skip("this game has no DLC")
    assert (sum(q.story for q in b.quests.values()), len(b.quests)) == (
        43, 298)
    assert sum(q.dlc for q in b.quests.values()) == 23
    assert len(b.links) == 351
    for story in (True, False):
        keys = [k for k, q in b.quests.items() if q.story is story]
        p = L.arrange(keys, b.links, card=264, row=150)
        spots = sorted(p.at.values())
        assert len(set(spots)) == len(keys)
        assert not any(abs(a[0] - c[0]) < 263 and a[1] == c[1]
                       for i, a in enumerate(spots) for c in spots[:i])
