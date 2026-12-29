"""One mod with something wrong in it doesn't stop the Apply for the
others: what can't be used is left out, by name, and the rest installs.

Full Applies through the runtime plugin route on
``test_part_prefab_rows_207``'s made-up game.
"""
from __future__ import annotations

import contextlib
import json
import shutil
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from cdumm import i18n
from cdumm.archive.overlay_builder import build_overlay
from cdumm.engine import apply_progress as AP
from cdumm.engine import part_prefab_rows_207 as P
from cdumm.engine import runtime_apply as RA
from cdumm.engine.paloc_handler import parse_paloc_file
from tests.test_game_source import _archive, _text
from tests.test_import_keeps_every_part import PREFAB, _byte_patch, _f3
from tests.test_part_prefab_rows_207 import (  # noqa: F401
    FULL,
    _new,
    _parts,
    _tail,
    _whole,
    _with_table,
    game,
)

STRINGS = "gamedata/stringtable/binary__"
THING = "gamedata/thing.prefab"


def _names(game) -> list[str]:  # noqa: F811
    root = RA.runtime_dir(game.game.dir)
    return sorted(p.relative_to(root / "files").as_posix()
                  for p in (root / "files").rglob("*") if p.is_file())


def _raw_mod(game, name: str, text: str, prio: int = 1) -> int:  # noqa: F811
    """A card whose stored JSON file holds ``text``."""
    p = game.tmp / f"{name}.stored.json"
    p.write_text(text, encoding="utf-8")
    got = game.db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, json_source) "
        "VALUES (?, 'paz', 1, ?, ?)", (name, prio, str(p)))
    game.db.connection.commit()
    return got.lastrowid


# ── progress ────────────────────────────────────────────────────────────

def _progress(game) -> list[tuple[int, str]]:  # noqa: F811
    from cdumm.engine.apply_engine import ApplyWorker
    got: list[tuple[int, str]] = []
    errors: list[str] = []
    w = ApplyWorker(game.game.dir, game.game.cdmods / "vanilla",
                    game.game.db_path)
    w.progress_updated.connect(lambda pct, msg: got.append((pct, msg)))
    w.error_occurred.connect(errors.append)
    w.run()
    assert not errors, errors
    return got


def test_every_step_after_the_tables_says_what_it_does(
        game, monkeypatch):  # noqa: F811
    for group, lang in (("0019", "kor"), ("0020", "eng"), ("0022", "rus")):
        _archive(game.game.dir, group,
                 [(f"{STRINGS}/{lang}/item.paloc", _text(lang))])
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    _raw_mod(game, "Words", json.dumps({"format": 3, "targets": [
        {"file": "localizationstring_eng.paloc", "intents": [
            {"op": "new_record", "entry": "550", "key": 7,
             "field": "value", "new": "Mask"}]}]}))
    clock = [0.0]

    def later() -> float:
        clock[0] += AP.EVERY + 1
        return clock[0]
    monkeypatch.setattr(AP, "time", SimpleNamespace(monotonic=later))
    got = _progress(game)
    said = [m for _pct, m in got]
    for text in ("Reading the mods' texts", "Building the Korean texts",
                 "Building the English texts", "Building the Russian texts",
                 "Reading the mods' character parts",
                 "Combining the mods' files",
                 "Checking the DLC's copies of the tables"):
        assert f"{text}..." in said, said
    assert any(m.startswith("Checking 4 changed file(s)... ") for m in said)
    # a piece of a language's work repeats its stage
    assert any(m.startswith("Building the Russian texts... ")
               and m.endswith(" s") for m in said)
    pcts = [p for p, _m in got]
    assert pcts == sorted(pcts), got
    served = [n for n in _names(game) if n.endswith("item.paloc")]
    assert len(served) == 3
    body = (RA.runtime_dir(game.game.dir) / "files" / served[0]).read_bytes()
    assert "Mask" in [r.value for r in parse_paloc_file(body).entries]


