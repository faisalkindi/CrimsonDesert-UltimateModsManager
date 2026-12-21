""".paloc on game 2.07: per-language string tables, .cdmod string patches,
and translation mods on the runtime plugin route.

Game 2.07 replaced the one ``localizationstring_<lang>.paloc`` with 45
tables per language at ``gamedata/stringtable/binary__/<lang>/<name>.paloc``,
each a 512-byte ``paloc`` header around an LZ4 block of the old record
stream, ChaCha20-encrypted in its PAZ. Measured on all 690 tables of 2.07.03
(15 languages + DLC copies): 3,388,196 records, every one round-trips.

The gated test reads every ``.paloc`` under ``$CDUMM_GAME_DIR`` and skips when
that folder has no localisation archives (the D: game copies hold only the
PAMTs of groups 0019-0033).
"""
from __future__ import annotations

import json
import struct
import zipfile
from pathlib import Path

import lz4.block
import pytest

from cdumm.archive.paz_crypto import encrypt
from cdumm.engine.language import (
    STRINGTABLE_PREFIX,
    paloc_entry_language,
    retarget_paloc_entries,
)
from cdumm.engine.paloc_handler import (
    CONTAINER_HEADER_SIZE,
    PalocEntry,
    PalocError,
    apply_changes,
    decode_paloc_entry,
    parse_paloc,
    parse_paloc_file,
    serialize_paloc,
    serialize_paloc_file,
)

RECORDS = [
    (9, 0, "42597485641824", "Iron Sword"),
    (3, 0, "4294967344", "Kliff"),
    (47, 0, "262897", "Not available in combat."),
]


def _container(records, *, hc: bool = False) -> bytes:
    payload = serialize_paloc([PalocEntry(*r) for r in records])
    if hc:
        body = lz4.block.compress(payload, mode="high_compression",
                                  compression=12, store_size=False)
    else:
        body = lz4.block.compress(payload, store_size=False)
    header = bytearray(CONTAINER_HEADER_SIZE)
    header[:5] = b"paloc"
    struct.pack_into("<III", header, 5, 0, len(body), len(payload))
    return bytes(header) + body


# ── the 2.07 container ──────────────────────────────────────────────────

def test_an_unchanged_container_is_written_back_byte_identically():
    """Even when its LZ4 body isn't what our compressor would produce (the
    game's isn't, for 49 of the 91 English/Arabic tables)."""
    raw = _container(RECORDS, hc=True)
    assert serialize_paloc_file(parse_paloc_file(raw)) == raw


def test_a_changed_container_gets_a_fresh_body_and_sizes():
    raw = _container(RECORDS)
    out, applied, missing = apply_changes(
        raw, [{"key": "4294967344", "op": "append", "suffix": " ({price})"}])
    assert (applied, missing) == (1, [])
    zero, body_size, payload_size = struct.unpack_from("<III", out, 5)
    assert zero == 0 and body_size == len(out) - CONTAINER_HEADER_SIZE
    assert not any(out[17:CONTAINER_HEADER_SIZE])
    after = parse_paloc_file(out)
    assert [e.value for e in after.entries] == [
        "Iron Sword", "Kliff ({price})", "Not available in combat."]
    assert [e.tag for e in after.entries] == [9, 3, 47]
    assert payload_size == len(after.original_payload)


def test_prefix_and_set_ops_on_a_container():
    out, applied, _ = apply_changes(_container(RECORDS), [
        {"key": "42597485641824", "op": "prefix", "prefix": "* "},
        {"key": "262897", "op": "set", "value": "No."},
    ])
    assert applied == 2
    vals = [e.value for e in parse_paloc_file(out).entries]
    assert vals == ["* Iron Sword", "Kliff", "No."]


def test_a_missing_key_in_a_container_is_reported():
    out, applied, missing = apply_changes(
        _container(RECORDS), [{"key": "1", "op": "append", "suffix": "!"}])
    assert (applied, missing) == (0, ["1"])
    assert out == _container(RECORDS)


def test_an_unknown_op_is_refused_even_when_its_key_is_absent():
    with pytest.raises(PalocError, match="unknown localization op"):
        apply_changes(_container(RECORDS), [{"key": "1", "op": "delete"}])


