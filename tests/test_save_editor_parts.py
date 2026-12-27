"""Every part of the save editor in one save, where they meet: the bag, the
skills, the map, the people and the Journal. On a made-up save, on its page,
and on real saves with the game's own tables (skipped without
``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see ``test_save_editor_real``).
"""
from __future__ import annotations

import os
import threading
import time
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cdumm.engine import dlc_gate
from cdumm.engine import journal_tables as J
from cdumm.engine import map_tables as MT
from cdumm.engine import mod_maker_data as D
from cdumm.engine import people_tables as PT
from cdumm.engine import save_alerts as A
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_journal as N
from cdumm.engine import save_map as M
from cdumm.engine import save_people as P
from cdumm.engine import skill_tree as T
from cdumm.engine.mod_maker_data import BadValue
from tests import journal_synthetic as Q
from tests import map_synthetic as W
from tests import people_synthetic as H
from tests import save_editor_synthetic as Y
from tests import skill_tree_synthetic as X
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures

pytestmark = pytest.mark.save_editor

TYPES = [*Q.TYPES, *H._PEOPLE]
#: a step of a challenge that counts what is found in Town
COUNTS = 7700
#: two places that can be held: one the player knows of, and one not
CLAN_CAMP, SECRET_CAMP, NO_CAMP = 901, 902, 903
SKY, ANNA = f"{M.TRAVEL}sky", f"{P.CARD}c{H.C[H.ANNA]}"


class Catalog(Q.Catalog):
    game_dir = Path("a game")

    def __init__(self):
        super().__init__()
        self._people_book = H.book()
        self._map_book = replace(
            self._map_book, counts={W.TOWN: (COUNTS,)},
            looks={W.CHEST: ("Treasure Chest", "none")},
            nodes={CLAN_CAMP: (W.CLAN, "Clan Camp"),
                   SECRET_CAMP: (W.SECRET, "Secret Camp"),
                   NO_CAMP: (W.CAMP, "")})

    def picture(self, _key, _size=96):
        return None


def save_body(**how) -> bytes:
    known = {**X.KNOWN, **H.KNOWN, W.CLAN: (1, 5), **how.pop("known", {})}
    return Q.save_body(types=TYPES, known=known, more=[
        *(("FieldNPCSaveData", {"_fieldNpcSaveDataKey": n, "_characterKey": k,
                                "_friendly": H.level(v)})
          for n, k, v, _g in H.FIELD),
        ("FriendlySaveData", {"_friendlyDataList": [
            ("FriendlyElementSaveData", {
                "_characterKey": k, "_levelData": H.level(v)})
            for k, v in H.TRUST.items()]}), *how.pop("more", ())], **how)


@pytest.fixture(autouse=True)
def gate(monkeypatch):
    state = {"dlc": W.OPEN_DLC}
    monkeypatch.setattr(dlc_gate, "access", lambda *_a, **_k: state["dlc"])
    return state


@pytest.fixture
def make(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)

    def make(change=lambda _cat: None, **how) -> S.OpenSave:
        at = Y.write_slot(tmp_path / "save" / "1" / "slot0",
                          save=save_body(**how), lobby=Y.lobby_body(
                              counter=5000))
        c = Catalog()
        change(c)
        doc = S.open_save(S.Slot("Slot 0", at), c)
        read_all(doc)
        return doc
    return make


def read_all(doc: S.OpenSave) -> None:
    for read in (doc.open_people, doc.open_journal, doc.open_map):
        assert read() is not None


def know(key: int) -> str:
    return f"{N.KNOW}{key}"


def body(doc: S.OpenSave) -> F.Body:
    return F.parse(F.decode((doc.slot.folder / S.SAVE).read_bytes()))


def known(b: F.Body) -> dict[int, int]:
    rows = [(x.int("_key"), x.int("_level") or 0)
            for x in b.block(T.BLOCK).list("_list")]
    assert len(dict(rows)) == len(rows)         # each one once
    return dict(rows)


# ── what a challenge counts ────────────────────────────────────────────