# ── empty files ─────────────────────────────────────────────────────────

def test_an_empty_file_is_left_out_by_name(game):  # noqa: F811
    """Another mod's copy of the file is served then."""
    from cdumm.engine.delta_engine import load_entry_delta, save_entry_delta
    game.mod({THING: b"good"}, "Good", 5)
    bad = game.mod({THING: b"x"}, "Hollow", 1)
    # stored empty, as the import of a 0-byte file does
    (stored,), = game.db.connection.execute(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = ?", (bad,))
    _x, meta = load_entry_delta(Path(stored))
    save_entry_delta(b"", meta, Path(stored))
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    (served,) = [n for n in _names(game) if n.endswith("thing.prefab")]
    assert (RA.runtime_dir(game.game.dir) / "files" / served
            ).read_bytes() == b"good"
    (msg,) = [m for m in said if "empty (0 bytes)" in m]
    assert msg.startswith("'Hollow' was installed without ")
    assert "thing.prefab: " in msg


def _stored(game, mod_id: int) -> Path:  # noqa: F811
    (path,), = game.db.connection.execute(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = ?", (mod_id,))
    return Path(path)


def test_an_empty_file_stops_no_install_in_place(
        game, monkeypatch):  # noqa: F811
    """With no other file for that archive, the archive itself was taken for
    a changed one, and the in-place plan refused every mod."""
    from cdumm.engine import inplace_install as IP
    from cdumm.engine.apply_engine import ApplyWorker
    from cdumm.engine.delta_engine import load_entry_delta, save_entry_delta
    from cdumm.storage.config import Config
    monkeypatch.setattr(RA, "unsupported_build_message", lambda _build: None)
    path = _stored(game, game.mod({THING: b"x"}, "Hollow", 1))
    save_entry_delta(b"", load_entry_delta(path)[1], path)
    game.mod({"a.field.json": _f3("Table")}, "Table", 3)
    Config(game.db).set(IP.SETTING_KEY, "true")
    Config(game.db).set(RA.SETTING_KEY, "false")
    errors: list[str] = []
    said: list[str] = []
    w = ApplyWorker(game.game.dir, game.game.cdmods / "vanilla",
                    game.game.db_path)
    w.error_occurred.connect(errors.append)
    w.warning.connect(said.append)
    w.run()
    assert errors == []
    assert sum("empty (0 bytes)" in m for m in said) == 1


@pytest.mark.parametrize("body", [
    b"ENTR", b"ENTR\x01\x00", b"ENTR\x02\0\0\0[]", b"", b"\0" * 300],
    ids=["head", "short", "odd-list", "nothing", "zeros"])
def test_a_cut_short_stored_file_stops_nobody(game, body):  # noqa: F811
    for name, prio in (("Cut", 1), ("Whole", 5)):
        path = _stored(game, game.mod({THING: name.encode()}, name, prio))
        if name == "Cut":
            path.write_bytes(body)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    assert any("Cut" in m for m in said), said


def test_an_empty_file_in_an_archive_is_no_base_for_a_patch(
        tmp_path):
    from cdumm.archive.overlay_builder import build_overlay
    from cdumm.engine.apply_engine import collect_paz_dir_overrides
    from cdumm.storage.database import Database
    db = Database(tmp_path / "c.db")
    db.initialize()
    for mod_id, prio, body in ((1, 1, b""), (2, 2, b"good")):
        paz, pamt, _ = build_overlay([(body, {
            "entry_path": THING, "pamt_dir": "0036", "compression_type": 0})],
            game_dir=None)
        db.connection.execute(
            "INSERT INTO mods (id, name, mod_type, enabled, priority) "
            "VALUES (?, ?, 'paz', 1, ?)", (mod_id, f"M{mod_id}", prio))
        for kind, data in (("paz", paz), ("pamt", pamt)):
            f = tmp_path / f"{mod_id}_0.{kind}.newfile"
            f.write_bytes(data)
            db.connection.execute(
                "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
                "is_new) VALUES (?, ?, ?, 1)",
                (mod_id, f"0036/0.{kind}", str(f)))
    db.connection.commit()
    try:
        got = {who: {v["mod_name"] for v in collect_paz_dir_overrides(
            db, skip_empty=who).values()} for who in (False, True)}
    finally:
        db.close()
    assert got == {False: {"M1"}, True: {"M2"}}


# ── the list of character parts ─────────────────────────────────────────

def test_a_part_list_that_does_not_read_is_no_mod(game):  # noqa: F811
    r = game.drop({FULL: _whole()[:-1]}, "Broken")
    assert r.mod_id is None and r.content_refused
    assert f"installs only {P.FILE}" in r.error
    assert "can't be read (no text where one belongs" in r.error
    assert game.cards() == []


def test_a_part_list_that_does_not_read_is_left_off_the_card(
        game):  # noqa: F811
    r = game.drop({FULL: b"junk", THING: b"modded"}, "Two")
    assert r.error is None, r.error
    assert f"Left out: the mod's copy of {P.FILE} can't be read" in r.info
    assert "other files are not affected" in r.info
    paths = [p for (p,) in game.db.connection.execute(
        "SELECT entry_path FROM mod_deltas WHERE mod_id = ?", (r.mod_id,))]
    assert paths and not any(p.endswith(".pappt") for p in paths)


def test_a_part_list_is_not_judged_by_an_old_layout(game):  # noqa: F811
    """After a game update changed the file, a new mod isn't called broken
    and an old one isn't left out."""
    from cdumm.archive.overlay_builder import build_overlay
    from tests.test_part_prefab_rows_207 import DATA
    old = game.mod({FULL: _whole()}, "Old", 5)
    paz, pamt, _ = build_overlay([(b"\2" + DATA[1:], {
        "entry_path": FULL, "pamt_dir": "0009", "compression_type": 2,
        "encrypted": True})], game_dir=None)
    (game.game.dir / "0009" / "0.paz").write_bytes(paz)
    (game.game.dir / "0009" / "0.pamt").write_bytes(pamt)
    r = game.drop({FULL: b"\2" + _whole()[1:]}, "New")
    assert r.error is None and r.mod_id is not None, r.error
    assert _stored(game, r.mod_id).exists() and _stored(game, old).exists()
    entry = [(b"\2", {"entry_path": FULL, "pamt_dir": "0009",
                      "mod_name": "New", "priority": 1})]
    assert P.apply_format3_part_rows(
        game.db, game.game.dir, entry) == (entry, [])


def test_a_part_list_is_not_judged_by_an_old_backup(game):  # noqa: F811
    old = game.game.cdmods / "vanilla" / "0009"
    shutil.copytree(game.game.dir / "0009", old, dirs_exist_ok=True)
    paz, pamt, _ = build_overlay([(b"\2" + _whole()[1:], {
        "entry_path": FULL, "pamt_dir": "0009", "compression_type": 2,
        "encrypted": True})], game_dir=None)
    (game.game.dir / "0009" / "0.paz").write_bytes(paz)
    (game.game.dir / "0009" / "0.pamt").write_bytes(pamt)
    r = game.drop({FULL: b"\2" + _whole()[1:]}, "New")
    assert r.mod_id and not r.error


def test_a_part_list_another_program_has_open(game, monkeypatch):  # noqa: F811
    real = Path.unlink

    def unlink(self, missing_ok=False):
        if self.suffix == ".entr":
            raise PermissionError(13, "in use")
        real(self, missing_ok=missing_ok)
    monkeypatch.setattr(Path, "unlink", unlink)
    r = game.drop({FULL: b"junk", THING: b"modded"}, "Two")
    assert r.error is None and "can't be read" in r.info
    assert not game.db.connection.in_transaction


# ── XML changes ─────────────────────────────────────────────────────────

UI = "gamedata/zzui.xml"


@pytest.mark.parametrize(("suffix", "text", "bad"), [
    (".merge", '<xml-merge><!-- mine --><Item Key="a" v="9"/></xml-merge>',
     None),
    (".merge", '<!-- mine --><Items><!-- b --><Item Key="a" v="9"/></Items>',
     None),
    (".merge", '<Items><?x y?><Item Key="a" v="9"/></Items>', None),
    (".patch", ('<xml-patch><?x y?><set find="Item" key="a" attr="v" '
                'value="9"/></xml-patch>'), None),
    (".patch", json.dumps({"operations": [
        {"op": "set-attr", "xpath": "//Item", "attribute": 5,
         "value": "9"}]}), "'attribute' isn't text"),
    (".patch", '{"operations": 5}', "Empty or invalid patch file"),
    (".merge", '<xml-merge><Item Key="a" v="9"/><Item Key="b"/>x</xml-merge>',
     None),
    (".merge", '<Items><Item Key="a" v="9"/><New/>x</Items>', None),
    (".merge", "<Items><!-- caf\udce9 --></Items>", "utf-8"),
    (".merge", "<Items><Item", "can't be read")],
    ids=["comment", "in-section", "instruction", "patch-instruction",
         "number", "no-list", "stray-text", "stray-text-no-key",
         "not-utf-8", "cut-short"])
def test_an_odd_xml_change_stops_nobody(
        game, suffix, text, bad):  # noqa: F811
    _archive(game.game.dir, "0012", [(
        UI, b'<Root><Items><Item Key="a" v="1"/></Items></Root>')])
    path = _stored(game, game.mod(
        {UI + suffix: '<xml-merge><Item Key="a" v="2"/></xml-merge>'
         if suffix == ".merge" else
         '<xml-patch><set find="Item" key="a" attr="v" value="2"/>'
         '</xml-patch>'}, "Xml", 1))
    path.write_text(text, encoding="utf-8", errors="surrogateescape")
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    got = [q for q in RA.runtime_dir(game.game.dir).rglob("zzui.xml")]
    if bad is None:
        assert b'v="9"' in got[0].read_bytes() and said == []
    else:
        (msg,) = said
        assert got == [] and bad in msg
        assert msg.startswith(f"'Xml' was installed without 0012/{UI}")


# ── stored patches of whole archives ────────────────────────────────────

def _archive_patch(game, name: str, data: bytes, prio: int,  # noqa: F811
                   index: bytes | None = None) -> None:
    con = game.db.connection
    mid = con.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) "
        "VALUES (?, 'paz', 1, ?)", (name, prio)).lastrowid
    for file, patch in (("0.paz", data), ("0.pamt", index)):
        if patch is None:
            continue
        p = game.tmp / f"{name}-{file}.bsdiff"
        p.write_bytes(patch)
        con.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, is_new) VALUES (?, ?, ?, 0, 1, 0)",
            (mid, f"0008/{file}", str(p)))
    con.commit()