@pytest.mark.parametrize("damage, why", [
    (lambda b: b[:5] + b"\x01" + b[6:], "not 0"),
    (lambda b: b[:100] + b"\x01" + b[101:], "padding"),
    (lambda b: b + b"\x00", "body is"),
    (lambda b: b"PALOC" + b[5:], "magic"),
])
def test_a_container_header_cdumm_doesnt_know_is_refused(damage, why):
    with pytest.raises(PalocError, match=why):
        parse_paloc_file(damage(_container(RECORDS)))


def test_a_payload_size_that_lies_is_refused():
    raw = bytearray(_container(RECORDS))
    struct.pack_into("<I", raw, 13, struct.unpack_from("<I", raw, 13)[0] + 4)
    with pytest.raises(PalocError):
        parse_paloc_file(bytes(raw))


def test_an_encrypted_entry_is_decoded_by_its_magic():
    plain = _container(RECORDS)
    stored = encrypt(plain, "item.paloc")
    assert decode_paloc_entry(stored, "gamedata/item.paloc") == (plain, True)
    assert decode_paloc_entry(plain, "item.paloc") == (plain, False)
    with pytest.raises(PalocError, match="magic"):
        decode_paloc_entry(b"\x00" * 600, "item.paloc")


def test_the_legacy_record_stream_still_works():
    flat = serialize_paloc([PalocEntry(*r) for r in RECORDS])
    out, applied, _ = apply_changes(
        flat, [{"key": "262897", "op": "append", "suffix": "!"}])
    assert applied == 1 and parse_paloc(out)[2].value.endswith("combat.!")


# ── every .paloc in a real game (gated) ─────────────────────────────────

def _game_palocs():
    import os
    gd = os.environ.get("CDUMM_GAME_DIR")
    if not gd or not Path(gd).is_dir():
        return None
    from cdumm.archive.paz_parse import parse_pamt
    found = []
    for pamt in sorted(Path(gd).rglob("0.pamt")):
        if not any(pamt.parent.glob("*.paz")):
            continue
        entries = parse_pamt(str(pamt), paz_dir=str(pamt.parent))
        found += [e for e in entries if e.path.lower().endswith(".paloc")]
    return found


def test_every_paloc_in_the_game_round_trips_byte_identically():
    entries = _game_palocs()
    if not entries:
        pytest.skip("set $CDUMM_GAME_DIR to a 2.07 install (or copy) whose "
                    "0019-0033 groups have their .paz")
    records = 0
    for e in entries:
        with open(e.paz_file, "rb") as f:
            f.seek(e.offset)
            raw = f.read(e.comp_size)
        assert e.comp_size == e.orig_size and e.compression_type == 0, e.path
        plain, _enc = decode_paloc_entry(raw, e.path)
        pf = parse_paloc_file(plain)       # trailer count is checked inside
        assert serialize_paloc_file(pf) == plain, e.path
        assert serialize_paloc(pf.entries) == pf.original_payload, e.path
        records += len(pf.entries)
        # A change and its undo give the original payload back.
        rec = pf.entries[0]
        old = rec.value
        rec.value = old + "x"
        edited = parse_paloc_file(serialize_paloc_file(pf))
        assert edited.entries[0].value == old + "x"
        rec.value = old
        assert serialize_paloc_file(pf) == plain
    assert records > 0


# ── serving a translation under the player's language ──────────────────

def _eng(name="item.paloc", **meta):
    p = f"{STRINGTABLE_PREFIX}eng/{name}"
    return (b"T", {"pamt_dir": "0020", "entry_path": p, "full_path": p,
                   "mod_name": "Thai Translation", **meta})


def test_a_flat_entry_takes_its_language_from_its_group():
    assert paloc_entry_language(
        {"pamt_dir": "0022", "entry_path": "gamedata/item.paloc"}) == (
        "rus", "item.paloc")
    assert paloc_entry_language(
        {"pamt_dir": "dlc/dlc_01/0020",
         "entry_path": f"{STRINGTABLE_PREFIX}eng/sequencer.dlc_01.paloc"}
    ) is None
    assert paloc_entry_language(
        {"pamt_dir": "0009", "entry_path": "ui/a.xml"}) is None


def test_an_english_table_is_served_as_the_korean_players_table():
    out, notes = retarget_paloc_entries([_eng()], "0019")
    body, meta = out[0]
    assert body == b"T"
    assert meta["pamt_dir"] == "0019"
    assert meta["full_path"] == f"{STRINGTABLE_PREFIX}kor/item.paloc"
    assert meta["entry_path"] == meta["full_path"]
    assert notes and "kor" in notes[0]


