"""What the game's own files say about the Journal: the challenges with
their steps and rewards, every piece of knowledge, and which of that may be
added to a save. The other quests are in ``quest_tables``.

Qt-free. :func:`load_journal` reads it all (some seconds: call it from a
worker); ``save_journal`` is a save's side of it. The challenges, the
knowledge and the quests are read apart, so one is there when another can't
be.

MEASURED ON GAME 2.07.03
------------------------
* A challenge is an ordinary quest: a category is a ``questgroupinfo``
  record of type 3, a card in it a ``questinfo`` record, a tile on the card
  a ``missioninfo`` record, and its steps are that one's
  ``_subMissionList``. The DLC has its own copy of all of them, with more
  tiles on cards the base game has too, so there are two lists: the base
  game's (377 tiles) and that with the DLC (444), where its copy wins.
* 159 of the tiles are sealed: the first step is to find an item, a sealed
  artifact, and the last to use it. Each names its own item, and that
  item's record names the tile.
* A step has a list of what it starts, 19 bytes each: the step, a
  condition, and whether it starts together with this one or after it.
* 130 tiles are about an Abyss Cresset, 29 of them the DLC's. All of them
  wait for the same event, a puzzle that is solved. Their steps put a point on
  the map, keep the place as it is, and pay an Abyss Artifact each, and some
  a Memory, an armor or relics too. Nothing belongs to the tile itself, so the
  game does and pays all of it when it finishes the steps. Most of it has no
  mark, and the DLC's has that of an update. In a save the game wrote after
  it had finished quests for the player, nearly 1,000 rewards of goals
  without a mark and all of the others were dealt with in the same way.
* A piece of knowledge is in exactly one group, and the groups are a tree.

WHAT KNOWLEDGE MAY BE ADDED
---------------------------
``_Knowledge._sort`` decides it from what the tables use an entry for, the
first rule that fits, so nothing here is a list of keys. ``knowledge_rule``
says what each kind means for a save, and why. When a table that says so
can't be read, nothing may be added.
"""
from __future__ import annotations

import logging
import re
import struct
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from cdumm.engine import save_items as I
from cdumm.engine import table_codec_206 as C
from cdumm.engine.map_tables import _names, _records
from cdumm.engine.mod_maker_data import (
    ITEMS,
    Catalog,
    LoadCancelled,
    MakerError,
    stoppable,
    tidy,
)
from cdumm.engine.quest_tables import QuestBook, read_quests
from cdumm.engine.quest_work import _CALL, GIVES, Thing
from cdumm.engine.skill_tree import (
    _key_names,
    _Rows,
    _shared,
    all_read,
    game_texts,
    readable,
)
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

__all__ = ["ABYSS", "ANIMAL", "DLC_TABLES", "OWN", "PLACE",
           "START", "UNSURE", "Card", "Category", "Entry", "Group",
           "JournalBook", "Step", "Tile", "load_journal",
           "load_knowledge"]

#: the tables of the DLC that are needed besides ``dlc_gate.TABLES``
DLC_TABLES = ("questgroupinfo", "knowledgegroupinfo", "conditioninfo")

# ── the challenges ─────────────────────────────────────────────────────

#: ``_questType`` of the categories
_CHALLENGES = 3
#: what a step waits for (the first byte of an event of its list): to get an
#: item, to use one, and to learn something
_GET, _USE, _LEARN = 0, 3, 50
#: a puzzle that is solved
_SOLVE = 29
#: The other events a step may wait for when CDUMM can have its challenge
#: completed: a scene or a fight that ended, a minigame, a puzzle that was
#: solved, and what the management of the DLC counts. 122 is only its start.
#: To get something is one too, when nothing is paid for it.
_DONE_ELSEWHERE = {11, 22, _SOLVE, 99, 101, 104, 122}
#: to meet an animal: to ride it, to earn its trust, or to have it as a pet
_MEETS = {45, 46, 63}
#: other events that say that something in the world has changed
_PLACES = {_LEARN, 17, 24}
#: What a result does (the first number of it) besides giving something: it
#: puts a point on the map, and it keeps a place as it is now.
_FINDS, _KEEPS = 3, 4
#: the mark of what happens when a step starts, a number of the game's strings
START = 2267378118
#: Why a challenge without a sealed artifact has to be played: it changes a
#: place, it is about an animal that is met only there, it has a reward of
#: its own that the game doesn't give for it later, and CDUMM can't tell what
#: else it does.
PLACE, ANIMAL, OWN, UNSURE = "place", "animal", "own", "unsure"
#: a step that counts what the player has, one that the game checks when it
#: starts, and one that only counts from its start on
HAVE, PRE, PLAIN = "have", "pre", "plain"


@dataclass(frozen=True, slots=True)
class Step:
    """A step of a tile."""

    key: int
    title: str
    #: how many times, at least 1
    goal: int = 1
    optional: bool = False
    kind: str = PLAIN
    #: (step, whether it starts together with this one)
    starts: tuple[tuple[int, bool], ...] = ()
    #: the only thing it waits for is this knowledge, else 0
    learns: int = 0
    #: it pays, plays or does nothing of its own when it is finished
    bare: bool = True