def test_what_a_running_challenge_counts_is_held_back(make):
    """Found by CDUMM it wouldn't count, and nothing else would be left to
    find: the challenge could never end."""
    doc = make(missions=Q.rows(**{f"_{COUNTS}": Q.RUNS}))
    doc.map.set(M.AREAS, True)
    assert any("could get stuck" in str(c) for c in doc.map.choices())
    assert W.TOWN not in doc.map.learned(doc._edits)
    S.save(doc)
    got = known(body(doc))
    assert W.TOWN not in got and W.HOME in got


@pytest.mark.parametrize("state", [None, {"_state": 1}, {"_state": 5}])
def test_one_that_does_not_run_holds_nothing(make, state):
    doc = make(missions=Q.rows(
        **{f"_{COUNTS}": state} if state else {}))
    doc.map.set(M.AREAS, True)
    S.save(doc)
    assert W.TOWN in known(body(doc))


def test_steps_that_cant_be_read_hold_too(make):
    doc = make()
    m = M.MapEdits(doc._body, doc.map.book, {}, doc.map.dlc)
    m._steps = None
    m.set(M.AREAS, True)
    assert W.TOWN not in m.learned(m._edits)


# ── knowledge that several parts want ──────────────────────────────────


@pytest.mark.parametrize("first", ["map", "journal"])
def test_a_name_from_the_map_and_the_journal(make, first):
    """The Map part puts it in at the level it has there, whichever was
    first, and taking that back leaves what was asked in the Journal."""
    def both(c) -> None:
        c._journal_book.entries[W.TOWN] = J.Entry(W.TOWN, "Town", kind=J.READ)
    doc = make(both)
    j, card = doc.journal, know(W.TOWN)
    if first == "journal":
        j.set(card, True)
        assert j.is_new(W.TOWN) and j.level(W.TOWN) == 1
        doc.map.set(M.AREAS, True)
        assert len(doc.changes()) == 1          # not twice
    else:
        doc.map.set(M.AREAS, True)
        assert "Map part adds this" in j.why_not(card)
        with pytest.raises(BadValue, match="Map part"):
            j.set(card, True)
    assert j.is_known(W.TOWN) and j.is_elsewhere(W.TOWN)
    assert not j.is_new(W.TOWN) and j.level(W.TOWN) == 2
    kept = doc.discard()
    assert not j.is_known(W.TOWN)
    doc.bring_back(kept)
    done, _backup = S.save(doc)
    assert known(body(doc))[W.TOWN] == 2
    assert done.changes() == []


def test_what_was_asked_in_the_journal_stays_without_the_map(make):
    def both(c) -> None:
        c._journal_book.entries[W.TOWN] = J.Entry(W.TOWN, "Town", kind=J.READ)
    doc = make(both)
    doc.journal.set(know(W.TOWN), True)
    doc.map.set(M.AREAS, True)
    doc.map.set(M.AREAS, False)
    assert [c.id for c in doc.changes()] == [f"{know(W.TOWN)}|{N.ON}"]
    assert doc.journal.is_new(W.TOWN)
    S.save(doc)
    assert known(body(doc))[W.TOWN] == 1


def test_a_shop_hears_what_the_other_parts_add(make):
    def both(c) -> None:
        c._journal_book.entries[H.RECIPE] = J.Entry(
            H.RECIPE, "Cake Recipe", kind=J.READ)
    doc = make(both)
    need = PT.Need(PT.KNOWS, key=H.RECIPE, low=1)
    assert not doc.people.holds(need)
    doc.journal.set(know(H.RECIPE), True)
    assert doc.people.holds(need)
    town = PT.Need(PT.KNOWS, key=W.TOWN, low=2)
    assert not doc.people.holds(town)
    doc.map.set(M.AREAS, True)
    assert doc.people.holds(town)


