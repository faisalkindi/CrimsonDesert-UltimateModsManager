"""The save editor's skills: the rules on a made-up tree, and all of it on
the real game's trees and real saves. Those aren't in the repository, so
their parts are skipped without ``CDUMM_GAME_DIR`` (a game 2.07.0x folder)
and ``CDUMM_TEST_SAVES`` (a folder of slots, which are copied first).
"""
from __future__ import annotations

import os
import random
import re
import shutil
from dataclasses import replace
from pathlib import Path

import pytest

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import skill_tree as T
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X

pytestmark = pytest.mark.save_editor

SAVES = os.environ.get("CDUMM_TEST_SAVES", "")
REAL = S.find_slots(SAVES) if SAVES else []


@pytest.fixture(autouse=True)
def _places(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)


@pytest.fixture
def make(tmp_path):
    """Opens a made-up save with these skills."""
    def go(**lists) -> S.OpenSave:
        folder = Y.write_slot(tmp_path / "saves" / "1" / "slot0",
                              save=X.save_body(**lists))
        return S.open_save(S.Slot("Slot 0", folder), X.Catalog())
    return go


def state(doc: S.OpenSave) -> T._State:
    return T._read_state(doc._body.block(T.BLOCK))


def refused(doc: S.OpenSave, know: int, to: int) -> str:
    before = dict(doc._edits)
    with pytest.raises(D.BadValue) as e:
        doc.skills.set_level(know, to)
    assert doc._edits == before
    return str(e.value)


def written(doc: S.OpenSave) -> bytes:
    return S._edited_body(doc, doc._edits, list(doc._added.values()))[0]


# ── the rules ──────────────────────────────────────────────────────────


def test_what_a_save_holds(make):
    s = make().skills
    assert not s.note
    assert [s.level(k) for k in (X.SLASH, X.KICK, X.THROW, X.STORY)] \
        == [2, 1, 0, 1]
    assert s.points(0) == T.Points(3, 5) and s.points(2).spent == 0
    assert s.can_learn() == {X.SLASH, X.THROW, X.TRADE, X.STAMINA, X.AIM,
                             X.SHOT, X.ROAR}
    assert s.needs(X.THROW, 1) == [("Kick", True)]
    assert not s.changed()


def test_learning_and_saving(make):
    doc = make()
    doc.skills.set_level(X.SLASH, 3)
    doc.skills.set_level(X.THROW, 1)
    assert doc.skills.points(0) == T.Points(3, 8)
    assert [c.text for c in doc.changes()] == [
        ("Kliff, Slash: level 2 \u2192 3, free; Damiane and Oongka get 2 "
         "Abyss Links each"),
        ("Kliff, Throw: learned, free; Damiane and Oongka get 1 Abyss Link "
         "each")]
    done, _backup = S.save(doc)
    got = state(done)
    # new knowledge is newer than the newest the save had
    assert list(got.known.items()) == [
        (X.STORY, (1, 50)), (9999, (3, 60)), (X.SLASH, (3, 100)),
        (X.KICK, (1, 200)), (X.SWEEP, (1, 200)), (X.ALONE, (1, 10)),
        (X.SPIN, (1, 201)), (X.THROW, (1, 201))]
    assert got.paid == {X.SLASH: (3, 0), X.KICK: (1, 0), X.THROW: (1, 0)}
    # as if Kliff had paid with Abyss Artifacts from the bag
    assert got.points == {0: T.Points(3, 8), 1: T.Points(3, 3),
                          2: T.Points(4, 4)}
    assert not done.changes() and done.skills.level(X.SPIN) == 1


def test_nobody_has_to_have_abyss_links(make):
    doc = make(points={0: (0, 2), 1: (2, 2), 2: (2, 2)})
    s = doc.skills
    assert {X.SLASH, X.THROW, X.STAMINA, X.ROAR} <= s.can_learn()
    s.set_level(X.SLASH, 3)
    s.set_level(X.STAMINA, 2)
    assert s.points(0) == T.Points(0, 6)
    done, _backup = S.save(doc)
    # the three totals are still the same
    assert state(done).points == {0: T.Points(0, 6), 1: T.Points(6, 6),
                                  2: T.Points(6, 6)}
    purse = done._body.block(T.BLOCK).list("_skillPointSaveDataList")[0]
    assert purse.int("_currentSkillPoint") is None  # a 0 is left out
    assert done.money == doc.money
    assert [(i.key, i.count) for i in done.bag] \
        == [(i.key, i.count) for i in doc.bag]
    # the save counts it as paid, so taking it back gives links
    done.skills.set_level(X.STAMINA, 0)
    assert done.skills.points(0) == T.Points(2, 6)
    assert done.skills.points(1) == T.Points(6, 6)


def test_the_order_of_the_changes_makes_no_difference(make):
    wanted = {X.SLASH: 3, X.THROW: 1, X.STAMINA: 2, X.AIM: 1, X.ROAR: 1}
    got = set()
    for order in (list(wanted), list(reversed(wanted))):
        doc = make()
        for know in order:
            doc.skills.set_level(know, wanted[know])
        got.add(written(doc))
    assert len(got) == 1
    # nor does what was changed and changed back in between
    doc.skills.set_level(X.STAMINA, 0)
    doc.skills.set_level(X.STAMINA, 2)
    assert got == {written(doc)}
    # links given back and links for free are kept apart
    doc = make()
    doc.skills.set_level(X.KICK, 0)
    doc.skills.set_level(X.STAMINA, 2)
    assert doc.skills.points(0) == T.Points(4, 7)
    assert doc.skills.points(1) == T.Points(2, 2)


def test_a_level_that_costs_other_items_too(make):
    doc = make()
    body = doc._body.to_bytes()
    assert doc.skills.book.knows[X.TRADE].at(1).price \
        == "1 Abyss Link and 5 \u00d7 Stone"
    doc.skills.set_level(X.TRADE, 1)
    assert not doc.skills.used_up(X.TRADE, 0)
    doc.skills.set_level(X.TRADE, 0)
    assert written(doc) == body
    doc.skills.set_level(X.TRADE, 1)
    done, _backup = S.save(doc)
    assert state(done).paid[X.TRADE] == (1, 0)
    assert not done.skills.lock(X.TRADE)
    assert done.skills.used_up(X.TRADE, 0) == ["5 \u00d7 Stone"]
    done.skills.set_level(X.TRADE, 0)
    assert done.changes()[0].text == (
        "Kliff, Trade: not learned any more, gives back 1 Abyss Link, but "
        "not the 5 \u00d7 Stone")
    assert X.TRADE not in state(S.save(done)[0]).paid


def test_what_a_level_needs_is_still_needed(make):
    book = X.book()
    trade = book.knows[X.TRADE]
    book.knows[X.TRADE] = replace(trade, levels=(
        replace(trade.levels[0], needs=((X.ALONE, 1),)),))
    known = {k: v for k, v in X.KNOWN.items() if k != X.ALONE}
    doc = make(known=known)
    doc.skills.book = book
    assert refused(doc, X.TRADE, 1) == "Trade needs Alone first."


def test_more_links_than_a_save_can_hold(make):
    most = T.MOST_LINKS
    doc = make(points={0: (most - 4, most - 2), 1: (0, 0), 2: (1, 1)})
    doc.skills.set_level(X.SLASH, 3)            # just as many
    doc.skills.set_level(X.SLASH, 2)
    doc.skills.set_level(X.AIM, 1)
    doc.skills.set_level(X.SHOT, 1)
    assert doc.skills.points(0).total == most
    assert "65,535 Abyss Links" in refused(doc, X.ROAR, 1)
    assert S.save(doc)[0].skills.points(0) == T.Points(most - 2, most)


def test_what_others_need_stays(make):
    doc = make()
    assert refused(doc, X.SLASH, 1) \
        == "Kick needs Slash level 2. Take back Kick first."
    doc.skills.set_level(X.KICK, 0)
    assert doc.skills.level(X.SWEEP) == 0
    assert doc.skills.points(0).left == 4
    assert "only skill left" in refused(doc, X.SLASH, 1)
    assert refused(doc, X.THROW, 1) == "Throw needs Kick first."
    assert "Kliff starts with this skill" in refused(doc, X.SLASH, 0)
    # another character's counts as well
    doc.skills.set_level(X.AIM, 1)
    doc.skills.set_level(X.SLASH, 1)
    done, _backup = S.save(doc)
    assert state(done).paid == {X.AIM: (1, 2)}
    assert X.SLASH not in state(done).known     # as in a new game
    assert done.skills.level(X.SLASH) == 1


