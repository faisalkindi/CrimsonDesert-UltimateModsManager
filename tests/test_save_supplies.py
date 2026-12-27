"""The camp's resources: which of a save can be changed and how far, and that
only their counts are written. On made-up saves, and on real ones with the
game's own tables (skipped without ``CDUMM_TEST_SAVES`` and
``CDUMM_GAME_DIR``; see ``test_save_editor_real``).
"""
from __future__ import annotations

import struct

import pytest

from cdumm.engine import mod_maker_data as D
from cdumm.engine import save_camp as C
from cdumm.engine import save_editor as S
from cdumm.engine import save_file as F
from cdumm.engine import save_supplies as U
from cdumm.engine.mod_maker_data import BadValue
from cdumm.engine.save_everything import Ways, look
from tests import journal_synthetic as Q
from tests import save_editor_synthetic as Y
from tests.test_save_camp import ready
from tests.test_save_editor_real import cat, slot  # noqa: F401 - fixtures
from tests.test_save_journal import make  # noqa: F401 - a fixture
from tests.test_save_storage import no_conditions  # noqa: F401 - a fixture

pytestmark = pytest.mark.save_editor

CHURCH = ("FactionSaveData", [("_given", Y.OBJ, 6, 0)])
TYPES = [*Y.TYPES, *Y.LEVELS, CHURCH]
ROWS = {Y.FUNDS: 1234, Y.FOOD: 50, Y.TIMBER: 60, Y.STONE: 70, Y.WEAPONS: 1,
        Y.POINTS: 5}
FUNDS, FOOD, STONE, POINTS = (
    f"{U.CARD}{k}" for k in (Y.FUNDS, Y.FOOD, Y.STONE, Y.POINTS))


class Catalog(Y.FakeCatalog):
    records = Y.FakeCatalog.records | Y.camp_records()


def stocked(rows=None, *, places=None, level=(40,), more=None, **changed
            ) -> bytes:
    """A save with an open camp. ``changed`` are other counts, or None for no
    such row, by the item after an underscore."""
    rows = {**ROWS, **{int(k[1:]): n for k, n in changed.items()}} \
        if rows is None else dict(rows)
    return Y.save_body(types=TYPES, places=(Y.purse(*(
        (k, n) for k, n in rows.items() if n is not None)),)
        if places is None else places, more=(
            Y.camp(lv0=1), Y.reached(*level), ("FactionSaveData", {
                "_given": [Y.item(Y.FUNDS, 7000 + i, 9) for i in range(4)]}))
        if more is None else more)


@pytest.fixture
def opened(tmp_path, monkeypatch):
    monkeypatch.setattr(S, "app_data_dir", lambda: tmp_path / "cdumm")
    monkeypatch.setattr(S, "game_running", lambda: False)

    def opened(save: bytes | None = None, catalog=None) -> S.OpenSave:
        at = Y.write_slot(tmp_path / "save" / "1" / "slot0",
                          save=stocked() if save is None else save)
        return S.open_save(S.Slot("Slot 0", at), catalog or Catalog())
    return opened


def values(doc: S.OpenSave) -> dict[str, int]:
    return {card: s.value for card, s in doc.stock.items()}


def texts(doc: S.OpenSave) -> list[str]:
    return [c.text for c in doc.changes()]


def differ(a: S.OpenSave, b: S.OpenSave) -> list[str]:
    """The fields that are different."""
    return [at[-1] for at in F.differences(a._body, b._body, set(), set())]


# ── what is written ────────────────────────────────────────────────────


def test_each_is_offered_by_its_own_name(opened):
    doc = opened()
    assert [(s.label, s.value, s.lo, s.hi) for s in doc.stock.values()] == [
        ("Camp Funds", 1234, 1, U.MOST), ("Camp Food", 50, 1, U.MOST),
        ("Camp Timber", 60, 1, U.MOST), ("Camp Stone", 70, 1, U.MOST),
        ("Camp Weapons", 1, 1, U.MOST), ("Greymane Contribution", 5, 1, 40)]
    assert not doc.stock_note and not doc.stock_missing
    assert not doc.stock_full and not doc.changes()


