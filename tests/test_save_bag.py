"""How many slots the bag has: what may be chosen, what is written, what
counts for new things and for rewards, and the mod that more than 240 need. On
made-up saves, and on real ones with the game's own tables (skipped without
``CDUMM_TEST_SAVES`` and ``CDUMM_GAME_DIR``; see ``test_save_editor_real``).
"""
from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from cdumm.engine import format3_207 as E
from cdumm.engine import mod_maker as M
from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_bag as B
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_items as I
from cdumm.engine import save_storage as R
from cdumm.engine import table_codec_206 as C
from cdumm.engine.format3_handler import parse_format3_mod_targets
from cdumm.engine.save_everything import _progress
from tests import journal_synthetic as Q
from tests import save_editor_synthetic as Y
from tests.test_save_editor_real import (  # noqa: F401 - fixtures
    GAME,
    cat,
    needs_game,
    slot,
)
from tests.test_save_finish import finish, written
from tests.test_save_journal import body, gate, make  # noqa: F401 - fixtures
from tests.test_save_storage import (  # noqa: F401 - a fixture
    FULL,
    MASK,
    no_conditions,
    with_chest,
)

pytestmark = pytest.mark.save_editor

FIELD = "_varyExpandSlotCount"
#: one loose thing further back than the game's own slots go
FAR = [Y.item(Y.GEM, 400, 1, 299)]


def bag_of(b: F.Body) -> F.Obj:
    return next(x for x in b.block("InventorySaveData").list("_inventorylist")
                if x.int("_inventoryKey") == I.BAG)


def changes(doc: S.OpenSave) -> list[str]:
    return [c.text for c in doc.changes()]


def only_the_size(doc: S.OpenSave) -> None:
    """What would be written differs from the save in that one number."""
    got = F.differences(doc._body, written(doc), set(), set())
    assert [at[-1] for at in got] == [FIELD]


# ── what may be chosen ─────────────────────────────────────────────────


def test_bigger_without_a_mod(make):  # noqa: F811
    doc = make()
    assert (doc.bag_size, doc.bag_most, doc.bag_note) == (50, 240, "")
    s = doc.bag_setting()
    assert (s.value, s.original, s.lo, s.hi) == (50, 50, 50, 1000)
    doc.set_bag_size(200)
    assert doc.bag_change and doc.bag_next == 200 and not doc.bag_needs_mod
    assert changes(doc) == ["Bag: 50 \u2192 200 slots"]
    assert doc.bag_setting().value == 200
    only_the_size(doc)
    done, _backup = S.save(doc)
    assert bag_of(body(done)).int(FIELD) == 150
    assert done.bag_size == 200 and not done.changes()
    # it is the save's now, and can't go down again
    assert done.bag_setting().lo == 200
    with pytest.raises(D.BadValue):
        done.set_bag_size(199)
    done.set_bag_size(240)
    assert bag_of(body(S.save(done)[0])).int(FIELD) == 190


@pytest.mark.parametrize("n", [49, 0, -1, 1001, 1460])
def test_never_too_small_or_too_big(make, n):  # noqa: F811
    doc = make()
    with pytest.raises(D.BadValue):
        doc.set_bag_size(n)
    assert not doc.changes()


def test_past_what_the_game_gives(make):  # noqa: F811
    doc = make()
    doc.set_bag_size(500)
    assert doc.bag_needs_mod
    assert changes(doc) == [("Bag: 50 \u2192 500 slots (more than 240 needs a "
                            "mod like Bigger bag)")]
    # what CDUMM puts in only counts on what the game gives by itself
    assert doc._bag_size() == 240
    done, _backup = S.save(doc)
    assert bag_of(body(done)).int(FIELD) == 450
    assert done.bag_size == 500 and done._bag_size() == 240
    assert done.bag_needs_mod and not done.bag_change
    done.set_bag_size(B.MOST)
    done = S.save(done)[0]
    assert done.bag_size == 1000
    with pytest.raises(S.SaveProblem, match="stops at 1,000"):
        done.bag_setting()


