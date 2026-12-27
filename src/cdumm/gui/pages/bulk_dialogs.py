"""What the save editor asks before one click changes many things: the
research some levels of a skill wait for, the Trust with everybody, many
challenges, and the full-size camp.

They look like the Journal's questions about quests (``quest_dialogs``).
"""
from __future__ import annotations

from collections.abc import Iterable
from functools import reduce

from PySide6.QtWidgets import QButtonGroup, QWidget

from cdumm.engine import save_camp as C
from cdumm.engine import save_everything as E
from cdumm.engine import save_journal as N
from cdumm.engine import save_people as M
from cdumm.engine import skill_tree as T
from cdumm.engine.quest_finish import Space
from cdumm.engine.save_editor import OpenSave
from cdumm.gui.pages.quest_dialogs import UNTRIED, Leaves, _Ask, _clear
from cdumm.gui.pages.world_map_view import _Check
from cdumm.i18n import tr, trn

__all__ = ["CRESSETS", "CampDialog", "ResearchDialog", "RoomDialog", "SealedDialog",
           "TrustDialog"]


class _Bulk(_Ask):
    """A question about many things at once."""

    _LAST = UNTRIED

    def __init__(self, title: str, yes: str, family: str, parent: QWidget):
        super().__init__(title, yes, None, str, bool, family, parent)

    def _choose(self, texts: Iterable[str]) -> list[_Check]:
        """A few to choose between, the first one chosen."""
        group, out = QButtonGroup(self), []
        for i, text in enumerate(texts):
            c = _Check(14, one=True)
            c.family = self._family
            c.setText(text)
            c.setChecked(not i)
            group.addButton(c)
            c.toggled.connect(lambda on: on and self._show())
            out.append(c)
        return out


class ResearchDialog(_Bulk):
    """Whether the research that some levels wait for is finished with them:
    for one level (``skill`` is its name), or for all there are, where it can
    be left out too."""

    def __init__(self, skills: T.Skills, results: list[int], skill: str,
                 owner: int | None, family: str, parent: QWidget):
        all_ = not skill
        super().__init__(tr("save.all.research_all_title" if all_ else
                            "save.all.research_title"),
                         tr("save.all.research_all_yes" if all_ else
                            "save.all.research_yes"),
                         family, parent)
        self._box: _Check | None = None
        if all_:
            at = T._and(f"{name} {level}" for name, level
                        in skills.waiting_levels(results, owner))
            self._col.addWidget(self._label(
                tr("save.all.research_all_about", levels=at)))
            self._box = self._first = self._tick(
                tr("save.all.research_tick"), True, self._fit)
            self._col.addWidget(self._box)
        else:
            self._col.addWidget(self._label(
                tr("save.all.research_about", skill=skill)))
        self._col.addLayout(self._said)
        self._point(tr("save.all.research_offer"))
        self._point(tr("save.all.research_no_loss"))
        if on := skills.goes_on(results):
            self._point(trn("save.all.research_goes_on", len(on),
                            names=T._and(tr("save.all.quoted", name=x)
                                         for x in on)))
        self._col.addStretch(1)
        self._end_with("")

    @property
    def research(self) -> bool:
        """Whether the research is to be finished."""
        return self._box is None or self._box.isChecked()