@dataclass(frozen=True, slots=True)
class Tile:
    """A challenge on a card."""

    key: int
    title: str
    about: str = ""
    picture: str = ""
    steps: tuple[Step, ...] = ()
    #: what it and its steps pay, for the user
    rewards: tuple[str, ...] = ()
    #: only the DLC has it
    dlc: bool = False
    #: it begins with finding a sealed artifact and ends with using it
    sealed: bool = False
    #: how that item is added, None when CDUMM can't tell which it is
    sealed_item: I.Offer | None = None
    #: the things it pays and how many of each, for the bag or, for a Cresset,
    #: for the quest items too; None when CDUMM can't tell or it has to be
    #: played
    gifts: tuple[tuple[Thing, int], ...] | None = None
    #: why it has to be played, one of the kinds above, or "" when the game
    #: can be left to finish it. For one that isn't sealed.
    play: str = UNSURE
    #: it is about an Abyss Cresset, whose puzzle stays as it is in the world
    cresset: bool = False

    @property
    def plain(self) -> bool:
        """Whether it isn't sealed and the game can be left to finish it."""
        return not self.sealed and not self.play


@dataclass(frozen=True, slots=True)
class Card:
    """A card of a category."""

    key: int
    #: the game's internal name
    name: str
    #: the small line above the title
    line: str
    title: str
    picture: str = ""
    tiles: tuple[Tile, ...] = ()
    dlc: bool = False


#: the card The Abyss, whose steps are to learn a nexus
ABYSS = "Challenge_Abyss"


@dataclass(frozen=True, slots=True)
class Category:
    key: int
    title: str
    picture: str = ""
    cards: tuple[Card, ...] = ()


# ── the knowledge ──────────────────────────────────────────────────────

#: What belongs to another part of the save editor, ...
SKILL, NEXUS = "skill", "nexus"
#: ... what is held back, ...
DEFAULT, HIDDEN, QUEST, ASKED = "default", "hidden", "quest", "asked"
#: ... what reading its paper does more for than teaching it, ...
PAPER = "paper"
#: ... what opens a rematch with a boss, ...
REMATCH = "rematch"
#: ... and what the others are. PARTNER teaches other knowledge.
#: ``knowledge_rule`` has the reasons.
AREA, STORY, SHOP, HOUSE, PARTNER, RECIPE, DYE, READ = (
    "area", "story", "shop", "house", "partner", "recipe", "dye", "read")


@dataclass(frozen=True, slots=True)
class Entry:
    """A piece of knowledge."""

    key: int
    name: str
    picture: str = ""
    #: the text of each level
    levels: tuple[str, ...] = ()
    group: int = 0
    dlc: bool = False
    #: one of the kinds above
    kind: str = HIDDEN
    #: every game starts with it
    default: bool = False
    #: other knowledge that this one teaches
    partners: tuple[int, ...] = ()
    #: a challenge counts how many of these are known
    counted: bool = False
    #: an icon of the map or a place asks if it is known
    on_map: bool = False
    #: something doesn't drop or isn't sold any more once it is known
    stops: bool = False
    #: the level that walking into an area gives; others start at 1
    level: int = 1


@dataclass(frozen=True, slots=True)
class Group:
    """A group of knowledge; those without a parent are on the first page."""

    key: int
    name: str
    #: what the game calls it while nothing in it is known, or ""
    unknown: str = ""
    icon: str = ""
    parent: int = 0
    groups: tuple[int, ...] = ()
    entries: tuple[int, ...] = ()
    #: its entries tell the story
    story: bool = False


@dataclass
class JournalBook:
    """What the game's files say about the Journal."""

    #: the base game's categories, and those with the DLC; None when they
    #: couldn't be read
    base: tuple[Category, ...] | None = None
    with_dlc: tuple[Category, ...] | None = None
    #: knowledge, None when it couldn't be read
    entries: dict[int, Entry] | None = None
    groups: dict[int, Group] = field(default_factory=dict)
    #: the groups of the first page, in the game's order
    tops: tuple[int, ...] = ()
    #: the tables that say what may be added could all be read
    sorted: bool = False
    #: knowledge -> the steps, also of hidden quests, that wait for it or
    #: ask for it in another way
    wanted: dict[int, tuple[int, ...]] = field(default_factory=dict)
    #: the main and the faction quests of the base game, and those with the
    #: DLC; None when they couldn't be read
    quests_base: QuestBook | None = None
    quests_dlc: QuestBook | None = None
    #: knowledge -> the steps that count how many are known of a list it is
    #: on, or of its group
    counts: dict[int, tuple[int, ...]] = field(default_factory=dict)

    def quests(self, dlc: bool) -> QuestBook | None:
        return self.quests_dlc if dlc and self.quests_dlc is not None \
            else self.quests_base

    def categories(self, dlc: bool) -> tuple[Category, ...] | None:
        return self.with_dlc if dlc and self.with_dlc is not None \
            else self.base


# ── reading ────────────────────────────────────────────────────────────


def _bytes(v: Any) -> bytes:
    return v if isinstance(v, bytes) else bytes.fromhex(v)


def _u32(v: Any, at: int = 0) -> int:
    return struct.unpack_from("<I", _bytes(v), at)[0]


