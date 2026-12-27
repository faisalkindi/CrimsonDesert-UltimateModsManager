"""A JSON byte patch on a game 2.06+ table that proves its own place, and
what becomes of one that doesn't.

* A change whose ``original`` is a whole record (or runs from its key
  through the values it changes) needs no copy of the other game builds:
  no build can read it as another record, field or value
  (``bytepatch_translate._proves_itself``). Weaker changes stay refused.
* The import keeps every file such a mod patches as a ready-patched copy
  too. For a table that copy used to bring the refused changes back as
  raw bytes, and the whole Apply was refused, every other mod with it.

The table is the committed ``regioninfo`` fixture, which every shipped
write policy holds; other builds are made up here through
``_other_layouts`` and ``_unheld_neighbours``.
"""
from __future__ import annotations

import json
import random
import zipfile
from pathlib import Path

import pytest

from cdumm import i18n
from cdumm.engine import bytepatch_translate as T
from cdumm.engine import inplace_install as ip
from cdumm.engine import table_codec_206 as C
from cdumm.engine.snapshot_manager import SnapshotManager
from tests.test_bytepatch_translate import (  # noqa: F401
    _bump,
    _leaves,
    _records,
    _run,
    live,
)
from tests.test_inplace_byte_patch_guard import game  # noqa: F401
from tests.test_inplace_install import _apply


@pytest.fixture(autouse=True)
def _unheld(monkeypatch):
    """Another 2.06+ build CDUMM holds no copy of, with this layout."""
    monkeypatch.setattr(T, "_unheld_neighbours", lambda *_a: ["2.06"])


def _pick(lz, n=1):
    """``n`` records with a 4-byte value whose bytes are their own (not
    the first record: its ordinal is 0): ``[(key, path, off)]``."""
    src = T.SourceTable("x", "regioninfo", lz.table.body, lz.table.header)
    got = []
    for key, _name, _p in _records(lz)[1:]:
        a, size = lz.table.record(key).span
        ls = _leaves(lz, key)
        if ls and T._own_bits(src, a, a + size) >= T.MIN_EVIDENCE_BITS:
            got.append((key, *ls[0]))
        if len(got) == n:
            return got
    raise AssertionError("not enough records")


def _whole(lz, key, off, new, end=None) -> dict:
    """The whole-record change that writes ``new`` at payload ``off``."""
    a, size = lz.table.record(key).span
    o = lz.table.body[a:a + (end or size)]
    at = lz.table.frame.key_size + 4 + off
    p = o[:at] + new + o[at + len(new):]
    return {"offset": a, "original": o.hex(), "patched": p.hex()}


def _value(lz, key, off, width=4) -> bytes:
    at = lz.table.record(key).span[0] + lz.table.frame.key_size + 4 + off
    return lz.table.body[at:at + width]


# ── the proof ────────────────────────────────────────────────────────

def test_a_whole_record_change_needs_no_other_build(live):  # noqa: F811
    (key, path, off), = _pick(live)
    old = _value(live, key, off)
    res = _run(live, [_whole(live, key, off, _bump(old))])
    assert res.translated == 1 and not res.refusals, res.messages("g")
    # one value written, not the record
    assert [(e.key, e.path, e.expected, e.intent.old) for e in res.emitted] \
        == [(key, path, _bump(old), {"$raw": old.hex()})]


def test_the_same_edit_without_its_record_stays_refused(live):  # noqa: F811
    (key, _path, off), = _pick(live)
    old = _value(live, key, off)
    a = live.table.record(key).span[0] + live.table.frame.key_size + 4
    res = _run(live, [{"offset": a + off, "original": old.hex(),
                       "patched": _bump(old).hex()}])
    assert res.translated == 0 and res.counts() == {"R-EVIDENCE": 1}


