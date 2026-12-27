"""The skill trees: what the game's tables say about them, which skills a
save holds, and changing those for free.

Qt-free. :func:`load_book` reads the game's tables (a second or two: call
it from a worker). :class:`Skills` is one save's side of it: its changes
live in the save editor's own list of edits, so they are listed, undone,
discarded and saved with everything else there.

HOW THE GAME KEEPS SKILLS (measured on game 2.07.03 and ten saves)
-----------------------------------------------------------------
A node of a tree (``skilltreeinfo``) names a skill, and the skill names a
piece of knowledge (``knowledgeinfo``), whose list of levels says what each
level costs and needs and which other knowledge comes with it. A save has
one block for all of it, ``KnowledgeSaveData``:

* ``_list``: every piece of knowledge the player has, with its level. What
  everyone starts with is only there once it is above level 1.
* ``_skillLearnSaveDataList``: how many Abyss Links went into a skill.
* ``_learnedFollowLearnKnowledge``: what was learned without them, and how:
  25 for what a quest, a challenge or research gave, 7 for what was watched,
  15 for what was found, 20 for what came with one of these. A skill that is
  here has nothing in the list above for its first level, only for those
  bought later. What comes with a skill that was bought isn't here.
* ``_skillPointSaveDataList``: per character, the Abyss Links not spent yet
  and all there ever were. What the skills of a character took and what is
  left always make up that total.

WHAT MAY BE CHANGED
-------------------
Learning costs the player nothing, and too few Abyss Links never stop it. A
level can be learned when the game sells it for Abyss Links and what it needs
is there, and taken back when the save shows it was paid with them.

A first level that has no price is learned the way the game does it when it
gives one: the knowledge and how it came, and no Abyss Links anywhere. The
skills of the elements come from a piece of knowledge that teaches all three
characters at once, so they go together here too. Nothing else in a save is
written for a skill. The game itself gives one the player has already (two quests
give Force Palm, and a save has both finished), so being early costs nobody a
quest or its reward. One place in the game's tables would keep something
from the player when a skill is known early, and is left alone:
:data:`WAITED`, a step of a quest that is over once a skill is learned, so
that skill waits until the step is done.

Another place does no harm: ``questinfo`` has a list of what people passing
by say, and some of their hints ask that a skill (Focus, Double Jump and
others) is NOT known, so they stop once it is. No step of a quest, reward or
stage uses these conditions.

:data:`WORN` is what a character has to wear for a skill to do anything. It
is no part of the skill, so it isn't put in the save; :meth:`Skills.lacks`
says when the save has none.

:data:`HANDED` is what some of the highest levels need and only a quest
gives. No condition, quest or challenge of the game asks for it, so it comes
with those levels.

:data:`RESEARCH` is the same for one level each of Health, Stamina and Spirit,
only that a faction finds it out in the game. That research gives nothing but
the result, and it isn't offered any more once the result is known, nor is
the small quest that belongs to it, which gives nothing at all. So the player
is told, and loses only those two. Where the save has that very research
going on, the place is left as the game leaves it when the result is
collected, or the research could wait for its quest for good.

The skills of the DLC stay as they are: no save was seen with one of them, so
nothing shows how the game keeps them.

All else is left as it is too, and :meth:`Skills.why_not` says why.

The Abyss Links must still add up, so a level is written the way the game
does it when all of its price comes as Abyss Artifacts from the bag, but the
bag keeps them: the price is counted as spent on the skill and added to what
all three characters ever had, and the other two have that many more to
spend. The learner has as many as before. A level the save had already paid
gives its Abyss Links back to its character when it is taken back.

A save in which no skill was learned with Abyss Links can be changed too, as
long as its own list of types (see ``save_file``) says how they are kept.
Where it doesn't, nothing here is changed: no save shows how the game would
add that.

A few levels cost other items too. The save only counts the Abyss Links
(``_usedArtifactCount``), so nothing else has to be written for them; the
items a level did cost in the game don't come back with it.

The state after the changes is always worked out from the save as it was
read and the levels wished for (:meth:`Skills._plan`), so undoing a change
brings back exactly what was there, and the order of the changes makes no
difference.
"""
from __future__ import annotations

import logging
import re
import struct
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from functools import reduce
from typing import Any

from cdumm.engine import save_file as F
from cdumm.engine import table_codec_206 as C
from cdumm.engine.dlc_gate import DLC_1
from cdumm.engine.dlc_gate import name as dlc_name
from cdumm.engine.mod_maker_data import (
    ICON_GROUP,
    BadValue,
    Catalog,
    LoadCancelled,
    _pamt_entries,
    _peek_table,
    go_on,
    text_groups,
    tidy,
)
from cdumm.engine.table_values import reader
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["CARD", "Know", "Left", "Level", "Maxed", "Node", "Points",
           "SkillBook", "Skills", "Tree", "Variant", "load_book"]

#: the first part of a skill's card in the save editor: ``skill/40013``
CARD = "skill/"
LEVEL = "level"
#: the setting of a level that came with "Max all": ``max/0`` for one
#: character, ``max/all`` for everyone. It goes before a LEVEL there may be.
MAX, EVERYONE = "max/", "all"
#: ItemKey of what the game calls an Abyss Artifact in the bag and an Abyss
#: Link once it is a character's to spend
ARTIFACT = 75001
#: SkillPointOwnerType -> (skilltreeinfo key, who), in the game's order
CHARACTERS = {0: (50, "Kliff"), 2: (52, "Damiane"), 1: (51, "Oongka")}
#: the most Abyss Links a save can hold, for one character
MOST_LINKS = 0xFFFF
#: the ways to learn a level (``m5`` of the table's list of them)
GIVEN, WATCHED, FOUND, BOUGHT, LINKED = 0, 1, 2, 3, 5
#: the kinds of node (``m13``) drawn in their own way
CENTRE, STAMINA, HEALTH, SPIRIT, UNSEEN = 6, 7, 8, 9, 20

#: skill -> the step of a quest that waits until it is learned
WAITED = {40001: 4294964257, 1003108: 4294964258}
#: what research finds out and some levels need -> the place that does it
#: (``factionnode``) and the number of that research there
RESEARCH = {1002899: (1000273, 2072003686), 1002915: (1000089, 194893523),
            1002925: (1000010, 337187000)}
#: what only a quest gives, some levels need, and nothing else asks for
HANDED = frozenset((1005741,))
#: skill -> what its character has to wear to use it (a key of i18n), and
#: the ItemKeys of those (the game's conditions 1015540 and 1015541)
WORN = dict.fromkeys((1001015, 1001524),
                     ("save.map.rocket_pack", frozenset((1001435, 1004823))))
#: how a save says a level without a price was learned, by its way, and
#: what came with one of those
_HOW = {GIVEN: 25, WATCHED: 7, FOUND: 15}
_ALONG = 20

_NO_STRING = 3938836851
_NO_WEAPON = 0xFFFFFFFF


# ── the game's side ────────────────────────────────────────────────────


@dataclass(frozen=True)
class Variant:
    """What a skill is with one kind of weapon."""

    weapon: int
    name: str
    text: str
    icon: str


@dataclass(frozen=True)
class Level:
    """One level of a skill."""

    name: str = ""
    text: str = ""
    #: Abyss Links it costs in the game, None when they don't buy it
    cost: int | None = None
    #: other items it costs there too, as "5 × Rough Stone"
    also: tuple[str, ...] = ()
    #: (knowledge, level) that must be there before it can be bought
    needs: tuple[tuple[int, int], ...] = ()
    #: knowledge that comes with it, always at level 1
    links: tuple[int, ...] = ()
    #: the ways to learn it that aren't Abyss Links
    ways: tuple[int, ...] = ()
    #: the knowledge it comes with, for the way LINKED
    comes_with: tuple[int, ...] = ()
    variants: tuple[Variant, ...] = ()

    @property
    def price(self) -> str:
        """What the game asks for it, or ""."""
        return "" if self.cost is None else \
            _and((_links(self.cost), *self.also))


@dataclass(frozen=True)
class Know:
    """A piece of knowledge: a skill, or what comes with one."""

    key: int
    name: str
    icon: str
    #: everyone has level 1 of it from the start
    default: bool
    owner: int
    levels: tuple[Level, ...]

    def at(self, level: int) -> Level:
        """Level ``level``, or the nearest there is."""
        if not self.levels:
            return Level(self.name)
        return self.levels[max(1, min(level, len(self.levels))) - 1]


@dataclass(frozen=True)
class Node:
    """A place in a character's tree."""

    id: int
    know: int
    x: float
    y: float
    #: which branch it is of, or CENTRE, STAMINA, HEALTH, SPIRIT
    kind: int
    #: (node, points on the way) of what it hangs on
    parents: tuple[tuple[int, tuple[tuple[float, float], ...]], ...] = ()
    children: tuple[int, ...] = ()
    #: it comes with the DLC
    dlc: bool = False


