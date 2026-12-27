"""The people of a save: made-up ones, and real saves with the game's own
tables (skipped without ``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see
``test_save_editor_real``)."""
from __future__ import annotations

from dataclasses import replace

import pytest

from cdumm.engine import dlc_gate
from cdumm.engine import journal_tables as J
from cdumm.engine import knowledge_rule as R
from cdumm.engine import people_tables as T
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_map as M
from cdumm.engine import save_people as W
from cdumm.engine.mod_maker_data import BadValue
from cdumm.i18n import tr
from tests import people_synthetic as P
from tests import save_editor_synthetic as Y
from tests.map_synthetic import OPEN_DLC, SHUT_DLC
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor

FRIENDLY, FIELD = "FriendlySaveData", "FieldNPCSaveData"


def one(person: int) -> str:
    return f"{W.CARD}c{P.C.get(person, person)}"


def crowd(number: int) -> str:
    return f"{W.CARD}n{number}"


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    """The DLC gate says what the test wants."""
    state = {"dlc": OPEN_DLC}
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: state["dlc"])
    return state


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)

    def make(**how) -> S.OpenSave:
        at = Y.write_slot(tmp_path / "save" / "1" / "slot0",
                          save=P.save_body(**how))
        doc = S.open_save(S.Slot("Slot 0", at), P.Catalog())
        assert doc.people is None
        assert doc.open_people() is doc.people is not None
        return doc
    return make


def body(at: S.Slot) -> F.Body:
    return F.parse(F.decode((at.folder / S.SAVE).read_bytes()))


def exp(x: F.Obj) -> int | None:
    raw = x.raw("_exp")
    return None if raw is None else int.from_bytes(raw, "little", signed=True)


def stores(b: F.Body) -> tuple[dict, dict]:
    """The Trust in both places."""
    return ({x.int("_characterKey"): exp(x.raw("_levelData"))
             for x in b.block(FRIENDLY).list("_friendlyDataList")},
            {x.int("_fieldNpcSaveDataKey"): exp(x.raw("_friendly"))
             for x in b.blocks if x.type.name == FIELD})


def names(people) -> list[str]:
    return [p.name for p in people]


# ── whom the player knows ──────────────────────────────────────────────


def test_who_is_known(make):
    e = make().people
    assert names(e.people()) == ["Anna", "Bram", "Carla", "Fritz", "Hans",
                                 "Ilse", "Jakob"]
    assert e.unknown() == 4 and len(e.people(everybody=True)) == 11
    # a Trust is enough, and an entry of the codex is enough
    e = make(known={P.CARLA: (1, 1)}, trust={P.LENA: 3}, field=()).people
    assert names(e.people()) == ["Carla", "Lena"]


def test_what_a_tie_may_tell(make):
    e = make().people
    told = {t.b: e.can_tell(t) for t in e.ties(P.ANNA) if t.a == P.ANNA}
    # Emil isn't known, nor what he alone tells of Hans
    assert told == {P.CARLA: True, P.EMIL: False, P.HANS: False,
                    P.FRITZ: True, P.GERDA: False}
    assert e.mates(P.GUILD) == [P.ANNA, P.BRAM, P.EMIL, P.FRITZ]


def test_nothing_of_a_later_level(make):
    e = make().people                       # all of them at level 1
    assert e.about(P.ANNA) == "Anna bakes in Oldtown."
    assert e.about(P.ANNA, True) == "Anna left Oldtown."
    robbed = next(t for t in e.ties(P.CARLA) if t.b == P.BRAM)
    assert not e.can_tell(robbed)
    assert e.factions(P.CARLA) == (P.CREW,) and not e.leader(P.BAND)
    assert e.factions(P.CARLA, True) == (P.BAND, P.CREW)
    assert e.leader(P.BAND, True) == P.CARLA
    e = make(known={**P.KNOWN, P.ANNA: (2, 11), P.CARLA: (2, 13)}).people
    assert e.about(P.ANNA) == "Anna left Oldtown."
    assert e.can_tell(robbed)
    assert e.factions(P.CARLA) == (P.BAND, P.CREW)
    assert e.leader(P.BAND) == P.CARLA
    # only a Trust: what the first level says
    e = make(known={P.BRAM: (1, 1)}).people
    assert e.level(P.ANNA) == 1 and e.level(P.EMIL) == 0
    assert e.about(P.ANNA) == "Anna bakes in Oldtown."


def test_the_trust_there_is(make):
    e = make().people
    t = e.trust(one(P.ANNA))
    assert (t.name, t.value, t.recorded, t.given, t.why) == (
        "Anna", 20, True, False, "")
    assert e.trust(one(P.BRAM)).given is None       # there is no gift
    # nobody talked to Carla yet: what she begins with
    t = e.trust(one(P.CARLA))
    assert (t.value, t.recorded, t.why) == (30, False, "")
    # of two, the one the save has; the value isn't there, which is 0
    assert e.cards(P.HANS) == [one(P.C[P.HANS] + 1)]
    assert e.trust(e.cards(P.HANS)[0]).value == 0
    assert e.cards(P.JAKOB) == []
    assert e.person_of(one(P.ANNA)) == P.ANNA
    assert e.person_of(crowd(3)) is None


