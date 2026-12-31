"""What may reach a table, or any entry, on the in-place route (#458).

Every data table moved on game 2.06, so a byte offset written for an
older game lands on other bytes there. On the in-place route the only
changes a 2.06 table takes are the ones ``format3_206`` produced. A
mod's JSON byte patch on a listed 2.06 table body is translated into
Format 3 field edits first (``bytepatch_translate``); any other change
to one refuses the whole Apply before a byte is written. On any entry, a change the byte patcher can't check against ``original``
bytes (an insert, or a replace without ``original``) is refused too.

The synthetic game is ``test_inplace_install``'s, plus a 2.06 table pair
(the pinned ``regioninfo`` fixture) and a 2.04.08 table pair, each with
its header.
"""
from __future__ import annotations

import json
import zlib
from pathlib import Path

import pytest

from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine import format3_206 as F
from cdumm.engine import inplace_install as ip
from cdumm.engine.format3_handler import Format3Intent
from tests.test_inplace_install import Game, _apply

FIX206 = Path(__file__).parent / "fixtures" / "vanilla_b26949954"
FIX20408 = Path(__file__).parent / "fixtures" / "vanilla20408"


def _z(folder: Path, name: str) -> bytes:
    return zlib.decompress((folder / f"{name}.zlib").read_bytes())


def _extra() -> dict:
    return {
        # name -> (stem, ext, paz_index, byte2, body)
        "t206": ("regioninfo", ".staticinfobody", 1, 0x02,
                 _z(FIX206, "regioninfo.pabgb")),
        "t206h": ("regioninfo", ".staticinfoheader", 0, 0x00,
                  _z(FIX206, "regioninfo.pabgh")),
        "t204": ("houseinfo", ".staticinfobody", 1, 0x02,
                 _z(FIX20408, "houseinfo.pabgb")),
        "t204h": ("houseinfo", ".staticinfoheader", 0, 0x00,
                  _z(FIX20408, "houseinfo.pabgh")),
    }


def make_game(tmp_path, monkeypatch):
    """The synthetic signed game with the 2.06 tables in it. A plain
    function, so other test files can build their own ``game`` fixture
    from it without importing this one."""
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    from cdumm.engine import json_patch_handler as jph
    jph._pamt_index_cache.clear()
    return Game(tmp_path, _extra())


@pytest.fixture
def game(tmp_path, monkeypatch):
    return make_game(tmp_path, monkeypatch)


def _f3_mod(game: Game, db, name: str, intents: list[dict]) -> int:
    src = game.cdmods / f"{name}.json"
    src.write_text(json.dumps({
        "modinfo": {"title": name}, "format": 3, "format_minor": 1,
        "targets": [{"file": "regioninfo.pabgb", "intents": intents}]}),
        encoding="utf-8")
    cur = db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, json_source) "
        "VALUES (?, 'paz', 1, 1, ?)", (name, str(src)))
    db.connection.commit()
    return cur.lastrowid



def _settable_206() -> tuple[dict, int, bytes]:
    """One set intent format3_206 writes on the regioninfo fixture, the
    body offset it writes at and the bytes it writes."""
    body = _z(FIX206, "regioninfo.pabgb")
    header = _z(FIX206, "regioninfo.pabgh")
    t, why = F.open_table("regioninfo", body, header)
    assert t is not None, why
    for e in t.frame.entries[:5]:
        for i, f in enumerate(t.schema.fields):
            if f.type_descriptor != "u8":
                continue
            loc = F._locate(t, body, e, i)
            new = (body[loc[0]] + 1) % 256
            intent = {"key": e.key, "field": f.name, "op": "set", "new": new}
            changes, _r = F.intents_to_changes_206(
                "regioninfo.pabgb", body, header,
                [Format3Intent("", e.key, f.name, "set", new)])
            if changes:
                c = changes[0]
                return intent, c["offset"], bytes.fromhex(c["patched"])
    raise AssertionError("no settable u8 on the fixture")


