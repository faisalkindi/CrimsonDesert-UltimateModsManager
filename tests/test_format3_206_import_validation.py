"""Import checks Format 3 intents on pinned 2.06 tables by the 2.06 rules.

On game 2.06 Apply sends a pinned table's "set" intents through
``format3_206``, which reads the 2.04.08 layout. Import used to check
them against the pre-2.04 schema instead, so a field that schema doesn't
know (vehicleinfo: 2 of its 20 settable fields) couldn't be imported
although Apply would write it. On the real 2.06 copy that was 375 of the
654 top-level integer and string fields on the 87 pinned tables; with the
2.06 rules import accepts exactly the 609 Apply writes and refuses the 45
that hold floating-point values, which Apply refuses too.

When the table's bytes aren't the pinned 2.06 ones the old check runs
unchanged.
"""
from __future__ import annotations

import json
import zlib
from pathlib import Path

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_handler import Format3Intent, validate_intents


def validate_format3_target(*a):
    from cdumm.engine.import_handler import validate_format3_target as v
    return v(*a)


import pytest

from tests.test_inplace_byte_patch_guard import (
    FIX206,
    _z,
    make_game,
)


@pytest.fixture
def game(tmp_path, monkeypatch):
    return make_game(tmp_path, monkeypatch)


FIX20408 = Path(__file__).parent / "fixtures" / "vanilla20408"


def _table():
    body = _z(FIX206, "regioninfo.pabgb")
    header = _z(FIX206, "regioninfo.pabgh")
    t, why = F.open_table("regioninfo", body, header)
    assert t is not None, why
    return t, body, header


def _float_field(zero: bool = False) -> Format3Intent:
    """An intent for a decimal-number field of the regioninfo fixture that
    gives the raw bytes it holds as a whole number: the field's first value
    that isn't 0, or, with ``zero``, 0 for the same field."""
    t, body, header = _table()
    for i, f in enumerate(t.schema.fields):
        if f.type_descriptor not in ("u8", "u16", "u32", "u64"):
            continue
        for e in t.frame.entries:
            loc = F._locate(t, body, e, i) if e.key else None
            val = loc and int.from_bytes(
                body[loc[0]:loc[0] + loc[1]], "little")
            if not val:
                continue
            it = Format3Intent("", e.key, f.name, "set", val)
            _changes, refused = F.intents_to_changes_206(
                "regioninfo.pabgb", body, header, [it])
            if refused and "floating-point" in refused[0][1]:
                return (Format3Intent("", e.key, f.name, "set", 0)
                        if zero else it)
            break
    raise AssertionError("no decimal-number field with a value")


def _intents_by_outcome():
    """(an intent only the 2.06 rules accept, one they refuse as a float
    field), both on the regioninfo fixture."""
    t, body, header = _table()
    only_206 = None
    e = next(x for x in t.frame.entries if x.key != 0)
    for i, f in enumerate(t.schema.fields):
        if f.type_descriptor not in ("u8", "u16", "u32", "u64"):
            continue
        loc = F._locate(t, body, e, i)
        if loc is None:
            continue
        val = int.from_bytes(body[loc[0]:loc[0] + loc[1]], "little")
        it = Format3Intent("", e.key, f.name, "set", val)
        changes, _refused = F.intents_to_changes_206(
            "regioninfo.pabgb", body, header, [it])
        if changes and not validate_intents("regioninfo.pabgb",
                                            [it]).supported:
            only_206 = only_206 or it
    assert only_206 is not None
    return only_206, _float_field()


def test_a_field_only_the_206_layout_knows_is_accepted(game):
    only_206, _floaty = _intents_by_outcome()
    v = validate_format3_target("regioninfo.pabgb", [only_206], game.dir)
    assert v.supported == [only_206] and not v.skipped