class _Loader:
    """What both halves need."""

    def __init__(self, catalog: Catalog, cancelled: Callable[[], bool]):
        from cdumm.engine import dlc_gate
        self.catalog = catalog
        self._cancelled = cancelled
        self._tables: dict[str, _Rows] = {}
        dlc_gate.remember(catalog)
        if catalog._strings is None:
            catalog._strings = catalog._read_strings()
        self.strings = catalog._strings
        self.texts = game_texts(catalog, "quest.paloc", "knowledge.paloc")
        self.keys = _key_names(catalog)
        #: the internal name of knowledge -> its title
        self.names: dict[str, str] = {}
        self.key_of = {
            name.lower(): key for t in self.both("knowledgeinfo")[::-1]
            for key, name in _names(t)}

    def go_on(self) -> None:
        if self._cancelled():
            raise LoadCancelled

    def rows(self, stem: str) -> _Rows:
        self.go_on()
        if stem not in self._tables:
            self._tables[stem] = _Rows(self.catalog, stem)
        return self._tables[stem]

    def both(self, stem: str) -> list[C.Table]:
        """The base game's table and then the DLC's."""
        r = self.rows(stem)
        return [t for t in (r.base, r.dlc) if t is not None]

    def records(self, stem: str, fields: Iterable[str]
                ) -> Iterator[tuple[int, dict]]:
        for t in self.both(stem):
            yield from self.read(t, fields)

    @staticmethod
    def read(table: C.Table, fields: Iterable[str]
             ) -> Iterator[tuple[int, dict]]:
        return _records(table, fields)

    def string(self, number: int | None) -> str:
        return self.strings.get(number, "") if number else ""

    def text(self, v: dict, table: str = "quest.paloc") -> str:
        """A text of the game without its marks."""
        i = v["index"]
        return readable(self.texts[table].get(i, ""), self.keys,
                        self.names) if i else ""

    def title(self, v: dict, table: str = "quest.paloc") -> str:
        return " ".join(self.text(v, table).split())