def _unchanged(game: Game) -> None:
    assert game.hashes() == game.pristine
    assert not (game.cdmods / "inplace" / "journal.json").exists()


def test_the_fixture_headers_read_as_what_they_are():
    from cdumm.semantic.record_header import looks_key_ordinal
    assert looks_key_ordinal(_z(FIX206, "regioninfo.pabgh"))
    assert not looks_key_ordinal(_z(FIX20408, "houseinfo.pabgh"))


# ── a JSON byte patch on a 2.06 table ────────────────────────────────

#: One byte is too little evidence of the game version a patch was made
#: for (it could sit there by chance); a mod naming the installed game's
#: version is read as made for it. The fixture is game 2.07.02's table.
TWEAK = "Old Region Tweak (for game 2.07.02)"


def test_a_checked_byte_patch_on_a_206_table_becomes_a_field_edit(game):
    """The patch's ``original`` bytes are the installed table's and the
    mod names that game version, so the translator reads it as a change
    to one field and the Format 3 engine writes that field: the same byte
    lands, through the 2.06 writer."""
    db = game.db()
    game.add_mod(db, TWEAK,
                 {"t206": [game.change("t206", 40, b"\x05")]})
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    assert not [w for w in warnings if "Old Region Tweak" in w], warnings
    assert game.read_entry("t206")[40] == 0x05


def test_a_byte_patch_the_translator_leaves_behind_is_refused(
        game, monkeypatch):
    """The backstop: a raw change left on a 2.06 table (here: nothing is
    taken for translation) refuses the Apply before the byte patcher
    runs; the text below is the first check's (``byte_patch_refusals``),
    not the last one's."""
    from cdumm.engine import format3_apply as fa
    from cdumm.engine import json_patch_handler as jph

    def patcher_ran(*_a, **_k):
        raise AssertionError("the byte patcher ran")
    monkeypatch.setattr(jph, "_apply_byte_patches", patcher_ran)
    monkeypatch.setattr(fa, "_take_byte_patches_206", lambda *_a: {})
    db = game.db()
    game.add_mod(db, "Old Region Tweak",
                 {"t206": [game.change("t206", 40, b"\x05")]})
    db.close()
    errors, _w, done = _apply(game)
    assert not done and len(errors) == 1, errors
    assert "These mods patch bytes CDUMM can't check" in errors[0]
    assert ("'Old Region Tweak' patches 1 byte offset in "
            "gamedata/regioninfo.staticinfobody") in errors[0]
    assert ip.TABLE_206_WHY in errors[0]
    assert "no game file was changed" in errors[0]
    _unchanged(game)


def test_a_byte_patch_on_a_206_table_header_is_left_out(game):
    """CDUMM can't express it, so it is named and never written; it
    doesn't stop the other mods, and the mod's own changes to that
    table's records stay out with it."""
    db = game.db()
    game.add_mod(db, "Fine", {"raw": [game.change("raw", 10, b"ZZ")]},
                 priority=1)
    game.add_mod(db, TWEAK, {
        "t206h": [game.change("t206h", 2, b"\x00")],
        "t206": [game.change("t206", 40, b"\x05")]}, priority=2)
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    text = "\n".join(warnings)
    assert "Old Region Tweak" in text and "the table's header" in text
    assert "moves records" in text or "move records" in text
    assert "Fix Everything" not in text
    for kind in ("t206", "t206h"):
        assert game.read_entry(kind) == game.bodies[kind][4]
    assert game.read_entry("raw")[10:12] == b"ZZ"


@pytest.mark.parametrize("tag", [ip.F3_206_TAG, ip.BYTEPATCH_TAKEN_TAG])
def test_a_mod_cannot_tag_its_own_patch_as_cdumms(game, tag):
    """A tag the mod wrote itself is stripped and the patch is judged
    like any other (here: a header patch, which is never written)."""
    db = game.db()
    c = game.change("t206h", 2, b"\x00")
    c[tag] = True
    game.add_mod(db, "Sneaky", {"t206h": [c]})
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    text = "\n".join(warnings)
    assert "Sneaky" in text and "Fix Everything" not in text
    _unchanged(game)


