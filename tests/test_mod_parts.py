"""A pack with a required part and optional byte patches made for that
part's files installs as one mod, holding what the player ticked."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from cdumm.engine import inplace_install as ip
from cdumm.engine import mod_parts as mp
from cdumm.engine.import_handler import detect_format, import_from_folder
from cdumm.engine.mod_manager import ModManager
from cdumm.engine.mod_source_path import resolve_reimport_source
from cdumm.engine.snapshot_manager import SnapshotManager
from cdumm.engine.temp_workspace import make_temp_dir
from cdumm.storage.database import Database
from tests.test_inplace_install import Game, _apply, _revert

RAW = "0008/gamedata/notes.bin"


@pytest.fixture
def game(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    from cdumm.engine import json_patch_handler as jph
    jph._pamt_index_cache.clear()
    return Game(tmp_path)


def main_bytes(game) -> bytes:
    body = bytearray(game.bodies["raw"][4])
    body[100:140] = b"\x11" * 40
    return bytes(body)


def toggle(offset: int, original: bytes, patched: bytes,
           game_file="gamedata/notes.bin", **extra) -> dict:
    return {"name": "made up", "patches": [{
        "game_file": game_file, "signature": "", "changes": [
            {"offset": offset, "original": original.hex(),
             "patched": patched.hex()}], **extra}]}


def make_pack(root: Path, game, toggles: dict[str, dict],
              *, main="Main (required)") -> Path:
    pack = root / "Made Up Pack"
    f = pack / main / "files" / RAW
    f.parent.mkdir(parents=True)
    f.write_bytes(main_bytes(game))
    (pack / main / "modinfo.json").write_text(json.dumps(
        {"title": main, "version": "1.0", "author": "Nobody"}), "utf-8")
    for name, data in toggles.items():
        (pack / name).mkdir()
        (pack / name / f"{name}.json").write_text(json.dumps(data), "utf-8")
    return pack


#: three toggles that touch each other's bytes but share none
def three() -> dict[str, dict]:
    return {f"Toggle {n}": toggle(100 + 4 * i, b"\x11" * 4, bytes([n] * 4))
            for i, n in enumerate((0x21, 0x22, 0x23))}


NAMES = ["Toggle 33", "Toggle 34", "Toggle 35"]


def install(game, db, pack: Path, ticked, existing=None):
    choice = mp.write_choice(
        make_temp_dir(mp.CHOICE_TEMP) / mp.PARTS_FILE, ticked, root=pack,
        title="Made Up Pack")
    assert detect_format(choice) == "parts"
    return mp.import_pack(choice, game.dir, db, SnapshotManager(db),
                          game.cdmods / "deltas", existing_mod_id=existing)


def test_required_part_is_found_and_always_in(game, tmp_path):
    pack = mp.read_pack(
        make_pack(tmp_path / "wrapper", game, three()).parent)
    assert [(p.name, p.required) for p in pack.parts] == [
        ("Main (required)", True), *((n, False) for n in NAMES)]
    assert [p.name for p in pack.picked(["toggle 35"])] == [
        "Main (required)", "Toggle 35"]


def test_toggles_alone_are_still_refused(game, tmp_path):
    """The reason this is needed: the game's own file doesn't hold the
    bytes an optional part expects."""
    pack = make_pack(tmp_path, game, three())
    db = game.db()
    res = import_from_folder(pack / NAMES[0], game.dir, db,
                             SnapshotManager(db), game.cdmods / "deltas")
    assert "don't match" in (res.error or "")
    db.close()


def test_several_toggles_apply_together_and_revert(game, tmp_path):
    db = game.db()
    pack = make_pack(tmp_path, game, three())
    before = sorted(p.relative_to(pack) for p in pack.rglob("*"))
    res = install(game, db, pack, [NAMES[0], NAMES[2]])
    assert res.error is None, res.error
    assert sorted(p.relative_to(pack) for p in pack.rglob("*")) == before
    assert db.connection.execute(
        "SELECT id, name, configurable FROM mods").fetchall() == [
        (res.mod_id, "Made Up Pack", 1)]
    assert [(p["filename"], p["enabled"]) for p in
            mp.installed_parts(db, res.mod_id)] == [
        ("Main (required)", True), (NAMES[0], True), (NAMES[1], False),
        (NAMES[2], True)]
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    errors, _w, done = _apply(game)
    assert errors == [] and done
    want = bytearray(main_bytes(game))
    want[100:104] = b"\x21" * 4
    want[108:112] = b"\x23" * 4
    assert game.read_entry("raw") == bytes(want)
    errors, _w, done = _revert(game)
    assert errors == [] and done
    assert game.hashes() == game.pristine


def test_the_choice_is_changed_and_kept_on_reimport(game, tmp_path):
    db = game.db()
    pack = make_pack(tmp_path, game, three())
    mid = install(game, db, pack, [NAMES[0]]).mod_id
    kept = game.cdmods / "sources" / str(mid)
    # from the mod's own copy, as the settings panel does
    res = install(game, db, kept, [NAMES[1], NAMES[2]], existing=mid)
    assert res.error is None and res.mod_id == mid
    mod = {"id": mid, "source_path": str(kept), "configurable": 1}
    source = resolve_reimport_source(mod, game.dir)
    assert Path(source) == kept / mp.PARTS_FILE
    res = mp.import_pack(Path(source), game.dir, db, SnapshotManager(db),
                         game.cdmods / "deltas", existing_mod_id=mid)
    assert res.error is None and res.mod_id == mid
    assert [p["filename"] for p in mp.installed_parts(db, mid)
            if p["enabled"]] == ["Main (required)", NAMES[1], NAMES[2]]
    assert (kept / NAMES[0]).is_dir()       # the whole pack stays
    assert db.connection.execute(
        "SELECT COUNT(*) FROM mods").fetchone() == (1,)
    db.close()


def test_a_pack_that_cannot_be_stored_yet_is_put_in_at_the_next_start(
        game, tmp_path, monkeypatch):
    """Neither the new copy nor the old folder would go to sources/<id>:
    both are kept, and the next start puts the new one there."""
    db = game.db()
    pack = make_pack(tmp_path, game, three())
    mid = install(game, db, pack, [NAMES[0]]).mod_id
    kept = game.cdmods / "sources" / str(mid)
    real = os.replace

    def held_open(a, b):
        if Path(b) == kept:
            raise PermissionError(13, "in use", str(a))
        real(a, b)
    with monkeypatch.context() as m:
        m.setattr(os, "replace", held_open)
        res = install(game, db, pack, [NAMES[1]], existing=mid)
    assert res.error is None and not kept.exists()

    ModManager(db, game.cdmods / "deltas").cleanup_orphaned_deltas()

    assert [p.name for p in kept.parent.iterdir()] == [str(mid)]
    assert NAMES[1] in (kept / mp.PARTS_FILE).read_text("utf-8")
    assert (kept / NAMES[0]).is_dir()
    db.close()


def test_startup_scan_leaves_the_pack_alone(game, tmp_path):
    from cdumm.engine.configurable_scanner import scan_configurable_mods
    db = game.db()
    mid = install(game, db, make_pack(tmp_path, game, three()), []).mod_id
    scan_configurable_mods(db, game.cdmods / "sources")
    assert db.connection.execute(
        "SELECT configurable FROM mods WHERE id = ?", (mid,)
    ).fetchone() == (1,)
    assert (game.cdmods / "sources" / str(mid) / mp.PARTS_FILE).is_file()
    db.close()


@pytest.mark.parametrize(("data", "says"), [
    # not in the required part's file
    (toggle(100, b"\x12" * 4, b"\x21" * 4), "aren't in this mod's copy"),
    # there, but at another place: no searching for it
    (toggle(300, b"\x11" * 4, b"\x21" * 4), "aren't in this mod's copy"),
    # would move everything after it
    (toggle(100, b"\x11" * 4, b"\x21" * 5), "can't be made"),
    # clashes with Toggle 33 on half of its bytes
    (toggle(102, b"\x11" * 4, b"\x29" * 4), "can't be combined"),
])
def test_what_does_not_fit_is_refused(game, tmp_path, data, says):
    db = game.db()
    pack = make_pack(tmp_path, game, {**three(), "Toggle X": data})
    mid = install(game, db, pack, [NAMES[0]]).mod_id
    deltas = db.connection.execute("SELECT * FROM mod_deltas").fetchall()
    res = install(game, db, pack, [NAMES[0], "Toggle X"], existing=mid)
    assert says in res.error and "Toggle X" in res.error
    # the installed choice is untouched
    assert db.connection.execute(
        "SELECT * FROM mod_deltas").fetchall() == deltas
    assert [p["filename"] for p in mp.installed_parts(db, mid)
            if p["enabled"]] == ["Main (required)", NAMES[0]]
    assert not list((game.cdmods / "sources").glob(".parts-*"))
    db.close()


def test_a_part_changing_another_file_joins_the_same_mod(game, tmp_path):
    """One toggle for the required part's file, one for a game file the
    pack doesn't ship: one row, both applied."""
    db = game.db()
    lz4 = game.change("lz4", 4000, b"\x07\x00\x00\x00")
    pack = make_pack(tmp_path, game, {
        **three(), "Region": {"name": "r", "patches": [
            {"game_file": game.path("lz4"), "changes": [lz4]}]}})
    res = install(game, db, pack, [NAMES[0], "Region"])
    assert res.error is None, res.error
    assert db.connection.execute(
        "SELECT COUNT(*) FROM mods").fetchone() == (1,)
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    errors, _w, done = _apply(game)
    assert errors == [] and done
    assert game.read_entry("raw")[100:104] == b"\x21" * 4
    assert game.read_entry("lz4")[4000:4004] == b"\x07\x00\x00\x00"
    # unticking it takes the change away again
    db = Database(game.db_path)
    db.initialize()
    mid = res.mod_id
    res = install(game, db, pack, [NAMES[0]], existing=mid)
    assert res.error is None, res.error
    assert db.connection.execute(
        "SELECT json_source FROM mods WHERE id = ?", (mid,)
    ).fetchone() == (None,)
    db.close()
    assert _apply(game)[0] == []
    assert game.read_entry("lz4") == game.bodies["lz4"][4]
    assert game.read_entry("raw")[100:104] == b"\x21" * 4