@dataclass(frozen=True)
class Weapon:
    """One of the tree's filters."""

    key: int
    #: the game's word for it: ``OneHandSword``
    name: str
    icon: str = ""
    #: the first is what the plain texts are about
    first: bool = False

    @property
    def title(self) -> str:
        return tr(_WEAPONS[self.name][0]) if self.name in _WEAPONS \
            else tidy(self.name)

    @property
    def within(self) -> str:
        """The title as it is within a sentence."""
        return tr(_WEAPONS[self.name][1]) if self.name in _WEAPONS \
            else tidy(self.name).lower()


_DUAL = "save.map.weapon_dual", "save.map.weapon_dual_within"
#: the title, and the same within a sentence
_WEAPONS = {
    "OneHandSword": ("save.map.weapon_sword", "save.map.weapon_sword_within"),
    "TwoHandSword": ("save.map.weapon_two_handed_sword",
                     "save.map.weapon_two_handed_sword_within"),
    "DualWeapon": _DUAL, "DualWeaponRapier": _DUAL,
    "Fist": ("save.map.weapon_unarmed", "save.map.weapon_unarmed_within"),
    "OneHandRapier": ("save.map.weapon_rapier",
                      "save.map.weapon_rapier_within"),
    "TwoHandAxe": ("save.map.weapon_axe", "save.map.weapon_axe_within"),
    "TwoHandHammer": ("save.map.weapon_hammer",
                      "save.map.weapon_hammer_within"),
}


@dataclass(frozen=True)
class Tree:
    """One character's tree."""

    owner: int
    name: str
    nodes: tuple[Node, ...]
    weapons: tuple[Weapon, ...] = ()
    #: what the view starts on, and how near
    focus: tuple[float, float] = (640.0, 390.0)
    zoom: float = 0.75


class SkillBook:
    """What the game's tables say about every tree. ``waited``,
    ``research``, ``handed`` and ``worn`` are as WAITED, RESEARCH, HANDED and
    WORN."""

    def __init__(self, trees: Iterable[Tree], knows: Mapping[int, Know],
                 waited: Mapping[int, int] = WAITED,
                 research: Mapping[int, tuple[int, int]] = RESEARCH,
                 handed: Collection[int] = HANDED,
                 worn: Mapping[int, tuple[str, Collection[int]]] = WORN):
        self.trees = tuple(trees)
        self.knows = dict(knows)
        self.waited, self.research = dict(waited), dict(research)
        self.worn = dict(worn)
        #: what comes with the levels that need it
        self.handed = frozenset(handed) | self.research.keys()
        #: knowledge -> its node and tree. The few skills all characters
        #: share are in more than one tree and are never changed.
        self.nodes: dict[int, tuple[Node, Tree]] = {}
        for t in self.trees:
            for n in t.nodes:
                self.nodes.setdefault(n.know, (n, t))
        #: a skill that only comes with other knowledge -> that knowledge
        self.teachers: dict[int, int] = {}
        for key in self.nodes:
            k = self.knows[key]
            if len(k.levels) == 1 and k.levels[0].cost is None \
                    and not k.default and len(k.levels[0].comes_with) == 1:
                by = self.knows.get(k.levels[0].comes_with[0])
                if by is not None and len(by.levels) == 1 \
                        and key in by.levels[0].links:
                    self.teachers[key] = by.key

    def taught(self, teacher: int) -> list[int]:
        """The skills that come with this knowledge, in the order of the
        characters."""
        return [n.know for t in self.trees for n in t.nodes
                if self.teachers.get(n.know) == teacher]

    def tree(self, owner: int) -> Tree:
        return next(t for t in self.trees if t.owner == owner)

    def name(self, know: int) -> str:
        k = self.knows.get(know)
        return k.name if k is not None \
            else tr("save.map.knowledge_number", number=know)


def _pair(v: Any) -> tuple[float, float]:
    """Two floats the codec gives as one number."""
    return struct.unpack("<ff", struct.pack("<Q", v)) \
        if isinstance(v, int) else (float(v[0]), float(v[1]))


def _know_level(v: int) -> tuple[int, int]:
    return v & 0xFFFFFFFF, v >> 32


#: The skills, the map, the people and the Journal are read one after the
#: other, each when it is first shown. What more than one of them wants is
#: kept from the first on, until the last of them was read.
_BOOKS = ("_skill_book", "_map_book", "_people_book", "_journal_book")
_SHARED = frozenset((
    "conditioninfo", "faction", "factionnode", "gimmickgroupinfo",
    "housingobjectinfo", "knowledgegroupinfo", "knowledgeinfo",
    "missioninfo", "questinfo", "regioninfo", "skill", "storeinfo",
    "uimaptextureinfo", "knowledge.paloc", "quest.paloc", "region.paloc"))


def _shared(catalog: Catalog) -> dict[str, Any]:
    """What was read already and is wanted again."""
    try:
        return catalog._shared_reads
    except AttributeError:
        catalog._shared_reads = {}
        return catalog._shared_reads


def all_read(catalog: Catalog) -> None:
    """Let go of what is shared once every part was read."""
    if all(hasattr(catalog, b) for b in _BOOKS):
        _shared(catalog).clear()


class _Rows:
    """A table's records by key: the base ones first, then those only the
    DLC has. A DLC that can't be read is like one that isn't there."""

    def __init__(self, catalog: Catalog, stem: str):
        held = _shared(catalog)
        if stem in held:
            self.base, self.dlc = held[stem]
            return
        self._read(catalog, stem)
        if stem in _SHARED:
            held[stem] = self.base, self.dlc

    def _read(self, catalog: Catalog, stem: str) -> None:
        def peek(from_dlc: bool) -> C.Table | None:
            go_on()
            return _peek_table(catalog.game_dir, stem, catalog._roots,
                               from_dlc, listed)
        listed = _shared(catalog).setdefault("the archives", {})
        self.base = peek(False)
        if self.base is None:
            raise LookupError(f"no {stem}")
        try:
            self.dlc = peek(True)
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the base game's work without
            logger.info("the DLC's %s not read: %s: %s", stem,
                        type(e).__name__, e)
            self.dlc = None

    def get(self, key: int, fields: Iterable[str]) -> dict | None:
        """These fields of a record, or None when there is none."""
        return self._of(self.base, key, fields) \
            or self._of(self.dlc, key, fields)

    @staticmethod
    def _of(table: C.Table | None, key: int, fields: Iterable[str]
            ) -> dict | None:
        if table is None or not table.has(key):
            return None
        names, fields = [n for n, _d in table.fields], tuple(fields)
        rec = table.record(key)
        return {"": (rec.name or b"").decode("utf-8", "replace"),
                **dict(zip(fields, reader(table, [
                    names.index(f) for f in fields])(rec)))}


# -- texts --------------------------------------------------------------

_KEYS = {
    "mouseL": "save.map.key_mouse_left", "mouseR": "save.map.key_mouse_right",
    "mouseM": "save.map.key_mouse_middle", "mouseX1": "save.map.key_mouse_4",
    "mouseX2": "save.map.key_mouse_5", "lshift": "save.map.key_left_shift",
    "rshift": "save.map.key_right_shift", "ctrl": "save.map.key_ctrl",
    "rctrl": "save.map.key_right_ctrl", "alt": "save.map.key_alt",
    "space": "save.map.key_space", "tab": "save.map.key_tab",
    "caps": "save.map.key_caps_lock", "escape": "save.map.key_escape",
    "enter": "save.map.key_enter",
}
_INPUT = re.compile(
    r'<Input Name="([^"]+)"[^>]*(?<!/)>'
    r'|<KeyboardMouse [^>]*?\bKey="([^"]+)"')


def read_key_names(xml: str) -> dict[str, str]:
    """The game's name of an action -> the keys it is on, as it is set up
    for keyboard and mouse: ``Key_Skill_3`` -> ``Left Shift + Right Mouse
    Button``."""
    out: dict[str, str] = {}
    name = ""
    for m in _INPUT.finditer(xml):
        if m[1]:
            name = m[1]
        elif name and name not in out:
            out[name] = " + ".join(
                tr(_KEYS[k]) if k in _KEYS else k.upper() if len(k) < 4
                else k.capitalize() for k in m[2].split())
    return out


# one of the game's own texts lacks the closing brace
_TOKEN = re.compile(r"\{([^{}]*)\}|\{(\w+(?::\w+)+)")
_TAG = re.compile(r"<[^<>]*>")


