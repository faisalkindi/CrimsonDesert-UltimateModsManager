"""Reading game files when CDUMM's backup holds an index without its archive
(game_source), and each reader that prefers the backup."""
from __future__ import annotations

import json
import random
import shutil
from pathlib import Path

import pytest

from cdumm.archive.overlay_builder import build_overlay
from cdumm.engine import paloc_strings_207 as S
from cdumm.engine.game_source import (
    CHANGED,
    DAMAGED,
    MISSING,
    GameFileError,
    GameSource,
    backup_file,
)
from cdumm.engine.language import (
    GROUP_TO_PALOC_SUFFIX,
    LANGUAGE_NAMES,
    STRINGTABLE_PREFIX,
)
from cdumm.engine.paloc_handler import (
    PalocEntry,
    PalocFile,
    parse_paloc_file,
    serialize_paloc_file,
)
from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
from cdumm.storage.database import Database

LANGS = {"0019": "kor", "0020": "eng", "0022": "rus"}


def _text(lang: str, sword: str = "Sword") -> bytes:
    fresh = PalocFile([PalocEntry(7, 0, "100", f"{lang} {sword}"),
                       PalocEntry(7, 0, "900", f"{lang} Helm")], b"", b"")
    return serialize_paloc_file(fresh)


def _archive(game: Path, group: str, files: list[tuple[str, bytes]],
             packed: bool = True) -> None:
    (game / group).mkdir(parents=True, exist_ok=True)
    paz, pamt, _ = build_overlay(
        [(body, {"entry_path": path, "pamt_dir": group,
                 "compression_type": 2 if packed else 0}) for path, body in files],
        game_dir=game)
    (game / group / "0.paz").write_bytes(paz)
    (game / group / "0.pamt").write_bytes(pamt)


def _snapshot(db, game: Path) -> None:
    for p in sorted(game.glob("*/0.pa*")):
        db.connection.execute(
            "INSERT OR REPLACE INTO snapshots (file_path, file_hash, "
            "file_size) VALUES (?, ?, ?)",
            (p.relative_to(game).as_posix(), hash_file(p)[0],
             p.stat().st_size))
    db.connection.commit()


@pytest.fixture
def world(tmp_path):
    """A game of three languages, scanned, whose backup has every index but
    not the Russian archive (over the 10 MB the after-scan copy stops at)."""
    game = tmp_path / "game"
    for group, lang in LANGS.items():
        _archive(game, group,
                 [(f"{STRINGTABLE_PREFIX}{lang}/item.paloc", _text(lang))])
    vanilla = game / "CDMods" / "vanilla"
    for group in LANGS:
        shutil.copytree(game / group, vanilla / group)
    (vanilla / "0022" / "0.paz").unlink()
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    _snapshot(db, game)
    yield game, vanilla, db
    db.close()


def _add_mod(db, tmp_path: Path, langs=("eng", "rus")) -> None:
    js = tmp_path / "strings.json"
    js.write_text(json.dumps({"format": 3, "targets": [
        {"file": f"localizationstring_{lang}.paloc", "intents": [
            {"op": "new_record", "entry": "550", "key": 7,
             "field": "value", "new": f"{lang} Mask"}]}
        for lang in langs]}), encoding="utf-8")
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority, "
        "json_source) VALUES (1, 'Masks', 'paz', 1, 1, ?)", (str(js),))
    db.connection.commit()


def _apply(world, tmp_path, **kw):
    game, _v, db = world
    _add_mod(db, tmp_path, **kw)
    out, msgs = S.apply_format3_strings(db, game, [])
    return {m["pamt_dir"]: [r.value for r in parse_paloc_file(d).entries]
            for d, m in out}, msgs


def _spoil(path: Path) -> None:
    raw = bytearray(path.read_bytes())
    raw[:32] = bytes(b ^ 0x5A for b in raw[:32])
    path.write_bytes(raw)


# ── strings ─────────────────────────────────────────────────────────────

def test_a_language_without_a_backup_archive_is_read_from_the_game(
        world, tmp_path):
    got, msgs = _apply(world, tmp_path)
    assert got == {
        "0019": ["kor Sword", "eng Mask", "kor Helm"],
        "0020": ["eng Sword", "eng Mask", "eng Helm"],
        "0022": ["rus Sword", "rus Mask", "rus Helm"]}
    assert not any("left out" in m for m in msgs)


@pytest.mark.parametrize("damage", ["short", "bytes", "no index"])
def test_a_damaged_or_missing_backup_doesnt_lose_a_language(
        world, tmp_path, damage):
    _game, vanilla, _db = world
    if damage == "short":
        (vanilla / "0020" / "0.paz").write_bytes(b"")
    elif damage == "bytes":
        _spoil(vanilla / "0020" / "0.paz")
    else:
        shutil.rmtree(vanilla / "0020")
    got, _msgs = _apply(world, tmp_path)
    assert set(got) == set(LANGS)
    assert got["0020"] == ["eng Sword", "eng Mask", "eng Helm"]


