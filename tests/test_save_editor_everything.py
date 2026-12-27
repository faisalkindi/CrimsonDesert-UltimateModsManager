"""Everything the save editor adds to what a player knows, in one save: all
skills, everybody met, the whole Journal, the map's areas, with Trust and
money. On a made-up save, and on real saves with the game's own tables
(skipped without ``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see
``test_save_editor_real``)."""
from __future__ import annotations

import random
from collections.abc import Callable

import pytest

from cdumm.engine import journal_tables as J
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_map as M
from tests import journal_synthetic as Q
from tests import people_synthetic as H
from tests.test_save_editor_parts import (  # noqa: F401 - fixtures
    ANNA,
    body,
    gate,
    know,
    known,
    make,
    read_all,
)
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor


def one_book(c) -> None:
    """The people are in the Journal's book too, as in the game."""
    book, mine = c._journal_book, c._people_book.knowledge
    book.entries.update(mine.entries)
    book.wanted.update(mine.wanted)
    book.counts.update(mine.counts)
    c._people_book.knowledge = book


def written(doc: S.OpenSave) -> bytes:
    return S._edited_body(doc, doc._edits, list(doc._added.values()))[0]


def same_answers(doc: S.OpenSave) -> int:
    """What both parts say of everybody the save doesn't have."""
    j, e = doc.journal, doc.people
    asked = 0
    for k in e.book.people:
        if k <= 0 or k in e._known:
            continue
        a, b = j.rule(k), e.rule(k)
        assert (bool(a.why), a.alone, bool(a.warn), a.about or b.about) == (
            bool(b.why), b.alone, bool(b.warn), b.about), k
        assert e.why_not_met(k) == b.why
        asked += 1
    return asked


# ── the two parts that add people ──────────────────────────────────────


@pytest.mark.parametrize("kind", [
    J.READ, J.QUEST, J.ASKED, J.HIDDEN, J.PAPER, J.REMATCH, J.STORY, J.HOUSE,
    J.SHOP, J.SKILL, J.NEXUS])
@pytest.mark.parametrize("missions", [
    {1: 5}, {H.SEEK: 1}, {H.SEEK: 2, H.FEAST: 2}, {H.SEEK: 5, H.FEAST: 5}])
def test_both_parts_say_the_same(make, kind, missions):  # noqa: F811
    def change(c) -> None:
        one_book(c)
        of = c._journal_book.entries
        for k in (H.EMIL, H.GERDA):
            of[k] = J.Entry(k, "Somebody", kind=kind, dlc=k == H.GERDA)
    assert same_answers(make(change, missions={
        k: {"_state": s} for k, s in missions.items()})) == 3


@pytest.mark.parametrize("state", ["the save's", None, 1, 2, 5])
def test_both_parts_say_the_same_in_real_saves(
        slot, cat, gate, monkeypatch, state):  # noqa: F811
    """Of all of them, whatever the steps are at."""
    doc = S.open_save(slot, cat)
    read_all(doc)
    if state != "the save's":
        class Steps(dict):
            def get(self, _key, _other=None):
                return state
        monkeypatch.setattr(doc.people, "_missions", Steps())
        monkeypatch.setattr(doc.journal, "_state", lambda _key: state)
    book = doc.journal.book
    everybody = [k for k in doc.people.book.people if k > 0]
    assert len(everybody) > 400
    assert not any(book.entries[k].partners for k in everybody)
    assert same_answers(doc) + sum(
        k in doc.people._known for k in everybody) == len(everybody)


# ── all at once ────────────────────────────────────────────────────────


def the_skills(doc: S.OpenSave) -> None:
    if not all(doc.skills.shut(t.owner) for t in doc.skills.book.trees):
        doc.skills.max_all()


def the_trust(doc: S.OpenSave) -> None:
    e = doc.people
    for c in [c for p in e.people() for c in e.cards(p.key)
              if not e.trust(c).why and e.trust(c).original != 40][:3]:
        e.set(c, 40)


def the_areas(doc: S.OpenSave) -> None:
    if not next(c for c in doc.map.choices() if c.id == M.AREAS).why:
        doc.map.set(M.AREAS, True)


