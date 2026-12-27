"""What the game's own files say about the world map: where things are, what
knowledge opens a fast travel point or marks an area as found, which of it a
quest waits for, and what belongs to the DLC.

Qt-free. :func:`load_map` reads it all (some seconds: call it from a
worker); ``save_map`` is a save's side of it.

MEASURED ON GAME 2.07.03
------------------------
* Every object on the map is in ``levelgimmicksceneobjectinfo_misc``, a file
  without a header; the DLC has its own. :func:`read_objects` reads one to
  the last byte or refuses it. The same 16-byte id can be two objects of
  different types, so only type and id together say which one it is. Some
  objects are in both files: those are the base game's.
* A fast travel point is open when its knowledge is known. Its object names
  a drop (``MapObject.drop``) of a group of gimmicks, and that drop is one
  piece of knowledge at level 1.
* The regions are painted on a bitmap on the same grid as the map's fog:
  3488 by 3488 pixels of 10 by 10 units.
* A mission step can have knowledge as its goal, and may only look when that
  is learned. So knowledge that is the goal of a step outside the challenges
  is held back until that quest is finished (:class:`Hold`).
* The map names a place, and who holds or blocks it, only when the knowledge
  of that place or faction is there; without it says ???. A place's is
  asked for at level 2, a faction's at level 1. Walking in gives level 2 of
  all the base game's areas that are places on the map, but only level 1 of
  25 of the DLC's.
* The map has an icon called "Unidentified Shop", a small question mark. A
  stage can name the character who keeps a shop there, and the map draws the
  shop's own icon when the knowledge of that character is there at level 1,
  and the question mark when it isn't. That is read from the code of the
  Mac's 2.07.03; the Windows one wasn't looked at. That these are the small
  question marks that players see in towns, villages and outposts is only
  inferred: nobody has compared it with the running game. 516 pieces of
  knowledge are asked for that way. 226 of them, of street traders, market
  stalls and farms, are in groups that the game never shows in its codex,
  and no quest, challenge, shop or drop asks for one of those. The others
  are people with an entry of their own (:class:`Shop`).
"""
from __future__ import annotations

import logging
import re
import struct
from array import array
from bisect import bisect_right
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import accumulate
from pathlib import Path
from typing import Any

from cdumm.engine import table_codec_206 as C
from cdumm.engine.mod_maker_data import (
    TABLE_GROUP,
    Catalog,
    LoadCancelled,
    _pamt_entries,
    go_on,
    stoppable,
    tidy,
)
from cdumm.engine.skill_tree import _Rows, all_read, game_texts
from cdumm.engine.table_values import reader
from cdumm.i18n import tr

logger = logging.getLogger(__name__)

__all__ = ["KINDS", "OLD_SIZE", "SIZE", "TRAVEL", "Area", "Hold", "Kind",
           "Land", "Lore", "MapBook", "MapObject", "Point", "Shop", "load_map",
           "read_objects"]

#: what a step waits for (the first byte of an event of its list) when it is
#: to learn something, as in ``journal_tables``
_LEARN = 50
OBJECTS = "levelgimmicksceneobjectinfo"
#: the tables of the DLC that are needed besides ``dlc_gate.TABLES``
DLC_TABLES = (OBJECTS, "gimmickinfo", "gimmickgroupinfo", "conditioninfo",
              "housingobjectinfo", "faction", "factionnode")

# ── the file with every object ─────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class MapObject:
    """One object of the map."""

    type: int
    uuid: bytes
    x: float
    y: float
    z: float
    gimmick: int
    #: which of its gimmick group's drops it gives
    drop: int
    #: the part of the world it is only there with, 0 when it always is
    part: int = 0
    #: the names of the level it is in and of its own in there, or ""
    level: str = ""
    alias: str = ""


def read_objects(data: bytes) -> list[MapObject]:
    """Every object in a ``.staticinfomisc`` file. Raises
    :class:`ValueError` unless every byte is accounted for."""
    at, end = 0, len(data)
    u32 = struct.Struct("<I").unpack_from
    # 2 ids, 2 placements and a guide position; then the type again, 7
    # numbers (the second is the part of the world), and whether the fog
    # matters
    body = struct.Struct("<16s16s10f10f3f8IB")

    def text() -> str:
        nonlocal at
        size = u32(data, at)[0]
        if size > 512 or at + 4 + size > end:
            raise ValueError(f"a text is too long at {at}")
        at += 4 + size
        return data[at - size:at].decode("utf-8")

    def count(least: int) -> int:
        nonlocal at
        n = u32(data, at)[0]
        at += 4
        if n * least > end - at:
            raise ValueError(f"a list is too long at {at}")
        return n

    out, seen = [], set()
    try:
        for _ in range(count(8)):
            kind = u32(data, at)[0]
            at += 4
            for _ in range(count(body.size)):
                linked = count(20)
                at += 20 * linked
                _prefab, level, alias = text(), text(), text()
                v = body.unpack_from(data, at)
                at += body.size
                if v[25] != kind or v[33] > 1:
                    raise ValueError(f"not an object at {at}")
                for _ in range(count(4)):
                    text()
                if (kind, v[0]) in seen:
                    raise ValueError(f"an object is there twice at {at}")
                seen.add((kind, v[0]))
                out.append(MapObject(kind, v[0], *v[2:5], v[30], v[29],
                                     v[27], level, alias))
    except struct.error as e:
        raise ValueError(f"the data ends early at {at}") from e
    if at != end:
        raise ValueError(f"{end - at} bytes left over")
    return out