@pytest.mark.parametrize("first", ["people", "journal"])
def test_somebody_met_in_the_people_part_and_the_journal(make, first):
    """Added once, whichever was first, and each can be taken back."""
    def both(c) -> None:
        c._journal_book.entries[H.EMIL] = J.Entry(H.EMIL, "Emil", kind=J.READ)
    doc = make(both)
    j, e, card = doc.journal, doc.people, know(H.EMIL)
    if first == "journal":
        j.set(card, True)
        assert e.is_known(H.EMIL) and not e.is_marked(H.EMIL)
        e.mark(H.EMIL)                      # nothing to do
        assert [c.card for c in doc.changes()] == [card]
        emil = f"{P.CARD}c{H.C[H.EMIL]}"
        with pytest.raises(BadValue, match="Save that first"):
            e.set(emil, 50)
    else:
        e.mark(H.EMIL)
        assert "People" in j.why_not(card) and j.is_known(H.EMIL)
        with pytest.raises(BadValue, match="People"):
            j.set(card, True)
    done, _backup = S.save(doc)
    assert known(body(doc))[H.EMIL] == 1 and not done.changes()


def test_everybody_met_with_every_other_part(make):
    doc = make()
    change_all(doc)
    marked = doc.people.mark_everybody()
    assert marked
    was = known(doc._body)
    alone = known(F.parse(S._edited_body(
        doc, {k: v for k, v in doc._edits.items()
              if not k[0].startswith(P.MET)}, list(doc._added.values()))[0]))
    done, _backup = S.save(doc)
    now = known(body(doc))
    assert len(now) == len(alone) + marked
    assert now.keys() >= was.keys() and done.changes() == []


# ── numbers and places of items, the check, undo ───────────────────────


def change_all(doc: S.OpenSave) -> None:
    doc.set(S.MONEY, S.MONEY, 5)
    doc.add(Y.BREAD, 7)
    doc.add(Y.AXE, 4)
    doc.skills.set_level(X.THROW, 1)
    doc.map.set(M.AREAS, True)
    doc.map.set(SKY, True)
    doc.people.set(ANNA, 60)
    for card in (f"{N.OPEN}{Q.ONE}", f"{N.OPEN}{Q.TWO}", know(Q.CAT)):
        doc.journal.set(card, True)


def items(b: F.Body) -> list[F.Obj]:
    return [x for bag in b.block("InventorySaveData").list("_inventorylist")
            for x in bag.list("_itemList")]


def test_every_part_at_once(make):
    doc = make()
    was = body(doc)
    change_all(doc)
    texts = [c.text for c in doc.changes()]
    kept = doc.discard()
    assert not doc.changes()
    doc.bring_back(kept)
    assert [c.text for c in doc.changes()] == texts
    done, _backup = S.save(doc)
    now = body(doc)
    old = Counter(x.int("_itemNo") for x in items(was))
    numbers = Counter(x.int("_itemNo") for x in items(now))
    assert not {k for k, n in numbers.items()   # each a number of its own
                if n > max(1, old[k])}
    for bag in now.block("InventorySaveData").list("_inventorylist"):
        slots = [x.int("_slotNo") for x in bag.list("_itemList")]
        assert len(slots) == len(set(slots))
    # the bread, the axe, and an artifact for each tile that was opened
    assert len(items(now)) == len(items(was)) + 4
    assert not done.changes()
    read_all(done)
    assert done.people._value(H.C[H.ANNA]) == 60
    assert done.skills.level(X.THROW) == 1 and done.journal.is_known(Q.CAT)

    doc = make()
    change_all(doc)
    for c in doc.changes():
        doc.undo(c.id)
    assert not doc.changes() and not doc._added


@pytest.mark.parametrize("part", [M.MapEdits, P.PeopleEdits, N.JournalEdits])
def test_a_part_that_writes_too_much_is_caught(make, monkeypatch, part):
    """Whatever part it is, a save that isn't as asked is thrown away."""
    doc = make()
    old = (doc.slot.folder / S.SAVE).read_bytes()
    change_all(doc)
    write = part.write

    def writes(self, b, *a, **k):
        got = write(self, b, *a, **k)
        x = b.block(T.BLOCK).list("_list")[0]
        x.values[x.type.index["_level"]] = x.bytes_for("_level", 9)
        return got
    monkeypatch.setattr(part, "write", writes)
    with pytest.raises(S.SaveProblem, match="didn't come out as asked"):
        S.save(doc)
    assert (doc.slot.folder / S.SAVE).read_bytes() == old


# ── the names in the notifications ─────────────────────────────────────