@pytest.mark.parametrize("know, to, why", [
    (X.STORY, 0, ""),
    (X.EXTRA, 1, "DLC"), (X.TRADE, 1, ""),
    (X.SLASH, 4, "highest level"), (X.KICK, 2, "highest level"),
    (X.THROW, -1, "isn't learned yet"),
    (X.STAMINA, 2, "")])
def test_what_is_left_alone(make, know, to, why):
    doc = make()
    if why:
        assert why in refused(doc, know, to)
    else:
        doc.skills.set_level(know, to)
        assert doc.skills.level(know) == to


def test_knowledge_learned_on_its_own_stays(make):
    # ALONE was there long before THROW was learned
    known = {**X.KNOWN, X.THROW: (1, 300)}
    doc = make(known=known, paid={**X.PAID, X.THROW: (1, 0)},
               points={**X.POINTS, 0: (2, 5)})
    doc.skills.set_level(X.THROW, 0)
    assert doc.skills.level(X.ALONE) == 1
    # and SWEEP was handed out by the story as well
    doc = make(follow=(X.SWEEP,))
    doc.skills.set_level(X.KICK, 0)
    assert doc.skills.level(X.SWEEP) == 1


def test_what_was_there_first_stays_after_a_save(make):
    # ALONE is the newest there is, and THROW would bring it
    doc = make(known={**X.KNOWN, X.ALONE: (1, 900)})
    was = state(doc)
    doc.skills.set_level(X.THROW, 1)
    doc, _backup = S.save(doc)
    assert state(doc).known[X.THROW] == (1, 901)
    assert not doc.skills.may_lose(X.THROW, 0)
    doc.skills.set_level(X.THROW, 0)
    doc, _backup = S.save(doc)
    assert doc.skills.level(X.ALONE) == 1
    assert (state(doc).known, state(doc).paid) == (was.known, was.paid)
    # the biggest time there is doesn't run over
    doc = make(known={**X.KNOWN, X.ALONE: (1, (1 << 64) - 1)})
    doc.skills.set_level(X.THROW, 1)
    assert S.save(doc)[0].skills.level(X.THROW) == 1


def test_what_may_have_been_learned_on_its_own_is_named(make):
    book = X.book()
    book.knows[X.SPIN] = replace(book.knows[X.SPIN], levels=(
        T.Level("Spin", ways=(T.WATCHED, T.LINKED)),))

    def look(**more):
        doc = make(known={**X.KNOWN, X.SLASH: (3, 100), **more.pop("known")},
                   paid={X.SLASH: (3, 0), X.KICK: (1, 0)},
                   points={**X.POINTS, 0: (1, 5)}, **more)
        doc.skills.book = book
        doc.skills.set_level(X.SLASH, 2)
        return doc

    # it came after SLASH was learned: with level 3, or before that
    doc = look(known={X.SPIN: (1, 300)})
    assert doc.skills.may_lose(X.SLASH, 2) == [(3, X.SPIN)]
    assert doc.skills.level(X.SPIN) == 0
    assert doc.changes()[0].text == ("Kliff, Slash: level 3 \u2192 2, gives "
                                     "back 2 Abyss Links, also gives up Spin")
    # known to be from the story, or from before SLASH
    for more in ({"known": {X.SPIN: (1, 300)}, "follow": (X.SPIN,)},
                 {"known": {X.SPIN: (1, 99)}}):
        doc = look(**more)
        assert not doc.skills.may_lose(X.SLASH, 2)
        assert doc.skills.level(X.SPIN) == 1
        assert "gives up" not in doc.changes()[0].text


def test_knowledge_older_than_what_a_lower_level_brought_stays(make):
    book = X.book()
    slash = book.knows[X.SLASH]
    one, two, three = slash.levels
    book.knows[X.SLASH] = replace(slash, levels=(
        one, replace(two, links=(X.ALONE,)), three))
    doc = make(known={**X.KNOWN, X.SLASH: (3, 100), X.ALONE: (1, 500),
                      X.SPIN: (1, 400)},
               paid={X.SLASH: (3, 0), X.KICK: (1, 0)},
               points={**X.POINTS, 0: (1, 5)})
    doc.skills.book = book
    # level 2 was learned at 500, so level 3 didn't bring what is from 400
    doc.skills.set_level(X.SLASH, 2)
    assert doc.skills.level(X.SPIN) == 1


def test_reset(make):
    doc = make()
    doc.skills.set_level(X.THROW, 1)
    doc.skills.set_level(X.STAMINA, 2)
    doc.skills.reset(X.STAMINA)
    assert doc.skills.level(X.STAMINA) == 0
    with pytest.raises(D.BadValue, match="Throw needs Kick"):
        doc.skills.reset(X.KICK)
    # the last one of the save stays
    assert doc.skills.reset_all(0) == 1
    assert doc.skills.points(0) == T.Points(4, 5)
    doc.skills.set_level(X.AIM, 1)
    assert doc.skills.reset_all(0) == 0
    with pytest.raises(D.BadValue, match="no Abyss Links to take back"):
        doc.skills.reset_all(0)
    with pytest.raises(D.BadValue, match="only skill left"):
        doc.skills.reset_all(2)
    done, _backup = S.save(doc)
    assert done.skills.points(0) == T.Points(6, 6)


def test_a_save_without_skills_loses_the_empty_list(make):
    """A list with nothing left in it is left out, as the game does."""
    doc = make(known={X.KICK: (1, 5)}, paid={X.KICK: (1, 0)},
               points={0: (0, 1), 1: (0, 0), 2: (1, 1)})
    # KICK lacked what it needs from the start, and that is no fault here
    doc.skills.set_level(X.AIM, 1)
    doc.skills.set_level(X.KICK, 0)
    doc.skills.drop(X.AIM)
    assert not doc.changes()            # KICK can't go without AIM
    body = F.parse(X.save_body(known={X.KICK: (1, 5)}, paid=X.PAID))
    s = T.Skills(body, X.book(), {(f"skill/{X.KICK}", T.LEVEL): 0})
    s._was.known.pop(X.SLASH, None)
    s.write(body, s._edits)
    assert body.block(T.BLOCK).values[0] is None


def test_undo(make):
    doc = make()
    body = doc._body.to_bytes()
    s = doc.skills
    s.set_level(X.STAMINA, 1)
    s.set_level(X.KICK, 0)
    doc.undo(f"skill/{X.STAMINA}|level")
    assert [c.card for c in doc.changes()] == [f"skill/{X.KICK}"]
    doc.undo(f"skill/{X.KICK}|level")
    assert written(doc) == body and s.points(0).left == 3
    # the links that came back paid for nothing, so nothing goes with them
    doc = make(points={**X.POINTS, 0: (0, 2)})
    doc.skills.set_level(X.KICK, 0)
    doc.skills.set_level(X.STAMINA, 1)
    doc.undo(f"skill/{X.KICK}|level")
    assert doc.skills.changed() == {X.STAMINA}


def test_undo_takes_only_what_it_must(make):
    doc = make()
    s = doc.skills
    s.set_level(X.AIM, 1)
    s.set_level(X.KICK, 0)
    s.set_level(X.SLASH, 1)
    s.set_level(X.STAMINA, 1)
    # KICK needs SLASH level 2 again, which the others don't touch
    doc.undo(f"skill/{X.KICK}|level")
    assert s.changed() == {X.AIM, X.STAMINA}


def test_undo_finds_the_skill_that_brought_what_is_missing(make):
    """STAMINA needs SWEEP, which isn't a skill of the tree but comes with
    KICK. Only KICK has to go with it."""
    book = X.book()
    stamina = book.knows[X.STAMINA]
    book.knows[X.STAMINA] = replace(stamina, levels=(
        replace(stamina.levels[0], needs=((X.SWEEP, 1),)),
        stamina.levels[1]))
    doc = make(known={**X.KNOWN, X.STAMINA: (1, 300)},
               paid={**X.PAID, X.STAMINA: (1, 0)},
               points={**X.POINTS, 0: (2, 5)})
    s = doc.skills
    s.book = book
    s.set_level(X.STAMINA, 0)
    s.set_level(X.KICK, 0)
    s.set_level(X.AIM, 1)
    s.set_level(X.SLASH, 3)
    doc.undo(f"skill/{X.STAMINA}|level")
    assert s.changed() == {X.AIM, X.SLASH}