def readable(text: str, keys: Mapping[str, str], names: Mapping[str, str]
             ) -> str:
    """A text of the game without its marks. ``{Key:...}`` becomes the key,
    ``{Staticinfo:Knowledge:...}`` the knowledge's name: that with a weapon
    when one follows (``Knowledge_Lunge_I:Fist``), or the word after a
    ``#``."""
    def word(m: re.Match) -> str:
        mark, _, said = (m[1] or m[2]).partition("#")
        kind, _, rest = mark.partition(":")
        if kind == "Key":
            return keys.get(rest) or keys.get(rest.removesuffix("_Start")) \
                or tr("save.map.key_for",
                      action=tidy(rest.removeprefix("Key_")))
        what = rest.partition(":")[2] or mark
        plain = what.partition(":")[0]
        return names.get(what) or said or names.get(plain) \
            or tidy(plain.removeprefix("Knowledge_"))
    text = re.sub(r"<br\s*/?>", "\n", _TOKEN.sub(word, text))
    lines = (" ".join(x.split()) for x in _TAG.sub("", text).split("\n"))
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def game_texts(catalog: Catalog, *tables: str) -> dict[str, dict[int, str]]:
    """The game's texts of these tables (``knowledge.paloc``) by number, in
    the language of the catalog's names or the next one that has them; empty
    without any."""
    from cdumm.engine.paloc_strings_207 import load_group
    held = _shared(catalog)
    if all(t in held for t in tables):
        return {t: held[t] for t in tables}
    for group in text_groups(catalog):
        for root in catalog._roots:
            if not (root / group / "0.pamt").is_file():
                continue
            go_on()
            try:
                got = {name: {int(e.key): e.value for e in t.pf.entries}
                       for t in load_group(root, group)
                       if t.numeric and ((name := t.name.lower()) in tables
                                         or name in _SHARED)}
                if all(t in got for t in tables):
                    held.update((t, x) for t, x in got.items()
                                if t in _SHARED)
                    return {t: got[t] for t in tables}
            except Exception as e:  # noqa: BLE001 - the next one
                logger.info("skill tree: texts of %s not read: %s", group, e)
    return {name: {} for name in tables}


def _key_names(catalog: Catalog) -> dict[str, str]:
    from cdumm.engine.json_patch_handler import _extract_from_paz
    held = _shared(catalog)
    if "keys" in held:
        return held["keys"]
    for root in catalog._roots:
        try:
            for e in _pamt_entries(root, ICON_GROUP):
                if e.path.lower().endswith("ui/inputmap.xml"):
                    held["keys"] = read_key_names(bytes(_extract_from_paz(
                        e)).decode("utf-8-sig", "replace"))
                    return held["keys"]
        except LoadCancelled:
            raise
        except Exception as e:  # noqa: BLE001 - the next one, or no keys
            logger.info("skill tree: keys not read: %s", e)
    return {}


# -- loading ------------------------------------------------------------


class _Loader:
    def __init__(self, catalog: Catalog):
        self.catalog = catalog
        self.trees = _Rows(catalog, "skilltreeinfo")
        self.skills = _Rows(catalog, "skill")
        self.know_rows = _Rows(catalog, "knowledgeinfo")
        self.groups = _Rows(catalog, "knowledgegroupinfo")
        if catalog._strings is None:
            catalog._strings = catalog._read_strings()
        self.strings = catalog._strings
        self.texts = game_texts(catalog, "knowledge.paloc")[
            "knowledge.paloc"]
        self.keys = _key_names(catalog)
        self.knows: dict[int, Know] = {}

    def run(self) -> SkillBook:
        trees = [self._tree(owner, key, name)
                 for owner, (key, name) in CHARACTERS.items()]
        self.names = self._internal_names(
            {w.key: w.name for t in trees for w in t.weapons})
        todo = {n.know for t in trees for n in t.nodes}
        while todo:
            key = todo.pop()
            if key in self.knows:
                continue
            k = self.knows[key] = self._know(key)
            todo |= {x for lv in k.levels
                     for x in (*lv.links, *lv.comes_with,
                               *(n for n, _l in lv.needs))}
        return SkillBook(trees, self.knows)

    def _string(self, number: int | None) -> str:
        return "" if number in (None, 0, _NO_STRING) \
            else self.strings.get(number, "")

    def _text(self, v: dict) -> str:
        return readable(self.texts.get(v["index"], ""), self.keys,
                        self.names) if v["index"] else ""

    def _internal_names(self, weapons: Mapping[int, str]) -> dict[str, str]:
        """The names texts call other knowledge by, also with a weapon."""
        find = re.compile(r"\{Static[iI]nfo:Knowledge:(\w+)").findall
        wanted = {n for t in self.texts.values() for n in find(t)}
        out = {}
        for table in filter(None, (self.know_rows.base, self.know_rows.dlc)):
            names = [n for n, _d in table.fields]
            at = names.index("_knowledgeLevelDataList")
            for rec in table.records:
                name = (rec.name or b"").decode("utf-8", "replace")
                if name in wanted and name not in out:
                    node = table.vanilla_field(rec, at)
                    levels = C.to_py(node) if node is not None else ()
                    if not levels:
                        continue
                    said = {name: levels[0]["m10"]["index"]} | {
                        f"{name}:{weapons[v['m5']]}": v["m0"]["index"]
                        for v in levels[0]["m9"] if v["m5"] in weapons}
                    out |= {k: t for k, i in said.items()
                            if (t := self.texts.get(i)) and "{" not in t}
        return out

    def _tree(self, owner: int, key: int, name: str) -> Tree:
        fields = ("_skillNodeList", "_filterTypeDataList",
                  "_firstFocusPosition", "_firstFocusZoom")
        row = self.trees._of(self.trees.base, key, fields)
        more = self.trees._of(self.trees.dlc, key, fields)
        if row is None:
            raise LookupError(f"no skill tree {key}")
        nodes = {}
        for r, dlc in ((row, False), (more, True)):
            for x in (r or {}).get("_skillNodeList") or ():
                m = x["m0"]
                if m["m0"] in nodes:
                    continue
                skill = self.skills.get(m["m1"], ("_learnKnowledgeInfo",))
                if skill is None or not skill["_learnKnowledgeInfo"]:
                    logger.info("skill tree: node %d has no skill", m["m0"])
                    continue
                if dlc and self.know_rows.get(
                        skill["_learnKnowledgeInfo"], ()) is None:
                    # a DLC table CDUMM doesn't know; the rest is fine
                    logger.info("skill tree: DLC node %d not read", m["m0"])
                    continue
                at = _pair(m["m8"])
                parents = tuple(
                    (p["m0"], tuple(map(_pair, p["m1"])))
                    if isinstance(p, dict)
                    else (p[0], tuple(map(_pair, p[1]))) for p in m["m11"])
                nodes[m["m0"]] = Node(
                    m["m0"], skill["_learnKnowledgeInfo"], *at,
                    UNSEEN if at == (0.0, 0.0) else m["m13"], parents,
                    tuple(m["m12"]), dlc)
        weapons = tuple(
            Weapon(struct.unpack_from("<I", w["m0"])[0],
                   w["m1"].decode("ascii", "replace"),
                   self._string(struct.unpack_from("<I", w["m0"], 8)[0]),
                   i == 0)
            for i, w in enumerate(row["_filterTypeDataList"] or ()))
        zoom = row["_firstFocusZoom"]
        if isinstance(zoom, int):
            zoom = struct.unpack("<f", struct.pack("<I", zoom))[0]
        return Tree(owner, name, tuple(nodes.values()), weapons,
                    _pair(row["_firstFocusPosition"]),
                    zoom if 0.2 <= zoom <= 3 else 0.75)

    def _know(self, key: int) -> Know:
        r = self.know_rows.get(key, (
            "_isDefault", "_uiTextureName", "_knowledgeGroupList",
            "_knowledgeLevelDataList"))
        if r is None:
            raise LookupError(f"no knowledge {key}")
        owner = 3
        for g in r["_knowledgeGroupList"] or ():
            row = self.groups.get(g, ("_skillPointOwnerType",))
            if row is not None and row["_skillPointOwnerType"] in CHARACTERS:
                owner = row["_skillPointOwnerType"]
        levels = r["_knowledgeLevelDataList"] or ()
        if [lv["m0"] for lv in levels] != list(range(1, len(levels) + 1)):
            raise ValueError(f"the levels of knowledge {key} aren't in order")
        got = tuple(self._level(lv) for lv in levels)
        name = next((lv.name for lv in got if lv.name), "") \
            or tidy(r[""].removeprefix("Knowledge_"))
        return Know(key, name, self._string(r["_uiTextureName"]),
                    bool(r["_isDefault"]), owner, got)

    def _level(self, lv: dict) -> Level:
        ways = lv["m7"]
        buy = [w for w in ways if w["m5"] == BOUGHT]
        cost, also, needs = None, [], ()
        if len(buy) == 1:
            items = [struct.unpack("<IQ", b) for b in buy[0]["m1"]]
            links = [n for item, n in items if item == ARTIFACT]
            if len(links) == 1 and not buy[0]["m0"]:
                cost = links[0]
                also = [f"{n} \u00d7 {self.catalog.item_title(item)}"
                        for item, n in items if item != ARTIFACT]
                needs = tuple(map(_know_level, buy[0]["m2"]))
        given = [_know_level(v) for v in lv["m8"]]
        if any(n != 1 for _k, n in given):
            raise ValueError("knowledge comes above level 1")
        return Level(
            self._text(lv["m10"]), self._text(lv["m11"]), cost, tuple(also),
            needs, tuple(k for k, _n in given),
            tuple(w["m5"] for w in ways if w["m5"] != BOUGHT),
            tuple(_know_level(v)[0] for w in ways if w["m5"] == LINKED
                  for v in w["m3"]),
            tuple(Variant(v["m5"], self._text(v["m0"]),
                          self._text(v["m2"]) or self._text(v["m1"]),
                          self._string(v["m3"]))
                  for v in lv["m9"] if v["m5"] != _NO_WEAPON))