def test_a_version_without_parts_ends_the_choice(game, tmp_path):
    db = game.db()
    mid = install(game, db, make_pack(tmp_path, game, three()), []).mod_id
    plain = tmp_path / "plain" / "files" / RAW
    plain.parent.mkdir(parents=True)
    plain.write_bytes(main_bytes(game))
    (tmp_path / "plain" / "mod.json").write_text(
        json.dumps({"modinfo": {"title": "Made Up Pack"}}), "utf-8")

    def run(folder):
        return mp.updating_without_parts(db, mid, lambda: import_from_folder(
            folder, game.dir, db, SnapshotManager(db),
            game.cdmods / "deltas", existing_mod_id=mid))
    empty = tmp_path / "empty"
    empty.mkdir()
    assert run(empty).error
    assert mp.installed_parts(db, mid)
    assert run(tmp_path / "plain").error is None
    assert mp.installed_parts(db, mid) == []
    assert not (game.cdmods / "sources" / str(mid) / mp.PARTS_FILE).exists()
    db.close()


def test_a_toggle_on_a_required_json_part(game, tmp_path):
    """The required part may be a byte patch itself; an optional one that
    expects its result is made on top of it."""
    pack = tmp_path / "Made Up Pack"
    pack.mkdir()
    base = game.change("raw", 200, b"\x31" * 8)
    (pack / "Main (required).json").write_text(json.dumps(
        {"patches": [{"game_file": game.path("raw"), "changes": [base]}]}),
        "utf-8")
    (pack / "Extra.json").write_text(json.dumps(
        toggle(202, b"\x31" * 2, b"\x32" * 2)), "utf-8")
    db = game.db()
    res = install(game, db, pack, ["Extra.json"])
    assert res.error is None, res.error
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()
    assert _apply(game)[0] == []
    assert game.read_entry("raw")[200:208] == b"\x31\x31\x32\x32" + b"\x31" * 4