def alert(kind: int, when: int, **more: int) -> dict:
    return {"_alertType": kind, "_generatedLocalTime": when, **more}


ALERTS = [
    alert(11, 90, _varyValue=5, _characterKey=H.C[H.ANNA]),
    alert(11, 80, _varyValue=5, _characterKey=H.C[H.EMIL]),
    alert(16, 70, _characterKey=H.HEN), alert(16, 60, _characterKey=5),
    alert(21, 50, _blockadedFactionInfoKey=CLAN_CAMP),
    alert(21, 40, _blockadedFactionInfoKey=SECRET_CAMP),
    alert(21, 30, _blockadedFactionInfoKey=NO_CAMP),
    alert(33, 20, _levelGimmickSceneObjectKey=W.CHEST,
          _sceneObjectUuid=int.from_bytes(W.uuid(1), "little")),
    alert(33, 10, _levelGimmickSceneObjectKey=W.CHEST,
          _sceneObjectUuid=int.from_bytes(W.uuid(99), "little"))]


def test_who_and_where_the_notifications_are_about(make):
    doc = make(alerts=ALERTS)

    def texts(everything: bool) -> list[str]:
        names = doc.names(everything)
        return [A.named(a, names).text for a in doc.journal.alerts]
    where = doc.map.book.region_at(*next(
        p for p in doc.map.book.points
        if (p.type, p.uuid) == (W.CHEST, W.uuid(1))).pixel)
    rest = ["Hen", A.NO_NAME, "Clan Camp"]
    last = [A.NO_NAME, f"Treasure Chest, {where}", A.NO_NAME]
    assert where
    assert texts(False) == ["Anna, +5", "Somebody you don't know yet, +5",
                            *rest, "A place you don't know yet", *last]
    assert texts(True) == ["Anna, +5", "Emil, +5", *rest, "Secret Camp",
                           *last]
    # before those parts were read, and when they can't be
    doc.people = doc.map = None
    assert texts(True) == ["+5", "+5", *[""] * 7]


# ── on the page ────────────────────────────────────────────────────────


@pytest.fixture(scope="module")
def _qapp():
    pytest.importorskip("PySide6")
    pytest.importorskip("qfluentwidgets")
    from PySide6.QtWidgets import QApplication
    yield QApplication.instance() or QApplication([])


def wait(until, seconds: float = 30) -> None:
    from PySide6.QtWidgets import QApplication
    end = time.monotonic() + seconds
    while not until():
        QApplication.processEvents()
        time.sleep(.005)
        assert time.monotonic() < end, "timed out"


@pytest.fixture
def page(_qapp, tmp_path, monkeypatch):
    from cdumm.gui.pages import people_canvas
    from cdumm.gui.pages.save_editor_page import SaveEditorPage
    from tests.test_people_view import Source
    monkeypatch.setattr(people_canvas, "GamePictures", Source)
    monkeypatch.setattr(people_canvas, "game_language", lambda _c: "eng")
    monkeypatch.setattr(S, "default_save_folder", lambda: tmp_path / "save")
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)
    pages = []

    def make(**how):
        for n in (0, 1):
            Y.write_slot(tmp_path / "save" / "1" / f"slot{n}",
                         save=save_body(**how))
        p, c = SaveEditorPage(), Catalog()
        pages.append(p)
        p.game = lambda: (c.game_dir, None, c)
        p.resize(952, 700)
        p.show()
        wait(lambda: not p._tasks)
        open_one(p, 0)
        return p
    yield make
    for p in pages:
        assert p.stop()
        Y.throw_away(p)


def open_one(p, n: int) -> None:
    p._slots.cards[n].open.click()
    wait(lambda: not p._tasks)


def show(p, kind: str) -> None:
    p._kind_buttons[kind].click()
    wait(lambda: all(v.loading is None for v in p._readers.values()))


