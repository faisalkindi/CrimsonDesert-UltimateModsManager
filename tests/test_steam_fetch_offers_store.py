"""What CDUMM's database remembers about the Steam fetch window
(``steam_fetch.offers``)."""
from __future__ import annotations

from cdumm.steam_fetch import offers
from cdumm.storage.database import Database


def _need(mod_id: int, stem: str = "skill") -> dict:
    return {"mod_id": mod_id, "mod_name": f"Mod {mod_id}", "stem": stem,
            "game_file": f"gamedata/{stem}.pabgb", "reason": "R-NOSOURCE",
            "versions": [], "stated": "for game 1.04"}


def _mods(db, *ids: int) -> None:
    db.connection.executemany(
        "INSERT INTO mods (id, name, mod_type) VALUES (?, 'm', 'paz')",
        [(i,) for i in ids])
    db.connection.commit()


def test_a_database_from_before_gets_the_table(tmp_path):
    db = Database(tmp_path / "x.db")
    db.initialize()
    db.connection.execute("DROP TABLE steam_fetch_offers")
    _mods(db, 1)
    db.close()
    db.initialize()
    assert offers.not_offered(db.connection, [_need(1), _need(2)]) == [
        _need(1)]                               # mod 2 isn't installed
    offers.mark_offered(db.connection, [_need(1), _need(2)])
    assert offers.not_offered(db.connection, [_need(1), _need(2)]) == []
    assert offers.open_needs(db.connection) == {}
    db.close()


def test_an_apply_replaces_what_it_said_of_its_own_mods_only(db):
    _mods(db, 1, 2)
    conn = db.connection
    offers.record_apply(conn, [_need(1), _need(1, "vehicleinfo"), _need(2)],
                        {1, 2})
    offers.mark_offered(conn, [_need(1)])
    offers.record_apply(conn, [_need(1, "vehicleinfo")], {1})
    assert offers.open_needs(conn) == {1: [_need(1, "vehicleinfo")],
                                       2: [_need(2)]}
    # refused again later: still answered
    offers.record_apply(conn, [_need(1)], {1})
    assert offers.not_offered(conn, [_need(1), _need(2)]) == [_need(2)]


def test_a_new_card_takes_the_answers_but_not_the_refusals(db):
    _mods(db, 1, 2)
    conn = db.connection
    offers.record_apply(conn, [_need(1), _need(1, "vehicleinfo"),
                               _need(2, "vehicleinfo")], {1, 2})
    offers.mark_offered(conn, [_need(1)])
    offers.carry_offered(conn, 1, 2)
    assert offers.not_offered(
        conn, [_need(2), _need(2, "vehicleinfo")]) == [
            _need(2, "vehicleinfo")]
    assert offers.open_needs(conn)[2] == [_need(2, "vehicleinfo")]


def test_a_removed_mod_takes_its_rows_along(db):
    _mods(db, 1, 2)
    offers.record_apply(db.connection, [_need(1), _need(2)], {1, 2})
    db.connection.execute("DELETE FROM mods WHERE id = 1")
    assert set(offers.open_needs(db.connection)) == {2}
