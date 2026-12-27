"""The skills in the Save Editor page, on a made-up tree through its own
widgets, and a picture of the real trees with the game's own art (skipped
without ``CDUMM_GAME_DIR``, a game 2.07.0x folder).

Runs headless (offscreen).
"""
from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEventLoop, QPoint, QPointF, Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import skill_tree as T
from cdumm.engine.game_pictures import GamePictures
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X

pytestmark = pytest.mark.save_editor

GAME = Path("a game")


class Catalog(X.Catalog):
    game_dir = GAME

    def picture(self, _key, _size=96):
        return None


@pytest.fixture(scope="module")
def _qapp():
    yield QApplication.instance() or QApplication([])


def wait(until, seconds: float = 20) -> None:
    end = time.monotonic() + seconds
    while not until():
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        assert time.monotonic() < end, "timed out"


@pytest.fixture
def page(_qapp, tmp_path, monkeypatch):
    """The page with a made-up save open, on its skills."""
    from cdumm.gui.pages.save_editor_page import SKILLS, SaveEditorPage
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    Y.write_slot(tmp_path / "save" / "1" / "slot0", save=X.save_body())
    p = SaveEditorPage()
    cat = Catalog()
    p.game = lambda: (GAME, None, cat)
    p.resize(1050, 700)
    p.show()
    wait(lambda: not p._tasks)
    click(p._slots.cards[0].open)
    wait(lambda: not p._tasks)
    click(p._kind_buttons[SKILLS])
    wait(lambda: p._skills._art is not None)
    yield p
    assert p.stop()
    Y.throw_away(p)


def click(b) -> None:
    assert b.isEnabled()
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)


def pick(p, know: int) -> None:
    c = p._skills.canvas
    node = next(n for n in c.nodes if n.know == know)
    QTest.mouseClick(c, Qt.MouseButton.LeftButton,
                     pos=c.to_screen(node).toPoint())
    assert c.selected == know


def panel(p) -> str:
    return "\n".join(w.text() for w in p._skills._panel.findChildren(QLabel)
                     if w.isVisible())


@pytest.fixture
def research(monkeypatch):
    """Answers the question about research; what it said, one by one."""
    from cdumm.gui.pages.bulk_dialogs import ResearchDialog
    state = {"yes": True, "tick": True, "said": []}

    def ask(box) -> bool:
        box.show()
        QApplication.processEvents()
        box.hide()
        state["said"].append("\n".join(
            w.text() for w in box.findChildren(QLabel)))
        if box._box is not None:
            box._box.setChecked(state["tick"])
        return state["yes"]
    monkeypatch.setattr(ResearchDialog, "exec", ask)
    return state


def test_learn_undo_discard_and_save(page):
    p, v = page, page._skills
    assert p._side.isHidden() and p._editor.isHidden()
    assert v._count.text() == "Abyss Links: 3"
    pick(p, X.THROW)
    assert "Not learned" in panel(p) and "Needs Kick, which is" in panel(p)
    assert v._up.text() == "Learn"
    assert "Free in the save editor\n" in panel(p)
    assert ("It takes nothing from Kliff or the bag. Damiane and Oongka get 1 "
            "Abyss Link each") in panel(p)
    assert "The game itself asks for 1 Abyss Link." in panel(p)
    click(v._up)
    assert "Learned" in panel(p) and v._count.text() == "Abyss Links: 3"
    assert p._count.text() == "1 change" and p._save.isEnabled()
    assert v.canvas.looks[X.THROW].level == 1
    assert not v._up.isEnabled() and v._down.text() == "Unlearn"
    pick(p, X.SLASH)
    QTest.keyClick(v.canvas, Qt.Key.Key_Plus)
    assert v._count.text() == "Abyss Links: 3"
    QTest.keyClick(v.canvas, Qt.Key.Key_Plus)
    assert "highest level" in p._said.text()

    p._show_changes(True)
    lines = [p._lines.itemAt(i).widget() for i in range(p._lines.count())]
    assert len(lines) == 2
    p.show_kind("bag")
    assert v.isHidden() and not p._editor.isHidden()
    lines[0].go.click()
    assert not v.isHidden() and v.canvas.selected == X.THROW
    lines[0].undo.click()
    assert p._count.text() == "1 change"
    assert p._doc.skills.points(2) == T.Points(3, 3)

    p.discard()
    assert v._count.text() == "Abyss Links: 3" and p._count.text() == "No changes"
    click(p._said_button)
    assert p._count.text() == "1 change"
    click(p._save)
    wait(lambda: not p._tasks)
    assert "Saved" in p._said.text()
    assert v._skills is p._doc.skills and v.canvas.selected == X.THROW
    assert p._doc.skills.level(X.SLASH) == 3 and v._count.text() == "Abyss Links: 3"


