"""The people in the Save Editor page, on made-up ones through its own
widgets. Runs headless (offscreen)."""
from __future__ import annotations

import os
import time
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from PySide6.QtCore import QEvent, QEventLoop, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLabel

from cdumm.engine import dlc_gate
from cdumm.engine import journal_tables as J
from cdumm.engine import people_links as L
from cdumm.engine import save_editor as S
from cdumm.engine import save_people as W
from tests import people_synthetic as P
from tests import save_editor_synthetic as Y
from tests.map_synthetic import OPEN_DLC, SHUT_DLC

pytestmark = pytest.mark.save_editor

GAME = Path("a game")


def one(person: int) -> str:
    return f"{W.CARD}c{P.C.get(person, person)}"


class Catalog(P.Catalog):
    game_dir = GAME

    def picture(self, _key, _size=96):
        return None


class Source:
    """Pictures as ``GamePictures`` gives them."""

    asked: list[str] = []  # noqa: RUF012

    def __init__(self, _catalog):
        pass

    def font(self, _language):
        return None

    def get(self, name, _largest=0):
        self.asked.append(name)
        return (2, 3, bytes([200, 10, 10, 255]) * 6) if name == "anna" \
            else None

    def done(self):
        pass


@pytest.fixture(scope="module")
def _qapp():
    yield QApplication.instance() or QApplication([])


def wait(until, seconds: float = 30) -> None:
    end = time.monotonic() + seconds
    while not until():
        QApplication.processEvents(QEventLoop.ProcessEventsFlag.AllEvents, 10)
        assert time.monotonic() < end, "timed out"


@pytest.fixture
def gate(monkeypatch):
    state = {"dlc": OPEN_DLC}
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: state["dlc"])
    return state


@pytest.fixture
def make(_qapp, tmp_path, monkeypatch, gate):
    """The page with a made-up save open, on its people."""
    from cdumm.gui.pages import people_canvas
    from cdumm.gui.pages.save_editor_page import SaveEditorPage
    monkeypatch.setattr(people_canvas, "GamePictures", Source)
    monkeypatch.setattr(people_canvas, "game_language", lambda _c: "eng")
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    made = []

    def make(catalog=None, **how):
        Y.write_slot(tmp_path / "save" / "1" / "slot0",
                     save=P.save_body(**how))
        p = SaveEditorPage()
        made.append(p)
        p.cat = catalog or Catalog()
        p.game = lambda: (GAME, None, p.cat)
        p.resize(1280, 800)
        p.show()
        wait(lambda: not p._tasks)
        open_people(p)
        return p
    yield make
    for p in made:
        assert p.stop()
        Y.throw_away(p)


def open_people(p) -> None:
    from cdumm.gui.pages.save_editor_page import PEOPLE
    click(p._slots.cards[0].open)
    wait(lambda: not p._tasks)
    click(p._kind_buttons[PEOPLE])
    wait(lambda: p._people.loading is None)


def settle() -> None:
    """Let go of the widgets that were taken out, and show the new ones."""
    QApplication.processEvents()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


def click(b) -> None:
    assert b.isEnabled() and not b.isHidden(), b.text()
    QTest.mouseClick(b, Qt.MouseButton.LeftButton)


def rows(v) -> list[str]:
    return [r.face.name for r in v.list.rows.rows]


def frames(v) -> dict[str, list[str]]:
    """The frames around who is in the middle."""
    return {f"{f.where}: {f.title}": [x.name for x in f.faces]
            for f in v.canvas.scene.frames}


def panel(v) -> str:
    settle()
    return "\n".join(w.text() for w in v._panel.findChildren(QLabel)
                     if not w.isHidden() and w.parent() is not None)


def everything_said(v) -> str:
    """All there is to read, tooltips too."""
    from PySide6.QtWidgets import QWidget
    settle()
    out = [*rows(v), *v.canvas.scene.notes, v._head.text(), v._found.text()]
    for f in v.canvas.scene.frames:
        out += [f.title, f.note, *(x for a in f.faces
                                   for x in (a.name, a.words))]
    for w in v.findChildren(QWidget):
        out += [w.toolTip(), w.accessibleName(), w.accessibleDescription()]
        if isinstance(w, QLabel):
            out.append(w.text())
    return "\n".join(out)


# ── who is shown ───────────────────────────────────────────────────────


