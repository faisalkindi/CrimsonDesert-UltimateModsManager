"""The world map of one save: taking its fog away, showing points of
interest, opening fast travel points, knowing who keeps the shops and marking
areas as found.

Qt-free; ``map_tables`` says what the game's files hold and ``dlc_gate``
whether the DLC's part may be used. The changes live in the save editor's
own list of edits, one for each choice, so they are listed, undone,
discarded and saved with everything else there.

HOW THE GAME KEEPS IT (measured on game 2.07.03 and four saves)
--------------------------------------------------------------
* The fog is a bit for each pixel, 1 where the map is uncovered, run-length
  coded in ``FogSaveData``. Saves from before a certain version have a
  smaller map, which the game puts in the middle of the new one.
* What the player came across is a list of records, the type and the id of
  an object. A record without ``_isCompleted`` is something found but not
  finished: a chest that is still closed.
* A fast travel point is open, and an area found, when a piece of knowledge
  is in the list the skills are in too. In every played save an open point
  is in the list of what was come across as well, so both are written.
* A shop shows its own icon, and not a small question mark, when the
  knowledge of whoever keeps it is in that list. A save doesn't keep the icon
  itself. The street traders, market stalls and farms among them have no
  entry in the codex, so no other part of the save editor adds those; the
  others are met in the People part. That these are the question marks that
  are seen in towns is inferred from the game's files, not from the map.
* The map can say ??? for a place that is in that list, but at a lower level
  than it asks for: the player has heard of it. The game puts it up itself:
  of 27 areas like that in a save, 2 were a level higher after some more
  playing. That walking in does it is what the regions' table says.

WHAT IS NEVER DONE
------------------
Nothing that is there is changed, ``_isCompleted`` is never written, and
missions and quests aren't touched. Only one thing is ever taken out, and
only when it is asked for: the grey marks of Abyss Nexuses and Cressets that
CDUMM itself put in. Every such mark the game makes has the place the player
saw it from, those of CDUMM don't. One that is finished or open stays, also
when it is only finished or opened with the changes made here.
Knowledge a quest waits for is held back until that quest is finished (one
that the player resets isn't any more), and
what a challenge counts for as long as the challenge runs. Of all this, only
opened Abyss Nexuses have been seen working in the running game.
"""
from __future__ import annotations

import logging
import struct
from collections import Counter
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from itertools import groupby

from cdumm.engine import map_tables as M
from cdumm.engine import save_file as F
from cdumm.engine import save_knowledge as K
from cdumm.engine.dlc_gate import DlcAccess
from cdumm.engine.mod_maker_data import BadValue
from cdumm.engine.quest_edits import RESTART
from cdumm.engine.save_journal import completed
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["AREAS", "CARD", "FOG", "LORE", "ON", "ONE", "POINTS", "SHOPS",
           "TRAVEL", "UNMARK", "Choice", "MapEdits", "Place"]

#: the first part of the map's cards in the save editor
CARD = "map/"
#: the one setting of a card: it is there when the choice is made
ON = "on"
FOG, LORE, AREAS = f"{CARD}fog", f"{CARD}places", f"{CARD}areas"
#: whoever keeps a shop, for its own icon
SHOPS = f"{CARD}shops"
#: what comes before the id of a ``map_tables.KINDS`` or ``TRAVEL``
POINTS, TRAVEL = f"{CARD}points/", f"{CARD}travel/"
#: and before the knowledge of a single fast travel point
ONE = f"{CARD}one/"

#: taking out the grey marks that CDUMM made, and the choice that makes them
UNMARK, HINTS = f"{CARD}unmark", f"{POINTS}ruins"

#: a save with a higher number has the map of now
_OLD_MAP = 15
#: runs of the fog's list for each entry of its jumping table
_JUMP = 64
_RUNNING, _COMPLETE = 2, 5

_KNOWLEDGE, _FOUND, _QUESTS, _FOG = (
    "KnowledgeSaveData", "DiscoveredLevelGimmickSceneObjectSaveData",
    "QuestSaveData", "FogSaveData")
_MISSIONS = "missions"
_KNOWN, _RECORD = ("KnowledgeElementSaveData",
                   "LevelGimmickSceneObjectElementSaveData")