def test_learning_without_any_links(page):
    p, v = page, page._skills
    click(v._tab_buttons[1])                # Oongka has none
    assert v._count.text() == "Abyss Links: 0"
    assert "Learning a skill here doesn't use them" in v._count.toolTip()
    pick(p, X.ROAR)
    click(v._up)
    assert v._skills.level(X.ROAR) == 1 and v._count.text() == "Abyss Links: 0"
    click(v._tab_buttons[0])
    assert v._count.text() == "Abyss Links: 4"
    pick(p, X.STAMINA)
    click(v._up)
    assert v._up.text() == "Level up"


def test_a_skill_that_costs_other_items_too(page):
    p, v = page, page._skills
    pick(p, X.TRADE)
    assert "The game itself asks for 1 Abyss Link and 5 \u00d7 Stone." \
        in panel(p)
    click(v._up)
    assert "come back" not in panel(p)      # nothing was paid
    click(p._save)
    wait(lambda: not p._tasks)
    assert "If the game used up 5 \u00d7 Stone for this, undoing" in panel(p)
    p._doc.skills.set_level(X.THROW, 1)
    click(v._reset_all)
    assert "If the game used up 5 \u00d7 Stone for this, undoing" \
        in p._said.text()
    assert p._said.property("mm") == "label"    # it worked, so not in red


def test_undo_says_what_else_went(page):
    p = page
    p._doc.skills.set_level(X.STAMINA, 2)
    p._doc.skills.set_level(X.THROW, 1)
    p._doc.skills.set_level(X.THROW, 0)
    p._doc.skills.set_level(X.KICK, 0)
    p._doc.skills.set_level(X.SLASH, 1)
    p._after_edit()
    p._undo(f"skill/{X.SLASH}|level")
    assert p._said.text() == "" or p._said_row.isHidden()
    p._doc.skills.set_level(X.SLASH, 1)
    p._undo(f"skill/{X.KICK}|level")
    assert "1 change that needs the one you undid was undone too" \
        in p._said.text()


def test_why_something_cannot_be_done(page):
    p, v = page, page._skills
    pick(p, X.EXTRA)
    assert "DLC" in v._why.text() and "Free" not in panel(p)
    assert not v._up.isEnabled() and not v._reset.isEnabled()
    pick(p, X.KICK)
    click(v._reset)
    assert p._count.text() == "1 change"
    click(v._reset_all)
    assert "only skill left" in p._said.text() and p._count.text() == "1 change"
    assert p._said.property("mm") == "bad"
    pick(p, X.STAMINA)
    click(v._up)
    click(v._reset_all)
    assert "1 Abyss Link can't be taken back" in p._said.text()
    v._tab_buttons[1].click()           # nothing was ever given to Oongka
    assert not v._reset_all.isEnabled()


def test_max_all_is_one_change(page):
    p, v = page, page._skills
    v._max.setFocus()
    QTest.keyClick(v._max, Qt.Key.Key_Space)
    assert p._count.text() == "1 change"
    assert p._said.property("mm") == "label"
    assert p._said.text() == (
        "4 skills raised as far as they go, for free. Left out: Extra. CDUMM "
        "can't change the skills of Charting the Unknown yet.")
    assert v.canvas.looks[X.STAMINA].level == 2
    p._show_changes(True)
    line = p._lines.itemAt(0).widget()
    click(v._tab_buttons[2])
    p.show_kind("bag")
    line.go.click()                         # shows one of the skills
    assert v._owner == 0 and not v.isHidden()
    line = p._lines.itemAt(0).widget()
    line.undo.click()
    assert p._count.text() == "No changes"
    click(v._max_everyone)
    assert p._count.text() == "1 change" and p._doc.skills.level(X.ROAR) == 1
    click(v._tab_buttons[1])
    click(v._reset_all)
    assert p._doc.skills.level(X.ROAR) == 0
    assert "Oongka" in v._max.toolTip()