class _Challenges:
    """The categories, of the base game or with the DLC's copy."""

    _GROUP = ("_questType", "_name#2", "_stageImagePath", "_questList")
    _QUEST = ("_name#2", "_desc", "_stageImagePath", "_missionList")
    _MISSION = ("_name#2", "_desc", "_uiDesc", "_completeCount", "_optional",
                "_existHaveCount", "_preCheck", "_branchMissionList",
                "_challengeEventList", "_subMissionList", "_resultDataList",
                "_executeStageList", "_missionFunctionList")

    def __init__(self, load: _Loader):
        self.load = load
        self.groups, self.quests, self.missions, self.conditions, \
            self.drops = map(load.rows, (
                "questgroupinfo", "questinfo", "missioninfo",
                "conditioninfo", "dropsetinfo"))
        self.items = {e.internal.lower(): e.key
                      for e in load.catalog.entries(ITEMS)}

    @staticmethod
    def _of(rows: _Rows, key: int, fields: Iterable[str], dlc: bool
            ) -> dict | None:
        """The DLC's record wins where the DLC is used."""
        return dlc and rows._of(rows.dlc, key, fields) \
            or rows._of(rows.base, key, fields)

    def read(self, dlc: bool) -> tuple[Category, ...]:
        found: dict[int, dict] = {}
        for table in (self.groups.dlc if dlc else None, self.groups.base):
            for key, r in _records(table, self._GROUP) if table else ():
                if r["_questType"] == _CHALLENGES:
                    found.setdefault(key, r)
        return tuple(Category(
            key, self.load.title(r["_name#2"]),
            self.load.string(r["_stageImagePath"]),
            tuple(filter(None, (self._card(q, dlc)
                                for q in r["_questList"]))))
            for key, r in found.items())

    def _card(self, key: int, dlc: bool) -> Card | None:
        self.load.go_on()
        r = self._of(self.quests, key, self._QUEST, dlc)
        if r is None:
            return None
        return Card(
            key, r[""], self.load.title(r["_desc"]),
            self.load.title(r["_name#2"]) or tidy(r[""]),
            self.load.string(r["_stageImagePath"]),
            tuple(filter(None, (self._tile(m, dlc)
                                for m in r["_missionList"]))),
            self._of(self.quests, key, (), False) is None)

    def _tile(self, key: int, dlc: bool) -> Tile | None:
        r = self._of(self.missions, key, self._MISSION, dlc)
        if r is None:
            return None
        rows = [(k, s) for k in r["_subMissionList"]
                if (s := self._of(self.missions, k, self._MISSION, dlc))]
        only_dlc = self._of(self.missions, key, (), False) is None
        item = self._sealed([s for _k, s in rows], dlc)
        found = self.items.get(item, 0) if item else 0
        load, parts = self.load, [s for _k, s in rows]
        cresset = not item and self._is_cresset(r, parts)
        play = "" if item else self._play_cresset(r, parts, dlc) if cresset \
            else self._play(r, parts, dlc)
        return Tile(
            key, load.title(r["_name#2"]) or tidy(r[""]),
            load.text(r["_desc"]), load.string(_u32(r["_uiDesc"]["m0"], 4)),
            tuple(self._step(k, s, dlc) for k, s in rows),
            tuple(dict.fromkeys(
                text for x in (r, *(s for _k, s in rows))
                for text in self._pays(x, dlc))), only_dlc, bool(item),
            I.sealed_offer(load.catalog, found, only_dlc)
            if self._is_for(found, key, only_dlc) else None,
            self._gifts((r, *parts), dlc) if item else None if play
            else self._gifts(parts, dlc, cresset) or (), play, cresset)

    @staticmethod
    def _waits(steps: list[dict]) -> set[int]:
        return {_bytes(e["m0"]["m0"])[0]
                for s in steps for e in s["_challengeEventList"]}

    @classmethod
    def _is_cresset(cls, tile: dict, steps: list[dict]) -> bool:
        """Whether a challenge without a sealed artifact is about a
        Cresset: it puts a point on the map, and not for what is learned."""
        return _LEARN not in cls._waits(steps) and any(
            x["m0"]["m0"] == _FINDS for r in (tile, *steps)
            for x in r["_resultDataList"])

    def _play_cresset(self, tile: dict, steps: list[dict], dlc: bool) -> str:
        """Why a Cresset's challenge has to be played, or "" when all it does
        belongs to its steps, and the game does that and pays it when it
        finishes them. No scene may start then, only when it began."""
        if any(x["m0"]["m0"] == GIVES for x in tile["_resultDataList"]):
            return OWN
        results = [[x["m0"] for x in s["_resultDataList"]] for s in steps]
        return UNSURE if tile["_resultDataList"] \
            or self._waits(steps) != {_SOLVE} \
            or not {x["m0"] for of in results for x in of} \
            <= {GIVES, _FINDS, _KEEPS} \
            or any(r["_missionFunctionList"] for r in (tile, *steps)) \
            or any(s["_executeStageList"] for s in steps[1:]) \
            or not all(_bytes(b)[23] for r in (tile, *steps)
                       for b in r["_executeStageList"]) \
            or not all(map(self._pays_later, results)) \
            or self._gifts(steps, dlc, True) is None else ""

    @staticmethod
    def _pays_later(results: list[dict]) -> bool:
        """Whether a step that has started already still pays all it gives.
        The game notes the marks of what it did at the start, and what has no
        other mark counts as paid then."""
        noted = {k for x in results if START in x["m1"] for k in x["m1"]}
        return all(not x["m1"] or set(x["m1"]) - noted
                   for x in results if x["m0"] == GIVES)

    def _play(self, tile: dict, steps: list[dict], dlc: bool) -> str:
        """Why a challenge without a sealed artifact has to be played, or ""
        when all it does is to count something and to pay, so that the game
        can be left to finish it."""
        waits = self._waits(steps)
        does = {x["m0"]["m0"] for r in (tile, *steps)
                for x in r["_resultDataList"]}
        if any(x["m0"]["m0"] == GIVES for x in tile["_resultDataList"]):
            return OWN
        if _KEEPS in does or waits & _PLACES:
            return PLACE
        if any(r["_missionFunctionList"] for r in (tile, *steps)):
            return UNSURE
        pays = any(s["_resultDataList"] for s in steps)
        if waits & _MEETS or _GET in waits and pays \
                or any(r["_executeStageList"] for r in (tile, *steps)):
            return ANIMAL
        known = all(self._teaches(x["m0"], dlc)
                    for s in steps for x in s["_resultDataList"])
        return "" if waits and waits <= _DONE_ELSEWHERE | {_GET} \
            and does <= {GIVES} and (
                known or self._gifts(steps, dlc) is not None) else UNSURE

    def _teaches(self, result: dict, dlc: bool) -> bool:
        """Whether knowledge is all that a result gives."""
        d = self._of(self.drops, result["m2"], ("_originalString",), dlc) \
            if result["m0"] == GIVES else None
        said = _bytes(d["_originalString"]).decode("utf-8", "replace") \
            if d else ""
        calls = _CALL.findall(said)
        return bool(calls) and len(calls) == said.count("(") \
            and all(what == "Knowledge" for what, _of in calls)

    def _step(self, key: int, r: dict, dlc: bool) -> Step:
        waits = [self.load.key_of.get(
            self._one(e, _LEARN, "KnowledgeKey", dlc), 0)
            for e in r["_challengeEventList"]]
        return Step(
            key, self.load.title(r["_name#2"]),
            max(1, r["_completeCount"]), bool(r["_optional"]),
            HAVE if r["_existHaveCount"] else PRE if r["_preCheck"]
            else PLAIN,
            tuple((_u32(b), bool(_bytes(b)[18]))
                  for b in r["_branchMissionList"]),
            waits[0] if len(waits) == 1 else 0,
            not (r["_resultDataList"] or r["_executeStageList"]
                 or r["_missionFunctionList"]))

    def _one(self, event: dict, kind: int, what: str, dlc: bool) -> str:
        """The name in ``what(name)`` when that is all an event of this
        kind asks for."""
        raw = _bytes(event["m0"]["m0"])
        if raw[0] != kind:
            return ""
        r = self._of(self.conditions, _u32(raw, 9), ("_originalString",),
                     dlc)
        # two of them have a note of the game's makers behind a comma
        m = r and re.match(rf"\s*{what}\(\s*(\w+)\s*\)\s*(?:,|$)", _bytes(
            r["_originalString"]).decode("utf-8", "replace"), re.IGNORECASE)
        return m[1].lower() if m else ""

    def _sealed(self, steps: list[dict], dlc: bool) -> str:
        """The item that a tile begins with finding and ends with using."""
        if len(steps) < 3:
            return ""
        first, last = ({self._one(e, kind, "ItemKey", dlc)
                        for e in s["_challengeEventList"]}
                       for s, kind in ((steps[0], _GET), (steps[-1], _USE)))
        return first.pop() if len(first) == 1 and first == last else ""

    def _is_for(self, item: int, tile: int, dlc: bool) -> bool:
        """Whether the item's own record names the tile too."""
        try:
            r = item and I._fields(self.load.catalog, item,
                                   ("_lookDetailMissionInfo",), dlc)
        except MakerError:
            return False
        return bool(r) and r["_lookDetailMissionInfo"] == tile

    def _gifts(self, records: Iterable[dict], dlc: bool,
               cresset: bool = False) -> tuple[tuple[Thing, int], ...] | None:
        """What a tile and its steps pay, when that is nothing but things for
        the bag, each with the mark that the game notes when it has paid it.
        None for anything else, and for what came with the preorder. The steps
        of a ``cresset`` may give without a mark, which the game pays when it
        finishes them, and things that go with the quest items."""
        out: list[tuple[Thing, int]] = []
        catalog = self.load.catalog
        for x in (x["m0"] for r in records for x in r["_resultDataList"]):
            if cresset and x["m0"] in (_FINDS, _KEEPS):
                continue
            d = self._of(self.drops, x["m2"], ("_originalString",), dlc) \
                if x["m0"] == GIVES and (x["m1"] or cresset) else None
            if d is None:
                return None
            text = _bytes(d["_originalString"]).decode("utf-8", "replace")
            said = _CALL.findall(text)
            if not said or len(said) != text.count("("):
                return None
            for what, of in said:
                name, *n = (s.strip() for s in of.split(","))
                key = self.items.get(name.lower())
                if what != "Item" or not key or len(n) > 1 \
                        or n and not n[0].isdigit():
                    return None
                ours = I.comes_with_dlc(catalog, key)
                try:
                    r = I._fields(catalog, key, ("_isPreorderItem",), ours)
                    bag, stack, offer, gift = I.handed(catalog, key, ours)
                except MakerError:
                    return None
                if bag not in (I.BAG, *[I.QUEST_BAG] * cresset) or not r \
                        or r["_isPreorderItem"]:
                    return None
                out.append((Thing(key, bag, stack, offer, gift, ours),
                            int(n[0]) if n else 1))
        return tuple(out)

    def _pays(self, r: dict, dlc: bool) -> Iterator[str]:
        for x in r["_resultDataList"]:
            d = self._of(self.drops, x["m0"]["m2"], ("_originalString",),
                         dlc)
            if d is None:
                continue
            for kind, name, n in re.findall(
                    r"\b(Item|Knowledge)\((\w+)\s*,\s*(\d+)",
                    _bytes(d["_originalString"]).decode("utf-8", "replace")):
                if kind == "Item" and (key := self.items.get(name.lower())):
                    title = self.load.catalog.item_title(key)
                    yield title if n == "1" else f"{int(n):,} × {title}"
                elif kind == "Knowledge" and name in self.load.names:
                    yield tr("save.quests.reward_knowledge",
                             name=self.load.names[name])