@pytest.mark.parametrize("key", list(ROWS))
def test_only_the_count_is_written(opened, key):
    doc = opened()
    card = f"{U.CARD}{key}"
    doc.set(card, S.COUNT, 33)
    done, _backup = S.save(doc)
    assert differ(doc, done) == ["_stackCount"]
    assert len(F.decode(done._raw)) == len(F.decode(doc._raw))
    assert done.stock[card].value == 33 and not done.changes()
    was = F.decode(doc._raw)
    done.set(card, S.COUNT, ROWS[key])
    assert F.decode(S.save(done)[0]._raw) == was


def test_fill_all(opened):
    doc = opened(stocked(_12=20_000_000))
    doc.set(S.MONEY, S.MONEY, 5)
    before = doc.changes_now()
    doc.fill_stock()
    full = {**{f"{U.CARD}{k}": U.MOST for k in U.RESOURCES}, POINTS: 40,
            FOOD: 20_000_000}               # that isn't lowered
    assert values(doc) == full and doc.stock_full
    now = doc.changes_now()
    doc.fill_stock()
    assert doc.changes_now() == now
    assert "Camp Funds: 1,234 \u2192 10,000,000" in texts(doc)
    assert len(texts(doc)) == 6             # the money, and all but the food
    doc.bring_back(before)
    assert len(texts(doc)) == 1 and not doc.stock_full
    doc.take_over(now)
    done, _backup = S.save(doc)
    assert differ(doc, done) == ["_stackCount"] * 6
    assert values(done) == full


def test_undo_discard_and_a_twin(opened):
    doc = opened()
    doc.set(FUNDS, S.COUNT, 7)
    doc.set(STONE, S.COUNT, 8)
    twin = doc.twin()
    assert values(twin) == values(doc)
    twin.fill_stock()
    assert values(doc)[FUNDS] == 7
    doc.undo(next(c.id for c in doc.changes() if c.card == FUNDS))
    assert texts(doc) == ["Camp Stone: 70 \u2192 8"]
    kept = doc.discard()
    assert not doc.changes() and values(doc)[STONE] == 70
    doc.bring_back(kept)
    doc.set(STONE, S.COUNT, 70)             # as it was: no change
    assert not doc.changes()


@pytest.mark.parametrize("card, value", [
    (FUNDS, 0), (FUNDS, -1), (FUNDS, U.MOST + 1), (POINTS, 41), (POINTS, 0)])
def test_what_isnt_taken(opened, card, value):
    doc = opened()
    doc.set(card, S.COUNT, 6)
    with pytest.raises(BadValue):
        doc.set(card, S.COUNT, value)
    with pytest.raises(BadValue):
        doc.set_text(card, S.COUNT, "a lot")
    assert values(doc)[card] == 6


def test_more_than_the_limit_can_only_go_down(opened):
    doc = opened(stocked(_11=U.MOST + 5))
    doc.set(FUNDS, S.COUNT, U.MOST)
    doc.set(FUNDS, S.COUNT, U.MOST + 5)
    with pytest.raises(BadValue):
        doc.set(FUNDS, S.COUNT, U.MOST + 6)


# ── what is left alone ─────────────────────────────────────────────────


NO_CAMP = (Y.camp(lv0=0), Y.reached(3))


@pytest.mark.parametrize("save, why", [
    (lambda: stocked({}), U.EMPTY),
    (lambda: stocked({1: 5, Y.POINTS: 5}), U.EMPTY),
    (lambda: stocked({}, more=NO_CAMP), U.CLOSED),
    (lambda: stocked({}, more=(Y.reached(3),)), U.CLOSED),
    (lambda: stocked(more=(Y.reached(3),)), U.UNKNOWN),
    (lambda: stocked(more=NO_CAMP), U.UNKNOWN),
    (lambda: stocked(places=()), U.UNKNOWN),
    (lambda: stocked(places=(Y.purse(*ROWS.items()),) * 2), U.UNKNOWN),
    (lambda: stocked(places=(Y.purse(*ROWS.items(), (Y.FOOD, 5)),)),
     U.UNKNOWN)], ids=["no rows", "only points", "no camp",
                       "no camp variables", "no variables", "level off",
                       "no list", "two lists", "one twice"])