def test_max_all_is_off_with_nothing_left(page):
    p, v = page, page._skills
    both = v._max, v._max_everyone
    for b in both:
        assert b.isEnabled() and "for free" in b.toolTip()
        assert not b.accessibleDescription()
    click(v._max)
    assert not v._max.isEnabled() and v._max_everyone.isEnabled()
    assert "nothing more to raise here" in v._max.toolTip()
    assert v._max.accessibleDescription() == v._max.toolTip()
    click(v._max_everyone)
    assert not any(b.isEnabled() for b in both)
    p._show_changes(True)
    while p._lines.count():
        p._lines.itemAt(0).widget().undo.click()
    assert all(b.isEnabled() for b in both)
    p._doc.skills.note = "An older game wrote this save."
    v.refresh()
    for b in both:
        assert not b.isEnabled() and b.toolTip() == p._doc.skills.note


def test_the_buttons_for_all_skills_in_a_narrow_window(page):
    p, v = page, page._skills
    buttons = (*v._tab_buttons.values(), v._max, v._max_everyone,
               v._reset_all)

    def look(wide: int) -> set[int]:
        p.resize(wide, 700)
        for _i in range(5):
            QApplication.processEvents()
        at = [b.mapTo(v, b.rect().topLeft()) for b in buttons]
        for b, xy in zip(buttons, at):
            assert b.isVisible() and b.width() >= b.sizeHint().width()
            assert 0 <= xy.x() and xy.x() + b.width() <= v._panel.x()
        assert [(q.y(), q.x()) for q in at] \
            == sorted((q.y(), q.x()) for q in at)
        return {q.y() for q in at}
    assert len(look(1700)) == 1
    assert len(look(600)) == 2                  # or as narrow as it gets
    assert len(look(1700)) == 1


def test_skills_the_game_teaches(page, research):
    p, v = page, page._skills
    v.show_skills(T.Skills(F.parse(X.save_body(
        known={**X.KNOWN, X.GLIDE: (1, 300)}, follow={X.GLIDE: 25})),
        X.wide_book(), p._doc._edits), v._catalog)
    p._doc.skills = s = v._skills
    pick(p, X.FLARE)
    assert "Free in the save editor" in panel(p)
    assert "It brings Damiane's Blaze too." in panel(p)
    click(v._up)
    assert s.level(X.BLAZE) == 1 and p._count.text() == "1 change"
    pick(p, X.GLIDE)
    assert "may not teach it a second time" in v._why.text()
    assert v._down.text() == "Unlearn" and not v._reset.isEnabled()
    click(v._down)
    assert "second time" not in v._why.text() and s.level(X.GLIDE) == 0
    click(v._up)
    click(v._up)
    assert "Ordeal comes with it" in panel(p)
    click(v._up)
    assert s.level(X.ORDEAL) == 1
    s._bare = {X.GLIDE: "a pack"}
    pick(p, X.GLIDE)
    assert "Kliff needs a pack on to use Glide." in panel(p)
    pick(p, X.GRASP)
    assert "waits until you learn it" in v._why.text()
    assert not v._up.isEnabled() and "Free" not in panel(p)
    pick(p, X.HARDY)
    click(v._up)
    assert not research["said"] and "asks you first" in panel(p)
    research["yes"] = False
    click(v._up)
    assert s.level(X.HARDY) == 1 and "Hardy level 2 waits" \
        in research["said"][0]
    assert "Camp Funds" not in research["said"][0]
    assert "running game" in research["said"][0]
    research["yes"] = True
    s._places = {X.RESEARCH: (0, 0)}
    click(v._up)
    assert s.level(X.HARDY) == 2
    assert "“Research” is going on now" in research["said"][1]
    s._places = {}
    click(v._up)
    assert s.level(X.HARDY) == 3 and len(research["said"]) == 2


