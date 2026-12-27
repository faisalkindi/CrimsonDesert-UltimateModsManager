"""The people of one save: whom the player knows, and how much each of them
trusts the player. Both can be changed.

Qt-free; ``people_tables`` says what the game's files hold and ``dlc_gate``
whether the DLC's people may be changed. The changes live in the save
editor's own list of edits, one for each person, so they are listed, undone,
discarded and saved with everything else there.

HOW THE GAME KEEPS IT (measured on game 2.07.03 and twelve saves, some of
them late in the game)
------------------------------------------------------------------------
* The Trust with somebody there is only one of is kept twice: in the list of
  ``FriendlySaveData``, and in a ``FieldNPCSaveData`` when the game has put
  them somewhere in the world. Both had the same value in all of about 450
  pairs. About one in nine has no second one, so that is an ordinary state
  too, and none is made up here.
* The crowd, with many of the same character, is only in
  ``FieldNPCSaveData``: ``_fieldNpcSaveDataKey`` tells one from another.
* An entry of the codex has a level, 1 at first, and a text for each. What a
  later one tells hasn't happened yet for whoever has less.
* Whoever is met is an entry of the codex, a row of ``KnowledgeSaveData``
  at level 1 with a time and, at first, the mark for something new. Nothing
  else says so: late in the game 115 of 433 people who can trust the player
  are known and have no Trust, and there is none of 0. So none is made up.
* The game also lists how each entry was learned
  (``_learnedFollowLearnKnowledge``): seen, read, told and so on. There is no
  way that fits an entry put in here, and a save with hundreds of entries
  that aren't on that list was loaded and saved by the game as it was, so it
  is left alone, as in the Map and the Journal.
* Ten people are known in every game from the start. The save has a row for
  them once there is more to say. Until then no Trust is made for them.
* The value is ``_exp``, 0 when it isn't there. ``_level`` is always 0.
* Bond is another number, with lists of its own.

WHAT IS NEVER DONE
------------------
Who may be marked as met is up to ``knowledge_rule``, which the Journal goes
by too, so the two parts say the same about everybody. No entry's level
is raised, and none is ever taken out that was in the save.
Only the Trust of the one person that was picked is changed, in both places.
Bond and marriage, the counters of the day, and the marks for gifts that were
given are left alone. The last step to 100 stays the game's own where the
thank-you gift comes from nothing else and wasn't given yet. Neither an
edited Trust nor somebody marked as met has been tried in the running game
yet.
"""
from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace

from cdumm.engine import journal_tables as J
from cdumm.engine import knowledge_rule as R
from cdumm.engine import people_tables as P
from cdumm.engine import save_file as F
from cdumm.engine import save_knowledge as K
from cdumm.engine.dlc_gate import DlcAccess
from cdumm.engine.mod_maker_data import BadValue
from cdumm.engine.people_links import Tie
from cdumm.i18n import tr, trn

logger = logging.getLogger(__name__)

__all__ = ["ALL_TRUST", "CARD", "EVERYBODY", "HIGH", "LOW", "MET", "ON",
           "SAFE", "TRUST", "AllTrust", "Opens", "PeopleEdits", "Trust"]

#: the first part of a person's card in the save editor
CARD = "people/"
#: and after it: somebody there is only one of, by the character's number,
#: or one of the crowd, by the number the save gave them
_ONE, _CROWD = f"{CARD}c", f"{CARD}n"
#: the one setting of a card
TRUST = "trust"
#: and what everybody's Trust was set to at once. It goes over the one above
#: until that is changed again. All of them are one line of the list of
#: changes, on a card that nobody has
TRUST_ALL = "trust all"
ALL_TRUST = f"{CARD}trust/everybody"
#: before the number of a person that is marked as met
MET = f"{CARD}met/"
#: all that were marked together: one line of the list of changes
EVERYBODY = f"{MET}everybody"
#: the one setting of those cards. Its value says whether they were marked
#: one by one, all together, or with everybody's Trust
ON = "on"
_ALONE, _TOGETHER, _WITH_TRUST = 1, 2, 3
#: what can be set. The game has less than 0 too, for who is an enemy
LOW, HIGH = 0, P.MOST
#: just below the last step: that one can be earned in the game
SAFE = HIGH - 1

_COMPLETE = 5
_FRIENDLY, _FIELD, _KNOWLEDGE, _QUESTS = (
    "FriendlySaveData", "FieldNPCSaveData", "KnowledgeSaveData",
    "QuestSaveData")
_LIST, _RECORD, _VALUE, _COUNT = (
    "_friendlyDataList", "FriendlyElementSaveData",
    "ExperienceLevelSaveData", "FriendlyDailyCountSaveData")
#: (kind, size) of everything that is read or written, by what it is for
_SCHEMA = {
    _FRIENDLY: {
        _FRIENDLY: {_LIST: (6, 0)},
        _RECORD: {"_characterKey": (0, 4), "_levelData": (4, 8)},
        _VALUE: {"_level": (0, 4), "_exp": (0, 8)},
        _FIELD: {"_fieldNpcSaveDataKey": (0, 4), "_characterKey": (0, 4),
                 "_friendly": (4, 8)}},
    _KNOWLEDGE: {
        _KNOWLEDGE: {"_list": (6, 0)},
        "KnowledgeElementSaveData": {"_key": (0, 4), "_level": (0, 4)}},
    _QUESTS: {
        _QUESTS: {"_questStateList": (6, 0), "_missionStateList": (6, 0)},
        "QuestStateData": {"_questKey": (0, 4), "_state": (2, 1)},
        "MissionStateData": {"_key": (0, 4), "_state": (2, 1)}},
}
#: and what a new entry needs besides
_NEW = {"KnowledgeElementSaveData": {"_learnedFieldTime": (0, 8),
                                     "_isNewMark": (0, 1)}}