def test_the_workers_install_reimport_and_update_a_pack(
        game, tmp_path, monkeypatch):
    from cdumm import worker_process as wp
    said: list[dict] = []
    monkeypatch.setattr(wp, "_emit", said.append)
    game.db().close()
    args = (str(game.dir), str(game.db_path), str(game.cdmods / "deltas"))
    pack = make_pack(tmp_path, game, three())
    choice = mp.write_choice(make_temp_dir(mp.CHOICE_TEMP)
                             / mp.PARTS_FILE, [NAMES[1]],
                             root=pack, title="Made Up Pack")

    wp._run_import(str(choice), *args)
    assert said[-1]["type"] == "done", said[-1]
    mid = said[-1]["mod_id"]

    kept = game.cdmods / "sources" / str(mid) / mp.PARTS_FILE
    todo = tmp_path / "todo.txt"
    todo.write_text(f"{mid}\t{kept}\n", "utf-8")
    wp._run_reimport_batch(str(todo), *args)
    assert [m["error"] for m in said if m["type"] == "batch_item"] == [None]

    def ticked() -> list[str]:
        db = Database(game.db_path)
        db.initialize()
        try:
            return [p["filename"] for p in mp.installed_parts(db, mid)
                    if p["enabled"]]
        finally:
            db.close()
    assert ticked() == ["Main (required)", NAMES[1]]

    # an update that is a plain mod: the pack's file must not be read again
    wp._run_import(str(pack / "Main (required)"), *args,
                   existing_mod_id=str(mid))
    assert said[-1]["type"] == "done", said[-1]
    assert ticked() == [] and not kept.exists()