def test_the_parts_are_in_one_row_that_fits(page):
    p = page()
    assert [b.text().split(" (")[0] for b in p._kind_buttons.values()] == [
        "Money", "Bag", "Worn gear", "Skills", "Map", "People", "Journal",
        "Complete everything"]
    row = list(p._kind_buttons.values())[:-1]   # the last is above them
    places = [b.mapTo(p, b.rect().topLeft()) for b in row]
    assert [a.x() for a in places] == sorted(a.x() for a in places)
    assert len({a.y() for a in places}) == 1
    assert places[-1].x() + row[-1].width() <= 1000 - 48   # with the menu


@pytest.mark.parametrize("tab", ["main", "challenges", "alerts"])
def test_a_wide_journal_can_be_made_narrow(page, tab):
    p = page(alerts=ALERTS)
    show(p, "journal")
    j = p._journal
    j.show_tab(tab)
    p.resize(1600, 800)
    wait(lambda: j.loading is None and j._top.indexOf(j._tools) >= 0)
    p.resize(1000, 700)
    wait(lambda: j._second.indexOf(j._tools) >= 0)
    assert p.width() == 1000


@pytest.mark.parametrize("n", [1, 12])
@pytest.mark.parametrize("saved", [False, True])
@pytest.mark.parametrize("kind", ["skills", "map", "people", "main",
                                  "faction", "challenges", "knowledge",
                                  "alerts"])
def test_the_window_stays_as_low_as_it_is(page, monkeypatch, kind, n, saved):
    """The list of changes and what is said take no more than the page can
    spare, or a window of 1000 by 700 would grow."""
    p = page(alerts=ALERTS)
    # the title takes 48 of the 700
    p.resize(1000, 652)
    show(p, kind if kind in p._kind_buttons else "journal")
    lines = [S.Change(f"x{i}", f"Something {i}", "money") for i in range(n)]
    monkeypatch.setattr(p._doc, "changes", lambda: lines)
    p._show_changes(True)
    if saved:
        p._say("Saved in Slot 0. In the game's list the game's own saves "
               "come first, and the ones you make yourself start at the 4th "
               "row. Your save from before is in Backups. The next time you "
               "start the game, Steam may ask which save to keep.", "good",
               "Show backups", lambda: None)
    if p._kind == "journal":
        p._journal.show_tab(kind)
    wait(lambda: p._journal.loading is None)
    for _ in range(5):
        wait(lambda: True)
    assert (p.width(), p.height()) == (1000, 652)
    assert p.minimumSizeHint().height() <= 652
    assert p._changes.height() >= min(24, 20 * n)
    p.resize(1000, 1000)
    wait(lambda: p._changes.height() >= min(150, 24 * n))


def slow_map(monkeypatch) -> threading.Event:
    """The map is only read when this is set."""
    gate, real = threading.Event(), MT.load_map

    def slow(catalog, cancelled):
        while not gate.is_set() and not cancelled():
            time.sleep(.01)
        if cancelled():
            raise D.LoadCancelled
        return real(catalog, cancelled)
    monkeypatch.setattr(MT, "load_map", slow)
    return gate


def test_a_part_that_waits_for_another_says_so(page, monkeypatch):
    gate = slow_map(monkeypatch)
    p = page()
    p._kind_buttons["map"].click()
    assert "Another part" not in p._map._wait_text.text()
    p._kind_buttons["journal"].click()
    assert "Another part" in p._journal._wait_text.text()
    gate.set()
    wait(lambda: all(v.loading is None for v in p._readers.values()))


def test_a_part_still_read_for_the_save_before_is_said_too(page, monkeypatch):
    gate = slow_map(monkeypatch)
    p = page()
    p._kind_buttons["map"].click()
    p.find_saves()
    wait(lambda: not p._tasks)
    open_one(p, 1)
    p._kind_buttons["people"].click()
    assert "Another part" in p._people._wait_text.text()
    gate.set()
    wait(lambda: all(v.loading is None for v in p._readers.values()))
    p._kind_buttons["journal"].click()
    assert "Another part" not in p._journal._wait_text.text()
    wait(lambda: all(v.loading is None for v in p._readers.values()))


@pytest.mark.parametrize("kind", ["people", "main", "challenges",
                                  "alerts"])