def test_items_and_skills_in_one_save(make):
    doc = make()
    doc.set(S.MONEY, S.MONEY, 5)
    doc.skills.set_level(X.STAMINA, 1)
    assert len(doc.changes()) == 2
    was = doc.discard()
    assert not doc.changes()
    assert doc.skills.level(X.STAMINA) == 0
    doc.bring_back(was)
    done, _backup = S.save(doc)
    assert done.money.value == 5 and done.skills.level(X.STAMINA) == 1
    # and a change to the items alone
    done.set(S.MONEY, S.MONEY, 6)
    assert S.save(done)[0].money.value == 6


@pytest.mark.parametrize("lists", [
    {"paid": {}}, {"points": {}},
    {"points": {0: (9, 5)}},
    {"paid": {X.SLASH: (1, 0), X.KICK: (9, 0)}},
    {"paid": {X.SLASH: (1, 0), X.KICK: (1, 7)}},
    {"known": {**X.KNOWN, X.SLASH: (9, 1)}},
])
def test_a_save_that_does_not_add_up_is_only_shown(make, lists):
    doc = make(**lists)
    for know in (X.SLASH, X.KICK):
        now = doc.skills.level(know)
        if know == X.KICK and "known" in lists:
            continue                    # it is fine on its own
        assert refused(doc, know, now - 1)
    doc.set(S.MONEY, S.MONEY, 5)        # items still work
    assert S.save(doc)[0].money.value == 5


def test_the_first_skill_of_a_save_is_free_too(make):
    """Nobody has learned a skill with Abyss Links yet."""
    doc = make(known={X.STORY: (1, 50)}, paid={},
               points={0: (0, 0), 1: (0, 0), 2: (0, 0)})
    s, before = doc.skills, doc._body.to_bytes()
    assert not s.note and not doc._body.block(T.BLOCK).has(T._SPENT)
    assert s.can_learn() == {X.SLASH, X.TRADE, X.STAMINA, X.AIM, X.SHOT,
                             X.ROAR}
    s.set_level(X.STAMINA, 1)
    s.set_level(X.STAMINA, 0)               # there was none to keep
    assert not doc.changes() and written(doc) == before
    s.set_level(X.SLASH, 2)
    s.set_level(X.KICK, 1)
    s.drop(X.SLASH)                         # KICK needs it
    assert not doc.changes() and written(doc) == before
    s.set_level(X.STAMINA, 1)
    assert s.reset_all(0) == 0 and not doc.changes()
    s.set_level(X.STAMINA, 1)
    done, _backup = S.save(doc)
    got = state(done)
    assert got.paid == {X.STAMINA: (1, 0)}
    assert got.points == {0: T.Points(0, 1), 1: T.Points(1, 1),
                          2: T.Points(1, 1)}
    assert not done.skills.note and done.skills.can_learn()


def test_a_save_without_the_types_for_abyss_links(tmp_path, monkeypatch):
    """The first skill has to be learned in the game: nothing shows how the
    game would add the type."""
    monkeypatch.setattr(X, "TYPES", [
        t for t in X.TYPES if t[0] != "SkillLearnElementSaveData"])
    folder = Y.write_slot(tmp_path / "saves" / "1" / "slot0",
                          save=X.save_body(paid={}))
    doc = S.open_save(S.Slot("Slot 0", folder), X.Catalog())
    assert "learning here is free" in doc.skills.note
    assert not doc.skills.can_learn()


def test_a_save_from_before_abyss_links_were_kept(tmp_path):
    folder = Y.write_slot(tmp_path / "saves" / "1" / "slot0")
    doc = S.open_save(S.Slot("Slot 0", folder), X.Catalog())
    assert "Open the save in the current game" in doc.skills.note
    assert doc.skills.note in refused(doc, X.SLASH, 3)
    assert S.open_save(S.Slot("Slot 0", folder), None).skills is None


def test_a_save_that_came_out_wrong_is_not_kept(make, monkeypatch):
    doc = make()
    path = doc.slot.folder / S.SAVE
    before = path.read_bytes()
    doc.skills.set_level(X.SLASH, 3)
    monkeypatch.setattr(T.Skills, "came_out", lambda *_a: False)
    with pytest.raises(S.SaveProblem):
        S.save(doc)
    assert path.read_bytes() == before


def _installed(monkeypatch, tmp_path, *groups) -> list[str]:
    """A game that Steam runs in English, with these language groups. Gives
    a list of the ones that are read."""
    from types import SimpleNamespace

    from cdumm.engine import language, paloc_strings_207
    asked = []

    def load(_root, group):
        asked.append(group)
        entry = SimpleNamespace(key="7", value=f"text of {group}")
        return [SimpleNamespace(name="knowledge.paloc", numeric=True,
                                pf=SimpleNamespace(entries=[entry]))]
    monkeypatch.setattr(paloc_strings_207, "load_group", load)
    monkeypatch.setattr(language, "detect_steam_language",
                        lambda _g: "english")
    for g in groups:
        (tmp_path / g).mkdir()
        (tmp_path / g / "0.pamt").write_bytes(b"")
    return asked


@pytest.mark.parametrize("cdumm, groups, first, short", [
    ("de", ("0020", "0027"), "0027", "ger"),
    ("de", ("0020",), "0020", "eng"),       # German isn't installed
    ("uk", ("0020", "0027"), "0020", "eng")])
def test_texts_and_the_font_are_in_the_language_of_the_names(
        monkeypatch, tmp_path, cdumm, groups, first, short):
    """Item names follow CDUMM's own language, so all the rest does too."""
    from types import SimpleNamespace

    from cdumm.engine.game_pictures import game_language
    asked = _installed(monkeypatch, tmp_path, *groups)
    monkeypatch.setattr(D, "current_language", lambda: cdumm)
    cat = SimpleNamespace(game_dir=tmp_path, _roots=[tmp_path])
    assert T.game_texts(cat, "knowledge.paloc") == {
        "knowledge.paloc": {7: f"text of {first}"}}
    assert asked == [first] and game_language(cat) == short


def test_a_catalog_keeps_its_language(monkeypatch, tmp_path):
    """The names of the items are read once, so what is read later is in the
    same language, whatever was picked meanwhile."""
    from cdumm.engine.game_pictures import game_language
    asked = _installed(monkeypatch, tmp_path, "0020", "0027")
    monkeypatch.setattr(D, "current_language", lambda: "de")
    cat = Y.FakeCatalog()
    cat.game_dir, cat._roots = tmp_path, [tmp_path]
    cat.asked = tuple(D.name_groups(tmp_path))
    cat.languages = cat.asked
    assert not D.speaks_another(cat)
    monkeypatch.setattr(D, "current_language", lambda: "en")
    assert D.speaks_another(cat)
    T.game_texts(cat, "knowledge.paloc")
    assert asked == ["0027"] and game_language(cat) == "ger"


def test_texts_are_readable():
    keys = T.read_key_names(
        '<Input Name="Key_Skill_3"><KeyboardMouse Key="lshift mouseR"/>'
        '</Input>')
    names = {"Knowledge_Lunge": "Lunge", "Knowledge_Lunge:Fist": "Pounce"}
    assert T.readable("Press {Key:Key_Skill_3} to <b>go</b>.<br/>Now", keys,
                      names) == "Press Left Shift + Right Mouse Button to " \
                                "go.\nNow"
    assert T.readable("{Staticinfo:Knowledge:Knowledge_Lunge:Fist} after "
                      "{StaticInfo:Knowledge:Knowledge_Lunge}", keys, names) \
        == "Pounce after Lunge"


# ── what the game teaches without Abyss Links ──────────────────────────

#: a save that learned GLIDE and FIRE in the game, and bought GLIDE's level 2
TAUGHT = {
    "known": {**X.KNOWN, X.GLIDE: (2, 300), X.WIND: (1, 310),
              X.FIRE: (1, 400), X.FLARE: (1, 400), X.BLAZE: (1, 400)},
    "paid": {**X.PAID, X.GLIDE: (2, 0)},
    "points": {**X.POINTS, 0: (1, 5)},
    "follow": {X.GLIDE: 25, X.WIND: 20, X.FIRE: 25, X.FLARE: 20,
               X.BLAZE: 20}}