def test_a_changed_game_archive_is_not_taken_for_the_games_own(
        world, tmp_path):
    game, _v, _db = world
    _archive(game, "0022", [(f"{STRINGTABLE_PREFIX}rus/item.paloc",
                             _text("rus", "Modded"))])
    got, msgs = _apply(world, tmp_path)
    assert set(got) == {"0019", "0020"}
    (m,) = [m for m in msgs if "left out" in m]
    assert m.startswith("Format 3 mod 'Masks': 1 of 2 text(s)")
    assert "the Russian text was left as it is, because 0022/0." in m
    assert "isn't the game's original file" in m


def test_a_backup_is_used_where_the_game_archive_is_changed(world, tmp_path):
    game, _v, _db = world
    _archive(game, "0020", [(f"{STRINGTABLE_PREFIX}eng/item.paloc",
                             _text("eng", "Modded"))])
    got, _msgs = _apply(world, tmp_path)
    assert got["0020"] == ["eng Sword", "eng Mask", "eng Helm"]


def test_a_language_missing_everywhere_is_named(world, tmp_path):
    game, _v, _db = world
    (game / "0022" / "0.paz").unlink()
    _got, msgs = _apply(world, tmp_path)
    (m,) = [m for m in msgs if "left out" in m]
    assert ("the game's Russian text can't be read, because 0022/0.paz is "
            "missing. Verify the game files in Steam") in m
    assert "Errno" not in m and "CDMods" not in m


def test_every_language_has_a_players_name():
    assert set(LANGUAGE_NAMES) == set(GROUP_TO_PALOC_SUFFIX.values())


@pytest.mark.parametrize("kind", ["missing", "damaged", "changed", "locked"])
def test_the_refusal_is_translated_whole(kind):
    from cdumm import i18n
    why = S._refusal_msg("Masks", 2, [S.unread_reason(
        "rus", GameFileError("0022/0.paz", kind))])
    before = i18n.current_language()
    try:
        for lang, russian in (("de", "Russisch"), ("ja", "ロシア語")):
            i18n.load(lang)
            shown = i18n.localize(why)
            assert russian in shown and "0022/0.paz" in shown
            assert "Masks" in shown
            for word in ("Russian", "left out", "because", "Verify"):
                assert word not in shown
    finally:
        i18n.load(before)


# ── the shared helper ───────────────────────────────────────────────────

def test_the_games_archive_is_only_checked_when_its_turn_comes(
        world, monkeypatch):
    game, vanilla, db = world
    seen = []
    src = GameSource(game, db=db)
    real = src.check_game_file
    monkeypatch.setattr(src, "check_game_file",
                        lambda rel: (seen.append(rel), real(rel))[1])
    roots = src.roots("0020")
    assert next(roots) == vanilla and not seen
    assert next(roots) == game and seen == ["0020/0.pamt", "0020/0.paz"]


def test_an_archive_an_in_place_install_changed_is_refused(world):
    """No snapshot row to compare with: the install's journal tells."""
    game, vanilla, db = world
    db.connection.execute("DELETE FROM snapshots")
    src = GameSource(game, db=db)
    src.check_game_file("0022/0.paz")

    journal = vanilla.parent / "inplace" / "journal.json"
    journal.parent.mkdir()
    journal.write_text("{ not json", encoding="utf-8")
    with pytest.raises(GameFileError) as e:
        GameSource(game, db=db).check_game_file("0022/0.paz")
    assert e.value.kind == CHANGED


def test_what_is_wrong_is_told_apart(world):
    game, _v, db = world
    src = GameSource(game, db=db)
    db.connection.execute("DELETE FROM snapshots")

    def bad(_root):
        raise ValueError("no")
    with pytest.raises(GameFileError) as e:
        src.read("0022", bad)
    assert (e.value.kind, e.value.rel) == (DAMAGED, "0022/0.paz")
    (game / "0022" / "0.paz").unlink()
    with pytest.raises(GameFileError) as e:
        src.read("0022", bad)
    assert e.value.kind == MISSING


def test_a_backup_archive_that_is_cut_short_is_not_a_backup(world):
    _game, vanilla, _db = world
    assert backup_file(vanilla, "0020/0.paz") == vanilla / "0020" / "0.paz"
    assert backup_file(vanilla, "0022/0.paz") is None
    p = vanilla / "0020" / "0.paz"
    p.write_bytes(p.read_bytes()[:-1])
    assert backup_file(vanilla, "0020/0.paz") is None


# ── the other readers ───────────────────────────────────────────────────