def test_the_players_own_language_is_left_alone():
    entries = [_eng()]
    out, notes = retarget_paloc_entries(entries, "0020")
    assert out == entries and notes == []


def test_a_mods_own_native_table_beats_its_foreign_one():
    kor = (b"K", {"pamt_dir": "0019",
                  "entry_path": f"{STRINGTABLE_PREFIX}kor/item.paloc",
                  "mod_name": "Thai Translation"})
    out, _ = retarget_paloc_entries([_eng(), kor], "0019")
    assert out[0][1]["full_path"].endswith("/eng/item.paloc")
    assert out[1] == kor


def test_english_is_preferred_over_other_foreign_languages():
    rus = (b"R", {"pamt_dir": "0022",
                  "entry_path": f"{STRINGTABLE_PREFIX}rus/item.paloc",
                  "mod_name": "Thai Translation"})
    out, _ = retarget_paloc_entries([rus, _eng()], "0019")
    assert out[0] == rus
    assert out[1][1]["full_path"].endswith("/kor/item.paloc")


def _planned_body(entries, user_group="0019", name="item.paloc"):
    from cdumm.engine.runtime_apply import plan_runtime_entries
    out, notes = retarget_paloc_entries(entries, user_group)
    planned = plan_runtime_entries(Path("."), out)
    lang = {"0019": "kor", "0020": "eng"}[user_group]
    hit = [p.body for p in planned
           if p.game_path == f"{STRINGTABLE_PREFIX}{lang}/{name}"]
    assert len(hit) == 1
    return hit[0], notes


def test_the_higher_priority_mod_wins_whatever_language_it_shipped():
    """Review defect 4: one source language was picked across all mods, so
    a lower-priority English table beat a higher-priority Japanese one."""
    jpn = (b"JPN", {"pamt_dir": "0021",
                    "entry_path": f"{STRINGTABLE_PREFIX}jpn/item.paloc",
                    "mod_name": "Better Japanese", "priority": 1})
    eng = _eng(priority=5)
    for feed in ([jpn, eng], [eng, jpn]):
        body, notes = _planned_body(feed)
        assert body == b"JPN"
        assert any("Better Japanese (higher priority)" in n
                   and "Thai Translation" in n for n in notes), notes


def test_a_full_translation_over_a_string_patch_follows_priority_and_says_so():
    """Review defect 4: a lower-priority string patch in the player's
    language counted as native and silently beat a higher-priority full
    translation of the same table."""
    patch = (b"PATCH", {"pamt_dir": "0019",
                        "entry_path": "gamedata/item.paloc",
                        "full_path": f"{STRINGTABLE_PREFIX}kor/item.paloc",
                        "mod_name": "Display take and steal price",
                        "paloc_string_patch": True, "priority": 5})
    body, notes = _planned_body([patch, _eng(priority=1)])
    assert body == b"T"
    assert any("string patch from Display take and steal price" in n
               for n in notes), notes
    # The other way round the patch wins, and the note says so too.
    body, notes = _planned_body([
        (patch[0], dict(patch[1], priority=1)), _eng(priority=5)])
    assert body == b"PATCH"
    assert any("Display take and steal price (higher priority)" in n
               for n in notes), notes


def test_every_moved_table_is_named_in_a_note():
    """Review defect 5: moving a table onto the player's language replaces
    that language's text; the note names the mod and the tables."""
    _out, notes = retarget_paloc_entries(
        [(b"J", {"pamt_dir": "0021",
                 "entry_path": f"{STRINGTABLE_PREFIX}jpn/item.paloc",
                 "mod_name": "Japanese item fix"})], "0020")
    assert notes == [(
        "Japanese item fix: 1 string table(s) made for the jpn text "
        "(item.paloc) are served as your game's eng text")]


def test_the_apply_shows_every_language_note():
    """The notes reach the player, not only the log (review defect 5)."""
    import inspect

    from cdumm.engine.apply_engine import ApplyWorker
    src = inspect.getsource(ApplyWorker._runtime_commit)
    loop = src[src.index("for _note in _lang_notes:"):]
    code = [ln.strip() for ln in loop[:loop.index("try:")].splitlines()
            if ln.strip() and not ln.strip().startswith("#")]
    assert not any(ln.startswith("if ") for ln in code), code
    assert "self.warning.emit(_note)" in code