def test_the_others(make):
    e = make().people
    got = {t.card: (t.name, t.value) for t in e.others()}
    assert got == {
        one(P.HORSE): ("Horse", 80), crowd(3): ("Hen (1)", 7),
        crowd(4): ("Hen (2)", 0), crowd(5): (f"Somebody ({P.STONE})", 0),
        one(P.ALONE): ("Somebody Alone, A stall", -10)}
    assert "Pets and mounts" in e.trust(one(P.HORSE)).why
    assert "no Trust" in e.trust(crowd(5)).why
    assert not e.trust(crowd(3)).why and not e.trust(one(P.ALONE)).why


# ── setting it ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", [0, 1, 50, 95, 100])
def test_both_places_get_it_and_nothing_else(make, value):
    doc = make()
    before, (listed, field) = doc._body, stores(doc._body)
    doc.people.set(one(P.ANNA), value)
    done, _backup = S.save(doc)
    after = body(done.slot)
    want = {k: value if k == P.C[P.ANNA] else v for k, v in listed.items()}
    assert stores(after) == (want, {**field, 1: value})
    assert {at[-1] for at in F.differences(before, after)} == {"_exp"}
    assert len(F.differences(before, after)) == 2
    assert done.people.trust(one(P.ANNA)).original == value
    assert not done.changes()


def test_a_value_that_wasnt_there(make):
    doc = make()
    card = doc.people.cards(P.HANS)[0]
    doc.people.set(card, 0)                 # as it is
    assert not doc.changes()
    doc.people.set(card, 40)
    done, _b = S.save(doc)
    assert stores(body(done.slot))[0][P.C[P.HANS] + 1] == 40


def test_somebody_the_save_has_no_trust_with(make):
    doc = make()
    doc.people.set(one(P.CARLA), 100)
    done, _b = S.save(doc)
    new = body(done.slot).block(FRIENDLY).list("_friendlyDataList")[-1]
    assert new.int("_characterKey") == P.C[P.CARLA]
    level = new.raw("_levelData")
    assert (level.int("_level"), exp(level)) == (0, 100)
    counters = [f.name for f in level.type.fields if f.kind == 4]
    assert len(counters) == 4
    assert all(level.raw(n).type.name == "FriendlyDailyCountSaveData"
               and not any(v is not None for v in level.raw(n).values)
               for n in counters)
    # and none out in the world is made up
    assert len(stores(body(done.slot))[1]) == len(P.FIELD)


@pytest.mark.parametrize("types", [P.TYPES, [
    (n, [x for x in f if x[0] != "_presentDailyCountData"])
    for n, f in P.TYPES]])
def test_the_first_trust_of_a_save(make, types, monkeypatch):
    if types is not P.TYPES:                # an older one, with less in it
        monkeypatch.setattr(P, "_COUNTERS", P._COUNTERS[:3])
    doc = make(people=[], field=(), types=types)
    doc.people.set(one(P.CARLA), 60)
    doc.people.set(one(P.ANNA), 10)
    done, _b = S.save(doc)
    assert stores(body(done.slot)) == (
        {P.C[P.CARLA]: 60, P.C[P.ANNA]: 10}, {})


def test_one_of_the_crowd(make):
    doc = make()
    listed, field = stores(doc._body)
    doc.people.set(crowd(3), 100)
    done, _b = S.save(doc)
    assert stores(body(done.slot)) == (listed, {**field, 3: 100})


def test_together_with_everything_else(make):
    doc = make()
    assert doc.open_map() is not None
    doc.set(S.MONEY, S.MONEY, 5)
    doc.people.set(one(P.ANNA), 100)
    doc.people.set(one(P.CARLA), 100)
    doc.map.set(M.FOG, True)
    know = min(doc.skills.can_learn())
    level = doc.skills.level(know) + 1
    doc.skills.set_level(know, level)
    assert len(doc.changes()) == 5
    done, _b = S.save(doc)
    assert done.people is not None and done.map is not None
    assert done.people.trust(one(P.CARLA)).value == 100
    assert done.skills.level(know) == level and not done.changes()


def test_changes_undo_discard_and_bring_back(make):
    doc = make()
    e = doc.people
    e.set(one(P.ANNA), 100)
    e.set(crowd(3), 50)
    a, b = doc.changes()
    assert (a.text, a.card) == ("Trust with Anna: 20 \u2192 100", one(P.ANNA))
    assert b.text == "Trust with Hen (1): 7 \u2192 50"
    doc.undo(a.id)
    assert e.trust(one(P.ANNA)).value == 20 and len(doc.changes()) == 1
    kept = doc.discard()
    assert not doc.changes()
    doc.bring_back(kept)
    assert [c.card for c in doc.changes()] == [crowd(3)]
    e.set(crowd(3), 7)                      # as it was
    assert not doc.changes()