def test_the_tab_key_goes_as_one_reads(page, kind):
    """Also through what was made anew, and not to the scroll bars."""
    from PySide6.QtCore import Qt
    from qfluentwidgets.components.widgets.scroll_bar import ArrowButton
    p = page(alerts=ALERTS)
    part = "people" if kind == "people" else "journal"
    show(p, part)
    v = p._readers[part]
    if part == "journal":
        v.show_tab("alerts")
        wait(lambda: v.loading is None)
        v.show_tab("main" if kind != "main" else "challenges")
        v.show_tab(kind)
    else:
        e = v.edits
        for who in sorted(e.book.people, key=lambda k: any(
                not e.trust(c).why for c in e.cards(k))):
            v.show_person(who)              # the last one can be changed
        wait(lambda: v._boxes[0].number.isVisibleTo(p))
    got, w = [], p._kind_buttons[part]
    for _ in range(3000):
        w = w.nextInFocusChain()
        if w is p._kind_buttons["money"]:
            break
        if w.isVisibleTo(p) and w.focusPolicy() & Qt.FocusPolicy.TabFocus:
            got.append(w)
            assert not isinstance(w, ArrowButton)
    inside = [x for x in got if v.isAncestorOf(x)]
    first = got.index(inside[0])        # after the buttons of the parts
    assert inside == got[first:first + len(inside)]
    at = [got.index(x) for x in {
        "people": lambda: (v.list, v._ties_scroll, v._scroll,
                           v._boxes[0].number),
        "main": lambda: (v._search, v.quests.tree,
                         v.quests._scroll),
        "challenges": lambda: (v._search, v._scroll, v.board.cards[0]),
        "alerts": lambda: (v._search, next(iter(v.alerts.chips.of.values())),
                           v.alerts._scroll),
    }[kind]()]
    assert at == sorted(at)


def test_the_scroll_bars_are_seen_in_the_light_theme(page):
    """The parts stay dark in it."""
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QImage, QRegion
    from PySide6.QtWidgets import QWidget
    from qfluentwidgets import SmoothScrollArea, Theme, setTheme
    p = page()
    for kind in p._readers:
        show(p, kind)
    try:
        for theme in Theme.LIGHT, Theme.DARK:
            setTheme(theme)
            seen = 0
            # "Complete everything" goes by the theme, like the page
            for v in (p._skills, p._map, p._people, p._journal):
                for area in v.findChildren(SmoothScrollArea):
                    bar, seen = area.delegate.vScrollBar, seen + 1
                    for w in (bar.handle, bar.groove.upButton,
                              bar.groove.downButton):
                        w.setOpacity(1)
                        w.resize(9, 30)
                        got = QImage(9, 30, QImage.Format.Format_RGB32)
                        got.fill(Qt.GlobalColor.black)
                        w.render(got, QPoint(), QRegion(),
                                 QWidget.RenderFlag(0))
                        assert max(got.pixelColor(x, y).lightness()
                                   for x in range(9) for y in range(30)) > 90
            assert seen >= 8
    finally:
        setTheme(Theme.AUTO)


def test_another_save_starts_without_spoilers(page):
    p = page()
    show(p, "people")
    p._people.everybody.setChecked(True)
    show(p, "journal")
    p._journal._switch.setChecked(True)
    show(p, "map")
    p.find_saves()
    wait(lambda: not p._tasks)
    open_one(p, 1)
    for kind in ("people", "journal", "map"):
        show(p, kind)
    assert not p._people.everybody.isChecked()
    assert not p._journal._switch.isChecked()


def test_the_page_names_who_and_where(page):
    from PySide6.QtWidgets import QLabel
    p = page(alerts=ALERTS)
    show(p, "journal")
    j = p._journal
    assert p._doc.people is None
    j.show_tab("alerts")
    assert "still being read" in j.alerts.about.text()
    assert not j.alerts.bar.isHidden()

    def words() -> str:
        return "\n".join(x.text() for x in j.alerts.findChildren(QLabel)
                         if x.isVisibleTo(j.alerts))
    wait(j.alerts.bar.isHidden)
    assert "Anna, +5" in words() and "Emil" not in words()
    assert "isn't named, unless" in j.alerts.about.text()
    j._switch.setChecked(True)
    assert "Emil, +5" in words() and "Secret Camp" in words()
    j._switch.setChecked(False)
    assert "Emil" not in words() and "Secret Camp" not in words()
    j._search.setText("anna")
    wait(lambda: j.alerts.much.text() == "1 notification")