STEPS: dict[str, Callable[[S.OpenSave], object]] = {
    "skills": the_skills,
    "people": lambda doc: doc.people.mark_everybody(),
    "journal": lambda doc: doc.journal.add_all(),
    "areas": the_areas,
    "trust": the_trust,
    "money": lambda doc: doc.set(S.MONEY, S.MONEY, 4321)}
ORDERS = [tuple(STEPS), tuple(reversed(STEPS)),
          ("areas", "money", "people", "journal", "trust", "skills")]


def all_at_once(doc: S.OpenSave, order: tuple[str, ...], every: bool) -> None:
    """Do all, look at what it makes, and take it back one by one. With
    ``every`` it is written after each of them."""
    was = body(doc)
    before = known(was)
    more = bool(doc.people.to_mark()[0] or doc.journal.can_add()
                or doc.map.choice(M.AREAS).adds)
    for name in order:
        STEPS[name](doc)
    lines = doc.changes()
    texts = [c.text for c in lines]
    assert len(texts) == len(set(texts)) <= 12
    assert all(t and t[0].isupper() and "{" not in t for t in texts)
    kept = doc.discard()
    assert not doc.changes() and written(doc) == was.to_bytes()
    doc.bring_back(kept)

    # take each back first once, then all the others in some order
    everything = written(doc)
    after = known(F.parse(everything))
    for seed in range(3 if every else 1):
        left = [c.id for c in doc.changes()]
        random.Random(seed).shuffle(left)
        while left:
            doc.undo(left.pop())
            there = {c.id for c in doc.changes()}
            left = [c for c in left if c in there]
            assert there == set(left)
            if every:
                now = known(F.parse(written(doc)))
                assert before.keys() <= now.keys() <= after.keys()
                assert all(before.get(k, 0) <= n <= after[k]
                           for k, n in now.items())
        assert not doc._edits and written(doc) == was.to_bytes()
        doc.discard()
        doc.bring_back(kept)
        assert [c.text for c in doc.changes()] == texts
    assert written(doc) == everything

    levels = doc.skills.levels()
    done, _backup = S.save(doc)
    read_all(done)
    after = known(body(doc))
    assert before.keys() <= after.keys() and not done.changes()
    assert all(after[k] >= n for k, n in before.items())
    new, entries = after.keys() - before.keys(), done.journal.book.entries
    assert new or not more              # a finished save has none left
    skills = done.skills.levels()
    assert skills == levels
    for k in new:
        if k in skills:
            assert after[k] == skills[k]
        elif k in entries and entries[k].kind not in (J.SKILL, J.NEXUS):
            assert after[k] == entries[k].level, entries[k].name
    # nothing more can be done at once, and nothing is offered twice
    assert not done.people.to_mark()[0] and not done.journal.can_add()
    (_bag, money), = S._coppers(S._bag(
        body(doc).block("InventorySaveData"))[1])
    assert money.int("_stackCount") == 4321


@pytest.mark.parametrize("order", ORDERS, ids=["on", "back", "mixed"])
def test_everything_in_a_made_up_save(make, order):  # noqa: F811
    doc = make(one_book)
    all_at_once(doc, order, True)
    assert known(body(doc)).keys() >= {H.EMIL, H.GERDA, Q.DOG}


def test_how_the_list_of_changes_reads(make):  # noqa: F811
    doc = make(one_book)
    for step in STEPS.values():
        step(doc)
    texts = [c.text for c in doc.changes()]
    assert texts.pop(0).startswith("Everyone, max all: 7 skills raised, free")
    assert texts == [
        "Marked as met: 2 people", "Map: 3 areas marked as found",
        "Trust with Anna: 20 \u2192 40", "Trust with Bram: 100 \u2192 40",
        "Trust with Carla: 30 \u2192 40",
        "Money: 345 Silver 67 Copper \u2192 43 Silver 21 Copper",
        "Knowledge: 8 unlocked at once"]


@pytest.mark.parametrize("order", ORDERS[:2], ids=["on", "back"])
def test_everything_in_a_real_save(slot, cat, order):  # noqa: F811
    doc = S.open_save(slot, cat)
    read_all(doc)
    all_at_once(doc, order, False)