@pytest.fixture
def wide(tmp_path, monkeypatch):
    """Opens a made-up save with the game's own skills in the tree, before
    or after the step that waits for GRASP is done."""
    monkeypatch.setattr(X, "TYPES", [
        *X.TYPES, ("FactionSaveData", [
            ("_factionNodeElementSaveDataList", X.OBJ, 6, 0)]),
        ("FactionNodeElementSaveData", [
            ("_ownerFactionKey", "FactionNodeKey", 0, 4),
            ("_researchDataKey", "ResearchKey", 0, 4),
            ("_researchProgress", "uint32", 0, 4),
            ("_isResearchAlreadyStop", "bool", 0, 1)]),
        ("QuestSaveData", [("_missionStateList", X.OBJ, 6, 0)]),
        ("MissionStateData", [("_key", "MissionKey", 0, 4),
                              ("_state", "MissionStateType", 2, 1)])])

    def go(step: int = 5, study: dict | None = None, **lists) -> S.OpenSave:
        places = ("FactionSaveData", {"_factionNodeElementSaveDataList": [
            ("FactionNodeElementSaveData", x) for x in (
                {"_ownerFactionKey": 70, "_researchProgress": 10},
                {"_ownerFactionKey": X.PLACE, "_researchProgress": 800,
                 **(study or {})})]})
        quests = ("QuestSaveData", {"_missionStateList": [
            ("MissionStateData", {"_key": X.STEP, "_state": step})]})
        body = Y.body([
            ("EquipmentSaveData", {}),
            ("InventorySaveData", {
                "_platformUniqueId": 1, "_inventorylist": [
                    ("InventoryElementSaveData", {
                        "_inventoryKey": 2, "_itemList": Y.bag_items()})]}),
            quests, places, X.knowledge(**lists)], X.TYPES)
        folder = Y.write_slot(tmp_path / "saves" / "1" / "slot0", save=body)
        return S.open_save(S.Slot("Slot 0", folder), X.Catalog(True))
    return go


def test_a_skill_the_game_gives(wide):
    doc = wide()
    s, before = doc.skills, doc._body.to_bytes()
    s.set_level(X.GLIDE, 1)
    s.set_level(X.GRASP, 1)
    assert [c.text for c in doc.changes()] == [
        "Kliff, Glide: level 0 \u2192 1, free", "Kliff, Grasp: learned, free"]
    assert s.points(0) == T.Points(3, 5)        # no Abyss Links anywhere
    s.set_level(X.GLIDE, 3)
    assert doc.changes()[0].text == (
        "Kliff, Glide: level 0 \u2192 3, free; Damiane and Oongka get 5 "
        "Abyss Links each, Ordeal comes with it")
    done, _backup = S.save(doc)
    got = state(done)
    assert got.follow == {X.GLIDE: 25, X.WIND: 20, X.ORDEAL: 25, X.GRASP: 15}
    assert {k: got.known[k] for k in got.follow} == {
        X.GLIDE: (3, 201), X.WIND: (1, 201), X.ORDEAL: (1, 201),
        X.GRASP: (1, 201)}
    # only the levels that have a price are counted, as in the game
    assert got.paid == {**X.PAID, X.GLIDE: (5, 0)}
    s = done.skills
    assert not s._shut and s.was_taught(X.GRASP) and not s.lock(X.GLIDE)
    # "Reset" gives back Abyss Links, not what the save was taught
    assert s.reset_all(0) == 1
    assert s.level(X.GLIDE) == s.level(X.GRASP) == 1
    s.set_level(X.GRASP, 0)
    assert [c.text for c in done.changes()][-1] == (
        "Kliff, Grasp: not learned any more. The game may not teach it again")
    s.set_level(X.GLIDE, 0)
    assert S.save(done)[0]._body.block(T.BLOCK).list(T._FOLLOW)[0].int(
        "_knowledgeKey") == X.ORDEAL
    for c in reversed(doc.changes()):
        doc.undo(c.id)
    assert written(doc) == before


def test_skills_that_come_with_knowledge(wide):
    doc = wide()
    s, before = doc.skills, doc._body.to_bytes()
    s.set_level(X.BLAZE, 1)
    assert s.level(X.FLARE) == s.level(X.FIRE) == 1
    assert s.changed() == {X.FLARE, X.BLAZE} and s.changed(2) == {X.BLAZE}
    assert s.learned_with(X.FLARE) == [X.BLAZE]
    [line] = doc.changes()
    assert line.text == "Fire: learned with Kliff's Flare and Damiane's " \
                        "Blaze, free"
    assert s.skill_of(line.card) == X.FLARE
    done, _backup = S.save(doc)
    assert state(done).follow == {X.FIRE: 25, X.FLARE: 20, X.BLAZE: 20}
    s.set_level(X.FLARE, 0)             # the other one's node does as well
    assert not doc.changes() and written(doc) == before
    done.skills.set_level(X.FLARE, 0)
    assert "nor Kliff's Flare and Damiane's Blaze" in done.changes()[0].text
    again = state(S.save(done)[0])
    assert not again.follow and X.FIRE not in again.known


def test_what_was_learned_in_the_game_is_written_the_same_way(wide):
    """Taken back, saved and learned again, it is the save it was, but for
    the times."""
    doc = wide(**TAUGHT)
    was = state(doc)
    for k in (X.GLIDE, X.FLARE):
        doc.skills.set_level(k, 0)
    doc, _backup = S.save(doc)
    assert not state(doc).follow and state(doc).paid == X.PAID
    assert not {X.WIND, X.FIRE, X.BLAZE} & state(doc).known.keys()
    doc.skills.set_level(X.GLIDE, 2)
    doc.skills.set_level(X.BLAZE, 1)
    got = state(S.save(doc)[0])
    assert got.follow == was.follow and got.paid == was.paid
    assert {k: v[0] for k, v in got.known.items()} \
        == {k: v[0] for k, v in was.known.items()}


def test_what_came_with_two_things_stays(wide):
    book = X.wide_book()
    glide = book.knows[X.GLIDE]
    book.knows[X.GLIDE] = replace(glide, levels=(
        *glide.levels[:1], replace(glide.levels[1], links=(X.FLARE,)),
        glide.levels[2]))
    doc = wide(**TAUGHT)
    doc.skills.book = book
    doc.skills.set_level(X.GLIDE, 1)
    assert doc.skills.level(X.FLARE) == 1       # FIRE teaches it as well


def test_a_skill_the_story_waits_for(wide):
    doc = wide(step=2)
    assert "waits until you learn it" in refused(doc, X.GRASP, 1)
    left = doc.skills.max_all(0).left
    assert ("story", X.GRASP) in [(x.kind, x.know) for x in left]
    assert doc.skills.level(X.GRASP) == 0
    # nor is it taken back then
    doc = wide(step=2, known={**X.KNOWN, X.GRASP: (1, 60)},
               follow={X.GRASP: 15})
    assert "waits until you learn it" in refused(doc, X.GRASP, 0)


def places(doc: S.OpenSave) -> list[dict]:
    return [{f.name: x.int(f.name) for f in x.type.fields
             if x.raw(f.name) is not None} for x in doc._body.block(
                 "FactionSaveData").list("_factionNodeElementSaveDataList")]


def test_a_level_that_waits_for_research(wide):
    """It brings the result, as the game keeps it, and nothing else."""
    doc = wide()
    s, before, were = doc.skills, doc._body.to_bytes(), places(doc)
    s.set_level(X.HARDY, 1)
    assert not s.research_for(X.HARDY, 1)
    assert s.research_for(X.HARDY, 2) == [X.RESEARCH]
    assert s.waiting_levels([X.RESEARCH]) == [("Hardy", 2)]
    assert not s.waiting_levels([X.RESEARCH], 2)
    assert not s.why_not(X.HARDY, 2) and not s.goes_on([X.RESEARCH])
    s.set_level(X.HARDY, 2)
    assert not s.research_for(X.HARDY, 3)       # it is there now
    s.set_level(X.HARDY, 3)
    assert doc.changes()[0].text.endswith(
        ", the research it needs is finished")
    done, _backup = S.save(doc)
    got = state(done)
    assert got.known[X.RESEARCH] == (1, 201)
    assert got.follow == {X.RESEARCH: 25} and places(done) == were
    # it stays known when the level is taken back later
    done.skills.set_level(X.HARDY, 0)
    assert X.RESEARCH in state(S.save(done)[0]).known
    # but goes with it before the save is written
    s.set_level(X.HARDY, 1)
    assert not s._plan().known.keys() & {X.RESEARCH}
    doc.undo(doc.changes()[0].id)
    assert written(doc) == before
    # somebody who has the result already is told nothing
    doc = wide(known={**X.KNOWN, X.RESEARCH: (1, 60)})
    assert not doc.skills.research_for(X.HARDY, 3)
    doc.skills.set_level(X.HARDY, 3)
    assert "research" not in doc.changes()[0].text