def test_a_string_patch_is_never_moved_and_says_why():
    entries = [_eng(paloc_string_patch=True)]
    out, notes = retarget_paloc_entries(entries, "0019")
    assert out == entries
    assert any("re-import" in n for n in notes)


def test_an_unknown_player_language_changes_nothing_but_says_so():
    entries = [_eng()]
    out, notes = retarget_paloc_entries(entries, None)
    assert out == entries
    assert any("couldn't tell" in n for n in notes)


def test_the_runtime_plan_serves_the_retargeted_table(tmp_path):
    from cdumm.engine.runtime_apply import plan_runtime_entries
    out, _ = retarget_paloc_entries([_eng()], "0019")
    planned = plan_runtime_entries(tmp_path, out)
    assert [p.game_path for p in planned] == [
        f"{STRINGTABLE_PREFIX}kor/item.paloc"]


def test_the_runtime_plan_resolves_against_the_real_korean_pamt():
    import os
    gd = os.environ.get("CDUMM_GAME_DIR")
    if not gd or not (Path(gd) / "0019" / "0.pamt").is_file():
        pytest.skip("set $CDUMM_GAME_DIR to a 2.07 install or copy")
    from cdumm.engine.runtime_apply import plan_runtime_entries
    out, _ = retarget_paloc_entries([_eng()], "0019")
    planned = plan_runtime_entries(Path(gd), out)
    assert [p.game_path for p in planned] == [
        f"{STRINGTABLE_PREFIX}kor/item.paloc"]
    assert planned[0].pamt_dir == "0019"


# ── a synthetic 2.07 game: translation mod + .cdmod string patch ────────

def _game(tmp_path: Path, language: str):
    from cdumm.archive.overlay_builder import build_overlay
    from cdumm.engine.snapshot_manager import SnapshotManager
    from cdumm.storage.database import Database

    steamapps = tmp_path / "steamapps"
    game_dir = steamapps / "common" / "Crimson Desert"
    (steamapps).mkdir(parents=True)
    (steamapps / "appmanifest_3321460.acf").write_text(
        '"AppState"\n{\n\t"appid"\t\t"3321460"\n\t"UserConfig"\n\t{\n'
        f'\t\t"language"\t\t"{language}"\n\t}}\n}}\n', encoding="utf-8")
    for group, lang, recs in (
            ("0019", "kor", [(9, 0, "42597485641824", "KO sword"),
                             (3, 0, "4294967344", "KO Kliff")]),
            ("0020", "eng", [(9, 0, "42597485641824", "Iron Sword"),
                             (3, 0, "4294967344", "Kliff")]),
            ("0021", "jpn", [(9, 0, "42597485641824", "JA sword"),
                             (3, 0, "4294967344", "JA Kliff")])):
        (game_dir / group).mkdir(parents=True)
        tables = [
            (_container(recs[:1]), "item.paloc"),
            (_container(recs[1:]), "character.paloc"),
        ]
        paz, pamt, _ = build_overlay(
            [(body, {"entry_path": f"{STRINGTABLE_PREFIX}{lang}/{name}",
                     "pamt_dir": group, "compression_type": 2})
             for body, name in tables],
            game_dir=game_dir)
        (game_dir / group / "0.paz").write_bytes(paz)
        (game_dir / group / "0.pamt").write_bytes(pamt)
    cdmods = tmp_path / "cdmods"
    deltas = cdmods / "deltas"
    deltas.mkdir(parents=True)
    db = Database(cdmods / "cdumm.db")
    db.initialize()
    return game_dir, deltas, db, SnapshotManager(db)


MANIFEST = {
    "format": "crimson-mod-package",
    "format_version": 1,
    "name": "Display take and steal price",
    "author": "someone",
    "version": "1.13.01",
    "components": [{
        "type": "localization-patch",
        "path": "patches/localization/all.json",
        "target": "gamedata/localizationstring_*.paloc",
        "language": "*",
        "change_count": 2,
    }],
}


def _cdmod(tmp_path, manifest=MANIFEST, changes=None):
    p = tmp_path / "loc.cdmod"
    with zipfile.ZipFile(p, "w") as z:
        z.writestr("manifest.json", json.dumps(manifest))
        z.writestr("patches/localization/all.json", json.dumps({
            "changes": changes if changes is not None else [
                {"key": "42597485641824", "op": "append",
                 "suffix": " ({price})"},
                {"key": "99", "op": "append", "suffix": " (gone)"},
            ]}))
    return p