def test_the_names_are_read_after_the_rows_are_there(page, monkeypatch):
    """The reader would hold up the page, now and when one comes back."""
    p = page(alerts=ALERTS)
    show(p, "journal")
    j, real, order = p._journal, S.OpenSave.open_names, []
    alerts, row = j.alerts, j.alerts._row
    monkeypatch.setattr(alerts, "_row", lambda *a: (
        order.append("row"), row(*a))[1])

    def names(doc, cancelled):
        order.append("names")
        doc.open_people(cancelled)          # the half of it
        while "go on" not in order:
            if cancelled():
                return None
            time.sleep(.005)
        return real(doc, cancelled)
    monkeypatch.setattr(S.OpenSave, "open_names", names)
    j.show_tab("alerts")
    assert order == ["row"] * len(ALERTS)
    wait(lambda: p._doc.people is not None)
    j.show_tab("main")
    j.show_tab("alerts")
    assert order.count("row") == len(ALERTS)
    j._switch.setChecked(True)              # that can't wait
    j._switch.setChecked(False)
    assert order.count("row") == 3 * len(ALERTS)
    order.append("go on")
    wait(alerts.bar.isHidden)
    assert order.count("row") == 4 * len(ALERTS)
    assert order.count("names") == 1


def change_money(p) -> None:
    p._doc.set("money", "money", 4321)
    p._after_edit()


@pytest.mark.parametrize("fails", [False, True])
def test_a_save_doesnt_wait_for_the_names(page, monkeypatch, fails):
    """They take ten seconds. They are read again afterwards."""
    p = page(alerts=ALERTS)
    show(p, "journal")
    j, real, asked = p._journal, PT.load_people, []

    def slow(catalog, cancelled):
        asked.append(1)
        while len(asked) == 1:              # until it is told to stop
            if cancelled():
                raise D.LoadCancelled
            time.sleep(.01)
        return real(catalog, cancelled)
    monkeypatch.setattr(PT, "load_people", slow)
    if fails:
        def full(_doc):
            raise S.SaveProblem("The disk is full.")
        monkeypatch.setattr(S, "save", full)
    j.show_tab("alerts")
    wait(lambda: asked)
    change_money(p)
    p._save.click()
    assert p._said.text().startswith("Backing up and saving")
    wait(lambda: not p._tasks)
    assert p._said.text().startswith(
        "The disk is full." if fails else "Saved in")
    assert "still being read" in j.alerts.about.text()
    wait(j.alerts.bar.isHidden)
    assert len(asked) == 2 and "isn't named" in j.alerts.about.text()


def test_a_save_says_which_part_it_waits_for(page, monkeypatch):
    gate, said, writes = slow_map(monkeypatch), [], []
    p, real = page(), S.save

    def save(doc):
        writes.append(gate.is_set())
        return real(doc)
    monkeypatch.setattr(S, "save", save)
    say = p._say
    monkeypatch.setattr(p, "_say", lambda text, *a: (
        said.append(text), say(text, *a)))
    p._kind_buttons["map"].click()
    change_money(p)
    p._save.click()
    assert p._said.text().startswith(
        "Waiting for the Map to finish loading, then saving")
    gate.set()
    wait(lambda: not p._tasks)
    assert writes == [True]
    assert [x.split()[0] for x in said if x and "painted" not in x] == [
        "Waiting", "Backing", "Saved"]


def test_a_reader_that_is_gone_doesnt_stop_the_save(page, monkeypatch):
    """Qt deletes it once it has finished, also while Save begins."""
    from shiboken6 import delete

    from cdumm.gui.pages.save_editor_page import SaveEditorPage
    gate = slow_map(monkeypatch)
    p = page()
    p._kind_buttons["map"].click()
    t = p._map.loading
    change_money(p)
    monkeypatch.setattr(p, "_write", lambda text, work, then: (
        gate.set(), t.wait(), p._map._tasks.clear(), delete(t),
        SaveEditorPage._write(p, text, work, then)))
    p._save.click()
    wait(lambda: not p._tasks)
    assert p._said.text().startswith("Saved in")
    p._map.show_map(p._doc, p._catalog)
    wait(lambda: p._map.loading is None)


