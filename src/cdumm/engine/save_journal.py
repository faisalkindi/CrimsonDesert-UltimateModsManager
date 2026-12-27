"""The Journal of one save: opening sealed challenges and making them ready
to finish, completing challenges, one or many at once, ticking the steps of
The Abyss that wait for a nexus the player knows, adding knowledge, and what
is chosen for the other quests, which are in ``save_quests``. The
notifications are in ``save_alerts``.

Qt-free; ``journal_tables`` says what the game's files hold and ``dlc_gate``
whether the DLC's part may be used. The changes live in the save editor's
own list of edits, one for each challenge or piece of knowledge, so they are
listed, undone, discarded and saved with everything else there.

HOW THE GAME KEEPS IT (measured on game 2.07.03 and ten saves)
--------------------------------------------------------------
* Every challenge and every step of one is a row of ``_missionStateList``.
  State 2 is running, 5 finished; ``_uiState`` 1 is on show. How far a step
  has come is no sign that it is finished: finished ones hold 77 of 100.
* A sealed challenge has a row from the start. It is opened by finding its
  sealed artifact, the first step, which goes with the quest items.
* It ends when its artifact is used: its last step counts the ones that the
  player has, and is over when there is none. The game looks at that when a
  save is loaded too. So a sealed challenge whose feats are done and whose
  artifact isn't there is finished by the game itself on the next load, with
  its reward and all else that belongs to it. (Read in the program of game
  2.07.03, and seen in a save it wrote then: 8 of 8 were finished and paid.)
  What the game does when the bag is full then isn't known, so CDUMM only does
  this while the rewards have room.
* To the game a challenge is what a step is to a quest. When it loads one that
  is finished while its own steps are not, it finishes those and pays what
  they give. That is how quests are completed here (``quest_edits``), and it
  asks nowhere which of the two it is. No save has tried it with a challenge
  yet, and everything that shows it says so.
* Quests have a clock of their own, apart from that of knowledge.
* Steps of The Abyss are met when the player learns a nexus. For one that
  was put in a save the game never notices.
* Something found is one row of a list: its key, its level, the time of
  knowledge's own clock and the mark that it wasn't looked at. Nothing else
  comes with it: no number, group or reward has a place in the save. The
  first thing learned is level 1, or what walking into an area gives. What
  every game starts with has no row until it gets a higher level.

WHAT IS NEVER DONE
------------------
The row of a sealed challenge itself, any card and the mark that a reward was
paid are never written, so the game still finishes it and hands out the
reward. Of the others only those are completed that just count something and
pay on their steps: the minigames, the constellations, New Power and the
DLC's Management. Those about an Abyss Cresset can be completed too, with
many others only when the player asks for them: the game pays them, but their
puzzles stay as they are in the world, and nobody has tried it in the running
game. The rest change a place in the world, are about an animal that is met
only there, or have a reward of their own that would be lost
(``journal_tables`` tells them apart). None is completed with which the game
would change to another character (``quest_guard``). The quests of the story
and the factions are in ``quest_edits``.
Nothing known is taken out and no level is raised. ``knowledge_rule`` says
which knowledge is left alone, and why. The DLC's is added only to a save that
may use the DLC. Knowledge has not been tried in the running game yet.
"""
from __future__ import annotations

import logging
import struct
from collections import Counter
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

from cdumm.engine import journal_tables as J
from cdumm.engine import quest_edits as QE
from cdumm.engine import quest_finish as QF
from cdumm.engine import save_alerts as A
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_knowledge as K
from cdumm.engine.dlc_gate import DlcAccess
from cdumm.engine.knowledge_rule import (
    AHEAD,
    COUNTED,
    QUEST,
    WAITED,
    Early,
    early,
)
from cdumm.engine.mod_maker_data import BadValue
from cdumm.engine.save_quests import TRACK, SaveQuests
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["ALL", "CARD", "CATCH_UP", "END", "KNOW", "MANY", "ON", "OPEN",
           "QUEST_SLOTS", "READY", "SEALED", "TRACK", "JournalEdits",
           "Sealed", "completed"]

#: the first part of the Journal's cards in the save editor
CARD = "journal/"
#: the one setting of a card: it is there when the choice is made. Its value
#: says whether the player made it, it came with knowledge that teaches it, or
#: it was unlocked together with everything else
ON = "on"
_PICKED, _CAME_WITH, _WITH_ALL = 1, 2, 3
#: the setting of a tile that was chosen with many. It goes over the one
#: above, until the tile is chosen by itself again. Its value is the card
#: they were chosen on, 0 for all cards
_WITH_CARD = "with card"
#: what comes before the key of a tile, or of a piece of knowledge
OPEN, READY, KNOW = f"{CARD}open/", f"{CARD}ready/", f"{CARD}know/"
END = f"{CARD}end/"
_OF_TILES = (OPEN, READY, END)
#: and what comes before a card for all its tiles that were chosen at once,
#: 0 for all cards: one line of the list of changes
SEALED = f"{CARD}sealed/"
CATCH_UP = f"{CARD}catchup"
#: and before that of a first-page group, for all its new entries together
MANY = f"{CARD}many/"
#: the same for all that was unlocked at once
ALL = f"{MANY}all"
#: from how many on they are together in the list of changes
_MANY = 4

#: the cards of quests that are completed or start anew
_OF_QUESTS = (QE.FINISH, QE.RESTART)

#: how a tile or a step is
ABSENT, LOCKED, RUNNING, WAITING, COMING, DONE = (
    "absent", "locked", "running", "waiting", "coming", "done")

_QUESTS, _KNOWLEDGE, _INVENTORY = (
    "QuestSaveData", "KnowledgeSaveData", "InventorySaveData")
_ROWS = "_missionStateList"
_RUNS, _FINISHED = 2, 5
#: the marks of a row, numbers of the game's strings: it was started, and it
#: was finished. The third, that its reward was paid, is only the game's.
_START, _END = J.START, QF.OVER
#: (kind, size) of everything that is read or written, by what it is for
_SCHEMA = {
    _QUESTS: {
        _QUESTS: {_ROWS: (6, 0), "_questStateList": (6, 0),
                  "_stageStateData": (6, 0)},
        "MissionStateData": {
            "_key": (0, 4), "_state": (2, 1), "_uiState": (2, 1),
            "_branchedTime": (0, 8), "_completedTime": (0, 8),
            "_delayedTime": (0, 8), "_delayedFromMissionKey": (0, 4),
            "_usedTagList": (3, 4), "_completeCount": (0, 4),
            "_newAlarm": (0, 1)},
        "QuestStateData": {"_questKey": (0, 4), "_state": (2, 1),
                           "_branchedTime": (0, 8), "_completedTime": (0, 8)},
        "StageStateData": {"_branchedTime": (0, 8),
                           "_completedTime": (0, 8)}},
    _KNOWLEDGE: {
        _KNOWLEDGE: {"_list": (6, 0)},
        "KnowledgeElementSaveData": {
            "_key": (0, 4), "_level": (0, 4), "_learnedFieldTime": (0, 8),
            "_isNewMark": (0, 1)}},
    _INVENTORY: {
        _INVENTORY: {"_inventorylist": (6, 0)},
        "InventoryElementSaveData": {"_inventoryKey": (0, 2),
                                     "_itemList": (6, 0)}},
}
#: the slots for quest items, which can't be made more
QUEST_SLOTS = 300

#: Why a part of the save can't be changed. This and the next are the keys of
#: texts: the game hasn't come to a challenge, there is no room for its reward
#: or its artifact, the bag isn't known, and no more items can be put in.
_UNKNOWN = "save.quests.part_unknown"
_EARLY = "save.quests.too_early"
_NO_ITEMS = "save.quests.no_room_quest_items"
_NO_PLACE = "save.quests.no_room_artifact"
_BAG_FIRST = "save.quests.bag_room_unknown"
_FEW = "save.quests.too_few_numbers_artifact"
#: Texts that others use by these names (``__getattr__``): ``_EARLY`` in a few
#: words, and that for a full bag.
_TEXTS = {"EARLY": "save.quests.short_too_early",
          "NO_ROOM": "save.quests.short_no_room"}