def _switch_on(db) -> None:
    db.connection.execute("UPDATE mods SET enabled = 1")
    db.connection.commit()
    db.close()


def _signed(game) -> tuple[bytes, bytes, int]:
    """The required part's file, eight bytes found in it once, and the
    place after them."""
    body = main_bytes(game)
    at = next(i for i in range(900, 1500)
              if body.count(body[i:i + 8]) == 1)
    return body, body[at:at + 8], at + 8


def _signature_pack(tmp_path, game, signature: bytes, changes) -> mp.Pack:
    data = {"patches": [{
        "game_file": "gamedata/notes.bin", "signature": signature.hex(),
        "changes": [{"offset": o, "original": old.hex(), "patched": "ff"}
                    for o, old in changes]}]}
    return mp.read_pack(make_pack(tmp_path, game, {"Signed": data}))


def _made(pack: mp.Pack, out: Path) -> bytes:
    done = mp.compose(pack, pack.picked(["Signed"]), out)
    return next((done.folder / "files").rglob("*.bin")).read_bytes()


def test_a_signed_patch_is_made_in_one_place(game, tmp_path):
    body, sig, base = _signed(game)
    # bytes that differ between the two places a change could mean
    a, b = [o for o in range(4, 90) if body[o] != body[base + o]][:2]

    after = _signature_pack(tmp_path / "1", game, sig, [
        (o, body[base + o:base + o + 1]) for o in (a, b)])
    want = bytearray(body)
    want[base + a] = want[base + b] = 0xFF
    assert _made(after, tmp_path / "o1") == bytes(want)

    # offsets that don't count from the signature the patch names
    plain = _signature_pack(tmp_path / "2", game, sig, [
        (o, body[o:o + 1]) for o in (a, b)])
    want = bytearray(body)
    want[a] = want[b] = 0xFF
    assert _made(plain, tmp_path / "o2") == bytes(want)

    # one change fits here and the other there: not a match
    split = _signature_pack(tmp_path / "3", game, sig, [
        (a, body[a:a + 1]), (b, body[base + b:base + b + 1])])
    with pytest.raises(mp.PartsRefused, match="'Signed'.*aren't in this mod"):
        _made(split, tmp_path / "o3")


@pytest.mark.parametrize("signature", [
    b"\xde\xad\xbe\xef" * 2,      # nowhere in the file
    b"\x11" * 4,                   # in it more than once
])
def test_a_signature_that_marks_no_place_is_refused(
        game, tmp_path, signature):
    body = main_bytes(game)
    pack = _signature_pack(tmp_path, game, signature, [(4, body[4:5])])
    with pytest.raises(mp.PartsRefused, match="'Signed' changes"):
        _made(pack, tmp_path / "out")


