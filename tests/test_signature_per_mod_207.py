"""A JSON patch can count its offsets from a ``signature``: the end of the
first place those bytes are in the file. That holds for that patch alone,
not for the other patches of the file, other mods' or CDUMM's own edits.
"""
from __future__ import annotations

import json

import pytest

from cdumm.engine.apply_engine import (
    aggregate_json_mods_into_synthetic_patches,
)
from cdumm.engine.json_patch_handler import (
    _apply_byte_patches,
    filter_changes_by_tainted_mods,
    own_signature,
)
from tests.test_import_keeps_every_part import PREFAB
from tests.test_inplace_byte_patch_guard import (
    TWEAK,
    _f3_mod,
    _settable_206,
    make_game,
)
from tests.test_inplace_install import _apply as _install
from tests.test_json_mods_aggregation import _mk_db
from tests.test_left_out_by_name_207 import _apply, _good, _served
from tests.test_one_bad_mod_207 import THING, _raw_mod
from tests.test_part_prefab_rows_207 import game  # noqa: F401

DATA = bytes(range(64))
SIG, OTHER = DATA[8:12], DATA[30:34]


def _change(at: int, base: int = 0, new: str = "ff", data: bytes = DATA,
            **more) -> dict:
    """One byte at ``at``, its offset counted from ``base``."""
    return {"offset": at - base, "original": data[at:at + 1].hex(),
            "patched": new, **more}


def _of(mod: int, sig: bytes | str, *changes: dict) -> list[dict]:
    sig = sig if isinstance(sig, str) else sig.hex()
    return own_signature({"signature": sig, "changes": [
        {**c, "_source_mod_id": mod} for c in changes]})


def _made(*changes: dict) -> tuple[bytes, list[dict]]:
    """As Apply does it: mods with a change that doesn't fit go first."""
    skipped: list[dict] = []
    left = filter_changes_by_tainted_mods(
        list(changes), DATA, skipped_out=skipped)
    out = bytearray(DATA)
    _apply_byte_patches(out, left, vanilla_data=DATA, skipped_out=skipped)
    return bytes(out), skipped


def _with(*at: int, new: int = 0xff) -> bytes:
    out = bytearray(DATA)
    for a in at:
        out[a] = new
    return bytes(out)


@pytest.mark.parametrize("turned", [False, True])
def test_each_mod_counts_from_its_own_signature(turned):
    mods = [_of(1, SIG, _change(20, 12)), _of(2, "", _change(5)),
            _of(3, OTHER, _change(40, 34))]
    got, skipped = _made(*[
        c for m in (mods[::-1] if turned else mods) for c in m])
    assert got == _with(20, 5, 40) and not skipped


def test_a_signature_no_offset_counts_from_is_that_mods_only():
    """Some mods carry one their offsets don't count from."""
    got, skipped = _made(*_of(1, SIG, _change(20), _change(25)),
                         *_of(2, SIG, _change(40, 12)),
                         *_of(3, OTHER, _change(50, 34)))
    assert got == _with(20, 25, 40, 50) and not skipped


def test_plain_offsets_past_the_end_when_counted_from_the_signature():
    got, skipped = _made(*_of(1, OTHER, _change(60)))
    assert got == _with(60) and not skipped


@pytest.mark.parametrize("change", [
    {"offset": 35, "patched": "ffff"},
    {"offset": 35, "type": "insert", "bytes": "ffff"},
])
def test_a_change_without_original_bytes_is_not_moved_to_a_guess(change):
    """Past the end when counted from the signature, and nothing says the
    plain offset is the right place."""
    out = bytearray(DATA)
    _apply_byte_patches(out, _of(1, OTHER, change), vanilla_data=DATA)
    assert out == DATA


def test_a_strange_mod_id_in_a_mods_file():
    out = bytearray(DATA)
    _apply_byte_patches(out, own_signature({
        "signature": SIG.hex(),
        "changes": [{**_change(20, 12), "_source_mod_id": [1]}]}))
    assert out == _with(20)


def test_the_check_report_counts_a_lost_signature(
        game):  # noqa: F811
    from cdumm.engine.mod_diagnostics import _verify_json_patch_bytes
    lines: list[str] = []
    _verify_json_patch_bytes({"patches": [
        {"game_file": THING, "signature": "deadbeef",
         "changes": [_change(1, 0, "23", PREFAB)]}]}, game.game.dir, lines)
    assert "1 mismatched" in "\n".join(lines), lines


def test_a_signature_the_file_lacks_leaves_out_that_mod():
    got, skipped = _made(*_of(1, "deadbeef", _change(20), _change(21)),
                         *_of(2, "", _change(5)))
    assert got == _with(5)
    assert [s["_source_mod_id"] for s in skipped] == [1, 1]
    assert "signature" in skipped[0]["reason"]


def test_a_signature_that_is_not_hex_counts_from_the_start():
    got, skipped = _made(*_of(1, "zz", _change(20)),
                         *_of(2, SIG, _change(30, 12)))
    assert got == _with(20, 30) and not skipped


def test_the_later_change_of_one_byte_wins_however_it_is_counted():
    a, b = _change(20, 12, "aa"), _change(20, 0, "bb")
    assert _made(*_of(1, SIG, a), *_of(2, "", b))[0] == _with(20, new=0xbb)
    assert _made(*_of(2, "", b), *_of(1, SIG, a))[0] == _with(20, new=0xaa)