#: what tells CDUMM's own marks from the game's
_MARKS = "marks"
_LIST, _RECORDS = "_list", "_discoveredLevelGimmickSceneObjectSaveDataList"
_RUNS = ("_jumpingTable", "_codeList", "_lengthList")
#: (kind, size) of everything that is read or written, by what it is for
_SCHEMA = {
    _KNOWLEDGE: {_KNOWLEDGE: {_LIST: (6, 0)},
                 _KNOWN: {"_key": (0, 4), "_level": (0, 4),
                          "_learnedFieldTime": (0, 8)}},
    _FOUND: {_FOUND: {_RECORDS: (6, 0)},
             _RECORD: {"_levelGimmickSceneObjectInfoKey": (0, 4),
                       "_sceneObjectUuid": (0, 16)}},
    _QUESTS: {_QUESTS: {"_questStateList": (6, 0)},
              "QuestStateData": {"_questKey": (0, 4), "_state": (2, 1)}},
    _FOG: {_FOG: {"_fogRLESaveData": (4, 8)},
           "SimpleRunLengthEncodingSaveData": {
               "_jumpingTable": (3, 4), "_codeList": (3, 1),
               "_lengthList": (3, 1)}},
    _MISSIONS: {_QUESTS: {"_missionStateList": (6, 0)},
                "MissionStateData": {"_key": (0, 4), "_state": (2, 1)}},
    _MARKS: {_RECORD: {"_fogPivotPosition": (0, 12), "_isCompleted": (0, 1)}},
}
_UNKNOWN = "save.map.unknown_way"


# ── the fog's lists ────────────────────────────────────────────────────


def unpack(codes: bytes, lengths: bytes) -> bytes:
    if len(codes) != len(lengths) or 0 in lengths:
        raise F.UnknownSave("the fog's lists don't fit together")
    return b"".join(bytes((c,)) * n for c, n in zip(codes, lengths))


def pack(bits: bytes) -> tuple[bytes, bytes, bytes]:
    """The three lists the game keeps a map in, byte for byte as it makes
    them: runs of up to 255 bytes, and where every 64th of them ends."""
    codes, lengths = bytearray(), bytearray()
    for code, run in groupby(bits):
        left = sum(1 for _ in run)
        while left:
            n = min(left, 255)
            codes.append(code)
            lengths.append(n)
            left -= n
    jumps, at = [], 0
    for i in range(0, len(lengths) - _JUMP + 1, _JUMP):
        at += sum(lengths[i:i + _JUMP])
        jumps.append(at)
    if not jumps:
        raise F.UnknownSave("a map in less than 64 pieces")
    jumps[-1] = len(bits)
    return (struct.pack(f"<{len(jumps)}I", *jumps), bytes(codes),
            bytes(lengths))


def _more(bits: bytes, mask: bytes) -> bytes:
    """Both together: nothing that is uncovered is covered again."""
    return (int.from_bytes(bits, "little")
            | int.from_bytes(mask, "little")).to_bytes(len(bits), "little")


# ── what there is to choose ────────────────────────────────────────────


@dataclass(frozen=True)
class Choice:
    """One thing that can be done to the map, and what it would do."""

    id: str
    title: str
    about: str
    on: bool = False
    #: recommended
    good: bool = False
    #: how many it puts in (1 for the fog), and how many are in the save
    #: already
    adds: int = 0
    have: int = 0
    #: (how many, why) of what is left out; 0 for a part of the map
    held: tuple[tuple[int, str], ...] = ()
    #: why it can't be chosen, or ""
    why: str = ""
    #: what stays the way it is on the map after all this, or ""
    note: str = ""
    #: ``why`` is that it is done already
    done: bool = False


#: why a point is left out that the game would skip
_SKIPPED = "save.map.why_sometimes"

#: and knowledge that a running challenge counts: the game counts what the
#: player finds from then on, so it might never get to its number
_COUNTED = "save.map.why_counted"
#: a quest needs it that the player hasn't met: its name isn't told
_UNMET = "save.map.why_unfinished_quest"

#: and what is known, but not as well as being there teaches it. What is in
#: the save isn't changed, so the game has to.
_HEARD = "save.map.why_heard"

#: what a place on the map is to a choice
HAVE, ADD, HELD, NEAR = "have", "add", "held", "near"


@dataclass(frozen=True, slots=True)
class Place:
    """Something of a choice, to draw on the map."""

    point: M.Point
    #: HAVE, ADD, HELD, or NEAR: too close to another one to be marked
    state: str
    #: why it is HELD
    why: str = ""


@dataclass
class _Plan:
    """What a choice does to this save."""

    places: list[Place]
    #: knowledge -> its level
    learn: dict[int, int]
    have: int = 0
    held: Counter = None

    def __post_init__(self) -> None:
        self.held = Counter()