#: What :func:`knowledge_rule.early` answers in words that fit a person: the
#: keys for one, and for many of them ("3 because ...")
_NO_ENTRY = "no entry"
_WHY_NOT = {
    R.UNREAD: ("save.people.met_unread_why", "save.people.met_unread_short"),
    _NO_ENTRY: ("save.people.met_no_entry_why",
                "save.people.met_no_entry_short"),
    R.QUEST: ("save.people.met_quest_why", "save.people.met_quest_short"),
    R.WAITED: ("save.people.met_waited_why", "save.people.met_waited_short"),
    R.AHEAD: ("save.people.met_ahead_why", "save.people.met_ahead_short"),
    R.ASKED: ("save.people.met_asked_why", "save.people.met_asked_short"),
    R.HIDDEN: ("save.people.met_hidden_why", "save.people.met_hidden_short"),
    R.ALWAYS: ("save.people.met_always_why", "save.people.met_always_short"),
    R.COUNTED: ("save.people.met_counted_why",
                "save.people.met_counted_short"),
    R.PAPER: ("save.people.met_paper_why", "save.people.met_paper_short"),
    R.REMATCH: ("save.people.met_rematch_why",
                "save.people.met_rematch_short"),
}
#: why a Trust stays as it is (:meth:`PeopleEdits.why_kind`). The last is for
#: all that have no words of their own
IN_DLC, OWNED, IN_QUEST, IN_GAME = "in dlc", "owned", "in quest", "in game"
_SHORT = {OWNED: "save.people.left_owned",
          IN_QUEST: "save.people.left_in_quest",
          IN_GAME: "save.people.left_in_game"}
_UNKNOWN = "save.people.unknown_way"
_TWO_VALUES = "save.people.two_values"


@dataclass
class _Record:
    """What a save has of one Trust."""

    character: int
    #: where the ``ExperienceLevelSaveData`` are
    at: list[tuple] = field(default_factory=list)
    values: list[int | None] = field(default_factory=list)
    #: one of the places has nothing to write the value in
    broken: bool = False
    #: it is in the list of those there is only one of
    listed: bool = False
    #: the thank-you gift was given
    given: bool = False

    @property
    def value(self) -> int:
        return self.values[0] or 0 if self.values else 0


@dataclass(frozen=True)
class Trust:
    """The Trust with one character, as it is and as it was."""

    card: str
    name: str
    character: P.Character
    value: int
    original: int
    #: the save has it already
    recorded: bool = False
    #: why it can't be changed, or ""
    why: str = ""
    #: whether the thank-you gift was given, None when there is none
    given: bool | None = None
    #: the most that can be set
    top: int = HIGH

    @property
    def changed(self) -> bool:
        return self.value != self.original


@dataclass(frozen=True)
class AllTrust:
    """What it means to set everybody's Trust at once."""

    #: how many Trusts change
    changed: int = 0
    #: how many of them were below 0 and go up to it
    raised: int = 0
    #: how many people are marked as met for it
    marked: int = 0
    #: who still owes a gift: how many stop just below the top, and how many
    #: go to it
    held: int = 0
    full: int = 0
    #: how many stay as they are, and why; the most first
    left: tuple[tuple[int, str], ...] = ()


@dataclass(frozen=True)
class Opens:
    """Something in a shop that a Trust has to do with."""

    ware: P.Ware
    #: the Trust it takes with whom it is asked about, for the order
    at: int
    #: the whole condition as a sentence
    words: str
    #: whether it holds with the changes made; None when CDUMM can't tell
    holds: bool | None
    #: why it is locked: only with the DLC
    why: str = ""
    #: the condition is only that this Trust is at a step of the game
    plain: bool = False