def test_a_save_that_is_left_alone(opened, save, why):
    doc = opened(save())
    assert doc.stock_note == why and not doc.stock and not doc.stock_missing
    doc.fill_stock()
    assert not doc.changes()
    with pytest.raises(S.SaveProblem):
        doc.set(FUNDS, S.COUNT, 5)
    doc.set(S.MONEY, S.MONEY, 5)            # the rest works
    S.save(doc)


def test_without_the_games_items(opened, tmp_path):
    opened()
    doc = S.open_save(S.Slot("Slot 0", tmp_path / "save" / "1" / "slot0"))
    assert doc.stock_note == U.NO_GAME and not doc.stock


@pytest.mark.parametrize("n", [None, 0])
def test_one_that_he_has_none_of(opened, n):
    doc = opened(stocked(_13=n))
    assert doc.stock_missing == (("Camp Timber", U.NONE_NOW),)
    assert len(doc.stock) == 5
    doc.fill_stock()
    done, _backup = S.save(doc)
    assert len(differ(doc, done)) == 5
    assert done.stock_missing == doc.stock_missing      # it isn't put in


def test_a_count_below_zero_is_left_alone(opened):
    ((name, why),) = opened(stocked(_13=(1 << 64) - 5)).stock_missing
    assert name == "Camp Timber" and "leaves it alone" in why


def test_contribution_that_is_there_twice(opened):
    doc = opened(stocked(places=(Y.purse(*ROWS.items(), (Y.POINTS, 5)),)))
    assert POINTS not in doc.stock and len(doc.stock) == 5
    assert "leaves it alone" in dict(doc.stock_missing)[
        "Greymane Contribution"]


@pytest.mark.parametrize("field, value", [
    ("_itemPushInventoryContentsType", struct.pack("<12H", 2, *[8] * 11)),
    ("_moneyTypeDefine", {"flag": 0}), ("_applyMaxStackCap", 1),
    ("_categoryInfo", 60001)])
def test_a_game_that_says_something_else(opened, field, value):
    name, internal, r = Catalog.records[Y.FOOD]
    c = Catalog()
    c.records = Catalog.records | {
        Y.FOOD: (name, internal, {**r, field: value})}
    doc = opened(catalog=c)
    ((of, why),) = doc.stock_missing
    assert of == "Camp Food" and "leaves it alone" in why
    assert len(doc.stock) == 5


def test_the_games_own_limit_counts(opened):
    name, internal, r = Catalog.records[Y.FOOD]
    c = Catalog()
    c.records = Catalog.records | {
        Y.FOOD: (name, internal, {**r, "_maxStackCount": 900})}
    assert opened(catalog=c).stock[FOOD].hi == 900


@pytest.mark.parametrize("level, now, most", [
    ((40,), 5, 40), ((40,), 60, 60), ((), 5, 5), ((40, 40), 5, 5),
    ((0,), 5, 5), ((-5,), 5, 5)])
def test_contribution_goes_up_to_the_level(opened, level, now, most):
    s = opened(stocked(_1000658=now, level=level)).stock[POINTS]
    assert (s.lo, s.hi) == (1, most)
    assert ("can't raise this" in s.hint) == (level not in ((40,),))


# ── with the rest of the save ──────────────────────────────────────────


@pytest.fixture
def camped(make, monkeypatch):  # noqa: F811
    """A save with the camp's resources that has all other parts too."""
    monkeypatch.setattr(Q.Catalog, "records",
                        Q.Catalog.records | Y.camp_records())

    def camped() -> S.OpenSave:
        how = ready()
        how["chest"] = (*how["chest"], Y.purse(*ROWS.items()))
        how["more"] = (*how["more"], Y.reached(40))
        return make(types=[*Q.TYPES, *Y.LEVELS], **how)
    return camped


def test_complete_everything_never_fills_them(camped):
    doc = camped()
    assert len(doc.stock) == 6
    got = look(doc.twin(), Ways(plain=True))
    assert got.new and not any(
        card.startswith(U.CARD) for card, _name in got.changes[0])