def test_only_those_who_were_met(make):
    v = make()._people
    assert v.isVisible() and rows(v) == [
        "Anna", "Bram", "Carla", "Fritz", "Hans", "Ilse", "Jakob"]
    assert v._people_tab.text() == "People (7)"
    assert v._found.text() == (
        "Unknown: 4 people you don't know yet. To mark one of them as met, "
        "tick this box and pick them.")
    v.show_person(P.ANNA)
    said = everything_said(v)
    for hidden in ("Emil", "Gerda", "Doris", "Lena", "The Hidden Door"):
        assert hidden not in said
    # Hans is known, but what is said of him is told by Emil
    assert "knows Hans" not in said
    assert v.canvas.scene.notes[0].startswith("Unknown: 3 people")
    # nor can they be searched for
    v.search.setText("emil")
    assert rows(v) == [] and "Nobody matches" in v._found.text()


def test_everybody_when_asked_for(make):
    v = make()._people
    v.show_person(P.ANNA)
    click(v.everybody)
    assert len(rows(v)) == 11 and v._people_tab.text() == "People (11)"
    assert frames(v)["right: Rivals (2)"] == ["Carla", "Emil"]
    v.show_person(P.EMIL)
    assert v.canvas.scene.middle.unmet and "Not met yet" in panel(v)
    assert not v._boxes[0].more.isEnabled()
    click(v.everybody)                      # and he is gone again
    assert v._who != P.EMIL and "Emil" not in everything_said(v)
    assert P.EMIL not in v._back


def test_the_people_around_somebody(make):
    v = make()._people
    v.show_person(P.ANNA)
    assert frames(v) == {
        "above: Parents": ["Bram"], "left: Friends": ["Carla", "Fritz"],
        "right: Rivals": ["Carla"]}
    kinds = {f.kind for f in v.canvas.scene.frames}
    assert kinds == {L.FAMILY, L.FRIEND, L.RIVAL}
    words = "\n".join(x.words for f in v.canvas.scene.frames
                      for x in f.faces)
    assert "Bram is the father of Anna." in words
    assert "Carla betrayed Anna. This isn't certain." in words
    # who leads the faction has it below
    v.show_person(P.BRAM)
    assert frames(v) == {"below: Children": ["Anna"],
                         "below: Led by them": ["Fritz"]}
    # the same place is no tie
    v.show_person(P.CARLA)
    click(v.everybody)
    f = v.canvas.scene.frames[-1]
    assert (f.where, f.title, [x.name for x in f.faces]) == (
        "box", "Also in Oldtown", ["Doris"])
    assert "no tie" in f.note


def test_every_kind_has_a_line_and_a_name_of_its_own():
    from cdumm.gui.pages.people_canvas import STYLES
    looks = {(s.pen, s.double, s.width) for k, s in STYLES.items()
             if k in (L.FRIEND, L.RIVAL, "faction")}
    assert len(looks) == 3                  # not by colour alone
    assert len({s.name for s in STYLES.values()}) == len(STYLES)


def test_signs_differ_without_colour(_qapp):
    from PySide6.QtGui import QPainter

    from cdumm.gui.pages.people_canvas import STYLES, paint_sign
    seen = set()
    for kind in STYLES:
        im = QImage(24, 24, QImage.Format.Format_ARGB32_Premultiplied)
        im.fill(0)
        p = QPainter(im)
        paint_sign(p, kind, 12, 12)
        p.end()
        # only the dark sign on it
        seen.add(tuple(im.pixelColor(x, y).lightness() < 60
                       for y in range(4, 20) for x in range(4, 20)))
    assert len(seen) == len(STYLES)


def test_friends_only_the_dlc_has(make, gate):
    gate["dlc"] = SHUT_DLC
    v = make()._people
    v.show_person(P.ANNA)
    assert frames(v)["left: Friends"] == ["Carla"]
    assert any(n == "1 more friend or rival is only in The DLC. Not here."
               for n in v.canvas.scene.notes)
    assert "Locked: only in The DLC. Not here." in panel(v)