@pytest.mark.parametrize("study, over", [
    ({"_researchDataKey": X.STUDY, "_researchProgress": 600,
      "_isResearchAlreadyStop": 1}, True),
    ({"_researchDataKey": X.STUDY, "_researchProgress": 90}, True),
    ({"_researchDataKey": 556, "_researchProgress": 90}, False)])
def test_a_place_that_does_the_research_now_is_done_with_it(
        wide, study, over):
    doc = wide(study=study)
    s, were, before = doc.skills, places(doc), doc._body.to_bytes()
    assert s.goes_on([X.RESEARCH]) == ["Research"] * over
    s.set_level(X.STAMINA, 1)                   # that has nothing to do with it
    assert places(S.save(doc)[0]) == were
    doc = wide(study=study)
    doc.skills.max_all(0)
    done, _backup = S.save(doc)
    # as the game leaves it when the result is collected
    assert places(done) == [were[0], {"_ownerFactionKey": X.PLACE}
                            if over else were[1]]
    doc.undo(doc.changes()[0].id)
    assert written(doc) == before


def test_max_all_with_and_without_research(wide):
    s = wide().skills
    assert s.research_for_max(0) == s.research_for_max() == [X.RESEARCH]
    assert not s.research_for_max(2)
    got = s.max_all(0, research=False)
    assert s.level(X.HARDY) == 1 and not got.research
    assert "Hardy. Its last levels wait for research, which you left out." \
        in got.text
    assert not s.why_not_max(0)                 # so it can still be had
    got = s.max_all(0)
    assert s.level(X.HARDY) == 3 and got.research == 1
    assert "1 result of research came with it." in got.text
    assert not s.research_for_max() and s.why_not_max(0)


def test_a_skill_a_character_starts_with_and_can_buy(wide):
    """The first level was never paid for, as in a save from the game."""
    doc = wide()
    assert doc.skills.level(X.FEINT) == 1
    doc.skills.set_level(X.FEINT, 2)
    done, _backup = S.save(doc)
    assert state(done).paid[X.FEINT] == (2, 0)
    assert "starts with this skill" in refused(done, X.FEINT, 0)
    done.skills.set_level(X.FEINT, 1)
    assert X.FEINT not in state(S.save(done)[0]).known


def test_a_save_that_does_not_say_how_a_skill_came(wide, monkeypatch):
    doc = wide()
    monkeypatch.setattr(X, "TYPES", [
        (n, f[:1]) if n == "FollowLearnElementSaveData" else (n, f)
        for n, f in X.TYPES])
    doc = wide()
    s = doc.skills
    assert "Learn one in the game" in refused(doc, X.GLIDE, 1)
    assert "Learn one in the game" in refused(doc, X.FLARE, 1)
    got = s.max_all(0)                          # the rest still goes
    assert got.raised and s.level(X.STAMINA) == 2 and not s.level(X.GLIDE)
    S.save(doc)


def test_max_all_of_one_character(wide):
    doc = wide()
    s, before = doc.skills, doc._body.to_bytes()
    s.set_level(X.SLASH, 1 + 2)
    s.set_level(X.STAMINA, 1)
    kept = dict(doc._edits)
    got = s.max_all(0)
    assert {(x.name, x.kind) for x in got.left} == {
        ("Extra", "dlc")}
    # Throw, Trade, Stamina, Flare, Glide, Grasp, Hardy, Feint
    assert got.raised == 8
    assert got.text == (
        "8 skills raised as far as they go, for free. 1 result of research "
        "came with them. Damiane learns 1 skill "
        "too: the game teaches those to more than one character at once. "
        "Left out: Extra. CDUMM "
        "can't change the skills of Charting the Unknown yet.")
    assert s.level(X.GLIDE) == 3 and s.level(X.AIM) == 0
    assert s.level(X.BLAZE) == 1                # FIRE teaches both
    lines = doc.changes()
    assert [c.card for c in lines] == [f"skill/{X.SLASH}", "skill/max/0"]
    assert lines[1].text == (
        "Kliff, max all: 8 skills raised, free; Damiane learns 1 skill too; "
        "1 result of research; "
        "Damiane gets 17 Abyss Links and Oongka gets 17 Abyss Links")
    assert s.skill_of(lines[1].card) in s.changed()
    # again there is nothing to do, and one step undoes it exactly
    assert s.max_all(0).raised == 0 and len(doc.changes()) == 2
    written(doc)
    doc.undo(lines[1].id)
    assert doc._edits == kept and s.level(X.STAMINA) == 1
    for c in doc.changes():
        doc.undo(c.id)
    assert written(doc) == before


def test_who_else_learns_with_max_all(wide):
    s = wide().skills
    assert s.also_learn(0) == ["Damiane"] and s.also_learn(2) == ["Kliff"]
    assert not s.also_learn(1)
    assert "Kliff learns 1 skill too" in s.max_all(2).text
    assert not s.also_learn(0)
    got = s.max_all(0)                          # FIRE is there already
    assert got.raised and " too" not in got.text
    # everyone's are all counted
    doc = wide()
    assert not doc.skills.max_all().more
    assert " too" not in doc.changes()[0].text


def test_a_skill_that_needs_something_worn(wide, monkeypatch):
    book, items = X.wide_book, {99999}
    monkeypatch.setattr(X, "wide_book", lambda: T.SkillBook(
        book().trees, book().knows, {X.GRASP: X.STEP}, book().research,
        {X.ORDEAL}, dict.fromkeys((X.GLIDE, X.GRASP), ("a pack", items))))
    said = ("Kliff needs a pack on to use Glide and Grasp. A quest in the "
            "game leads to one.")
    s = wide().skills
    assert not s.lacks([X.SLASH, X.KICK])
    assert "to use Grasp. " in s.lacks([X.GRASP])
    assert said in s.max_all(0).text
    assert not s.max_all(0).more                # nothing new was learned
    items.add(Y.RING)                           # that is in the bag
    s = wide().skills
    assert not s.lacks([X.GLIDE]) and "pack" not in s.max_all(0).text


def test_whose_items_count():
    """The bag, what is worn and the gear of the others, but not a shop."""
    item = ("ItemSaveData", {"_itemKey": 5})
    types = [*Y.TYPES,
             ("MercenaryClanSaveData", [("_list", Y.OBJ, 6, 0)]),
             ("AnyShopSaveData", [("_list", Y.OBJ, 6, 0)])]
    for name, got in (("MercenaryClanSaveData", {5}),
                      ("AnyShopSaveData", set())):
        body = F.parse(Y.body([(name, {"_list": [item]})], types))
        assert T._things(body, {5, 6}) == got
    assert T._things(F.parse(Y.save_body()), {Y.RING, Y.SWORD, 5}) \
        >= {Y.RING, Y.SWORD}


def test_max_all_of_everyone(wide):
    doc = wide()
    s = doc.skills
    s.max_all()
    assert [c.card for c in doc.changes()] == ["skill/max/all"]
    assert doc.changes()[0].text.startswith("Everyone, max all: ")
    assert all(s.level(k) == len(s.book.knows[k].levels) for k in s.book.nodes
               if k != X.EXTRA)
    # one of them changed after it is a line of its own
    s.set_level(X.THROW, 0)
    s.set_level(X.GLIDE, 2)
    assert [c.card for c in doc.changes()] == [
        "skill/max/all", f"skill/{X.GLIDE}"]
    done, _backup = S.save(doc)
    got = state(done)
    assert not done.changes() and not done.skills._shut
    assert got.known[X.RESEARCH][0] == 1
    assert {p.total - p.left for p in got.points.values()} == {
        sum(n for n, o in got.paid.values() if o == who) for who in (0, 1, 2)}
    doc.undo("skill/max/all|level")
    assert [c.card for c in doc.changes()] == [f"skill/{X.GLIDE}"]