#: groups of the first page whose entries tell the story
_STORY = {"KnowledgeGroup_Quest", "KnowledgeGroup_VisioneReadMemory",
          "KnowledgeGroup_Affairs", "KnowledgeGroup_Quest_ShowUIFalse"}
_SKILLS, _GATES = "KnowledgeGroup_Skill", "KnowledgeGroup_AbyssGate"
#: Where the game's tables ask for knowledge themselves, not through
#: ``conditioninfo``, and what happens there can only happen once or only
#: before it is known. ``bankinfo``, ``characterinfo``, ``dropsetinfo`` and
#: ``storeinfo`` ask too, but that only opens something, belongs to a quest,
#: or keeps the thing that teaches it from coming twice.
_ASKING = (
    ("board", "_boardDataGroupList"),
    ("factionnode", "_factionScheduleInfoList"),
    ("factionnode", "_researchDataList"),
    ("gameversiondatainfo", "_restoreItemDataByGameVersion"),
    ("globalgameevent", "_conditionOptionDataList"),
    ("interactioninfo", "_interactionConditionDataList"),
    ("itemuseinfo", "_itemUseInfoData"), ("questinfo", "_factionStateData"))


#: how a condition asks: whether it is known, whether it isn't, and to be
#: told the moment it is learned
_HAS, _NOT, _HEARS = "has", "not", "hears"


def _asks(o: Any, no: bool = False) -> Iterator[tuple[int, bool]]:
    """The knowledge that a decoded value asks for, and whether it asks for
    not knowing it."""
    for k, how in _asked(o, no):
        yield k, how == _NOT