# ── the kinds of things ────────────────────────────────────────────────


@dataclass(frozen=True)
class Kind:
    """A kind of thing that can be shown, or a kind of travel point."""

    id: str
    title_key: str
    about_key: str
    #: recommended
    good: bool = False

    @property
    def title(self) -> str:
        return tr(self.title_key)

    @property
    def about(self) -> str:
        return tr(self.about_key)


#: points of interest, shown by a record that the player has been there
KINDS = (
    Kind("chests", "save.map.kind_chests", "save.map.kind_chests_about", True),
    Kind("camps", "save.map.kind_camps", "save.map.kind_camps_about", True),
    Kind("boxes", "save.map.kind_boxes", "save.map.kind_boxes_about"),
    Kind("bells", "save.map.kind_bells", "save.map.kind_bells_about"),
    Kind("games", "save.map.kind_games", "save.map.kind_games_about"),
    Kind("plants", "save.map.kind_plants", "save.map.kind_plants_about"),
    Kind("ores", "save.map.kind_ores", "save.map.kind_ores_about"),
    Kind("ruins", "save.map.kind_ruins", "save.map.kind_ruins_about"),
)
#: fast travel points, opened by their knowledge
TRAVEL = (
    Kind("ground", "save.map.kind_ground", "save.map.kind_ground_about", True),
    Kind("sky", "save.map.kind_sky", "save.map.kind_sky_about"),
    Kind("sea", "save.map.kind_sea", "save.map.kind_sea_about"),
)
_NEXUS = {"AbyssRuins_Field": "ground", "AbyssRuins_AbyssIsland": "sky",
          "AbyssRuins_Field_DLC01": "sea"}
#: fast travel points that are left alone, and why
_LEFT_OUT = {
    "AbyssBridge_AbyssIsland": "save.map.left_out_transmitters",
    "AbyssRuins_AbyssIsland_Quest": "save.map.left_out_cores",
    "AbyssRuins_Housing": "save.map.left_out_house",
    "AbyssRuins_AbyssIsland_BossRush": "save.map.left_out_boss_rush",
    "Adventure_StandStone": "save.map.left_out_cressets",
}
for _same in ("Adventure_StandStone_DLC01", "Puzzle_StandStone",
              "Puzzle_StandStone_DLC01"):
    _LEFT_OUT[_same] = _LEFT_OUT["Adventure_StandStone"]


def _kind(name: str, icon: int, found: int) -> str:
    """Which of :data:`KINDS` a type of object is, or ""."""
    if "StandStone" in name and icon == 3:
        return "ruins"
    if icon != 5:                   # only these are drawn from the record
        return ""
    if found == 3:
        return ("chests" if name in ("TreasureBox", "TreasureBox_Sector")
                else "bells" if name.startswith("Quest_Bell_")
                else "boxes" if name.startswith("Religion_Box")
                else "camps")
    return {1: "games", 2: "plants", 16: "plants", 9: "ores"}.get(found, "")


# ── the map ────────────────────────────────────────────────────────────

#: pixels a side, of the map now and in older saves; the old one begins at
#: pixel (720, 720) of the new one
SIZE, OLD_SIZE, _OLD_AT = 3488, 2048, 720


def pixel(x: float, z: float) -> tuple[float, float]:
    """A place in the world as a pixel of the map, y down."""
    return (x + 23584) / 10, (16416 - z) / 10


