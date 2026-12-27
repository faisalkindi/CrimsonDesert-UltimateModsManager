"""The main and the faction quests of the game, and which of them follow each
other, from the game's own files.

Qt-free. ``journal_tables.load_journal`` reads this with the rest of the
Journal; ``save_quests`` is a save's side of it and ``quest_layout`` places a
tree of quests.

MEASURED ON GAME 2.07.03
------------------------
* A quest is a ``questinfo`` record. Its steps are the ``missioninfo``
  records of its ``_missionList``, and theirs the lines the game shows on
  screen: their ``_subMissionList``.
* The main story has a category of its own; its chapters are
  ``questgroupinfo`` records. What people and factions ask for is in no group
  at all. Some quests there are the game's own bookkeeping: they start with
  ``Func_``, or have no step with a name.
* What comes before what is said in five places: what a quest or a step
  starts when it ends, the conditions on that, what a quest needs before it
  can start, and what a notice board needs before it offers a step. All of
  them ask for everything they name, never for one of several.
* The DLC has its own copy of these tables. There are two books, as with the
  challenges: the base game's, and the one where the DLC's records win.

Nothing here is a list of quests. A need that isn't understood is only said
to be there (``Quest.untraced``).
"""
from __future__ import annotations

import logging
import re
import struct
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from cdumm.engine.mod_maker_data import LoadCancelled, tidy
from cdumm.engine.quest_work import Works, read_works
from cdumm.i18n import tr

if TYPE_CHECKING:
    from cdumm.engine.journal_tables import _Loader

logger = logging.getLogger(__name__)

__all__ = ["MUST", "PLACE", "STARTS", "Link", "Objective", "Quest",
           "QuestBook", "QuestStep", "read_quests"]

#: how a quest follows another: it starts by itself, the other must be done,
#: a place must be free that the other frees
STARTS, MUST, PLACE = "starts", "must", "place"

#: ``_questCategory`` of the main story
_STORY = 13
#: words of a record's name -> the region, and the knowledge that is named
#: like it in the game's own language
_REGIONS = {
    "Hernand": ("Hernand", "Knowledge_Hernand_RegionName"),
    "Pailune": ("Pailune", "Knowledge_Pailunese_RegionName"),
    "Demeniss": ("Demeniss", "Knowledge_Demeniss_RegionName"),
    "Delesyia": ("Delesyia", "Knowledge_Delesyia_RegionName"),
    "Crimson": ("Crimson Desert", "Knowledge_Crimson_Desert_RegionName"),
    "Calphade": ("Calphade", "Knowledge_Calphade_RegionName"),
    "Ocean": ("save.quests.region_ocean", "KnowledgeGroup_Ocean_Territory"),
    "Neutral": ("save.quests.region_neutral", ""),
}
#: these have the key of a text there, not a name
_WORDS = ("Ocean", "Neutral")
_SHORT = {"Her": "Hernand", "Kwe": "Pailune", "Dem": "Demeniss",
          "Del": "Delesyia", "Crim": "Crimson", "Cal": "Calphade",
          "Neut": "Neutral"}
#: the parts of the main story that aren't a chapter with a number
_CHAPTERS = {"Prologue": "save.quests.chapter_prologue",
             "StoryDLC": "save.quests.chapter_journey"}
OTHER: str


def __getattr__(name: str) -> str:
    """``OTHER``, the region of the quests that are in none, in the language
    of the moment."""
    if name == "OTHER":
        return tr("save.quests.region_other")
    raise AttributeError(name)


@dataclass(frozen=True, slots=True)
class Objective:
    """A line of a step: what the player can follow."""

    key: int
    title: str
    optional: bool = False
    #: only the DLC has it
    dlc: bool = False


@dataclass(frozen=True, slots=True)
class QuestStep:
    key: int
    title: str
    about: str = ""
    optional: bool = False
    objectives: tuple[Objective, ...] = ()
    picture: str = ""


@dataclass(frozen=True, slots=True)
class Quest:
    key: int
    #: the game's internal name
    name: str
    title: str
    #: its own; many only have those of their steps, which can tell what the
    #: player hasn't come to (``SaveQuests.shown``)
    about: str = ""
    picture: str = ""
    story: bool = False
    #: "Chapter 5" and its title, for the main story
    chapter: str = ""
    chapter_title: str = ""
    #: where it is, for the others
    region: str = ""
    faction: str = ""
    steps: tuple[QuestStep, ...] = ()
    dlc: bool = False
    #: challenges that must be done first; they aren't in the tree
    challenges: tuple[str, ...] = ()
    #: it needs something that couldn't be worked out from the tables
    untraced: bool = False
    #: every step of it waits for some other quest
    bit_by_bit: bool = False