def test_max_all_asks_about_research_once(page, research):
    p, v = page, page._skills
    v.show_skills(T.Skills(F.parse(X.save_body()), X.wide_book(),
                           p._doc._edits), v._catalog)
    p._doc.skills = s = v._skills
    research["yes"] = False
    click(v._max)
    assert not p._doc._edits and "Hardy 2, and the levels after that" \
        in research["said"][0]
    research |= {"yes": True, "tick": False}
    click(v._max)
    assert s.level(X.HARDY) == 1 and "you left out" in p._said.text()
    assert v._max.isEnabled() and v._max_everyone.isEnabled()
    research["tick"] = True
    click(v._max_everyone)
    assert s.level(X.HARDY) == 3 and "1 result of research" in p._said.text()
    assert not v._max.isEnabled() and len(research["said"]) == 3


def test_max_all_says_who_else_learns(page, research):
    p, v = page, page._skills
    v.show_skills(T.Skills(F.parse(X.save_body()), X.wide_book(),
                           p._doc._edits), v._catalog)
    p._doc.skills = v._skills
    v._skills._bare = {X.GLIDE: "a pack"}
    assert "so Damiane learns those too" in v._max.toolTip()
    click(v._max)
    assert "Damiane learns 1 skill too" in p._said.text()
    assert "Kliff needs a pack on to use Glide." in p._said.text()
    assert "Damiane" not in v._max.toolTip()
    click(v._reset_all)                     # which goes both ways
    assert not v._skills.level(X.BLAZE)
    assert "taken back from Damiane too" in p._said.text()


def test_tabs_filters_and_keys(page):
    p, v = page, page._skills
    click(v._tab_buttons[2])
    assert v.canvas.tree.name == "Damiane" and v._count.text() == "Abyss Links: 1"
    click(v._tab_buttons[0])
    assert [d.accessibleName() for d in v._diamonds] == [
        "All weapons", "Sword and shield", "Two-handed sword", "Unarmed"]
    pick(p, X.KICK)
    v._diamonds[2].click()
    assert "Sword Kick" in panel(p) and "With a sword." in panel(p)
    assert "With this weapon: two-handed sword." in panel(p)
    assert [k for k, x in v.canvas.looks.items() if x.own] == [X.KICK]
    assert v._diamonds[2].toolTip() == (
        "Two-handed sword. The skill with a dashed ring is different with "
        "this weapon.")
    v._diamonds[3].click()
    assert v.canvas.looks[X.KICK].faint and "Can't be done" in panel(p)
    assert not v.canvas.looks[X.SLASH].faint
    v._diamonds[0].click()
    assert not any(x.own for x in v.canvas.looks.values())
    assert v._diamonds[2].toolTip() == "Two-handed sword"
    QTest.keyClick(v.canvas, Qt.Key.Key_Down)
    assert v.canvas.selected == X.SLASH
    QTest.keyClick(v.canvas, Qt.Key.Key_Left)
    assert v.canvas.selected == X.EXTRA


def test_drag_and_zoom(page):
    c = page._skills.canvas
    picked = c.selected
    # past the smallest zoom the tree is bigger than the view
    c.zoom_by(1.8)
    middle, at = QPointF(c.middle), c.rect().center()
    QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=at)
    QTest.mouseMove(c, at + QPoint(30, 10))
    QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=at + QPoint(30, 10))
    assert abs(c.middle.x() - (middle.x() - 30 / c.zoom)) < 1e-6
    assert c.selected == picked
    under = c.to_tree(QPointF(100, 100))
    c.middle = QPointF(640, 300)
    under = c.to_tree(QPointF(300, 200))
    c.zoom_by(1.05, QPointF(300, 200))
    assert (c.to_tree(QPointF(300, 200)) - under).manhattanLength() < 1e-6
    c.zoom_by(100)
    assert c.zoom == 1.6
    QTest.keyClick(c, Qt.Key.Key_Home)
    assert c.zoom < 1.6