EARLY: str
NO_ROOM: str
#: why a challenge has to be played: a few words, the whole sentence, and
#: the same for many
_PLAY = {
    J.PLACE: ("save.quests.short_place", "save.quests.play_place",
              "save.quests.play_places"),
    J.ANIMAL: ("save.quests.short_animal", "save.quests.play_animal",
               "save.quests.play_animals"),
    J.OWN: ("save.quests.short_reward", "save.quests.play_reward",
            "save.quests.play_rewards"),
    J.UNSURE: ("save.quests.short_unsure", "save.quests.play_unsure",
               "save.quests.play_unsure_all")}
#: what the rule can say of knowledge that was fine to add, once a quest is
#: taken back or starts anew
_BY_QUESTS = (QUEST, WAITED, AHEAD, COUNTED)


def __getattr__(name: str) -> str:
    """The texts in ``_TEXTS``, in the language of the moment."""
    if name in _TEXTS:
        return tr(_TEXTS[name])
    raise AttributeError(name)


@dataclass(frozen=True)
class Sealed:
    """What it means to complete many challenges at once."""

    #: how many the game finishes on the next load, and how many are ready
    #: for the player to finish
    ended: int = 0
    ready: int = 0
    #: how many slots of the bag their rewards take
    slots: int = 0
    #: how many have no room, how many more besides that are ready to finish
    #: and stay so, and how many more slots it takes for all of them
    full: int = 0
    kept: int = 0
    lacks: int = 0
    #: how many of ``full`` are about an Abyss Cresset
    full_cressets: int = 0
    #: how the bag gets room for all that is completed then
    space: QF.Space = field(default_factory=QF.Space)
    #: how many slots at the start of the bag count, when it has more, or 0
    first: int = 0
    #: how many are finished, and how many are chosen already or on their way
    done: int = 0
    there: int = 0
    #: how many the game hasn't come to, and how many can only be played
    early: int = 0
    play: int = 0
    #: how many without a sealed artifact are completed too, or could be
    plain: int = 0
    more: int = 0
    #: how many about an Abyss Cresset are completed too, or could be
    cressets: int = 0
    unlit: int = 0
    #: how many only the DLC has, which can't be used
    dlc: int = 0
    #: how many others are left out, and why
    other: tuple[tuple[int, str], ...] = ()