def test_going_from_one_to_another(make):
    v = make()._people
    v.show_person(P.ANNA)
    card = next(c for c in v.canvas.cards if c.face.id == P.BRAM)
    assert card.accessibleName() == "Bram, Trust 100"
    v._ties_scroll.ensureWidgetVisible(card)
    click(card)
    assert v._who == P.BRAM and v._head.text().startswith("Bram")
    assert v.list.currentIndex().data(Qt.ItemDataRole.UserRole).id == P.BRAM
    click(v._back_button)
    assert v._who == P.ANNA
    # by keyboard
    card = next(c for c in v.canvas.cards if c.face.id == P.BRAM)
    card.setFocus()
    QTest.keyClick(card, Qt.Key.Key_Space)
    assert v._who == P.BRAM
    # and from the sentences
    from cdumm.gui.pages.people_view import _TieLine
    settle()
    line = v._panel.findChildren(_TieLine)[-1]
    assert line.accessibleName() == "Family: Bram is the father of Anna."
    v._scroll.ensureWidgetVisible(line)
    click(line)
    assert v._who == P.ANNA


def test_searching(make):
    v = make()._people
    v.show_person(P.JAKOB)
    v.search.setText("the crew")
    assert rows(v) == ["Carla"]
    v.search.setText("oldtown an")
    assert rows(v) == ["Anna"]
    assert v._who == P.JAKOB                # until one is taken
    QTest.keyClick(v.search, Qt.Key.Key_Return)
    assert v._who == P.ANNA


def test_the_others(make):
    v = make()._people
    click(v._others_tab)
    assert rows(v) == ["Horse", "Hen (1)", "Hen (2)", f"Somebody ({P.STONE})",
                       "Somebody Alone, A stall"]
    assert v._others_tab.text() == "Others (5)"
    assert "The North" in [r.about for r in v.list.rows.rows]
    v.search.setText("hen (2")               # by the number, and the place
    assert rows(v) == ["Hen (2)"]
    v.search.setText("the north")
    assert rows(v) == ["Hen (1)", "Hen (2)"]
    v.search.clear()
    v.show_person(f"{W.CARD}n3")
    assert "The North" in panel(v)
    v._boxes[0].number.setText("60")
    QTest.keyClick(v._boxes[0].number, Qt.Key.Key_Return)
    assert v.edits.trust(f"{W.CARD}n3").value == 60
    v.show_person(one(P.HORSE))
    assert "Pets and mounts" in panel(v)
    assert not v._boxes[0].number.isEnabled()


# ── marking somebody as met ────────────────────────────────────────────


def say_yes(v, monkeypatch, yes: bool = True) -> list[str]:
    """Answer the question, and keep what it says."""
    said = []

    def ask() -> bool:
        box = v._question()
        said.append(f"{box.titleLabel.text()} {box.contentLabel.text()}")
        box.deleteLater()
        return yes
    monkeypatch.setattr(v, "_ask_everybody", ask)
    return said


def test_marking_one_person(make):
    p = make()
    v = p._people
    click(v.everybody)
    assert "Pick one to mark them as met." in v._found.text()
    v.show_person(P.EMIL)
    assert v._met.button.text() == "Mark as met"
    assert "Some shops may sell more." in v._met.about.text()
    v._met.button.setFocus()
    QTest.keyClick(v._met.button, Qt.Key.Key_Space)     # the keyboard does
    assert v.edits.is_marked(P.EMIL)
    assert v._met.button.text() == "Take it back"
    assert v._met.title.text() == "Marked as met"
    assert not v.canvas.scene.middle.unmet
    assert v._boxes[0].more.isEnabled()     # and there is a Trust to set
    assert p._doc.changes()[0].text == "Marked as met: Emil"
    # listed like everybody else, spoilers or not
    click(v.everybody)
    assert v._who == P.EMIL and "Emil" in rows(v)
    assert v.list.rows.rows[rows(v).index("Emil")].face.changed
    click(v._met.button)                    # which hides him again
    assert not p._doc.changes() and "Emil" not in everything_said(v)
    assert v._who != P.EMIL
    # and once more, saved
    click(v.everybody)
    v.show_person(P.EMIL)
    click(v._met.button)
    click(p._save)
    wait(lambda: not p._tasks and v.loading is None)
    v.show_person(P.EMIL)
    assert v._met is None and "Emil" in rows(v)


