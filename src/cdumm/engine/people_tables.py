"""What the game's own files say about its people: who there is, what they
are called, who they are friends with and what their Trust opens in shops.

Qt-free. :func:`load_people` reads it all (about ten seconds the first
time: call it from a worker); ``save_people`` is a save's side of it.

MEASURED ON GAME 2.07.03
------------------------
* A person is an entry of the codex under "People" or "Bosses". A character
  (``characterinfo``) names its entry, and a person can have several: most
  often one to talk to and one to fight. Some have a character with the same
  name and nothing else to tie them.
* Trust (``Friendly`` inside the game) goes with a character, when
  ``_isEnableFriendly`` is set. The game looks at three steps of it: less
  than 50, 50 and more, and exactly 100. Above 100 is the first step again.
* A row of a shop can have a condition, a tree of and, or and not. About 400
  need Trust with somebody, and one in four of those something else too.
* The codex has a text for every level of an entry, and a later one tells
  what happened by then (:attr:`Person.tells`).
* A character can give something once the Trust is 100. Where that is what a
  mission waits for and no shop sells it, the Trust can't be given away
  (:attr:`Character.waits`): the game may only give it when the Trust is
  earned. Where nothing else gives it, the last step can't
  (:attr:`Character.only`).
* Who is met is somebody whose entry is known, the ten whom every game
  starts with among them. Whether an entry may be added early is up to
  ``knowledge_rule``, as in the Journal: of 558 a quest waits for 62, the
  Journal never shows 19, a quest goes by one, and one is read about on a
  paper. No entry of a person teaches anything else, and all are added at
  level 1. 192 people have no entry: only a Trust says that they were met.
* ``npcfriendlyinfo`` lists friends and rivals. Only the DLC has it. All
  other ties are in the texts alone: see ``people_links``.
"""
from __future__ import annotations

import logging
import re
import struct
from collections import Counter
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field, replace
from itertools import pairwise
from typing import Any

from cdumm.engine import journal_tables as J
from cdumm.engine import mod_maker_data as D
from cdumm.engine import people_links as L
from cdumm.engine import table_codec_206 as C
from cdumm.engine.map_tables import _names, _records
from cdumm.engine.mod_maker_data import (
    Catalog,
    LoadCancelled,
    stoppable,
    tidy,
)
from cdumm.engine.people_links import FRIEND, RIVAL, Tie
from cdumm.engine.skill_tree import _Rows, all_read, game_texts, readable
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

__all__ = ["ALL", "ANY", "DLC_TABLES", "KNOWS", "MISSION",
           "MOST", "NOT", "OTHER", "QUEST", "SOME", "TRUST", "Character",
           "Faction", "Need",
           "PeopleBook", "Person", "Ware", "load_people", "read_friends"]

#: the tables of the DLC that are needed besides ``dlc_gate.TABLES``
DLC_TABLES = ("characterinfo", "storeinfo", "knowledgegroupinfo")
#: the Trust the game's two steps begin at
SOME, MOST = 50, 100

# ── conditions ─────────────────────────────────────────────────────────

#: the kinds of :class:`Need`
ANY, ALL, NOT, TRUST, KNOWS, QUEST, MISSION, OTHER = (
    "any", "all", "not", "trust", "knows", "quest", "mission", "other")


@dataclass(frozen=True)
class Need:
    """A condition of the game, or a part of one."""

    kind: str
    #: of ANY, ALL and NOT
    parts: tuple[Need, ...] = ()
    #: the character, the piece of knowledge, the quest or the mission
    key: int = 0
    #: of TRUST: which values fit; of KNOWS: the least level
    low: int = 0
    high: int = 0

    def walk(self) -> Iterator[Need]:
        yield self
        for p in self.parts:
            yield from p.walk()


#: a step of Trust -> the values it goes with; the game has them below 0 too
_STEPS = {-2: (-100, -100), -1: (-99, -50), 0: (-49, SOME - 1),
          1: (SOME, MOST - 1), 2: (MOST, MOST)}