def _deltas_of(db, mod_id):
    from cdumm.engine.delta_engine import load_entry_delta
    rows = db.connection.execute(
        "SELECT file_path, delta_path, entry_path FROM mod_deltas "
        "WHERE mod_id = ?", (mod_id,)).fetchall()
    return [(fp, ep, *load_entry_delta(Path(dp))) for fp, dp, ep in rows]


def test_a_cdmod_string_patch_is_applied_to_the_players_language(tmp_path):
    from cdumm.engine.import_handler import import_from_cdmod
    game_dir, deltas, db, snap = _game(tmp_path, "koreana")
    try:
        # "koreana" isn't a Steam token CDUMM maps; korean is.
        res = import_from_cdmod(_cdmod(tmp_path), game_dir, db, snap, deltas)
        assert res.error and "language" in res.error
    finally:
        db.close()

    game_dir, deltas, db, snap = _game(tmp_path / "k", "korean")
    try:
        res = import_from_cdmod(_cdmod(tmp_path), game_dir, db, snap, deltas)
        assert not res.error, res.error
        assert res.mod_id
        assert "1 string change(s) applied to 1 kor" in res.info
        assert "1 change(s) match no string" in res.info
        rows = _deltas_of(db, res.mod_id)
        assert len(rows) == 1                      # only the touched table
        file_path, entry_path, content, meta = rows[0]
        assert file_path.startswith("0019/")
        assert entry_path.endswith("item.paloc")
        assert meta["paloc_string_patch"] is True
        assert meta["paloc_language"] == "kor"
        assert [e.value for e in parse_paloc_file(content).entries] == [
            "KO sword ({price})"]
        # Served where the Korean game reads it, and never moved elsewhere.
        from cdumm.engine.runtime_apply import plan_runtime_entries
        meta.setdefault("pamt_dir", "0019")
        out, _ = retarget_paloc_entries([(content, meta)], "0019")
        planned = plan_runtime_entries(game_dir, out)
        assert [p.game_path for p in planned] == [
            f"{STRINGTABLE_PREFIX}kor/item.paloc"]
    finally:
        db.close()


def test_a_cdmod_whose_changes_all_miss_is_refused(tmp_path):
    from cdumm.engine.import_handler import import_from_cdmod
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        res = import_from_cdmod(
            _cdmod(tmp_path, changes=[
                {"key": "1", "op": "append", "suffix": "!"}]),
            game_dir, db, snap, deltas)
        assert res.error and "none of its 1 localization change" in res.error
        assert not db.connection.execute(
            "SELECT 1 FROM mods").fetchone()
    finally:
        db.close()


def test_a_cdmod_with_an_unknown_component_is_refused_not_dropped(tmp_path):
    from cdumm.engine.cdmod_handler import CdmodError, cdmod_to_format3
    m = dict(MANIFEST, components=MANIFEST["components"] + [
        {"type": "texture-patch", "path": "patches/t.json"}])
    with pytest.raises(CdmodError, match="texture-patch"):
        cdmod_to_format3(_cdmod(tmp_path, manifest=m))


def test_an_unknown_component_next_to_a_string_patch_is_refused(tmp_path):
    from cdumm.engine.import_handler import import_from_cdmod
    m = dict(MANIFEST, components=MANIFEST["components"] + [
        {"type": "texture-patch", "path": "patches/t.json"}])
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        res = import_from_cdmod(_cdmod(tmp_path, manifest=m), game_dir, db,
                                snap, deltas)
        assert res.error and "texture-patch" in res.error
    finally:
        db.close()


def test_reimporting_a_string_patch_replaces_its_tables(tmp_path):
    from cdumm.engine.import_handler import import_from_cdmod
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        first = import_from_cdmod(_cdmod(tmp_path), game_dir, db, snap, deltas)
        assert not first.error, first.error
        again = import_from_cdmod(
            _cdmod(tmp_path, changes=[
                {"key": "4294967344", "op": "set", "value": "K."}]),
            game_dir, db, snap, deltas, existing_mod_id=first.mod_id)
        assert not again.error, again.error
        rows = _deltas_of(db, first.mod_id)
        assert [r[1].rsplit("/", 1)[-1] for r in rows] == ["character.paloc"]
        assert parse_paloc_file(rows[0][2]).entries[0].value == "K."
    finally:
        db.close()