class JournalEdits:
    """The Journal of an open save, with the changes in it. ``edits`` is the
    save editor's own (``(card, setting) -> value``); only the Journal's
    cards in it are read and changed here.

    ``no_number`` says why no more items can be put in the save, or "", and
    ``learned`` which knowledge other parts put in with the edits given.
    ``adds`` is the same for one piece of it, and gives the level or 0: what
    another part adds isn't added here too. ``item`` gives the title of an
    item, and ``bag`` what the player has with the other changes, or had
    without any (``quest_edits``)."""

    def __init__(self, body: F.Body, book: J.JournalBook,
                 edits: dict[tuple[str, str], int], dlc: DlcAccess,
                 no_number: Callable[[], str] = lambda: "",
                 learned: Callable[[Mapping[tuple[str, str], int]], set[int]]
                 = lambda _edits: set(),
                 item: Callable[[int], str] = lambda _key: "",
                 adds: Callable[[int, Mapping[tuple[str, str], int]], int]
                 = lambda _know, _edits: 0,
                 bag: Callable[[bool], QF.Bag | None] = lambda _was: None):
        self.book = book
        self.dlc = dlc
        #: the challenges, None when the game's tables couldn't be read
        self.categories = book.categories(dlc.open)
        self._edits = edits
        self._no_number, self._learned = no_number, learned
        self._adds = adds
        #: a part of the save -> why it can't be changed, the key of a text
        self._shut: dict[str, str] = {}
        self._rows: dict[int, F.Obj] = {}
        self._quests: dict[int, int | None] = {}
        self._known: set[int] = set()
        self._levels: dict[int, int] = {}
        self._held: set[int] = set()
        #: those of these that can be taken out: just the one, and right
        #: among the quest items
        self._loose: set[int] = set()
        self._taken: set[int] = set()
        for part, read in ((_QUESTS, self._read_rows),
                           (_KNOWLEDGE, self._read_known),
                           (_INVENTORY, self._read_items)):
            try:
                _check(body, part)
                read(body)
            except (F.UnknownSave, LookupError, AttributeError, TypeError
                    ) as e:
                logger.info("save journal: %s not read: %s", part, e)
                self._shut[part] = _UNKNOWN
        cards = [c for g in self.categories or () for c in g.cards]
        #: tile -> its card, and by its key
        self.card_of = {t.key: c for c in cards for t in c.tiles}
        self._tiles = {t.key: t for c in cards for t in c.tiles}
        #: those that the game finishes on the next load as it is
        self._coming = {k for k, t in self._tiles.items()
                        if self.was(t) == COMING}
        self._bag = bag
        quests = book.quests(dlc.open)
        #: the main and the faction quests, None like the challenges
        self.quests = SaveQuests(
            quests, None if self.quests_note else body.block(_QUESTS),
            self._quests, self._rows, edits) if quests is not None else None
        #: the quests to complete or to start anew, None like the others
        self.work: QE.QuestEdits | None = None
        if self.quests is not None:
            of_dlc = book.quests_dlc
            self.work = self.quests.work = QE.QuestEdits(
                self.quests, body, dlc, self._bag_for_quests(), item,
                () if dlc.open or of_dlc is None else
                [q.story for k, q in of_dlc.quests.items()
                 if k not in quests.quests],
                of_dlc.works.flow if of_dlc is not None
                and of_dlc is not quests and of_dlc.works else None,
                lambda was: [t.key for t in self._to_come(
                    {} if was else self._edits)])
        #: the notifications, or None when they can't be read
        self.alerts = self._read_alerts(body, item)
        #: an entry -> those that teach it
        self._teachers: dict[int, list[int]] = {}
        for e in (book.entries or {}).values():
            for p in e.partners:
                self._teachers.setdefault(p, []).append(e.key)
        #: an entry -> its group of the first page
        self._top = {k: g for g in book.tops for k in self.entries_in(g)}
        #: what every game starts with, which the save doesn't say
        self._start = {k for k, e in (book.entries or {}).items()
                       if e.default and (dlc.open or not e.dlc)}

    # -- the save as it was read ----------------------------------------

    def _read_rows(self, body: F.Body) -> None:
        q = body.block(_QUESTS)
        rows = {x.int("_key"): x for x in _items(q, _ROWS)}
        if None in rows or len(rows) != len(q.list(_ROWS)):
            raise F.UnknownSave("a challenge without a key or twice")
        self._quests = {x.int("_questKey"): x.int("_state")
                        for x in q.list("_questStateList")}
        self._rows = rows

    def _read_known(self, body: F.Body) -> None:
        for x in _items(body.block(_KNOWLEDGE), "_list"):
            key = x.int("_key")
            if key is None or key in self._known:
                raise F.UnknownSave("knowledge without a key or twice")
            self._known.add(key)
            self._levels[key] = x.int("_level", 1)

    def _read_items(self, body: F.Body) -> None:
        if not I.knows(body.types):
            raise F.UnknownSave("new items are stored differently")
        _nth, bag = _quest_bag(body)
        self._taken = {x.int("_slotNo", 0) for x in _items(bag, "_itemList")}
        held = Counter(x.int("_itemKey")
                       for x in body.block(_INVENTORY).walk()
                       if x.type.name == "ItemSaveData")
        self._held = set(held)
        self._loose = {k for x in _items(bag, "_itemList")
                       if held[k := x.int("_itemKey")] == 1
                       and x.int("_stackCount", 1) == 1}

    def _read_alerts(self, body: F.Body, item: Callable[[int], str]
                     ) -> list[A.Alert] | None:
        entries = self.book.entries or {}
        steps = self.quests.book.names if self.quests else {}
        more = self.book.quests_dlc
        try:
            return A.read_alerts(body, A.Names(
                lambda k: entries[k].name if k in entries else "",
                lambda k: steps.get(k) or (
                    A.OF_THE_DLC if more and k in more.names else ""), item))
        except F.UnknownSave as e:
            logger.info("save journal: the notifications not read: %s", e)
            return None

    def _bag_for_quests(self) -> Callable[..., QF.Bag | None]:
        """What the player has, less the places and numbers that the sealed
        artifacts take, and with the rewards of challenges to come. The same
        one as long as it is the same."""
        held: dict[bool, tuple] = {}

        def now(was: bool = False) -> QF.Bag | None:
            got, edits = self._bag(was), {} if was else self._edits
            if got is None:
                return None
            come = self._to_come(edits)
            n, more, pay = len(self._artifacts(edits)), \
                self._quest_slots(come), self._rewards(come)
            if not n and not more and not pay:
                return got
            old = held.get(was)
            if old is None or old[0] is not got or old[1:4] != (n, more, pay):
                held[was] = old = got, n, more, pay, replace(
                    got, quest_room=got.quest_room - n - more, coming=pay,
                    numbers=max(0, got.numbers - n),
                    room=got.room - QF.slots_with(got, pay))
            return old[4]
        return now

    def plan(self) -> QF.Finish:
        """What the quests that are completed take."""
        return self.work.plan() if self.work is not None else QF.Finish()

    def planned(self, key: int, state: int | None) -> int | None:
        """How a step will be with the quests that are chosen."""
        return self.work.planned(key, state) if self.work is not None \
            else state

    # -- challenges -----------------------------------------------------

    @property
    def quests_note(self) -> str:
        """Why no challenge can be changed, or ""."""
        return self._why_shut(_QUESTS)

    def _why_shut(self, part: str) -> str:
        """Why a part of the save can't be changed, or ""."""
        return tr(self._shut[part]) if part in self._shut else ""

    def _state(self, key: int) -> int | None:
        x = self._rows.get(key)
        return x.int("_state") if x is not None else None

    def is_on(self, card: str) -> bool:
        """Whether a change is made."""
        return (card, ON) in self._edits

    def tile(self, key: int) -> J.Tile:
        return self._tiles[key]

    def chosen(self, tile: J.Tile) -> str:
        """The card of the change to this tile, or ""."""
        return next((f"{c}{tile.key}" for name in (_WITH_CARD, ON)
                     for c in _OF_TILES
                     if (f"{c}{tile.key}", name) in self._edits), "")

    def was(self, tile: J.Tile) -> str:
        """How a tile is in the save as it was read."""
        state = self._state(tile.key)
        if state == _FINISHED:
            # the game never leaves a step open, so this was done here
            return COMING if tile.plain and any(
                self._state(s.key) != _FINISHED
                for s in tile.steps if not s.optional) else DONE
        if state != _RUNS or not tile.steps:
            return ABSENT
        if not tile.sealed:
            return RUNNING if any(
                (x := self._rows.get(s.key)) is not None
                and x.int("_uiState") == 1 for s in tile.steps) else LOCKED
        if self._state(tile.steps[0].key) != _FINISHED:
            return LOCKED
        if self._state(tile.steps[-1].key) != _RUNS or not all(
                self._state(s.key) == _FINISHED or s.optional
                for s in tile.steps[1:-1]):
            return RUNNING
        # without its artifact the game takes the last step for done
        return COMING if not self._shut.get(_INVENTORY) \
            and tile.sealed_item is not None \
            and tile.sealed_item.key not in self._held else WAITING

    def tile_state(self, tile: J.Tile) -> str:
        """How it is with the changes: ``WAITING`` for the player to use the
        artifact, ``COMING`` when the game finishes it on the next load, or
        one of the others."""
        card = self.chosen(tile)
        return COMING if card.startswith(END) else RUNNING if card.startswith(OPEN) \
            else WAITING if card.startswith(READY) else self.was(tile)

    def step_state(self, tile: J.Tile, step: J.Step) -> str:
        """``DONE``, ``RUNNING`` or ``LOCKED``, with the changes."""
        card, was = self.chosen(tile), self.was(tile)
        now = self._state(step.key)
        if tile.plain and COMING in (was, self.tile_state(tile)):
            return LOCKED if step.optional and now != _FINISHED else DONE
        if was == DONE or now == _FINISHED \
                or card and step is tile.steps[0] \
                or card.startswith((READY, END)) \
                and step is not tile.steps[-1] \
                or self.is_on(CATCH_UP) \
                and step.key in self.catch_up_steps():
            return DONE
        if card.startswith((READY, END)):
            return RUNNING
        if card.startswith(OPEN):
            return RUNNING if step.key in dict(tile.steps[0].starts) \
                else LOCKED
        return RUNNING if was in (RUNNING, WAITING, COMING) \
            and now == _RUNS \
            and self._rows[step.key].int("_uiState") == 1 else LOCKED

    def count(self, step: J.Step) -> int:
        """How far a step has come. For one that runs only: a finished one
        can hold any number."""
        x = self._rows.get(step.key)
        return min(x.int("_completeCount", 0), step.goal) \
            if x is not None else 0

    def finished(self, tiles: Iterable[J.Tile]) -> tuple[int, int]:
        """How many of these are finished, and how many there are."""
        done = [self.was(t) == DONE for t in tiles]
        return sum(done), len(done)

    def percent(self, category: J.Category) -> int:
        done, n = self.finished(t for c in category.cards for t in c.tiles)
        return 100 * done // n if n else 0

    def _why_tile(self, card: str) -> str:
        """Why a tile can't be opened, made ready or completed, or ""."""
        why = self._why_change(card)
        if why:
            return why
        tile = self._tiles[_number(card)]
        if card.startswith(END):
            return self._why_pay(tile) if tile.gifts else ""
        if tile.sealed_item.key in self._held:
            return ""
        if self._quest_items(tile, self.plan()) >= QUEST_SLOTS:
            return tr(_NO_PLACE)
        why = "" if self.chosen(tile).startswith((OPEN, READY)) \
            else self._no_number()
        bag = self._bag(False) if why else None
        return why if bag is None or bag.shut else tr(_FEW)

    def _why_change(self, card: str) -> str:
        """The same, but for the room in the bags."""
        tile = self._tiles.get(_number(card))
        if tile is None:
            return tr("save.quests.no_such_challenge")
        if self.quests_note:
            return self.quests_note
        was = self.was(tile)
        if was == DONE:
            return tr("save.quests.challenge_finished")
        if not tile.sealed:
            return self._why_plain(tile, was, card)
        if tile.sealed_item is None or not all(s.bare for s in tile.steps):
            return tr("save.quests.cant_open")
        if self._is_early(tile):
            return tr(_EARLY)
        if was == COMING and not card.startswith(READY):
            return self._on_load(tile)
        if card.startswith(END):
            return self._why_end(tile)
        if was == WAITING:
            return tr("save.quests.ready_already")
        if card.startswith(OPEN):
            if was == RUNNING:
                return tr("save.quests.open_already")
            why = self._why_start(tile)
            if why:
                return why
        return "" if tile.sealed_item.key in self._held \
            else self._why_shut(_INVENTORY)

    def _is_early(self, tile: J.Tile) -> bool:
        """Whether nothing but that the game hasn't come to a tile yet keeps
        it from being changed."""
        was = self.was(tile)
        if self.quests_note or was == DONE:
            return False
        if tile.sealed:
            return tile.sealed_item is not None \
                and all(s.bare for s in tile.steps) and (
                    was == ABSENT or was == LOCKED and self._state(
                        tile.steps[0].key) != _RUNS
                    or self._quests.get(self.card_of[tile.key].key) != _RUNS)
        return not tile.play and was != COMING and (
            was == ABSENT
            or self._quests.get(self.card_of[tile.key].key) != _RUNS)

    @staticmethod
    def _on_load(tile: J.Tile) -> str:
        return tr("save.quests.ends_on_load_reward") if tile.rewards \
            else tr("save.quests.ends_on_load")

    def _why_plain(self, tile: J.Tile, was: str, card: str) -> str:
        """The same for a tile that isn't sealed."""
        if tile.play:
            return tr(_PLAY[tile.play][1])
        if was == COMING:
            return self._on_load(tile)
        if self._is_early(tile):
            return tr(_EARLY)
        if not card.startswith(END):
            return tr("save.quests.not_sealed")
        return self.work.why_tiles((tile.key,)) if self.work is not None \
            else QE.NOT_READ

    def short_why(self, tile: J.Tile) -> str:
        """Why a tile can't be completed in a few words, or "". The whole
        reason is that of :meth:`why_not`."""
        if self.tile_state(tile) in (DONE, COMING):
            return ""
        why = self.why_not(f"{END}{tile.key}")
        if not why:
            return ""
        if not tile.sealed and tile.play:
            return tr(_PLAY[tile.play][0])
        return tr("save.quests.short_too_early") if self._is_early(tile) \
            else tr("save.quests.short_no_room") \
            if self.lacks_only_room(tile) and self._slots_missing(tile) \
            else tr("save.quests.short_cant_complete")

    def lacks_only_room(self, tile: J.Tile) -> bool:
        """Whether nothing but the room for its reward keeps a tile from
        being completed, if anything does."""
        return not self._why_change(f"{END}{tile.key}")

    @staticmethod
    def why_played(tiles: Iterable[J.Tile]) -> str:
        """Why most of these have to be done in the game, or ""."""
        n = Counter(t.play for t in tiles if not t.sealed and t.play)
        return next((tr(_PLAY[k][2]) for k, _n in n.most_common(1)), "")

    def _why_end(self, tile: J.Tile) -> str:
        """Why the game can't be left to finish a tile, or ""."""
        if self._shut.get(_INVENTORY):
            return self._why_shut(_INVENTORY)
        if tile.gifts is None:
            return tr("save.quests.pays_unknown")
        if tile.sealed_item.key in self._held - self._loose:
            return tr("save.quests.cant_take_artifact")
        return ""

    # -- rewards of what is completed -----------------------------------

    def _to_come(self, edits: Mapping[tuple[str, str], int]
                 ) -> list[J.Tile]:
        """The tiles that the game finishes on the next load."""
        chosen = {t.key: how for t, how in self._chosen(edits)}
        return [self._tiles[k] for k in sorted(self._coming | chosen.keys())
                if chosen.get(k, END) == END]

    @staticmethod
    def _rewards(tiles: Iterable[J.Tile]) -> dict[int, tuple[int, int]]:
        """What these pay, as ``quest_finish.Bag.coming`` has it."""
        out: dict[int, tuple[int, int]] = {}
        for t in tiles:
            for thing, n in t.gifts or ():
                if thing.key != QF.COPPER and thing.bag == I.BAG:
                    out[thing.key] = (out.get(thing.key, (0,))[0] + n,
                                      thing.stack)
        return out

    @staticmethod
    def _quest_slots(tiles: Iterable[J.Tile]) -> int:
        """How many slots of the quest items the rewards of these take at
        the most."""
        return sum(-(-n // thing.stack) for t in tiles
                   for thing, n in t.gifts or () if thing.bag == I.QUEST_BAG)

    def _quest_items(self, but: J.Tile | None = None,
                     plan: QF.Finish | None = None,
                     come: Iterable[J.Tile] | None = None) -> int:
        """How many slots of the quest items are taken with the changes: the
        artifacts, but not that of ``but``, the quests in ``plan``, and the
        rewards of what is to ``come``, by default what the game finishes."""
        return len(self._taken) + len(self._artifacts(self._edits, but)) \
            + (plan.quest_slots if plan is not None else 0) \
            + self._quest_slots(self._to_come(self._edits) if come is None
                                else come)

    def _pay(self, tiles: Iterable[J.Tile], bag: QF.Bag,
             plan: QF.Finish | None = None) -> int:
        """How many new slots of the bag the rewards of these take, with
        those of the quests in ``plan``: they go on the same stacks."""
        return QF.slots_with(bag, self._rewards(tiles),
                             plan.moves if plan is not None else ())

    def _space(self, tiles: Iterable[J.Tile], bag: QF.Bag,
               plan: QF.Finish) -> QF.Space:
        """How the bag gets room for the rewards of these and of the quests
        in ``plan``. Nothing moves when nothing is completed here."""
        tiles = list(tiles)
        if not plan.steps and all(t.key in self._coming for t in tiles):
            bag = replace(bag, movable=0, chest=0)
        return QF.space(bag, self._pay(tiles, bag, plan), plan,
                        self._pay(tiles, bag))

    def space(self) -> QF.Space:
        """The same for all that is completed with the changes."""
        bag = self._bag(False)
        return self._space(self._to_come(self._edits), bag, self.plan()) \
            if bag is not None else QF.Space()

    def space_with(self, key: int) -> QF.Space:
        """:meth:`space` when the challenge ``key`` is completed too."""
        bag, tiles = self._bag(False), self._to_come(self._edits)
        if bag is None:
            return QF.Space()
        return self._space([*tiles, *(t for t in (self.tile(key),)
                                      if t not in tiles)], bag, self.plan())

    def still_moves(self) -> tuple[set[int], set[int]] | None:
        """The items that quests which aren't over take, and those that
        quests and challenges give, or None when that can't be told."""
        if self.work is None or self.work.shut or self.categories is None:
            return None
        takes, gives = self.work.still_moves()
        return takes, gives | {
            thing.key for t in self._tiles.values() if self.was(t) != DONE
            for thing, _n in t.gifts or ()}

    def pay_slots(self) -> int:
        """How many free slots of the bag have to stay for the rewards of
        challenges, besides what the plan of the quests says."""
        tiles = self._to_come(self._edits)
        bag = self._bag(False) if tiles else None
        return self._pay(tiles, bag) if bag is not None else 0

    def _to_come_with(self, tile: J.Tile) -> list[J.Tile]:
        return list({t.key: t for t in (
            *self._to_come(self._edits), tile)}.values())

    def _lacks_quest_slots(self, tile: J.Tile) -> bool:
        """Whether the reward of a tile has no room with the quest items."""
        return bool(self._quest_slots((tile,))) and self._quest_items(
            tile, self.plan(), self._to_come_with(tile)) > QUEST_SLOTS

    def _slots_missing(self, tile: J.Tile) -> int:
        """How many slots of the bag the reward of a tile lacks, when that is
        what keeps it from being completed."""
        bag = self._bag(False)
        if bag is None or not tile.gifts or self._lacks_quest_slots(tile):
            return 0
        return self._space(self._to_come_with(tile), bag, self.plan()).lacks

    def _why_pay(self, tile: J.Tile) -> str:
        """Why there is no room for the reward of a tile, or ""."""
        bag = self._bag(False)
        if bag is None:
            return tr("save.quests.bag_room_unknown_sealed") if tile.sealed \
                else tr(_BAG_FIRST)
        if self._lacks_quest_slots(tile):
            return tr(_NO_ITEMS)
        lacks = self._slots_missing(tile)
        return "" if not lacks else QE.sentences(
            trn("save.quests.bag_full_sealed" if tile.sealed
                else "save.quests.bag_full", lacks), QE.only_first(bag))

    def _why_rewards(self) -> str:
        """Why the changes can't be saved for the rewards of challenges, or
        "". The bag may have changed since they were chosen."""
        tiles = self._to_come(self._edits)
        bag = self._bag(False) if tiles else None
        if bag is None:
            return ""
        plan = self.plan()
        if self._quest_slots(t for t in tiles if t.key not in self._coming) \
                and self._quest_items(None, plan, tiles) > QUEST_SLOTS:
            return tr("save.quests.challenges_no_quest_slots")
        lacks = self._space(tiles, bag, plan).lacks
        if not lacks:
            return ""
        if all(t.key in self._coming for t in tiles):
            was = self._bag(True)
            if self._space(tiles, was, QF.Finish()).lacks:
                return ""                   # it was that full before
            return trn("save.quests.challenges_before_no_room", lacks)
        return QE.sentences(trn("save.quests.challenges_no_room", lacks),
                            QE.only_first(bag))

    def _why_numbers(self) -> str:
        """Why the changes can't be saved for the numbers of new items, or
        ""."""
        n, more = len(self._artifacts(self._edits)), self.plan().new_things
        bag = self._bag(False) if n else None
        if bag is None or n + more <= bag.numbers:
            return ""
        return bag.shut or trn(
            "save.quests.needs_numbers_quests" if more
            else "save.quests.needs_numbers", n + more,
            left=f"{bag.numbers:,}")

    # -- many at once ---------------------------------------------------

    def finish_sealed(self, card: int = 0, end: bool = True,
                      more: bool = False, keep: bool = False,
                      cressets: bool = False) -> Sealed:
        """Complete every sealed challenge there is, or those of one card,
        as far as their rewards have room in the bag. Without ``end`` they are
        only made ready to finish, which is also done for those that CDUMM
        can't have completed. With ``more`` those that aren't sealed are
        completed too, where the game can be left to do it, and with
        ``cressets`` those about an Abyss Cresset, after all the others, so
        they never take the room of one. It is one change,
        in place of an earlier one for the same card or of any for all cards,
        and goes over what was chosen for a tile by itself. What was made
        ready before and has no room now stays ready. With ``keep`` those that
        are completed already stay so too, and come first in line for the
        room."""
        if self.quests_note:
            raise BadValue(self.quests_note)
        tiles = sorted((t for k, t in self._tiles.items()
                        if card in (0, self.card_of[k].key)),
                       key=lambda t: t.cresset)
        for at in [at for at, v in self._edits.items()
                   if at[1] == _WITH_CARD and card in (0, v)
                   and not (end and at[0].startswith(READY))
                   and not (keep and at[0].startswith(END))]:
            del self._edits[at]

        def choose(how: str, t: J.Tile) -> None:
            for x in _OF_TILES:
                self._edits.pop((f"{x}{t.key}", _WITH_CARD), None)
            self._edits[f"{how}{t.key}", _WITH_CARD] = card
        plan, bag = self.plan(), self._bag(False)
        to_come = self._to_come(self._edits)
        before = self._pay(to_come, bag, plan) if bag is not None else 0
        n: Counter[str] = Counter()
        other: Counter[str] = Counter()
        full: list[J.Tile] = []
        for t in tiles:
            now = self.tile_state(t)
            if now == DONE:
                n["done"] += 1
            elif not t.sealed and not t.plain:
                n["play"] += 1
            elif t.plain and now != COMING \
                    and (why := self._why_change(f"{END}{t.key}")):
                if self._is_early(t):
                    n["early"] += 1
                else:
                    other[why] += 1
            elif t.plain and now != COMING \
                    and not (cressets if t.cresset else more):
                n["unlit" if t.cresset else "more"] += 1
            elif now == COMING or now == WAITING and not end:
                n["there"] += 1
            elif t.plain and not t.gifts:       # it needs no room
                to_come.append(t)
                choose(END, t)
                n["ended"] += 1
                n["cressets" if t.cresset else "plain"] += 1
            elif t.plain and bag is None:
                other[tr(_BAG_FIRST)] += 1
            elif (end or t.plain) and bag is not None \
                    and not self._why_change(f"{END}{t.key}"):
                if self._quest_slots((t,)) and self._quest_items(
                        t, plan, [*to_come, t]) > QUEST_SLOTS:
                    other[tr(_NO_ITEMS)] += 1
                elif not self._space([*to_come, t], bag, plan).lacks:
                    to_come.append(t)
                    choose(END, t)
                    n["ended"] += 1
                    n["plain"] += t.plain and not t.cresset
                    n["cressets"] += t.cresset
                else:
                    full.append(t)
                    n["kept"] += now == WAITING
                    n["full_cressets"] += t.cresset
            elif now == WAITING:
                n["there"] += 1
            elif why := self._why_change(f"{READY}{t.key}") \
                    or self._no_place(t, plan, bag):
                if self._is_early(t):
                    n["early"] += 1
                else:
                    other[why] += 1
            else:
                choose(READY, t)
                n["ready"] += 1
        if not self.dlc.open and not card:
            n["dlc"] = sum((t.sealed or t.plain) and t.dlc
                           for g in self.book.with_dlc or ()
                           for c in g.cards for t in c.tiles)
        return Sealed(
            slots=self._pay(to_come, bag, plan) - before
            if to_come and bag else 0, full=len(full) - n["kept"],
            lacks=self._space([*to_come, *full], bag, plan).lacks
            if full else 0, space=self._space(to_come, bag, plan)
            if bag is not None else QF.Space(),
            first=bag.first if bag else 0, other=tuple(
                (k, why) for why, k in other.most_common()), **n)

    def _no_place(self, tile: J.Tile, plan: QF.Finish, bag: QF.Bag | None
                  ) -> str:
        """Why a sealed artifact can't be added besides the others, or "".
        Quick enough for many."""
        if tile.sealed_item.key in self._held:
            return ""
        if self._quest_items(tile, plan) >= QUEST_SLOTS:
            return tr(_NO_PLACE)
        n = len(self._artifacts(self._edits, tile))
        if bag is None:
            return self._no_number()
        return bag.shut or tr(_FEW) \
            if n + plan.new_things >= bag.numbers else ""

    def look_ahead(self, card: int = 0, end: bool = True,
                   more: bool = False, cressets: bool = False) -> Sealed:
        """What :meth:`finish_sealed` would do, without doing it."""
        # the quests go by the same edits, so they are put back into them
        mine = dict(self._edits)
        try:
            return self.finish_sealed(card, end, more, cressets=cressets)
        finally:
            self._edits.clear()
            self._edits.update(mine)

    def has_sealed(self, card: int = 0) -> bool:
        """Whether many were chosen at once, on a card or on all."""
        return any(name == _WITH_CARD and v == card
                   for (_c, name), v in self._edits.items())

    def came_with_many(self, tile: J.Tile) -> bool:
        """Whether a tile was chosen with many, and not by itself."""
        card = self.chosen(tile)
        return bool(card) and (card, _WITH_CARD) in self._edits

    def _why_start(self, tile: J.Tile) -> str:
        """Why the steps after the first can't just be started, or ""."""
        of = {s.key: s for s in tile.steps}
        first = [of.get(k) for k, _together in tile.steps[0].starts]
        if not first or any(s is None or s.kind != J.PLAIN for s in first):
            return tr("save.quests.find_artifact")
        for s in first:
            x = self._rows.get(s.key)
            if x is not None and (x.int("_state") == _FINISHED
                                  or x.int("_completeCount", 0) >= s.goal):
                return tr("save.quests.find_artifact_or_ready")
        return ""

    def new_items(self) -> int:
        """How many items the changes put in the save."""
        return len(self._artifacts(self._edits)) + self.plan().new_things

    def _artifacts(self, edits: Mapping[tuple[str, str], int],
                   but: J.Tile | None = None) -> list[I.Offer]:
        """The sealed artifacts these edits put with the quest items."""
        return [t.sealed_item for t, how in self._chosen(edits)
                if t is not but and how != END and t.sealed_item
                and t.sealed_item.key not in self._held]

    def _chosen(self, edits: Mapping[tuple[str, str], int]
                ) -> list[tuple[J.Tile, str]]:
        """The tiles to change, and what to do with each: OPEN, READY or
        END."""
        out: dict[int, str] = {}
        for which in (ON, _WITH_CARD):
            out |= {_number(c): next(h for h in _OF_TILES if c.startswith(h))
                    for c, name in edits
                    if name == which and c.startswith(_OF_TILES)}
        return [(self._tiles[k], how) for k, how in out.items()]

    # -- catching up ----------------------------------------------------

    def catch_up_steps(self, edits: Mapping[tuple[str, str], int] | None
                       = None) -> set[int]:
        """The steps of The Abyss that only wait for something the player
        knows, or will know with these edits."""
        out: set[int] = set()
        if self.quests_note or self._shut.get(_KNOWLEDGE):
            return out
        edits = self._edits if edits is None else edits
        knows = self._known | self._learned(edits) | self.learned(edits)
        for t in self._tiles.values():
            if t.dlc or self.card_of[t.key].name != J.ABYSS \
                    or self._state(t.key) != _RUNS:
                continue
            left = {s.key for s in t.steps
                    if not s.optional and self._state(s.key) != _FINISHED}
            for s in t.steps:
                # the last one that is left would have to finish the
                # challenge, and only the game can do that
                if s.learns in knows and s.bare \
                        and self._state(s.key) == _RUNS \
                        and all(k in self._rows for k, _t in s.starts) \
                        and left - {s.key}:
                    out.add(s.key)
                    left.discard(s.key)
        return out

    # -- knowledge ------------------------------------------------------

    @property
    def knowledge_note(self) -> str:
        """Why no knowledge can be added, or ""."""
        return self._why_shut(_KNOWLEDGE) or (
            "" if self.book.sorted else early(self.book, next(iter(
                self.book.entries or {}), 0), None).why)

    def is_known(self, key: int) -> bool:
        return key in self._known or key in self._start \
            or self.is_on(f"{KNOW}{key}") or self.is_elsewhere(key)

    def level(self, key: int) -> int:
        """How much of an entry is known, 0 for nothing."""
        return self._levels.get(key, 0) or self._adds(key, self._edits) \
            or self.new_level(key) or int(key in self._start)

    def new_level(self, key: int) -> int:
        """The level at which an entry is added here, or 0."""
        return self.book.entries[key].level if self.is_new(key) else 0

    def is_new(self, key: int) -> bool:
        """Whether an entry is added here."""
        return self.is_on(f"{KNOW}{key}") and not self.is_elsewhere(key)

    def is_elsewhere(self, key: int) -> bool:
        """Whether the changes in another part add an entry."""
        return key not in self._known and self._adds(key, self._edits) > 0

    def in_game(self, key: int) -> bool:
        """Whether this game has the entry: the DLC's only with the DLC."""
        return not self.book.entries[key].dlc or self.dlc.open \
            or self.is_known(key)

    def groups_of(self, group: int) -> tuple[int, ...]:
        """A group, or for 0 all those of the first page."""
        return (group,) if group else self.book.tops

    def entries_in(self, group: int) -> list[int]:
        """The entries of a group and of those in it, in the game's
        order."""
        out, todo, seen = [], [group], set()
        while todo:
            key = todo.pop()
            g = self.book.groups.get(key)
            if g is None or key in seen:
                continue
            seen.add(key)
            out += g.entries
            todo += reversed(g.groups)
        return out

    def learned_of(self, group: int) -> tuple[int, int]:
        """How many of a group's entries are known, and how many there
        are."""
        keys = [k for k in self.entries_in(group) if self.in_game(k)]
        return sum(map(self.is_known, keys)), len(keys)

    def rule(self, key: int) -> Early:
        """Whether an entry may be added to this save, with what it
        teaches."""
        if key in self._known:
            return Early(tr("save.quests.know_already"))
        if key in (self.book.entries or {}) and self.is_elsewhere(key):
            return Early(tr("save.quests.know_elsewhere"))
        if self._shut.get(_KNOWLEDGE):
            return Early(self._why_shut(_KNOWLEDGE),
                         tr("save.quests.left_cant_change"))
        got = early(self.book, key,
                    None if self.quests_note else
                    lambda k: self.planned(k, self._state(k)), self.dlc.why)
        if self.work is not None and self.work.brings(key):
            return Early(tr("save.quests.know_with_quest"),
                         tr("save.quests.left_with_quests"))
        if got.why:
            return got
        return next((r for p in self.book.entries[key].partners
                     if not self.is_known(p) and (r := self.rule(p)).why),
                    got)

    def can_add(self, group: int = 0) -> list[int]:
        """What can be added at once in a group, or for 0 in all of them."""
        return [k for g in self.groups_of(group) for k in self.entries_in(g)
                if not self.is_known(k)
                and not (r := self.rule(k)).why and not r.alone]

    def left(self, group: int = 0) -> list[tuple[int, str, bool]]:
        """What isn't known and isn't added with all of a group: how many,
        why, and whether each can be added alone; the most first."""
        got = Counter(
            (r.many, not r.why) for g in self.groups_of(group)
            for k in self.entries_in(g)
            if self.in_game(k) and not self.is_known(k)
            and ((r := self.rule(k)).why or r.alone))
        return [(n, *what) for what, n in got.most_common()]

    def note(self, key: int) -> str:
        """What to know before an entry is added."""
        return QE.sentences(self.rule(key).warn, self.group_note([key]))

    def group_note(self, keys: Iterable[int]) -> str:
        """What happens in the game when these are added."""
        of = [self.book.entries[k] for k in keys]
        return QE.sentences(*(tr(text) for text, true in (
            ("save.quests.note_counted", any(e.counted for e in of)),
            ("save.quests.note_icons", any(e.on_map for e in of)),
            ("save.quests.note_stops", any(e.stops for e in of))) if true))

    # -- changing -------------------------------------------------------

    def why_not(self, card: str) -> str:
        """Why a change can't be made, or ""."""
        if card == CATCH_UP:
            return self.quests_note or self._why_shut(_KNOWLEDGE) or (
                "" if self.catch_up_steps() else
                tr("save.quests.no_step_for_nexus"))
        if card.startswith(_OF_TILES):
            return self._why_tile(card)
        if card.startswith(KNOW):
            return self.rule(_number(card)).why
        if card.startswith(TRACK) and self.quests is not None:
            return self.quests.why_track(_number(card))
        if self.work is not None:
            if card.startswith(QE.FINISH):
                return self.work.why_finish(_number(card))
            if card.startswith(QE.RESTART):
                return self.work.why_restart(_number(card))
        return tr("save.quests.no_such_choice")

    def set(self, card: str, on: bool) -> None:
        """Make a change or take it back. Raises :class:`BadValue` with the
        reason when it can't be made. A challenge is either opened, made
        ready or completed, and an entry that teaches others comes and goes
        with them."""
        if card.startswith(_OF_QUESTS) and self.work is not None:
            if not on:
                self.work.take_back(card)
            elif not self.is_on(card):
                (self.work.finish if card.startswith(QE.FINISH)
                 else self.work.restart)(_number(card))
            return
        if not on:
            self._drop(card)
            return
        if self.is_on(card):
            return
        why = self.why_not(card)
        if why:
            raise BadValue(why)
        if card.startswith(TRACK):
            # only one at a time, and the one the save has is no change
            self._drop(f"{TRACK}{self.quests.chosen()}")
            if _number(card) == self.quests.was_tracked:
                return
        elif card.startswith(_OF_TILES):
            self._drop(card)
        elif card.startswith(KNOW):
            for p in self.book.entries[_number(card)].partners:
                if not self.is_known(p):
                    self._edits[f"{KNOW}{p}", ON] = _CAME_WITH
        self._edits[card, ON] = _PICKED

    def _drop(self, card: str) -> None:
        if card.startswith(MANY):
            for c, how in [(c, v) for (c, _on), v in self._edits.items()
                           if c.startswith(KNOW)]:
                if how == _WITH_ALL if card == ALL else how != _WITH_ALL \
                        and self._top.get(_number(c), 0) == _number(card):
                    self._drop(c)
            return
        if card.startswith(SEALED):
            for at in [at for at, v in self._edits.items()
                       if at[1] == _WITH_CARD and v == _number(card)]:
                del self._edits[at]
            return
        if card.startswith(_OF_TILES):
            for how in _OF_TILES:
                for name in (ON, _WITH_CARD):
                    self._edits.pop((f"{how}{_number(card)}", name), None)
            return
        if self._edits.pop((card, ON), None) is None \
                or not card.startswith(KNOW):
            return
        key = _number(card)
        # one that teaches it can't be there without it
        for k in self._teachers.get(key, ()):
            self._drop(f"{KNOW}{k}")
        # and what only came with it goes too, unless another teaches it
        for p in self.book.entries[key].partners:
            if self._edits.get((f"{KNOW}{p}", ON)) == _CAME_WITH \
                    and not any(self.is_on(f"{KNOW}{k}")
                                for k in self._teachers[p]):
                self._drop(f"{KNOW}{p}")

    def add_all(self, group: int = 0) -> int:
        """Add what can be added in a group, or for 0 in all of them. Gives
        how many more are known then."""
        before = len(self._edits)
        for k in self.can_add(group):
            for new in (k, *self.book.entries[k].partners):
                # all of them were asked for, also one that another brings
                if not self.is_known(new):
                    self._edits[f"{KNOW}{new}", ON] = \
                        _PICKED if group else _WITH_ALL
        return len(self._edits) - before

    def new_in(self, group: int = 0) -> list[int]:
        """The entries that are added here, of a group or of all of them."""
        mine = self.learned(self._edits)
        return [k for k in mine if not group] or [
            k for k in self.entries_in(group) if k in mine]

    def take_back(self, group: int = 0) -> None:
        """Take back all that is added in a group, or for 0 in all."""
        for k in self.new_in(group):
            self._drop(f"{KNOW}{k}")

    def settle(self) -> int:
        """Drop what can't be there without a change that is gone: knowledge
        that was only safe to add because a quest was completed too, and then
        a catch up that has nothing left to do, as after the nexuses it was
        for were taken back. Gives how much knowledge went."""
        had, book = self.learned(self._edits), self.book
        for k in had:
            if (k in book.wanted or k in book.counts
                    or book.entries[k].kind == J.QUEST) and early(
                        book, k, None if self.quests_note else
                        lambda s: self.planned(s, self._state(s)),
                        self.dlc.why).about in _BY_QUESTS:
                self._drop(f"{KNOW}{k}")
        if self.is_on(CATCH_UP) and not self.catch_up_steps():
            del self._edits[CATCH_UP, ON]
        return len(had - self.learned(self._edits)) if had else 0

    def changes(self) -> list[tuple[str, str]]:
        """The changes, a card and a sentence each. Many entries of one
        first-page group are one of them, and so is all that was unlocked at
        once, and the challenges that were chosen together."""
        at = {f"{KNOW}{k}": ALL if self._edits[f"{KNOW}{k}", ON] == _WITH_ALL
              else f"{MANY}{self._top.get(k, 0)}"
              for k in self.learned(self._edits)}
        known = Counter(at.values())
        out: dict[str, str] = {}
        for (card, name), v in self._edits.items():
            if name == _WITH_CARD:
                out[f"{SEALED}{v}"] = self._sealed_text(v)
                continue
            if card.startswith(_OF_TILES) \
                    and self.chosen(self._tiles[_number(card)]) != card:
                continue                    # it was chosen with many after
            if not card.startswith(CARD) or card.startswith(_OF_QUESTS) \
                    or card.startswith(KNOW) and card not in at:
                continue
            many = at.get(card)
            if many == ALL:
                out[ALL] = trn("save.quests.line_knowledge_all", known[ALL])
            elif many and known[many] >= _MANY:
                g = self.book.groups.get(_number(many))
                n = f"{known[many]:,}"
                out[many] = tr("save.quests.line_knowledge_group",
                               group=g.name, n=n) if g else \
                    tr("save.quests.line_knowledge_other", n=n)
            else:
                out[card] = self.change_text(card)
        if self.work is not None:
            out |= self.work.changes()
        return list(out.items())

    def change_text(self, card: str) -> str:
        """A change as a line of the list of changes."""
        if card == CATCH_UP:
            return trn("save.quests.line_abyss", len(self.catch_up_steps()))
        key = _number(card)
        if card.startswith(TRACK):
            return self.quests.track_text(key)
        if card.startswith(KNOW):
            return tr("save.quests.line_knowledge",
                      name=self.book.entries[key].name)
        return tr("save.quests.line_challenge_opened"
                  if card.startswith(OPEN) else
                  "save.quests.line_challenge_ready"
                  if card.startswith(READY) else
                  "save.quests.line_challenge_done",
                  card=self.card_of[key].title, name=self._tiles[key].title)

    def _sealed_text(self, card: int) -> str:
        """The line for the challenges that were chosen together."""
        title = next((c.title for c in self.card_of.values()
                      if c.key == card), "")
        what = self.sealed_words(card)
        return tr("save.quests.line_challenges_of", card=title, what=what) \
            if title else tr("save.quests.line_challenges", what=what)

    def sealed_words(self, card: int) -> str:
        """How many were chosen together to do what."""
        done, ready = self.sealed_counts(card)
        if done and ready:
            return tr("save.quests.challenges_done_and_ready",
                      done=f"{done:,}", ready=f"{ready:,}")
        return trn("save.quests.challenges_done", done) if done \
            else trn("save.quests.challenges_ready", ready) if ready else ""

    def sealed_counts(self, card: int) -> tuple[int, int]:
        """How many were chosen together to be completed, and to be made
        ready."""
        n = Counter(c.startswith(END) for (c, name), v in self._edits.items()
                    if name == _WITH_CARD and v == card)
        return n[True], n[False]

    def uses_dlc(self) -> bool:
        """Whether a change that is made needs the DLC."""
        return any(self.book.entries[k].dlc
                   for k in self.learned(self._edits)) \
            or any(t.dlc for t, _how in self._chosen(self._edits)) \
            or self.quests is not None and self.quests.uses_dlc() \
            or self.work is not None and self.work.uses_dlc()

    def problem(self) -> str:
        """Why the changes can't be saved as they are, or ""."""
        return self._why_numbers() \
            or self.work is not None and self.work.problem() \
            or self._why_rewards()

    # -- writing --------------------------------------------------------

    def learned(self, edits: Mapping[tuple[str, str], int]) -> set[int]:
        """The knowledge these edits put in the list the skills are in. What
        another part puts there with them is left to it."""
        return {k for c, _on in edits if c.startswith(KNOW)
                and not self._adds(k := _number(c), edits)}

    def write(self, body: F.Body, edits: Mapping[tuple[str, str], int], *,
              counter: int, when: int, plan: QF.Finish | None = None
              ) -> dict[tuple, tuple]:
        """Put these edits into ``body``, a fresh reading of the same save
        in which every other part was changed already. ``counter`` and
        ``when`` are for new items, as ``save_items`` wants them. ``plan`` is
        :meth:`plan`, whose things for the bag are there already. What comes
        back are the differences there must be, as
        ``save_file.differences`` gives them."""
        out: dict[tuple, tuple] = {}
        tiles = self._chosen(edits)
        steps = self.catch_up_steps(edits) if (CATCH_UP, ON) in edits \
            else set()
        plan = self.plan() if plan is None else plan
        quests = any(c.startswith(_OF_QUESTS) for c, _on in edits)
        if tiles or steps or quests:
            rows = QE.RowList(body, _QUESTS, _ROWS, "MissionStateData",
                              "_key")
            if tiles or steps:
                _write_rows(body, rows, [
                    (t, how != OPEN, self.was(t) in (WAITING, COMING))
                    for t, how in tiles], steps)
            if quests:
                out |= self.work.write(body, rows, plan)
            out |= rows.differences()
        if self.quests is not None and self.quests.chosen(edits):
            out |= self.quests.write(body, edits)
        offers = [(o, 1) for o in self._artifacts(edits)] + [
            (t.offer, n) for k, n in plan.added.items() if k != QF.COPPER
            and (t := self.quests.book.works.things[k]).bag == I.QUEST_BAG]
        used = {t.sealed_item.key for t, how in tiles
                if how == END and t.sealed_item}
        if offers or used & self._held:
            out |= _put_with_quest_items(body, offers, counter, when, used)
        learn = sorted(self.learned(edits))
        if learn:
            out |= K.learn(body, {k: self.book.entries[k].level
                                  for k in learn}, new_mark=True)
        return out

    def came_out(self, body: F.Body, edits: Mapping[tuple[str, str], int]
                 ) -> bool:
        """Whether a written save read again holds the Journal these edits
        ask for."""
        again = JournalEdits(body, self.book, {}, self.dlc)
        track = self.quests.chosen(edits) if self.quests else 0
        # what was known before isn't asked for here: a skill that is taken
        # back in the same save can take its row out. That nothing else went
        # is what ``save_file.differences`` says.
        learned = self.learned(edits)
        return ((not track or again.quests.was_tracked == track)
                and again._shut == self._shut
                and all(again.was(t) == {
                    OPEN: RUNNING, READY: WAITING, END: COMING}[how]
                    and (not t.sealed or (t.sealed_item.key in again._held)
                         == (how != END))
                    for t, how in self._chosen(edits))
                and learned.union(*(self.book.entries[k].partners
                                    for k in learned)) - self._start
                <= again._known
                and ((CATCH_UP, ON) not in edits
                     or not again.catch_up_steps())
                and (not any(c.startswith(_OF_QUESTS) for c, _on in edits)
                     or self.work.came_out(body)))


# ── reading and writing a body ─────────────────────────────────────────


def completed(edits: Mapping[tuple[str, str], int]) -> set[int]:
    """The challenges that these edits complete."""
    return {_number(c) for c, name in edits
            if c.startswith(END) and name in (ON, _WITH_CARD)}


def _number(card: str) -> int:
    n = card.rpartition("/")[2]
    return int(n) if n.isdigit() else -1


def _check(body: F.Body, part: str) -> None:
    """That what is read and written here is stored the way it is known."""
    for name, wanted in _SCHEMA[part].items():
        got = [t for t in body.types if t.name == name]
        if len(got) != 1:
            raise F.UnknownSave(f"{len(got)} types named {name}")
        has = {f.name: (f.kind, f.size) for f in got[0].fields}
        if any(has.get(n) != w for n, w in wanted.items()):
            raise F.UnknownSave(f"{name} is stored differently")


def _items(x: F.Obj, name: str) -> list[F.Obj]:
    held = x.raw(name)
    if held is None:
        raise F.UnknownSave(f"{x.type.name} has no list")
    return held.items


def _quest_bag(body: F.Body) -> tuple[int, F.Obj]:
    got = [(i, x) for i, x in enumerate(
        body.block(_INVENTORY).list("_inventorylist"))
        if x.int("_inventoryKey") == I.QUEST_BAG]
    if len(got) != 1:
        raise F.UnknownSave(f"{len(got)} bags of quest items")
    return got[0]


def _write_rows(body: F.Body, rows: QE.RowList,
                tiles: list[tuple[J.Tile, bool, bool]], steps: set[int]
                ) -> None:
    """Open these tiles or do their feats, and finish these steps. Of a tile
    whose feats are done only its last step starts anew. One that isn't
    sealed is finished itself, and its steps are left to the game."""
    now, put = QE.newest(body.block(_QUESTS)), rows.put
    started, ended = struct.pack("<I", _START), struct.pack(
        "<2I", _START, _END)

    def is_finished(key: int) -> bool:
        return rows.state(key) == _FINISHED

    for t, ready, over in tiles:
        if not t.sealed:
            # without the mark of the end, which the game gives with the rest
            put(t.key, _state=_FINISHED, _completedTime=now,
                _delayedTime=None, _delayedFromMissionKey=None)
            continue
        first, *feats, last = (s.key for s in t.steps)
        if over:
            put(last, _branchedTime=now)
            continue
        if not is_finished(first):
            put(first, _state=_FINISHED, _completedTime=now,
                _usedTagList=ended)
        if not ready:
            for k, _together in t.steps[0].starts:
                put(k, _state=_RUNS, _uiState=1, _branchedTime=now,
                    _usedTagList=started, _newAlarm=0)
            continue
        for k in feats:
            if not is_finished(k):
                put(k, _state=_FINISHED, _uiState=1, _branchedTime=now,
                    _completedTime=now, _usedTagList=ended, _newAlarm=0)
        put(last, _state=_RUNS, _uiState=1, _branchedTime=now,
            _usedTagList=started, _newAlarm=0, _delayedTime=None,
            _delayedFromMissionKey=None)
    for k in sorted(steps):
        put(k, _state=_FINISHED, _completedTime=now, _usedTagList=ended)


def _put_with_quest_items(body: F.Body, offers: list[tuple[I.Offer, int]],
                          counter: int, when: int, used: set[int]
                          ) -> dict[tuple, tuple]:
    """Put so many of each with the quest items, on the stack that is there
    or in new slots. The items ``used`` are taken out, as when the player used
    them."""
    block = next(i for i, b in enumerate(body.blocks)
                 if b.type.name == _INVENTORY)
    nth, bag = _quest_bag(body)
    things = _items(bag, "_itemList")
    # after everything else that is new, so no number is given twice
    numbers = I.free_numbers(I.used_numbers(body), counter)
    taken = {x.int("_slotNo", 0) for x in things}
    slots = (n for n in range(QUEST_SLOTS) if n not in taken)
    was = {id(x): i for i, x in enumerate(things)}
    mine: set[int] = set()
    out: dict[tuple, tuple] = {
        (block, "_inventorylist", nth, "_itemList", i, F.GONE): (x, None)
        for i, x in enumerate(things) if x.int("_itemKey") in used}
    things[:] = [x for x in things if x.int("_itemKey") not in used]
    todo: list[tuple[I.Offer, int]] = []
    for o, n in offers:
        x = next((x for x in things if x.int("_itemKey") == o.key
                  and x.int("_stackCount", 1) < o.stack), None)
        if x is not None:
            have = x.int("_stackCount", 1)
            more, old = min(n, o.stack - have), x.raw("_stackCount")
            new = x.bytes_for("_stackCount", have + more)
            x.values[x.type.index["_stackCount"]] = new
            out[block, "_inventorylist", nth, "_itemList", was[id(x)],
                "_stackCount"] = old, new
            n -= more
        todo += [(o, min(o.stack, n - i)) for i in range(0, n, o.stack)]
    for o, n in todo:
        slot, number = next(slots, None), next(numbers, None)
        if slot is None or number is None:
            raise F.UnknownSave("no slot or number for a quest item")
        # the game keeps the list in the order of the slots
        at = next((i for i, x in enumerate(things)
                   if x.int("_slotNo", 0) > slot), len(things))
        things.insert(at, I.new_item(body.types, o, number=number, slot=slot,
                                     count=n, level=0, when=when))
        mine.add(number)
    at = block, "_inventorylist", nth, "_itemList"
    return out | {(*at, i, F.NEW): (None, x) for i, x in enumerate(things)
                  if x.int("_itemNo") in mine}