def test_a_206_table_patch_installs_beside_other_mods(game):
    db = game.db()
    game.add_mod(db, "Fine", {"raw": [game.change("raw", 10, b"ZZ")]},
                 priority=1)
    game.add_mod(db, TWEAK,
                 {"t206": [game.change("t206", 40, b"\x05")]}, priority=2)
    db.close()
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    assert game.read_entry("t206")[40] == 0x05
    assert game.read_entry("raw")[10:12] == b"ZZ"


def test_a_tiny_patch_naming_no_game_version_is_refused(game):
    """One byte that happens to be the installed table's: it could be an
    old mod's byte that sits there by chance, so it isn't written, and
    the warning says why; the other mod installs."""
    db = game.db()
    game.add_mod(db, "Fine", {"raw": [game.change("raw", 10, b"ZZ")]},
                 priority=1)
    game.add_mod(db, "Old Region Tweak",
                 {"t206": [game.change("t206", 40, b"\x05")]}, priority=2)
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    text = "\n".join(warnings)
    assert "Old Region Tweak" in text and "R-EVIDENCE" in text, warnings
    assert game.read_entry("t206")[40] == 0x00
    assert game.read_entry("raw")[10:12] == b"ZZ"


@pytest.mark.parametrize("named", [True, False])
def test_a_206_patch_counts_from_its_signature(game, named):
    """Its offsets are read from the end of the signature. One byte that
    fits doesn't show the mod is for this game version: it has to say so,
    as without a signature."""
    import json
    db = game.db()
    name = TWEAK.replace("Old Region", "Sig") if named else "Sig Tweak"
    game.add_mod(db, name, {"t206": [game.change("t206", 40, b"\x05")]})
    p = next(game.cdmods.glob("Sig Tweak*.json"))
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["patches"][0]["signature"] = game.bodies["t206"][4][:40].hex()
    doc["patches"][0]["changes"][0]["offset"] = 0
    p.write_text(json.dumps(doc), encoding="utf-8")
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    assert ("R-EVIDENCE" in "\n".join(warnings)) is not named, warnings
    assert game.read_entry("t206")[40] == (0x05 if named else 0x00)


def test_an_untranslatable_206_patch_is_named_and_the_rest_installs(game):
    """Bytes that are not the installed table's and match no build CDUMM
    holds: the change is refused with a reason naming the mod and the
    offset, and every other mod still installs."""
    db = game.db()
    game.add_mod(db, "Fine", {"raw": [game.change("raw", 10, b"ZZ")]},
                 priority=1)
    c = game.change("t206", 40, b"\x05")
    c["original"] = "77"
    game.add_mod(db, "Old Region Tweak", {"t206": [c]}, priority=2)
    db.close()
    errors, warnings, done = _apply(game)
    assert done and not errors, errors
    text = "\n".join(warnings)
    assert "Old Region Tweak" in text and "offset 40" in text, warnings
    assert "R-NOSOURCE" in text
    assert game.read_entry("t206")[40] == 0x00
    assert game.read_entry("raw")[10:12] == b"ZZ"


# ── Format 3 on a 2.06 table ─────────────────────────────────────────

@pytest.mark.parametrize("field, new, why", [
    # The fixture's bytes are also 2.07's, so the 2.07 policy and layout
    # take them (test_format3_207_policies.py).
    ("_nope", 1, "regioninfo has no field '_nope' on game 2.07"),
    (None, 2 ** 20, "doesn't fit in the field's 1 byte"),
], ids=["unknown-field", "wider-value"])
def test_a_refused_format3_set_on_a_206_table_writes_nothing(
        game, field, new, why):
    """There is nothing to install: the Apply ends with the game files
    untouched, and the warning names the mod, the table and the 2.06
    value writer's reason instead of sending the user to Fix Everything,
    which can't help."""
    intent, _off, _new = _settable_206()
    intent = dict(intent, new=new, **({"field": field} if field else {}))
    db = game.db()
    _f3_mod(game, db, "Region Value", [intent])
    db.close()
    errors, warnings, _done = _apply(game)
    assert not any("Region Value" in e and "In-place" in e
                   for e in errors), errors
    told = [w for w in warnings if "changed no game file" in w]
    assert len(told) == 1, warnings
    assert ("'Region Value' on regioninfo.pabgb: 1 of 1 change(s) can't "
            "be made") in told[0]
    assert why in told[0]
    assert "CDUMM couldn't make those changes" in told[0]
    assert not any("rebuild vanilla backups, then re-Apply" in w
                   for w in warnings), warnings
    _unchanged(game)