def test_max_all_after_something_was_taken_back(wide):
    doc = wide()
    s = doc.skills
    s.set_level(X.KICK, 0)
    s.max_all(0)
    assert s.level(X.KICK) == 1
    assert [c.card for c in doc.changes()] == ["skill/max/0"]
    doc.undo("skill/max/0|level")
    assert s.level(X.KICK) == 0 and len(doc.changes()) == 1


def test_reset_after_max_all(wide):
    doc = wide()
    s = doc.skills
    s.set_level(X.AIM, 1)                       # so that KICK can go too
    s.max_all(0)
    assert s.reset_all(0) == 0
    assert not {k for k in s.changed(0) if s.level(k) > s.was_level(k)}
    assert not state(S.save(doc)[0]).follow


def test_max_all_where_nothing_can_be_changed(wide):
    doc = wide(points={0: (9, 5), 1: (0, 0), 2: (1, 1)})
    with pytest.raises(D.BadValue, match="don't add up"):
        doc.skills.max_all(0)
    got = doc.skills.max_all()                  # the others still go
    assert got.raised and {x.kind for x in got.left} == {"other"} | {"dlc"}
    most = T.MOST_LINKS
    doc = wide(points={0: (most - 4, most - 2), 1: (0, 0), 2: (1, 1)})
    with pytest.raises(D.BadValue, match="65,535"):
        doc.skills.max_all()
    assert not doc._edits


def test_whether_there_is_something_to_max(wide):
    s = wide(points={0: (9, 5), 1: (0, 0), 2: (1, 1)}).skills
    assert "don't add up" in s.why_not_max(0)
    for owner in (1, 2):
        assert not s.why_not_max() and not s.why_not_max(owner)
        s.max_all(owner)
        assert "nothing more to raise" in s.why_not_max(owner)
        assert not s.max_all(owner).raised
    assert "nothing more to raise" in s.why_not_max()   # nor for the first


# ── any changes, in any order ──────────────────────────────────────────


def holds_together(doc: S.OpenSave) -> None:
    """What is always true of the skills."""
    s = doc.skills
    plan, was = s._plan(), s._was
    # what the levels moved up and down cost, whose they are
    up, down = dict.fromkeys(plan.points, 0), dict.fromkeys(plan.points, 0)
    for know in s.changed():
        a, b = s.was_level(know), s.level(know)
        (up if b > a else down)[s.book.nodes[know][1].owner] += sum(
            lv.cost or 0
            for lv in s.book.knows[know].levels[min(a, b):max(a, b)])
    for owner, p in plan.points.items():
        old = was.points[owner]
        assert 0 <= p.left <= p.total == old.total + sum(up.values())
        assert p.left == old.left + down[owner] + sum(up.values()) - up[owner]
        paid = [n for n, o in plan.paid.values() if o == owner]
        assert sum(paid) == p.spent and all(n > 0 for n in paid)
    assert (plan.paid or not was.paid) and not s._new_unmet(plan)
    for know in s.changed():
        node, tree = s.book.nodes[know]
        assert not node.dlc and not s.lock(know)
        assert plan.paid.get(know, (0, tree.owner))[1] == tree.owner
        k = s.book.knows[know]
        level = s.level(know)
        assert 0 <= level <= len(k.levels)
        assert plan.paid.get(know, (0, 0))[0] == sum(
            lv.cost or 0 for lv in k.levels[s._floor[know]:level])
        for lv in k.levels[:level]:
            assert all(s.level(x) for x in lv.links)
    # knowledge that has nothing to do with the changed skills is untouched
    may = s.changed() | {x for k in s.changed()
                         for lv in s.book.knows[k].levels for x in lv.links} \
        | set(s.book.teachers.values()) | s.book.handed
    assert {k: v for k, v in plan.known.items() if k not in may} \
        == {k: v for k, v in was.known.items() if k not in may}
    # what the game teaches says how it came, and what is gone doesn't
    assert plan.follow.keys() - was.follow.keys() <= plan.known.keys()
    for know in s.changed():
        if s._is_free(s.book.knows[know]) or know in s.book.teachers:
            assert (know in plan.follow) == (s.level(know) > 0)
    # a result of research is there only for a level that needs it
    for x in (s.book.research.keys() & plan.known.keys()) - was.known.keys():
        assert any(x == y for k in s.changed() for lv in s.book.knows[
            k].levels[:s.level(k)] for y, _at in lv.needs)


def walk(doc: S.OpenSave, steps: int, seed: int) -> None:
    rnd, s, body = random.Random(seed), doc.skills, doc._body.to_bytes()
    nodes = sorted(k for k, (n, _t) in s.book.nodes.items()
                   if n.kind != T.UNSEEN)
    for step in range(steps):
        what = rnd.random()
        try:
            if what < .75:
                k = rnd.choice(nodes)
                s.set_level(k, s.level(k) + rnd.choice((-1, 1, 1, 2)))
            elif what < .82:
                s.reset(rnd.choice(nodes))
            elif what < .84:
                s.reset_all(rnd.choice(list(T.CHARACTERS)))
            elif what < .85:
                s.max_all(rnd.choice([None, *T.CHARACTERS]))
            elif doc.changes():
                doc.undo(rnd.choice(doc.changes()).id)
        except D.BadValue as e:
            assert str(e).endswith(".")
        holds_together(doc)
        if step % 25 == 0:
            new = F.parse(written(doc))
            assert s.came_out(new, doc._edits)
            # as when it is all wished for the other way round
            other = F.parse(F.decode(doc._raw))
            s.write(other, dict(reversed(doc._edits.items())))
            assert other.to_bytes() == new.to_bytes()
    while doc.changes():
        doc.undo(rnd.choice(doc.changes()).id)
        holds_together(doc)
    assert written(doc) == body


@pytest.mark.parametrize("seed", range(5))
def test_a_random_walk(make, seed):
    walk(make(), 300, seed)


def test_a_random_walk_where_nothing_was_learned_yet(make):
    walk(make(known={X.STORY: (1, 50)}, paid={},
              points={0: (0, 0), 1: (4, 4), 2: (0, 0)}), 300, 9)


@pytest.mark.parametrize("seed", range(4))
def test_a_random_walk_with_what_the_game_teaches(wide, seed):
    walk(wide(**[{}, TAUGHT][seed % 2]), 300, seed)


# ── the real thing ─────────────────────────────────────────────────────


def _game_root() -> Path | None:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    paver = Path(raw) / "meta" / "0.paver"
    return Path(raw) if raw and paver.is_file() \
        and paver.read_bytes()[:4] == b"\x02\0\x07\0" else None


@pytest.fixture(scope="module")
def cat(tmp_path_factory) -> D.Catalog:
    root = _game_root()
    if root is None:
        pytest.skip("set CDUMM_GAME_DIR to a game 2.07.0x install")
    return D.load_catalog(root, cdmods=tmp_path_factory.mktemp("cdmods"),
                          language="0020")


def test_the_game_s_trees(cat):
    book = T.load_book(cat)
    dlc = T._Rows(cat, "knowledgeinfo").dlc is not None
    assert [len(t.nodes) for t in book.trees] == (
        [51, 45, 49] if dlc else [50, 44, 48])
    assert sum(n.dlc for t in book.trees for n in t.nodes) == (
        3 if dlc else 0)
    # the levels come from the knowledge, not from the tree
    assert {k: len(book.knows[k].levels)
            for k in (40013, 1000100, 40086, 40003)} \
        == {40013: 3, 1000100: 4, 40086: 5, 40003: 6}
    assert [w.name for w in book.tree(1).weapons][-1] == "Fist"
    for t in book.trees:
        assert all(w.icon for w in t.weapons)
        for n in t.nodes:
            k = book.knows[n.know]
            assert k.name and k.levels
            for lv in k.levels:
                assert not set("{}<>") & set(lv.name + lv.text)