def load_book(catalog: Catalog | None) -> SkillBook | None:
    """The trees of the catalog's game, read once; None when there is no
    game or its tables don't hold them the way they are known."""
    if catalog is None:
        return None
    try:
        return catalog._skill_book
    except AttributeError:
        pass
    book = None
    try:
        book = _Loader(catalog).run()
    except Exception as e:  # noqa: BLE001 - the rest of a save still works
        logger.warning("skill tree: not read: %s: %s", type(e).__name__, e)
    catalog._skill_book = book
    all_read(catalog)
    return book


# ── the save's side ────────────────────────────────────────────────────

BLOCK = "KnowledgeSaveData"
_LIST, _SPENT, _POINTS, _FOLLOW = (
    "_list", "_skillLearnSaveDataList", "_skillPointSaveDataList",
    "_learnedFollowLearnKnowledge")
_KNOWN, _PAID, _PURSE = ("KnowledgeElementSaveData",
                         "SkillLearnElementSaveData", "SkillPointSaveData")
_CAME = "FollowLearnElementSaveData"
#: as below, for what is learned without Abyss Links. A save without it can
#: still have the other skills changed.
_CAME_SCHEMA = {_CAME: {"_knowledgeKey": (0, 4), "_learnFromTypeRaw": (0, 1)}}
#: where a save has the research of each place. What is gone is what the
#: game takes out when the result is collected.
_PLACES, _NODES, _NODE = ("FactionSaveData", "_factionNodeElementSaveDataList",
                          "FactionNodeElementSaveData")
_GOING_ON = {"_researchDataKey": (0, 4), "_researchProgress": (0, 4),
             "_isResearchAlreadyStop": (0, 1)}
_PLACE_SCHEMA = {_PLACES: {_NODES: (6, 0)},
                 _NODE: {"_ownerFactionKey": (0, 4), **_GOING_ON}}
#: where a save has the steps of quests, and the state of one that is done
_QUESTS, _STEPS, _DONE = "QuestSaveData", "_missionStateList", 5
#: where a save has the player's items: bags, and what everyone wears
_OWN = frozenset(("InventorySaveData", "EquipmentSaveData",
                  "MercenaryClanSaveData"))
#: (kind, size) of everything that is read or changed
_SCHEMA = {
    BLOCK: {_LIST: (6, 0), _SPENT: (6, 0), _POINTS: (6, 0), _FOLLOW: (6, 0)},
    _KNOWN: {"_key": (0, 4), "_level": (0, 4), "_learnedFieldTime": (0, 8)},
    _PAID: {"_knowledgeKey": (0, 4), "_usedArtifactCount": (0, 8),
            "_skillPointOwnerType": (2, 1)},
    _PURSE: {"_skillPointOwnerType": (2, 1), "_currentSkillPoint": (0, 2),
             "_elapsedSkillPoint": (0, 2)},
}
_TOO_OLD = "save.map.skills_too_old"


@dataclass(frozen=True)
class Points:
    """A character's Abyss Links."""

    left: int
    total: int

    @property
    def spent(self) -> int:
        return self.total - self.left


@dataclass
class _State:
    """The skills of a save as plain numbers."""

    #: knowledge -> (level, when it was learned), in the save's order
    known: dict[int, tuple[int, int]] = field(default_factory=dict)
    #: knowledge -> (Abyss Links spent on it, whose)
    paid: dict[int, tuple[int, int]] = field(default_factory=dict)
    points: dict[int, Points] = field(default_factory=dict)
    #: knowledge learned without them -> how, None when the save has no word
    #: for it
    follow: dict[int, int | None] = field(default_factory=dict)


@dataclass(frozen=True)
class Left:
    """A skill that "Max all" didn't bring to its highest level."""

    know: int
    name: str
    #: why: "story" (WAITED), "research" (RESEARCH, when that wasn't wanted),
    #: "needs", "dlc" or "other"
    kind: str
    why: str


#: what is said of one, and of more
_LEFT = {"story": "save.map.left_story", "research": "save.map.left_research",
         "needs": "save.map.left_needs", "dlc": "save.map.left_dlc"}


@dataclass(frozen=True)
class Maxed:
    """What "Max all" did."""

    raised: int
    left: tuple[Left, ...] = ()
    #: what else has to be said
    more: tuple[str, ...] = ()
    #: how many results of research came with it
    research: int = 0

    @property
    def text(self) -> str:
        """All of it in a few sentences."""
        out = [trn("save.map.max_raised", self.raised) if self.raised
               else tr("save.map.max_nothing"),
               *([trn("save.map.max_research_with_it" if self.raised == 1
                      else "save.map.max_research_with_them", self.research)]
                 if self.research else ()), *self.more]
        for kind in dict.fromkeys(
                x.kind if x.kind in _LEFT else x.why for x in self.left):
            names = list(dict.fromkeys(
                x.name for x in self.left if kind in (x.kind, x.why)))
            out += [tr("save.map.max_left_out", skills=_and(names)),
                    tr(_LEFT[kind], dlc=dlc_name(DLC_1)) if kind == "dlc"
                    else trn(_LEFT[kind], len(names)) if kind in _LEFT
                    else kind]
        return " ".join(out)


def _read_state(block: F.Obj) -> _State:
    out = _State()
    for x in block.list(_LIST):
        key = x.int("_key")
        if key is None or key in out.known:
            raise F.UnknownSave("knowledge without a key or twice")
        out.known[key] = (x.int("_level", 0), x.int("_learnedFieldTime", 0))
    for x in block.list(_SPENT):
        key = x.int("_knowledgeKey")
        if key is None or key in out.paid:
            raise F.UnknownSave("a skill without a key or twice")
        out.paid[key] = (x.int("_usedArtifactCount", 0),
                         x.int("_skillPointOwnerType", 0))
    for x in block.list(_POINTS):
        owner = x.int("_skillPointOwnerType", 0)
        if owner in out.points:
            raise F.UnknownSave("a character's Abyss Links twice")
        out.points[owner] = Points(x.int("_currentSkillPoint", 0),
                                   x.int("_elapsedSkillPoint", 0))
    for x in block.list(_FOLLOW):
        key = x.int("_knowledgeKey")
        if key is None or key in out.follow:
            raise F.UnknownSave("learned knowledge without a key or twice")
        out.follow[key] = x.int("_learnFromTypeRaw", 0) \
            if "_learnFromTypeRaw" in x.type.index else None
    return out


def _check_types(body: F.Body, schema: Mapping = _SCHEMA) -> bool:
    """Whether what is read and written here is stored the way it is known.
    An older save lacks a part, and then nothing can be changed."""
    for name, wanted in schema.items():
        got = [t for t in body.types if t.name == name]
        if len(got) != 1:
            return False
        has = {f.name: (f.kind, f.size) for f in got[0].fields}
        if any(has.get(n) != w for n, w in wanted.items()):
            return False
    return True


def _steps_done(body: F.Body, steps: Collection[int]) -> set[int]:
    """Which of these steps of quests are done. What can't be read isn't."""
    try:
        return {x.int("_key") for b in body.blocks if b.type.name == _QUESTS
                for x in b.list(_STEPS)
                if x.int("_key") in steps and x.int("_state") == _DONE}
    except (F.UnknownSave, LookupError, AttributeError, TypeError) as e:
        logger.info("skill tree: a save's quests not read: %s", e)
        return set()


def _going_on(body: F.Body, research: Mapping[int, tuple[int, int]]
              ) -> dict[int, tuple[int, int]]:
    """The research of these that a place of the save does now, be it
    halted or waiting for the player to collect the result: what it finds out
    -> the block and the row of the place."""
    if not _check_types(body, _PLACE_SCHEMA):
        return {}                       # an older save, from before research
    of = {place: know for know, place in research.items()}
    return {of[at]: (i, n) for i, b in enumerate(body.blocks)
            if b.type.name == _PLACES for n, x in enumerate(b.list(_NODES))
            if (at := (x.int("_ownerFactionKey"),
                       x.int("_researchDataKey"))) in of}


def _things(body: F.Body, wanted: Collection[int]) -> set[int]:
    """Which of these items the player has, in a bag or worn by anyone. A
    shop's don't count."""
    try:
        return {x.int("_itemKey") for b in body.blocks
                if b.type.name in _OWN for x in b.walk()
                if x.type.name == "ItemSaveData"
                and x.int("_itemKey") in wanted}
    except (F.UnknownSave, LookupError, AttributeError, TypeError) as e:
        logger.info("skill tree: a save's items not read: %s", e)
        return set()