def _changed_archive(game) -> tuple[bytes, bytes, int]:  # noqa: F811
    old = (game.game.dir / "0008" / "0.paz").read_bytes()
    at = old.index(PREFAB)
    return old, old[:at] + b"#" + old[at + 1:], at


@pytest.mark.parametrize("cut", [4, 6, 12, 20])
def test_a_cut_short_byte_patch_stops_nobody(game, cut):  # noqa: F811
    from cdumm.engine.delta_engine import _make_sparse_patch
    at = _changed_archive(game)[2]
    _archive_patch(game, "Cut", _make_sparse_patch([(at, b"#")])[:cut], 1)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    (msg,) = said
    assert "Mod 'Cut'" in msg and "cut short" in msg


def test_the_next_mods_archive_is_used_when_the_first_is_damaged(
        game):  # noqa: F811
    import bsdiff4
    old, new, _ = _changed_archive(game)
    whole = bsdiff4.diff(old, new)
    _archive_patch(game, "Damaged", whole[:40], 1)
    _archive_patch(game, "Good", whole, 2)
    _t, said = game.apply()
    (served,) = RA.runtime_dir(game.game.dir).rglob("thing.prefab")
    assert served.read_bytes() == b"#" + PREFAB[1:]
    assert "Mod 'Damaged'" in "".join(said)
    assert not any("move it higher" in m for m in said)