def test_what_else_the_game_looks_at_a_skill_for(cat):
    """WAITED, RESEARCH and HANDED are all there is: no other quest waits
    for a skill that is free here, or for what comes with one, and no
    research stops for it."""
    from cdumm.engine import journal_tables as J
    book = T.load_book(cat)
    free = {k for k, (n, _t) in book.nodes.items()
            if n.kind != T.UNSEEN and (k in book.teachers
                                       or T.Skills._is_free(book.knows[k]))}
    free |= set(book.teachers.values()) | T.HANDED
    free |= {x for k in free for lv in book.knows[k].levels for x in lv.links}
    assert len(free) > 40
    journal = J.load_journal(cat)
    assert {k: tuple(v) for k, v in journal.wanted.items() if k in free} \
        == {k: (step,) for k, step in T.WAITED.items()}
    assert not free & {k for k, v in journal.counts.items() if v}
    not_known = set()
    for stem, name in (("factionnode", "_researchDataList"),
                       ("questinfo", "_factionStateData")):
        rows = T._Rows(cat, stem)
        for rec in rows.base.records:
            not_known |= {k for k, no in J._asks(
                rows.get(rec.key, (name,))[name]) if no}
    assert not free & not_known
    needs = {x for k in book.nodes for lv in book.knows[k].levels
             for x, _n in lv.needs}
    assert needs & not_known == T.RESEARCH.keys()
    assert T.HANDED <= needs
    # the conditions that such a skill is NOT known are for what people
    # passing by say, and nothing in a quest's steps uses them
    rows = T._Rows(cat, "conditioninfo")
    unknown = {rec.key for rec in rows.base.records
               if any(no and k in free for k, no in J._asks(
                   rows.get(rec.key, ("_gameCondition",))))}
    assert len(unknown) > 5

    def uses(stem: str) -> set[str]:
        def walk(o) -> bool:
            if isinstance(o, dict):
                o = o.values()
            elif not isinstance(o, (list, tuple)):
                return isinstance(o, int) and o in unknown
            return any(map(walk, o))
        rows = T._Rows(cat, stem)
        fields = [n for n, _d in rows.base.fields]
        return {n for rec in rows.base.records
                for n, v in rows.get(rec.key, fields).items() if walk(v)}
    assert not uses("missioninfo")
    # the numbers of stages happen to be the same as some of them
    assert uses("questinfo") == {"_questDialogFilterDataList", "_stageList"}


def test_the_research_some_levels_wait_for(cat):
    """RESEARCH is right: that place does that research, it finds out
    nothing but this, and only one level of each character's Health, Stamina
    and Spirit waits for it."""
    book = T.load_book(cat)
    waits: dict[int, set] = {}
    for k, (_n, tree) in book.nodes.items():
        for n, lv in enumerate(book.knows[k].levels, 1):
            for x, _at in lv.needs:
                if x in T.RESEARCH:
                    waits.setdefault(x, set()).add((tree.owner, n))
    assert waits == {1002899: {(o, 12) for o in T.CHARACTERS},
                     1002915: {(o, 9) for o in T.CHARACTERS},
                     1002925: {(o, 11) for o in T.CHARACTERS}}
    nodes, drops = T._Rows(cat, "factionnode"), T._Rows(cat, "dropsetinfo")
    for know, (place, number) in T.RESEARCH.items():
        [r] = [r for r in nodes.get(place, ("_researchDataList",))[
            "_researchDataList"] if r["m0"] == number]
        assert r["m1"]["m5"] == place
        said = drops.get(r["m1"]["m4"], ("_originalString",))
        assert said["_originalString"].decode() == \
            f"Knowledge({T._Rows(cat, 'knowledgeinfo').get(know, ())['']})"


def test_what_has_to_be_worn_for_a_skill(cat):
    """WORN is all there is: no other condition asks for a skill and for
    something worn with it."""
    book = T.load_book(cat)
    knows, items = T._Rows(cat, "knowledgeinfo"), T._Rows(cat, "iteminfo")
    skills = {knows.get(k, ())[""].lower(): k for k in book.nodes}
    got = {}
    for table in ("base", "dlc"):
        rows = T._Rows(cat, "conditioninfo")
        for rec in (getattr(rows, table) or rows.base).records:
            row = rows._of(getattr(rows, table), rec.key,
                           ("_originalString",)) or {}
            text = row.get("_originalString") or b""
            text = text.decode() if isinstance(text, bytes) else text
            worn = re.findall(r"CheckEquipItem\((\w+)", text, re.IGNORECASE)
            for name in re.findall(r"CheckKnowledge\((\w+)", text, re.IGNORECASE):
                if worn and name.lower() in skills:
                    got.setdefault(skills[name.lower()], set()).update(worn)
    [(_what, keys)] = set(T.WORN.values())
    names = {items.get(k, ())[""] for k in keys if items.get(k, ())}
    assert got == {1001015: names}
    # the other one is flying higher with it
    assert set(T.WORN) == {1001015, 1001524}
    assert {book.nodes[k][1].name for k in T.WORN} == {"Oongka"}
    assert knows.get(1001524, ())[""].startswith(
        knows.get(1001015, ())[""] + "_")


@pytest.mark.parametrize("tables", [
    ["know_rows"], ["trees", "skills", "know_rows", "groups"]])
def test_the_trees_without_what_only_the_dlc_has(cat, tables):
    """No DLC, or one whose knowledge can't be read."""
    loader = T._Loader(cat)
    for name in tables:
        getattr(loader, name).dlc = None
    book = loader.run()
    assert [len(t.nodes) for t in book.trees] == [50, 44, 48]
    assert not any(n.dlc for t in book.trees for n in t.nodes)


@pytest.fixture(params=REAL or [pytest.param(None, marks=pytest.mark.skip(
    reason="set CDUMM_TEST_SAVES to a folder of save slots"))],
    ids=lambda s: s.folder.name if s else "none")
def real(request, tmp_path, cat) -> S.OpenSave:
    folder = tmp_path / "saves" / "1" / request.param.folder.name
    shutil.copytree(request.param.folder, folder,
                    copy_function=shutil.copyfile)
    return S.open_save(S.Slot(request.param.label, folder), cat)


def test_a_random_walk_on_a_real_save(real):
    if real.skills.note:
        pytest.skip("an old save")
    walk(real, 400, 1)


def test_real_saves(real):
    s = real.skills
    if s.note:
        assert "current game" in s.note
        return
    body = real._body.to_bytes()
    assert not s._shut and not s._unmet(s._was.known)
    before = {o: s.points(o) for o in T.CHARACTERS}
    # a full reset of who spent something, but for the last skill
    for owner, p in before.items():
        if p.spent:
            try:
                left = s.reset_all(owner)
            except D.BadValue as e:
                assert "only skill left" in str(e)
                left = p.spent
            assert s.points(owner).left == p.total - left
    learned, left = 0, s.points(2).left
    for know in sorted(s.can_learn()):
        # one taken back above only takes its own links again
        if s.book.nodes[know][1].owner == 2 \
                and s.level(know) >= s.was_level(know):
            s.set_level(know, s.level(know) + 1)
            learned += 1
        if learned == 5:
            break
    if not learned:                     # Damiane knows it all already
        assert all(s.why_not(k, s.was_level(k) + 1) for k in s.changed(2))
    done, _backup = S.save(real)
    assert done._body.to_bytes() != body
    assert {o: done.skills.points(o) for o in before} \
        == {o: s.points(o) for o in before}
    # it was free for Damiane, and Kliff and Oongka got links for it
    assert done.skills.points(2).left == left
    totals = {done.skills.points(o).total for o in before}
    assert len(totals) == 1 and (totals.pop() > before[2].total) \
        == (learned > 0)


def test_max_all_on_a_real_save(real):
    s = real.skills
    if s.note:
        pytest.skip("an old save")
    body = real._body.to_bytes()
    got = s.max_all()
    assert len(real.changes()) == 1 or not got.raised
    assert {x.kind for x in got.left} <= {"dlc", "story", "needs"}
    if s._waiting:
        assert {x.know for x in got.left if x.kind == "story"} \
            <= s._waiting
    else:
        assert "needs" not in {x.kind for x in got.left}
    for k, (n, _t) in s.book.nodes.items():
        if n.kind != T.UNSEEN and not n.dlc \
                and k not in {x.know for x in got.left}:
            assert s.level(k) == len(s.book.knows[k].levels)
    for name in ("Health", "Stamina", "Spirit"):
        assert not [x for x in got.left if x.name == name]
    if got.raised:
        done, _backup = S.save(real)
        assert not done.skills._shut and not done.skills._unmet(
            done.skills._was.known)
        assert done.skills.max_all().raised == 0
        real.undo(real.changes()[0].id)
    assert written(real) == body