def _bare(x: Any) -> Any:
    while isinstance(x, dict) and x.keys() == {"v"}:
        x = x["v"]
    return x


def _signed(v: int) -> int:
    return v - (1 << 32) if 1 << 31 <= v < 1 << 32 else v


def _trust(v: dict) -> Need:
    """``m1`` is a step, ``m2`` how to compare with it."""
    step = _signed(v["m1"])
    test = {0: step.__eq__, 2: step.__ge__, 3: step.__le__,
            4: step.__lt__, 5: step.__gt__}.get(v["m2"])
    fits = [s for s in _STEPS if test is not None and test(s)]
    if not fits:
        return Need(OTHER)
    return Need(TRUST, key=v["m0"], low=_STEPS[min(fits)][0],
                high=_STEPS[max(fits)][1])


def _need(x: Any) -> Need:
    """A condition as the shops' table holds it."""
    x = _bare(x)
    tag, v = x["tag"], _bare(x.get("value"))
    if tag in (0, 1):
        kind = ANY if tag == 0 else ALL
        flat: list[Need] = []
        for part in (_need(v["m0"]), _need(v["m1"])):
            flat += part.parts if part.kind == kind else [part]
        return Need(kind, tuple(dict.fromkeys(flat)))
    if tag == 2:
        return Need(NOT, (_need(v),))
    if tag != 3:
        return Need(OTHER)
    tag, v = v["tag"], _bare(v.get("value"))
    if tag == 160:
        return _trust(v)
    if tag == 36:
        return Need(KNOWS, key=v["m0"], low=max(1, v["m1"]))
    if tag in (70, 72):
        return Need(QUEST if tag == 70 else MISSION, key=v["m0"])
    return Need(OTHER)


def _conditions(row: Any) -> list[Any]:
    """The conditions of a shop's row."""
    row = _bare(row)
    if not row["flag"]:
        return []
    top = _bare(_bare(row["value"])["m0"])
    if top["tag"] != 1:
        return []
    return [_bare(p["value"])["m0"] for part in _bare(top["value"]).values()
            if isinstance(p := _bare(part), dict) and p.get("tag") == 1
            and "value" in p]


# ── the book ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Character:
    """One character of the game: what a Trust record is about."""

    key: int
    name: str
    #: there is only one of them in the world
    unique: bool = True
    #: Trust is switched on
    trust: bool = True
    #: only the DLC has them
    dlc: bool = False
    #: the Trust they begin with
    start: int = 0
    #: something is given in thanks at 100
    gift: bool = False
    #: what that is, "" when it is one of several things
    gives: str = ""
    #: nothing and nobody else gives it, or some of what it can be
    only: bool = False
    #: the quests that have to be finished first: a mission of theirs waits
    #: for what is given at 100, and nothing else gives that
    waits: tuple[int, ...] = ()
    #: a love story is possible
    love: bool = False
    #: kept with the pets and mounts too
    owned: bool = False
    shop: str = ""
    #: whom they belong to and which parts of the world they are in, for those
    #: that aren't anybody in particular
    where: str = ""
    regions: tuple[str, ...] = ()

    @property
    def place(self) -> str:
        """Both of these in words."""
        region = self.regions[-1] if self.regions else ""
        if len(self.regions) > 1:
            region = tr("save.people.regions_or",
                        first=", ".join(self.regions[:-1]), last=region)
        return ", ".join(filter(None, (self.where, region)))