def _asked(o: Any, no: bool = False) -> Iterator[tuple[int, str]]:
    """The same with how it asks. 36 and 5 are the tests for one
    ("CheckKnowledge(X)" and "Knowledge(X)" in the game's words), 288 with 13
    the event that one is learned, and 2 turns a test round."""
    if o.__class__ is dict:
        tag, v = o.get("tag"), o.get("value")
        if isinstance(v, dict):
            if tag == 36 and isinstance(v.get("m0"), int) and "m3" in v \
                    or tag == 5 and v.keys() == {"m0", "m1"}:
                yield v["m0"], _NOT if no else _HAS
            elif tag == 288 and v.get("tag") == 13:
                w = v.get("value")
                yield (w if isinstance(w, int) else _u32(w)), \
                    _NOT if no else _HEARS
        if tag == 2 and "value" in o:
            no = not no
        o = o.values()
    elif o.__class__ is not list:
        return
    # most of what is in there is a number
    for x in o:
        if x.__class__ is dict or x.__class__ is list:
            yield from _asked(x, no)


class _Knowledge:
    """Every entry and group, and what may be done with it."""

    _ENTRY = ("_isDefault", "_isShowUI", "_uiTextureName",
              "_knowledgeLevelDataList")
    _GROUP = ("_isShowUI", "_knowledgeGroupIconPath", "_knowledgeGroupName",
              "_knowledgeGroupUnknownName", "_parentKnowledgeGroupInfo",
              "_knowledgeInfoList", "_childKnowledgeGroupInfoList")

    def __init__(self, load: _Loader):
        self.load = load
        self.base = {k for k, _n in _names(load.rows("knowledgeinfo").base)}
        self.knows: dict[int, dict] = {}
        for key, r in load.records("knowledgeinfo", self._ENTRY):
            self.knows.setdefault(key, r)
        load.go_on()
        # titles first: a text can name other knowledge
        for r in self.knows.values():
            name = self._name(r["_knowledgeLevelDataList"] or ())
            if name and "{" not in name:
                load.names[r[""]] = name
        self.groups: dict[int, dict] = {}
        self.children: dict[int, list[int]] = {}
        #: group -> its entries, and entry -> its group
        self.inside: dict[int, list[int]] = {}
        self.group_of: dict[int, int] = {}
        for key, r in load.records("knowledgegroupinfo", self._GROUP):
            self.groups.setdefault(key, r)
            kids = self.children.setdefault(key, [])
            kids += [g for g in r["_childKnowledgeGroupInfoList"]
                     if g not in kids]
            mine = self.inside.setdefault(key, [])
            for k in r["_knowledgeInfoList"]:
                if k in self.knows and k not in self.group_of:
                    self.group_of[k] = key
                    mine.append(k)
        for key, kids in self.children.items():
            self.children[key] = [g for g in kids if g in self.groups]

    def _name(self, levels: Iterable[dict]) -> str:
        said = self.load.texts["knowledge.paloc"]
        return next((" ".join(t.split()) for lv in levels
                     if (t := said.get(lv["m10"]["index"]))), "")

    def _path(self, key: int) -> list[int]:
        """The groups an entry is in, the topmost first."""
        g, out = self.group_of.get(key), []
        while g in self.groups and g not in out:
            out.append(g)
            g = self.groups[g]["_parentKnowledgeGroupInfo"]
        return out[::-1]

    def _under(self, group: int) -> list[int]:
        """A group and every group below it."""
        out = [group]
        for g in out:
            out += [c for c in self.children.get(g, ()) if c not in out]
        return out

    # -- what the game uses it for --------------------------------------

    def _field(self, stem: str, name: str) -> Iterator[Any]:
        for _k, r in self.load.records(stem, (name,)):
            if r[name] is not None:
                yield r[name]

    def _keys(self, stem: str, name: str) -> set[int]:
        return {v for v in self._field(stem, name)
                if isinstance(v, int)} & self.knows.keys()

    def _read_stops(self) -> None:
        """What shops sell to whoever knows it, and what isn't sold and
        doesn't drop any more once it is known."""
        self.sold: set[int] = set()
        self.stops: set[int] = set()
        for stem, name in (("storeinfo", "_stockDataList"),
                           ("dropsetinfo", "_list")):
            for v in self._field(stem, name):
                for k, no in _asks(v):
                    if no:
                        self.stops.add(k)
                    elif stem == "storeinfo":
                        self.sold.add(k)

    def _read_goals(self) -> None:
        """What the steps of quests and challenges wait for."""
        #: condition -> the knowledge it asks for, and how
        named: dict[int, set[tuple[int, str]]] = {}
        for key, r in self.load.records("conditioninfo",
                                        ("_gameCondition",)):
            if got := {x for x in _asked(r["_gameCondition"])
                       if x[0] in self.knows}:
                named.setdefault(key, set()).update(got)
        quests: dict[int, str] = {}
        for t in self.load.both("questinfo"):
            for key, name in _names(t):
                quests.setdefault(key, name)
        self.goals: set[int] = set()        # of the steps of quests
        self.counted: set[int] = set()
        self.wanted: dict[int, dict[int, None]] = {}
        self.counts: dict[int, dict[int, None]] = {}
        used, shown = set(), set()
        for key, r in self.load.records("missioninfo", (
                "_challengeEventList", "_parentQuest", "_uiDesc")):
            # a condition for what it shows, not for what it waits for
            shown.add(_u32(_bytes(r["_uiDesc"]["m0"]), 16))
            challenge = quests.get(r["_parentQuest"], "").startswith(
                "Challenge_")
            for e in r["_challengeEventList"] or ():
                raw = _bytes(e["m0"]["m0"])
                condition = _u32(raw, 9)
                used.add(condition)
                got = {k for k, _how in named.get(condition, ())}
                #: what the step counts, one by one or as a group
                counts = [k for g in self._under(e["m0"]["m6"])
                          for k in self.inside.get(g, ())] \
                    if e["m0"]["m6"] in self.groups else []
                if (one := e["m0"]["m4"]) in self.knows:
                    got.add(one)
                    if raw[0] != _LEARN:
                        counts.append(one)
                for k in got if raw[0] == _LEARN or not challenge else ():
                    self.wanted.setdefault(k, {})[key] = None
                if not challenge:
                    self.goals |= got
                for k in counts:
                    self.counts.setdefault(k, {})[key] = None
                    if challenge:
                        self.counted.add(k)
        # a hint that pops up is harmless
        used |= set(self._field("gameeventhandler", "_eventCondition"))
        #: what is learned from a paper that then leaves the quest items,
        #: when the game doesn't look whether it was known before
        self.papers: set[int] = set()
        for v in self._field("iteminfo", "_inventoryChangeData"):
            v = v.get("value") if v.get("flag") else None
            if v and v["m0"] == _LEARN:
                used |= {v["m1"], v["m3"]}
                if not v["m1"]:
                    self.papers |= {k for k, _how in named.get(v["m3"], ())}
        #: What else asks in a way that adding it could spoil. Where the game
        #: asks whether something is known, knowing it only opens more, but
        #: what a mission shows of its goal can go by it.
        self.asked = {
            k for c, ks in named.items() if c not in used or c in shown
            for k, how in ks
            if c in shown or how == _HEARS
            or how == _NOT and k not in self.stops}
        for stem, name in _ASKING:
            # an event that waits until something is known only comes sooner
            self.asked |= {k for v in self._field(stem, name)
                           for k, no in _asks(v)
                           if no or stem != "globalgameevent"}

    def _read_uses(self) -> None:
        self._read_stops()
        self._read_goals()                  # it goes by what stops
        self.skills = self._keys("skill", "_learnKnowledgeInfo")
        self.gates = {
            _u32(a["m0"], 8) for v in self._field(
                "gimmickgroupinfo", "_gimmickAliasDataList") for a in v}
        #: area -> the level that walking in gives
        self.areas: dict[int, int] = {}
        for _k, r in self.load.records("regioninfo", (
                "_knowledgeInfo", "_regionEnterknowledgeInfoList")):
            taught = {v & 0xFFFFFFFF: v >> 32
                      for v in r["_regionEnterknowledgeInfoList"] or ()}
            if one := r["_knowledgeInfo"]:
                self.areas.setdefault(one, 0)
                if len(taught) > 1:         # walking in teaches more
                    self.asked.add(one)
            for k, level in taught.items():
                self.areas[k] = max(level, self.areas.get(k, 0))
        self.recipes = self._keys("multichangeinfo", "_needKnowledgeInfo")
        self.houses = self._keys(
            "housingobjectinfo", "_unlockKnowledgeInfo") | self._keys(
            "statusinfo", "_activeKnowledgeInfo") | self._keys(
            "bankinfo", "_bankLicenseKnowledgeInfo")
        self.dyes = {k for v in self._field(
            "dyecolorgroupinfo", "_dyeColorDataList") for k, _no in _asks(v)}
        self.icons = self._keys("uimaptextureinfo", "_knowledgeInfo") \
            | self._keys("factionnode", "_knowledgeInfo")

    def _sort(self, key: int, r: dict, partners: tuple[int, ...]) -> str:
        """What may be done with an entry: the first that fits."""
        path = [self.groups[g] for g in self._path(key)]
        top = path[0][""] if path else ""
        if key in self.skills or top == _SKILLS:
            return SKILL
        opens = key in self.gates or top == _GATES \
            or any("Nexus" in g[""] for g in path)
        if opens and top not in _STORY:
            return NEXUS
        if r["_isDefault"]:
            return DEFAULT
        if not path or not r["_isShowUI"] \
                or not all(g["_isShowUI"] for g in path):
            return HIDDEN
        if key in self.goals:
            return QUEST
        if key in self.asked:
            return ASKED
        if opens:                       # among the memories: not on the map
            return REMATCH
        if key in self.papers:
            return PAPER
        if key in self.areas:
            return AREA
        if top in _STORY:
            return STORY
        if key in self.sold:
            return SHOP
        if key in self.houses:
            return HOUSE
        if partners:
            return PARTNER
        return RECIPE if key in self.recipes else DYE if key in self.dyes \
            else READ

    # -- the book -------------------------------------------------------

    def read(self, book: JournalBook) -> None:
        load, table = self.load, "knowledge.paloc"
        try:
            self._read_uses()
            book.sorted = True
            book.wanted = {k: tuple(v) for k, v in self.wanted.items()}
            book.counts = {k: tuple(v) for k, v in self.counts.items()}
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - shown, but nothing is added
            logger.warning("journal: what knowledge is for not read: %s: %s",
                           type(e).__name__, e)
        load.go_on()
        entries = {}
        for key, r in self.knows.items():
            levels = r["_knowledgeLevelDataList"] or ()
            partners = tuple(sorted({
                v & 0xFFFFFFFF for lv in levels for v in lv["m8"] or ()}
                & self.knows.keys() - {key}))
            entries[key] = Entry(
                key, readable(self._name(levels), load.keys, load.names)
                or tidy(r[""].removeprefix("Knowledge_")),
                load.string(r["_uiTextureName"]),
                tuple(load.text(lv["m11"], table) for lv in levels),
                self.group_of.get(key, 0), key not in self.base,
                self._sort(key, r, partners) if book.sorted else ASKED,
                bool(r["_isDefault"]), partners,
                book.sorted and key in self.counted,
                book.sorted and key in self.icons,
                book.sorted and key in self.stops,
                max(1, min(self.areas.get(key, 1), len(levels) or 1))
                if book.sorted else 1)
        # what it teaches has to be something that can be added too
        for e in list(entries.values()):
            if any(entries[p].kind in (SKILL, NEXUS, HIDDEN, QUEST, ASKED,
                                       PAPER, REMATCH) for p in e.partners) \
                    and e.kind not in (SKILL, NEXUS, DEFAULT, HIDDEN, QUEST):
                entries[e.key] = replace(e, kind=ASKED)
        tops = [g for g, r in self.groups.items()
                if not r["_parentKnowledgeGroupInfo"]]
        story = {g for t in tops if self.groups[t][""] in _STORY
                 for g in self._under(t)}
        for key, r in self.groups.items():
            if r["_isShowUI"]:
                book.groups[key] = Group(
                    key, load.title(r["_knowledgeGroupName"], table)
                    or tidy(r[""].removeprefix("KnowledgeGroup_")),
                    load.title(r["_knowledgeGroupUnknownName"], table),
                    load.string(r["_knowledgeGroupIconPath"]),
                    r["_parentKnowledgeGroupInfo"],
                    tuple(g for g in self.children[key]
                          if self.groups[g]["_isShowUI"]),
                    tuple(k for k in self.inside[key]
                          if self.knows[k]["_isShowUI"]), key in story)
        book.tops = tuple(g for g in tops if g in book.groups and any(
            x in book.groups and book.groups[x].entries
            for x in self._under(g)))
        book.entries = entries