def test_without_the_game_s_pictures(page):
    """The page's art is empty here, as when it can't be read."""
    from cdumm.gui.pages import skill_tree_view as V
    p, v = page, page._skills
    assert v._art.plain and "plain circles" in p._said.text()
    for know, look in v.canvas.looks.items():
        assert look.letters, know
        for k in (look, replace(look, level=0, can=False)):
            im = QImage(200, 200, QImage.Format.Format_ARGB32_Premultiplied)
            im.fill(0)
            q = QPainter(im)
            q.translate(100, 100)
            V.paint_node(q, v._art, k)
            q.end()
            solid = sum(im.pixelColor(x, y).alpha() > 200
                        for x in range(0, 200, 4) for y in range(0, 200, 4))
            assert solid * 16 > 2500, know
    assert V._letters("Turning Slash") == "TS" and V._letters("Stab") == "St"
    assert v._count.text() == "Abyss Links: 3" and v._count_icon.isHidden()
    for d in v._diamonds:                   # words, on all of their room
        assert d.plain and d.width() == 84 and d.hitButton(QPoint(3, 3))
    # and it is said once
    p._say("")
    click(p._kind_buttons["bag"])
    click(p._kind_buttons["skills"])
    assert p._said_row.isHidden()


def test_another_skill_is_shown_from_its_top(page):
    p, v = page, page._skills
    bar = v._scroll.verticalScrollBar()

    def down() -> None:
        v._scroll.widget().setMinimumHeight(2000)
        wait(lambda: bar.maximum() > 500)
        v._scroll.delegate.vScrollBar.scrollTo(400, useAni=False)
        assert bar.value() == 400
    pick(p, X.STAMINA)
    down()
    v._show_picked(v._skills.levels())      # the same one again
    v._scroll.widget().setMinimumHeight(2000)
    assert bar.value() > 0
    pick(p, X.SLASH)
    assert bar.value() == 0
    down()
    v.show_owner(2)
    assert bar.value() == 0
    down()
    v.show_skills(T.Skills(F.parse(X.save_body()), v._skills.book, {}),
                  v._catalog)               # another save
    assert bar.value() == 0


def test_a_button_that_goes_off_does_not_pass_its_keys_on(page):
    p, v = page, page._skills
    p.activateWindow()
    pick(p, X.STAMINA)
    v._up.setFocus()
    for _i in range(2):
        QTest.keyClick(v._up, Qt.Key.Key_Space)
    s = p._doc.skills
    assert s.level(X.STAMINA) == 2 and not v._up.isEnabled()
    assert v.focusWidget() is v.canvas
    for _i in range(3):
        QTest.keyClick(v.focusWidget(), Qt.Key.Key_Space)
    assert s.level(X.STAMINA) == 2
    QTest.keyClick(v.canvas, Qt.Key.Key_Minus)
    v._reset.setFocus()
    QTest.keyClick(v._reset, Qt.Key.Key_Space)
    assert s.level(X.STAMINA) == 0 and v.focusWidget() is v.canvas


def test_what_goes_with_a_level_is_said_before(page):
    p, v = page, page._skills
    s = p._doc.skills
    s.book.knows[X.SWEEP] = replace(s.book.knows[X.SWEEP], levels=(
        T.Level("Sweep", ways=(T.FOUND, T.LINKED)),))
    # learned later than KICK, by itself or not
    s._was.known[X.SWEEP] = (1, 250)
    pick(p, X.KICK)
    assert "Level 1 brings Sweep" in v._why.text() and v._why.isVisible()
    click(v._down)
    assert "Sweep" not in v._why.text() and s.level(X.SWEEP) == 0


def test_a_save_that_does_not_say_how_many_links_there_are(page):
    v = page._skills
    v.show_skills(T.Skills(F.parse(Y.save_body()), v._skills.book, {}),
                  v._catalog)
    assert v._skills.points(0) is None
    assert v._count.isHidden() and v._count_icon.isHidden()


def test_changing_the_size_draws_nothing_anew_until_it_stays(page):
    p, v = page, page._skills
    c = v.canvas
    wait(lambda: not c._sharpen.isActive())
    c.grab()
    scene, edge, zoom = c._scene[1], c._edge[1], c._drawn_at
    for i in range(1, 4):
        p.resize(1050 - 40 * i, 700 - 30 * i)
        QApplication.processEvents()
        c.grab()
        assert c._scene[1] is scene and c._edge[1] is edge
    assert c.zoom != zoom and c._drawn_at == zoom
    wait(lambda: not c._sharpen.isActive())
    c.grab()
    assert c._drawn_at == c.zoom
    assert c._edge[0][:2] == (c.width(), c.height())


