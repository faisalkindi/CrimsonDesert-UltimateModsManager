"""Items added to the bag and skills changed in the same save: on a made-up
one, on its page, and on real saves with the game's own tables (skipped
without ``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see
``test_save_editor_real``).
"""
from __future__ import annotations

import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import skill_tree as T
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor


class Catalog(X.Catalog):
    game_dir = "a game"

    def picture(self, _key, _size=96):
        return None


@pytest.fixture
def made(tmp_path, monkeypatch) -> S.Slot:
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    return S.Slot("Slot 0", Y.write_slot(tmp_path / "save" / "1" / "slot0",
                                         save=X.save_body()))


def body(at: S.Slot) -> bytes:
    return F.decode((at.folder / S.SAVE).read_bytes())


def written(doc: S.OpenSave) -> F.Body:
    return F.parse(S._edited_body(doc, doc._edits,
                                  list(doc._added.values()))[0])


def differ(a: F.Body, b: F.Body) -> set[str]:
    """The names of the blocks that aren't the same."""
    return {a.blocks[at[0]].type.name for at in F.differences(a, b)}


BAG, KNOWN = "InventorySaveData", T.BLOCK


def change_items(doc: S.OpenSave) -> None:
    doc.set(S.MONEY, S.MONEY, 5)
    doc.add(Y.BREAD, 7)
    doc.add(Y.AXE, 4)


def change_skills(doc: S.OpenSave) -> None:
    doc.skills.set_level(X.SLASH, 3)
    doc.skills.set_level(X.THROW, 1)


def test_both_at_once_are_each_as_they_are_alone(made):
    old = F.parse(body(made))
    items, skills, both, turned = (S.open_save(made, Catalog())
                                   for _ in range(4))
    change_items(items)
    change_skills(skills)
    change_items(both)
    change_skills(both)
    change_skills(turned)
    change_items(turned)
    assert differ(old, written(items)) == {BAG}
    assert differ(old, written(skills)) == {KNOWN}
    assert differ(old, written(both)) == {BAG, KNOWN}
    assert differ(written(items), written(both)) == {KNOWN}
    assert differ(written(skills), written(both)) == {BAG}
    assert written(turned).to_bytes() == written(both).to_bytes()

    wanted = written(both).to_bytes()
    before = {p.name: p.read_bytes() for p in made.folder.iterdir()}
    done, backup = S.save(both)
    assert body(made) == wanted and not done.changes()
    assert {it.key for it in done.bag} >= {Y.BREAD, Y.AXE}
    assert done.skills.level(X.THROW) == 1 and done.skills.points(0).left == 3
    # and what was saved can be changed again
    done.add(Y.BRICK)
    done.skills.set_level(X.THROW, 0)
    again, _backup = S.save(done)
    assert again.skills.points(0).left == 4
    assert Y.BRICK in {it.key for it in again.bag}
    S.restore(made, backup)
    assert {p.name: p.read_bytes() for p in made.folder.iterdir()} == before


def test_undo_discard_and_bring_back(made):
    doc = S.open_save(made, Catalog())
    old = body(made)
    change_items(doc)
    change_skills(doc)
    everything = written(doc).to_bytes()
    texts = [c.text for c in doc.changes()]
    assert len(texts) == 5
    was = doc.discard()
    assert not doc.changes() and written(doc).to_bytes() == old
    doc.skills.set_level(X.STAMINA, 1)          # not one of those before
    doc.add(Y.BRICK)
    doc.bring_back(was)
    assert [c.text for c in doc.changes()] == texts
    assert written(doc).to_bytes() == everything

    # the items go and the skills stay
    for c in doc.changes():
        if not c.card.startswith(T.CARD):
            doc.undo(c.id)
    assert differ(F.parse(old), written(doc)) == {KNOWN}
    assert doc.skills.changed() == {X.SLASH, X.THROW}
    # and the other way round
    doc.discard()
    doc.bring_back(was)
    for know in (X.SLASH, X.THROW):
        doc.undo(f"{T.CARD}{know}|{T.LEVEL}")
    assert differ(F.parse(old), written(doc)) == {BAG}
    assert len(doc.changes()) == 3


def _put(x: F.Obj, name: str, value: int) -> None:
    x.values[x.type.index[name]] = x.bytes_for(name, value)


def _known(b: F.Body, name: str) -> list[F.Obj]:
    return b.block(KNOWN).raw(name).items


def _bag(b: F.Body) -> list[F.Obj]:
    return S._bag(b.block(BAG))[1].raw("_itemList").items


WRONG = {
    "another level": lambda b: _put(_known(b, "_list")[0], "_level", 2),
    "a skill more": lambda b: _known(b, "_list").append(
        _known(b, "_list")[0]),
    "a skill gone": lambda b: _known(b, "_list").pop(),
    "links for nothing": lambda b: _put(_known(
        b, "_skillPointSaveDataList")[0], "_currentSkillPoint", 9),
    "another count": lambda b: _put(_bag(b)[14], "_stackCount", 8),
    "a new item gone": lambda b: _bag(b).pop(14),
    "an old item gone": lambda b: _bag(b).pop(3),
}


@pytest.mark.parametrize("wrong", WRONG)
def test_anything_else_in_the_new_save_throws_it_away(made, monkeypatch,
                                                      wrong):
    doc = S.open_save(made, Catalog())
    change_items(doc)
    change_skills(doc)
    before, encode = body(made), F.encode

    def off(like: bytes, data: bytes) -> bytes:
        b = F.parse(data)
        WRONG[wrong](b)
        assert b.to_bytes() != data
        return encode(like, b.to_bytes())
    monkeypatch.setattr(F, "encode", off)
    with pytest.raises(S.SaveProblem, match="didn't come out as asked"):
        S.save(doc)
    assert body(made) == before and len(doc.changes()) == 5
    monkeypatch.setattr(F, "encode", encode)
    S.save(doc)