def test_a_cdmod_for_another_language_is_refused(tmp_path):
    from cdumm.engine.import_handler import import_from_cdmod
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        comp = dict(MANIFEST["components"][0], language="rus")
        res = import_from_cdmod(
            _cdmod(tmp_path, manifest=dict(MANIFEST, components=[comp])),
            game_dir, db, snap, deltas)
        assert res.error and "'rus'" in res.error
    finally:
        db.close()


def test_a_cdmod_change_without_its_operand_is_refused(tmp_path):
    from cdumm.engine.cdmod_handler import CdmodError, localization_patches
    with pytest.raises(CdmodError, match="'suffix'"):
        localization_patches(_cdmod(tmp_path, changes=[
            {"key": "42597485641824", "op": "append"}]))


def test_a_loose_translation_mod_is_served_as_the_players_language(tmp_path):
    """A translation shipped as loose English tables: imported as entry
    replacements, then served at the Korean path for a Korean player."""
    from cdumm.engine.delta_engine import load_entry_delta
    from cdumm.engine.import_handler import import_from_folder
    from cdumm.engine.runtime_apply import plan_runtime_entries

    game_dir, deltas, db, snap = _game(tmp_path, "korean")
    try:
        mod = tmp_path / "Thai Translation"
        target = mod / "gamedata" / "stringtable" / "binary__" / "eng"
        target.mkdir(parents=True)
        thai = _container([(9, 0, "42597485641824", "ดาบเหล็ก")])
        (target / "item.paloc").write_bytes(thai)

        res = import_from_folder(mod, game_dir, db, snap, deltas)
        assert not res.error, res.error
        rows = db.connection.execute(
            "SELECT file_path, delta_path FROM mod_deltas WHERE mod_id = ?",
            (res.mod_id,)).fetchall()
        assert len(rows) == 1 and rows[0][0].startswith("0020/")
        content, meta = load_entry_delta(Path(rows[0][1]))
        assert content == thai

        out, notes = retarget_paloc_entries([(content, meta)], "0019")
        planned = plan_runtime_entries(game_dir, out)
        assert [p.game_path for p in planned] == [
            f"{STRINGTABLE_PREFIX}kor/item.paloc"]
        assert planned[0].body == thai
        assert notes
    finally:
        db.close()


def test_the_language_redirect_stays_off_the_runtime_route(tmp_path):
    """It rewrites a PAMT and moves 0020 deltas onto 0019's bytes; the
    runtime route serves string tables by path instead."""
    from cdumm.engine.apply_engine import ApplyWorker
    game_dir, _deltas, db, _snap = _game(tmp_path, "korean")
    try:
        w = ApplyWorker(game_dir=game_dir, vanilla_dir=tmp_path / "v",
                        db_path=tmp_path / "cdmods" / "cdumm.db")
        w._db = db
        fd = {"0020/0.paz": [{"delta_path": "x", "mod_name": "T",
                              "is_new": False, "priority": 1}]}
        w._runtime_root = tmp_path / "cdmods"
        assert w._apply_language_redirect(fd, set()) == (fd, set())
        w._runtime_root = None
        moved, _ = w._apply_language_redirect(fd, set())
        assert "0019/0.paz" in moved
    finally:
        db.close()


# ── review fixes ────────────────────────────────────────────────────────

def _entry(path, raw, *, flags=0):
    from cdumm.archive.paz_parse import PazEntry
    return PazEntry(path=path, paz_file="x/0.paz", offset=0,
                    comp_size=len(raw), orig_size=len(raw), flags=flags,
                    paz_index=0)


def test_a_small_encrypted_table_unpacked_from_a_paz_is_served_decrypted():
    """Review defect 1: the runtime unpack used the entropy guess, which
    never judges an entry under 1,024 bytes, so it served ciphertext for
    the small tables (154 of 675 on 2.07.03, the 587-byte English
    bank.paloc among them)."""
    from cdumm.engine.runtime_apply import _extract_paz_entry_bytes
    plain = _container(RECORDS)
    assert len(plain) < 1024
    path = f"{STRINGTABLE_PREFIX}eng/bank.paloc"
    raw = encrypt(plain, "bank.paloc")
    entry = _entry(path, raw)
    assert _extract_paz_entry_bytes(entry, raw) == plain
    assert entry.encrypted is True
    # Stored plain, it is served as is.
    assert _extract_paz_entry_bytes(_entry(path, plain), plain) == plain