def test_nothing_stands_past_the_end(make):  # noqa: F811
    doc = make(counter_items=FAR)
    assert doc.bag_past == 1
    s = doc.bag_setting()
    assert (s.value, s.original, s.lo) == (300, 50, 300)
    with pytest.raises(D.BadValue):
        doc.set_bag_size(240)               # that thing would be past it
    doc.set_bag_size(300)
    doc.set_bag_size(50)                    # as it was is always right
    assert not doc.changes()


def test_a_move_doesnt_free_the_last_slot(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=[
        *FULL[:-1], Y.item(Y.GEM, 400, 1, 299)])
    far = doc.in_slot(299)
    doc.move(far)
    assert doc.bag_past == 0 and doc.bag_setting().lo == 300


def test_a_save_that_isnt_known(make, monkeypatch):  # noqa: F811
    doc = make()
    monkeypatch.setattr(I, "bag_room", lambda _c: None)
    assert "doesn't know" in doc.bag_note and not doc.bag_needs_mod
    for do in (doc.bag_setting, lambda: doc.set_bag_size(60)):
        with pytest.raises(S.SaveProblem, match="doesn't know"):
            do()


def test_not_without_the_games_tables(make):  # noqa: F811
    doc = S.open_save(make().slot, None)
    assert "couldn't read" in doc.bag_note
    with pytest.raises(S.SaveProblem, match="couldn't read"):
        doc.set_bag_size(60)


# ── what is put in ─────────────────────────────────────────────────────


def test_new_things_fit_in_the_bigger_bag(make):  # noqa: F811
    doc = make(counter_items=FULL)
    with pytest.raises(S.SaveProblem, match="first 50 slots"):
        doc.add(Y.AXE)
    doc.set_bag_size(60)
    card = doc.add(Y.AXE)
    assert doc.slot_of(card) == 50
    # it can't lose the slot it is in
    (size, _new) = doc.changes()
    with pytest.raises(S.SaveProblem, match="Take that back first"):
        doc.undo(size.id)
    with pytest.raises(S.SaveProblem, match="Take that back first"):
        doc.set_bag_size(50)
    assert doc.bag_next == 60 and doc.bag_setting().lo == 51
    done, _backup = S.save(doc)
    assert max(x.int("_slotNo") for x in bag_of(body(done)).list("_itemList")
               ) == 50
    doc = make(counter_items=FULL)
    doc.set_bag_size(60)
    doc.undo(doc.add(Y.AXE) + f"|{S.ADDED}")
    doc.undo(doc.changes()[0].id)
    assert not doc.changes()


def test_never_past_what_the_game_gives(make):  # noqa: F811
    doc = make(counter_items=[Y.item(Y.GEM, 200 + i, 1, i)
                              for i in range(14, 240)])
    doc.set_bag_size(600)
    with pytest.raises(S.SaveProblem, match="first 240 slots"):
        doc.add(Y.AXE)


def test_discard_and_bring_back(make):  # noqa: F811
    doc = make()
    doc.set_bag_size(120)
    was = doc.discard()
    assert doc.bag_next == 50
    doc.bring_back(was)
    assert doc.bag_next == 120 and doc.twin().bag_next == 120


def test_rewards_fit_in_it(make):  # noqa: F811
    doc = make(counter_items=FULL)
    assert doc._bag_for_quests().room == 0
    assert "needs 1 free slot" in doc.journal.work.why_finish(Q.CAMP)
    doc.set_bag_size(80)
    assert doc._bag_for_quests().room == 30
    # what the save has without the changes is still full
    assert doc._bag_for_quests(True).room == 0
    assert not doc.journal.work.why_finish(Q.CAMP)
    doc.journal.set(finish(Q.CAMP), True)
    assert not doc.journal.problem()
    # without the slots its reward would be lost, so they stay
    size = next(c for c in doc.changes() if c.card == B.CARD)
    with pytest.raises(S.SaveProblem, match="need the bigger bag"):
        doc.undo(size.id)
    assert doc.bag_next == 80
    doc.undo(next(c for c in doc.changes() if c.card != B.CARD).id)
    doc.undo(size.id)
    assert not doc.changes()