def test_a_format3_set_on_a_pinned_206_table_still_installs(game):
    intent, off, new = _settable_206()
    db = game.db()
    _f3_mod(game, db, "Region Value", [intent])
    db.close()
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    body = game.read_entry("t206")
    vanilla = game.bodies["t206"][4]
    assert body[off:off + len(new)] == new
    diff = [i for i, (a, b) in enumerate(zip(body, vanilla)) if a != b]
    assert diff and all(off <= i < off + len(new) for i in diff)


def test_the_206_format3_message_keeps_the_old_advice_for_other_mods():
    from cdumm.engine.apply_engine import _build_206_format3_message
    f3 = {"mod_id": 1, "mod_name": "Region Value", "change_count": 1,
          "targets": ["regioninfo.pabgb"], "is_format3": True}
    other = {"mod_id": 2, "mod_name": "Old Patch", "change_count": 3,
             "targets": ["ui/a.xml"]}
    alone = _build_206_format3_message([f3], [f3])
    assert "'Region Value' targets regioninfo.pabgb" in alone
    assert "Fix Everything" in alone and "won't change that" in alone
    assert "Old Patch" not in alone and "game was updated" not in alone
    both = _build_206_format3_message([f3], [f3, other])
    assert both.startswith(alone)
    assert "'Old Patch' targets ui/a.xml" in both
    assert "game was updated" in both


def test_a_byte_patch_next_to_a_format3_set_installs_with_it(game):
    """Both go through one 2.06 batch: the Format 3 set and the
    translated byte patch each land."""
    intent, off, new = _settable_206()
    db = game.db()
    _f3_mod(game, db, "Region Value", [intent])
    game.add_mod(db, TWEAK,
                 {"t206": [game.change("t206", off + 64, b"\x01")]},
                 priority=2)
    db.close()
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    body = game.read_entry("t206")
    assert body[off:off + len(new)] == new
    assert body[off + 64] == 0x01


# ── changes nothing checks, on any entry ─────────────────────────────

def test_a_replace_without_original_bytes_is_refused(game):
    db = game.db()
    game.add_mod(db, "Blind", {"raw": [{"offset": 10, "patched": "5a5a"}]})
    db.close()
    errors, _w, done = _apply(game)
    assert not done and errors
    assert "Blind" in errors[0] and "original" in errors[0]
    _unchanged(game)


def test_an_insert_is_refused_with_its_reason(game):
    db = game.db()
    game.add_mod(db, "Grower", {"raw": [
        {"type": "insert", "offset": 10, "bytes": "00000000"}]})
    db.close()
    errors, _w, done = _apply(game)
    assert not done and errors
    assert "Grower" in errors[0] and "insert bytes" in errors[0]
    _unchanged(game)


def test_a_mods_own_f3_rebuild_key_does_not_exempt_a_blind_replace(game):
    """The key is CDUMM's whole-table writers'; a mod's JSON that adds it
    to a replace without ``original`` got the replace written unchecked
    (review of 967b1a2)."""
    db = game.db()
    game.add_mod(db, "Tagged Blind", {"raw": [
        {"offset": 10, "patched": "5a5a", "_f3_rebuild": {}}]})
    db.close()
    errors, _w, done = _apply(game)
    assert not done and errors, errors
    assert "Tagged Blind" in errors[0] and "original" in errors[0]
    _unchanged(game)