@pytest.mark.parametrize("fails", [False, True])
def test_closing_while_a_save_waits_for_a_part(page, monkeypatch, fails):
    """The part isn't needed any more, unless CDUMM stays open."""
    gate = slow_map(monkeypatch)
    p = page()
    if fails:
        def full(_doc):
            gate.set()
            raise S.SaveProblem("The disk is full.")
        monkeypatch.setattr(S, "save", full)
    p._kind_buttons["map"].click()
    change_money(p)
    p._save.click()
    assert p.may_close() is not fails
    if fails:
        assert p._said.text() == "The disk is full."
        wait(lambda: p._map.loading is None and p._map._edits is not None)


def test_names_that_cant_be_read_are_said(page, monkeypatch):
    def broken(*_a, **_k):
        raise ValueError("no table")
    monkeypatch.setattr(PT, "load_people", broken)
    p = page(alerts=ALERTS)
    show(p, "journal")
    p._journal.show_tab("alerts")
    wait(p._journal.alerts.bar.isHidden)
    assert "couldn't read the names" in p._journal.alerts.about.text()


# ── real saves ─────────────────────────────────────────────────────────


def test_every_part_of_a_real_save(slot, cat, gate):  # noqa: F811
    doc = S.open_save(slot, cat)
    read_all(doc)
    for a in doc.journal.alerts or ():
        got = A.named(a, doc.names(True))
        # a place that was found is always one of the map's
        assert not a.found or got.text not in ("", A.NO_NAME)
        assert A.named(a, doc.names()).title == a.title

    was, before = body(doc), known(body(doc))
    doc.set(S.MONEY, S.MONEY, 123)
    mine = {it.key for it in doc.bag}
    bought = []
    for key in [k for k in sorted(I.offers(cat).items) if k not in mine][
            ::300]:
        try:
            doc.add(key)
        except S.SaveProblem as e:
            assert "bag is full" in str(e)
            break
        bought.append(key)
    s = doc.skills
    skill = min(s.can_learn(), default=None) if not s.note else None
    if skill is not None:
        s.set_level(skill, s.level(skill) + 1)
    for card in (M.AREAS, M.LORE, SKY):
        if not next(c for c in doc.map.choices() if c.id == card).why:
            doc.map.set(card, True)
    j, e = doc.journal, doc.people
    entries = [k for k in j.book.entries if not j.why_not(know(k))][::20]
    entries = [k for k in entries if not j.why_not(know(k))]
    for k in entries:
        if not j.is_known(k):
            j.set(know(k), True)
    opened = [t for t in j._tiles if not j.why_not(f"{N.OPEN}{t}")][:3]
    for t in opened:
        j.set(f"{N.OPEN}{t}", True)
    trust = next((c for p in e.people() for c in e.cards(p.key)
                  if not e.trust(c).why and e.trust(c).original != 95), None)
    if trust is not None:
        e.set(trust, 95)

    done, _backup = S.save(doc)                 # with its own last check
    read_all(done)
    now = body(done)
    after = known(now)
    assert {**before, **after} == after and not done.changes()
    assert {*entries, *doc.map.learned(doc._edits)} <= after.keys()
    assert {it.key for it in done.bag} == mine | set(bought)
    assert skill is None or done.skills.level(skill) == s.level(skill)
    assert trust is None or done.people.trust(trust).value == 95
    assert all(done.journal.why_not(f"{N.OPEN}{t}") for t in opened)
    old = Counter(x.int("_itemNo") for x in items(was))
    numbers = Counter(x.int("_itemNo") for x in items(now))
    assert not {k for k, n in numbers.items() if n > max(1, old[k])}
    # and what a challenge that goes on counts is as it was, but for what
    # was asked in the Journal, which has the same rule
    running = {k for k, x in (done.map._steps or {}).items() if x == 2}
    for k, steps in done.map.book.counts.items():
        assert not running & set(steps) or (k in after) == (k in before)