def _longer(game, body: bytes, gap: int) -> tuple[bytes, bytes]:  # noqa: F811
    """Patches that put ``body`` at the end of the archive, as its prefab,
    and point the archive's index there."""
    import bsdiff4

    from cdumm.archive.paz_parse import parse_pamt
    from cdumm.engine.apply_engine import _apply_pamt_entry_update
    d = game.game.dir / "0008"
    paz, pamt = (d / "0.paz").read_bytes(), (d / "0.pamt").read_bytes()
    entry = next(e for e in parse_pamt(str(d / "0.pamt"), paz_dir=str(d))
                 if e.path.endswith("thing.prefab"))
    new = paz + b"\0" * gap + body
    index = bytearray(pamt)
    _apply_pamt_entry_update(index, {
        "entry": entry, "new_comp_size": len(body),
        "new_offset": len(new) - len(body), "new_orig_size": len(body),
        "new_paz_size": len(new)})
    return bsdiff4.diff(paz, new), bsdiff4.diff(pamt, bytes(index))


@pytest.mark.parametrize("second", [True, False])
def test_a_damaged_archives_index_is_left_out_with_it(
        game, second):  # noqa: F811
    paz, index = _longer(game, b"first", 16)
    _archive_patch(game, "Damaged", paz[:40], 1, index)
    if second:
        paz, index = _longer(game, b"the second", 64)
        _archive_patch(game, "Good", paz, 2, index)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    assert [m for m in said if "Mod 'Damaged'" in m] and len(said) == 1
    assert [q.read_bytes() for q in RA.runtime_dir(
        game.game.dir).rglob("thing.prefab")] == [b"the second"] * second