@pytest.mark.parametrize("value", [-1, 101, 1000])
def test_only_from_0_to_100(make, value):
    e = make().people
    with pytest.raises(BadValue, match="from 0 to 100"):
        e.set(one(P.ANNA), value)
    assert e.trust(one(P.ANNA)).value == 20


def test_a_gift_that_comes_from_nothing_else(make):
    doc = make()
    e, card = doc.people, doc.people.cards(P.HANS)[0]
    t = e.trust(card)
    assert (t.top, t.given, t.character.gives) == (99, False, "The Tongs")
    with pytest.raises(BadValue, match="99 is the most"):
        e.set(card, 100)
    doc._edits[card, W.TRUST] = 100         # nor by another way
    with pytest.raises((S.SaveProblem, F.UnknownSave)):
        S.save(doc)
    e.set(card, 99)
    done, _b = S.save(doc)
    assert done.people.trust(card).value == 99
    # once it was given, or with 100 already, there is nothing to lose
    who = P.C[P.HANS] + 1
    e = make(field=((1, who, None, 1),)).people
    assert e.trust(card).given and e.trust(card).top == 100
    e = make(trust={who: 100}, field=()).people
    e.set(card, 10)
    e.set(card, 100)
    assert e.trust(card).value == 100


# ── what is locked ─────────────────────────────────────────────────────


def test_a_quest_has_to_be_finished_first(make):
    e = make().people
    t = e.trust(one(P.FRITZ))
    assert "The Long Hunt" in t.why and "isn't finished" in t.why
    with pytest.raises(BadValue, match="Raise it in the game"):
        e.set(one(P.FRITZ), 100)
    # a quest the save hasn't got yet isn't named
    assert "The Long Hunt" not in make(quests={1: 5}).people.trust(
        one(P.FRITZ)).why
    e = make(quests={P.HUNT: 5}).people
    e.set(one(P.FRITZ), 100)
    # not known is not finished
    e = make(leave_out=("QuestSaveData",)).people
    assert e.trust(one(P.FRITZ)).why and not e.trust(one(P.ANNA)).why


def test_dlc_people(make, gate):
    known = {**P.KNOWN, P.GERDA: (1, 1)}
    gate["dlc"] = SHUT_DLC
    e = make(known=known).people
    assert e.trust(one(P.GERDA)).why == "Not here."
    with pytest.raises(BadValue, match=r"Not here\."):
        e.set(one(P.GERDA), 10)
    gate["dlc"] = OPEN_DLC
    doc = make(known=known)
    doc.people.set(one(P.GERDA), 10)
    assert doc.people.uses_dlc()
    gate["dlc"] = SHUT_DLC                  # by now it isn't there any more
    with pytest.raises(S.SaveProblem, match="people use the DLC"):
        S.save(doc)
    doc.people.undo(one(P.GERDA))
    assert not doc.people.uses_dlc()


def test_two_trusts_with_one_person_are_told_apart(make):
    two = {P.C[P.HANS]: 10, P.C[P.HANS] + 1: 20}
    e = make(trust={**P.TRUST, **two}).people
    assert [e.trust(c).name for c in e.cards(P.HANS)] == [
        "Hans (1)", "Hans (2)"]
    assert e.trust(one(P.ANNA)).name == "Anna"


@pytest.mark.parametrize("field", [
    ((1, P.C[P.ANNA], 21, 0),), ((1, P.C[P.ANNA], None, 0),),
    ((1, P.C[P.ANNA], 20, 0), (2, P.C[P.ANNA], 3, 0))])
def test_two_values_that_dont_agree(make, field):
    e = make(field=field).people
    assert "isn't changed" in e.trust(one(P.ANNA)).why
    assert not e.trust(one(P.BRAM)).why


def test_only_out_in_the_world(make):
    e = make(trust={}, field=((1, P.C[P.ANNA], 20, 0),)).people
    assert "isn't changed" in e.trust(one(P.ANNA)).why


def test_whoever_wasnt_met(make):
    e = make().people
    assert "don't know them" in e.trust(one(P.EMIL)).why
    assert "more than one" in e.trust(e.cards(P.ILSE)[0]).why


@pytest.mark.parametrize("types", [
    [(n, [("_exp", "int64", 0, 4) if x[0] == "_exp" else x for x in f])
     for n, f in P.TYPES],
    [t for t in P.TYPES if t[0] != FIELD]])
def test_a_save_that_is_kept_differently(make, types, monkeypatch):
    if len(types) == len(P.TYPES):
        monkeypatch.setattr(P, "level", lambda _v: (
            "ExperienceLevelSaveData", {"_level": 0}))
    e = make(types=types, field=FIELD_NONE).people
    assert "doesn't know the way" in e.why
    assert e.trust(one(P.ANNA)).why == e.why