def test_a_save_without_known_skills(_qapp):
    from cdumm.gui.pages.skill_tree_view import SkillTreeView
    v = SkillTreeView()
    v.show_skills(None, None)
    assert "Choose your Crimson Desert folder" in v._wait_text.text()
    v.show_skills(None, Catalog())
    assert "couldn't read the skill trees" in v._wait_text.text()
    assert v.stop()


# ── the real art ───────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def cat(tmp_path_factory) -> D.Catalog:
    raw = os.environ.get("CDUMM_GAME_DIR", "")
    root = Path(raw)
    if not raw or not (root / "meta" / "0.paver").is_file() \
            or (root / "meta" / "0.paver").read_bytes()[:4] \
            != b"\x02\0\x07\0":
        pytest.skip("set CDUMM_GAME_DIR to a game 2.07.0x install")
    return D.load_catalog(root, cdmods=tmp_path_factory.mktemp("cdmods"),
                          language="0020")


@pytest.fixture(scope="module")
def art(_qapp, cat):
    from cdumm.gui.pages.skill_tree_view import load_art
    got = load_art(cat, T.load_book(cat))
    if not got.pictures:
        pytest.skip("this game folder has no pictures")
    return got


def test_every_picture_that_is_drawn_is_there(art, cat):
    from cdumm.gui.pages import skill_tree_view as V
    gauges = {f"{V._GAUGE}{i}" for i in range(5, 9)}     # cut out here
    assert {n for n in V._FIXED if n.lower() not in art.pictures} <= gauges
    assert art.font
    pictures = GamePictures(cat)
    assert "no such picture" not in pictures
    assert pictures.get("no such picture") is None
    w, h, data = pictures.get("cd_skilltree_icon_bg_on_00", 40)
    assert (w, h, len(data)) == (40, 40, 6400)


def colours(im: QImage, x0: float, y0: float, r: float) -> list:
    return [im.pixelColor(x, y) for x in range(int(x0 - r), int(x0 + r))
            for y in range(int(y0 - r), int(y0 + r))]


@pytest.mark.parametrize("size", [(1000, 560), (1700, 950)])
def test_a_picture_of_the_trees(art, cat, size):
    from cdumm.gui.pages.skill_tree_view import SkillTreeView
    book = T.load_book(cat)
    # a save where Kliff has learned the skill everything hangs on
    first = next(n for n in book.tree(0).nodes if n.know == 40003)
    assert first.kind == 0
    body = F.parse(X.save_body(known={40003: (3, 1)}, paid={40003: (2, 0)},
                               points={0: (8, 10), 1: (0, 0), 2: (0, 0)}))
    skills = T.Skills(body, book, {})
    assert not skills.note
    v = SkillTreeView()
    v._use_art(art, cat)
    v.resize(*size)
    v.show()
    v.show_skills(skills, cat)
    QApplication.processEvents()
    c = v.canvas
    im = c.grab().toImage()
    for n in c.nodes:
        at = c.to_screen(n)
        if not c.rect().adjusted(40, 40, -40, -40).contains(at.toPoint()):
            continue
        seen = colours(im, at.x(), at.y(), c.looks[n.know].size / 2 * c.zoom)
        # an icon on a dark ground, brighter when it is learned
        assert max(p.value() for p in seen) > (
            190 if c.looks[n.know].level else 75), book.name(n.know)
        assert min(p.value() for p in seen) < 40, book.name(n.know)
    # the ring is in the branch's colour, and gold when it is picked
    at = c.to_screen(first)
    c.selected = 0
    c.update()
    blue = [p for p in colours(c.grab().toImage(), at.x(), at.y(),
                               40 * c.zoom)
            if p.blue() > 180 and p.blue() - p.red() > 60]
    assert len(blue) > 40 * c.zoom
    v._pick(40003)
    gold = [p for p in colours(c.grab().toImage(), at.x(), at.y(),
                               45 * c.zoom)
            if p.red() > 200 and p.blue() < 90]
    assert len(gold) > 60 * c.zoom
    # and the corner is the dark around it
    assert im.pixelColor(0, 0).value() < 30
    # moving it stays quick, whatever machine this is
    took = []
    for i in range(12):
        c.middle += QPointF(4 if i < 6 else -4, 1)
        t = time.perf_counter()
        c.grab()
        took.append(time.perf_counter() - t)
    assert sorted(took)[6] < 0.12
    assert v.stop()
    v.close()