class PeopleEdits:
    """The people of an open save, with the changes in it. ``edits`` is the
    save editor's own (``(card, setting) -> value``); only the people's
    cards in it are read and changed here."""

    def __init__(self, body: F.Body, book: P.PeopleBook,
                 edits: dict[tuple[str, str], int], dlc: DlcAccess,
                 adds: Callable[[int], int] = lambda _know: 0,
                 planned: Callable[[int, int | None], int | None]
                 = lambda _step, state: state):
        self.book = book
        #: the level at which the other parts put in a piece of knowledge
        self._adds = adds
        #: how a step of a quest will be, from how it is in the save
        self._planned = planned
        self.dlc = dlc
        self._edits = edits
        #: the Trust in the save couldn't be read
        self._unread = False
        #: card -> what the save has
        self._records: dict[str, _Record] = {}
        self._known: dict[int, int] = {}
        #: whether an entry can be put in
        self._can_learn = False
        #: whom every game starts with, which the save doesn't say
        self._start = {k for k, e in self._entries().items() if e.default
                       and k in book.people and (dlc.open or not e.dlc)}
        #: quest or mission -> its state, None when they couldn't be read
        self._quests: dict[int, int] | None = None
        self._missions: dict[int, int] = {}
        for part, read in ((_FRIENDLY, self._read_trust),
                           (_KNOWLEDGE, self._read_known),
                           (_QUESTS, self._read_quests)):
            try:
                _check(body, part)
                read(body)
            except (F.UnknownSave, LookupError, AttributeError, TypeError
                    ) as e:
                logger.info("save people: %s not read: %s", part, e)
                if part == _FRIENDLY:
                    self._unread = True
        self._ties: dict[int, list[Tie]] = {}
        for t in book.ties:
            self._ties.setdefault(t.a, []).append(t)
            self._ties.setdefault(t.b, []).append(t)
        #: the card of each of the others -> its name, once asked for
        self._names: dict[str, str] = {}
        self._mates: dict[int, list[int]] = {}
        for p in book.people.values():
            for f in p.factions:
                self._mates.setdefault(f, []).append(p.key)

    @property
    def why(self) -> str:
        """Why nothing can be changed, or ""."""
        return tr(_UNKNOWN) if self._unread else ""

    def _entries(self) -> dict[int, J.Entry]:
        """What the game's files say about the entries."""
        know = self.book.knowledge
        return know.entries or {} if know is not None else {}

    # -- the save as it was read ----------------------------------------

    def _read_trust(self, body: F.Body) -> None:
        records: dict[str, _Record] = {}

        def note(card: str, who: int, at: tuple, x: F.Obj | None,
                 name: str) -> _Record:
            r = records.setdefault(card, _Record(who))
            r.at.append((*at, name))
            if x is None or x.type.name != _VALUE:
                r.broken = True
            else:
                r.values.append(_signed(x))
            return r

        block, mine = _only(body, _FRIENDLY)
        for i, x in enumerate(mine.list(_LIST)):
            who = x.int("_characterKey")
            if who is None or f"{_ONE}{who}" in records:
                raise F.UnknownSave("a Trust with nobody or twice")
            note(f"{_ONE}{who}", who, (block, _LIST, i),
                 x.raw("_levelData"), "_levelData").listed = True
        for i, x in enumerate(body.blocks):
            if x.type.name != _FIELD:
                continue
            who, number = x.int("_characterKey"), x.int(
                "_fieldNpcSaveDataKey")
            if who is None:
                continue
            card = f"{_ONE}{who}"
            if card not in records:
                c = self.book.character(who)
                if c is None or not c.unique:
                    card = f"{_CROWD}{number}"
                    if card in records:
                        raise F.UnknownSave("one of the crowd is there twice")
            note(card, who, (i,), x.raw("_friendly"), "_friendly"
                 ).given |= bool(x.int("_isGiftRewardGranted", 0))
        self._records = records

    def _read_known(self, body: F.Body) -> None:
        rows = _only(body, _KNOWLEDGE)[1].raw("_list")
        for x in rows.items if rows is not None else ():
            self._known[x.int("_key")] = x.int("_level", 0)
        _fields(body, _NEW)
        self._can_learn = rows is not None and None not in self._known \
            and len(self._known) == len(rows.items)

    def _read_quests(self, body: F.Body) -> None:
        q = _only(body, _QUESTS)[1]
        self._missions = {x.int("_key"): x.int("_state", 0)
                          for x in q.list("_missionStateList")}
        self._quests = {x.int("_questKey"): x.int("_state", 0)
                        for x in q.list("_questStateList")}

    # -- whom the player knows ------------------------------------------

    def called(self, character: int, everything: bool = False) -> str:
        """Who a character is, "" when there is no name for them. Somebody
        the player doesn't know is only named with ``everything``."""
        key = self.book.person_of.get(character)
        if key is not None and not everything and not self.is_known(key):
            return tr("save.people.somebody_unknown")
        c = self.book.character(character)
        return self.book.people[key].title if key is not None \
            else c.name if c is not None else ""

    def is_known(self, key: int) -> bool:
        """Whether the player knows a person, with the changes: their entry
        of the codex is there, or a Trust."""
        return self.level(key) > 0

    def was_known(self, key: int) -> bool:
        """Whether the save says so as it was read."""
        return key in self._known or key in self._start or any(
            (r := self._records.get(f"{_ONE}{c}")) is not None and r.listed
            for c in self.book.people[key].who)

    def level(self, key: int) -> int:
        """How much of a person's entry the player has read: 0 when they
        aren't known, 1 when only a Trust says that they are."""
        p = self.book.people.get(key)
        if p is None:
            return 0
        if key in self._known:
            return max(1, self._known[key])
        return int(self.is_marked(key) or self.was_known(key)
                   or self._adds(key) > 0)

    def about(self, key: int, everything: bool = False) -> str:
        """What the codex says about a person by now, or in the end."""
        p = self.book.people[key]
        return p.about(len(p.tells) if everything else self.level(key))

    def leader(self, faction: int, everything: bool = False) -> int:
        """Who leads a faction, 0 when the player can't know it yet."""
        f = self.book.factions[faction]
        # whom the player doesn't know at all is only counted
        return 0 if not everything and 0 < self.level(
            f.leader) < f.told_at else f.leader

    def factions(self, key: int, everything: bool = False
                 ) -> tuple[int, ...]:
        """The factions of a person, but not one it is too early to know
        they lead."""
        return tuple(
            f for f in self.book.people[key].factions
            if self.book.factions[f].leader != key
            or self.leader(f, everything) == key)

    def people(self, everybody: bool = False) -> list[P.Person]:
        """Those the player knows, by name; or everybody."""
        return sorted((p for k, p in self.book.people.items()
                       if everybody or self.is_known(k)),
                      key=lambda p: (p.title.casefold(), p.key))

    def unknown(self) -> int:
        """How many people the player doesn't know yet."""
        return sum(not self.is_known(k) for k in self.book.people)

    def ties(self, key: int) -> list[Tie]:
        """Who a person has to do with, also those that aren't known and
        those only the DLC's list has."""
        return list(self._ties.get(key, ()))

    def can_tell(self, tie: Tie) -> bool:
        """Whether a tie gives nothing away: the player knows both, and
        whoever tells of it, as far as where that is told."""
        return self.is_known(tie.a) and self.is_known(tie.b) and (
            not tie.told_by or self.level(tie.told_by) >= tie.level)

    def mates(self, faction: int) -> list[int]:
        """The people of a faction."""
        return list(self._mates.get(faction, ()))

    # -- marking somebody as met ----------------------------------------

    def is_marked(self, key: int) -> bool:
        """Whether somebody is marked as met, and it isn't saved yet."""
        return (f"{MET}{key}", ON) in self._edits

    def rule(self, key: int) -> R.Early:
        """Whether somebody may be marked as met in this save: the answer
        the Journal gives for their entry, in words that fit a person."""
        if key <= 0:
            got = R.Early("no", about=_NO_ENTRY)
        elif self.book.knowledge is None or not self._can_learn:
            got = R.Early("no", about=R.UNREAD)
        else:
            got = R.early(
                self.book.knowledge, key,
                None if self._quests is None else
                lambda k: self._planned(k, self._missions.get(k)),
                self.dlc.why)
            if self._quests is None and got.about in (R.WAITED, R.COUNTED):
                got = replace(got, about=R.UNREAD)
        one, many = map(tr, _WHY_NOT[got.about]) if got.about in _WHY_NOT \
            else (got.why or got.warn, got.many)
        if got.about == R.OF_DLC:
            many = tr("save.people.met_dlc_short",
                      dlc=self.dlc.name)
        return replace(got, many=many, **{"why" if got.why else "warn": one})

    def has_entry(self, key: int) -> bool:
        """Whether the game has an entry for somebody, which says that the
        player knows them. For the others it only keeps their Trust."""
        return key > 0

    def why_not_met(self, key: int) -> str:
        """Why somebody the player doesn't know can't be marked as met, or
        ""."""
        return self.rule(key).why

    def to_mark(self) -> tuple[list[int], list[tuple[int, str, bool]]]:
        """Everybody who can be marked as met at once. And of the others
        that aren't known: how many, why, and whether each can be marked
        alone; the most first."""
        out, left = [], Counter()
        for k in self.book.people:
            if not self.is_known(k):
                r = self.rule(k)
                if r.why or r.alone:
                    left[r.many, not r.why] += 1
                else:
                    out.append(k)
        return out, [(n, *what) for what, n in left.most_common()]

    def side_effects(self, keys: Iterable[int]) -> list[str]:
        """What else marking these does, a sentence each."""
        keys, of = set(keys), self._entries()
        return [tr(key) for key, true in (
            ("save.people.effect_shops",
             keys & self.book.sellers),
            ("save.people.effect_house",
             any(of[k].kind == J.HOUSE for k in keys if k in of)),
            ("save.people.effect_challenge",
             self.book.knowledge
             and keys & self.book.knowledge.counts.keys())) if true]

    def mark(self, key: int) -> None:
        """Mark somebody as met. Raises :class:`BadValue` with the reason
        when that can't be done."""
        if key not in self.book.people or self.is_known(key):
            return
        if why := self.why_not_met(key):
            raise BadValue(why)
        self._edits[f"{MET}{key}", ON] = _ALONE

    def mark_everybody(self) -> int:
        """Mark everybody who can be at once. They are one change
        together."""
        keys = self.to_mark()[0]
        for k in keys:
            self._edits[f"{MET}{k}", ON] = _TOGETHER
        return len(keys)

    def unmark(self, key: int) -> None:
        """Take that back, and a Trust that can't be without it."""
        if self._edits.pop((f"{MET}{key}", ON), None) is not None:
            for c in self.book.people[key].who:
                if f"{_ONE}{c}" not in self._records:
                    for name in (TRUST, TRUST_ALL):
                        self._edits.pop((f"{_ONE}{c}", name), None)

    def settle(self) -> int:
        """Unmark whoever can't be marked as met any more, because a quest
        that was completed too was taken back, and their Trust. Gives how
        many that are."""
        gone = [k for k in self._marked(self._edits) if self.rule(k).why]
        for k in gone:
            self.unmark(k)
        return len(gone)

    def _marked(self, edits: Mapping[tuple[str, str], int],
                how: int = 0) -> list[int]:
        """The people these edits mark as met, all or only one kind."""
        return [int(card[len(MET):]) for (card, _n), v in edits.items()
                if card.startswith(MET) and how in (0, v)]

    def adds(self, know: int, edits: Mapping[tuple[str, str], int]) -> int:
        """The level these edits put a piece of knowledge in at, 0 when they
        don't."""
        return self._entries()[know].level \
            if (f"{MET}{know}", ON) in edits else 0

    def learned(self, edits: Mapping[tuple[str, str], int]) -> set[int]:
        """The knowledge these edits put in the list the skills are in."""
        return set(self._marked(edits))

    # -- Trust ----------------------------------------------------------

    def cards(self, key: int) -> list[str]:
        """The Trusts there are with a person: every one the save has, else
        the one it would have."""
        who = [self.book.characters[c] for c in self.book.people[key].who]
        have = [f"{_ONE}{c.key}" for c in who
                if f"{_ONE}{c.key}" in self._records]
        # the one to fight has a record too, but no Trust
        return [k for k in have if self._character(k).trust] or have or [
            f"{_ONE}{c.key}" for c in who if c.trust][:1]

    def others(self) -> list[Trust]:
        """Every Trust in the save that is with nobody in the list of
        people, the highest first."""
        out = [self.trust(card) for card, r in self._records.items()
               if card.startswith(_CROWD)
               or r.character not in self.book.person_of]
        return sorted(out, key=lambda t: (-t.value, t.name.casefold(),
                                          len(t.card), t.card))

    def person_of(self, card: str) -> int | None:
        """The person a card is about."""
        if card.startswith(MET) and card != EVERYBODY:
            return int(card[len(MET):])
        if not card.startswith(_ONE):
            return None
        return self.book.person_of.get(int(card[len(_ONE):]))

    def _character(self, card: str) -> P.Character:
        r = self._records.get(card)
        key = r.character if r is not None else int(card[len(_ONE):])
        return self.book.character(key) or P.Character(
            key, tr("save.people.nameless", number=key),
            trust=False)

    def trust(self, card: str) -> Trust:
        """A Trust by its card."""
        r, c = self._records.get(card), self._character(card)
        original = r.value if r is not None else c.start
        p = self.book.people.get(self.person_of(card) or 0)
        given = r is not None and r.given if c.gift else None
        name = p.title if p is not None else self._name(card)
        # a few have more than one Trust, and the page counts those too
        if p is not None and len(of := self.cards(p.key)) > 1 and card in of:
            name = f"{name} ({of.index(card) + 1})"
        return Trust(card, name, c,
                     _set_to(self._edits, card, original), original,
                     r is not None, self._why(card, r, c), given,
                     SAFE if c.only and not given and original < HIGH
                     else HIGH)

    def _name(self, card: str) -> str:
        """What one of the others is called: with the shop, and with a
        number when more have that name. They are counted in the order of
        the numbers the game has for them."""
        if not self._names:
            same: dict[str, list[str]] = {}
            for k in sorted((k for k, r in self._records.items()
                             if k.startswith(_CROWD)
                             or r.character not in self.book.person_of),
                            key=lambda k: (k.startswith(_ONE), len(k), k)):
                same.setdefault(_with_shop(self._character(k)), []).append(k)
            people = {p.name for p in self.book.people.values()}
            for name, cards in same.items():
                self._names.update(
                    (k, f"{name} ({i})" if len(cards) > 1 or name in people
                     else name) for i, k in enumerate(cards, 1))
        return self._names.get(card) or _with_shop(self._character(card))

    def _why(self, card: str, r: _Record | None, c: P.Character) -> str:
        """Why a Trust can't be changed, or ""."""
        if self.why:
            return self.why
        if not c.trust:
            return tr("save.people.no_trust_kept")
        if c.dlc and not self.dlc.open:
            return self.dlc.why
        if r is not None and (r.broken or len(set(r.values)) != 1 or (
                card.startswith(_ONE) and not r.listed)):
            return tr(_TWO_VALUES)
        if c.owned:
            return tr("save.people.why_owned")
        left = [q for q in c.waits
                if (self._quests or {}).get(q) != _COMPLETE]
        if left:
            title = self.book.quests.get(left[0], "") \
                if self._quests and left[0] in self._quests else ""
            return tr("save.people.why_named_quest", title=title) \
                if title else tr("save.people.why_quest")
        if r is not None:
            return ""
        key = self.person_of(card)
        if key is None or not self.is_known(key):
            return tr(
                "save.people.why_not_met"
                if key is None or self.rule(key).why
                else "save.people.why_mark_first")
        if not self.is_marked(key) and not self.was_known(key):
            return tr("save.people.why_elsewhere")
        if key in self._start and key not in self._known:
            return tr("save.people.why_from_start")
        if sum(self.book.characters[k].trust
               for k in self.book.people[key].who) > 1:
            return tr("save.people.why_which_one")
        return ""

    def set(self, card: str, value: int) -> None:
        """Set a Trust. Raises :class:`BadValue` with the reason when that
        can't be done."""
        t = self.trust(card)
        if value == t.original:
            self._edits.pop((card, TRUST), None)
            self._edits.pop((card, TRUST_ALL), None)
            return
        if t.why:
            raise BadValue(t.why)
        if not LOW <= value <= HIGH:
            raise BadValue(tr("save.people.bad_range", low=LOW,
                              high=HIGH))
        if value > t.top:
            raise BadValue(tr("save.people.bad_above_top", top=t.top))
        self._edits.pop((card, TRUST_ALL), None)
        self._edits[card, TRUST] = value

    def set_all(self, value: int, *, gifts: bool = True, unmet: bool = False,
                keep: bool = False) -> AllTrust:
        """Set the Trust with everybody the player knows, and with the
        others the save has one with, to the most (HIGH) or to none (LOW).
        Nobody goes down for the most, or below 0 for none. With ``gifts``
        whoever still owes a thank-you gift stops just below the most, so
        that the last step can be earned in the game. ``unmet`` marks those
        as met who aren't yet, where that can be done for many at once and
        gives them a Trust. It is one change, in place of an earlier one of
        its kind, and goes over what was set one by one. With ``keep`` it
        goes on from the earlier one instead, so nobody goes down again."""
        if self.why:
            raise BadValue(self.why)
        if not keep:
            self.undo(ALL_TRUST)
        left: Counter[str] = Counter()
        changed = raised = held = full = 0

        def put(card: str) -> bool:
            nonlocal changed, raised, held, full
            t = self.trust(card)
            if not t.character.trust:
                return False
            to, owes = value, t.given is False and t.original < HIGH
            if value == HIGH:
                to = min(t.top, SAFE) if owes and gifts else t.top
                if t.value >= to:
                    return False
            if t.value == to:
                return False
            if t.why:
                left[self.short_why(t)] += 1
                return False
            self._edits[card, TRUST_ALL] = to
            if to != t.original:
                changed += 1
                raised += value == LOW and t.original < LOW
                held += owes and value == to + 1
                full += owes and to == HIGH
            return True

        for p in self.people():
            for card in self.cards(p.key):
                put(card)
        for t in self.others():
            put(t.card)
        marked = 0
        for key in self.to_mark()[0] if unmet else ():
            self._edits[f"{MET}{key}", ON] = _WITH_TRUST
            # all are tried; who gets no Trust isn't marked for it either
            got = [put(card) for card in self.cards(key)]
            if any(got):
                marked += 1
            else:
                self.unmark(key)
        return AllTrust(changed, raised, marked, held, full, tuple(
            (n, why) for why, n in left.most_common()))

    def look_ahead(self, value: int, *, gifts: bool = True,
                   unmet: bool = False, keep: bool = False) -> AllTrust:
        """What :meth:`set_all` would do, without doing it."""
        mine = self._edits
        self._edits = dict(mine)
        try:
            return self.set_all(value, gifts=gifts, unmet=unmet, keep=keep)
        finally:
            self._edits = mine

    def can_set_all(self, value: int) -> bool:
        """Whether :meth:`set_all` could still change something, on top of
        the changes there are."""
        if self.why:
            return False
        mine = self._edits
        self._edits = then = dict(mine)
        try:
            self.set_all(value, gifts=False, unmet=True)
        finally:
            self._edits = mine
        return any(at not in mine or at[1] == TRUST_ALL and mine[at] != v
                   for at, v in then.items())

    def short_why(self, t: Trust) -> str:
        """Why a Trust stays as it is, in a few words for many."""
        kind = self.why_kind(t)
        if kind == IN_DLC:
            return tr("save.people.left_in_dlc", dlc=self.dlc.name)
        return tr(_SHORT[kind])

    def why_kind(self, t: Trust) -> str:
        """What a Trust stays as it is for: IN_DLC, OWNED, IN_QUEST or
        IN_GAME."""
        if t.character.dlc and not self.dlc.open:
            return IN_DLC
        if t.character.owned:
            return OWNED
        if any((self._quests or {}).get(q) != _COMPLETE
               for q in t.character.waits):
            return IN_QUEST
        return IN_GAME

    def undo(self, card: str) -> None:
        """Take back what was changed on a card."""
        if card == EVERYBODY:
            for k in self._marked(self._edits, _TOGETHER):
                self.unmark(k)
        elif card == ALL_TRUST:
            for k in self._marked(self._edits, _WITH_TRUST):
                self.unmark(k)
            for at in [at for at in self._edits if at[1] == TRUST_ALL]:
                del self._edits[at]
        elif card.startswith(MET):
            self.unmark(int(card[len(MET):]))
        else:
            self._edits.pop((card, TRUST), None)

    def change(self, card: str, name: str) -> tuple[str, str] | None:
        """The card a change goes under in the list of changes, and its
        line there. All that were marked together are one line, where the
        first of them is, and so is all Trust that was set at once; None for
        the others."""
        if name == TRUST and (card, TRUST_ALL) in self._edits:
            return None                     # that goes over it
        if name == TRUST_ALL or (card.startswith(MET)
                                 and self._edits[card, name] == _WITH_TRUST):
            if (card, name) != next(
                    at for at, v in self._edits.items()
                    if at[1] == TRUST_ALL
                    or at[0].startswith(MET) and v == _WITH_TRUST):
                return None
            return ALL_TRUST, self._all_text()
        if card.startswith(MET) and self._edits[card, ON] == _TOGETHER:
            if card != next(c for (c, _n), v in self._edits.items()
                            if c.startswith(MET) and v == _TOGETHER):
                return None
            n = len(self._marked(self._edits, _TOGETHER))
            if n > 1:
                return EVERYBODY, tr("save.people.change_marked_people",
                                     n=f"{n:,}")
        return card, self.change_text(card)

    def _all_text(self) -> str:
        """The line for all Trust that was set at once."""
        to = [v for (card, name), v in self._edits.items()
              if name == TRUST_ALL and v != self.trust(card).original]
        n = len(to)
        met = len(self._marked(self._edits, _WITH_TRUST))
        what = _joined("save.people.values_or",
                       map(str, sorted(set(to))))
        return "; ".join(filter(None, (
            trn("save.people.change_all_trust", n, values=what)
            if to else "",
            trn("save.people.change_all_met", met) if met else "")))

    def change_text(self, card: str) -> str:
        """A change as a line of the list of changes."""
        if card.startswith(MET):
            p = self.book.people[int(card[len(MET):])]
            return tr("save.people.change_marked", name=p.title)
        t = self.trust(card)
        return tr("save.people.change_trust", name=t.name,
                  old=t.original, new=t.value)

    def uses_dlc(self) -> bool:
        """Whether a change needs the DLC."""
        return any(self._character(card).dlc for card in self._wanted(
            self._edits)) or any(self.book.people[k].dlc
                                 for k in self._marked(self._edits))

    # -- what it opens --------------------------------------------------

    def opens(self, card: str, everything: bool = False) -> list[Opens]:
        """What there is in shops that a Trust has to do with. Names the
        player doesn't know yet are only said with ``everything``."""
        who = self._character(card).key
        rows, locked = self.book.wares_of(who, self.dlc.open)
        out = [Opens(w, max((n.low for n in w.need.walk()
                             if n.kind == P.TRUST and n.key == who),
                            default=0),
                     _sentence(self._words(w.need, w, who, everything)),
                     self.holds(w.need), why, _is_step(w.need, who))
               for part, why in ((rows, ""), (locked, self.dlc.why))
               for w in part]
        return sorted(dict.fromkeys(out), key=lambda o: (
            bool(o.why), o.at, o.ware.name.casefold()))

    def _value(self, who: int) -> int:
        card = f"{_ONE}{who}"
        c = self.book.character(who)
        r = self._records.get(card)
        return _set_to(self._edits, card, r.value if r is not None
                       else c.start if c is not None else 0)

    def holds(self, need: P.Need) -> bool | None:
        """Whether a condition holds with the changes made; None when CDUMM
        can't tell."""
        parts = [self.holds(p) for p in need.parts]
        if need.kind == P.ALL:
            return False if False in parts else None if None in parts \
                else True
        if need.kind == P.ANY:
            return True if True in parts else None if None in parts \
                else False
        if need.kind == P.NOT:
            return None if parts[0] is None else not parts[0]
        if need.kind == P.TRUST:
            return need.low <= self._value(need.key) <= need.high
        if need.kind == P.KNOWS:
            return max(self._known.get(need.key, 0),
                       self.adds(need.key, self._edits),
                       self._adds(need.key)) >= need.low
        if need.kind in (P.QUEST, P.MISSION) and self._quests is not None:
            return (self._quests if need.kind == P.QUEST else self._missions
                    ).get(need.key) == _COMPLETE
        return None

    def _words(self, need: P.Need, ware: P.Ware, who: int, everything: bool,
               no: bool = False, inside: bool = False) -> str:
        """A condition in words, or (``no``) its opposite."""
        if need.kind == P.NOT:
            return self._words(need.parts[0], ware, who, everything, not no,
                               inside)
        if need.kind in (P.ALL, P.ANY):
            both = (need.kind == P.ALL) != no
            text = _joined(
                "save.people.need_and" if both
                else "save.people.need_or",
                (self._words(p, ware, who, everything, no, True)
                 for p in _own_first(need.parts, who)))
            return f"({text})" if inside else text
        if need.kind == P.TRUST:
            how, values = _range(need.low, need.high)
            own, whose = _RANGES[no][how]
            if need.key == who:
                return tr(own, **values)
            key = self.book.person_of.get(need.key)
            c = self.book.character(need.key)
            name = self.book.people[key].title if key is not None and (
                everything or self.is_known(key)) else c.name \
                if everything and c is not None \
                else tr("save.people.need_with_somebody")
            return tr(whose, name=name, **values)
        if need.kind == P.KNOWS:
            name = self.book.knows.get(need.key, "")
            if name and name == ware.name:
                return tr("save.people.need_lack_it" if no
                          else "save.people.need_have_it")
            if not name or not (everything or need.key in self._known):
                return tr("save.people.need_not_learned_later" if no
                          else "save.people.need_learned_later")
            return tr("save.people.need_not_learned" if no
                      else "save.people.need_learned", name=name)
        if need.kind in (P.QUEST, P.MISSION):
            names, states = (self.book.quests, self._quests or {}) \
                if need.kind == P.QUEST \
                else (self.book.missions, self._missions)
            name = names.get(need.key, "")
            if not name or not (everything or need.key in states):
                return tr("save.people.need_later_quest_open" if no
                          else "save.people.need_later_quest_done")
            return tr("save.people.need_quest_open" if no
                      else "save.people.need_quest_done", name=name)
        return tr("save.people.need_other")

    # -- writing --------------------------------------------------------

    def _wanted(self, edits: Mapping[tuple[str, str], int]
                ) -> dict[str, int]:
        """The Trusts to set."""
        out = {}
        for card, name in edits:
            if card.startswith(CARD) and name in (TRUST, TRUST_ALL):
                r = self._records.get(card)
                old = r.value if r is not None \
                    else self._character(card).start
                # all at once can be what it was before one was changed
                if (to := _set_to(edits, card, old)) != old:
                    out[card] = to
        return out

    def write(self, body: F.Body, edits: Mapping[tuple[str, str], int]
              ) -> dict[tuple, tuple]:
        """Put these edits into ``body``, a fresh reading of the same save.
        What comes back are the differences there must be, as
        ``save_file.differences`` gives them."""
        out: dict[tuple, tuple] = {}
        new: list[F.Obj] = []
        marked = self._marked(edits)
        if marked:
            if any(k in self._known or self.rule(k).why for k in marked):
                raise F.UnknownSave("somebody who can't be marked as met")
            # the same save, whoever was picked first
            out |= K.learn(body, {k: self.adds(k, edits)
                                  for k in sorted(marked)}, new_mark=True)
        for card, value in self._wanted(edits).items():
            t = self.trust(card)
            if not LOW <= value <= t.top or t.why:
                raise F.UnknownSave("a Trust that can't be changed")
            r = self._records.get(card)
            if r is None:
                new.append(_record(body, int(card[len(_ONE):]), value))
                continue
            for at in r.at:
                x = body.blocks[at[0]]
                for name in at[1:]:
                    x = x.items[name] if isinstance(x, F.ObjList) \
                        else x.raw(name)
                i = x.type.index["_exp"]
                old, x.values[i] = x.values[i], x.bytes_for("_exp", value)
                out[(*at, "_exp")] = (old, x.values[i])
        if new:
            block, mine = _only(body, _FRIENDLY)
            held = mine.raw(_LIST)
            if held is None:            # nobody has any Trust yet
                held = F.ObjList(new)
                mine.values[mine.type.index[_LIST]] = held
                out[block, _LIST] = (None, held)
            else:
                for x in new:
                    out[block, _LIST, len(held.items), F.NEW] = (None, x)
                    held.items.append(x)
        return out

    def came_out(self, body: F.Body, edits: Mapping[tuple[str, str], int]
                 ) -> bool:
        """Whether a written save read again has the Trust these edits ask
        for, the same in both places, and everybody else's as before, and
        whom they mark as met."""
        again = PeopleEdits(body, self.book, {}, self.dlc)
        if not again._known.keys() >= self.learned(edits):
            return False
        want = {card: r.values for card, r in self._records.items()}
        for card, value in self._wanted(edits).items():
            want[card] = [value] * len(want.get(card, (0,)))
        return again.why == self.why and want == {
            card: r.values for card, r in again._records.items()}