def test_rewards_know_that_only_the_first_slots_count(make):  # noqa: F811
    """In a bag just made bigger nothing stands past slot 240 yet."""
    doc = make(counter_items=[Y.item(Y.GEM, 400 + i, 1, 14 + i)
                              for i in range(226)])
    doc.set_bag_size(240)
    bag = doc._bag_for_quests()
    assert (bag.room, bag.first) == (0, 0)
    assert "CDUMM only counts" not in doc.journal.work.why_finish(Q.CAMP)
    doc.set_bag_size(700)
    for d in (doc, S.save(doc)[0]):
        d.open_journal()
        bag = d._bag_for_quests()
        assert (bag.room, bag.first) == (0, 240)
        assert "CDUMM only counts the first 240 slots" in \
            d.journal.work.why_finish(Q.CAMP)
        assert d.journal.look_ahead().first == 240
        assert d.journal.space().first == 240


def test_the_size_isnt_progress(make):  # noqa: F811
    doc = make()
    doc.set_bag_size(80)
    assert not _progress(doc.changes_now())


def test_with_a_move_to_the_storage(make):  # noqa: F811
    doc = make(**with_chest(MASK), counter_items=FULL)
    doc.set_bag_size(100)
    card = next(it.id for it in doc.bag if not doc.why_not_move(it.id))
    doc.move(card)
    done, _backup = S.save(doc)
    assert done.bag_size == 100 and len(done.storage) == 2


# ── the mod ────────────────────────────────────────────────────────────


def test_the_mod_stays_below_every_places_end():
    assert B.MOST < R.HARD_END
    (target,) = B.mod()["targets"]
    assert target["file"] == "inventory.pabgb"
    assert target["intents"] == [{
        "entry": "Character", "key": I.BAG, "op": "set",
        "field": "_maxSlotCount", "new": 1000}]


@needs_game
def test_the_mod_on_the_games_tables(tmp_path):
    """It changes that one number, in the base table and in the DLC's copy."""
    from cdumm.engine.table_lazy_206 import open_lazy
    path = tmp_path / "bag.field.json"
    path.write_text(json.dumps(B.mod()), encoding="utf-8")
    [(target, intents)] = parse_format3_mod_targets(path)
    body_, header = D._table_bytes("inventory", GAME, GAME, {})
    lz, why = open_lazy("inventory", body_, header)[:2]
    assert lz is not None, why
    copies = D._open_dlc(GAME, "inventory", lz, header)
    val, got = E.dry_run(
        target, body_, header, intents,
        dlc_keys=lambda: {r.key for d, _h in copies for r in d.table.records},
        dlc_copies=lambda: [(d.dlc, d.table.body, h) for d, h in copies])
    assert len(val.supported) == 1 and not val.skipped and not got.refused
    tables = [(lz.table, got.new_body, got.new_header or header)]
    for d, h in copies:
        refused: list = []
        fresh = replace(d, names={})
        b, head, *_rest = E.replay_on(fresh, got.ops, "",
                                      refused_out=refused)
        assert not refused
        if d.table.has(I.BAG):
            tables.append((D._open_dlc(GAME, "inventory", lz, header)[
                copies.index((d, h))][0].table, b, head or h))
    names = [n for n, _d in lz.table.fields]
    for old, new_body, new_header in tables:
        new = C.frame_table(new_body, new_header, old.fields,
                            old.frame.key_size, table="inventory")
        assert [r.key for r in new.records] == [r.key for r in old.records]
        other = []
        for r in old.records:
            for i, name in enumerate(names):
                a, b = (C.to_py(t.vanilla_field(t.record(r.key), i))
                        for t in (old, new))
                if a != b:
                    other.append((r.key, name, a, b))
        assert other == [(I.BAG, "_maxSlotCount", 240, 1000)]
        assert sum(x != y for x, y in zip(old.body, new_body, strict=True)
                   ) <= 2


def _db(path: Path):
    from cdumm.storage.database import Database
    db = Database(path)
    db.initialize()
    return db