def test_the_keyboard_stays_with_the_people(make):
    """Who is taken back isn't shown any more, and somebody else's panel is
    made anew: neither leaves the keyboard on another part's button."""
    from cdumm.gui.pages.people_view import _TieLine
    p = make()
    v = p._people
    click(v.everybody)
    v.show_person(P.EMIL)
    v._met.button.setFocus()
    QTest.keyClick(v._met.button, Qt.Key.Key_Space)
    click(v.everybody)
    v._met.button.setFocus()
    QTest.keyClick(v._met.button, Qt.Key.Key_Space)
    settle()
    assert not v.edits.is_marked(P.EMIL) and v._who != P.EMIL
    assert v.list.hasFocus() and v.list.currentIndex().isValid()
    QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Space)
    assert p._doc is not None
    # a tie leads to somebody else
    v.show_person(P.ANNA)
    tie = v._panel.findChildren(_TieLine)[0]
    tie.setFocus()
    QTest.keyClick(tie, Qt.Key.Key_Space)
    settle()
    assert v._who != P.ANNA and v.list.hasFocus()


def test_who_cant_be_marked_says_why(make):
    v = make()._people
    click(v.everybody)
    for who, why in ((P.DORIS, "A quest needs you"), (-P.LENA, "no entry")):
        v.show_person(who)
        assert v._met.button.isHidden() and why in panel(v)
    v.show_person(P.ANNA)
    assert v._met is None


def test_who_is_only_marked_alone(make, monkeypatch):
    """With what to know first, and not with everybody."""
    p = make()
    v = p._people
    of = v.edits.book.knowledge.entries
    of[P.EMIL] = replace(of[P.EMIL], kind=J.PAPER)
    said = say_yes(v, monkeypatch)
    click(v.meet_all)
    assert "Mark 1 person as met?" in said[0]
    assert "You can still mark 1 more by picking them." in said[0]
    assert "pick one to see why, or to mark them alone." in p._said.text()
    click(v.everybody)
    assert not v.meet_all.isEnabled()
    assert "Pick one to mark them as met." in v._found.text()
    v.show_person(P.EMIL)
    assert "by reading a paper" in v._met.about.text()
    click(v._met.button)
    assert v.edits.is_marked(P.EMIL)


def test_marking_everybody(make, monkeypatch):
    p = make()
    v = p._people
    no = say_yes(v, monkeypatch, yes=False)
    click(v.meet_all)
    assert not p._doc.changes()
    assert "Mark 2 people as met?" in no[0]
    assert "names and pictures from later in the story" in no[0]
    say_yes(v, monkeypatch)
    click(v.meet_all)
    (c,) = p._doc.changes()
    assert c.text == "Marked as met: 2 people"
    assert "2 people are marked as met." in p._said.text()
    assert p._said.text().endswith("2 stay unknown: pick one to see why.")
    assert {"Emil", "Gerda"} <= set(rows(v)) and not v.meet_all.isEnabled()
    assert "Doris" not in everything_said(v)
    p._go_to(c.card)                        # the line leads to the list
    assert v.isVisible()
    p._show_changes(True)
    p._undo(c.id)
    assert not p._doc.changes() and v.meet_all.isEnabled()
    assert "Emil" not in rows(v)
    click(v._others_tab)                    # those were all met
    assert v.meet_all.isHidden() and "have met everybody" in v._found.text()


def ask_trust(monkeypatch, yes: bool = True, **ticks) -> list:
    """Answer the question about everybody's Trust; the text of each."""
    from cdumm.gui.pages.bulk_dialogs import TrustDialog
    said = []

    def ask(box) -> bool:
        box.show()                          # it can be shown, and goes
        QApplication.processEvents()
        box.hide()
        if "full" in ticks:
            box._ways[ticks["full"]].setChecked(True)
        if box._unmet is not None:
            box._unmet.setChecked(ticks.get("unmet", False))
        said.append("\n".join([w.text() for w in box.findChildren(QLabel)]
                              + [w.text() for w in box._ways]))
        assert box.yesButton.isEnabled()
        return yes
    monkeypatch.setattr(TrustDialog, "exec", ask)
    return said