def test_a_string_patch_in_a_cdmod_reads_the_game(world, monkeypatch):
    from cdumm.engine import import_handler as I
    from cdumm.engine import language as L
    from cdumm.engine.cdmod_handler import CdmodError
    game, _v, db = world
    monkeypatch.setattr(L, "detect_steam_language", lambda g: "russian")
    patch = {"path": "p.json", "language": "*",
             "target": "gamedata/localizationstring_*.paloc",
             "changes": [{"key": "100", "op": "append", "suffix": "!"}]}

    def run(name):
        stage = game.parent / name
        stage.mkdir()
        return I._cdmod_string_patch_files([patch], game, db, stage)
    assert run("a")
    _spoil(game / "0022" / "0.paz")
    with pytest.raises(CdmodError, match="Russian text was left as it is"):
        run("b")


@pytest.fixture
def table_world(tmp_path):
    """``0008`` as every install's backup holds it: index only."""
    game = tmp_path / "game"
    _archive(game, "0008", [("gamedata/x.pabgb", b"body" * 40),
                            ("gamedata/x.pabgh", b"head" * 10)])
    vanilla = game / "CDMods" / "vanilla"
    (vanilla / "0008").mkdir(parents=True)
    shutil.copy2(game / "0008" / "0.pamt", vanilla / "0008" / "0.pamt")
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    _snapshot(db, game)
    yield game, vanilla, db
    db.close()


def _worker(game, vanilla, db):
    from cdumm.engine.apply_engine import ApplyWorker
    w = ApplyWorker(game, vanilla, db.db_path)
    w._db = db
    return w


@pytest.mark.parametrize("cut", [False, True])
def test_table_readers_take_the_game_when_the_backup_has_no_archive(
        table_world, cut):
    from cdumm.archive.overlay_builder import _get_vanilla_pabgh
    from cdumm.engine.apply_engine import (
        _make_format3_vanilla_extractor,
        resolve_vanilla_source,
    )
    from cdumm.engine.json_patch_handler import (
        _extract_from_paz,
        first_whole_entry,
    )
    from cdumm.engine.xml_patch_handler import resolve_pamt_entry_for_patch
    game, vanilla, db = table_world
    if cut:     # a copy that was interrupted
        (vanilla / "0008" / "0.paz").write_bytes(b"half")
    head, body = b"head" * 10, b"body" * 40
    e = first_whole_entry("gamedata/x.pabgh", vanilla, game)
    assert _extract_from_paz(e) == head
    assert _extract_from_paz(
        GameSource(game, db=db).entry("gamedata/x.pabgb")) == body
    e = resolve_pamt_entry_for_patch("gamedata/x.pabgh", vanilla, game)
    assert Path(e.paz_file).is_relative_to(game / "0008")
    assert _get_vanilla_pabgh("0008", "x.pabgh", game) == head
    w = _worker(game, vanilla, db)
    assert w._get_vanilla_entry_content("0008/0.paz",
                                        "gamedata/x.pabgb") == body
    assert w._extract_sibling_entry("0008", "gamedata/x.pabgh") == head
    extract = _make_format3_vanilla_extractor(
        vanilla_dir=vanilla, game_dir=game, snapshot_mgr=SnapshotManager(db),
        get_vanilla_entry_content=w._get_vanilla_entry_content,
        extract_sibling_entry=w._extract_sibling_entry)
    assert extract("gamedata/x.pabgb") == (body, head)
    e = resolve_vanilla_source("gamedata/x.pabgb", vanilla, game,
                               SnapshotManager(db))
    assert _extract_from_paz(e) == body
    # those two also made the backup whole for the next time
    assert backup_file(vanilla, "0008/0.paz").read_bytes() == (
        game / "0008" / "0.paz").read_bytes()


def test_a_changed_archive_is_no_base_for_a_table(table_world):
    game, vanilla, db = table_world
    _archive(game, "0008", [("gamedata/x.pabgb", b"mods" * 40),
                            ("gamedata/x.pabgh", b"head" * 10)])
    w = _worker(game, vanilla, db)
    assert w._get_vanilla_entry_content("0008/0.paz",
                                        "gamedata/x.pabgb") is None
    assert w._extract_sibling_entry("0008", "gamedata/x.pabgh") is None