#: fast travel points that only the DLC has
_SEA = f"{TRAVEL}sea"
_KINDS = {f"{start}{k.id}": k for start, kinds in (
    (POINTS, M.KINDS), (TRAVEL, M.TRAVEL)) for k in kinds}
#: how what a choice adds is said in the list of changes
_CHANGES = {UNMARK: "save.map.change_marks", AREAS: "save.map.change_areas",
            LORE: "save.map.change_names", SHOPS: "save.map.change_shops"}
#: every choice there is, in the order to show them
CHOICES = (FOG, *_KINDS, UNMARK, SHOPS, LORE, AREAS)
#: those that add knowledge that isn't a point on the map
_ENTRIES = (SHOPS, LORE, AREAS)


class MapEdits:
    """The map of an open save, with the changes in it. ``edits`` is the
    save editor's own (``(card, setting) -> value``); only the map's cards
    in it are read and changed here."""

    def __init__(self, body: F.Body, book: M.MapBook,
                 edits: dict[tuple[str, str], int], dlc: DlcAccess):
        self.book = book
        self.dlc = dlc
        self._edits = edits
        #: a part of the save -> why it can't be changed, as a key of i18n
        self._shut: dict[str, str] = {}
        self._bits = b""
        self._old = False
        self._records: set[tuple[int, bytes]] = set()
        self._known: dict[int, int] = {}
        self._done: set[int] = set()
        #: the quests the player has met
        self._met: set[int] = set()
        #: step of a mission -> how it is, None when that couldn't be read
        self._steps: dict[int, int | None] | None = None
        self._marks: list[M.Point] = []
        for part, read in ((_FOG, self._read_fog),
                           (_FOUND, self._read_records),
                           (_KNOWLEDGE, self._read_known),
                           (_QUESTS, self._read_quests),
                           (_MISSIONS, self._read_missions),
                           (_MARKS, self._read_marks)):
            try:
                _check(body, part)
                read(body)
            except (F.UnknownSave, LookupError, AttributeError, TypeError
                    ) as e:
                logger.info("save map: %s not read: %s", part, e)
                self._shut[part] = _UNKNOWN
        #: finished quests that hold knowledge back again when they are
        #: reset, with the card of that, and which are
        self._locks = [(q, (f"{RESTART}{q}", ON)) for q in sorted(
            {h.quest for of in book.holds.values() for h in of
             } & self._done)]
        self._again: set[int] = set()
        #: what the choices add, as long as that stays the same
        self._plans: dict[str, _Plan] = {}
        self._new_fog: bytes | None = None
        #: the points by their type and id, for :meth:`thing`
        self._things: dict[tuple[int, bytes], M.Point] | None = None
        #: knowledge -> the choices that add it, and at which level
        self._givers: dict[int, list[tuple[str, int]]] | None = None
        #: a kind of travel points that is chosen -> the single ones of it
        #: that were before
        self._singles: dict[str, list[str]] = {}
        #: the fast travel points by their knowledge
        self._travel = {p.know: p for p in book.points if p.travel}

    def _look(self) -> None:
        """Forget what was worked out when other quests are reset now."""
        again = {q for q, card in self._locks if card in self._edits}
        if again != self._again:
            self._again, self._plans, self._givers = again, {}, None

    def _closed(self, part: str) -> str:
        """Why a part of the save can't be changed, or ""."""
        return tr(self._shut[part]) if part in self._shut else ""

    # -- the save as it was read ----------------------------------------

    def _read_fog(self, body: F.Body) -> None:
        self._bits, self._old = _fog(body)

    def _read_records(self, body: F.Body) -> None:
        for x in _items(body, _FOUND, _RECORDS):
            if None in (key := _key(x)):
                raise F.UnknownSave("a place without a key")
            self._records.add(key)

    def _read_known(self, body: F.Body) -> None:
        for x in _items(body, _KNOWLEDGE, _LIST):
            key = x.int("_key")
            if key is None or key in self._known:
                raise F.UnknownSave("knowledge without a key or twice")
            self._known[key] = x.int("_level", 0)

    def _read_quests(self, body: F.Body) -> None:
        states = {x.int("_questKey"): x.int("_state") for x in body.block(
            _QUESTS).list("_questStateList")}
        self._met = set(states)
        self._done = {k for k, s in states.items() if s == _COMPLETE}

    def _read_missions(self, body: F.Body) -> None:
        self._steps = {x.int("_key"): x.int("_state") for x in body.block(
            _QUESTS).list("_missionStateList")}

    def _read_marks(self, body: F.Body) -> None:
        """The grey marks that only CDUMM can have made."""
        if self._shut.keys() & {_FOUND, _KNOWLEDGE, _QUESTS, _MISSIONS}:
            raise F.UnknownSave("the marks can't be told apart")
        mine, others = set(), set()
        for x in _items(body, _FOUND, _RECORDS):
            (others if x.raw("_fogPivotPosition") is not None
             or x.int("_isCompleted") else mine).add(_key(x))
        done = {k for k, state in self._steps.items() if state == _COMPLETE}
        mine -= others
        self._marks = [
            p for p in self.book.points
            if (p.type, p.uuid) in mine and (
                p.know not in self._known if p.travel
                else p.steps and done.isdisjoint((*p.steps, p.challenge)))]

    # -- the fog --------------------------------------------------------

    @property
    def fog(self) -> bytes:
        """The map as it was read, a bit for each pixel, the lowest first;
        ``b""`` when it couldn't be."""
        return self._bits

    @property
    def fog_size(self) -> int:
        """Pixels a side of :attr:`fog`. The old size begins at pixel
        (720, 720) of the new one."""
        return M.OLD_SIZE if self._old else M.SIZE

    def fog_after(self) -> bytes:
        """The map without its fog. What only the DLC has stays covered
        when the DLC can't be used."""
        if self._new_fog is None:
            if self.dlc.open:
                self._new_fog = b"\xff" * len(self._bits)
            else:
                mask = self.book.without_dlc() or b""
                self._new_fog = _more(self._bits, M.old_part(mask)
                                      if mask and self._old else mask)
        return self._new_fog

    def _fog_choice(self) -> Choice:
        about = tr("save.map.fog_about_old" if self._old
                   else "save.map.fog_about")
        held: tuple = ()
        why, done = self._closed(_FOG), False
        if not self.dlc.open:
            held = ((0, self.dlc.why),)
            if not why and self.book.land is None:
                why = tr("save.map.fog_dlc_unread")
        if not why:
            if self._bits.count(0xFF) == len(self._bits):
                why, done = tr("save.map.fog_all_done"), True
            elif self.fog_after() == self._bits:
                why, done = tr("save.map.fog_most_done"), True
        return Choice(FOG, tr("save.map.fog_title"), about, self._on(FOG),
                      True, held=held, why=why, adds=0 if why else 1,
                      done=done)

    # -- places and knowledge -------------------------------------------

    def _holds(self, know: int) -> str:
        """What a piece of knowledge is held back for, or ""."""
        why = next((tr(_UNMET) if h.by_quest
                    and (h.quest or h.again) not in self._met else h.why
                    for h in self.book.holds.get(know, ())
                    if not (h.along and h.along <= self._known.keys())
                    and (h.quest is None or h.quest not in self._done
                         or h.quest in self._again)), "")
        if not why and any(self._steps is None
                           or self._steps.get(s) == _RUNNING
                           for s in self.book.counts.get(know, ())):
            why = tr(_COUNTED)
        return why

    def for_quest(self, why: str) -> bool:
        """Whether something is held back for a quest, by its reason."""
        return why == tr(_UNMET) or any(
            h.by_quest and h.why == why
            for of in self.book.holds.values() for h in of)

    def _plan(self, card: str) -> _Plan:
        self._look()
        if card not in self._plans:
            self._plans[card] = (
                self._plan_entries({
                    SHOPS: self.book.shops, LORE: self.book.lore,
                    AREAS: self.book.areas}[card])
                if card in _ENTRIES
                else self._plan_marks() if card == UNMARK
                else self._plan_one(int(card[len(ONE):]))
                if card.startswith(ONE)
                else self._plan_travel(card[len(TRAVEL):])
                if card.startswith(TRAVEL)
                else self._plan_points(card[len(POINTS):]))
        return self._plans[card]

    def _plan_points(self, kind: str) -> _Plan:
        out = _Plan([], {})
        near = _Near()
        # the base game's first: what is locked never stands in their way
        mine = sorted((p for p in self.book.points if p.kind == kind),
                      key=lambda p: p.dlc)
        for p in mine:
            if (p.type, p.uuid) in self._records:
                near.put(p)
        for p in mine:
            state, why = ADD, ""
            if (p.type, p.uuid) in self._records:
                state = HAVE
                out.have += 1
            elif p.sometimes:
                state, why = HELD, tr(_SKIPPED)
                out.held[why] += 1
            elif near.has(p):
                state = NEAR
            else:
                near.put(p)
                if p.dlc and not self.dlc.open:
                    state, why = HELD, self.dlc.why
                    out.held[why] += 1
            out.places.append(Place(p, state, why))
        return out

    def _plan_marks(self) -> _Plan:
        """The marks to take out."""
        out = _Plan([], {})
        for p in self._marks:
            why = self.dlc.why if p.dlc else ""
            if why:
                out.held[why] += 1
            out.places.append(Place(p, HELD if why else ADD, why))
        return out

    def _plan_travel(self, which: str) -> _Plan:
        out = _Plan([], {})
        for p in self.book.points:
            if p.travel != which:
                continue
            why = self._learn(out, p.know, 1, p.dlc)
            out.places.append(Place(
                p, HELD if why else ADD if p.know in out.learn else HAVE,
                why))
        return out

    def _plan_one(self, know: int) -> _Plan:
        out, p = _Plan([], {}), self._travel[know]
        why = self._learn(out, know, 1, p.dlc)
        out.places.append(Place(p, HELD if why else ADD if out.learn
                                else HAVE, why))
        return out

    def _plan_entries(self, entries: Iterable[M.Area | M.Lore | M.Shop]
                      ) -> _Plan:
        out = _Plan([], {})
        for a in entries:
            if a.know in self._known and self._known[a.know] < a.level:
                out.held[a.dlc and self.dlc.why or tr(_HEARD)] += 1
            else:
                self._learn(out, a.know, a.level, a.dlc)
        return out

    def _unnamed(self) -> int:
        """How many places the map still can't name when all the names that
        can be added are. Those of a DLC that is locked don't count."""
        levels = {**self._plan(AREAS).learn, **self._plan(LORE).learn,
                  **self._known}
        return sum(
            levels.get(a.know, 0) < self.book.named.get(a.know, 0)
            for a in (*self.book.areas, *self.book.lore)
            if self.dlc.open or not a.dlc)

    def _learn(self, out: _Plan, know: int, level: int, dlc: bool) -> str:
        """Put knowledge in a plan, or say why it is held back."""
        if know in self._known:
            out.have += 1
            return ""
        why = self.dlc.why if dlc else ""
        why = why or self._holds(know)
        if why:
            out.held[why] += 1
        else:
            out.learn[know] = level
        return why

    # -- names ----------------------------------------------------------

    def place(self, node: int, everything: bool = False) -> str:
        """The name of a place that can be held or freed, "" when there is
        none. One the player doesn't know is only named with
        ``everything``."""
        know, name = self.book.nodes.get(node, (0, ""))
        return name if not name or everything or know in self._known \
            else tr("save.map.unknown_place")

    def thing(self, kind: int, uuid: bytes) -> str:
        """What the player found, and where it is."""
        if self._things is None:
            self._things = {(p.type, p.uuid): p for p in self.book.points}
        p = self._things.get((kind, uuid))
        if p is None:
            return ""
        name = self.book.looks.get(kind, ("", ""))[0]
        where = self.book.region_at(*p.pixel)
        return tr("save.map.thing_in", name=name, region=where) \
            if name and where else name or where

    # -- reading --------------------------------------------------------

    def choices(self) -> list[Choice]:
        """Everything there is to choose, with what it would do."""
        return [self.choice(c) for c in CHOICES]

    def choice(self, card: str) -> Choice:
        if card == FOG:
            return self._fog_choice()
        if card not in CHOICES and not self._is_one(card):
            raise BadValue(tr("save.map.no_such_choice"))
        plan = self._plan(card)
        if card == AREAS:
            title, about, good = (tr("save.map.areas_title"),
                                  tr("save.map.areas_about"), False)
        elif card == SHOPS:
            title, about, good = (tr("save.map.shops_title"),
                                  tr("save.map.shops_about"), True)
        elif card == LORE:
            title, about, good = (tr("save.map.names_title"),
                                  tr("save.map.names_about"), False)
        elif card == UNMARK:
            title, about, good = (tr("save.map.marks_title"),
                                  tr("save.map.marks_about"), False)
        elif card.startswith(ONE):
            title, about, good = (
                self._one_name(card), _KINDS[TRAVEL + self._travel[int(
                    card[len(ONE):])].travel].about, False)
        else:
            k = _KINDS[card]
            title, about, good = k.title, k.about, k.good
        opened = self.opened() if card == UNMARK else ()
        ended = completed(self._edits) if card == UNMARK else ()
        adds = sum(p.state == ADD and p.point.know not in opened
                   and p.point.challenge not in ended for p in plan.places) \
            if card.startswith((POINTS, UNMARK)) else len(plan.learn)
        why = self._closed(_FOUND if card.startswith(POINTS) else _MARKS
                           if card == UNMARK else _KNOWLEDGE)
        have = plan.have
        other = {HINTS: UNMARK, UNMARK: HINTS}.get(card, "")
        if not why and self._on(other):
            have, name = 0, tr("save.map.marks_title") \
                if other == UNMARK else _KINDS[other].title
            why = tr("save.map.not_together", choice=name)
        elif not why and card == LORE and not self.book.lore:
            why = tr("save.map.names_unread")
        elif not why and card == SHOPS and not self.book.shops:
            why = tr("save.map.shops_unread")
        elif not why and not adds and card == UNMARK and any(
                p.state == ADD for p in plan.places):
            why = tr("save.map.marks_opening" if not ended
                     else "save.map.marks_opening_or_done")
        elif not why and not adds and card == UNMARK and not plan.held:
            why = tr("save.map.marks_none")
        elif not why and not adds:
            why = next(iter(plan.held)) if len(plan.held) == 1 \
                and not plan.have else \
                tr("save.map.open_already") if card.startswith(ONE) \
                else tr("save.map.nothing_left") if plan.have or plan.held \
                or plan.places else self.dlc.why or tr(
                    "save.map.dlc_unread") \
                if card == _SEA else tr("save.map.game_has_none")
        note = ""
        if card in (LORE, AREAS) and (n := self._unnamed()):
            note = trn("save.map.still_unnamed", n)
        return Choice(card, title, about, self._on(card), good,
                      0 if why else adds, have,
                      tuple((n, w) for w, n in plan.held.most_common()), why,
                      note)

    def _is_one(self, card: str) -> bool:
        know = card.removeprefix(ONE)
        return card.startswith(ONE) and know.isdigit() \
            and int(know) in self._travel

    def _one_name(self, card: str) -> str:
        p = self._travel[int(card[len(ONE):])]
        where = self.book.region_at(*p.pixel)
        if p.travel == "sky":
            return tr("save.map.sky_nexus_in", region=where) if where \
                else tr("save.map.sky_nexus")
        return tr("save.map.nexus_in", region=where) if where \
            else tr("save.map.nexus")

    def places(self, card: str) -> list[Place]:
        """Where the things of a choice are, to draw them."""
        return [] if card in (FOG, *_ENTRIES) else list(self._plan(card).places)

    def _on(self, card: str) -> bool:
        return (card, ON) in self._edits

    def chosen(self) -> list[str]:
        return self._cards(self._edits)

    def opened(self) -> set[int]:
        """The knowledge of the fast travel points that are to be opened."""
        return {k for c in self.chosen() if c.startswith((TRAVEL, ONE))
                for k in self._plan(c).learn}

    def removed(self) -> set[tuple[int, bytes]]:
        """The type and the id of the marks that are to be taken out."""
        return self._taken(self._edits, self.opened())

    # -- changing -------------------------------------------------------

    def set(self, card: str, on: bool) -> None:
        """Make a choice or take it back. Raises :class:`BadValue` with the
        reason when it can't be made. The single points of a kind go when
        the whole kind is chosen, and are there again once it isn't."""
        if not on:
            if self._edits.pop((card, ON), None) is not None:
                for one in self._singles.pop(card, ()):
                    self._edits[one, ON] = 1
            return
        c = self.choice(card)
        if c.why:
            raise BadValue(c.why)
        if card.startswith(ONE) and self._on(TRAVEL + self._travel[
                int(card[len(ONE):])].travel):
            return
        if self._on(card):
            return
        self._edits[card, ON] = 1
        if card.startswith(TRAVEL):
            self._singles[card] = [
                one for know in self._plan(card).learn
                if self._edits.pop((one := f"{ONE}{know}", ON), None)]

    def remember(self, before: Mapping[tuple[str, str], int]) -> None:
        """After the changes were put in place of those ``before``: which
        single points a whole kind went over."""
        for card in self.chosen():
            if card.startswith(TRAVEL) and (card, ON) not in before:
                kind = card.removeprefix(TRAVEL)
                self._singles[card] = [
                    c for c in self._cards(before) if c.startswith(ONE)
                    and self._travel[int(c.removeprefix(ONE))].travel == kind]

    def recommended(self) -> None:
        """Make every recommended choice that can be made."""
        for c in self.choices():
            if c.good and not c.why:
                self.set(c.id, True)

    def change_text(self, card: str) -> str:
        """A choice as a line of the list of changes, "" when another one
        leaves it nothing to do."""
        if card == FOG:
            return tr("save.map.change_fog" if self.dlc.open
                      else "save.map.change_fog_no_dlc")
        c = self.choice(card)
        if not c.adds:
            return ""
        if card.startswith(ONE):
            return tr("save.map.change_opened", nexus=c.title)
        if card in _CHANGES:
            return trn(_CHANGES[card], c.adds)
        return tr("save.map.change_added", n=f"{c.adds:,}", what=c.title)

    def uses_dlc(self) -> bool:
        """Whether a choice that is made needs the DLC."""
        if not self.dlc.open:
            return False
        dlc = {a.know for a in (*self.book.areas, *self.book.lore,
                                *self.book.shops) if a.dlc}
        return any(
            c == FOG or (c in _ENTRIES
                         and dlc & self._plan(c).learn.keys())
            or any(p.point.dlc and p.state == ADD for p in self.places(c))
            for c in self.chosen())

    # -- writing --------------------------------------------------------

    @staticmethod
    def _cards(edits: Mapping[tuple[str, str], int]) -> list[str]:
        """The choices that were made, and then the single points."""
        return [*(c for c in CHOICES if (c, ON) in edits),
                *sorted(c for c, _name in edits if c.startswith(ONE))]

    def _wanted(self, edits: Mapping[tuple[str, str], int]
                ) -> tuple[list[M.Point], dict[int, int]]:
        """The places and the knowledge that these edits add."""
        cards = self._cards(edits)
        learn: dict[int, int] = {}
        for c in cards:
            if c != FOG:
                learn |= self._plan(c).learn
        found = [] if _FOUND in self._shut else [
            p for p in self.book.points if p.travel and p.know in learn
            and (p.type, p.uuid) not in self._records]
        return found + [p.point for c in cards if c.startswith(POINTS)
                        for p in self._plan(c).places if p.state == ADD
                        ], learn

    def _taken(self, edits: Mapping[tuple[str, str], int],
               learn: Collection[int]) -> set[tuple[int, bytes]]:
        """The records that these edits take out. That of a nexus which is
        opened at the same time stays, and so does that of a Cresset whose
        challenge is completed."""
        ended = completed(edits)
        return {(p.point.type, p.point.uuid)
                for p in self._plan(UNMARK).places
                if p.state == ADD and p.point.know not in learn
                and p.point.challenge not in ended} \
            if (UNMARK, ON) in edits else set()

    def write(self, body: F.Body, edits: Mapping[tuple[str, str], int]
              ) -> dict[tuple, tuple]:
        """Put these edits into ``body``, a fresh reading of the same save
        in which the skills may have been changed already. What comes back
        are the differences there must be, as ``save_file.differences``
        gives them."""
        out: dict[tuple, tuple] = {}
        types = {t.name: t for t in body.types}
        at = {b.type.name: i for i, b in enumerate(body.blocks)}
        points, learn = self._wanted(edits)

        def append(block: str, name: str, objects: Iterable[F.Obj]) -> None:
            held = body.block(block).raw(name)
            if held is None:
                raise F.UnknownSave(f"{block} has no list")
            for x in objects:
                out[at[block], name, len(held.items), F.NEW] = (None, x)
                held.items.append(x)

        def new(name: str, **values: int | bytes) -> F.Obj:
            t = types[name]
            x = F.Obj(t, [None] * len(t.fields))
            for f, v in values.items():
                x.values[t.index[f]] = v if isinstance(v, bytes) \
                    else x.bytes_for(f, v)
            return x

        if (FOG, ON) in edits:
            runs = body.block(_FOG).raw("_fogRLESaveData")
            for name, new_list in zip(_RUNS, pack(self.fog_after())):
                old = runs.raw(name)
                if old != new_list:
                    runs.values[runs.type.index[name]] = new_list
                    out[at[_FOG], "_fogRLESaveData", name] = (old, new_list)
        if taken := self._taken(edits, learn):
            held = body.block(_FOUND).raw(_RECORDS)
            out |= {(at[_FOUND], _RECORDS, i, F.GONE): (x, None)
                    for i, x in enumerate(held.items) if _key(x) in taken}
            held.items[:] = [x for x in held.items if _key(x) not in taken]
        if points:
            append(_FOUND, _RECORDS, [
                new(_RECORD, _levelGimmickSceneObjectInfoKey=p.type,
                    _sceneObjectUuid=p.uuid) for p in points])
        if learn:
            out |= K.learn(body, learn, new_mark=False)
        return out

    def adds(self, know: int,
             edits: Mapping[tuple[str, str], int] | None = None) -> int:
        """The level these edits put a piece of knowledge in at, by default
        the changes made; 0 when they don't."""
        self._look()
        if self._givers is None:
            self._givers = {}
            for c in CHOICES:
                if c.startswith(TRAVEL) or c in _ENTRIES:
                    for k, level in self._plan(c).learn.items():
                        self._givers.setdefault(k, []).append((c, level))
                        if k in self._travel:
                            self._givers[k].append((f"{ONE}{k}", level))
        edits = self._edits if edits is None else edits
        # what is chosen last in the list of choices is what is written
        return next((level for c, level in reversed(self._givers.get(
            know, ())) if (c, ON) in edits), 0)

    def learned(self, edits: Mapping[tuple[str, str], int]) -> set[int]:
        """The knowledge these edits put in the list the skills are in."""
        return set(self._wanted(edits)[1])

    def came_out(self, body: F.Body, edits: Mapping[tuple[str, str], int]
                 ) -> bool:
        """Whether a written save read again holds the map these edits ask
        for."""
        again = MapEdits(body, self.book, {}, self.dlc)
        points, learn = self._wanted(edits)
        left = self._records - self._taken(edits, learn)
        fog = self.fog_after() if (FOG, ON) in edits else self._bits
        mine = {(p.type, p.uuid) for p in points}
        reset = {int(c.removeprefix(RESTART)) for c, _on in edits
                 if c.startswith(RESTART)}
        return (again._shut == self._shut
                and again._done == self._done - reset
                and again._bits == fog
                and len(mine) == len(points) and not mine & self._records
                and again._records == left | mine
                and all(again._known.get(k) == level
                        for k, level in learn.items()))