# ── the page ───────────────────────────────────────────────────────────


def test_the_page_has_both(made):
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
    from PySide6.QtWidgets import QApplication

    from cdumm.gui.pages.save_editor_page import SaveEditorPage
    from tests.test_save_editor_page import click, lines, open_first, wait
    app = QApplication.instance() or QApplication([])
    p = SaveEditorPage()
    p.game = lambda: ("a game", None, Catalog())
    p.resize(1050, 700)
    p.show()
    try:
        wait(lambda: not p._tasks)
        open_first(p)
        assert [b.text() for b in p._kind_buttons.values()] == [
            "Money", "Bag (13)", "Worn gear (0)", "Skills", "Map",
            "People", "Journal", "Complete everything"]
        bread = p._doc.add(Y.BREAD, 7)
        p._go_to(bread)
        p._after_edit()
        assert p._editor.model.title == "Bread"
        click(p._kind_buttons["skills"])
        wait(lambda: p._skills._art is not None)
        p._skills._pick(X.THROW)
        click(p._skills._up)
        assert p._count.text() == "2 changes"
        p._show_changes(True)

        # every filter stays in sight, also after a smaller window
        for size in ((900, 600), (1700, 950), (1050, 700)):
            p.resize(*size)
            app.processEvents()
            v = p._skills
            assert all(v._filters.rect().contains(d.geometry())
                       for d in v._diamonds)

        # the item is undone while the skills are shown
        click(lines(p)[1].undo)
        assert p._kind == "skills" and p._count.text() == "1 change"
        click(p._kind_buttons["bag"])
        assert p._editor.model is None and p._at["bag"] is None
        p._list.setFocus()
        p.show_kind("skills")
        assert p.focusWidget() is p._kind_buttons["skills"]
        p.show_kind("bag")
        p._doc.add(Y.BREAD, 7)
        p._after_edit()

        # the skill is undone while the bag is shown
        click(lines(p)[0].undo)
        assert p._kind == "bag" and p._doc.skills.level(X.THROW) == 0
        click(lines(p)[0].go)
        assert p._editor.model.title == "Bread"
        p._doc.skills.set_level(X.THROW, 1)
        p._after_edit()

        click(p._discard)
        assert p._count.text() == "No changes" and p._editor.model is None
        click(p._said_button)
        assert p._count.text() == "2 changes"
        click(p._kind_buttons["skills"])
        assert p._skills._count.text() == "Abyss Links: 3"
        click(p._save)
        wait(lambda: not p._tasks)
        assert "Saved" in p._said.text() and p._kind == "skills"
        assert p._skills._skills is p._doc.skills
        assert p._doc.skills.level(X.THROW) == 1
        assert Y.BREAD in {it.key for it in p._doc.bag}

        # the backup has neither
        click(p._said_button)
        wait(lambda: not p._tasks)
        click(p._kept.itemAt(0).widget().restore)
        wait(lambda: not p._tasks)
        click(p._said_button)
        wait(lambda: not p._tasks)
        assert p._doc.skills.level(X.THROW) == 0
        assert Y.BREAD not in {it.key for it in p._doc.bag}
        assert p._kind == "money"
        app.processEvents()
    finally:
        assert p.stop()
        Y.throw_away(p)


# ── real saves ─────────────────────────────────────────────────────────


def test_both_at_once_on_a_real_save(slot, cat):  # noqa: F811
    try:
        offers = I.offers(cat).items
    except D.MakerError as e:
        pytest.skip(str(e))
    old = F.parse(body(slot))
    doc = S.open_save(slot, cat)
    s = doc.skills
    assert s is not None
    if s.note:
        pytest.skip("an old save")
    if doc.no_room():
        pytest.skip("this save's bag is full")
    before, have = s.levels(), {it.key for it in doc.bag}
    # Steam doesn't know the copy of the game, so the DLC's are locked
    new = [k for k in sorted(offers)
           if k not in have and not offers[k].dlc][::200]
    for k in new:
        doc.add(k)
    # more than can be set couldn't be put back below
    paid = doc.money.original <= S.MOST_COPPER
    if paid:
        doc.set(S.MONEY, S.MONEY, 123)
    if s.can_learn():                   # a finished save has none left
        s.set_level(know := min(s.can_learn()), s.level(know) + 1)
    spent = next(o for o in T.CHARACTERS if s.points(o).spent > 1)
    s.reset(next(k for k in sorted(s._plan().paid)
                 if s.book.nodes[k][1].owner == spent
                 and s.lowest(k) < s.level(k)))
    points = {o: s.points(o) for o in T.CHARACTERS}
    want = s.levels()
    done, backup = S.save(doc)
    after = F.parse(body(slot))
    assert after.to_bytes() == body(slot)
    assert differ(old, after) == {BAG, KNOWN}
    assert done.skills.levels() == want
    assert {o: done.skills.points(o) for o in points} == points
    assert {it.key for it in done.bag} == have | set(new)

    # all of it taken back, in the save that was written
    for know in s.changed():
        done.skills._put(know, s.was_level(know))
    if paid:
        done.set(S.MONEY, S.MONEY, doc.money.original)
    last, _backup = S.save(done)
    b = F.parse(body(slot))
    mine = {a.number for a in doc._added.values()}
    things = S._bag(b.block(BAG))[1].raw("_itemList")
    things.items = [x for x in things.items if x.int("_itemNo") not in mine]
    assert differ(old, b) <= {KNOWN}        # the order of a list
    assert last.skills.levels() == before
    S.restore(slot, backup)
    assert body(slot) == old.to_bytes()