# ── words ──────────────────────────────────────────────────────────────


def _set_to(edits: Mapping[tuple[str, str], int], card: str, old: int
            ) -> int:
    """What these edits set a Trust to that is ``old`` without them."""
    return edits.get((card, TRUST_ALL), edits.get((card, TRUST), old))


def _with_shop(c: P.Character) -> str:
    return f"{c.name}, {c.shop}" if c.shop and \
        c.shop.casefold() != c.name.casefold() else c.name


def _own_first(parts: tuple[P.Need, ...], who: int) -> list[P.Need]:
    return sorted(parts, key=lambda n: (
        n.kind != P.TRUST or n.key != who, n.kind != P.TRUST))


#: a Trust that is asked for, or (True) one that isn't: how it is compared ->
#: the key for the Trust itself, and for that with somebody else
_RANGES = {
    False: {
        "exact": ("save.people.need_exact",
                  "save.people.need_exact_with"),
        "least": ("save.people.need_least",
                  "save.people.need_least_with"),
        "below": ("save.people.need_below",
                  "save.people.need_below_with"),
        "between": ("save.people.need_between",
                    "save.people.need_between_with")},
    True: {
        "exact": ("save.people.need_not_exact",
                  "save.people.need_not_exact_with"),
        "least": ("save.people.need_not_least",
                  "save.people.need_not_least_with"),
        "below": ("save.people.need_not_below",
                  "save.people.need_not_below_with"),
        "between": ("save.people.need_not_between",
                    "save.people.need_not_between_with")}}