def test_a_proven_change_doesnt_carry_a_weaker_one(live):  # noqa: F811
    """Another record's proven change stays in, the weak one is refused,
    and a proven change to the weak one's record is left out with it."""
    (k1, _p1, o1), (k2, _p2, o2) = _pick(live, 2)
    a = live.table.record(k1).span[0] + live.table.frame.key_size + 4
    v1, v2 = _value(live, k1, o1), _value(live, k2, o2)
    weak = {"offset": a + o1, "original": v1.hex(), "patched": _bump(v1).hex()}
    res = _run(live, [weak, _whole(live, k2, o2, _bump(v2))])
    assert res.counts() == {"R-EVIDENCE": 1}
    assert [e.key for e in res.emitted] == [k2]
    res = _run(live, [weak, _whole(live, k1, o1, v1[:2] + _bump(v1[2:])),
                      _whole(live, k2, o2, _bump(v2))])
    assert res.counts() == {"R-EVIDENCE": 1, "R-SIBLING": 1}
    assert [e.key for e in res.emitted] == [k2]


@pytest.mark.parametrize("at", [0, 4], ids=["key", "ordinal"])
def test_a_changed_key_or_ordinal_is_refused(live, at):  # noqa: F811
    (key, _path, off), = _pick(live)
    c = _whole(live, key, off, _bump(_value(live, key, off)))
    p = bytearray.fromhex(c["patched"])
    p[at] ^= 1
    c["patched"] = p.hex()
    res = _run(live, [c])
    assert res.translated == 0 and not res.emitted
    res = _run(live, [c], stated="for game 2.07")
    assert res.counts() == {"R-HEADER": 1}


def test_a_changed_count_is_refused(live):  # noqa: F811
    for key in live.table.frame.by_key():
        got = [n for _p, n in C.iter_paths(live.tree(key))
               if n.kind == C.LIST and n.children]
        if got:
            break
    base = live.table.record(key).span[0] + live.table.frame.key_size + 4
    off = got[0].start - base
    c = _whole(live, key, off, _bump(_value(live, key, off)))
    res = _run(live, [c], stated="for game 2.07")
    assert res.counts() == {"R-STRUCT": 1} and not res.emitted


def test_a_change_cut_before_its_value_ends_isnt_proven(live):  # noqa: F811
    (key, _path, off), = _pick(live)
    head = live.table.frame.key_size + 4
    new = _bump(_value(live, key, off))
    cut = _whole(live, key, off, new[:2], end=head + off + 2)
    assert _run(live, [cut]).translated == 0


def _proof(lz, layouts) -> bool:
    (key, _path, off), = _pick(lz)
    c = _whole(lz, key, off, _bump(_value(lz, key, off)))
    src = T.SourceTable("2.07", "regioninfo", lz.table.body, lz.table.header,
                        live=True)
    ch = T._Change(0, c, bytes.fromhex(c["original"]),
                   bytes.fromhex(c["patched"]))
    return T._proves_itself(src, lz, ch, c["offset"], layouts)


def test_a_build_reading_other_fields_there_ends_the_proof(live):  # noqa: F811
    """Another build's layout has to read the same field there."""
    (_key, path, _off), = _pick(live)
    same = [tuple(f) for f in live.table.fields]
    renamed = [("_other" if n == path.split(".")[0].split("[")[0] else n, d)
               for n, d in same]
    assert _proof(live, []) and _proof(live, [same])
    assert not _proof(live, [renamed])
    # a build that reads the record shorter or longer than it is
    assert not _proof(live, [same[:-1]])
    assert not _proof(live, [[*same, ("_new", "u32")]])


def test_bytes_a_build_can_never_hold_dont_end_the_proof():
    """A string whose text isn't text, or one longer than a table can
    hold, is no record of that build, however the record goes on."""
    leaf: list = []
    cs = [("_name", "CString")]
    no_text = (5000).to_bytes(4, "little") + b"\x02\x00\x00\x00rest"
    text = (5000).to_bytes(4, "little") + b"plain words"
    huge = b"\xff\xff\xff\xff" + b"plain words"
    assert T._reads_alike(no_text, cs, leaf)
    assert not T._reads_alike(text, cs, leaf)
    assert T._reads_alike(huge, cs, leaf)
    assert not T._reads_alike(b"\1", [("_n", "u32")], leaf)


def test_a_record_of_common_bytes_isnt_evidence():
    """However long: the same bytes sit in many places."""
    body = bytes(range(64)) * 200 + bytes(4096)
    src = T.SourceTable("x", "regioninfo", body, b"")
    assert T._own_bits(src, len(body) - 2048, len(body)) \
        < T.MIN_EVIDENCE_BITS