class TrustDialog(_Bulk):
    """Whether everybody's Trust goes to the most, or (``value`` LOW) to
    none. The people are asked anew what each choice means."""

    def __init__(self, people: M.PeopleEdits, value: int, family: str,
                 parent: QWidget):
        most = value == M.HIGH
        super().__init__(tr("save.all.trust_max_title" if most else
                            "save.all.trust_none_title"),
                         tr("save.all.trust_max_yes" if most else
                            "save.all.trust_none_yes"),
                         family, parent)
        self._people, self._value = people, value
        #: what the choices mean
        self.got = M.AllTrust()
        #: to stop just below the most for a gift, or not
        self._ways: list[_Check] = []
        self._unmet: _Check | None = None
        if most:
            # a gift that comes from nothing else is never risked
            risk = people.look_ahead(value, gifts=False, unmet=True).full
            if risk:
                self._col.addWidget(self._label(
                    tr("save.all.trust_owed"), 14))
                self._ways = self._choose((
                    tr("save.all.trust_stop", safe=M.SAFE),
                    tr("save.all.trust_go_on", high=M.HIGH)))
                for c in self._ways:
                    self._col.addWidget(c)
            if people.look_ahead(value, unmet=True).marked:
                self._unmet = self._tick(
                    tr("save.all.trust_unmet"), False, self._show)
                self._col.addWidget(self._unmet)
        self._col.addLayout(self._said)
        self._col.addStretch(1)
        self._first = self._ways[0] if self._ways else \
            self._unmet or self.cancelButton
        self._show()

    @property
    def gifts(self) -> bool:
        """Whether whoever owes a gift stops just below the most."""
        return not self._ways or self._ways[0].isChecked()

    @property
    def unmet(self) -> bool:
        return self._unmet is not None and self._unmet.isChecked()

    def _show(self) -> None:
        _clear(self._said)
        most = self._value == M.HIGH
        got = self.got = self._people.look_ahead(
            self._value, gifts=self.gifts, unmet=self.unmet)
        n = got.changed
        if n:
            up = n - got.held
            self._say(
                trn("save.all.trust_to", n, value=self._value)
                if not got.held else
                trn("save.all.trust_to_safe", n, safe=M.SAFE) if not up else
                trn("save.all.trust_up", got.held, people=f"{n:,}",
                    up=f"{up:,}", high=M.HIGH, safe=M.SAFE), "gold", 16)
        if got.held and not self.gifts:
            self._point(trn("save.all.trust_stay", got.held, safe=M.SAFE))
        if got.marked:
            self._point(trn("save.all.trust_marked", got.marked))
            for text in self._people.side_effects(self._people.to_mark()[0]):
                self._point(text)
        if n and not most:
            self._point(tr("save.all.trust_shops"))
            self._point(tr("save.all.trust_keeps"))
            if got.raised:
                self._point(trn("save.all.trust_raised", got.raised))
        if got.left:
            self._say(tr("save.all.trust_left", what=E.commas(
                tr("save.all.trust_left_item", n=f"{k:,}", why=why)
                for k, why in got.left)), "dim", 13)
        self._end_with("" if n else tr("save.all.trust_nothing"))


def _to_complete(got: N.Sealed) -> str:
    """What to do about challenges that have no room for their rewards."""
    if not got.first:
        return trn("save.all.to_complete", got.lacks)
    return tr("save.all.to_complete_of", n=f"{got.lacks:,}",
              first=f"{got.first:,}")


def _make_room(got: N.Sealed) -> str:
    """The same when they can only be made ready now."""
    if not got.first:
        return trn("save.all.make_room", got.lacks)
    return tr("save.all.make_room_of", n=f"{got.lacks:,}",
              first=f"{got.first:,}")


#: what to know before Abyss Cressets are completed, and the choice to do it
CRESSETS = "save.all.cressets"


def cressets_too(n: int) -> str:
    return trn("save.all.tick_cressets", n)


class RoomDialog(_Bulk):
    """Whether to complete one challenge when things have to leave the bag
    for its reward."""

    def __init__(self, title: str, space: Space, leaves: list[str],
                 family: str, parent: QWidget):
        super().__init__(tr("save.all.room_title", challenge=title) if title
                         else tr("save.all.room_title_hidden"),
                         tr("save.all.room_yes"), family, parent)
        self._space, self._leaves = space, leaves
        self._col.addLayout(self._said)
        self._col.addStretch(1)
        self._show()

    def _show(self) -> None:
        _clear(self._said)
        self._say(tr("save.all.room_about"))
        self._room_from(self._space, self._leaves)
        self._end_with("")