FIELD_NONE = ()


def test_twice_the_same_is_refused(make):
    twice = [("FriendlyElementSaveData", {
        "_characterKey": P.C[P.ANNA], "_levelData": P.level(3)})] * 2
    assert make(people=twice).people.why
    assert make(field=((3, P.HEN, 1, 0), (3, P.HEN, 2, 0))).people.why


def test_no_counter_that_isnt_known(make):
    types = [(n, [*f, ("_strange", P.OBJ, 4, 8)]
              if n == "ExperienceLevelSaveData" else f) for n, f in P.TYPES]
    doc = make(types=types)
    doc.people.set(one(P.CARLA), 100)
    with pytest.raises((S.SaveProblem, F.UnknownSave)):
        S.save(doc)


# ── what it opens ──────────────────────────────────────────────────────


def opened(e: W.PeopleEdits, person: int, everything: bool = False) -> dict:
    return {o.ware.name: (o.words, o.holds, o.why)
            for o in e.opens(one(person), everything)}


def test_the_whole_condition(make, gate):
    gate["dlc"] = SHUT_DLC
    e = make().people
    assert opened(e, P.ANNA) == {
        "Bread": ("Trust 50 or more.", False, ""),
        "Cake Recipe": ("Trust 100 and you don't have it yet.", False, ""),
        "Map": (("(Trust 100 or Trust 100 with somebody you don't know "
                 "yet) and you have learned something that comes later."), False, ""),
        "Medal": (("Trust 100 and \u201cThe Long Hunt\u201d is finished and "
                   "\u201cThe Feast\u201d is finished and something else "
                   "CDUMM can't read."), False, ""),
        "Pearl": ("Trust 100.", False, "Not here.")}
    everything = opened(e, P.ANNA, True)
    assert "Trust 100 with Emil" in everything["Map"][0]
    assert "The Hidden Door" in everything["Map"][0]
    assert [o.at for o in e.opens(one(P.ANNA))] == [50, 100, 100, 100, 100]


def test_what_holds_goes_with_the_changes(make):
    e = make(quests={P.HUNT: 5}).people
    e.set(one(P.ANNA), 100)
    got = opened(e, P.ANNA)
    assert got["Bread"][1] is True and got["Cake Recipe"][1] is True
    assert got["Map"][1] is False
    assert got["Medal"][1] is None          # one part can't be read
    e = make(known={**P.KNOWN, P.RECIPE: (1, 1)}).people
    e.set(one(P.ANNA), 100)
    assert opened(e, P.ANNA)["Cake Recipe"][1] is False
    # nothing is said of quests that weren't read
    e = make(leave_out=("QuestSaveData",)).people
    assert e.holds(T.Need(T.QUEST, key=P.HUNT)) is None


def test_a_shop_the_dlc_has_a_copy_of(make, gate):
    assert opened(make().people, P.CARLA) == {
        "Hammer": ("Trust 50 or more.", False, ""),
        "Anvil": ("Trust 100.", False, "")}
    gate["dlc"] = SHUT_DLC
    assert opened(make().people, P.CARLA) == {
        "Hammer": ("Trust 100.", False, ""),
        "Anvil": ("Trust 100.", False, "Not here.")}