def test_what_the_game_taught_comes_back_the_same(real):
    """Every skill the save was taught, taken back, saved, and learned
    again: the same knowledge, and the same words for how it came."""
    s, book = real.skills, real.skills.book
    if s.note:
        pytest.skip("an old save")
    tried = 0
    for know in sorted(book.nodes):
        if s.lock(know) or not s.was_taught(know) or know in s._waiting:
            continue
        for k in list(s.changed()):
            s.drop(k)

        def lower(key, to):
            for _i in range(300):               # what needs it goes first
                if not s.why_not(key, to):
                    break
                miss = s._new_unmet(s._plan({**s._wanted(),
                                             **s._asks(key, to)}))
                assert miss, s.why_not(key, to)
                k, n = max(miss, key=lambda at: at[1])
                lower(k, n - 1)
            s.set_level(key, to)
        lower(know, 0)
        levels = {k: s.was_level(k) for k in s.changed()}
        body = F.parse(F.decode(real._raw))
        s.write(body, real._edits)
        again = T.Skills(body, book, {})
        assert not again.note and again.level(know) == 0
        while todo := [k for k, n in levels.items() if again.level(k) < n]:
            before = len(todo)
            for k in todo:
                if not again.why_not(k, levels[k]):
                    again.set_level(k, levels[k])
            assert before > sum(again.level(k) < n
                                for k, n in levels.items())
        old, new = s._was, again._plan()
        # 22 is for what a save from an older game had already. A save can
        # also say "given" for a skill that is otherwise found, and once that
        # is taken back and saved, nothing says it was: it comes back as
        # found. Whether the game minds has not been tried.
        def back(k, how):
            ways = book.knows[k].at(1).ways if k in book.knows else ()
            found = how == T._HOW[T.GIVEN] and ways[:1] == (T.FOUND,)
            return {how, T._HOW[T.FOUND]} if found else {how}
        assert new.paid == old.paid and new.follow.keys() == old.follow.keys()
        assert all(how == 22 or new.follow[k] in back(k, how)
                   for k, how in old.follow.items())
        assert {k: v[0] for k, v in new.known.items()} \
            == {k: v[0] for k, v in old.known.items()}
        tried += 1
    assert tried


def test_mixed_levels_on_a_real_save(real):
    """Health 12, Stamina 11 and Spirit 9 cost other items as well, and need
    what a faction finds out, which comes along."""
    if real.skills.note:
        pytest.skip("an old save")
    s, book = real.skills, real.skills.book
    mixed = {k: i for k in book.nodes for i, lv
             in enumerate(book.knows[k].levels, 1) if lv.also}
    assert sorted(mixed.values()) == [9] * 3 + [11] * 3 + [12] * 3
    if all(s.level(k) >= i for k, i in mixed.items()):
        pytest.skip("they are learned already")
    needs = {x for k, i in mixed.items() for x, _n in book.knows[k].at(i).needs}
    for k, i in mixed.items():
        if s.level(k) == i - 1:
            assert s.research_for(k, i) == [
                x for x, _at in book.knows[k].at(i).needs
                if x in T.RESEARCH and x not in s._was.known]
    assert needs >= T.RESEARCH.keys()
    old = {o: s.points(o) for o in T.CHARACTERS}
    for k in mixed:
        s.set_level(k, len(book.knows[k].levels))
    body = F.parse(F.decode(real._raw))
    s.write(body, real._edits)
    again = T.Skills(F.parse(body.to_bytes()), book, {})
    assert not again.note and not again._shut
    assert needs <= again._was.known.keys()
    assert {o: again.points(o).left > old[o].left for o in old} \
        == dict.fromkeys(old, True)
    for k, i in mixed.items():
        assert not again.lock(k)
        assert again.level(k) == len(book.knows[k].levels)
        assert again._was.paid[k][0] == sum(
            lv.cost for lv in book.knows[k].levels)
        again.set_level(k, i - 1)
        assert again.used_up(k, i - 1)


def test_undo_on_a_real_save_leaves_other_characters_alone(real):
    """Imbue Element level 4 needs what Unarmed Combat level 5 brings."""
    if real.skills.note:
        pytest.skip("an old save")
    s, book = real.skills, real.skills.book
    can, found = sorted(s.can_learn()), 0
    for tree in book.trees:
        brings = {x: (n.know, i) for n in tree.nodes
                  for i, lv in enumerate(book.knows[n.know].levels, 1)
                  for x in lv.links}
        for n in tree.nodes:
            for i, lv in enumerate(book.knows[n.know].levels, 1):
                for x, _at in lv.needs:
                    if x not in brings or x in book.nodes or n.dlc:
                        continue
                    giver, at = brings[x]
                    if s.level(giver) >= at:
                        pytest.skip("the game itself taught these")
                    other = next(k for k in can
                                 if book.nodes[k][1] is not tree)
                    # as if both had been learned
                    was = dict(s._was.known)
                    s._was.known |= {n.know: (i, 1), giver: (at, 1),
                                     x: (1, 1)}
                    s._lacked = s._planned = None
                    wanted = {n.know: i - 1, other: s.level(other) + 1,
                              giver: at - 1}
                    del wanted[n.know]              # that one is undone
                    lacked = s._new_unmet(s._plan(wanted))
                    if any(x == miss for got in lacked.values()
                           for miss, _l in got):
                        assert s._broken(wanted) == giver
                        found += 1
                    s._was.known.clear()
                    s._was.known.update(was)
                    s._lacked = s._planned = None
    assert found >= 3


def test_learning_with_no_links_on_a_real_save(real):
    if real.skills.note:
        pytest.skip("an old save")
    s = real.skills
    if s.points(0).left:
        pytest.skip("Kliff has Abyss Links left")
    know = min(k for k in s.can_learn() if s.book.nodes[k][1].owner == 0
               and s.book.knows[k].at(s.level(k) + 1).cost)
    cost = s.book.knows[know].at(s.level(know) + 1).cost
    old = {o: s.points(o) for o in T.CHARACTERS}
    s.set_level(know, s.level(know) + 1)
    done, _backup = S.save(real)
    assert {o: done.skills.points(o) for o in old} == {
        o: T.Points(p.left + (cost if o else 0), p.total + cost)
        for o, p in old.items()}
    assert {real._body.blocks[at[0]].type.name for at in F.differences(
        real._body, done._body)} == {T.BLOCK}


def test_the_first_skill_of_a_real_save(real):
    """A real save as if nobody had learned a skill with Abyss Links."""
    if real.skills.note:
        pytest.skip("an old save")
    body, book = F.parse(F.decode(real._raw)), real.skills.book
    block = body.block(T.BLOCK)
    gone = {k for k in real.skills._was.paid} | {
        x for k in real.skills._was.paid
        for lv in book.knows[k].levels for x in lv.links}
    known = block.raw(T._LIST)
    known.items = [x for x in known.items if x.int("_key") not in gone]
    block.values[block.type.index[T._SPENT]] = None
    for x in block.list(T._POINTS):
        x.values[x.type.index["_currentSkillPoint"]] = None
        x.values[x.type.index["_elapsedSkillPoint"]] = None
    path = real.slot.folder / S.SAVE
    path.write_bytes(F.encode(real._raw, body.to_bytes()))
    doc = S.open_save(real.slot, real._catalog)
    s, clean = doc.skills, doc._body.to_bytes()
    assert not s.note and not s._shut
    free = sorted(k for k in s.can_learn()
                  if book.knows[k].at(s.level(k) + 1).cost)
    assert {book.nodes[k][1].owner for k in free} == set(T.CHARACTERS)
    s.set_level(free[0], s.level(free[0]) + 1)
    s.drop(free[0])
    assert written(doc) == clean
    walk(doc, 200, 2)
    for k in list(s.changed()):
        s.drop(k)
    s.set_level(free[0], s.level(free[0]) + 1)
    done, _backup = S.save(doc)
    assert list(state(done).paid) == [free[0]]


def test_learning_and_taking_back_on_a_real_save(real):
    if real.skills.note:
        pytest.skip("an old save")
    body = real._body.to_bytes()
    know = min(real.skills.can_learn())
    was = real.skills.level(know)
    real.skills.set_level(know, was + 1)
    assert written(real) != body
    real.skills.set_level(know, was)
    assert not real.changes() and written(real) == body