def test_the_longest_piece_found_elsewhere():
    """Against trying every length."""
    rng = random.Random(5)
    for _ in range(300):
        body = bytes(rng.choice(b"ab" if rng.random() < .9 else b"cd")
                     for _ in range(rng.randrange(4, 200)))
        a = rng.randrange(len(body) - 2)
        b = rng.randrange(a + 1, len(body) + 1)
        if rng.random() < .5:           # a long run that is there twice
            body += body[a:b] + b"x"
        at = rng.randrange(a, b)
        want = max((n for n in range(1, b - at + 1)
                    if body[at:at + n] in body[:a]
                    or body[at:at + n] in body[b:]), default=1)
        assert T._longest_elsewhere(body, at, a, b) == want


# ── through import and Apply ─────────────────────────────────────────

def _zip(game, tmp_path, table: list[dict], raw: list[dict]):  # noqa: F811
    z = tmp_path / "Town Quests.zip"
    with zipfile.ZipFile(z, "w") as f:
        f.writestr("Town Quests.json", json.dumps({
            "name": "Town Quests", "format": 2, "allow_partial_apply": False,
            "patches": [{"game_file": game.path("t206"), "changes": table},
                        {"game_file": game.path("raw"), "changes": raw}]}))
    return z


def _import(game, tmp_path, table, raw):  # noqa: F811
    from cdumm.engine.import_handler import import_from_zip
    db = game.db()
    res = import_from_zip(_zip(game, tmp_path, table, raw), game.dir, db,
                          SnapshotManager(db), game.cdmods / "deltas")
    assert not res.error, res.error
    rows = {r[0].rsplit(".", 1)[-1] for r in db.connection.execute(
        "SELECT entry_path FROM mod_deltas WHERE mod_id = ?", (res.mod_id,))}
    assert "staticinfobody" in rows      # the ready-patched copy is there
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    return db, res


def test_a_refused_table_change_never_comes_back_as_raw_bytes(
        game, tmp_path):  # noqa: F811
    db, res = _import(game, tmp_path, [game.change("t206", 40, b"\x05")],
                      [game.change("raw", 10, b"ZZ")])
    assert "1 of 1 change(s)" in res.info and "leaves them out" in res.info
    assert "other changes are not affected" in res.info
    game.add_mod(db, "Fine", {"t206": [
        dict(game.change("t206", 40, b"\x07"))]}, priority=2)
    db.connection.execute(
        "UPDATE mods SET name = 'Fine (for game 2.07.02)' WHERE name = 'Fine'")
    db.connection.commit()
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    assert any("Town Quests" in w and "R-EVIDENCE" in w for w in warnings)
    assert game.read_entry("t206")[40] == 0x07       # the other mod's
    assert game.read_entry("raw")[10:12] == b"ZZ"    # its other file


def test_a_whole_record_change_goes_from_import_to_the_game(
        game, live, tmp_path):  # noqa: F811
    (key, _path, off), = _pick(live)
    new = _bump(_value(live, key, off))
    c = _whole(live, key, off, new)
    assert game.bodies["t206"][4] == live.table.body
    db, res = _import(game, tmp_path, [c], [game.change("raw", 10, b"ZZ")])
    assert "All 1 change(s)" in res.info and "can be applied" in res.info
    db.close()
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    body = game.read_entry("t206")
    n = len(c["patched"]) // 2
    assert body[c["offset"]:c["offset"] + n].hex() == c["patched"]
    assert body[:c["offset"]] == live.table.body[:c["offset"]]
    assert body[c["offset"] + n:] == live.table.body[c["offset"] + n:]


def test_a_file_whose_changes_are_all_switched_off_stays_vanilla(
        game, live, tmp_path):  # noqa: F811
    """Its ready-patched copy holds the changes the player turned off."""
    (key, _path, off), = _pick(live)
    c = _whole(live, key, off, _bump(_value(live, key, off)))
    db, res = _import(game, tmp_path, [c], [game.change("raw", 10, b"ZZ")])
    db.connection.execute("UPDATE mods SET disabled_patches = '[1]' "
                          "WHERE id = ?", (res.mod_id,))
    db.connection.commit()
    db.close()
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    assert game.read_entry("t206") != live.table.body
    assert game.read_entry("raw") == game.bodies["raw"][4]