def _range(low: int, high: int) -> tuple[str, dict[str, int]]:
    """How a Trust is compared with these, and the numbers to say."""
    if low == high:
        return "exact", {"n": low}
    if high >= P.MOST:
        return "least", {"n": low}
    return ("below", {"n": high + 1}) if low < 0 \
        else ("between", {"n": low, "high": high})


def _is_step(need: P.Need, who: int) -> bool:
    """Whether a condition is only that this Trust is at a step of the
    game."""
    while need.kind in (P.ALL, P.ANY) and len(need.parts) == 1:
        need = need.parts[0]
    return need.kind == P.TRUST and need.key == who \
        and need.high == P.MOST and need.low in (P.SOME, P.MOST)


def _joined(key: str, parts: Iterable[str]) -> str:
    """The parts as one text; ``key`` puts one more after the others."""
    out = ""
    for i, part in enumerate(parts):
        out = tr(key, first=out, last=part) if i else part
    return out


def _sentence(text: str) -> str:
    return tr("save.people.need_sentence",
              condition=f"{text[:1].upper()}{text[1:]}")


# ── reading and building ───────────────────────────────────────────────


def _signed(x: F.Obj) -> int | None:
    raw = x.raw("_exp")
    return None if raw is None else int.from_bytes(raw, "little",
                                                   signed=True)