class Land:
    """Which region every pixel of the map belongs to."""

    def __init__(self, runs: Iterable[tuple[int, int]], size: int = SIZE):
        #: (colour, how many pixels), line after line
        self.runs = tuple(runs)
        self.size = size
        if sum(n for _c, n in self.runs) != size * size:
            raise ValueError("the regions don't cover the map")
        self._ends: list[int] = []

    def at(self, x: float, y: float) -> int:
        """The colour of a pixel, 0 outside the map."""
        if not (0 <= x < self.size and 0 <= y < self.size):
            return 0
        if not self._ends:
            self._ends = list(accumulate(n for _c, n in self.runs))
        return self.runs[bisect_right(
            self._ends, int(y) * self.size + int(x))][0]

    def mask(self, colours: Collection[int]) -> bytes:
        """The regions with these colours as the fog keeps them: a bit for
        each pixel, the lowest first."""
        out = bytearray(self.size * self.size // 8)
        at = 0
        for colour, n in self.runs:
            end = at + n
            if colour in colours:
                a, b = at >> 3, end >> 3
                if a == b:
                    out[a] |= (1 << n) - 1 << (at & 7)
                else:
                    out[a] |= 0xFF << (at & 7) & 0xFF
                    out[a + 1:b] = b"\xff" * (b - a - 1)
                    if end & 7:
                        out[b] |= (1 << (end & 7)) - 1
            at = end
        return bytes(out)

    def small(self, step: int = 4) -> tuple[int, array]:
        """Every ``step``-th pixel of every ``step``-th line, for a
        picture: how many a side, and their colours."""
        every = array("H")
        for colour, n in self.runs:
            every.extend(array("H", (colour,)) * n)
        out = array("H")
        for y in range(0, self.size, step):
            out.extend(every[y * self.size:(y + 1) * self.size:step])
        return len(range(0, self.size, step)), out


def old_part(mask: bytes) -> bytes:
    """The part of a map of now that an older save has."""
    line, first = SIZE // 8, _OLD_AT // 8
    return b"".join(mask[y * line + first:y * line + first + OLD_SIZE // 8]
                    for y in range(_OLD_AT, _OLD_AT + OLD_SIZE))


# ── the book ───────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Hold:
    """Why a piece of knowledge is held back."""

    #: for the user: "needed by the quest Halted Research"
    why: str
    #: the quest that has to be finished first, None when that doesn't help
    quest: int | None = None
    #: what else is learned with it in the game: once all of that is known,
    #: nothing is missed
    along: frozenset[int] = frozenset()
    #: a quest that needs it and comes again, so it is never finished for
    #: good
    again: int = field(default=0, compare=False)

    @property
    def by_quest(self) -> bool:
        """Whether it is a quest that needs it."""
        return bool(self.again) or self.quest is not None


@dataclass(frozen=True, slots=True)
class Point:
    """Something that can be shown on the map."""

    type: int
    uuid: bytes
    x: float
    y: float
    z: float
    #: which of KINDS it is, "" for a nexus
    kind: str
    dlc: bool = False
    #: how far another of its type has to be to be marked too
    apart: float = 0.0
    #: a nexus: the knowledge that opens it, and which of TRAVEL it is
    know: int = 0
    travel: str = ""
    #: a Cresset: the steps of its challenge that say it is finished, and
    #: the challenge
    steps: tuple[int, ...] = ()
    #: it is in a part of the world that isn't always there, and until it is
    #: the game skips a record without the place the player saw it from
    sometimes: bool = False
    challenge: int = 0

    @property
    def pixel(self) -> tuple[float, float]:
        return pixel(self.x, self.z)


@dataclass(frozen=True)
class Area:
    """A region that can be marked as found."""

    know: int
    #: the level of it that walking in gives
    level: int
    name: str
    colour: int
    dlc: bool = False


@dataclass(frozen=True)
class Lore:
    """The name of a place or of a faction."""

    know: int
    level: int
    name: str
    dlc: bool = False


@dataclass(frozen=True)
class Shop:
    """Somebody who keeps a shop and has no entry in the codex. Until they
    are known the map should show a question mark there."""

    know: int
    dlc: bool = False
    level: int = 1


@dataclass
class MapBook:
    """What the game's files say about the map."""

    points: tuple[Point, ...] = ()
    areas: tuple[Area, ...] = ()
    #: the factions, and the places that aren't areas; empty when they
    #: couldn't be read
    lore: tuple[Lore, ...] = ()
    #: whoever keeps a shop and isn't in the codex; empty when that couldn't
    #: be read
    shops: tuple[Shop, ...] = ()
    #: knowledge -> what it is held back for
    holds: dict[int, tuple[Hold, ...]] = field(default_factory=dict)
    land: Land | None = None
    #: colour -> the region's name
    regions: dict[int, str] = field(default_factory=dict)
    #: the colours of the base game's regions, and of those only the DLC has
    base_colours: frozenset[int] = frozenset()
    dlc_colours: frozenset[int] = frozenset()
    #: (how many, what and why) of the travel points that are left alone
    left_out: tuple[tuple[int, str], ...] = ()
    #: type of a point -> the game's own name for it, and for its picture
    looks: dict[int, tuple[str, str]] = field(default_factory=dict)
    #: the colours of where nobody can go: the sea and beyond the borders
    away: frozenset[int] = frozenset()
    #: knowledge -> the steps of missions that count it with others, as for
    #: 100 caves: one that runs may never count what was put in the save
    counts: dict[int, tuple[int, ...]] = field(default_factory=dict)
    #: number of a place that can be held or freed -> the knowledge of it,
    #: and its name
    nodes: dict[int, tuple[int, str]] = field(default_factory=dict)
    #: knowledge of a place on the map -> the level the map asks for before it
    #: shows the name; areas are places too, and are in here as well
    named: dict[int, int] = field(default_factory=dict)

    def region_at(self, x: float, y: float) -> str:
        """The name of the region at a pixel of the map, or ""."""
        return self.regions.get(self.land.at(x, y), "") \
            if self.land is not None else ""

    def without_dlc(self) -> bytes | None:
        """The map without what only the DLC has, as the fog keeps it."""
        if self.land is None:
            return None
        return self.land.mask(self.base_colours - self.dlc_colours - {0})


def _float(v: Any) -> float:
    return struct.unpack("<f", struct.pack("<I", v))[0] \
        if isinstance(v, int) else float(v)


def _objects(catalog: Catalog, dlc: Path | None) -> list[MapObject] | None:
    """The base game's objects, or a DLC's; None when there is no file."""
    from cdumm.engine.json_patch_handler import _extract_from_paz
    part = "base" if dlc is None else dlc.name.lower()
    name = f"{OBJECTS}_misc.{part}.staticinfomisc"
    for root in catalog._roots if dlc is None else (dlc,):
        for e in _pamt_entries(root, TABLE_GROUP):
            if e.path.rsplit("/", 1)[-1].lower() != name:
                continue
            paz = Path(e.paz_file)
            if not paz.is_file():       # CDUMM's backup may lack it
                paz = catalog._roots[-1] / TABLE_GROUP / paz.name
            return read_objects(bytes(_extract_from_paz(e, str(paz))))
    return None


#: ``_regionType`` of the regions that are painted on a bitmap of their own,
#: with colours that mean something else on the one the map is made of
_NATURE = 8
#: areas of the base game that unlock something for the player's house, but
#: only the DLC's tables say so, and those aren't always there
_FOR_A_HOUSE = ("Knowledge_Node_Cal_CalphadeTrainingField",
                "Knowledge_Varnian_Domain")

#: what the game's own list of icons doesn't say, or says wrongly
_PICTURES = {
    "Quest_Bell_": "cd_icon_map_bell_00", "AbyssRuins_":
    "cd_knowledgeimage_knowledge_abyss_mark",
    "CraftCarpentry": "cd_icon_map_carpentry_00",
    "CraftSewing": "cd_icon_map_sewing_00",
    "ClawMachine": "cd_icon_map_node_sub_dia_minigame",
    "Pinball": "cd_icon_map_node_sub_dia_minigame",
    "CushionBall": "cd_icon_map_node_sub_dia_minigame"}


class _Loader:
    def __init__(self, catalog: Catalog,
                 cancelled: Callable[[], bool] = lambda: False):
        from cdumm.engine import dlc_gate
        self.catalog = catalog
        self._cancelled = cancelled
        dlc_gate.remember(catalog)
        self.dlc = dlc_gate.folder(catalog.game_dir)
        self._group_of: dict[tuple[int, bool], dict] = {}
        self._for_houses: set[int] | None = None
        self.named: dict[int, int] = {}
        self.nodes: dict[int, tuple[int, str]] = {}
        self.types = self._rows(OBJECTS)
        self.gimmicks = self._rows("gimmickinfo")
        self.groups = self._rows("gimmickgroupinfo")
        self.knows = self._rows("knowledgeinfo")
        self.conditions = self._rows("conditioninfo")
        self.missions = self._rows("missioninfo")
        self.quests = self._rows("questinfo")
        self.regions = self._rows("regioninfo")
        need = "quest.paloc", "region.paloc"
        self.texts = game_texts(catalog, *need, "knowledge.paloc")
        if not self.texts["knowledge.paloc"]:   # it gives all or none
            self.texts |= game_texts(catalog, *need)

    def _go_on(self) -> None:
        if self._cancelled():
            raise LoadCancelled

    def _rows(self, stem: str) -> _Rows:
        self._go_on()
        return _Rows(self.catalog, stem)

    def run(self) -> MapBook:
        # a condition can write a name with other capitals than the table
        self.names = {
            name.lower(): key for t in (self.knows.dlc, self.knows.base)
            if t is not None for key, name in _names(t)}
        self._read_goals()
        self._go_on()
        points, left = self._points()
        self._go_on()
        base, dlc = self._colours()
        holds = {k: tuple(self._quest_hold(q) for q in sorted(quests))
                 for k, quests in self.goals.items() if quests}
        areas = self._areas(holds)
        lore = self._lore({a.know for a in areas}, holds)
        return MapBook(
            points, areas, lore, self._shops(holds), holds, self._land(), {
                r["_bitmapColor"]: self._region_name(r)
                for r in reversed(self.painted)}, base, dlc,
            tuple(sorted(((n, tr(k)) for k, n in left.items()), reverse=True)),
            self._looks({p.type for p in points}),
            frozenset(r["_bitmapColor"] for r in self.painted
                      if r["_isNonePlayZone"]),
            {k: tuple(sorted(v)) for k, v in self.counts.items()},
            self.nodes, self.named if lore else {})

    def _looks(self, types: Iterable[int]) -> dict[int, tuple[str, str]]:
        """What the game calls the things on the map, and their pictures.
        Only for show, so what can't be read is left out."""
        icon, small = "_mapIconTextureInfo", "_overAbyssIconTextureInfo"
        word, know = "_tooltipText", "_knowledgeInfo"
        out = {}
        try:
            icons = self._rows("uimaptextureinfo")
            said = game_texts(self.catalog, "ui.paloc")["ui.paloc"]
            if self.catalog._strings is None:
                self.catalog._strings = self.catalog._read_strings()
            for key in types:
                r = self._latest(self.types, key, (icon, small), True)
                row = icons.get(r[icon] or r[small], (
                    word, know, "_uiFilterTextureName"))
                if row is None:
                    continue
                name = said.get(row[word]["index"], "")
                out[key] = " ".join(name.split()) \
                    or self._title(row[know])[0], next(
                    (p for start, p in _PICTURES.items()
                     if r[""].startswith(start)),
                    self.catalog._strings.get(
                        row["_uiFilterTextureName"]) or "")
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - it is only for show
            logger.info("save map: icons not read: %s: %s",
                        type(e).__name__, e)
        return out

    # -- quests ---------------------------------------------------------

    def _knowledge_in(self, text: str) -> set[int]:
        return {self.names[w] for w in re.findall(r"\w+", text.lower())
                if w in self.names}

    def _read_goals(self) -> None:
        """Which knowledge the steps of missions have as their goal."""
        #: condition -> the knowledge it names
        named: dict[int, set[int]] = {}
        #: condition -> the level it names
        level: dict[int, str] = {}
        #: level -> the steps of missions that wait for something in it
        self.level_steps: dict[str, set[int]] = {}
        #: such a step -> what it is a step of
        self.whole: dict[int, int] = {}
        for table in filter(None, (self.conditions.base,
                                   self.conditions.dlc)):
            for key, text in _names(table):
                if got := self._knowledge_in(text):
                    named.setdefault(key, set()).update(got)
                if got := re.search(r"LevelName\((\w+)\)", text):
                    level[key] = got[1].lower()
        #: knowledge -> the quests outside the challenges that wait for it
        self.goals: dict[int, set[int]] = {}
        #: knowledge that a challenge waits for
        self.challenged: set[int] = set()
        #: knowledge -> the steps that count it, by itself or with its group
        self.counts: dict[int, set[int]] = {}
        inside, known = self._counted_groups(), set(self.names.values())
        used = set()
        for table in filter(None, (self.missions.base, self.missions.dlc)):
            for step, r in _records(table, (
                    "_challengeEventList", "_parentQuest",
                    "_parentMissionInfo")):
                for e in r["_challengeEventList"] or ():
                    condition = struct.unpack_from("<I", e["m0"]["m0"], 9)[0]
                    used.add(condition)
                    if condition in level:
                        self.level_steps.setdefault(
                            level[condition], set()).add(step)
                        self.whole[step] = r["_parentMissionInfo"]
                    for k in named.get(condition, ()):
                        if self._quest(r["_parentQuest"])[0].startswith(
                                "Challenge_"):
                            self.challenged.add(k)
                        else:
                            self.goals.setdefault(k, set()).add(
                                r["_parentQuest"])
                    counts = set(inside(e["m0"].get("m6")))
                    if e["m0"]["m0"][0] != _LEARN:
                        counts |= {e["m0"].get("m4")} & known
                    for k in counts:
                        self.counts.setdefault(k, set()).add(step)
        #: knowledge the game asks for somewhere else too
        self.asked = {k for c, ks in named.items() if c not in used
                      for k in ks}

    def _counted_groups(self) -> Callable[[int | None], Iterable[int]]:
        """What gives the knowledge in a group and in those below it."""
        kids: dict[int, set[int]] = {}
        mine: dict[int, set[int]] = {}
        rows = self._rows("knowledgegroupinfo")
        for table in filter(None, (rows.base, rows.dlc)):
            for key, r in _records(table, ("_knowledgeInfoList",
                                           "_childKnowledgeGroupInfoList")):
                mine.setdefault(key, set()).update(r["_knowledgeInfoList"])
                kids.setdefault(key, set()).update(
                    r["_childKnowledgeGroupInfoList"])

        def inside(group: int | None) -> Iterable[int]:
            todo = [group] if group in mine else []
            for g in todo:
                todo += [k for k in kids.get(g, ()) if k not in todo]
            return {k for g in todo for k in mine.get(g, ())}
        return inside

    def _quest(self, key: int) -> tuple[str, str, bool]:
        """A quest's internal name, its title and whether it is repeated."""
        r = self.quests.get(key, ("_name#2", "_isRepeatable"))
        if r is None:
            return "", "", True
        said = self.texts["quest.paloc"].get(r["_name#2"]["index"], "")
        return r[""], " ".join(said.split()) or tidy(
            r[""].removeprefix("Quest_")), bool(r["_isRepeatable"])

    def _quest_hold(self, key: int) -> Hold:
        _name, title, again = self._quest(key)
        return Hold(tr("save.map.why_the_quest", quest=title) if title
                    else tr("save.map.why_a_quest"),
                    None if again else key, again=key if again else 0)

    # -- points ---------------------------------------------------------

    def _points(self) -> tuple[tuple[Point, ...], Counter]:
        base = _objects(self.catalog, None)
        if base is None:
            raise LookupError("no map objects")
        more: list[MapObject] = []
        if self.dlc is not None and self.types.dlc is not None:
            try:
                more = _objects(self.catalog, self.dlc) or []
            except Exception as e:  # noqa: BLE001 - the base game's work
                logger.info("save map: the DLC's objects not read: %s: %s",
                            type(e).__name__, e)
        have = {(o.type, o.uuid) for o in base}
        out: list[Point] = []
        left: Counter = Counter()
        kinds: dict[tuple[int, bool], tuple] = {}
        for o, dlc in (*((o, False) for o in base), *(
                (o, True) for o in more if (o.type, o.uuid) not in have)):
            if (o.type, dlc) not in kinds:
                kinds[o.type, dlc] = self._type(o.type, dlc)
            name, kind, apart = kinds[o.type, dlc]
            if name in _LEFT_OUT:
                left[_LEFT_OUT[name]] += 1
            travel = _NEXUS.get(name, "")
            if not (kind or travel) or not self._listed(o, dlc):
                continue
            know = self._opens(o, dlc) if travel else 0
            if travel and not know:
                continue
            steps = self._steps(o) if kind == "ruins" else ()
            out.append(Point(o.type, o.uuid, o.x, o.y, o.z, kind, dlc, apart,
                             know, travel, steps, kind not in ("", "ruins")
                             and bool(o.part),
                             self.whole[steps[0]] if steps else 0))
        return tuple(out), left

    def _steps(self, o: MapObject) -> tuple[int, ...]:
        """The steps of missions that wait for the level this is in."""
        return tuple(sorted(self.level_steps.get(o.level.lower())
                            or self.level_steps.get(o.alias.lower(), ())))

    def _type(self, key: int, dlc: bool) -> tuple[str, str, float]:
        fields = ("_showIconConditionType", "_discoverType",
                  "_ignoreSameGimmickDiscoverDistance")
        r = self._latest(self.types, key, fields, dlc)
        if r is None:
            return "", "", 0.0
        return r[""], _kind(r[""], r[fields[0]], r[fields[1]]), \
            _float(r[fields[2]])

    @staticmethod
    def _latest(rows: _Rows, key: int, fields: Iterable[str], dlc: bool
                ) -> dict | None:
        """A record as the DLC has it for the DLC's things: its copy also
        fills in what the base game's only has a place for."""
        return dlc and rows._of(rows.dlc, key, fields) \
            or rows.get(key, fields)

    def _group(self, gimmick: int, dlc: bool) -> dict:
        """The group a gimmick is in."""
        if (gimmick, dlc) not in self._group_of:
            g = self._latest(self.gimmicks, gimmick, ("_gimmickGroupInfo",),
                             dlc)
            self._group_of[gimmick, dlc] = g and self._latest(
                self.groups, g["_gimmickGroupInfo"], (
                    "_gimmickAliasDataList", "_levelAliasNameList"), dlc) \
                or {}
        return self._group_of[gimmick, dlc]

    def _listed(self, o: MapObject, dlc: bool) -> bool:
        """Whether the game draws it: one with a name of its own only when
        the group of its gimmick has that name in its list."""
        return not o.alias or any(
            (a["m0"] or b"") in (b"", o.level.encode())
            and a["m1"] == o.alias.encode()
            for a in self._group(o.gimmick, dlc).get(
                "_levelAliasNameList") or ())

    def _opens(self, o: MapObject, dlc: bool) -> int:
        """The knowledge that opens a travel point, 0 when it isn't one at
        level 1."""
        got = [struct.unpack_from("<6I", a["m0"]) for a in self._group(
            o.gimmick, dlc).get("_gimmickAliasDataList") or ()]
        got = [a for a in got if a[0] == o.drop]
        if len(got) != 1 or got[0][4] != 1 \
                or (self.knows.get(got[0][2], ()) if dlc else
                    self.knows._of(self.knows.base, got[0][2], ())) is None:
            return 0
        return got[0][2]

    # -- names ----------------------------------------------------------

    def _title(self, know: int) -> tuple[str, int]:
        """What the game calls a piece of knowledge, and how many levels it
        has."""
        k = self.knows.get(know, ("_knowledgeLevelDataList",))
        levels = k and k["_knowledgeLevelDataList"]
        if not levels:
            return "", 0
        return " ".join(self.texts["knowledge.paloc"].get(
            levels[0]["m10"]["index"], "").split()), len(levels)

    def _lore(self, areas: set[int], holds: dict[int, tuple[Hold, ...]]
              ) -> tuple[Lore, ...]:
        """The names of the factions and of the places that aren't areas,
        none when they can't be read. What is held back goes in ``holds``."""
        try:
            return self._read_lore(areas, holds)
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the rest works without it
            logger.warning("save map: names of places not read: %s: %s",
                           type(e).__name__, e)
            return ()

    def _read_lore(self, areas: set[int], holds: dict[int, tuple[Hold, ...]]
                   ) -> tuple[Lore, ...]:
        if not self.texts["knowledge.paloc"]:   # what has none can't be told
            raise LookupError("no texts")
        factions, nodes = self._rows("faction"), self._rows("factionnode")
        out: dict[int, Lore] = {}

        def add(know: int, level: int, dlc: bool) -> None:
            name, levels = self._title(know)
            if know in out or not levels or not name:
                return
            out[know] = Lore(know, min(level, levels), name,
                             dlc or not self.knows.base.has(know))

        def rows(of: _Rows, *fields: str
                 ) -> Iterator[tuple[int, bool, dict]]:
            return ((k, table is of.dlc, r)
                    for table in filter(None, (of.base, of.dlc))
                    for k, r in _records(table, ("_knowledgeInfo", *fields))
                    if r["_knowledgeInfo"])
        # Also those everybody knows: played saves have them in their list.
        for _k, dlc, r in rows(factions):
            add(r["_knowledgeInfo"], 1, dlc)
        for key, dlc, r in rows(nodes, "_worldPosition"):
            know = r["_knowledgeInfo"]
            name, levels = self._title(know)
            self.nodes.setdefault(key, (know, name))
            x, _y, z = struct.unpack("<3f", r["_worldPosition"])
            row = self.knows.get(know, ("_isDefault",))
            if (x or z) and row and not row["_isDefault"]:
                if name:
                    self.named.setdefault(know, min(2, levels))
                if know not in areas:
                    add(know, 2, dlc)
        self._hold_back(out, holds)
        return tuple(out.values())

    # -- shops ----------------------------------------------------------

    def _shops(self, holds: dict[int, tuple[Hold, ...]]) -> tuple[Shop, ...]:
        """Who keeps a shop and isn't in the codex, none when that can't be
        read. What is held back goes in ``holds``."""
        try:
            out = tuple(self._read_shops())
            self._hold_back((s.know for s in out), holds)
            return out
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the rest works without it
            logger.warning("save map: shops not read: %s: %s",
                           type(e).__name__, e)
            return ()

    def _read_shops(self) -> Iterator[Shop]:
        stages, who = self._rows("stageinfo"), self._rows("characterinfo")
        keepers: dict[int, bool] = {}
        for table in filter(None, (stages.base, stages.dlc)):
            for _k, r in _records(table, ("_sequencerStage",)):
                v = r["_sequencerStage"]
                if v and v.get("flag") and v["value"]["m9"]:
                    keepers.setdefault(v["value"]["m9"], table is stages.dlc)
        shown, seen = self._codex(), set()
        for character, dlc in keepers.items():
            c = who.get(character, ("_knowledgeInfo",))
            know = c["_knowledgeInfo"] if c else 0
            row = self.knows.get(know, ("_isDefault", "_isShowUI")) \
                if know and know not in seen else None
            # The others are people to meet: the People part has them.
            if row and not row["_isDefault"] \
                    and not (row["_isShowUI"] and know in shown):
                seen.add(know)
                yield Shop(know, dlc or not self.knows.base.has(know))

    def _codex(self) -> set[int]:
        """The knowledge in groups that the game shows."""
        groups: dict[int, dict] = {}
        of: dict[int, int] = {}
        rows = self._rows("knowledgegroupinfo")
        for table in filter(None, (rows.base, rows.dlc)):
            for key, r in _records(table, (
                    "_isShowUI", "_parentKnowledgeGroupInfo",
                    "_knowledgeInfoList")):
                groups.setdefault(key, r)
                for k in r["_knowledgeInfoList"]:
                    of.setdefault(k, key)

        def seen(group: int) -> bool:
            path: list[int] = []
            while group in groups and group not in path:
                path.append(group)
                group = groups[group]["_parentKnowledgeGroupInfo"]
            return bool(path) and all(groups[g]["_isShowUI"] for g in path)
        return {k for k, g in of.items() if seen(g)}

    def _hold_back(self, keys: Iterable[int],
                   holds: dict[int, tuple[Hold, ...]]) -> None:
        """Hold back those of these that knowing somebody changes more
        for."""
        unlocks = self._unlocks()
        for know in keys:
            why = (tr("save.map.why_story_known") if know in self.asked
                   else tr("save.map.why_challenge")
                   if know in self.challenged
                   else tr("save.map.why_house") if know in unlocks else "")
            if why:
                holds[know] = (*holds.get(know, ()), Hold(why))

    # -- areas ----------------------------------------------------------

    def _colours(self) -> tuple[frozenset[int], frozenset[int]]:
        fields = ("_bitmapColor", "_knowledgeInfo", "_displayRegionName",
                  "_regionEnterknowledgeInfoList", "_regionType",
                  "_isNonePlayZone")
        base = {k: r for k, r in _records(self.regions.base, fields)}
        dlc = {k: r for k, r in _records(self.regions.dlc, fields)
               if k not in base} if self.regions.dlc is not None else {}
        self.every_region = [r | {"dlc": d} for d, rows in (
            (False, base), (True, dlc)) for r in rows.values()]
        #: those that can be seen on the map; 0 is for all the others
        self.painted = [r for r in self.every_region if r["_bitmapColor"]
                        and r["_regionType"] != _NATURE]
        return tuple(frozenset(r["_bitmapColor"] for r in self.painted
                               if r["dlc"] == d) for d in (False, True))

    def _region_name(self, r: dict) -> str:
        said = self.texts["region.paloc"].get(
            r["_displayRegionName"]["index"], "")
        return " ".join(said.split()) or tidy(r[""].removeprefix("Region_"))

    def _areas(self, holds: dict[int, tuple[Hold, ...]]) -> tuple[Area, ...]:
        """The regions that walking in teaches one thing about: that they
        are there. What is held back goes in ``holds``."""
        unlocks = self._unlocks()
        #: an area -> what else walking in teaches, wherever it is
        along: dict[int, set[int]] = {}
        for r in self.every_region:
            along.setdefault(r["_knowledgeInfo"], set()).update(
                v & 0xFFFFFFFF
                for v in r["_regionEnterknowledgeInfoList"] or ())
        out: dict[int, Area] = {}
        for r in self.every_region:
            know = r["_knowledgeInfo"]
            taught = [(v & 0xFFFFFFFF, v >> 32)
                      for v in r["_regionEnterknowledgeInfoList"] or ()]
            row = self.knows.get(know, ("_isDefault",)) if know else None
            if row is None or row["_isDefault"] or know in out \
                    or know not in dict(taught):
                continue
            out[know] = Area(
                know, dict(taught)[know], self._region_name(r),
                r["_bitmapColor"],
                r["dlc"] or not self.knows.base.has(know))
            more = frozenset(along[know] - {know})
            if more:
                holds[know] = (*holds.get(know, ()), Hold(
                    tr("save.map.why_teaches_more"), along=more))
            why = (tr("save.map.why_story_found") if know in self.asked
                   else tr("save.map.why_challenge")
                   if know in self.challenged
                   else tr("save.map.why_house") if know in unlocks else "")
            if why:
                holds[know] = (*holds.get(know, ()), Hold(why))
        return tuple(out.values())

    def _unlocks(self) -> set[int]:
        """Knowledge that unlocks something for the player's house."""
        if self._for_houses is None:
            rows = _Rows(self.catalog, "housingobjectinfo")
            self._for_houses = {
                self.names.get(n.lower()) for n in _FOR_A_HOUSE} | {
                r["_unlockKnowledgeInfo"]
                for t in filter(None, (rows.base, rows.dlc))
                for _k, r in _records(t, ("_unlockKnowledgeInfo",))}
        return self._for_houses

    # -- the picture ----------------------------------------------------

    def _land(self) -> Land | None:
        try:
            table = _Rows(self.catalog, "bitmapposition").base
            r = next(r for _k, r in _records(table, ("_values",))
                     if r[""] == "Bitmap_Region")
            v = r["_values"]["m1"]["value"]
            two = v["value"]["value"]["m1"]
            if v["tag"] != 1 or v["value"]["tag"] != 0:
                raise ValueError("the regions are kept differently")
            return Land(_both(two["m0"]["m1"], two["m1"]["m1"]))
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the rest works without it
            logger.info("save map: regions not read: %s: %s",
                        type(e).__name__, e)
            return None


def _both(low: list[int], high: list[int]) -> Iterator[tuple[int, int]]:
    """Two run-length lists (a value and how often, in one number) as the
    low and high bytes of one."""
    a, b = (iter([(v & 0xFF, v >> 8) for v in part if v >> 8])
            for part in (low, high))
    (x, left_x), (y, left_y) = next(a, (0, 0)), next(b, (0, 0))
    while left_x and left_y:
        n = min(left_x, left_y)
        yield x | y << 8, n
        left_x, left_y = left_x - n, left_y - n
        if not left_x:
            x, left_x = next(a, (0, 0))
        if not left_y:
            y, left_y = next(b, (0, 0))
    if left_x or left_y:
        raise ValueError("the regions' two halves aren't the same size")


def _names(table: C.Table) -> Iterator[tuple[int, str]]:
    return ((r.key, (r.name or b"").decode("utf-8", "replace"))
            for r in table.records)


def _records(table: C.Table, fields: Iterable[str],
             only: Callable[[int], bool] = lambda _key: True
             ) -> Iterator[tuple[int, dict]]:
    """These fields of every record whose key ``only`` takes; its internal
    name is under ``""``."""
    order, fields = [n for n, _d in table.fields], tuple(fields)
    read = reader(table, [order.index(f) for f in fields])
    for i, rec in enumerate(table.records):
        if not i % 64:
            go_on()
        if not only(rec.key):
            continue
        yield rec.key, {"": (rec.name or b"").decode("utf-8", "replace"),
                        **dict(zip(fields, read(rec)))}


def load_map(catalog: Catalog | None,
             cancelled: Callable[[], bool] = lambda: False
             ) -> MapBook | None:
    """The map of the catalog's game, read once; None when there is no game
    or its files don't hold it the way it is known. Raises
    :class:`LoadCancelled` soon after ``cancelled`` says so."""
    if catalog is None:
        return None
    try:
        return catalog._map_book
    except AttributeError:
        pass
    book = None
    try:
        with stoppable(cancelled):
            book = _Loader(catalog, cancelled).run()
    except LoadCancelled:
        raise
    except Exception as e:  # noqa: BLE001 - the rest of a save still works
        logger.warning("save map: not read: %s: %s", type(e).__name__, e)
    catalog._map_book = book
    all_read(catalog)
    return book