def test_trust_with_everybody(make, monkeypatch):
    p = make()
    v = p._people
    most, none = v.trust_all[W.HIGH], v.trust_all[W.LOW]
    assert "99 or 100" in most.toolTip()
    said = ask_trust(monkeypatch, yes=False)
    click(most)
    assert not p._doc.changes() and "will go up:" in said[0]
    assert "still owe you a thank-you gift" in said[0]
    assert "2 who still owe you a gift to 99" in said[0]
    assert "1 pets and mounts" in said[0] and "running game" in said[0]
    assert "marked as met" not in said[0] and "Doris" not in said[0]
    said = ask_trust(monkeypatch, full=1, unmet=True)
    click(most)
    (c,) = p._doc.changes()
    assert "2 people you haven't met will be marked as met" in said[0]
    assert "1 person stays at 99 anyway" in said[0]
    assert ": 99 or 100;" in c.text
    assert c.text.endswith("; 2 marked as met") and c.card == W.ALL_TRUST
    assert p._doc.people.trust(one(P.ANNA)).value == 100
    assert "take it back at once" in p._said.text()
    assert not most.isEnabled() and "most they can" in most.toolTip()
    p._go_to(c.card)                        # the line leads to the list
    said = ask_trust(monkeypatch)
    click(none)
    assert "Shop goods that need Trust close" in said[0]
    assert "1 person is below 0 now" in said[0]
    assert "marked" not in said[0]
    (c,) = p._doc.changes()
    assert c.text.endswith("people: 0") and not none.isEnabled()
    p._show_changes(True)
    p._undo(c.id)
    assert not p._doc.changes() and most.isEnabled() and none.isEnabled()
    click(v._others_tab)
    assert most.isVisible()


def test_the_question_is_asked_in_the_window(make):
    from PySide6.QtCore import QTimer
    from qfluentwidgets import MessageBox
    p = make()
    v = p._people
    p.resize(900, 700)
    seen = []

    def answer() -> None:
        (box,) = p.findChildren(MessageBox)
        seen.append(box.isVisible())
        QTest.keyClick(box.yesButton, Qt.Key.Key_Space)
    QTimer.singleShot(400, answer)
    click(v.meet_all)
    assert seen == [True] and len(p._doc.changes()) == 1


# ── Trust ──────────────────────────────────────────────────────────────


def test_setting_trust_undo_discard_and_save(make):
    p = make()
    v = p._people
    v.show_person(P.ANNA)
    box = v._boxes[0]
    click(box.more)
    assert box.number.text() == "25" and p._count.text() == "1 change"
    click(box.quick[99])
    assert box.was.text() == "was 20" and v.canvas.scene.middle.trust == 99
    assert v.list.rows.rows[0].face.changed
    click(box.more)
    assert box.number.text() == "100" and not box.more.isEnabled()
    assert p._doc.changes()[0].text == "Trust with Anna: 20 \u2192 100"
    click(p._discard)
    assert v._boxes[0].number.text() == "20"
    click(p._said_button)                   # bring them back
    assert v._boxes[0].number.text() == "100"
    old = p._doc
    click(p._save)
    wait(lambda: not p._tasks and v.loading is None)
    assert p._doc is not old and v._doc is p._doc
    assert v.edits.trust(one(P.ANNA)).original == 100
    assert v._who == P.ANNA and v._boxes[0].was.text() == ""


def test_a_number_that_doesnt_fit(make):
    p = make()
    v = p._people
    v.show_person(P.ANNA)
    box = v._boxes[0]
    box.number.setText("150")
    QTest.keyClick(box.number, Qt.Key.Key_Return)
    assert "from 0 to 100" in p._said.text()
    assert box.number.text() == "20" and not p._doc.changes()
    box.number.setText("")
    box._typed()
    assert box.number.text() == "20"


def test_a_number_counts_while_it_is_typed(make):
    p = make()
    v = p._people
    v.show_person(P.ANNA)
    box = v._boxes[0]
    box.number.setFocus()
    box.number.selectAll()
    QTest.keyClicks(box.number, "37")
    assert v.edits.trust(one(P.ANNA)).value == 37 and p._save.isEnabled()
    assert box.number.text() == "37" and p._count.text() == "1 change"
    # one that doesn't fit leaves nothing of itself
    QTest.keyClicks(box.number, "5")
    assert box.number.text() == "375"
    assert v.edits.trust(one(P.ANNA)).value == 20
    QTest.keyClick(box.number, Qt.Key.Key_Return)
    assert "from 0 to 100" in p._said.text() and box.number.text() == "20"
    # emptied, it says again what the Trust is
    click(box.quick[50])
    box.number.setFocus()
    box.number.selectAll()
    QTest.keyClick(box.number, Qt.Key.Key_Delete)
    assert box.number.text() == ""
    v.list.setFocus()
    assert box.number.text() == "50"
    assert v.edits.trust(one(P.ANNA)).value == 50
    # and what is undone while the keyboard is still there goes
    box.number.setFocus()
    box.number.selectAll()
    QTest.keyClicks(box.number, "8")
    p._doc.discard()
    v.refresh()
    assert box.number.text() == "20"