@pytest.mark.parametrize("change", [
    lambda d: d.set(S.MONEY, S.MONEY, 5), lambda d: d.set(FUNDS, S.COUNT, 5),
    lambda d: d.set_camp(True)], ids=["money", "stock", "size"])
def test_they_are_no_progress_to_save(camped, change):
    """The save still has to be loaded for what was completed before."""
    doc = camped()
    doc.take_over(look(doc.twin(), Ways(plain=True)).changes)
    assert look(doc.twin(), Ways(plain=True)).unsaved
    done, _backup = S.save(doc)
    assert look(done.twin(), Ways(plain=True)).waiting
    change(done)
    got = look(done.twin(), Ways(plain=True))
    assert got.waiting and not got.unsaved


def test_with_all_the_rest(camped):
    doc = camped()
    doc.set(S.MONEY, S.MONEY, S.MOST_COPPER)
    doc.set_camp(True)
    doc.fill_stock()
    full = values(doc)
    doc.take_over(look(doc.twin(), Ways(plain=True)).changes)
    assert values(doc) == full
    done, _backup = S.save(doc)
    assert values(done) == full and done.storage_size == C.FULL_SIZE
    assert done.stock_full


# ── the real thing ─────────────────────────────────────────────────────


def test_the_games_own_resources(cat):  # noqa: F811
    """They are the whole group of the camp's money, and one job of the
    camp's people never costs more than CDUMM gives."""
    from cdumm.engine.map_tables import _records
    group = {k for k, n in cat.record_names("itemgroupinfo").items()
             if n == "ItemGroup_Camp_Money"}
    got = {e.key: cat.item_fields(e.key, (
        "_itemGroupInfoList", "_categoryInfo"))
        for e in cat.entries(D.ITEMS) if not e.dlc}
    assert {k for k, r in got.items() if group & set(r["_itemGroupInfoList"])
            } == set(U.RESOURCES)
    assert {k for k, r in got.items() if r["_categoryInfo"] == 60008} \
        == set(U.RESOURCES)
    assert all(U._stack(cat, k) > U.MOST for k in U._CATEGORY)
    table = D._peek_table(cat.game_dir, "factionnode", cat._roots, False)
    most = dict.fromkeys(U.RESOURCES, 0)
    for _k, r in _records(table, ["_factionScheduleInfoList"]):
        for job in r["_factionScheduleInfoList"]:
            for x in job["m9"]:
                (key,), (n,) = (struct.unpack_from("<I", x),
                                struct.unpack_from("<q", x, 12))
                if key in most:
                    most[key] = max(most[key], n)
    assert 0 < min(most.values()) and max(most.values()) <= U.MOST


def test_a_real_stock(cat, slot):  # noqa: F811
    doc = S.open_save(slot, cat)
    if doc.stock_note:
        assert doc.stock_note == U.CLOSED and not doc.stock
        pytest.skip(doc.stock_note)
    was, old = F.decode(doc._raw), values(doc)
    changed = [c for c, s in doc.stock.items() if s.value < s.hi]
    doc.fill_stock()
    assert doc.stock_full and len(doc.changes()) == len(changed) >= 5
    done, _backup = S.save(doc)
    assert differ(doc, done) == ["_stackCount"] * len(changed)
    assert values(done) == values(doc)
    for card, n in old.items():
        done.set(card, S.COUNT, n)
    back, _backup = S.save(done)
    assert F.decode(back._raw) == was


def test_a_real_one_with_all_the_rest(cat, slot):  # noqa: F811
    """The resources, the money, the bigger camp and everything else in one
    save."""
    doc = S.open_save(slot, cat)
    if doc.stock_note:
        pytest.skip(doc.stock_note)
    doc.open_map(), doc.open_people(), doc.open_journal()
    doc.set(S.MONEY, S.MONEY, doc.money.hi)
    if not doc.why_not_full():
        doc.set_camp(True)
    doc.fill_stock()
    full = values(doc)
    doc.take_over(look(doc.twin(), Ways(plain=True, cressets=True)).changes)
    done, _backup = S.save(doc)
    assert values(done) == full