def test_longer_bytes_before_a_signature():
    """One mod makes the file longer before the place another counts from."""
    longer = {"offset": 2, "original": "02", "patched": "020202"}
    got, skipped = _made(*_of(1, "", longer), *_of(2, SIG, _change(20, 12)))
    want = _with(20)
    assert got == want[:2] + b"\x02\x02\x02" + want[3:] and not skipped


def test_two_patches_of_one_mod_each_have_their_own():
    got, skipped = _made(*_of(1, SIG, _change(20, 12)),
                         *_of(1, "", _change(5)),
                         *_of(1, OTHER, _change(40, 34)))
    assert got == _with(20, 5, 40) and not skipped


def test_a_mod_cannot_say_another_signature_is_its_own(tmp_path):
    """The mark is CDUMM's: one in a mod's file means nothing."""
    db = _mk_db(tmp_path, [{"id": 1, "name": "Odd", "data": {"patches": [{
        "game_file": "a.bin", "changes": [
            {**_change(20), "_signature": SIG.hex()}]}]}}])
    synth, _said = aggregate_json_mods_into_synthetic_patches(db)
    (p,) = synth["patches"]
    assert _made(*p["changes"]) == (_with(20), [])


# ── full Applies ────────────────────────────────────────────────────────

def _patch(game, name: str, prio: int, *patches: tuple):  # noqa: F811
    return _raw_mod(game, name, json.dumps({"patches": [
        {"game_file": THING, "changes": [change],
         **({"signature": sig.hex()} if sig else {})}
        for sig, change in patches]}), prio)


@pytest.mark.parametrize("prio", [1, 9])
def test_two_mods_on_one_file(game, prio):  # noqa: F811
    sig = PREFAB[4:12]
    assert PREFAB.find(sig) == 4
    _patch(game, "Signed", prio, (sig, _change(20, 12, "23", PREFAB)))
    _patch(game, "Plain", 5, (b"", _change(1, 0, "23", PREFAB)))
    _good(game)
    assert _apply(game) == []
    want = bytearray(PREFAB)
    want[20] = want[1] = 0x23
    assert _served(game, "thing.prefab") == bytes(want)


def test_a_lost_signature_is_said_and_the_other_mod_is_made(
        game):  # noqa: F811
    _patch(game, "Signed", 1, (b"not in there", _change(20, 0, "23", PREFAB)))
    _patch(game, "Plain", 5, (b"", _change(1, 0, "23", PREFAB)))
    _good(game)
    (msg,) = _apply(game)
    assert "signature" in msg
    want = bytearray(PREFAB)
    want[1] = 0x23
    assert _served(game, "thing.prefab") == bytes(want)


def test_an_import_with_two_patches_of_one_file(game):  # noqa: F811
    game.mod({"mod.json": json.dumps({"name": "Two", "patches": [
        {"game_file": THING, "signature": PREFAB[4:12].hex(),
         "changes": [_change(20, 12, "23", PREFAB)]},
        {"game_file": THING, "changes": [_change(1, 0, "23", PREFAB)]},
    ]})}, "Two", 1)
    _good(game)
    assert _apply(game) == []
    want = bytearray(PREFAB)
    want[20] = want[1] = 0x23
    assert _served(game, "thing.prefab") == bytes(want)


# ── data tables ─────────────────────────────────────────────────────────

@pytest.fixture
def tables(tmp_path, monkeypatch):
    return make_game(tmp_path, monkeypatch)


def _signed(tables, db, sig: bytes, prio: int, file: str = "") -> None:
    """A mod whose patch of the region table has a signature."""
    tables.add_mod(db, "Signed", {"t206": [tables.change("t206", 40, b"\x05")]},
                   priority=prio)
    (p,) = tables.cdmods.glob("Signed*.json")
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["patches"][0]["signature"] = sig.hex()
    if file:
        doc["patches"][0]["game_file"] = file
    p.write_text(json.dumps(doc), encoding="utf-8")


@pytest.mark.parametrize("prio", [1, 9])
def test_another_mods_table_patch_is_still_made(tables, prio):
    db = tables.db()
    _signed(tables, db, tables.bodies["t206"][4][:6], prio)
    tables.add_mod(db, TWEAK, {"t206": [tables.change("t206", 40, b"\x07")]},
                   priority=5)
    db.close()
    errors, said, done = _install(tables)
    assert done and not errors, errors
    assert tables.read_entry("t206")[40] == 0x07
    text = "\n".join(said)
    assert "'Signed'" in text and "R-SIGNATURE" in text
    assert "Region Tweak" not in text


@pytest.mark.parametrize("file", ["", "regioninfo.pabgb"])
@pytest.mark.parametrize("sig", ["there", "gone"])
def test_a_table_edit_does_not_count_from_a_mods_signature(
        tables, sig, file):
    intent, off, new = _settable_206()
    db = tables.db()
    _signed(tables, db, tables.bodies["t206"][4][:6] if sig == "there"
            else b"not in there", 1, file)
    _f3_mod(tables, db, "Region Value", [intent])
    db.close()
    errors, said, done = _install(tables)
    assert done and not errors, errors
    assert tables.read_entry("t206")[off:off + len(new)] == new
    assert "Region Value" not in "\n".join(said)