def test_the_guards_still_know_a_raw_table_change():
    """The backstop is untouched: a raw change nobody took is refused."""
    got = ip.byte_patch_refusals(
        [{"game_file": "gamedata/regioninfo.staticinfobody", "changes": [
            {"offset": 1, "original": "00", "patched": "01",
             "_source_mod_id": 1}]}], {1: "M"}, lambda _gf: True)
    assert got and "'M'" in got[0]


def _doc(game, table, raw=()) -> dict:  # noqa: F811
    return {"name": "Town Quests", "format": 2, "patches": [
        {"game_file": game.path(n), "changes": list(c)}
        for n, c in (("t206", table), ("raw", raw)) if c]}


def _fine(game, db) -> None:  # noqa: F811
    game.add_mod(db, "Fine", {"raw": [game.change("raw", 100, b"QQ")]},
                 priority=9)
    _enable(db)


def _enable(db) -> None:
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()


@pytest.mark.parametrize("encoding", ["utf-8", "utf-8-sig"])
def test_a_bare_json_file(game, tmp_path, encoding):  # noqa: F811
    """The import says what works and what doesn't, with or without a byte
    order mark, and the Apply does it."""
    from cdumm.engine.import_handler import import_from_json_patch
    p = tmp_path / "Town Quests.json"
    p.write_text(json.dumps(_doc(
        game, [game.change("t206", 40, b"\x05")],
        [game.change("raw", 10, b"ZZ")])), encoding=encoding)
    db = game.db()
    res = import_from_json_patch(p, game.dir, db, SnapshotManager(db),
                                 game.cdmods / "deltas")
    assert res.info.count("1 of 1 change(s)") == 1
    _fine(game, db)
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    assert any("Town Quests" in w and "R-EVIDENCE" in w for w in warnings)
    assert game.read_entry("t206") == game.bodies["t206"][4]
    assert game.read_entry("raw")[10:12] == b"ZZ"
    assert game.read_entry("raw")[100:102] == b"QQ"


def test_several_presets_say_what_works_too(game, live, tmp_path):  # noqa: F811
    from cdumm.engine.variant_handler import import_multi_variant
    (key, _path, off), = _pick(live)
    docs = [_doc(game, [c]) for c in (
        _whole(live, key, off, _bump(_value(live, key, off))),
        game.change("t206", 40, b"\x05"))]
    presets = []
    for n, d in zip("ab", docs):
        p = tmp_path / f"{n}.json"
        p.write_text(json.dumps(d), encoding="utf-8")
        presets.append((p, d))
    db = game.db()

    def info(*ticked):
        return import_multi_variant(
            presets, tmp_path / "Town.zip", game.dir, game.cdmods / "mods",
            db, initial_selection={presets[i][0] for i in ticked})["info"]

    assert info(0).startswith("All 1 change(s)")
    assert info(1).startswith("1 of 1 change(s)")
    db.close()


@pytest.mark.parametrize("how", ["deleted", "damaged", "no source",
                                 "only its changes"])
def test_a_card_whose_json_is_gone_doesnt_stop_the_others(
        game, tmp_path, how):  # noqa: F811
    db, res = _import(game, tmp_path, [game.change("t206", 40, b"\x05")],
                      [game.change("raw", 10, b"ZZ")])
    src = Path(db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?",
        (res.mod_id,)).fetchone()[0])
    if how == "deleted":
        src.unlink()
    elif how == "damaged":
        src.write_text("{", encoding="utf-8")
    else:
        db.connection.execute("UPDATE mods SET json_source = NULL")
    if how == "only its changes":
        src.unlink()
        db.connection.execute(
            "UPDATE mod_deltas SET json_patches = '{}' WHERE mod_id = ?",
            (res.mod_id,))
    game.add_mod(db, "Fine (for game 2.07.02)", {"t206": [
        game.change("t206", 40, b"\x07")]}, priority=9)
    _enable(db)
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    told = [w for w in warnings if "Import the mod again" in w]
    assert len(told) == 1 and "'Town Quests'" in told[0], warnings
    assert "regioninfo" in told[0] and game.path("raw") not in told[0]
    assert game.read_entry("t206")[40] == 0x07          # the other mod's
    assert game.read_entry("raw")[10:12] == b"ZZ"       # its other file