def _twice(game, inside: bool, **labels) -> dict:
    """One JSON with two values for one place."""
    if inside:
        path, made = "gamedata/notes.bin", [
            {"offset": 100, "original": "11" * 4, "patched": v * 4}
            for v in ("22", "55")]
    else:
        path, made = game.path("lz4"), [
            game.change("lz4", 4000, bytes([v, 0, 0, 0])) for v in (7, 9)]
    for change, label in zip(made, labels.get("labels", ()), strict=False):
        change["label"] = label
    return {"patches": [{"game_file": path, "changes": made}]}


@pytest.mark.parametrize("inside", [True, False])
def test_a_part_with_a_choice_inside_is_left_to_the_other_windows(
        game, tmp_path, inside):
    pack = make_pack(tmp_path, game, {**three(), "Speed": _twice(
        game, inside, labels=["[x2] speed", "[x5] speed"])})
    assert mp.part_clashes(mp.read_pack(pack)) is None
    db = game.db()
    assert "'Speed'" in install(game, db, pack, ["Speed"]).error
    db.close()


@pytest.mark.parametrize("inside", [True, False])
def test_two_values_for_one_place_without_labels_are_refused(
        game, tmp_path, inside):
    pack = make_pack(tmp_path, game, {"Speed": _twice(game, inside)})
    db = game.db()
    error = install(game, db, pack, ["Speed"]).error
    assert "'Speed' changes the same bytes" in error
    assert "more than once" in error
    db.close()


@pytest.mark.parametrize(("shipped", "named"), [
    ("0008/notes.bin", "gamedata/notes.bin"),
    ("notes.bin", "gamedata/notes.bin"),
    (RAW, "notes.bin"),
    (RAW, "gamedata/binary__/client/notes.bin"),
])
def test_a_toggle_finds_the_file_however_its_path_is_written(
        game, tmp_path, shipped, named):
    pack = make_pack(tmp_path, game, {"Toggle": toggle(
        100, b"\x11" * 4, b"\x21" * 4, game_file=named)})
    files = pack / "Main (required)" / "files"
    if shipped != RAW:
        (files / shipped).parent.mkdir(parents=True, exist_ok=True)
        (files / RAW).rename(files / shipped)
    db = game.db()
    res = install(game, db, pack, ["Toggle"])
    assert res.error is None, res.error
    _switch_on(db)
    errors, warnings, _done = _apply(game)
    assert errors == [] and not any("skipped" in w for w in warnings)
    assert game.read_entry("raw")[100:106] == b"\x21" * 4 + b"\x11" * 2


def test_a_file_that_only_shares_a_name_is_refused(game, tmp_path):
    """Neither path is in the game: they may or may not mean one file."""
    pack = make_pack(tmp_path, game, {"Toggle": toggle(
        0, b"new", b"NEW", game_file="other/fresh.bin")})
    f = pack / "Main (required)" / "files" / "0008" / "made" / "fresh.bin"
    f.parent.mkdir()
    f.write_bytes(b"new")
    db = game.db()
    res = install(game, db, pack, ["Toggle"])
    assert "'Toggle' changes other/fresh.bin" in (res.error or "")
    db.close()


def test_a_part_may_be_one_loose_game_file(game, tmp_path):
    pack = make_pack(tmp_path, game, three())
    (pack / "Menu Extra").mkdir()
    new = game.bodies["xml"][4].replace(b"Sword", b"Spear")
    (pack / "Menu Extra" / "menu.xml").write_bytes(new)
    (pack / "Menu Extra" / "readme.txt").write_text("hello")
    db = game.db()
    res = install(game, db, pack, ["Menu Extra"])
    assert res.error is None and not res.info, (res.error, res.info)
    _switch_on(db)
    assert _apply(game)[0] == []
    assert game.read_entry("xml") == new


def test_a_loose_file_the_game_does_not_have_is_named(game, tmp_path):
    pack = make_pack(tmp_path, game, three())
    (pack / "Menu Extra").mkdir()
    (pack / "Menu Extra" / "nothing.xml").write_bytes(b"<a/>")
    db = game.db()
    res = install(game, db, pack, ["Menu Extra"])
    assert res.error is None and "nothing.xml" in res.info
    db.close()