def test_every_vanilla_table_unpacks_to_its_container():
    """Gated: what the runtime unpack serves for each base-game table."""
    from cdumm.engine.runtime_apply import _extract_paz_entry_bytes
    entries = _game_palocs()
    if not entries:
        pytest.skip("set $CDUMM_GAME_DIR to a 2.07 install (or copy) whose "
                    "0019-0033 groups have their .paz")
    bad = []
    for e in entries:
        with open(e.paz_file, "rb") as f:
            f.seek(e.offset)
            raw = f.read(e.comp_size)
        if not _extract_paz_entry_bytes(e, raw).startswith(b"paloc"):
            bad.append(e.path)
    assert bad == []


def test_language_folders_count_inside_a_wrapper_folder():
    from cdumm.engine.import_handler import _string_table_language
    assert _string_table_language(
        "Thai Translation v2/gamedata/stringtable/binary__/jpn/item.paloc"
    ) == "jpn"
    assert _string_table_language(
        "gamedata/stringtable/binary__/eng/item.paloc") == "eng"
    assert _string_table_language("Thai/eng/item.paloc") == "eng"
    assert _string_table_language("Thai/item.paloc") is None
    assert _string_table_language("gamedata/item.paloc") is None


def _import_folder(tmp_path, game_dir, db, snap, deltas, files):
    from cdumm.engine.import_handler import import_from_folder
    mod = tmp_path / "pack"
    for rel, data in files.items():
        p = mod / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
    return import_from_folder(mod, game_dir, db, snap, deltas)


def test_a_wrapped_pack_keeps_each_language_it_ships(tmp_path):
    """Review defect 2: with a top folder, eng/ and jpn/ both mapped to the
    player's (Korean) group, wrote the same .entr name, and the English
    table was lost."""
    from cdumm.engine.delta_engine import load_entry_delta
    game_dir, deltas, db, snap = _game(tmp_path, "korean")
    try:
        eng = _container([(9, 0, "42597485641824", "TH eng sword")])
        jpn = _container([(9, 0, "42597485641824", "TH jpn sword")])
        wrap = "Thai Translation v2/gamedata/stringtable/binary__"
        res = _import_folder(tmp_path, game_dir, db, snap, deltas, {
            f"{wrap}/eng/item.paloc": eng, f"{wrap}/jpn/item.paloc": jpn})
        assert not res.error, res.error
        rows = db.connection.execute(
            "SELECT file_path, delta_path FROM mod_deltas WHERE mod_id = ? "
            "ORDER BY file_path", (res.mod_id,)).fetchall()
        assert [r[0].split("/")[0] for r in rows] == ["0020", "0021"]
        assert [load_entry_delta(Path(r[1]))[0] for r in rows] == [eng, jpn]
    finally:
        db.close()


def test_two_files_for_the_same_table_are_refused_not_overwritten(tmp_path):
    game_dir, deltas, db, snap = _game(tmp_path, "korean")
    try:
        res = _import_folder(tmp_path, game_dir, db, snap, deltas, {
            "a/item.paloc": _container(RECORDS[:1]),
            "b/item.paloc": _container(RECORDS[1:])})
        assert res.error and "can't tell which one" in res.error
        assert not db.connection.execute("SELECT 1 FROM mods").fetchone()
    finally:
        db.close()


def test_a_loose_table_the_game_cant_read_is_refused(tmp_path):
    """Review defect 3: any bytes at a string-table path were imported and
    served."""
    import os
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        res = _import_folder(tmp_path, game_dir, db, snap, deltas, {
            f"{STRINGTABLE_PREFIX}eng/item.paloc": os.urandom(4096)})
        assert res.error and "not a string table" in res.error
        assert not db.connection.execute("SELECT 1 FROM mods").fetchone()
    finally:
        db.close()