def _knowledge(load: _Loader) -> JournalBook:
    """The knowledge alone, read by whichever part needs it first."""
    held, what = _shared(load.catalog), "the knowledge"
    if what not in held:
        book = JournalBook()
        _Knowledge(load).read(book)
        held[what] = book, load.names
    book, load.names = held[what]
    return book


def load_knowledge(catalog: Catalog,
                   cancelled: Callable[[], bool] = lambda: False
                   ) -> JournalBook:
    """The Journal's book with nothing but the knowledge, for
    ``knowledge_rule``. Raises what reading a table raises."""
    return _knowledge(_Loader(catalog, cancelled))


def _part(what: str, read: Callable[[], None]) -> None:
    """One half of the book, which does without the other."""
    try:
        read()
    except LoadCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - the rest of a save still works
        logger.warning("journal: %s not read: %s: %s", what,
                       type(e).__name__, e)


def load_journal(catalog: Catalog | None,
                 cancelled: Callable[[], bool] = lambda: False
                 ) -> JournalBook | None:
    """The Journal of the catalog's game, read once; None when there is no
    game or no part of it can be read. Raises :class:`LoadCancelled`
    soon after ``cancelled`` says so."""
    if catalog is None:
        return None
    try:
        return catalog._journal_book
    except AttributeError:
        pass
    book = JournalBook()

    def knowledge(load: _Loader) -> None:
        nonlocal book
        book = replace(_knowledge(load))

    def challenges(load: _Loader) -> None:
        c = _Challenges(load)
        book.base = c.read(False)
        if c.groups.dlc is not None:
            book.with_dlc = c.read(True)

    def quests(load: _Loader) -> None:
        book.quests_base = read_quests(load, False)
        if load.rows("questinfo").dlc is not None:
            book.quests_dlc = read_quests(load, True)

    def all_of_it() -> None:
        load = _Loader(catalog, cancelled)
        # it knows the names that the challenges' texts and rewards use
        _part("the knowledge", lambda: knowledge(load))
        _part("the challenges", lambda: challenges(load))
        _part("the quests", lambda: quests(load))

    with stoppable(cancelled):
        _part("the game's files", all_of_it)
    got = book if any(x is not None for x in (
        book.base, book.entries, book.quests_base)) else None
    catalog._journal_book = got
    all_read(catalog)
    return got