def test_a_damaged_mods_place_is_not_the_next_mods(game):  # noqa: F811
    """The next mod's archive took the damaged one's place in the load
    order, and won over the mods between them."""
    import bsdiff4
    old, new, _ = _changed_archive(game)
    whole = bsdiff4.diff(old, new)
    _archive_patch(game, "Damaged", whole[:40], 1)
    _archive_patch(game, "Last", whole, 9)
    paz, pamt, _ = build_overlay([(b"mine", {
        "entry_path": "thing.prefab", "pamt_dir": "0036",
        "compression_type": 0})], game_dir=game.game.dir)
    game.mod({"0036/0.paz": bytes(paz), "0036/0.pamt": bytes(pamt)}, "Mid", 5)
    game.apply()
    (served,) = RA.runtime_dir(game.game.dir).rglob("thing.prefab")
    assert served.read_bytes() == b"mine"


@pytest.mark.parametrize("cut", [14, 22])
def test_a_cut_short_patch_beside_one_that_grows_the_archive(
        game, cut):  # noqa: F811
    from cdumm.engine.delta_engine import _make_sparse_patch
    old, _, at = _changed_archive(game)
    _archive_patch(game, "Grow", _make_sparse_patch(
        [(0, old[:1]), (len(old), b"\0" * 16)]), 1)
    _archive_patch(game, "Cut", _make_sparse_patch([(at, b"####")])[:cut], 2)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    (msg,) = said
    assert "Mod 'Cut'" in msg and "cut short" in msg