class Skills:
    """The skills of an open save, with the changes in them. ``edits`` is
    the save editor's own (``(card, setting) -> value``); only the skill
    cards in it are read and changed here."""

    def __init__(self, body: F.Body, book: SkillBook,
                 edits: dict[tuple[str, str], int]):
        self.book = book
        self._edits = edits
        self._was = _State()
        #: the save says how skills learned without Abyss Links are kept
        self._can_come = _check_types(body, _CAME_SCHEMA)
        #: the skills a step of a quest still waits for
        done = _steps_done(body, book.waited.values())
        self._waiting = {k for k, step in book.waited.items()
                         if step not in done}
        #: the research that is going on, by what it finds out
        self._places = _going_on(body, book.research)
        has = _things(body, {i for _n, keys in book.worn.values()
                             for i in keys})
        #: skill -> what has to be worn for it, when the save has none
        self._bare = {k: what for k, (what, keys) in book.worn.items()
                      if has.isdisjoint(keys)}
        #: knowledge -> the level the Abyss Links started from
        self._floor: dict[int, int] = {}
        #: the characters whose skills can't be changed
        self._shut: set[int] = set()
        self._lacked: dict[tuple[int, int], list[tuple[int, int]]] | None = \
            None
        #: the changes the last plan was made for, and the plan
        self._planned: tuple[tuple, _State] | None = None
        self._note = ""
        blocks = [b for b in body.blocks if b.type.name == BLOCK]
        if len(blocks) != 1:
            self.note = _TOO_OLD
            return
        try:
            if not _check_types(body):
                self._was = _State(
                    {x.int("_key"): (x.int("_level", 0), 0)
                     for x in blocks[0].list(_LIST)})
                self.note = _TOO_OLD
                return
            self._was = _read_state(blocks[0])
        except (F.UnknownSave, LookupError, AttributeError, TypeError) as e:
            logger.info("skill tree: a save's skills not read: %s", e)
            self.note = "save.map.skills_unknown_way"
            return
        if not self._was.points:
            self.note = _TOO_OLD
            return
        self._look_over()

    @property
    def note(self) -> str:
        """Why nothing can be changed, or ""."""
        return self._note and tr(self._note)

    @note.setter
    def note(self, key: str) -> None:
        self._note = key

    def _look_over(self) -> None:
        was = self._was
        for tree in self.book.trees:
            mine = {k: n for k, (n, o) in was.paid.items() if o == tree.owner}
            points = was.points.get(tree.owner)
            if points is None or points.left > points.total \
                    or sum(mine.values()) != points.spent \
                    or any(k not in self.book.nodes
                           or self.book.nodes[k][1] is not tree
                           for k in mine):
                self._shut.add(tree.owner)
        if any(o not in CHARACTERS for _n, o in was.paid.values()):
            self.note = "save.map.skills_unknown_way"
        for key, (node, _tree) in self.book.nodes.items():
            if node.kind != UNSEEN:
                floor = self._find_floor(key)
                if floor is not None:
                    self._floor[key] = floor

    def _find_floor(self, key: int) -> int | None:
        """The level the skill had before any Abyss Links, or None when the
        save doesn't show it."""
        k = self.book.knows[key]
        level = self.was_level(key)
        paid = self._was.paid.get(key)
        if level > len(k.levels):
            return None
        if paid is None:
            return level if level < 2 else None
        for floor in (0, 1):
            costs = [lv.cost for lv in k.levels[floor:level]]
            if floor < level and None not in costs \
                    and sum(costs) == paid[0] and not (k.default
                                                       and not floor):
                return floor
        return None

    # -- reading --------------------------------------------------------

    def _wanted(self) -> dict[int, int]:
        """The levels wished for, of the skills that have changes."""
        return self._of(self._edits)

    def was_level(self, know: int) -> int:
        """The level in the save as it was read."""
        got = self._was.known.get(know)
        k = self.book.knows.get(know)
        return max(got[0] if got else 0,
                   1 if k is not None and k.default else 0)

    def level(self, know: int) -> int:
        """The level with the changes, 0 when it isn't learned. Knowledge
        that comes with a skill has one too."""
        return self._level_in(self._plan().known, know)

    def levels(self) -> dict[int, int]:
        """:meth:`level` of everything in the book, at one go."""
        known = self._plan().known
        return {k: self._level_in(known, k) for k in self.book.knows}

    def _level_in(self, known: Mapping[int, tuple[int, int]], know: int
                  ) -> int:
        got = known.get(know)
        k = self.book.knows.get(know)
        return max(got[0] if got else 0,
                   1 if k is not None and k.default else 0)

    def points(self, owner: int) -> Points | None:
        """A character's Abyss Links with the changes, None when the save
        doesn't say."""
        return self._plan().points.get(owner)

    def changed(self, owner: int | None = None) -> set[int]:
        """The skills with changes, of one character or all."""
        return {k for key, to in self._wanted().items()
                if to != self.was_level(key)
                for k in ([key] if key in self.book.nodes
                          else self.book.taught(key))
                if owner is None or self.book.nodes[k][1].owner == owner}

    def shut(self, owner: int) -> str:
        """Why none of a character's skills can be changed, or ""."""
        return self.note or (
            tr("save.map.links_dont_add_up", name=self.book.tree(owner).name)
            if owner in self._shut else "")

    # -- the state with the changes -------------------------------------

    def _plan(self, wanted: Mapping[int, int] | None = None) -> _State:
        """The save's state with the skills at the ``wanted`` levels, by
        default those of the changes. It isn't checked here."""
        wanted = self._wanted() if wanted is None else wanted
        asked = tuple(wanted.items())
        if self._planned is None or self._planned[0] != asked:
            self._planned = asked, self._work_out(wanted)
        return self._planned[1]

    def _work_out(self, wanted: Mapping[int, int]) -> _State:
        was = self._was
        out = _State(dict(was.known), dict(was.paid), dict(was.points),
                     dict(was.follow))
        # later than all there is, so that what a skill brings can be told
        # from what was there before it
        now = min(max((t for _l, t in was.known.values()), default=0) + 1,
                  (1 << 64) - 1)

        def bring(x: int, how: int | None) -> None:
            """What comes along with a level, when it isn't there yet."""
            if x not in out.known:
                out.known[x] = was.known.get(x, (1, now))
                if x in was.follow or (how is not None and self._can_come):
                    out.follow[x] = was.follow.get(x, how)

        for key, to in sorted(wanted.items(), key=lambda kv: (
                # what is given up first, and never as it was clicked
                kv[1] > self.was_level(kv[0]), kv[0])):
            k, level = self.book.knows[key], self.was_level(key)
            if to == level:
                continue
            # what teaches the skills of the elements is nobody's
            owner = self.book.nodes[key][1].owner \
                if key in self.book.nodes else None
            low, high = min(level, to), max(level, to)
            moved = sum(lv.cost or 0 for lv in k.levels[low:high])
            if to < level:
                moved = -moved
            paid = out.paid.pop(key, (0, owner))[0] + moved
            if paid:
                out.paid[key] = (paid, owner)
            for who, p in out.points.items() if moved else ():
                if to > level:          # as if paid from the bag
                    out.points[who] = Points(
                        p.left + (0 if who == owner else moved),
                        p.total + moved)
                elif who == owner:
                    out.points[who] = Points(p.left - moved, p.total)
            mine = was.known.get(key)
            if to > (1 if k.default else 0):
                out.known[key] = (to, mine[1] if mine else now)
                if not low and self._is_free(k):
                    out.follow.setdefault(key, _HOW[k.levels[0].ways[0]])
            else:
                out.known.pop(key, None)
                out.follow.pop(key, None)
            for n in range(low + 1, high + 1):
                if to > level:
                    for x, _at in k.levels[n - 1].needs:
                        if x in self.book.handed:
                            bring(x, _HOW[GIVEN])
                for x in k.levels[n - 1].links:
                    if self.book.knows[x].default:
                        continue
                    if to > level:
                        bring(x, _ALONG if key in out.follow else None)
                    elif self._came_with(x, k, n):
                        out.known.pop(x, None)
                        out.follow.pop(x, None)
        # keep the save's order for what was there before
        for name in ("known", "paid", "follow"):
            old, new = getattr(was, name), getattr(out, name)
            setattr(out, name, {k: new[k] for k in (
                *(k for k in old if k in new),
                *(k for k in new if k not in old))})
        return out

    @staticmethod
    def _is_free(k: Know) -> bool:
        """Whether the first level has no price, and is known the way the
        game writes it when it gives one."""
        first = k.levels[0] if k.levels else Level()
        return first.cost is None and not k.default and bool(first.ways) \
            and first.ways[0] in _HOW

    def _came_with(self, link: int, k: Know, n: int) -> bool:
        """Whether this knowledge is there because of level ``n`` of a
        skill, and not learned on its own before it or from the story."""
        known, follow = self._was.known, self._was.follow
        if link not in known:
            return False
        if link in follow and (follow[link] != _ALONG or any(
                link in lv.links for key in known.keys() & self.book.knows
                if key != k.key for lv in self.book.knows[key].levels[
                    :known[key][0]])):
            return False
        # the level can't have been learned before the skill, nor before
        # anything the levels up to it brought
        there = (k.key, *(x for lv in k.levels[:n] for x in lv.links))
        return known[link][1] >= max(known[x][1] for x in there if x in known)

    def may_lose(self, know: int, to: int) -> list[tuple[int, int]]:
        """(level, knowledge) that goes when a skill is taken back to level
        ``to``, though it may have been learned on its own: the game has a
        way for that, and the save doesn't show which it was."""
        k, known, out = self.book.knows[know], self._was.known, []
        for n in range(to + 1, self.was_level(know) + 1):
            links = k.levels[n - 1].links
            for x in links:
                if {WATCHED, FOUND} & set(self.book.knows[x].at(1).ways) \
                        and not self.book.knows[x].default \
                        and self._came_with(x, k, n) \
                        and not any(y in known and known[y][1] == known[x][1]
                                    for y in links if y != x):
                    out.append((n, x))
        return out

    def comes_with(self, know: int, level: int) -> list[int]:
        """What only the game's story gives, and comes along here when a
        skill is brought to ``level``."""
        k = self.book.knows[know]
        return sorted({x for lv in k.levels[self.was_level(know):level]
                       for x, _n in lv.needs if x in self.book.handed
                       and x not in self._was.known})

    def was_taught(self, know: int) -> bool:
        """Whether the save has a skill the game teaches without Abyss
        Links, and may not teach a second time."""
        return self._floor.get(know, 0) > 0 and (
            know in self.book.teachers
            or self._is_free(self.book.knows[know]))

    def used_up(self, know: int, to: int) -> list[str]:
        """The other items the levels of the save cost that go when a skill
        is taken back to level ``to``: they don't come back."""
        return [x for lv in self.book.knows[know].levels[
            to:self.was_level(know)] for x in lv.also]

    def gives(self, know: int) -> list[str]:
        """Who gets as many Abyss Links as a level of this skill costs when
        it is learned."""
        owner = self.book.nodes[know][1].owner
        return [name for who, (_key, name) in CHARACTERS.items()
                if who != owner and who in self._was.points]

    def _unmet(self, known: Mapping[int, tuple[int, int]]
               ) -> dict[tuple[int, int], list[tuple[int, int]]]:
        """(skill, level) paid with Abyss Links -> what it needs that isn't
        there."""
        out = {}
        for key, (node, _tree) in self.book.nodes.items():
            if node.kind == UNSEEN:
                continue
            for n in range(self._floor.get(key, 0) + 1,
                           self._level_in(known, key) + 1):
                lv = self.book.knows[key].at(n)
                miss = [(x, at) for x, at in lv.needs
                        if self._level_in(known, x) < at]
                if lv.cost is not None and miss:
                    out[key, n] = miss
        return out

    def _new_unmet(self, state: _State
                   ) -> dict[tuple[int, int], list[tuple[int, int]]]:
        """:meth:`_unmet` without what the save already lacked."""
        if self._lacked is None:
            self._lacked = self._unmet(self._was.known)
        before, out = self._lacked, {}
        for at, miss in self._unmet(state.known).items():
            new = [x for x in miss if x not in before.get(at, ())]
            if new:
                out[at] = new
        return out

    # -- what may be done -----------------------------------------------

    def lock(self, know: int) -> str:
        """Why nothing about a skill can be changed, or ""."""
        node, tree = self.book.nodes[know]
        k = self.book.knows[know]
        if self.note:
            return self.note
        if node.dlc:
            return tr("save.map.skill_of_dlc", dlc=dlc_name(DLC_1))
        if tree.owner in self._shut:
            return self.shut(tree.owner)
        if node.kind == UNSEEN or k.owner != tree.owner:
            return tr("save.map.skill_from_game")
        if know not in self._floor:
            return tr("save.map.skill_links_dont_match")
        return ""

    def why_not(self, know: int, to: int) -> str:
        """Why a skill can't be brought to level ``to``, or ""."""
        why = self.lock(know)
        if why:
            return why
        k, tree = self.book.knows[know], self.book.nodes[know][1]
        now, was = self.level(know), self.was_level(know)
        if to == now:
            return ""
        if to > len(k.levels):
            return tr("save.map.skill_at_highest")
        if to < self._floor[know] and (to or not self.was_taught(know)):
            return tr("save.map.skill_from_start", name=tree.name) \
                if k.default \
                else tr("save.map.skill_without_links") \
                if self._floor[know] else tr("save.map.skill_not_yet")
        if to < 0:
            return tr("save.map.skill_not_yet")
        for n in range(min(to, was) + 1, max(to, was) + 1):
            why = self._why_not_level(k, n)
            if why:
                return why
        state = self._plan({**self._wanted(), **self._asks(know, to)})
        if self._level_in(state.known, know) != to:
            return tr("save.map.skill_unknown_way")
        for (key, n), miss in self._new_unmet(state).items():
            if key == know:
                return tr("save.map.skill_needs_first",
                          skill=self._called(know, n),
                          missing=self._names(miss))
            return tr("save.map.skill_needed_by", skill=self._called(key, n),
                      missing=self._names(miss))
        why = self._too_many(state)
        if why:
            return why
        if self._was.paid and not state.paid:
            return tr("save.map.skill_last_with_links")
        return ""

    def _why_not_level(self, k: Know, n: int) -> str:
        if k.levels[n - 1].cost is not None:
            return ""
        if k.key in self._waiting:
            return tr("save.map.skill_story_waits")
        if k.key not in self.book.teachers and not self._is_free(k):
            return tr("save.map.skill_from_game")
        if not self._can_come:
            return tr("save.map.skill_way_not_shown")
        return ""

    def _asks(self, know: int, to: int) -> dict[int, int]:
        """What has to be at which level for a skill to be at ``to``: the
        skill itself, or the knowledge that teaches it."""
        return {self.book.teachers.get(know, know): to}

    def _called(self, know: int, level: int) -> str:
        k = self.book.knows[know]
        name = k.at(level).name or k.name
        return tr("save.map.skill_level", skill=name, level=level) \
            if len(k.levels) > 1 else name

    def _names(self, needs: list[tuple[int, int]]) -> str:
        return _and(dict.fromkeys(self._called(*x) for x in needs))

    def needs(self, know: int, level: int) -> list[tuple[str, bool]]:
        """What a level needs, and whether it is there."""
        known = self._plan().known
        lv = self.book.knows[know].at(level)
        along = self.comes_with(know, level)
        return [(self._called(x, n), self._level_in(known, x) >= n)
                for x, n in lv.needs if x not in along]

    # -- research -------------------------------------------------------

    def _new_research(self, wanted: Mapping[int, int]) -> list[int]:
        """The results of research that come with these levels besides the
        changes there are."""
        known = self._plan().known
        then = self._work_out({**self._wanted(), **wanted}).known
        return sorted(k for k in self.book.research
                      if k in then and k not in known)

    def research_for(self, know: int, to: int) -> list[int]:
        """The results of research that come along when a skill is brought
        to level ``to``: the player should know before."""
        return self._new_research(self._asks(know, to))

    def research_for_max(self, owner: int | None = None) -> list[int]:
        """The same for :meth:`max_all`."""
        return self._new_research(self._most(owner)[0])

    def waiting_levels(self, results: Collection[int],
                       owner: int | None = None) -> list[tuple[str, int]]:
        """(skill, level) that these results of research are for, of one
        character or of all."""
        return sorted({(k.name, n) for t in self.book.trees
                       if owner in (None, t.owner) for node in t.nodes
                       for k in (self.book.knows[node.know],)
                       for n, lv in enumerate(k.levels, 1)
                       if any(x in results for x, _at in lv.needs)})

    def goes_on(self, results: Iterable[int]) -> list[str]:
        """The names of those of these that a faction works on now, or that
        wait to be collected."""
        return [self.book.name(x) for x in results if x in self._places]

    def _finished(self, state: _State) -> list[tuple[int, int]]:
        """The places whose research is over with this state."""
        return sorted(at for k, at in self._places.items()
                      if k in state.known and k not in self._was.known)

    def learned_with(self, know: int) -> list[int]:
        """The other skills that come and go together with one."""
        by = self.book.teachers.get(know)
        return [x for x in self.book.taught(by) if x != know] \
            if by is not None else []

    def also_learn(self, owner: int) -> list[str]:
        """The other characters who learn something when every skill of
        one is learned."""
        got = {self.book.nodes[x][1].owner
               for n in self.book.tree(owner).nodes
               if n.know in self.book.teachers and not self.level(n.know)
               and not self.why_not(n.know, 1)
               for x in self.learned_with(n.know)}
        return [name for o, (_key, name) in CHARACTERS.items()
                if o in got - {owner}]

    def lacks(self, knows: Iterable[int]) -> str:
        """What has to be worn to use these skills, when the save has none
        of it, or ""."""
        out, knows = [], list(dict.fromkeys(knows))
        for what in dict.fromkeys(self._bare.values()):
            mine = [k for k in knows if self._bare.get(k) == what
                    and k in self.book.nodes]
            for who in dict.fromkeys(self.book.nodes[k][1].name
                                     for k in mine):
                names = dict.fromkeys(
                    self.book.name(k) for k in mine
                    if self.book.nodes[k][1].name == who)
                out.append(tr("save.map.skill_has_to_wear", name=who,
                              thing=tr(what), skills=_and(names)))
        return " ".join(out)

    def can_learn(self) -> set[int]:
        """The skills whose next level can be learned right now."""
        known = self.levels()
        return {k for k, (n, _t) in self.book.nodes.items()
                if n.kind != UNSEEN and known[k] < len(
                    self.book.knows[k].levels)
                and not self.why_not(k, known[k] + 1)}

    # -- changing -------------------------------------------------------

    def set_level(self, know: int, to: int) -> None:
        """Learn a skill, or take levels of it back. Raises
        :class:`BadValue` with the reason when that can't be done."""
        why = self.why_not(know, to)
        if why:
            raise BadValue(why)
        self._put(know, to)

    def _put(self, know: int, to: int) -> None:
        for key, n in self._asks(know, to).items():
            card = f"{CARD}{key}"
            self._drop_max(card)
            if n == self.was_level(key):
                self._edits.pop((card, LEVEL), None)
            else:
                self._edits[card, LEVEL] = n

    def _drop_max(self, card: str = "", name: str = "") -> bool:
        """Take off the level "Max all" gave a card, or all of one go at it.
        Whether there was any comes back."""
        gone = [at for at in self._edits if at[0].startswith(CARD)
                and at[1].startswith(MAX) and card in ("", at[0])
                and name in ("", at[1])]
        for at in gone:
            del self._edits[at]
        return bool(gone)

    def _most(self, owner: int | None, research: bool = True
              ) -> tuple[dict[int, int], list[int]]:
        """The levels :meth:`max_all` gives, and the skills it goes
        through."""
        trees = [t for t in self.book.trees if owner in (None, t.owner)]
        shut = [self.shut(t.owner) for t in trees]
        if all(shut):
            raise BadValue(shut[0])
        nodes = [n.know for t in trees for n in t.nodes if n.kind != UNSEEN]
        can = [k for k in nodes if not self.lock(k)]
        have = self.levels()
        got: dict[int, int] = {}
        moved = True
        while moved:
            moved = False
            for know in can:
                k = self.book.knows[know]
                while have[know] < len(k.levels) \
                        and self._next_is_open(k, have, research):
                    n = have[know] + 1
                    for key, to in self._asks(know, n).items():
                        got[key] = have[key] = to
                        for x in self.book.knows[key].levels[to - 1].links:
                            have[x] = max(have[x], 1)
                    have[know], moved = n, True
        return got, nodes

    def max_all(self, owner: int | None = None, research: bool = True
                ) -> Maxed:
        """Bring every skill of a character, or of everyone, to its highest
        level, each after what it needs. ``research`` says whether what only
        research finds out comes along; else the levels that need it are left
        out. It is one line in the list of changes, and undoing that brings
        back the levels from before. Raises :class:`BadValue` when nothing
        can be changed at all."""
        got, nodes = self._most(owner, research)
        was, new = self.levels(), self._new_research(got)
        why = self._too_many(self._plan({**self._wanted(), **got}))
        if why:
            raise BadValue(why)
        for key, to in got.items():
            card = f"{CARD}{key}"
            self._drop_max(card)
            self._edits[card, f"{MAX}{EVERYONE if owner is None else owner}"
                        ] = to
        now = self.levels()
        too = _each_learns([k for k in self.book.nodes if k not in nodes
                            and now[k] > was[k]], self.book)
        return Maxed(sum(now[k] > was[k] for k in nodes),
                     tuple(self.why_left(k) for k in nodes
                           if now[k] < len(self.book.knows[k].levels)),
                     tuple(filter(None, (
                         tr("save.map.max_others_too", learn=_and(too))
                         if too else "",
                         self.lacks(k for k in nodes if now[k] > was[k])))),
                     len(new))

    def why_not_max(self, owner: int | None = None) -> str:
        """Why :meth:`max_all` would raise nothing, or ""."""
        trees = [t for t in self.book.trees if owner in (None, t.owner)]
        shut = [self.shut(t.owner) for t in trees]
        if all(shut):
            return shut[0]
        have, knows = self.levels(), self.book.knows
        return "" if any(
            have[n.know] < len(knows[n.know].levels)
            and self._next_is_open(knows[n.know], have)
            for t in trees for n in t.nodes
            if n.kind != UNSEEN and not self.lock(n.know)) else tr(
            "save.map.max_nothing_more")

    def _next_is_open(self, k: Know, have: Mapping[int, int],
                      research: bool = True) -> bool:
        """Whether the level after the one in ``have`` can be learned."""
        n = have[k.key] + 1
        return not self._why_not_level(k, n) and all(
            have[x] >= at or x in self.book.handed
            and (research or x not in self.book.research)
            for x, at in k.levels[n - 1].needs)

    def why_left(self, know: int) -> Left:
        """Why a skill isn't at its highest level."""
        n = self.level(know) + 1
        needs = {x for x, at in self.book.knows[know].at(n).needs
                 if self.level(x) < at}
        kind = "dlc" if self.book.nodes[know][0].dlc else \
            "other" if self.lock(know) else \
            "story" if know in self._waiting and n == 1 else \
            "research" if needs & self.book.research.keys() else \
            "needs" if needs else "other"
        return Left(know, self.book.name(know), kind, self.why_not(know, n))

    @staticmethod
    def _too_many(state: _State) -> str:
        return tr("save.map.too_many_links", n=f"{MOST_LINKS:,}") \
            if any(max(p.left, p.total) > MOST_LINKS
                   for p in state.points.values()) else ""

    def lowest(self, know: int) -> int:
        """The lowest level a skill can be brought to now."""
        now = self.level(know)
        if self.lock(know):
            return now
        return next((n for n in range(self._floor[know], now)
                     if not self.why_not(know, n)), now)

    def reset(self, know: int) -> None:
        """Take back every Abyss Link in a skill. Raises
        :class:`BadValue`."""
        now, to = self.level(know), self.lowest(know)
        if to == now:
            raise BadValue(self.why_not(know, now - 1)
                           or tr("save.map.skill_not_yet"))
        self._put(know, to)

    def reset_all(self, owner: int) -> int:
        """Take back every Abyss Link of a character that can be, what
        others need last, and what was learned here without them. What the
        save has without them stays. How many are still spent comes back.
        Raises
        :class:`BadValue` when there is nothing to take back."""
        nodes = [n.know for n in self.book.tree(owner).nodes
                 if n.kind != UNSEEN]
        done = moved = False
        while not done:
            done = True
            for k in nodes:
                to = self.lowest(k)
                if to < self.level(k):
                    self._put(k, to)
                    done, moved = False, True
        p = self.points(owner)
        if not moved:
            spent = next((k for k in self._plan().paid if k in nodes), None)
            raise BadValue(self.shut(owner) or spent and self.why_not(
                spent, self.level(spent) - 1)
                or tr("save.map.no_links_to_take_back"))
        return p.spent

    def drop(self, know: int) -> None:
        """Take back one change, and every other one that can't be without
        it: a skill that needs this one."""
        self._take_off(know)
        self._settle()

    def undo(self, card: str) -> None:
        """Take back a line of the list of changes (:meth:`line_of`)."""
        what = card.removeprefix(CARD)
        if what.startswith(MAX):
            self._drop_max(name=what)
            self._settle()
        else:
            self.drop(int(what))

    def _take_off(self, know: int) -> None:
        """Take back the newest change of a skill."""
        card = f"{CARD}{know}"
        if not self._drop_max(card):
            self._edits.pop((card, LEVEL), None)

    def _settle(self) -> None:
        """Take back what can't be without a change that went."""
        while wanted := self._wanted():
            bad = self._broken(wanted)
            if bad is None:
                return
            self._take_off(bad)

    def _broken(self, wanted: dict[int, int]) -> int | None:
        """A change that doesn't work with the others any more."""
        state = self._plan(wanted)
        newest = list(reversed(wanted))
        up = [k for k in newest if wanted[k] > self.was_level(k)]
        for (key, _n), miss in self._new_unmet(state).items():
            if key in up:
                return key
            lacks = {x for x, _at in miss}
            # the skill itself, or the one that brought what is missing
            return next((k for k in newest if k in lacks or any(
                lacks & set(lv.links) for lv in self.book.knows[k].levels[
                    wanted[k]:self.was_level(k)])), newest[0])
        return newest[0] if self._was.paid and not state.paid else None

    def line_of(self, card: str, name: str) -> str:
        """The card of the line a change is on, or "" when "Max all" went
        over it."""
        if name.startswith(MAX):
            return f"{CARD}{name}"
        return "" if any(c == card and n.startswith(MAX)
                         for c, n in self._edits) else card

    def skill_of(self, card: str) -> int:
        """The skill to show for a line of the list of changes."""
        what = card.removeprefix(CARD)
        if what.startswith(MAX):
            keys = (int(c[len(CARD):]) for c, n in self._edits if n == what)
        else:
            keys = iter((int(what),))
        know = next(keys, 0)
        return know if know in self.book.nodes \
            else next(iter(self.book.taught(know)), 0)

    def _found_out(self, know: int, to: int) -> list[int]:
        """The results of research that come with a skill at this level."""
        return [x for x in self.comes_with(know, to)
                if x in self.book.research]

    def _max_text(self, name: str) -> str:
        """The line of one go at "Max all"."""
        who = name.removeprefix(MAX)
        trees = [t for t in self.book.trees if who in (EVERYONE,
                                                       str(t.owner))]
        n, gets = 0, dict.fromkeys(self._was.points, 0)
        others: list[int] = []
        for (card, at), to in self._edits.items():
            if at != name or not card.startswith(CARD):
                continue
            key = int(card[len(CARD):])
            mine = [key] if key in self.book.nodes else [
                k for k in self.book.taught(key)
                if self.book.nodes[k][1] in trees]
            others += [k for k in self.book.taught(key) if k not in mine]
            n += len(mine)
            cost = sum(lv.cost or 0 for lv in self.book.knows[key].levels[
                self.was_level(key):to])
            for other in gets:
                if cost and other != self.book.nodes[key][1].owner:
                    gets[other] += cost
        said = [trn("save.map.gets_links", gets[o], name=name)
                for o, (_key, name) in CHARACTERS.items() if gets.get(o)]
        too = _each_learns(others, self.book)
        found = len({x for (card, at), to in self._edits.items()
                     if at == name and card.startswith(CARD)
                     for x in self._found_out(int(card[len(CARD):]), to)})
        return "; ".join(filter(None, (
            trn("save.map.change_max_everyone", n) if who == EVERYONE
            else trn("save.map.change_max", n, name=trees[0].name),
            tr("save.map.change_max_too", learn=_and(too)) if too else "",
            trn("save.map.change_max_research", found) if found else "",
            _and(said) if said else "")))

    def change_text(self, card: str) -> str:
        """A line of the list of changes (:meth:`line_of`)."""
        if card.startswith(CARD + MAX):
            return self._max_text(card.removeprefix(CARD))
        know = int(card[len(CARD):])
        if know not in self.book.nodes:
            with_it = _and(tr("save.map.whose_skill",
                              name=self.book.nodes[x][1].name,
                              skill=self.book.name(x))
                           for x in self.book.taught(know))
            return tr("save.map.change_learned_with" if self.level(know)
                      else "save.map.change_not_learned_with",
                      skill=self.book.name(know), others=with_it)
        k, tree = self.book.knows[know], self.book.nodes[know][1]
        was, to = self.was_level(know), self.level(know)
        n = sum(lv.cost or 0
                for lv in k.levels[min(was, to):max(was, to)])
        what = tr("save.map.change_learned", name=tree.name, skill=k.name) \
            if not was and len(k.levels) == 1 else \
            tr("save.map.change_not_learned", name=tree.name, skill=k.name) \
            if not to and len(k.levels) == 1 else \
            tr("save.map.change_level", name=tree.name, skill=k.name,
               was=was, to=to)
        who = self.gives(know)
        gone = [self.book.name(x) for _n, x in self.may_lose(know, to)]
        used = self.used_up(know, to)
        found = self._found_out(know, to)
        along = [self.book.name(x) for x in self.comes_with(know, to)
                 if x not in found]
        said = _listed(filter(None, (
            what,
            (trn("save.map.change_gives_back", n) if n else "") if to < was
            else trn("save.map.change_free_gets" if len(who) == 1
                     else "save.map.change_free_gets_each", n, names=_and(who))
            if who and n else tr("save.map.change_free"),
            tr("save.map.change_along", skills=_and(along)) if along else "",
            tr("save.map.change_research") if found else "",
            tr("save.map.change_gives_up", skills=_and(gone)) if gone else "",
            tr("save.map.change_not_items", items=_and(used))
            if used else "")))
        return tr("save.map.change_not_again", change=said) \
            if not to and self.was_taught(know) else said

    # -- writing --------------------------------------------------------

    def write(self, body: F.Body, edits: Mapping[tuple[str, str], int]
              ) -> dict[tuple, tuple]:
        """Put these edits' skills into ``body``, a fresh reading of the
        same save. What comes back are the differences there must be outside
        the block of the skills, as ``save_file.differences`` gives them."""
        state = self._plan(self._of(edits))
        block = body.block(BLOCK)
        types = {t.name: t for t in body.types}
        known, paid = dict(state.known), dict(state.paid)
        follow = dict(state.follow)

        def rows(name: str, key: str, held: dict) -> list[F.Obj]:
            """The list's objects that stay, taken out of ``held``."""
            return [x for x in block.list(name) if x.int(key) in held]

        def put(name: str, objects: list[F.Obj]) -> None:
            at = block.type.index[name]
            # the game leaves an empty list out
            block.values[at] = F.ObjList(objects) if objects else None

        def new(name: str, **values: int) -> F.Obj:
            x = F.Obj(types[name], [None] * len(types[name].fields))
            for f, v in values.items():
                x.values[x.type.index[f]] = x.bytes_for(f, v)
            return x

        kept = rows(_LIST, "_key", known)
        for x in kept:
            level, _t = known.pop(x.int("_key"))
            if level != x.int("_level", 0):
                x.values[x.type.index["_level"]] = x.bytes_for(
                    "_level", level)
        put(_LIST, kept + [
            new(_KNOWN, _key=k, _level=level, _learnedFieldTime=t)
            for k, (level, t) in known.items()])
        kept = rows(_SPENT, "_knowledgeKey", paid)
        for x in kept:
            n, _owner = paid.pop(x.int("_knowledgeKey"))
            x.values[x.type.index["_usedArtifactCount"]] = x.bytes_for(
                "_usedArtifactCount", n)
        put(_SPENT, kept + [
            new(_PAID, _knowledgeKey=k, _usedArtifactCount=n,
                _skillPointOwnerType=owner)
            for k, (n, owner) in paid.items()])
        if follow != self._was.follow:
            kept = rows(_FOLLOW, "_knowledgeKey", follow)
            for x in kept:
                del follow[x.int("_knowledgeKey")]
            put(_FOLLOW, kept + [
                new(_CAME, _knowledgeKey=k, _learnFromTypeRaw=how)
                for k, how in follow.items()])
        for x in block.list(_POINTS):
            p = state.points[x.int("_skillPointOwnerType", 0)]
            for f, n in (("_currentSkillPoint", p.left),
                         ("_elapsedSkillPoint", p.total)):
                if n != x.int(f, 0):
                    # the game leaves a 0 out
                    x.values[x.type.index[f]] = x.bytes_for(f, n) \
                        if n else None
        out: dict[tuple, tuple] = {}
        for at, n in self._finished(state):
            x = body.blocks[at].list(_NODES)[n]
            for f in _GOING_ON:
                i = x.type.index[f]
                if x.values[i] is not None:
                    out[at, _NODES, n, f] = x.values[i], None
                    x.values[i] = None
        return out

    @staticmethod
    def _of(edits: Mapping[tuple[str, str], int]) -> dict[int, int]:
        """The level each skill is to have: what "Max all" gave it goes
        before what it had until then."""
        cards = [(name.startswith(MAX), int(card[len(CARD):]), v)
                 for (card, name), v in edits.items()
                 if card.startswith(CARD)]
        most = {key for is_max, key, _v in cards if is_max}
        return {key: v for is_max, key, v in cards
                if is_max or key not in most}

    def came_out(self, body: F.Body, edits: Mapping[tuple[str, str], int],
                 also: Collection[int] = ()) -> bool:
        """Whether a written save read again holds exactly what these edits
        ask for, and still makes sense to the game. ``also`` is knowledge
        that something else put in."""
        want, got = self._plan(self._of(edits)), _read_state(body.block(BLOCK))
        for k in set(also) - want.known.keys():
            got.known.pop(k, None)
        if (list(got.known.items()), list(got.paid.items()), got.points,
                list(got.follow.items())) \
                != (list(want.known.items()), list(want.paid.items()),
                    want.points, list(want.follow.items())):
            return False
        again = Skills(body, self.book, {})
        return not again.note and again._shut == self._shut \
            and self._floor.keys() == again._floor.keys() \
            and not self._new_unmet(got) and not self._lost_links(got)

    def _lost_links(self, state: _State) -> set[int]:
        """Knowledge a skill should have brought that is missing now and
        wasn't before."""
        def missing(known: Mapping[int, tuple[int, int]]) -> set[int]:
            return {x for key in self.book.nodes
                    for lv in self.book.knows[key].levels[
                        :self._level_in(known, key)]
                    for x in lv.links if not self._level_in(known, x)}
        return missing(state.known) - missing(self._was.known)


def _each_learns(knows: Collection[int], book: SkillBook) -> list[str]:
    """"Damiane learns 4 skills" for each character of these skills."""
    owners = [book.nodes[k][1].owner for k in knows]
    return [trn("save.map.learns_skills", n, name=name)
            for o, (_key, name) in CHARACTERS.items()
            if (n := owners.count(o))]


def _links(n: int) -> str:
    return trn("save.map.abyss_links", n)


def _listed(names: Iterable[str]) -> str:
    """"a, b, c"."""
    return reduce(lambda first, more: tr("save.map.list_more", first=first,
                                         next=more), names)


def _and(names: Iterable[str]) -> str:
    """"a, b and c"."""
    *some, last = names
    return tr("save.map.list_and", first=_listed(some), last=last) \
        if some else last