def test_the_apply_drops_a_mods_own_f3_rebuild_key(game):
    from cdumm.engine.apply_engine import aggregate_json_mods_into_synthetic_patches
    db = game.db()
    c = game.change("raw", 10, b"ZZ")
    c["_f3_rebuild"] = {"table": "iteminfo", "intents": []}
    c[ip.F3_206_TAG] = True
    game.add_mod(db, "Tagged", {"raw": [c]})
    synth, _summary = aggregate_json_mods_into_synthetic_patches(db)
    db.close()
    got = [ch for p in synth["patches"] for ch in p["changes"]]
    assert len(got) == 1
    assert "_f3_rebuild" not in got[0] and ip.F3_206_TAG not in got[0]
    assert got[0]["original"] == c["original"]


def test_an_empty_original_is_refused(game):
    """``"original": ""`` matches at any offset and inserts; a 1-byte
    shrink later in the entry keeps its size, so ``plan_writes`` can't
    catch it (review of 967b1a2: 385 bytes moved on a 2.06 sandbox)."""
    van = game.bodies["raw"][4]
    db = game.db()
    game.add_mod(db, "Empty Original", {"raw": [
        {"offset": 10, "original": "", "patched": "5a"},
        {"offset": 200, "original": van[200:202].hex(),
         "patched": van[200:201].hex()}]})
    db.close()
    errors, _w, done = _apply(game)
    assert not done and errors, errors
    assert "Empty Original" in errors[0] and "empty" in errors[0]
    _unchanged(game)


def test_a_grow_and_a_shrink_that_keep_the_entrys_size_are_refused(game):
    """Each change checks its ``original`` bytes, but the first writes one
    byte more than it replaces and the second one less, so every byte
    between them moves and the entry's size doesn't change."""
    van = game.bodies["raw"][4]
    db = game.db()
    game.add_mod(db, "Grow Shrink", {"raw": [
        {"offset": 10, "original": van[10:11].hex(),
         "patched": van[10:11].hex() + "5a"},
        {"offset": 200, "original": van[200:202].hex(),
         "patched": van[200:201].hex()}]})
    db.close()
    errors, _w, done = _apply(game)
    assert not done and errors, errors
    assert "Grow Shrink" in errors[0]
    assert "different number of bytes" in errors[0]
    _unchanged(game)


def test_a_change_with_bad_hex_is_refused(game):
    db = game.db()
    game.add_mod(db, "Bad Hex", {"raw": [
        {"offset": 10, "original": "zz", "patched": "5a"}]})
    db.close()
    errors, _w, done = _apply(game)
    assert not done and errors, errors
    assert "Bad Hex" in errors[0] and "valid hex" in errors[0]
    _unchanged(game)


def test_byte_patch_refusals_judge_each_replaces_shape():
    def kinds(c: dict) -> list[str]:
        return ip.byte_patch_refusals(
            [{"game_file": "ui/a.xml", "changes": [c]}], {}, lambda gf: False)

    ok = {"offset": 1, "original": "0011", "patched": "2233"}
    assert kinds(ok) == []
    # A CDUMM whole-table change carries original too, and still passes.
    assert kinds({**ok, "_f3_rebuild": {"table": "iteminfo"}}) == []
    for bad, word in [
            ({"offset": 1, "patched": "01", "_f3_rebuild": {}}, "no \""),
            ({"offset": 1, "original": "", "patched": "01"}, "empty"),
            ({"offset": 1, "original": "00", "patched": "0102"},
             "different number"),
            ({"offset": 1, "original": "0001", "patched": "01"},
             "different number"),
            ({"offset": 1, "original": "0", "patched": "01"}, "valid hex"),
            ({"offset": 1, "original": "00", "patched": ""}, "valid hex"),
            ({"offset": 1, "original": 5, "patched": "01"}, "valid hex")]:
        got = kinds(bad)
        assert len(got) == 1 and word in got[0], (bad, got)