def test_turning_a_part_off_names_the_plugin_that_stays(game, tmp_path):
    pack = make_pack(tmp_path, game, three())
    (pack / "Camera").mkdir()
    (pack / "Camera" / "MadeUpCam.asi").write_bytes(b"MZ" + bytes(200))
    db = game.db()
    mid = install(game, db, pack, ["Camera"]).mod_id
    (game.dir / "bin64").mkdir(exist_ok=True)
    plugin = game.dir / "bin64" / "MadeUpCam.asi"
    plugin.write_bytes(b"MZ" + bytes(200))
    res = install(game, db, pack, ["Camera", NAMES[0]], existing=mid)
    assert res.error is None and not res.info
    res = install(game, db, pack, [NAMES[0]], existing=mid)
    assert res.error is None and "MadeUpCam.asi" in res.info
    assert "ASI Mods page" in res.info
    # said once, and not for one that is off already
    install(game, db, pack, ["Camera"], existing=mid)
    plugin.rename(plugin.with_name("MadeUpCam.asi.disabled"))
    assert not install(game, db, pack, [], existing=mid).info
    db.close()


def test_the_shared_part_keeps_the_mods_name(game, tmp_path):
    root = tmp_path / "pack"
    f = root / "files" / RAW
    f.parent.mkdir(parents=True)
    f.write_bytes(main_bytes(game))
    for i in (1, 2):
        (root / f"[0{i}] Colour {i}").mkdir()
        (root / f"[0{i}] Colour {i}" / "c.json").write_text(json.dumps(
            toggle(100, b"\x11" * 4, bytes([i] * 4))), "utf-8")
    db = game.db()
    res = install(game, db, root, ["[02] Colour 2"])
    assert res.error is None, res.error
    kept = game.cdmods / "sources" / str(res.mod_id) / mp.PARTS_FILE
    for _again in range(2):
        assert mp.installed_parts(db, res.mod_id)[0]["label"] == (
            "Made Up Pack")
        assert mp.import_pack(
            kept, game.dir, db, SnapshotManager(db), game.cdmods / "deltas",
            existing_mod_id=res.mod_id).error is None
    db.close()


def test_a_failed_file_import_leaves_nothing_behind(
        game, tmp_path, monkeypatch):
    from cdumm.engine import import_handler as ih
    pack = make_pack(tmp_path, game, {"Region": {"patches": [{
        "game_file": game.path("lz4"),
        "changes": [game.change("lz4", 4000, b"\x07\x00\x00\x00")]}]}})
    db = game.db()

    def locked(*_a, **_k):
        raise PermissionError("made up")
    monkeypatch.setattr(ih, "import_from_folder", locked)
    with pytest.raises(PermissionError):
        install(game, db, pack, ["Region"])
    assert db.connection.execute("SELECT COUNT(*) FROM mods").fetchone() == (
        0,)
    assert db.connection.execute(
        "SELECT COUNT(*) FROM mod_deltas").fetchone() == (0,)
    assert [p for d in ("mods", "sources", "deltas")
            for p in (game.cdmods / d).rglob("*") if p.is_file()] == []
    db.close()


def test_a_mods_own_choice_file_points_nowhere_else(game, tmp_path):
    """A mod can ship a cdumm_parts.json. Only CDUMM's own says where the
    pack is; one that came with a mod means the folder it lies in."""
    pack = make_pack(tmp_path / "mod", game, three())
    secret = make_pack(tmp_path / "elsewhere", game, three(),
                       main="Not yours (required)")
    mp.write_choice(pack / mp.PARTS_FILE, NAMES[:1], root=secret)
    db = game.db()
    for given in (pack, pack / mp.PARTS_FILE):
        res = mp.import_pack(given, game.dir, db, SnapshotManager(db),
                             game.cdmods / "deltas")
        assert res.error is None, res.error
        parts = mp.installed_parts(db, res.mod_id)
        assert parts[0]["filename"] == "Main (required)"
        kept = game.cdmods / "sources" / str(res.mod_id)
        assert not (kept / "Not yours (required)").exists()
    db.close()