def test_a_loose_table_for_a_game_before_2_06_is_not_vetted():
    """A game before 2.06 has one bare localizationstring_<lang>.paloc per
    language, not a container: a loose one installs as it did before the
    2.07 check, instead of being refused as unreadable."""
    from types import SimpleNamespace

    from cdumm.engine.import_handler import _vet_loose_string_tables
    entry = SimpleNamespace(path="gamedata/localizationstring_eng.paloc",
                            paz_file="0020/0.paz")
    match = ("localizationstring_eng.paloc", "unused", entry)
    assert _vet_loose_string_tables([match]) == ([match], [])


def test_an_encrypted_loose_table_is_stored_decrypted(tmp_path):
    from cdumm.engine.delta_engine import load_entry_delta
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        plain = _container([(9, 0, "42597485641824", "TH sword")])
        res = _import_folder(tmp_path, game_dir, db, snap, deltas, {
            f"{STRINGTABLE_PREFIX}eng/item.paloc":
                encrypt(plain, "item.paloc")})
        assert not res.error, res.error
        (dp,), = db.connection.execute(
            "SELECT delta_path FROM mod_deltas WHERE mod_id = ?",
            (res.mod_id,)).fetchall()
        assert load_entry_delta(Path(dp))[0] == plain
    finally:
        db.close()


def test_reimporting_a_string_patch_drops_everything_the_old_version_had(
        tmp_path):
    """Review defect 6: only the old .paloc rows went; a semantic patch row
    from the old version stayed, its file stayed on disk, and the version
    wasn't updated."""
    from cdumm.engine.import_handler import import_from_cdmod
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        first = import_from_cdmod(_cdmod(tmp_path), game_dir, db, snap, deltas)
        assert not first.error, first.error
        old_file = deltas / str(first.mod_id) / "old_semantic.entr"
        old_file.write_bytes(b"old")
        db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, entry_path) VALUES (?, ?, ?, 0, 1, ?)",
            (first.mod_id, "0008/0.paz", str(old_file),
             "gamedata/binary__/client/bin/iteminfo.pabgb"))
        db.connection.commit()
        again = import_from_cdmod(
            _cdmod(tmp_path, manifest=dict(MANIFEST, version="2.0")),
            game_dir, db, snap, deltas, existing_mod_id=first.mod_id)
        assert not again.error, again.error
        assert again.mod_id == first.mod_id
        rows = _deltas_of(db, first.mod_id)
        assert [r[1].rsplit("/", 1)[-1] for r in rows] == ["item.paloc"]
        assert not old_file.exists()
        assert db.connection.execute(
            "SELECT version FROM mods WHERE id = ?",
            (first.mod_id,)).fetchone()[0] == "2.0"
    finally:
        db.close()


@pytest.mark.parametrize("change, why", [
    ({"key": "42597485641824", "op": "append", "suffix": None}, "not text"),
    ({"key": "42597485641824", "op": "set", "value": 5}, "not text"),
    ({"key": None, "op": "set", "value": "x"}, "no 'key'"),
    ({"key": True, "op": "set", "value": "x"}, "no 'key'"),
])
def test_a_change_whose_text_isnt_text_is_refused(tmp_path, change, why):
    """Review defect 7: a JSON null became the text "None"."""
    from cdumm.engine.cdmod_handler import CdmodError, localization_patches
    with pytest.raises(CdmodError, match=why):
        localization_patches(_cdmod(tmp_path, changes=[change]))


def test_a_component_target_naming_one_table_limits_it(tmp_path):
    from cdumm.engine.import_handler import import_from_cdmod
    comp = dict(MANIFEST["components"][0],
                target=f"{STRINGTABLE_PREFIX}eng/character.paloc")
    game_dir, deltas, db, snap = _game(tmp_path, "english")
    try:
        # The key is in item.paloc, not in the table the target names.
        res = import_from_cdmod(
            _cdmod(tmp_path, manifest=dict(MANIFEST, components=[comp])),
            game_dir, db, snap, deltas)
        assert res.error and "none of its" in res.error
        comp["target"] = "gamedata/nosuchtable.paloc"
        res = import_from_cdmod(
            _cdmod(tmp_path, manifest=dict(MANIFEST, components=[comp])),
            game_dir, db, snap, deltas)
        assert res.error and "isn't a string table" in res.error
        comp["target"] = f"{STRINGTABLE_PREFIX}eng/item.paloc"
        res = import_from_cdmod(
            _cdmod(tmp_path, manifest=dict(MANIFEST, components=[comp])),
            game_dir, db, snap, deltas)
        assert not res.error, res.error
    finally:
        db.close()