@dataclass(frozen=True, slots=True)
class Link:
    """``after`` comes after ``before``."""

    before: int
    after: int
    how: str = MUST
    #: a step of ``before`` is enough
    part: bool = False
    #: ``after`` itself waits, not only some of its steps
    whole: bool = True


@dataclass(frozen=True)
class QuestBook:
    #: the main story in the game's order, then the others
    quests: dict[int, Quest] = field(default_factory=dict)
    links: tuple[Link, ...] = ()
    #: every step and line of the game that has a title, also those of the
    #: challenges -> the title
    names: dict[int, str] = field(default_factory=dict)
    #: what completing or resetting one takes, None when it couldn't be read
    works: Works | None = None
    #: what ``Quest.region`` is for those that are in none
    other: str = ""

    def before(self, key: int) -> list[Link]:
        return self._ends[0].get(key, [])

    def after(self, key: int) -> list[Link]:
        return self._ends[1].get(key, [])

    @property
    def _ends(self) -> tuple[dict[int, list[Link]], dict[int, list[Link]]]:
        got = self.__dict__.get("_both")
        if got is None:
            got = defaultdict(list), defaultdict(list)
            for k in self.links:
                got[0][k.after].append(k)
                got[1][k.before].append(k)
            self.__dict__["_both"] = got
        return got

    @property
    def regions(self) -> tuple[str, ...]:
        """Where there are quests, the most first and the rest last."""
        n: dict[str, int] = defaultdict(int)
        for q in self.quests.values():
            if not q.story:
                n[q.region] += 1
        return tuple(sorted(n, key=lambda r: (r == self.other, -n[r], r)))


# ── reading ────────────────────────────────────────────────────────────


def _bytes(v: Any) -> bytes:
    return v if isinstance(v, bytes) else bytes.fromhex(v)


def _leaves(o: Any, no: bool = False) -> Iterator[tuple[int, Any, bool]]:
    """The single tests of a decoded condition: what kind, what of, and
    whether it asks for the opposite. 2 turns a test round and 3 is one."""
    if isinstance(o, dict):
        if o.keys() == {"tag", "value"}:
            tag, v = o["tag"], o["value"]
            if tag == 2:
                yield from _leaves(v, not no)
                return
            if tag == 3 and isinstance(v, dict) and "tag" in v:
                yield v["tag"], v.get("value"), no
                return
        for x in o.values():
            yield from _leaves(x, no)
    elif isinstance(o, (list, tuple)):
        for x in o:
            yield from _leaves(x, no)


#: kinds of test: a quest is done, a step is, a line of one is, it is or was
#: running (the last two), and how a place of a faction is
_QUEST, _MISSION, _LINE, _PLAYED, _OFFERED, _NODE = 70, 72, 74, 77, 78, 281
#: ``_NODE``'s word for a place that nobody holds shut
_FREE = 2
_SAID = re.compile(
    r"(!?)\s*\b(CompleteQuest|CompleteMission|CompleteSubMission)"
    r"\s*\(\s*(\w+)[^()]*\)", re.IGNORECASE)
_CALL = re.compile(r"\w+\s*\([^()]*\)")
_BARE = re.compile(r"(?<!!)\b(Quest_\w+)")