def test_a_checked_patch_on_an_older_table_still_installs(game):
    """A 2.04.08 table isn't a 2.06 one: a replace with ``original``
    bytes is checked by the byte patcher and still goes in."""
    db = game.db()
    game.add_mod(db, "House", {"t204": [game.change("t204", 12, b"\x01")]})
    db.close()
    errors, _w, done = _apply(game)
    assert done and not errors, errors
    assert game.read_entry("t204")[12:13] == b"\x01"


# ── the last check before writing, whatever made the entry ───────────

def _plan(game: Game, kind: str, body: bytes) -> list[ip.PlannedWrite]:
    return ip.plan_writes(game.dir, [(body, {
        "pamt_dir": "0008", "entry_path": game.path(kind),
        "mod_name": "Entry Mod"})])


def _lookup(game: Game):
    db = game.db()
    rows = dict(db.connection.execute(
        "SELECT file_path, file_hash FROM snapshots").fetchall())
    db.close()
    return rows.get


def test_an_entry_mod_that_changes_a_206_table_is_refused(game):
    vanilla = bytearray(game.bodies["t206"][4])
    vanilla[40] ^= 1
    writes = _plan(game, "t206", bytes(vanilla))
    with pytest.raises(ip.InplaceRefused) as e:
        ip.apply_writes(game.dir, game.cdmods, writes, _lookup(game))
    assert "Entry Mod" in str(e.value) and "offset 40" in str(e.value)
    _unchanged(game)


def test_the_last_check_lets_through_exactly_the_206_writers_bytes(game):
    _intent, off, new = _settable_206()
    vanilla = game.bodies["t206"][4]
    body = vanilla[:off] + new + vanilla[off + len(new):]
    spans = {"regioninfo": [(off, vanilla[off:off + len(new)], new)]}
    assert ip.table_write_refusals(
        game.dir, _plan(game, "t206", body), spans) == []
    # One more byte anywhere else, and it is refused.
    worse = bytearray(body)
    worse[off + 200] ^= 1
    assert ip.table_write_refusals(
        game.dir, _plan(game, "t206", bytes(worse)), spans)
    # The same bytes at another place are not the writer's.
    other = {"regioninfo": [(off + 1, vanilla[off + 1:off + 1 + len(new)],
                             new)]}
    assert ip.table_write_refusals(
        game.dir, _plan(game, "t206", body), other)


def test_the_last_check_wants_the_writers_new_bytes_not_just_its_place(
        game):
    """A span lets through only the bytes the writer wrote: other bytes
    at the span's place, over the right original, are refused."""
    _intent, off, new = _settable_206()
    vanilla = game.bodies["t206"][4]
    orig = vanilla[off:off + len(new)]
    spans = {"regioninfo": [(off, orig, new)]}
    other = bytes(b ^ 0x5A for b in new)
    assert other != new and other != orig
    body = vanilla[:off] + other + vanilla[off + len(new):]
    reasons = ip.table_write_refusals(
        game.dir, _plan(game, "t206", body), spans)
    assert len(reasons) == 1
    assert f"first at offset {off:,}" in reasons[0], reasons


def test_a_206_header_never_changes(game):
    header = bytearray(game.bodies["t206h"][4])
    header[-1] ^= 1
    reasons = ip.table_write_refusals(
        game.dir, _plan(game, "t206h", bytes(header)), {})
    assert len(reasons) == 1
    assert "never changes a table's header" in reasons[0], reasons


def test_a_206_header_never_changes_even_where_a_body_span_matches(game):
    """A body change of the 2.06 writer is keyed by table stem; it must
    not excuse the same bytes changed at the same offset of the header."""
    vanilla = game.bodies["t206h"][4]
    off = len(vanilla) - 1
    orig = vanilla[off:]
    new = bytes([orig[0] ^ 1])
    header = vanilla[:off] + new
    spans = {"regioninfo": [(off, orig, new)]}
    assert ip._table_stem(game.path("t206h")) == "regioninfo"
    reasons = ip.table_write_refusals(
        game.dir, _plan(game, "t206h", header), spans)
    assert len(reasons) == 1
    assert "never changes a table's header" in reasons[0], reasons