class CampDialog(_Bulk):
    """Whether the Private Storage gets all its slots, which makes the camp
    the full-size one, or (not ``full``) goes back to what it had."""

    def __init__(self, doc: OpenSave, full: bool, family: str,
                 parent: QWidget):
        slots = C.FULL_SIZE if full else doc.storage_before
        super().__init__(tr("save.all.bigger_title" if full else
                            "save.all.smaller_title", n=f"{slots:,}"),
                         tr("save.all.bigger_yes" if full else
                            "save.all.smaller_yes", n=f"{slots:,}"),
                         family, parent)
        self._doc, self._full, self._slots = doc, full, slots
        #: the player's word that he didn't build it, when nothing else says
        #: so
        self._not_me: _Check | None = None
        if not full and not doc.camp_is_certain:
            self._not_me = self._first = self._tick(
                tr("save.all.smaller_not_me"), False, self._show)
        self._col.addLayout(self._said)
        if self._not_me is not None:
            self._col.addWidget(self._not_me)
        self._col.addStretch(1)
        self._show()

    def _show(self) -> None:
        _clear(self._said)
        self._say(tr("save.all.storage_from_to",
                     old=f"{self._doc.storage_size:,}",
                     new=f"{self._slots:,}"), "gold", 16)
        (self._bigger if self._full else self._smaller)(self._doc)
        self._end_with("" if self._not_me is None or self._not_me.isChecked()
                       else tr("save.all.smaller_tick"))

    def _bigger(self, doc: OpenSave) -> None:
        jobs, was = doc.camp_jobs(), doc.storage_size
        room = sum(j.livestock for j in jobs)
        paid = sum(j.contribution for j in jobs)
        self._point(tr("save.all.bigger_camp"))
        self._point(trn("save.all.bigger_skip", len(jobs)))
        self._say(trn("save.all.bigger_lost_one" if len(jobs) == 1 else
                      "save.all.bigger_lost_many", room,
                      contribution=f"{paid:,}"), "gold")
        self._point(tr("save.all.bigger_load", n=f"{was:,}"))
        self._point(tr("save.all.bigger_back", n=f"{was:,}"))

    def _smaller(self, _doc: OpenSave) -> None:
        self._point(tr("save.all.smaller_camp"))
        self._point(tr("save.all.smaller_jobs"))
        if self._not_me is not None:
            self._say(tr("save.all.smaller_yours"), "gold")