def test_what_is_said_of_a_gift(make):
    v = make()._people
    v.show_person(P.ANNA)
    assert "thank-you gift at 100: Pie. Nobody has tried" in panel(v)
    v.show_person(P.HANS)
    text, box = panel(v), v._boxes[0]
    assert "The Tongs. CDUMM knows of nothing else" in text
    assert not box.quick[100].isEnabled() and box.quick[99].isEnabled()
    click(box.quick[99])
    assert box.number.text() == "99" and not box.more.isEnabled()
    who = P.C[P.ANNA]
    v = make(trust={who: 100}, field=())._people
    v.show_person(P.ANNA)
    text = panel(v)
    assert "Pie. CDUMM can't see" in text and "set 99" not in text
    v = make(trust={who: 100}, field=((1, who, 100, 1),))._people
    v.show_person(P.ANNA)
    assert "was given already" in panel(v)


def test_nothing_of_a_later_level_is_shown(make):
    v = make()._people
    v.show_person(P.ANNA)
    assert "Anna bakes in Oldtown." in panel(v)
    v.show_person(P.CARLA)
    said = everything_said(v)
    assert "threatens" not in said and "The Band" not in said
    v.search.setText("the band")
    assert rows(v) == []
    v.search.clear()
    click(v.everybody)
    said = everything_said(v)
    assert "Carla threatens Bram." in said and "The Band" in said
    v.show_person(P.ANNA)
    assert "Anna left Oldtown." in panel(v)


def test_somebody_without_a_trust(make):
    v = make()._people
    v.show_person(P.CARLA)
    assert "has no Trust with them yet" in panel(v)
    v.show_person(P.ANNA)
    assert "has no Trust with them yet" not in panel(v)


def test_what_is_locked_says_why(make):
    v = make()._people
    v.show_person(P.FRITZ)
    assert "The Long Hunt" in panel(v)
    assert not v._boxes[0].quick[100].isEnabled()
    v.show_person(P.JAKOB)
    assert "keeps no Trust" in panel(v) and not v._boxes
    v.show_person(P.ANNA)
    text = panel(v)
    assert "Bond and romance" in text and "Locked. Bond is a number" in text
    assert "Nobody has tried a changed Trust in the running game" in text
    assert "set 99 and earn the last point" in text


def test_what_it_opens(make):
    v = make()._people
    v.show_person(P.ANNA)
    text = panel(v)
    assert "Tavern, from 50" in text and "Bread" in text
    assert "Trust 100 and you don't have it yet." in text
    assert "somebody you don't know yet" in text
    click(v._boxes[0].quick[50])
    from cdumm.gui.pages.world_map_view import _Swatch
    marks = [s.accessibleName() for s in v._opens.findChildren(_Swatch)
             if not s.isHidden()]
    assert "Open" in marks and "Not open yet" in marks


def test_show_leads_back_to_somebody(make):
    from cdumm.gui.pages.save_editor_page import MONEY
    p = make()
    v = p._people
    v.show_person(P.ANNA)
    click(v._boxes[0].quick[0])
    v.show_person(P.BRAM)
    p.show_kind(MONEY)
    p._go_to(one(P.ANNA))
    assert v.isVisible() and v._who == P.ANNA


# ── loading ────────────────────────────────────────────────────────────


def test_pictures_come_when_they_are_needed(make):
    Source.asked.clear()
    v = make()._people
    v.show_person(P.ANNA)
    v.grab()
    wait(lambda: v.portraits.get("anna") is not None)
    assert v.portraits.get("anna").size().height() == 3
    assert Source.asked.count("anna") == 1
    v.grab()


def test_without_a_game_or_its_people(make):
    c = Catalog()
    c._people_book = None
    v = make(c)._people
    assert v._pages.currentIndex() == 0
    assert "couldn't read the people" in v._wait_text.text()
    v.show_people(None, None)
    assert "Choose your Crimson Desert folder" in v._wait_text.text()