def test_a_float_field_is_refused_at_import_with_the_206_reason(game):
    _only, floaty = _intents_by_outcome()
    v = validate_format3_target("regioninfo.pabgb", [floaty], game.dir)
    assert not v.supported
    # The reason names the game: the policy whose pins the bytes matched
    # (the test install has no executable to read a build from).
    assert v.skipped[0][1].startswith("game 2.0")
    assert "floating-point" in v.skipped[0][1]


def test_zero_is_accepted_for_a_float_field(game):
    """0 and 0.0 are the same bytes, so there is nothing to mistake."""
    zero = _float_field(zero=True)
    v = validate_format3_target("regioninfo.pabgb", [zero], game.dir)
    assert v.supported == [zero] and not v.skipped


def test_bytes_that_are_not_the_pins_keep_the_old_check(tmp_path,
                                                         monkeypatch):
    """The same table at 2.04.08 bytes: not 2.06, so validate_intents."""
    from cdumm.engine import json_patch_handler as jph
    from tests.test_inplace_install import Game
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    jph._pamt_index_cache.clear()
    old = Game(tmp_path, {
        "b": ("regioninfo", ".staticinfobody", 1, 0x02,
              zlib.decompress((FIX20408 / "regioninfo.pabgb.zlib")
                              .read_bytes())),
        "h": ("regioninfo", ".staticinfoheader", 0, 0x00,
              zlib.decompress((FIX20408 / "regioninfo.pabgh.zlib")
                              .read_bytes()))})
    only_206, floaty = _intents_by_outcome()
    for it in (only_206, floaty):
        got = validate_format3_target("regioninfo.pabgb", [it], old.dir)
        want = validate_intents("regioninfo.pabgb", [it])
        assert ([i is it for i in got.supported], got.skipped) == (
            [i is it for i in want.supported], want.skipped)


def test_a_table_off_the_list_keeps_the_old_check(game):
    it = Format3Intent("", 1, "_whatever", "set", 1)
    got = validate_format3_target("detectdetailinfo.pabgb", [it], game.dir)
    want = validate_intents("detectdetailinfo.pabgb", [it])
    assert (len(got.supported), got.skipped) == (len(want.supported),
                                                 want.skipped)


def test_the_import_accepts_a_206_only_field(game):
    """Through the real Format 3 importer, into the synthetic 2.06 game."""
    from cdumm.engine.import_handler import import_from_natt_format_3
    from cdumm.engine.snapshot_manager import SnapshotManager
    only_206, _floaty = _intents_by_outcome()
    src = game.cdmods / "only206.json"
    src.write_text(json.dumps({
        "modinfo": {"title": "Only 2.06"}, "format": 3, "format_minor": 1,
        "targets": [{"file": "regioninfo.pabgb", "intents": [
            {"key": only_206.key, "field": only_206.field, "op": "set",
             "new": only_206.new}]}]}), encoding="utf-8")
    db = game.db()
    try:
        res = import_from_natt_format_3(
            src, game.dir, db, SnapshotManager(db), game.cdmods / "deltas")
    finally:
        db.close()
    assert res.error is None, res.error
    assert res.mod_id


def test_a_mod_refused_by_the_206_rules_is_not_sent_to_offset_json(game):
    """On 2.06 an offset-based variant can't be installed into a table
    either, so the import error doesn't recommend one."""
    from cdumm.engine.import_handler import import_from_natt_format_3
    from cdumm.engine.snapshot_manager import SnapshotManager
    _only, floaty = _intents_by_outcome()
    src = game.cdmods / "floaty.json"
    src.write_text(json.dumps({
        "modinfo": {"title": "Floaty"}, "format": 3, "format_minor": 1,
        "targets": [{"file": "regioninfo.pabgb", "intents": [
            {"key": floaty.key, "field": floaty.field, "op": "set",
             "new": floaty.new}]}]}), encoding="utf-8")
    db = game.db()
    try:
        res = import_from_natt_format_3(
            src, game.dir, db, SnapshotManager(db), game.cdmods / "deltas")
    finally:
        db.close()
    assert res.error and "can't be made on this game version" in res.error
    assert "offset-based JSON variant of this mod" not in res.error