@pytest.fixture
def two_mods(tmp_path):
    """Applies two mods of one archive on the runtime plugin route, with a
    backup that has the archive's index only, as every install has it."""
    from cdumm.engine import runtime_apply as RA
    from tests.test_runtime_apply import _make_signed_game, _run_apply
    # d is big enough that a mod's delta isn't a copy of the whole archive
    files = {n: random.Random(n).randbytes(20000 if n == "d" else 4000)
             for n in "abcd"}
    env = _make_signed_game(tmp_path, install_binaries=True)
    game = env["game"]
    shutil.rmtree(game / "0009")    # 0010 stands in for it
    _archive(game, "0010", [(f"actionchart/{n}.paac", body)
                            for n, body in files.items()], packed=False)
    db = Database(env["db_path"])
    db.initialize()
    db.connection.execute("DELETE FROM snapshots WHERE file_path LIKE '0009%'")
    _snapshot(db, game)
    for g in ("0008", "0010", "0012"):
        (env["vanilla"] / g).mkdir()
        shutil.copy2(game / g / "0.pamt", env["vanilla"] / g / "0.pamt")

    def run(import_mods):
        import_mods(env, db)
        db.connection.execute("UPDATE mods SET enabled = 1")
        db.connection.commit()
        _ok, errors, said = _run_apply(env)
        assert not errors, errors
        served = {}
        for f in RA.files_dir(game).rglob("*.paac"):
            own, now = files[f.stem], f.read_bytes()
            assert len(now) == len(own)
            served[f.stem] = {i for i, b in enumerate(now) if b != own[i]}
        return served, said
    yield files, run
    db.close()


def test_two_bsdiff_mods_that_share_a_file_keep_their_other_files(
        two_mods, monkeypatch):
    """ModA changes a and b, ModB a and c. Merging a alone, on the game's
    archive, dropped b and c without a word."""
    import bsdiff4

    from cdumm.engine import snapshot_manager as SM
    from cdumm.engine.import_handler import import_from_bsdiff
    files, run = two_mods
    hashed = []

    def import_mods(env, db):
        paz = (env["game"] / "0010" / "0.paz").read_bytes()
        for mod, edits in (("ModA", {"a": 10, "b": 20}),
                           ("ModB", {"a": 50, "c": 30})):
            new = bytearray(paz)
            for n, off in edits.items():
                at = paz.index(files[n]) + off
                new[at:at + 60] = bytes(b ^ 0xFF for b in new[at:at + 60])
            f = env["cdmods"] / mod / "0010_0.paz.bsdiff"
            f.parent.mkdir()
            f.write_bytes(bsdiff4.diff(paz, bytes(new)))
            r = import_from_bsdiff(f, env["game"], db, SnapshotManager(db),
                                   env["deltas"])
            assert not r.error, r.error
        real = SM.hash_matches
        monkeypatch.setattr(SM, "hash_matches", lambda path, h: (
            hashed.append(path), real(path, h))[1])

    served, _said = run(import_mods)
    assert set(served) == {"a", "b", "c"}
    assert served["b"] == set(range(20, 80))
    assert served["c"] == set(range(30, 90))
    # archives of 1 GB: this route has no need to hash them
    assert not hashed


@pytest.mark.parametrize("whole_backup", [False, True])
def test_a_patch_that_doesnt_match_the_game_stays_out(
        two_mods, whole_backup):
    """Two byte patch mods of one file, each with one patch made for other
    bytes than the game's. Apply makes all of a mod's changes to a file or
    none, also when it came in a folder or an archive."""
    from cdumm.engine.import_handler import import_from_folder
    files, run = two_mods

    def import_mods(env, db):
        own = files["a"]
        if whole_backup:
            shutil.copy2(env["game"] / "0010" / "0.paz",
                         env["vanilla"] / "0010" / "0.paz")
        for mod, good, bad in (("ModA", 100, 3000), ("ModB", 200, 3100)):
            changes = [
                {"offset": good, "original": own[good:good + 2].hex(),
                 "patched": bytes(b ^ 0xFF for b in own[good:good + 2]).hex()},
                {"offset": bad, "patched": "beef",
                 "original": bytes(b ^ 1 for b in own[bad:bad + 2]).hex()}]
            d = env["cdmods"] / mod
            d.mkdir()
            (d / f"{mod}.json").write_text(json.dumps({
                "modinfo": {"title": mod}, "patches": [
                    {"game_file": "actionchart/a.paac",
                     "changes": changes}]}), encoding="utf-8")
            r = import_from_folder(d, env["game"], db, SnapshotManager(db),
                                   env["deltas"])
            assert not r.error, r.error

    served, said = run(import_mods)
    assert served == {}
    assert any("skipped" in m for m in said)


def test_a_whole_archive_mod_is_compared_with_the_game(table_world):
    from cdumm.engine.runtime_apply import unpack_modified_paz_entries
    game, vanilla, _db = table_world
    mod = game.parent / "mod"
    _archive(mod, "0008", [("gamedata/x.pabgb", b"mods" * 40),
                           ("gamedata/x.pabgh", b"head" * 10)])
    (vanilla / "0008" / "0.paz").write_bytes(b"half")
    out = unpack_modified_paz_entries(
        game, vanilla, "0008", 0, (mod / "0008" / "0.paz").read_bytes(),
        (mod / "0008" / "0.pamt").read_bytes())
    assert [(b, m["entry_path"]) for b, m in out] == [
        (b"mods" * 40, "gamedata/x.pabgb")]