def test_no_book_no_people(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    c = P.Catalog()
    c._people_book = None
    at = Y.write_slot(tmp_path / "slot0", save=P.save_body())
    doc = S.open_save(S.Slot("Slot 0", at), c)
    assert doc.open_people() is None and not doc.changes()


# ── marking somebody as met ────────────────────────────────────────────


def met(person: int) -> str:
    return f"{W.MET}{person}"


def entries(b: F.Body) -> list[tuple]:
    return [(x.int("_key"), x.int("_level"), x.int("_learnedFieldTime"),
             bool(x.int("_isNewMark")))
            for x in b.block("KnowledgeSaveData").list("_list")]


def test_somebody_is_met_like_in_the_game(make):
    doc = make()
    e, before = doc.people, doc._body
    assert e.why_not_met(P.EMIL) == "" and not e.is_known(P.EMIL)
    e.mark(P.EMIL)
    assert e.is_marked(P.EMIL) and e.level(P.EMIL) == 1
    assert not e.was_known(P.EMIL) and "Emil" in names(e.people())
    assert e.unknown() == 3
    (c,) = doc.changes()
    assert (c.text, c.card) == ("Marked as met: Emil", met(P.EMIL))
    assert e.person_of(c.card) == P.EMIL
    done, _b = S.save(doc)
    after = body(done.slot)
    # one new entry, at the newest time there is, and no Trust
    now = max(t or 0 for _k, _l, t, _n in entries(before))
    assert entries(after) == [*entries(before), (P.EMIL, 1, now, True)]
    assert stores(after) == stores(before)
    assert len(F.differences(before, after)) == 1
    assert done.people.was_known(P.EMIL) and not done.changes()
    done.people.mark(P.EMIL)                # nothing to do any more
    assert not done.changes()


def test_taking_it_back_leaves_the_save_as_it_was(make):
    doc = make()
    e, was = doc.people, doc._body.to_bytes()
    e.mark(P.EMIL)
    e.set(one(P.EMIL), 50)                  # which can't be without it
    e.set(one(P.ANNA), 60)
    assert len(doc.changes()) == 3
    doc.undo(doc.changes()[0].id)
    assert [c.card for c in doc.changes()] == [one(P.ANNA)]
    doc.undo(doc.changes()[0].id)
    assert not doc._edits and not e.is_known(P.EMIL)
    assert S._edited_body(doc, doc._edits, [])[0] == was


def test_who_has_a_trust_already_keeps_it(make):
    """Known by a Trust, and so nothing to mark: it isn't touched."""
    e = make(known={}).people
    assert e.is_known(P.ANNA)
    e.mark(P.ANNA)
    assert not e.is_marked(P.ANNA)


def test_met_and_trusted_at_once(make):
    doc = make()
    e = doc.people
    with pytest.raises(BadValue, match="or mark them as met"):
        e.set(one(P.EMIL), 50)
    e.mark(P.EMIL)
    e.set(one(P.EMIL), 50)
    done, _b = S.save(doc)
    assert done.people.trust(one(P.EMIL)).value == 50
    assert P.EMIL in {k for k, *_ in entries(body(done.slot))}


@pytest.mark.parametrize(("how", "who", "why"), [
    ({}, P.DORIS, "A quest needs you"),
    ({"missions": {P.SEEK: 2}}, P.DORIS, "going on waits for you"), ({}, -P.LENA, "no entry for them"),
    ({"missions": {P.FEAST: 2}}, P.EMIL, "challenge that is going on"),
    ({"leave_out": ("QuestSaveData",)}, P.EMIL, "couldn't read enough")])
def test_who_has_to_be_met_in_the_game(make, how, who, why):
    doc = make(**how)
    e = doc.people
    assert why in e.why_not_met(who)
    with pytest.raises(BadValue, match=why):
        e.mark(who)
    assert not doc.changes() and who not in e.to_mark()[0]
    # nor by another way
    doc._edits[met(who), W.ON] = 1
    with pytest.raises((S.SaveProblem, F.UnknownSave)):
        S.save(doc)


@pytest.mark.parametrize("state", [None, 1, 5])
def test_a_challenge_that_doesnt_run_holds_nobody(make, state):
    e = make(missions={P.FEAST: state} if state else {1: 5}).people
    assert e.why_not_met(P.EMIL) == ""


def test_uses_that_cant_be_read_hold_everybody(make):
    e = make().people
    e.book.knowledge = None
    assert e.to_mark()[0] == []
    assert "couldn't read enough" in e.why_not_met(P.EMIL)


def change(e: W.PeopleEdits, who: int, **more) -> None:
    """The game's files say something else about somebody's entry."""
    of = e.book.knowledge.entries
    of[who] = replace(of[who], **more)


def test_a_quest_that_is_finished_holds_nobody(make):
    """It has seen what it waited for, and the Journal goes by that too."""
    assert make(missions={P.SEEK: 5}).people.rule(P.DORIS) == R.Early()


@pytest.mark.parametrize(("kind", "why"), [
    (J.ASKED, "miss that"), (J.HIDDEN, "never shows them"),
    (J.SKILL, "Skills part")])
def test_kinds_that_stay_out(make, kind, why):
    e = make().people
    change(e, P.EMIL, kind=kind)
    assert why in e.why_not_met(P.EMIL)
    assert P.EMIL not in e.to_mark()[0]


@pytest.mark.parametrize(("kind", "warn"), [
    (J.PAPER, "reading a paper"), (J.REMATCH, "rematch with them")])
def test_some_are_only_marked_alone(make, kind, warn):
    doc = make()
    e = doc.people
    change(e, P.EMIL, kind=kind)
    keys, left = e.to_mark()
    assert keys == [P.GERDA] and [n for n, _why, alone in left if alone] == [1]
    r = e.rule(P.EMIL)
    assert r.alone and not r.why and warn in r.warn
    e.mark_everybody()
    assert not e.is_marked(P.EMIL)
    e.mark(P.EMIL)
    done, _b = S.save(doc)
    assert {P.EMIL, P.GERDA} <= {k for k, *_ in entries(body(done.slot))}


def test_things_for_the_house_hold_nobody(make):
    e = make().people
    change(e, P.EMIL, kind=J.HOUSE)
    assert P.EMIL in e.to_mark()[0]
    assert "Things for your house unlock." in e.side_effects([P.EMIL])


def test_whom_every_game_starts_with(make):
    """Known without a row in the save, but no Trust is made up."""
    doc = make(known={k: v for k, v in P.KNOWN.items() if k != P.CARLA})
    change(doc.people, P.CARLA, kind=J.DEFAULT, default=True)
    e = W.PeopleEdits(doc._body, doc.people.book, {}, OPEN_DLC)
    assert e.is_known(P.CARLA) and e.level(P.CARLA) == 1
    assert P.CARLA not in e.to_mark()[0]
    assert "keeps no Trust" in e.trust(one(P.CARLA)).why


def test_at_the_level_of_the_entry(make):
    doc = make()
    change(doc.people, P.EMIL, level=2)
    doc.people.mark(P.EMIL)
    done, _b = S.save(doc)
    assert (P.EMIL, 2) in {(k, n) for k, n, *_ in entries(body(done.slot))}


def test_no_entries_in_the_save(make):
    e = make(known={}, leave_out=("KnowledgeSaveData",)).people
    assert e is None or e.to_mark()[0] == []


def test_everybody_at_once_is_one_change(make):
    doc = make()
    e, was = doc.people, doc._body.to_bytes()
    keys, left = e.to_mark()
    assert set(keys) == {P.EMIL, P.GERDA}
    assert sorted(left) == [
        (1, "a quest needs you to get to know them", False),
        (1, "the game has no entry for them, only their Trust", False)]
    assert "a quest needs" in str(left) and "only their Trust" in str(left)
    assert e.side_effects(keys) == [
        "Some shops may sell more.",
        "A challenge that counts people may finish sooner."]
    assert e.mark_everybody() == 2
    (c,) = doc.changes()
    assert (c.text, c.card) == ("Marked as met: 2 people", W.EVERYBODY)
    assert e.unknown() == 2 and e.mark_everybody() == 0
    kept = doc.discard()
    assert not doc.changes() and e.unknown() == 4
    doc.bring_back(kept)
    e.set(one(P.EMIL), 50)
    e.set(one(P.ANNA), 60)
    doc.undo(doc.changes()[0].id)           # as a whole
    assert [x.card for x in doc.changes()] == [one(P.ANNA)]
    doc.discard()
    assert S._edited_body(doc, doc._edits, [])[0] == was

    # one that was picked before stays by itself, and one can be taken out
    e.mark(P.EMIL)
    e.mark_everybody()
    assert [x.text for x in doc.changes()] == [
        "Marked as met: Emil", f"Marked as met: {e.book.people[P.GERDA].name}"]
    e.unmark(P.GERDA)
    assert [x.card for x in doc.changes()] == [met(P.EMIL)]


def test_the_most_trust_with_everybody(make):
    doc = make()
    e, was = doc.people, doc._body.to_bytes()
    e.set(one(P.ANNA), 50)
    kept = dict(doc._edits)
    ahead = e.look_ahead(W.HIGH)
    assert doc._edits == kept
    got = e.set_all(W.HIGH)
    assert got == ahead and not got.marked and not got.raised
    # Anna, one of the two called Hans, and whoever waits for a gift
    to = {c: e.trust(c).value for (c, n) in doc._edits if n == W.TRUST_ALL}
    assert to[one(P.ANNA)] == 99 and to[crowd(3)] == to[crowd(4)] == 100
    assert to[f"people/c{P.C[P.HANS] + 1}"] == 99
    assert to[one(P.CARLA)] == 100          # the save had none with her
    assert to[f"people/c{P.ALONE}"] == 100
    assert one(P.BRAM) not in to            # has it already
    # who can't be changed stays, and CDUMM says why
    assert {why for _n, why in got.left} == {
        "pets and mounts", "in a quest that isn't finished",
        "who need something done in the game first"}
    assert got.held == 2 and not got.full and got.changed == len(to)
    [line] = doc.changes()
    assert (line.card, line.text) == (
        W.ALL_TRUST, f"Trust with {len(to)} people: 99 or 100")
    done, _backup = S.save(doc)
    assert {c: done.people.trust(c).value for c in to} == to
    assert done.people.trust(one(P.FRITZ)).value == 5
    assert not done.people.is_known(P.EMIL)
    # with the gifts at risk; the one that comes from nothing else isn't
    got = e.set_all(W.HIGH, gifts=False)
    assert e.trust(one(P.ANNA)).value == 100 and got.full == 1
    assert e.trust(f"people/c{P.C[P.HANS] + 1}").value == 99
    assert len(doc.changes()) == 1
    # one set by itself after it is a line of its own
    e.set(crowd(3), 40)
    assert [c.card for c in doc.changes()] == [crowd(3), W.ALL_TRUST] \
        or [c.card for c in doc.changes()] == [W.ALL_TRUST, crowd(3)]
    doc.undo(f"{W.ALL_TRUST}|{W.TRUST_ALL}")
    assert e.trust(one(P.ANNA)).value == 50 and len(doc.changes()) == 2
    for c in doc.changes():
        doc.undo(c.id)
    assert S._edited_body(doc, doc._edits, [])[0] == was


def test_no_trust_with_everybody(make):
    doc = make()
    e, was = doc.people, doc._body.to_bytes()
    e.set(one(P.ANNA), 100)
    got = e.set_all(W.LOW)
    assert got.raised == 1                  # who was an enemy
    assert not any(e.trust(c).value for c, n in doc._edits
                   if n == W.TRUST_ALL)
    assert e.trust(one(P.FRITZ)).value == 5
    [line] = doc.changes()
    assert line.text == f"Trust with {got.changed} people: 0"
    # nobody gets an empty Trust they didn't have
    assert one(P.ILSE) not in {c for c, _n in doc._edits}
    done, _backup = S.save(doc)
    assert done.people.trust(one(P.BRAM)).value == 0
    assert not done.people.look_ahead(W.LOW).changed
    kept = doc.discard()
    doc.bring_back(kept)
    e.set(one(P.BRAM), 100)                 # as it was: not a change
    assert e.trust(one(P.BRAM)).value == 100
    assert len(doc.changes()) == 1
    # the most goes in its place, and from there back to nothing
    e.set_all(W.HIGH)
    # Anna has more by hand than this gives, so she keeps that
    a, b = doc.changes()
    assert a.card == one(P.ANNA) and "99 or 100" in b.text
    assert e.trust(one(P.ANNA)).value == 100
    doc.undo(b.id)
    assert [c.card for c in doc.changes()] == [one(P.ANNA)]
    doc.undo(doc.changes()[0].id)
    assert S._edited_body(doc, doc._edits, [])[0] == was


def test_the_most_trust_with_those_that_werent_met(make, gate):
    doc = make()
    e, was = doc.people, doc._body.to_bytes()
    got = e.set_all(W.HIGH, unmet=True)
    assert got.marked == 2 and e.is_marked(P.EMIL) and e.is_marked(P.GERDA)
    assert not e.is_known(P.DORIS)          # a quest waits for her
    assert e.trust(one(P.EMIL)).value == 100 and e.uses_dlc()
    [line] = doc.changes()
    assert line.text.endswith("people: 99 or 100; 2 marked as met")
    done, _backup = S.save(doc)
    assert done.people.is_known(P.EMIL) and done.people.trust(
        one(P.EMIL)).value == 100
    # taking one of them out takes the Trust too
    e.unmark(P.EMIL)
    assert (one(P.EMIL), W.TRUST_ALL) not in doc._edits
    for (card, name) in list(doc._edits):   # only a mark is left
        if name == W.TRUST_ALL:
            del doc._edits[card, name]
    [line] = doc.changes()
    assert line.text == "1 marked as met"
    doc.undo(line.id)
    assert S._edited_body(doc, doc._edits, [])[0] == was
    gate["dlc"] = SHUT_DLC
    doc = make()
    assert doc.people.set_all(W.HIGH, unmet=True).marked == 1
    assert not doc.people.uses_dlc()


def test_no_trust_at_all_where_the_save_isnt_known(make):
    e = make(leave_out=("FriendlySaveData",)).people
    with pytest.raises(BadValue, match="doesn't know the way"):
        e.set_all(W.HIGH)


def test_the_order_of_picking_makes_no_difference(make):
    out = []
    for order in ((P.EMIL, P.GERDA), (P.GERDA, P.EMIL)):
        doc = make()
        for k in order:
            doc.people.mark(k)
        out.append(S._edited_body(doc, doc._edits, [])[0])
    assert out[0] == out[1]


def test_the_dlcs_people_only_with_it(make, gate):
    gate["dlc"] = SHUT_DLC
    e = make().people
    assert e.why_not_met(P.GERDA) == "Not here."
    assert e.to_mark()[0] == [P.EMIL]
    e.mark(P.EMIL)
    assert not e.uses_dlc()
    gate["dlc"] = OPEN_DLC
    doc = make()
    doc.people.mark_everybody()
    assert doc.people.uses_dlc()
    gate["dlc"] = SHUT_DLC
    with pytest.raises(S.SaveProblem, match="people use the DLC"):
        S.save(doc)


def test_what_is_met_opens_things_at_once(make):
    e = make().people
    need = T.Need(T.KNOWS, key=P.EMIL, low=1)
    assert not e.holds(need)
    e.mark(P.EMIL)
    assert e.holds(need) and not e.holds(T.Need(T.KNOWS, key=P.EMIL, low=2))


# ── real saves ─────────────────────────────────────────────────────────


@pytest.mark.parametrize("dlc", [OPEN_DLC, SHUT_DLC])
def test_everybody_of_a_real_save(slot, cat, gate, dlc):  # noqa: F811
    gate["dlc"] = dlc
    doc = S.open_save(slot, cat)
    e = doc.open_people()
    assert e is not None and e.book.knowledge.sorted
    was = doc._body.to_bytes()
    assert S._edited_body(doc, doc._edits, [])[0] == was
    before, unknown = entries(doc._body), e.unknown()
    keys, left = e.to_mark()
    assert len(keys) + sum(n for n, *_w in left) == unknown
    assert not set(keys) & {k for k, *_ in before}
    assert e.mark_everybody() == len(keys)
    assert len(doc.changes()) == bool(keys)
    if not keys:
        return
    kept = doc.discard()
    assert S._edited_body(doc, doc._edits, [])[0] == was
    doc.bring_back(kept)
    done, _b = S.save(doc)
    after = body(done.slot)
    got = entries(after)
    assert got[:len(before)] == before
    assert sorted(k for k, *_ in got[len(before):]) == sorted(keys)
    assert {(lv, new) for _k, lv, _t, new in got[len(before):]} == {(1, True)}
    assert len(F.differences(doc._body, after)) == 1
    assert not done.people or done.people.to_mark()[0] == []


@pytest.mark.parametrize("dlc", [OPEN_DLC, SHUT_DLC])
def test_every_trust_of_a_real_save(slot, cat, gate, dlc):  # noqa: F811
    """Everybody that can be changed is, and what is written has that in
    both places and nothing else."""
    gate["dlc"] = dlc
    doc = S.open_save(slot, cat)
    e = doc.open_people()
    assert e is not None and not e.why
    cards = [c for p in e.people() for c in e.cards(p.key)] + [
        t.card for t in e.others()]
    assert cards and len(set(cards)) == len(cards)
    # nobody is called the same
    called = [e.trust(c).name for c in cards]
    assert len(set(called)) == len(called)
    free = [c for c in cards if not e.trust(c).why]
    # both places have the same in every save there is
    assert not [c for c in cards if e.trust(c).why == tr(W._TWO_VALUES)]
    assert dlc.open or not any(e.trust(c).character.dlc for c in free)
    for c in free:
        old = e.trust(c).original
        # not the one it has, whether that is the most or stops below it
        e.set(c, e.trust(c).top if old != e.trust(c).top else 95)
    assert len(doc.changes()) == len(free)
    before = doc._body
    done, _backup = S.save(doc)
    new = {p[:-1] for p in e.write(F.parse(before.to_bytes()), doc._edits)
           if p[-1] == F.NEW}
    at = F.differences(before, body(done.slot), new)
    assert {before.blocks[p[0]].type.name for p in at} <= {FRIENDLY, FIELD}
    assert {p[-1] for p in at} <= {"_exp", F.NEW}
    assert all(done.people.trust(c).value == e.trust(c).value for c in free)


@pytest.mark.parametrize("dlc", [OPEN_DLC, SHUT_DLC])
@pytest.mark.parametrize("value, unmet", [
    (W.HIGH, False), (W.HIGH, True), (W.LOW, False)])
def test_all_trust_of_a_real_save(
        slot, cat, gate, dlc, value, unmet):  # noqa: F811
    gate["dlc"] = dlc
    doc = S.open_save(slot, cat)
    e = doc.open_people()
    was, before = doc._body.to_bytes(), doc._body
    known = {p.key for p in e.people()}
    got = e.set_all(value, unmet=unmet)
    assert got.changed and got.held + got.full <= got.changed
    [line] = doc.changes()
    assert bool(got.marked) == ("marked as met" in line.text) <= unmet
    for t in [e.trust(c) for p in e.people() for c in e.cards(p.key)
              ] + e.others():
        if t.why or not t.character.trust:
            assert not t.changed
        elif value == W.LOW:
            assert t.value == 0
        else:
            assert t.value == max(t.original, 99 if t.given is False
                                  or t.top == 99 else 100)
    assert {p.key for p in e.people()} - known == set(
        e._marked(doc._edits)) and len(e._marked(doc._edits)) == got.marked
    done, _backup = S.save(doc)
    new = {p[:-1] for p in e.write(F.parse(before.to_bytes()), doc._edits)
           if p[-1] == F.NEW}
    at = F.differences(before, body(done.slot), new)
    assert {before.blocks[p[0]].type.name for p in at} <= {
        FRIENDLY, FIELD, "KnowledgeSaveData"}
    assert {p[-1] for p in at} <= {"_exp", F.NEW}
    assert not done.people.look_ahead(value, unmet=unmet).changed
    doc.undo(line.id)
    assert not doc._edits and S._edited_body(doc, doc._edits, [])[0] == was


def test_nobody_a_quest_waits_for(slot, cat):  # noqa: F811
    doc = S.open_save(slot, cat)
    e = doc.open_people()
    held = [c for c in e.book.characters.values() if c.waits]
    assert len(held) == 2 and all(c.gift and c.trust for c in held)
    done = {q for q, s in (e._quests or {}).items() if s == 5}
    for c in held:
        assert bool(e.trust(f"{W.CARD}c{c.key}").why) or set(c.waits) <= done