def _only(body: F.Body, name: str) -> tuple[int, F.Obj]:
    """The only block of a type, and which one it is."""
    x = body.block(name)
    return next(i for i, b in enumerate(body.blocks) if b is x), x


def _check(body: F.Body, part: str) -> None:
    """That what is read and written here is stored the way it is known."""
    _fields(body, _SCHEMA[part])


def _fields(body: F.Body, schema: Mapping[str, Mapping]) -> None:
    count = Counter(t.name for t in body.types)
    for name, wanted in schema.items():
        if count[name] != 1:
            raise F.UnknownSave(f"{count[name]} types named {name}")
        t = next(t for t in body.types if t.name == name)
        has = {f.name: (f.kind, f.size) for f in t.fields}
        if any(has.get(n) != w for n, w in wanted.items()):
            raise F.UnknownSave(f"{name} is stored differently")


def _counters(t: F.TypeDef) -> Iterator[str]:
    """The fields of a value that hold how often something was done on a
    day. Older saves have fewer."""
    for f in t.fields:
        if f.kind == 4:
            if not f.name.endswith("DailyCountData"):
                raise F.UnknownSave(f"{t.name} has a {f.name}")
            yield f.name


def _record(body: F.Body, who: int, value: int) -> F.Obj:
    """The Trust with somebody the save has none with, as the game makes
    one: with every counter there is, empty."""
    types = {t.name: t for t in body.types}

    def new(name: str) -> F.Obj:
        t = types.get(name)
        if t is None:
            raise F.UnknownSave(f"no type named {name}")
        return F.Obj(t, [None] * len(t.fields))

    x, v = new(_RECORD), new(_VALUE)
    x.values[x.type.index["_characterKey"]] = x.bytes_for("_characterKey",
                                                          who)
    x.values[x.type.index["_levelData"]] = v
    v.values[v.type.index["_level"]] = v.bytes_for("_level", 0)
    v.values[v.type.index["_exp"]] = v.bytes_for("_exp", value)
    for name in _counters(v.type):
        v.values[v.type.index[name]] = new(_COUNT)
    return x