@dataclass(frozen=True)
class Person:
    """Somebody with a name."""

    #: the number of their entry in the codex; without one, that of their
    #: character with a minus
    key: int
    name: str
    #: what the codex says about them, for each level of their entry
    tells: tuple[str, ...] = ()
    #: the game's name of the picture
    picture: str = ""
    #: what the codex files them under, and the part of the world
    group: str = ""
    region: str = ""
    place: str = ""
    factions: tuple[int, ...] = ()
    #: their characters, the one to talk to first
    who: tuple[int, ...] = ()
    shop: str = ""
    dlc: bool = False
    #: what tells them apart from others with the same name
    mark: str = ""

    @property
    def title(self) -> str:
        return f"{self.name} ({self.mark})" if self.mark else self.name

    def about(self, level: int) -> str:
        """What the codex says of them at a level, the first being 1."""
        return self.tells[min(max(level, 1), len(self.tells)) - 1] \
            if self.tells else ""


@dataclass(frozen=True)
class Faction:
    key: int
    name: str
    #: the game's name of the picture
    picture: str = ""
    #: the person who leads it, 0 when that isn't known
    leader: int = 0
    #: the level of the leader's entry that says so
    told_at: int = 1


@dataclass(frozen=True)
class Ware:
    """Something a shop sells once a condition holds."""

    item: int
    name: str
    shop: int
    shop_name: str
    need: Need
    #: as the DLC's copy of the shop has it
    dlc: bool = False


@dataclass
class PeopleBook:
    """What the game's files say about its people."""

    people: dict[int, Person] = field(default_factory=dict)
    characters: dict[int, Character] = field(default_factory=dict)
    factions: dict[int, Faction] = field(default_factory=dict)
    ties: tuple[Tie, ...] = ()
    #: character -> the wares whose condition names them
    wares: dict[int, tuple[Ware, ...]] = field(default_factory=dict)
    #: the shops the DLC has a copy of
    dlc_shops: frozenset[int] = frozenset()
    #: the names of what conditions ask for
    knows: dict[int, str] = field(default_factory=dict)
    quests: dict[int, str] = field(default_factory=dict)
    missions: dict[int, str] = field(default_factory=dict)
    #: what ``knowledge_rule`` goes by, the same as for the Journal; None
    #: when it couldn't be read
    knowledge: J.JournalBook | None = None
    #: whose entry opens something in a shop
    sellers: frozenset[int] = frozenset()
    #: looks up a character that nobody above is
    more: Callable[[int], Character | None] = lambda _key: None

    def __post_init__(self) -> None:
        #: character -> the person they are
        self.person_of = {c: p.key for p in self.people.values()
                          for c in p.who}

    def character(self, key: int) -> Character | None:
        """A character, also one that isn't anybody in particular."""
        if key not in self.characters and (c := self.more(key)) is not None:
            self.characters[key] = c
        return self.characters.get(key)

    def wares_of(self, key: int, with_dlc: bool
                 ) -> tuple[list[Ware], list[Ware]]:
        """What this character's Trust opens, and what more of it there is
        only with the DLC. With the DLC a shop goes by the DLC's copy."""
        rows = self.wares.get(key, ())
        base = [w for w in rows if not w.dlc]
        new = [w for w in rows if w.dlc]
        if with_dlc:
            return [*(w for w in base if w.shop not in self.dlc_shops),
                    *new], []
        have = {(w.shop, w.item) for w in base}
        return base, [w for w in new if (w.shop, w.item) not in have]


def read_friends(body: bytes) -> list[tuple[int, int, bool]]:
    """The DLC's list of friends and rivals: two characters, and whether
    they are friends. Raises :class:`ValueError` unless every byte is as it
    is known."""
    row = struct.Struct("<IIIBIIB")
    if len(body) % row.size:
        raise ValueError("the list ends in the middle of a row")
    out = []
    for i, (a, b, n, blocked, a2, b2, kind) in enumerate(
            row.iter_unpack(body)):
        if (a, b, n) != (a2, b2, i) or blocked > 1 or kind > 1:
            raise ValueError(f"row {i} is different")
        if not blocked:
            out.append((a, b, kind == 0))
    return out


# ── reading ────────────────────────────────────────────────────────────