class _Near:
    """Places of the same type, to find one close by."""

    def __init__(self) -> None:
        self._cells: dict[tuple, list[M.Point]] = {}

    @staticmethod
    def _cell(p: M.Point) -> tuple[int, int, int]:
        return p.type, int(p.x // p.apart), int(p.z // p.apart)

    def put(self, p: M.Point) -> None:
        if p.apart > 0:
            self._cells.setdefault(self._cell(p), []).append(p)

    def has(self, p: M.Point) -> bool:
        if p.apart <= 0:
            return False
        kind, x, z = self._cell(p)
        return any((q.x - p.x) ** 2 + (q.y - p.y) ** 2 + (q.z - p.z) ** 2
                   < p.apart ** 2
                   for i in (-1, 0, 1) for j in (-1, 0, 1)
                   for q in self._cells.get((kind, x + i, z + j), ()))


# ── reading a body ─────────────────────────────────────────────────────


def _check(body: F.Body, part: str) -> None:
    """That what is read and written here is stored the way it is known."""
    for name, wanted in _SCHEMA[part].items():
        got = [t for t in body.types if t.name == name]
        if len(got) != 1:
            raise F.UnknownSave(f"{len(got)} types named {name}")
        has = {f.name: (f.kind, f.size) for f in got[0].fields}
        if any(has.get(n) != w for n, w in wanted.items()):
            raise F.UnknownSave(f"{name} is stored differently")


def _key(x: F.Obj) -> tuple[int | None, bytes | None]:
    """The type and the id of a place that was come across."""
    return (x.int("_levelGimmickSceneObjectInfoKey"),
            x.raw("_sceneObjectUuid"))


def _items(body: F.Body, block: str, name: str) -> list[F.Obj]:
    held = body.block(block).raw(name)
    if held is None:
        raise F.UnknownSave(f"{block} has no list")
    return held.items


def _fog(body: F.Body) -> tuple[bytes, bool]:
    """The fog's bits, and whether it is the older, smaller map."""
    runs = body.block(_FOG).raw("_fogRLESaveData")
    # Without it the game takes the whole map for uncovered.
    if runs is None or runs.type.name not in _SCHEMA[_FOG] \
            or any(runs.raw(n) is None for n in _RUNS):
        raise F.UnknownSave("no fog")
    old = body.block("CharacterStatusSaveData").int(
        "_currentRestoreCodeVersionXXX", 0) <= _OLD_MAP
    bits = unpack(runs.raw("_codeList"), runs.raw("_lengthList"))
    if len(bits) != (M.OLD_SIZE if old else M.SIZE) ** 2 // 8:
        raise F.UnknownSave("a map of another size")
    return bits, old