class _Quests:
    _QUEST = ("_name#2", "_desc", "_stageImagePath", "_missionList",
              "_questGroupInfo", "_questCategory", "_isRepeatable",
              "_factionInfo", "_startMission", "_branchDataList",
              "_executorQuestList", "_factionStateData", "_startStage",
              "_stageList", "_startPlayerList")
    _MISSION = ("_name#2", "_desc", "_uiDesc", "_optional",
                "_parentMissionInfo", "_parentQuest", "_subMissionList",
                "_branchMissionList", "_resultDataList", "_executeStageList")

    def __init__(self, load: _Loader, dlc: bool):
        self.load, self.dlc = load, dlc
        #: the records of the base game, by table; a quest without steps
        #: there only holds the place of one of the DLC
        self.base: dict[str, set[int]] = {}
        self.quests = self._all("questinfo", self._QUEST)
        self.missions = self._all("missioninfo", self._MISSION)
        self.key_of = {
            stem: {r[""].lower(): k for k, r in rows.items()}
            for stem, rows in (("q", self.quests), ("m", self.missions))}

    def _all(self, stem: str, fields: Iterable[str]) -> dict[int, dict]:
        """Every record; the DLC's wins where the DLC is used."""
        rows = self.load.rows(stem)
        out: dict[int, dict] = {}
        for t in (rows.base, rows.dlc if self.dlc else None):
            for i, (key, r) in enumerate(
                    self.load.read(t, fields) if t is not None else ()):
                if not i % 500:
                    self.load.go_on()
                out[key] = r
            if t is rows.base:
                self.base[stem] = {k for k, r in out.items()
                                   if r.get("_missionList", True)}
        return out

    # -- the quests -----------------------------------------------------

    def _shown(self, r: dict) -> bool:
        """Whether the player ever sees a quest."""
        return bool(self.load.title(r["_name#2"])) \
            and not r[""].startswith(("Func_", "Challenge_")) \
            and (r["_questCategory"] == _STORY
                 or not r["_questGroupInfo"]) \
            and any(self._titled(m) for m in r["_missionList"])

    def _titled(self, key: int) -> bool:
        r = self.missions.get(key)
        return r is not None and not r["_parentMissionInfo"] \
            and bool(self.load.title(r["_name#2"]))

    def read(self) -> QuestBook:
        load = self.load
        shown = {k: r for k, r in self.quests.items() if self._shown(r)}
        chapters, order = {}, {}
        for _key, r in sorted(self._all(
                "questgroupinfo", ("_name#2", "_questList")).items()):
            for q in r["_questList"]:
                chapters.setdefault(q, r)
                order.setdefault(q, len(order))
        #: knowledge -> its title: that is how the name of a faction is kept
        self._known = {load.key_of[n.lower()]: title
                       for n, title in load.names.items()
                       if n.lower() in load.key_of}
        self._factions = self._all("faction", ("_knowledgeInfo",))
        regions = self._regions(shown)
        links = self._links(shown.keys())
        # a "Tales of ..." quest never starts as a whole
        waits: dict[int, set[int]] = defaultdict(set)
        for (_a, b), of in self._lifted.items():
            waits[b] |= {m for _how, _part, m in of}
        titles = self._tell_apart(shown)
        out = {}
        for k in sorted(shown, key=lambda k: (
                shown[k]["_questCategory"] != _STORY, order.get(k, 0), k)):
            r = shown[k]
            story = r["_questCategory"] == _STORY
            named = [m for m in r["_missionList"] if self._titled(m)]
            c = chapters.get(k)
            out[k] = Quest(
                k, r[""], titles[k], load.text(r["_desc"]),
                load.string(r["_stageImagePath"]).strip(), story,
                self._chapter(c[""]) if story and c else "",
                load.title(c["_name#2"]) if story and c else "",
                "" if story else regions[k], self._faction(r),
                tuple(map(self._step, named)),
                k not in self.base["questinfo"],
                tuple(filter(None, self._others[k])), k in self._untraced,
                not story and set(named) <= waits[k])
        return QuestBook(out, tuple(sorted(
            links, key=lambda x: (x.after, x.before))), {
                k: title for k, r in self.missions.items()
                if (title := load.title(r["_name#2"]))}, self._works(out),
            self._other)

    def _works(self, shown: Iterable[int]) -> Works | None:
        """The rest of the quests, which only changing them needs."""
        try:
            return read_works(self, shown)
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - they can still be shown
            logger.warning("quests: their work not read: %s: %s",
                           type(e).__name__, e)
            return None

    def _step(self, key: int) -> QuestStep:
        r, load = self.missions[key], self.load
        return QuestStep(
            key, load.title(r["_name#2"]), load.text(r["_desc"]),
            bool(r["_optional"]), tuple(
                Objective(m, title, bool(x["_optional"]),
                          m not in self.base["missioninfo"])
                for m in r["_subMissionList"]
                if (x := self.missions.get(m)) is not None
                and (title := load.title(x["_name#2"]))),
            self._picture(r))

    def _picture(self, r: dict) -> str:
        """The picture of a step."""
        raw = _bytes(r["_uiDesc"]["m0"])
        return next((got for at in (4, 0, 8) if (got := self.load.string(
            struct.unpack_from("<I", raw, at)[0]).strip())), "")

    @staticmethod
    def _chapter(name: str) -> str:
        """``Chapter_5`` -> ``Chapter 5``."""
        if name in _CHAPTERS:
            return tr(_CHAPTERS[name])
        m = re.fullmatch(r"Chapter_(\d+)", name)
        return tr("save.quests.chapter", n=m[1]) if m else tidy(name)

    # -- where a quest is -----------------------------------------------

    def _faction(self, r: dict) -> str:
        """The name of the faction a quest is for."""
        f = self._factions.get(r["_factionInfo"])
        if f is None or f[""].startswith("Faction_Empty"):
            return ""
        return self._known.get(f["_knowledgeInfo"], "")

    def _tell_apart(self, shown: dict[int, dict]) -> dict[int, str]:
        """Quest -> title. Those with the same one get who they are for
        behind it, and if that isn't enough what their first step has in its
        name besides."""
        load = self.load
        out = {k: load.title(r["_name#2"]) for k, r in shown.items()}

        def step(r: dict) -> str:
            first = next(m for m in r["_missionList"] if self._titled(m))
            mine = load.title(r["_name#2"]).split()
            return " ".join(w for w in load.title(
                self.missions[first]["_name#2"]).split() if w not in mine)
        extra: dict[int, list[str]] = defaultdict(list)
        for more in (self._faction, step):
            same: dict[str, list[int]] = defaultdict(list)
            for k in shown:
                same[f"{out[k]} {extra[k]}"].append(k)
            for keys in same.values():
                if len(keys) > 1:
                    for k in keys:
                        extra[k] += filter(None, (more(shown[k]),))
        return {k: f"{t} ({', '.join(extra[k])})" if extra[k] else t
                for k, t in out.items()}

    def _regions(self, shown: dict[int, dict]) -> dict[int, str]:
        """Quest -> region. It isn't a field of the game: the name of a
        record says it, or the other quests for the same people do."""
        def said(name: str) -> str:
            for word in name.split("_")[1:]:
                word = _SHORT.get(word, word)
                for region in _REGIONS:
                    if word.startswith(region):
                        return region
            return ""

        def place(r: dict) -> str:
            words = r[""].split("_")
            return words[2] if len(words) > 2 else ""

        def most(name) -> dict[Any, str]:
            """For everything of a kind, the region its quests are in."""
            n: dict[Any, dict[str, int]] = defaultdict(
                lambda: defaultdict(int))
            for k, r in shown.items():
                if name(r) and out[k]:
                    n[name(r)][out[k]] += 1
            return {x: max(of, key=lambda g: (of[g], g))
                    for x, of in n.items()}
        out = {k: said(r[""]) for k, r in shown.items()}
        for name in (lambda r: r["_factionInfo"], place):
            got = most(name)
            for k, r in shown.items():
                out[k] = out[k] or got.get(name(r), "")
        names = {g: self.load.names.get(know) or (
            tr(plain) if g in _WORDS else plain)
            for g, (plain, know) in _REGIONS.items()}
        self._other = tr("save.quests.region_other")
        return {k: names.get(g, self._other) for k, g in out.items()}

    # -- what comes before what -----------------------------------------

    def _top(self, key: int) -> int:
        """The step that a line belongs to, or the step itself."""
        seen = set()
        while key in self.missions and key not in seen \
                and self.missions[key]["_parentMissionInfo"]:
            seen.add(key)
            key = self.missions[key]["_parentMissionInfo"]
        return key

    def _said(self, condition: int) -> Iterator[tuple[str, int]]:
        """What a condition wants to be done, from its text: ``("q", key)``
        or ``("m", key)``."""
        if not condition:
            return
        rows = self.load.rows("conditioninfo")
        r = self.dlc and rows._of(rows.dlc, condition, ("_originalString",)) \
            or rows._of(rows.base, condition, ("_originalString",))
        if not r:
            return
        text = _bytes(r["_originalString"]).decode("utf-8", "replace")
        for no, what, name in _SAID.findall(text):
            kind = "q" if what.lower() == "completequest" else "m"
            key = self.key_of[kind].get(name.lower())
            if key is not None and not no:
                yield kind, key if kind == "q" else self._top(key)
        for name in _BARE.findall(_CALL.sub("", text)):
            key = self.key_of["q"].get(name.lower())
            if key is not None:
                yield "q", key

    def _links(self, shown: Iterable[int]) -> list[Link]:
        """The links between the quests that are shown."""
        shown = set(shown)
        #: (before, after) -> how, whether a step of the first is enough,
        #: and the step of the second that waits, 0 for all of it
        self._lifted: dict[tuple[int, int], list] = defaultdict(list)
        #: quests with a need that isn't understood
        self._untraced: set[int] = set()
        self._others: dict[int, dict[str, None]] = defaultdict(dict)

        def of(end: tuple[str, int]) -> int:
            kind, key = end
            return key if kind == "q" else self.missions.get(
                key, {}).get("_parentQuest", 0)

        def add(a: tuple[str, int], b: tuple[str, int], how: str) -> None:
            before, after = of(a), of(b)
            if after in shown and before not in shown and b[0] == "q" \
                    and self.quests.get(before, {"": ""})[""].startswith(
                        "Challenge_"):
                self._others[after][self.load.title(
                    self.quests[before]["_name#2"])] = None
            if before != after and {before, after} <= shown:
                self._lifted[before, after].append(
                    (how, a[0] == "m", 0 if b[0] == "q" else b[1]))
        self._from_quests(add)
        self._from_missions(add)
        self._from_boards(add)
        self._from_needs(add, shown)
        out = []
        for (a, b), got in self._lifted.items():
            first = self._top(self.quests[b]["_startMission"])
            how = next(h for h in (STARTS, MUST, PLACE)
                       if any(x[0] == h for x in got))
            out.append(Link(a, b, how, all(x[1] for x in got),
                            any(not m or m == first for _h, _p, m in got)))
        return out

    def _from_quests(self, add) -> None:
        said = set()
        for q, r in self.quests.items():
            for b in r["_branchDataList"]:
                to, condition = struct.unpack_from("<2I", _bytes(b))
                said.add((q, to))
                add(("q", q), ("q", to), STARTS)
                for a in self._said(condition):
                    add(a, ("q", to), MUST)
        # the same said by the later one, and a few that only it says
        for q, r in self.quests.items():
            for a in r["_executorQuestList"]:
                if (a, q) not in said:
                    add(("q", a), ("q", q), STARTS)

    def _from_missions(self, add) -> None:
        for m, r in self.missions.items():
            mine = self._top(m)
            for b in r["_branchMissionList"]:
                to, condition = struct.unpack_from("<2I", _bytes(b))
                to = self._top(to)
                if to not in self.missions or to == mine:
                    continue
                add(("m", mine), ("m", to), MUST)
                for a in self._said(condition):
                    add(a, ("m", to), MUST)

    def _from_boards(self, add) -> None:
        """A paper on a notice board offers a step that isn't done yet once
        others are."""
        for r in self._all("board", ("_boardDataGroupList",)).values():
            for g in r["_boardDataGroupList"]:
                for paper in g["m0"]["m6"]:
                    tests = list(_leaves(paper["m2"]))
                    offers = {self._top(v["m0"]) for kind, v, no in tests
                              if kind == _MISSION and no
                              or kind == _OFFERED and not no}
                    for kind, v, no in tests:
                        if no or kind not in (_QUEST, _MISSION, _LINE):
                            continue
                        a = ("q", v["m0"]) if kind == _QUEST \
                            else ("m", self._top(v["m0"]))
                        for m in offers:
                            add(a, ("m", m), MUST)

    def _from_needs(self, add, shown: set[int]) -> None:
        nodes = self._all("factionnode", ("_factionBlockadingDataList",))
        for q, r in self.quests.items():
            state = r["_factionStateData"]
            for kind, v, no in _leaves(state["m1"]) if state else ():
                if kind == _QUEST:
                    if not no:
                        add(("q", v["m0"]), ("q", q), MUST)
                elif kind in (_MISSION, _LINE):
                    if not no:
                        add(("m", self._top(v["m0"])), ("q", q), MUST)
                elif kind == _NODE and v["m2"] == _FREE:
                    frees = [x for x in self._frees(nodes.get(v["m1"]))
                             if x != ("q", q)]
                    for a in frees:
                        add(a, ("q", q), PLACE)
                    if not frees:
                        self._untraced.add(q)
                elif not no:
                    self._untraced.add(q)

    def _frees(self, node: dict | None) -> Iterator[tuple[str, int]]:
        """What has to be done until nobody holds a place shut."""
        def once(key: int) -> bool:
            r = self.quests.get(key)
            return r is not None and not r["_isRepeatable"]
        for x in node["_factionBlockadingDataList"] if node else ():
            x = x["m0"]
            if x["m9"] in self.quests and not once(x["m9"]):
                continue
            got = []
            for kind, v, no in _leaves(x["m0"]):
                if kind in (_MISSION, _LINE) and no:
                    got.append(("m", self._top(v["m0"])))
                elif (kind == _QUEST and no or kind == _PLAYED) \
                        and once(v["m0"]):
                    got.append(("q", v["m0"]))
            yield from got or ([("q", x["m9"])] if once(x["m9"]) else ())


def read_quests(load: _Loader, dlc: bool) -> QuestBook:
    """The quests of the base game, or those with the DLC."""
    return _Quests(load, dlc).read()