def test_a_damaged_patch_raises_nothing_but_value_error(tmp_path):
    import bsdiff4

    from cdumm.engine import delta_engine as DE
    old = bytes(range(256)) * 8
    whole = bsdiff4.diff(old, old[:900] + b"#" + old[901:] + b"end")
    for i in range(8, len(whole)):
        bad = bytearray(whole)
        bad[i] ^= 0xff
        with contextlib.suppress(ValueError):
            DE.apply_delta(old, bytes(bad))
    sparse = DE._make_sparse_patch([(5, b"abc"), (1 << 40, b"d")])
    big = tmp_path / "big.bsdiff"
    for bad in (sparse, *(sparse[:n] for n in range(4, 23))):
        big.write_bytes(bad)
        with pytest.raises(ValueError, match="stored patch is"):
            DE.apply_delta(old, bad)
        with pytest.raises(ValueError, match="stored patch is"):
            DE._apply_sparse_patch_streaming(old, big)
    good = DE._make_sparse_patch([(5, b"abc"), (len(old) + 2, b"d")])
    big.write_bytes(good)
    want = old[:5] + b"abc" + old[8:] + b"\0\0d"
    assert DE.apply_delta(old, good) == want
    assert DE._apply_sparse_patch_streaming(old, big) == want


def test_a_texture_mod_may_have_a_comma_in_its_name(game):  # noqa: F811
    """Its name was split there, so its textures weren't found to be the
    reason for its texture index, and the index refused every mod."""
    import struct

    from tests.test_runtime_apply import _make_minimal_pathc
    tex = "character/texture/zz.dds"
    head = bytearray(128)
    head[:4] = b"DDS "
    struct.pack_into("<7I", head, 4, 124, 0x81007, 8, 8, 32, 0, 1)
    struct.pack_into("<2I4s", head, 76, 32, 4, b"DXT1")
    struct.pack_into("<I", head, 108, 0x1000)
    (game.game.dir / "meta").mkdir(exist_ok=True)
    (game.game.dir / "meta" / "0.pathc").write_bytes(
        _make_minimal_pathc(["character/texture/aa.dds"]))
    game.mod({tex: bytes(head) + b"\1" * 32}, "Red, White Armor", 1)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"] and said == []
    assert list(RA.runtime_dir(game.game.dir).rglob("zz.dds"))


# ── stored JSON files ───────────────────────────────────────────────────

DEEP = "[" * 100_000 + "]" * 100_000


@pytest.mark.parametrize("text", [
    "[]", "5", '{"patches": 5}', '{"patches": [null]}',
    '{"patches": [{"game_file": "x", "changes": [3]}]}',
    '{"patches": [{"game_file": 5}]}', '{"patches": [{"game_file": ["x"]}]}',
    DEEP,
    '{"patches": ' + DEEP + "}"],
    ids=["list", "number", "no-list", "null-patch", "no-change",
         "number-file", "list-file", "deep",
         "deep-patches"])
def test_a_damaged_stored_file_is_named_and_the_rest_installs(
        game, text):  # noqa: F811
    _raw_mod(game, "Damaged", text)
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    (msg,) = [m for m in said if "Damaged" in m]
    assert msg.startswith("The stored JSON file of 'Damaged' is missing or "
                          "can't be read")


def test_patches_may_be_null(game):  # noqa: F811
    _raw_mod(game, "Nothing", '{"patches": null}')
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    assert _tail(game.apply()[0]) == ["z1"]


def test_a_stored_file_is_read_as_a_mod(tmp_path):
    from cdumm.engine.mod_json import load_mod_json
    p = tmp_path / "m.json"
    p.write_text('{"name": "x", "patches": [{"game_file": "a"}, {"changes": '
                 'null}]}', encoding="utf-8-sig")
    assert load_mod_json(p) == {"name": "x", "patches": [
        {"game_file": "a", "changes": []}, {"changes": []}]}


