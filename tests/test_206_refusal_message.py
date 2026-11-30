"""When game 2.06 refuses every Format 3 intent, Apply says so (#458).

The Apply used to end in APPLY_SILENT_FAILURE, whose "Most likely cause"
blames a game update and sends the user to Fix Everything, which can't
help: the intents were refused because CDUMM can't make those changes on
game 2.06 yet. The warning now says that, with the reasons.
"""
from __future__ import annotations

import pytest

from cdumm.engine.format3_apply import _expand_206
from cdumm.engine.format3_handler import Format3Intent
from tests.test_inplace_byte_patch_guard import (
    FIX206,
    _f3_mod,
    _settable_206,
    _z,
    make_game,
)
from tests.test_inplace_install import _apply


@pytest.fixture
def game(tmp_path, monkeypatch):
    return make_game(tmp_path, monkeypatch)


REFUSED = [{"mod_id": 3, "mod_name": "Bigger Regions",
            "target": "regioninfo.pabgb", "refused": 2, "intents": 2,
            "written": 0,
            "reasons": ["a.b: op 'clone_record' isn't supported on game 2.06",
                        "c.d: 70000 doesn't fit in the field's 2 bytes"]}]


BIGGER = {"mod_id": 3, "mod_name": "Bigger Regions", "change_count": 2,
          "targets": ["regioninfo.pabgb"], "is_format3": True}


def test_the_message_names_the_mod_the_table_and_every_reason():
    from cdumm.engine.apply_engine import _build_206_format3_message
    msg = _build_206_format3_message([BIGGER], [BIGGER], REFUSED)
    assert "can't make those changes on game 2.06 yet" in msg
    assert "'Bigger Regions' on regioninfo.pabgb: 2 of 2" in msg
    for why in REFUSED[0]["reasons"]:
        assert why in msg
    assert "Most likely cause" not in msg
    assert "game was updated" not in msg


def test_other_mods_that_came_to_nothing_keep_their_message():
    from cdumm.engine.apply_engine import (
        _build_206_format3_message,
        _build_silent_apply_failure_message,
    )
    other = {"mod_id": 4, "mod_name": "Old Offsets", "change_count": 5,
             "targets": ["gamedata/x.bin"]}
    msg = _build_206_format3_message([BIGGER], [BIGGER, other], REFUSED)
    assert msg.endswith(_build_silent_apply_failure_message([other]))
    assert "'Bigger Regions' targets" not in msg


def test_a_mod_none_of_whose_changes_reached_the_206_writer_is_named():
    """A Format 3 mod on a 2.06 table whose intents validation dropped
    has no entry in what format3_206 refused; it is named by its
    targets, next to a mod that has reasons."""
    from cdumm.engine.apply_engine import _build_206_format3_message
    dropped = {"mod_id": 7, "mod_name": "Typo Mod", "change_count": 1,
               "targets": ["wantedinfo.pabgb"], "is_format3": True}
    msg = _build_206_format3_message([BIGGER, dropped], [BIGGER, dropped],
                                     REFUSED)
    assert msg.startswith("2 Format 3 mod(s) change game 2.06 data tables")
    assert "'Bigger Regions' on regioninfo.pabgb: 2 of 2" in msg
    assert "'Typo Mod' targets wantedinfo.pabgb" in msg
    assert "game was updated" not in msg


def test_the_206_expansion_reports_what_it_refused():
    out: list[dict] = []
    n = _expand_206(
        "regioninfo.pabgb",
        [Format3Intent("", 1, "_nope", "set", 1)],
        (_z(FIX206, "regioninfo.pabgb"), _z(FIX206, "regioninfo.pabgh")),
        5, "M", {}, None, None, out)
    assert n == 0
    assert [(r["mod_id"], r["mod_name"], r["refused"], r["intents"],
             r["written"]) for r in out] == [(5, "M", 1, 1, 0)]
    assert "_nope" in out[0]["reasons"][0]


def test_apply_says_206_not_game_update_when_every_intent_is_refused(game):
    intent, _off, _new = _settable_206()
    db = game.db()
    _f3_mod(game, db, "Region Clone", [
        {"op": "clone_record", "source_key": intent["key"],
         "new_key": 999999, "new_name": "Copy"},
        dict(intent, new=2 ** 20)])
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    assert any("can't make those changes on game 2.06 yet" in w
               and "Region Clone" in w for w in warnings), warnings
    assert not any("Most likely cause" in w for w in warnings), warnings
    assert game.hashes() == game.pristine