class SealedDialog(_Bulk):
    """How to do all challenges, or those of one card: have the game finish
    them, or only make the sealed ones ready."""

    def __init__(self, journal: N.JournalEdits, card: int, title: str,
                 family: str, parent: QWidget,
                 leaves: Leaves = lambda _n: []):
        self._leaves = leaves
        super().__init__(tr("save.all.sealed_title", card=title) if title
                         else tr("save.all.sealed_title_all"),
                         tr("save.all.sealed_yes"), family, parent)
        self._journal, self._card = journal, card
        got = journal.look_ahead(card)
        tiles = [journal.tile(k) for k, c in journal.card_of.items()
                 if card in (0, c.key)]
        #: whether none of them is sealed, and whether all are Cressets
        self._plain = not any(t.sealed for t in tiles)
        self._all_cressets = all(t.cresset for t in tiles)
        # a full bag has no room for rewards, but making ready needs none
        ready = not got.ended \
            and journal.look_ahead(card, end=False).ready > 0
        if ready and got.full:
            self._col.addWidget(self._label(
                f"{tr('save.all.sealed_no_room')} {_make_room(got)}", 14))
        self._ways = [] if self._plain else self._choose((
            tr("save.all.sealed_complete"), tr("save.all.sealed_ready")))
        for c in self._ways:
            self._col.addWidget(c)
        #: whether to complete those that aren't sealed as well
        self._also: _Check | None = None
        if got.more and not self._plain:
            self._also = self._tick(
                trn("save.all.tick_plain_too", got.more), False, self._show)
            self._col.addWidget(self._also)
        #: and those about an Abyss Cresset
        self._lit: _Check | None = None
        if got.unlit and not self._all_cressets:
            self._lit = self._tick(cressets_too(got.unlit), False, self._show)
            self._col.addWidget(self._lit)
        self._col.addLayout(self._said)
        self._col.addStretch(1)
        if self._ways:
            self._ways[1].setChecked(ready)
            self._first = self._ways[not self.end]
        self._show()

    @property
    def end(self) -> bool:
        """Whether the game is to finish them."""
        return not self._ways or self._ways[0].isChecked()

    @property
    def more(self) -> bool:
        """Whether those that aren't sealed are completed too."""
        return self._plain or self._also is not None \
            and self._also.isChecked()

    @property
    def cressets(self) -> bool:
        """Whether those about an Abyss Cresset are completed too. The player
        opened this for them when there is nothing else on the card."""
        return self._all_cressets or self._lit is not None \
            and self._lit.isChecked()

    def _show(self) -> None:
        _clear(self._said)
        got = self._journal.look_ahead(self._card, self.end, self.more,
                                       self.cressets)
        if got.ended:
            self._say(trn("save.all.will_complete", got.ended), "gold", 16)
            if not self._room_from(got.space, self._leaves(got.space.moves)) \
                    and got.slots:
                self._point(trn("save.all.slots_needed", got.slots))
            if got.cressets:
                self._point(tr(CRESSETS))
            self._point(tr("save.all.sealed_achievements"))
        if got.ready:
            self._say(trn("save.all.will_be_ready_too" if got.ended else
                          "save.all.will_be_ready", got.ready),
                      "gold", 14 if got.ended else 16)
        if got.full or got.kept:
            text = trn("save.all.no_room_both_one" if got.full == 1 else
                       "save.all.no_room_both_many", got.kept,
                       left_out=f"{got.full:,}") if got.full and got.kept \
                else trn("save.all.no_room_out", got.full) if got.full \
                else trn("save.all.no_room_kept", got.kept)
            text += " " + _to_complete(got)
            if got.full:
                text += " " + tr("save.all.more_room")
                if not self._plain:
                    text += " " + tr("save.all.or_make_ready")
            self._say(text, "gold")
        if got.ended and self._card == 0:
            self._say(tr("save.all.one_first"))
        out = [text for n, text in (
            (got.done, tr("save.all.same_done", n=f"{got.done:,}")),
            (got.there, tr("save.all.same_there", n=f"{got.there:,}")),
            (got.early, tr("save.all.same_early", n=f"{got.early:,}")),
            (got.dlc, tr("save.all.same_dlc", n=f"{got.dlc:,}",
                         dlc=self._journal.dlc.name))) if n]
        if out:
            self._say(tr("save.all.same", what=reduce(
                lambda a, b: tr("save.all.list_semicolon", first=a, next=b),
                out)), "dim", 13)
        for n, why in got.other:
            self._say(trn("save.all.challenges_left_out", n, why=why),
                      "dim", 13)
        if got.play:
            self._say(trn("save.all.to_be_played", got.play), "dim", 13)
        # by what happens: the other ticks complete some in either way
        self.yesButton.setText(tr(
            "save.all.sealed_yes" if got.ended or self.end and not got.ready
            else "save.all.sealed_yes_ready"))
        self._LAST = " ".join((
            *([] if self._plain else [tr("save.all.tried")]),
            *([tr("save.all.tried_not_plain")] if got.plain else []),
            *([tr("save.all.tried_not_cressets")] if got.cressets else []),
            tr("save.all.backup")))
        self._end_with("" if got.ended or got.ready else tr(
            "save.all.sealed_bag_full" if got.full or got.kept else
            "save.all.ask_nothing"))