def test_a_table_whose_header_is_missing_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    extra = _extra()
    del extra["t206h"]
    g = Game(tmp_path, extra)
    body = bytearray(g.bodies["t206"][4])
    body[40] ^= 1
    reasons = ip.table_write_refusals(g.dir, _plan(g, "t206", bytes(body)),
                                      {})
    assert reasons and "header" in reasons[0]


def test_an_older_table_and_a_plain_file_pass_the_last_check(game):
    vanilla = bytearray(game.bodies["t204"][4])
    vanilla[12] ^= 1
    assert ip.table_write_refusals(
        game.dir, _plan(game, "t204", bytes(vanilla)), {}) == []
    raw = bytearray(game.bodies["raw"][4])
    raw[3] ^= 1
    assert ip.table_write_refusals(
        game.dir, _plan(game, "raw", bytes(raw)), {}) == []


def test_dlc_tables_are_never_written_in_place(game):
    """DLC tables live under dlc/dlc_NN/00NN; only 0000-0035 are written."""
    with pytest.raises(ip.InplaceRefused) as e:
        ip.plan_writes(game.dir, [(b"x", {
            "pamt_dir": "dlc/dlc_01/0008",
            "entry_path": "gamedata/regioninfo.staticinfobody"})])
    assert "0000-0035" in str(e.value)


# ── the refusal reasons themselves ───────────────────────────────────

def test_byte_patch_refusals_counts_by_mod_file_and_kind():
    patches = [
        {"game_file": "gamedata/iteminfo.pabgb", "changes": [
            {"offset": 1, "original": "00", "patched": "01",
             "_source_mod_id": 1},
            {"offset": 2, "original": "00", "patched": "01",
             "_source_mod_id": 1},
            {"offset": 3, "original": "00", "patched": "01",
             "_source_mod_id": 2, ip.F3_206_TAG: True}]},
        {"game_file": "ui/a.xml", "changes": [
            {"offset": 1, "patched": "01", "_source_mod_id": 2},
            {"offset": 1, "original": "00", "patched": "01",
             "_source_mod_id": 2}]},
    ]
    got = ip.byte_patch_refusals(patches, {1: "A", 2: "B"},
                                 lambda gf: gf.endswith(".pabgb"))
    assert len(got) == 2, got
    assert got[0].startswith("'A' patches 2 byte offsets in "
                             "gamedata/iteminfo.pabgb")
    assert got[1].startswith("'B': 1 change in ui/a.xml carry no")


def test_f3_206_spans_reads_only_tagged_changes():
    patches = [{"game_file": "gamedata/regioninfo.staticinfobody",
                "changes": [
                    {"offset": 8, "original": "0a", "patched": "0b",
                     ip.F3_206_TAG: True},
                    {"offset": 9, "original": "0a", "patched": "0b"}]}]
    assert ip.f3_206_spans(patches) == {
        "regioninfo": [(8, b"\x0a", b"\x0b")]}


def test_the_206_expansion_tags_its_changes(tmp_path):
    from cdumm.engine.format3_apply import _expand_206
    intent, off, _new = _settable_206()
    agg: dict = {}
    n = _expand_206(
        "regioninfo.pabgb",
        [Format3Intent("", intent["key"], intent["field"], "set",
                       intent["new"])],
        (_z(FIX206, "regioninfo.pabgb"), _z(FIX206, "regioninfo.pabgh")),
        7, "M", agg, None, None)
    assert n and agg["regioninfo.pabgb"][0][ip.F3_206_TAG] is True
    assert agg["regioninfo.pabgb"][0]["offset"] == off


def test_the_planned_entries_live_where_the_tests_say(game):
    paths = {e.path for e in parse_pamt(str(game.dir / "0008" / "0.pamt"),
                                        paz_dir=str(game.dir / "0008"))}
    assert {"gamedata/regioninfo.staticinfobody",
            "gamedata/regioninfo.staticinfoheader",
            "gamedata/houseinfo.staticinfobody"} <= paths