@pytest.mark.parametrize("table", [False, True])
def test_a_bare_json_mod_whose_file_is_gone_is_named(
        game, tmp_path, table):  # noqa: F811
    """Nothing of it can be applied; that used to pass without a word. A
    card that lost the file's place too, with no copy, stops nothing."""
    from cdumm.engine.import_handler import import_from_json_patch
    p = tmp_path / "Town Quests.json"
    p.write_text(json.dumps(_doc(
        game, [game.change("t206", 40, b"\x05")] if table else (),
        [game.change("raw", 10, b"ZZ")])), encoding="utf-8")
    db = game.db()
    import_from_json_patch(p, game.dir, db, SnapshotManager(db),
                           game.cdmods / "deltas")
    if table:
        game.add_mod(db, "Lost", {"t206": [game.change("t206", 40, b"\x05")]})
        db.connection.execute(
            "UPDATE mods SET json_source = NULL WHERE name = 'Lost'")
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, entry_path) SELECT id, '0008/1.paz', '', "
            "0, 1, ? FROM mods WHERE name = 'Lost'", (game.path("t206"),))
    Path(db.connection.execute(
        "SELECT json_source FROM mods").fetchone()[0]).unlink()
    _fine(game, db)
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    assert [w for w in warnings if "'Town Quests'" in w
            and game.path("raw") in w], warnings
    assert game.read_entry("raw")[10:12] != b"ZZ"
    assert game.read_entry("raw")[100:102] == b"QQ"


def test_the_new_messages_are_translated(
        game, live, tmp_path, monkeypatch):  # noqa: F811
    """What the import and the Apply say, as they say it: no piece of it
    stays English in any language."""
    from cdumm.engine import format3_apply as F
    (key, _path, off), = _pick(live)
    head = {"t": "regioninfo.pabgb"}
    whys = [F._no_translation(gf, head["t"], hs) for gf, hs in (
        ("gamedata/regioninfo.staticinfoheader", set()),
        ("dlc/dlc_01/gamedata/regioninfo.staticinfobody", set()),
        ("gamedata/regioninfo.staticinfobody", {head["t"]}))]
    c = _whole(live, key, off, _bump(_value(live, key, off)))
    a = live.table.record(key).span[0] + live.table.frame.key_size + 4
    v = _value(live, key, off)
    weak = {"offset": a + off, "original": v.hex(), "patched": _bump(v).hex()}
    half = _whole(live, key, off, v[:2] + _bump(v[2:]))
    sib = [r.text for r in _run(live, [weak, half]).refusals
           if r.code == "R-SIBLING"]
    assert len(sib) == 1 and None not in whys
    says = [
        ("All 12 change(s) to the game's data tables (questinfo) can be "
        "applied on game 2.07.03."),
        ("3 of 12 change(s) to the game's data tables (questinfo) can't be "
        "applied on game 2.07.03, so CDUMM leaves them out:"),
        "The mod's other changes are not affected.",
        "- and 2 more reason(s), in the log",
        *(f"- regioninfo: {w}" for w in whys),
        ("- regioninfo: offset 5: changes the count of _list in Rec, which a "
        "value change can't express"),
        *sib,
        ("The stored JSON file of 'M' is missing or can't be read, so its "
        "changes to a.staticinfobody, b.xml were left out. Import the mod "
        "again."),
        ("The stored JSON file of 'M' is missing or can't be read, so none "
        "of its changes were made. Import the mod again.")]
    db, res = _import(game, tmp_path, [c], [])
    db.close()
    says.append(res.info)
    english = ("change", "table", "which", "stored", "reason")
    try:
        for lang, _name in i18n.available_languages():
            i18n.load(lang)
            for text in says:
                got = i18n.localize(text)
                if lang == "en":
                    assert got == text
                else:
                    assert got != text, (lang, text)
                    low = got.replace("Town Quests", "").lower()
                    left = [w for w in english if w in low]
                    if lang in ("ar", "ja", "ko", "ru", "uk", "zh-CN",
                                "zh-TW"):
                        assert not left, (lang, got)
    finally:
        i18n.load("en")