@needs_game
def test_the_mod_goes_in_the_list_once(tmp_path, monkeypatch):
    from cdumm.engine import json_patch_handler as J
    from cdumm.engine import v2_to_format3
    # as in test_mod_maker_game: without the index cache in the game folder
    seen = dict(zip(("inventory.pabgb", "inventory.pabgh"),
                    D._table_bytes("inventory", GAME, GAME, {}), strict=True))
    monkeypatch.setattr(v2_to_format3, "_load_vanilla_table",
                        lambda _g, name: seen[name])
    entry = MagicMock(paz_file=str(GAME / "0008" / "0.paz"), offset=100,
                      comp_size=50, path="inventory.pabgb")
    monkeypatch.setattr(J, "_find_pamt_entry", lambda _n, _g: entry)
    monkeypatch.setattr(M, "install_blocker", lambda _g: None)
    db, deltas = _db(tmp_path / "t.db"), tmp_path / "CDMods" / "deltas"

    def add():
        return B.make_mod(GAME, db=db, snapshot=MagicMock(),
                          deltas_dir=deltas)

    def mods():
        return db.connection.execute(
            "SELECT name, author, enabled FROM mods").fetchall()
    try:
        assert B.find_mod(db) is None
        assert add() == B.BagMod("Bigger bag", False, True)
        assert mods() == [("Bigger bag", "CDUMM Save Editor", 0)]
        assert add() == B.BagMod("Bigger bag", False)
        # another name for it changes nothing, and it says when it is on
        db.connection.execute("UPDATE mods SET name = 'Mine', enabled = 1")
        assert add() == B.BagMod("Mine", True) and len(mods()) == 1
        # one with that name that does something else isn't it
        file, = db.connection.execute(
            "SELECT json_source FROM mods").fetchone()
        other = json.loads(Path(file).read_text(encoding="utf-8"))
        other["targets"][0]["intents"][0]["new"] = 300
        Path(file).write_text(json.dumps(other), encoding="utf-8")
        db.connection.execute("UPDATE mods SET name = 'Bigger bag'")
        assert B.find_mod(db) is None
    finally:
        db.connection.close()


def test_no_mod_where_none_can_be_installed(tmp_path, monkeypatch):
    monkeypatch.setattr(M, "install_blocker", lambda _g: "no")
    with pytest.raises(D.MakerError, match="on a Mac"):
        B.make_mod(tmp_path, db=None, snapshot=None, deltas_dir=tmp_path)


def test_a_mod_that_isnt_taken_says_so(tmp_path, monkeypatch):
    from cdumm.engine import format3_builder as X
    monkeypatch.setattr(M, "install_blocker", lambda _g: None)
    monkeypatch.setattr(X, "import_format3_mod", lambda *_a, **_k: MagicMock(
        error="a table differs", mod_id=None))
    db = _db(tmp_path / "t.db")
    try:
        with pytest.raises(D.MakerError, match="stays as it was"):
            B.make_mod(tmp_path, db=db, snapshot=None, deltas_dir=tmp_path)
    finally:
        db.connection.close()


# ── real saves ─────────────────────────────────────────────────────────


@needs_game
def test_the_size_in_a_real_save(cat, slot):  # noqa: F811
    doc = S.open_save(slot, cat)
    assert doc.bag_most == 240 and not doc.bag_note
    assert 50 <= doc.bag_size <= 1000
    s, things = doc.bag_setting(), [it.key for it in doc.bag]
    assert s.lo > max(doc.slot_of(it.id) for it in doc.bag)
    for n in dict.fromkeys((max(s.lo, 240), 1000)):
        doc = S.open_save(slot, cat)
        if n == doc.bag_size:
            continue
        doc.set_bag_size(n)
        only_the_size(doc)
        done, _backup = S.save(doc)
        assert bag_of(body(done)).int(FIELD) == n - 50
        assert [it.key for it in done.bag] == things
        assert done._bag_size() == min(n, 240)


def test_the_made_up_catalog_has_the_games_numbers():
    assert I.bag_room(Q.Catalog()) == (50, 240)


def test_the_games_table_is_read_once_for_a_place():
    """The page asks for the bag's size at every click, once per item."""
    class Counting(Q.Catalog):
        reads = 0
        broken = True

        def other_fields(self, stem, key, names):
            self.reads += 1
            return None if self.broken else \
                super().other_fields(stem, key, names)

    game = Counting()
    assert I.bag_room(game) is None and I.bag_room(game) is None
    assert game.reads == 2               # a failure isn't kept
    game.broken = False
    assert {I.bag_room(game) for _ in range(50)} == {(50, 240)}
    assert game.reads == 3
    assert I.bag_room(Q.Catalog()) == (50, 240)     # each game its own