def test_a_card_of_changes_nobody_can_read_is_named(game):  # noqa: F811
    """An older CDUMM stored it; the import refuses it now."""
    d = json.loads(_f3("Odd"))
    d["intents"] = [{"op": "set", "match": [], "field": "x", "new": 1}]
    _raw_mod(game, "Odd", json.dumps(d))
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    text = "\n".join(said)
    assert "Format 3 mod 'Odd' was left out: " in text
    assert "invalid 'match' selector" in text
    assert "no game changes" not in text and "Fix Everything" not in text


# ── CDUMM's backup folder ───────────────────────────────────────────────

def test_a_deleted_backup_folder_costs_no_change(game):  # noqa: F811
    """The tables are read from the game then, when it is unchanged."""
    from tests.test_game_source import _snapshot
    game.mod({"a.field.json": _with_table("A", _new("z1"))}, "A", 1)
    _snapshot(game.db, game.game.dir)
    from cdumm.engine import json_patch_handler as J
    J._pamt_index_cache.clear()
    shutil.rmtree(game.game.cdmods / "vanilla", ignore_errors=True)
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    assert any("formationinfo" in n for n in _names(game)), said
    assert not any("could not" in m or "no game changes" in m for m in said)


# ── a preset pack's note ────────────────────────────────────────────────

def test_the_note_on_presets_is_worked_out_beside_the_window(
        game, monkeypatch):  # noqa: F811
    """It reads the game's tables for seconds, and froze the window."""
    from cdumm.engine import import_handler as I
    from cdumm.engine.variant_handler import import_multi_variant
    from cdumm.gui import fluent_window as W
    where: list = []

    def note(db, mid, doc, _dir) -> str:
        where.append(threading.current_thread())
        (cards,), = db.connection.execute("SELECT COUNT(*) FROM mods")
        return f"{len(doc['patches'])} patch(es) of mod {mid}, {cards} card(s)"
    monkeypatch.setattr(I, "_table_patch_note", note)
    presets = []
    for n in "ab":
        p = game.tmp / f"{n}.json"
        p.write_text(_byte_patch(n), encoding="utf-8")
        presets.append((p, json.loads(p.read_text(encoding="utf-8"))))
    res = import_multi_variant(
        presets, game.tmp / "Pack.zip", game.game.dir,
        game.game.cdmods / "mods", game.db,
        initial_selection={presets[0][0]}, note=False)
    assert where == [] and res["info"] == ""
    done = threading.Event()
    told: list[str] = []
    monkeypatch.setattr(W, "_tell_parts_lost",
                        lambda _win, note: told.append(note))
    win = SimpleNamespace(
        _db=game.db, _game_dir=game.game.dir,
        _dispatcher=SimpleNamespace(call=lambda f, *a: (f(*a), done.set())))
    W._tell_table_note(win, res)
    assert done.wait(20)
    assert told == [f"1 patch(es) of mod {res['mod_id']}, 1 card(s)"]
    assert where[0] is not threading.main_thread()


# ── what the player reads ───────────────────────────────────────────────

@pytest.mark.parametrize("lang", sorted(
    p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json") if p.stem != "en"))
def test_the_new_texts_are_translated(lang):
    why = "it doesn't start like the game's own file"
    try:
        i18n.load(lang)
        for text in (
                *(f"{a} can't be read ({why}).{b}" for a, b in (
                    ((f"'My; Mod' was installed without {P.FILE}: the mod's "
                      f"copy of this file"), ""),
                    (f"This mod installs only {P.FILE}, and its copy", ""),
                    (f"Left out: the mod's copy of {P.FILE}",
                     " The mod's other files are not affected."),
                    (f"Left out: the mod's copy of {P.FILE}",
                     (" The mod's card holds nothing else, so it does "
                      "nothing.")))),
                ("'My; Mod' was installed without 0009/a.xml: the mod's "
                 "copy of this file is empty (0 bytes)."),
                "Format 3 mod 'My; Mod' was left out: x"):
            out = i18n.localize(text)
            assert out != text
            for word in ("installed", "without", "copy", "Left out"):
                assert word not in out, out
    finally:
        i18n.load("en")