#: the codex groups people are under, and those of nameless shopkeepers
_PEOPLE, _BOSSES = 2, 11
_JOBS = frozenset({213, 214, 215})
_EARLY = ("_isUnique", "_isEnableFriendly", "_knowledgeInfo")
_LATE = ("_characterName", "_factionInfo", "_npcInfo", "_mercenaryInfo",
         "_isMarriageable", "_characterRewardDataList", "_uiPortraitPath",
         "_defaultFriendlyValue")
#: rewards: for a full Trust, and the same for the two a quest is about
_GIFTS = (8, 12)
_NOT_OWNED = 255
_ONE_ITEM = re.compile(r"Item\((\w+), ?\d+\)")
#: a drop list there is one of for every state of every piece of equipment:
#: it doesn't say that anything gives it
_ANY_ITEM = re.compile(r"Item\(\d+,\d+,\d+,\d+\);")
#: the region that is the whole world
_WORLD = 1
_NAMED_ITEM = re.compile(r"\bItemKey\((\w+)\)")


class _Loader:
    def __init__(self, catalog: Catalog,
                 cancelled: Callable[[], bool] = lambda: False):
        from cdumm.engine import dlc_gate
        self.catalog = catalog
        self._cancelled = cancelled
        dlc_gate.remember(catalog)
        self.dlc = dlc_gate.folder(catalog.game_dir)
        self.chars = self._rows("characterinfo")
        self.knows = self._rows("knowledgeinfo")
        self.groups = self._rows("knowledgegroupinfo")
        self.factions = self._rows("faction")
        self.keepers = self._rows("npcinfo")
        self.shops = self._rows("storeinfo")
        self.kinds = self._rows("mercenaryinfo")
        self.missions = self._rows("missioninfo")
        self.quests = self._rows("questinfo")
        self.texts = game_texts(catalog, "character.paloc", "knowledge.paloc",
                                "npc.paloc", "quest.paloc", "region.paloc")
        self._go_on()
        if catalog._strings is None:
            catalog._strings = catalog._read_strings()
        self.book = PeopleBook()
        self.regions = self._rows("regioninfo")

    def _go_on(self) -> None:
        if self._cancelled():
            raise LoadCancelled

    def _rows(self, stem: str) -> _Rows:
        self._go_on()
        return _Rows(self.catalog, stem)

    @staticmethod
    def _every(rows: _Rows, fields: Iterable[str]
               ) -> Iterator[tuple[int, dict]]:
        """The base game's records, then those only the DLC has."""
        yield from _records(rows.base, fields)
        if rows.dlc is not None:
            yield from ((k, r) for k, r in _records(rows.dlc, fields)
                        if not rows.base.has(k))

    def _text(self, table: str, v: Any) -> str:
        said = self.texts[table].get((_bare(v) or {}).get("index", 0), "")
        return readable(said, {}, {})

    def _line(self, table: str, v: Any) -> str:
        return " ".join(self._text(table, v).split())

    def run(self) -> PeopleBook:
        for step in (self._entries, self._quest_items, self._people,
                     self._factions, self._places, self._wares, self._ties,
                     self._knowledge):
            self._go_on()
            step()
        self.book.__post_init__()
        self.book.more = self._somebody
        return self.book

    # -- the codex ------------------------------------------------------

    def _entries(self) -> None:
        """Which entries of the codex are people."""
        rows = dict(self._every(self.groups, (
            "_parentKnowledgeGroupInfo", "_knowledgeInfoList",
            "_knowledgeGroupName", "_isShowUI")))

        def up(g: int) -> list[int]:
            out: list[int] = []
            while g in rows and g not in out:
                out.append(g)
                g = rows[g]["_parentKnowledgeGroupInfo"]
            return out
        #: entry -> its group and the groups above that
        self.filed: dict[int, list[int]] = {}
        for g, r in rows.items():
            above = up(g)
            if g not in _JOBS and (_PEOPLE in above or _BOSSES in above):
                for k in r["_knowledgeInfoList"] or ():
                    if k not in L.NOT_PEOPLE:
                        self.filed.setdefault(k, above)
        self.group_names = {
            g: self._line("knowledge.paloc", r["_knowledgeGroupName"])
            if r["_isShowUI"] else "" for g, r in rows.items()}

    def _known(self, key: int) -> tuple[str, tuple[str, ...], str]:
        """The name, the text of every level and the picture of a piece of
        knowledge."""
        r = self.knows.get(key, ("_knowledgeLevelDataList",
                                 "_uiTextureName"))
        if r is None or not r["_knowledgeLevelDataList"]:
            return "", (), ""
        levels = r["_knowledgeLevelDataList"]
        return (self._line("knowledge.paloc", levels[-1]["m10"]),
                tuple(self._text("knowledge.paloc", x["m11"])
                      for x in levels),
                self.catalog._strings.get(r["_uiTextureName"]) or "")

    # -- quests ---------------------------------------------------------

    def _quest_items(self) -> None:
        """Which items a step of a mission waits for, and what gives
        them."""
        conditions = self._rows("conditioninfo")
        #: internal name -> item
        self.items = {e.internal.lower(): e.key
                      for e in reversed(self.catalog.entries(D.ITEMS))}
        asks: dict[int, set[int]] = {}
        for table in filter(None, (conditions.base, conditions.dlc)):
            for key, text in _names(table):
                for w in _NAMED_ITEM.findall(text):
                    if w.lower() in self.items:
                        asks.setdefault(key, set()).add(self.items[w.lower()])
        #: item -> the quests that wait for it
        self.wanted: dict[int, set[int]] = {}
        for _k, r in self._every(self.missions, ("_challengeEventList",
                                                 "_parentQuest")):
            for e in r["_challengeEventList"] or ():
                m = _bare(e["m0"])
                condition = struct.unpack_from("<I", m["m0"], 9)[0]
                for i in (asks.get(condition, set()) | {m["m2"]}) - {0}:
                    self.wanted.setdefault(i, set()).add(r["_parentQuest"])
        self._go_on()
        shops = {e.internal for e in self.catalog.entries(D.SHOPS)}
        self.sold: set[int] = set()
        self.sources = self.catalog.item_sources()
        #: the name of a drop list -> the items in it
        self.drops: dict[str, set[int]] = {}
        for item, names in self.sources.items():
            if names & shops:
                self.sold.add(item)
            for n in names:
                self.drops.setdefault(n, set()).add(item)
        self.lists = {e.key: e.internal
                      for e in reversed(self.catalog.entries(D.LOOT))}

    def _in_list(self, key: int) -> set[int]:
        """The items of a drop list."""
        name = self.lists.get(key, "")
        m = _ONE_ITEM.fullmatch(name)
        return {self.items.get(m[1].lower(), 0)} - {0} if m \
            else self.drops.get(name, set())

    @staticmethod
    def _gifts(r: dict) -> list[int]:
        """The drop lists somebody gives in thanks."""
        return [k for k, _n, kind in (
            struct.unpack_from("<IBB", x)
            for x in _bare(r["_characterRewardDataList"]) or ())
            if kind in _GIFTS]

    def _only(self, gifts: Iterable[int]) -> bool:
        """Whether nothing but these drop lists, which nobody else gives in
        thanks, gives one of the things in them."""
        own = {self.lists.get(k, "") for k in gifts}
        return any(i not in self.sold and all(
            n in own or _ANY_ITEM.fullmatch(n)
            for n in self.sources.get(i, ()))
            for k in gifts for i in self._in_list(k))

    def _waits(self, gifts: Iterable[int]) -> tuple[int, ...]:
        """The quests that need what these drop lists give."""
        for key in gifts:
            items = self._in_list(key)
            # one of many things by chance is nothing a quest counts on
            if len(items) == 1 and (i := min(items)) in self.wanted \
                    and i not in self.sold:
                return tuple(sorted(self.wanted[i]))
        return ()

    # -- people ---------------------------------------------------------

    def _somebody(self, key: int) -> Character | None:
        """A character that isn't anybody in particular, with what there is
        to tell them from others."""
        r = self.chars.get(key, (*_EARLY, *_LATE,
                                 "_characterRegionInfoList"))
        if r is None:
            return None
        faction = self.book.factions.get(r["_factionInfo"])
        rows = [self.regions.get(k, ("_displayRegionName",))
                for k in _bare(r["_characterRegionInfoList"]) or ()
                if k != _WORLD]
        names = dict.fromkeys(filter(None, (
            self._line("region.paloc", x["_displayRegionName"])
            for x in rows if x is not None)))
        return replace(
            self._make(key, r), regions=tuple(names),
            where=faction.name if faction is not None else "")

    def _make(self, key: int, r: dict) -> Character:
        gifts = self._gifts(r)
        things = set().union(*map(self._in_list, gifts))
        kind = _bare(r["_mercenaryInfo"])
        owned = self.kinds.get(kind, ("_useFriendlyGauge",)) \
            if kind != _NOT_OWNED else None
        keeper = self.keepers.get(_bare(r["_npcInfo"]) or 0, ("_shopName",))
        name = self._line("character.paloc", r["_characterName"])
        return Character(
            key, name or tidy(r[""]), bool(r["_isUnique"]),
            bool(r["_isEnableFriendly"]), not self.chars.base.has(key),
            _signed(_bare(r["_defaultFriendlyValue"]) or 0), bool(gifts),
            self.catalog.item_title(min(things)) if len(things) == 1 else "",
            False, self._waits(gifts), bool(r["_isMarriageable"]),
            bool(owned and owned["_useFriendlyGauge"]),
            self._line("npc.paloc", keeper["_shopName"]) if keeper else "")

    def _people(self) -> None:
        by_entry: dict[int, list[int]] = {}
        alone: list[int] = []
        self.rows: dict[int, dict] = {}
        for key, r in self._every(self.chars, _EARLY):
            if r["_knowledgeInfo"] in self.filed:
                by_entry.setdefault(r["_knowledgeInfo"], []).append(key)
            elif r["_isUnique"]:
                alone.append(key)
            else:
                continue
            self.rows[key] = self.chars.get(key, (*_EARLY, *_LATE))
        self._go_on()
        self.made = made = {k: self._make(k, r)
                            for k, r in self.rows.items()}
        people: dict[int, Person] = {}
        for know, above in self.filed.items():
            name, tells, picture = self._known(know)
            if not name:
                continue
            region = next((self.group_names[g] for g, on in pairwise(
                above) if on == _PEOPLE),
                self.group_names.get(_BOSSES, ""))
            # some are only tied to a character by their name
            who = by_entry.get(know) or [
                k for k in alone if made[k].name == name]
            people[know] = self._person(Person(
                know, name, tells, picture, self.group_names[above[0]],
                region, dlc=not self.knows.base.has(know)), who)
        have = {p.name for p in people.values()}
        names = Counter(made[k].name for k in alone)
        for k in alone:
            c = made[k]
            # with Trust and a name of their own; not the many trade managers
            if c.trust and names[c.name] == 1 and c.name not in have \
                    and self.rows[k][""].startswith("N"):
                people[-k] = self._person(Person(-k, c.name, dlc=c.dlc), [k])
        #: a drop list -> the people who give it in thanks
        givers: dict[int, set[int]] = {}
        person = {k: p.key for p in people.values() for k in p.who}
        for k, r in self.rows.items():
            for g in self._gifts(r):
                givers.setdefault(g, set()).add(person.get(k, -k))
        # the crowd isn't asked: there are many of each
        self.book.characters = {k: replace(made[k], only=self._only([
            g for g in self._gifts(self.rows[k]) if len(givers[g]) == 1]))
            for k in person}
        self.book.people = _told_apart(people)

    def _person(self, p: Person, who: list[int]) -> Person:
        who = sorted(who, key=lambda k: (not self.made[k].trust,
                                         self.made[k].dlc, k))
        return replace(
            p, who=tuple(who),
            shop=next((self.made[k].shop for k in who if self.made[k].shop),
                      ""),
            picture=p.picture or next(filter(None, (
                self.catalog._strings.get(
                    _bare(self.rows[k]["_uiPortraitPath"])) for k in who)),
                ""))

    def _factions(self) -> None:
        names, leads = {}, {}
        for key, r in self._every(self.factions, ("_knowledgeInfo",)):
            name, _tells, picture = self._known(r["_knowledgeInfo"])
            if name:
                names[key] = Faction(key, name, picture)
        for f, k in L.LEADERS.items():
            if f in names and k in self.book.people:
                leads.setdefault(k, []).append(f)
                names[f] = replace(names[f], leader=k,
                                   told_at=L.LEADS_LATER.get(f, 1))
        self.book.factions = names
        for k, p in self.book.people.items():
            count = Counter(f for c in p.who if (
                f := self.rows[c]["_factionInfo"]) in names)
            # what somebody leads comes before what a record says
            self.book.people[k] = replace(p, factions=tuple(dict.fromkeys(
                (*leads.get(k, ()), *(f for f, _n in count.most_common())))))

    def _places(self) -> None:
        """Where somebody is, when their own text begins with it."""
        people = self.book.people
        taken = {p.name for p in people.values()} | {
            f.name for f in self.book.factions.values()}
        wide = " ".join({p.region for p in people.values()})
        names = {self._line("region.paloc", r["_displayRegionName"])
                 for _k, r in self._every(self.regions,
                                          ("_displayRegionName",))}
        names = {n for n in names if len(n) > 3 and n not in taken
                 and n not in wide}
        if not names:
            return
        find = re.compile(r"(?<!\w)(" + "|".join(
            map(re.escape, sorted(names, key=len, reverse=True)))
            + r")(?!\w)")
        for k, p in people.items():
            first = re.split(r"(?<=[.!?])\s", p.about(1), maxsplit=1)[0]
            if m := find.search(first):
                people[k] = replace(p, place=m[1])

    # -- shops ----------------------------------------------------------

    def _ordinary(self, item: int) -> bool:
        """Whether an item is there for everybody: nothing that came with a
        preorder, and nothing that isn't known."""
        for lz in (self.catalog.tables["iteminfo"],
                   *(c for c, _h in self.catalog.copies(D.ITEMS))):
            if lz.table.has(item):
                node = lz.table.vanilla_field(
                    lz.table.record(item),
                    lz.field_names().index("_isPreorderItem"))
                return node is not None and not C.to_py(node)
        return False

    def _wares(self) -> None:
        book = self.book
        out: dict[int, dict[Ware, None]] = {}
        sellers: set[int] = set()
        for table, dlc in ((self.shops.base, False), (self.shops.dlc, True)):
            for key, r in _records(table, ("_stockDataList",)) \
                    if table is not None else ():
                for row in r["_stockDataList"] or ():
                    needs = [_need(c) for c in _conditions(row["m15"])]
                    who = {n.key for part in needs for n in part.walk()
                           if n.kind == TRUST}
                    sellers |= {n.key for part in needs for n in part.walk()
                                if n.kind == KNOWS and n.key in book.people}
                    ware = _bare(row["m12"])
                    if not who or not ware["flag"]:
                        continue
                    item = _bare(ware["value"])["m0"]
                    if not self._ordinary(item):
                        continue
                    shop = self.catalog.entry(D.SHOPS, key)
                    w = Ware(item, self.catalog.item_title(item), key,
                             shop.title if shop is not None else tidy(
                                 r[""].removeprefix("Store_")),
                             needs[0] if len(needs) == 1
                             else Need(ALL, tuple(needs)), dlc)
                    for c in who:
                        out.setdefault(c, {})[w] = None
        book.wares = {c: tuple(ws) for c, ws in out.items()}
        book.sellers = frozenset(sellers)
        if self.shops.dlc is not None:
            book.dlc_shops = frozenset(
                r.key for r in self.shops.dlc.records)
        for n in (n for ws in out.values() for w in ws
                  for n in w.need.walk()):
            if n.kind == KNOWS and n.key not in book.knows:
                book.knows[n.key] = self._known(n.key)[0]
            elif n.kind == MISSION:
                book.missions[n.key] = self._title(self.missions, n.key)
            elif n.kind == QUEST:
                book.quests[n.key] = self._title(self.quests, n.key)
        for c in book.characters.values():
            for q in c.waits:
                book.quests[q] = self._title(self.quests, q)

    def _title(self, rows: _Rows, key: int) -> str:
        r = rows.get(key, ("_name#2",))
        return self._line("quest.paloc", r["_name#2"]) if r else ""

    # -- who can be met here --------------------------------------------

    def _knowledge(self) -> None:
        """What the entries of the people are used for."""
        try:
            self.book.knowledge = J.load_knowledge(self.catalog,
                                                   self._cancelled)
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - nobody can be met then
            logger.warning("save people: the knowledge not read: %s: %s",
                           type(e).__name__, e)

    # -- ties -----------------------------------------------------------

    def _ties(self) -> None:
        people = self.book.people
        out = [t for t in L.TIES if t.a in people and t.b in people
               and (not t.told_by or t.told_by in people)]
        have = {frozenset(t[:2]) for t in out if t.kind in (FRIEND, RIVAL)}
        person = {c: p.key for p in people.values() for c in p.who}
        for a, b, friends in self._friends():
            pair = frozenset(person[c] for c in (a, b) if c in person)
            if len(pair) == 2 and pair not in have:
                have.add(pair)
                out.append(Tie(person[a], person[b],
                               FRIEND if friends else RIVAL,
                               "save.people.tie_friend" if friends
                               else "save.people.tie_bad_terms", dlc=True))
        self.book.ties = tuple(out)

    def _friends(self) -> list[tuple[int, int, bool]]:
        if self.dlc is None:
            return []
        from cdumm.engine.runtime_apply import dlc_copy_tables
        try:
            return next((read_friends(body) for name, body, _h in
                         dlc_copy_tables(self.catalog.game_dir,
                                         "npcfriendlyinfo")
                         if name == self.dlc.name.lower()), [])
        except Exception as e:  # noqa: BLE001 - the other ties are there
            logger.info("save people: friends not read: %s: %s",
                        type(e).__name__, e)
            return []


def _told_apart(people: dict[int, Person]) -> dict[int, Person]:
    """The people, those with the same name marked with what they do."""
    same = Counter(p.name for p in people.values())
    marks = {k: p.shop or p.group for k, p in people.items()
             if same[p.name] > 1}
    twice = Counter((people[k].name, m) for k, m in marks.items())
    return {k: p if k not in marks else replace(
        p, mark=marks[k] if marks[k] and twice[p.name, marks[k]] == 1
        else f"{marks[k]} {abs(k)}".strip()) for k, p in people.items()}


def load_people(catalog: Catalog | None,
                cancelled: Callable[[], bool] = lambda: False
                ) -> PeopleBook | None:
    """The people of the catalog's game, read once; None when there is no
    game or its files don't hold them the way it is known. Raises
    :class:`LoadCancelled` soon after ``cancelled`` says so."""
    if catalog is None:
        return None
    try:
        return catalog._people_book
    except AttributeError:
        pass
    book = None
    try:
        with stoppable(cancelled):
            book = _Loader(catalog, cancelled).run()
    except LoadCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - the rest of a save still works
        logger.warning("save people: not read: %s: %s", type(e).__name__, e)
    catalog._people_book = book
    all_read(catalog)
    return book