def test_a_save_that_knows_nobody(make):
    v = make(people=[], field=(), known={9999: (1, 1)})._people
    assert rows(v) == [] and v._head.text() == "Nobody yet"
    assert "Unknown: 11 people" in v._found.text()
    click(v.everybody)
    assert len(rows(v)) == 11
    v.grab()


@pytest.mark.parametrize("width", [1000, 1280, 1920])
def test_nothing_covers_anything(make, width):
    p = make()
    p.resize(width, 900)
    v = p._people
    click(v.everybody)
    for who in (P.ANNA, P.BRAM, P.CARLA):
        v.show_person(who)
        QApplication.processEvents()
        c = v.canvas
        boxes = [f.rect.toAlignedRect() for f in c._placed] + [
            c._middle.geometry()]
        for i, a in enumerate(boxes):
            assert c.rect().contains(a)
            assert not any(a.intersects(b) for b in boxes[i + 1:])
        assert v._scroll.widget().minimumSizeHint().width() \
            <= v._scroll.viewport().width()
        assert v._legend.items[-1].geometry().right() <= v._legend.width()


# ── sizes ──────────────────────────────────────────────────────────────


def test_a_search_starts_at_the_top(make):
    v = make()._people
    click(v.everybody)
    v.list.setFixedHeight(100)
    settle()
    v.show_person(P.JAKOB)
    bar = v.list.verticalScrollBar()
    bar.setValue(bar.maximum())
    v.refresh()                             # the same list stays there
    assert bar.value() == bar.maximum() > 0
    v.search.setText("r")
    settle()
    assert v.list.rows.index_of(v._who).row() < 0 and len(rows(v)) > 2
    assert bar.value() == 0 < bar.maximum()


@pytest.fixture
def own_font(_qapp):
    """The one CDUMM comes with: how much room text needs depends on it."""
    from PySide6.QtGui import QFontDatabase
    from qfluentwidgets import fontFamilies, setFontFamilies
    at = Path(__file__).parents[1] / "assets/fonts/Oxanium-VariableFont_wght.ttf"
    was, theirs = _qapp.font(), fontFamilies()
    families = QFontDatabase.applicationFontFamilies(
        QFontDatabase.addApplicationFont(str(at)))
    now = _qapp.font()
    now.setFamilies(families)
    _qapp.setFont(now)
    setFontFamilies(families)
    yield
    _qapp.setFont(was)
    setFontFamilies(theirs)


def test_everything_has_room_in_the_smallest_window(own_font, make,
                                                    monkeypatch):
    """With as many changes as there are, and something said about them."""
    p = make()
    v = p._people
    p.resize(930, 651)                      # of a window of 1000 x 700
    say_yes(v, monkeypatch)
    p._doc.set(S.MONEY, S.MONEY, 1)
    click(v.meet_all)
    p._doc.people.set(one(P.ANNA), 50)
    p._doc.set(p._doc.bag[0].id, S.COUNT, 5)
    p._after_edit()
    assert len(p._doc.changes()) == 4
    p._show_changes(True)
    for part in ("people", "bag", "people"):
        click(p._kind_buttons[part])
        settle()
        settle()
    assert "marked as met" not in p._said.text() or p._said.isVisible()
    assert p.height() == 651
    line = p._lines.itemAt(0).widget()
    assert p._changes.height() >= 3 * line.height()
    for b in v.trust_all.values():
        assert b.width() >= b.minimumSizeHint().width()
        assert v._side.rect().contains(b.geometry())
    for w in (v._found, v.everybody, v.meet_all, p._said):
        if w.isVisible():
            assert w.height() >= w.heightForWidth(w.width()), w.text()
    assert v.list.height() >= 81
    bottom = v._side.rect().bottom()
    assert v.meet_all.geometry().bottom() <= bottom


def test_a_button_that_is_off_says_why(make, monkeypatch):
    v = make()._people
    say_yes(v, monkeypatch)
    assert "haven't met" in v.meet_all.toolTip()
    assert not v.meet_all.accessibleDescription()
    click(v.meet_all)
    assert not v.meet_all.isEnabled()
    assert "Nobody is left who can be marked" in v.meet_all.toolTip()
    # also without a mouse
    assert v.meet_all.text() == "Nobody left to mark as met"
    assert "The others can't be: " in v.meet_all.toolTip()
    assert v.meet_all.accessibleDescription() == v.meet_all.toolTip()
