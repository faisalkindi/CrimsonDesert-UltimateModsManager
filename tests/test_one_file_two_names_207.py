"""Mods write one game file in several ways: by its name alone, with its
folders, with the number of its archive, in capitals. Their JSON patches are
made on one copy of the file, or the game gets only one mod's.
"""
from __future__ import annotations

import json

import pytest

from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine.json_patch_handler import (
    _extract_from_paz,
    _find_pamt_entry,
    convert_json_patch_to_paz,
    file_namer,
)
from tests.test_import_keeps_every_part import PREFAB
from tests.test_inplace_byte_patch_guard import (
    TWEAK,
    _settable_206,
    make_game,
)
from tests.test_inplace_install import _apply as _install
from tests.test_left_out_by_name_207 import _apply, _good, _pack, _served
from tests.test_one_bad_mod_207 import THING, _raw_mod
from tests.test_part_prefab_rows_207 import game  # noqa: F401
from tests.test_same_name_files import (  # noqa: F401
    ALONE,
    COMMON,
    GAME,
    MENU,
    OLD_MENU,
    SOUND,
    _archive,
    bench,
)

NAMES = ["thing.prefab", f"0008/{THING}", THING.upper(),
         THING.replace("/", "\\"), f"/{THING}"]


def _change(at: int, new: str = "23", data: bytes = PREFAB) -> dict:
    return {"offset": at, "original": data[at:at + 1].hex(), "patched": new}


def _patch(game, name: str, prio: int, file: str, *changes) -> int:  # noqa: F811
    return _raw_mod(game, name, json.dumps({"patches": [
        {"game_file": file, "changes": list(changes)}]}), prio)


def _with(data: bytes = PREFAB, **at: int) -> bytes:
    out = bytearray(data)
    for k, v in at.items():
        out[int(k[1:])] = v
    return bytes(out)


@pytest.mark.parametrize("prio", [1, 9])
@pytest.mark.parametrize("file", NAMES)
def test_both_mods_are_made(game, file, prio):  # noqa: F811
    _patch(game, "One", prio, file, _change(1))
    _patch(game, "Two", 5, THING, _change(20))
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == _with(_1=0x23, _20=0x23)


@pytest.mark.parametrize("prio", [1, 9])
def test_the_mod_higher_in_the_list_wins_a_place_both_change(
        game, prio):  # noqa: F811
    _patch(game, "One", prio, "thing.prefab", _change(1, "31"), _change(3))
    _patch(game, "Two", 5, THING, _change(1, "32"), _change(4))
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == _with(
        _1=0x31 if prio == 1 else 0x32, _3=0x23, _4=0x23)


def test_three_mods_and_one_that_makes_the_file_longer(game):  # noqa: F811
    _patch(game, "One", 1, "thing.prefab", _change(1))
    _patch(game, "Two", 2, f"0008/{THING}", _change(5, "232323"))
    _patch(game, "Three", 3, THING, _change(20))
    _good(game)
    assert _apply(game) == []
    want = bytearray(PREFAB)
    want[1] = want[20] = 0x23
    want[5:6] = b"###"
    assert _served(game, "thing.prefab") == bytes(want)


def test_one_mod_that_writes_its_file_in_two_ways(game):  # noqa: F811
    _raw_mod(game, "One", json.dumps({"patches": [
        {"game_file": "thing.prefab", "changes": [_change(1)]},
        {"game_file": THING, "changes": [_change(20)]}]}))
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == _with(_1=0x23, _20=0x23)


def test_the_copy_made_for_a_mod_of_another_kind(game, tmp_path):  # noqa: F811
    out = convert_json_patch_to_paz({"patches": [
        {"game_file": "thing.prefab", "changes": [_change(1)]},
        {"game_file": THING, "changes": [_change(20)]}]},
        game.game.dir, tmp_path / "work")
    (e,) = [e for e in parse_pamt(
        str(out / "0008/0.pamt"), paz_dir=str(out / "0008"))
        if e.path == THING]
    assert _extract_from_paz(e) == _with(_1=0x23, _20=0x23)


def test_a_table_in_a_mod_of_another_kind(tmp_path, monkeypatch):
    tables = make_game(tmp_path, monkeypatch)
    path = tables.path("t206")
    out = convert_json_patch_to_paz({"patches": [
        {"game_file": path.rsplit("/", 1)[-1],
         "changes": [tables.change("t206", 41, b"\x07")]},
        {"game_file": path, "changes": [tables.change("t206", 40, b"\x05")]},
    ]}, tables.dir, tmp_path / "work")
    (e,) = [e for e in parse_pamt(
        str(out / "0008/0.pamt"), paz_dir=str(out / "0008"))
        if e.path == path]
    assert _extract_from_paz(e)[40:42] == b"\x05\x07"


def _menu(file: str, data: bytes) -> dict:
    return {"game_file": file, "changes": [
        {"offset": 0, "original": data[:60].hex(),
         "patched": (b"##" + data[2:60]).hex()}]}


@pytest.mark.parametrize("both", [False, True])
def test_a_name_two_files_have_is_still_tried_on_both(
        bench, tmp_path, both):  # noqa: F811
    out = convert_json_patch_to_paz({"patches": [
        *([_menu(MENU, GAME[MENU])] if both else []),
        _menu("menu.pasound", GAME[OLD_MENU])]},
        bench.game, tmp_path / "work")
    got = {e.path: _extract_from_paz(e) for e in parse_pamt(
        str(out / "0004/0.pamt"), paz_dir=str(out / "0004"),
        full_paths=True)}
    assert got[OLD_MENU] == b"##" + GAME[OLD_MENU][2:]
    assert got[MENU] == (b"##" + GAME[MENU][2:] if both else GAME[MENU])


def test_a_mod_left_out_takes_no_other_with_it(game):  # noqa: F811
    _patch(game, "Bad", 1, "thing.prefab", {"offset": 1, "patched": "23"})
    _patch(game, "Two", 5, THING, _change(20))
    _good(game)
    (msg,) = _apply(game)
    assert "Bad" in msg and "Two" not in msg
    assert _served(game, "thing.prefab") == _with(_20=0x23)


@pytest.mark.parametrize("prio", [1, 9])
@pytest.mark.parametrize("file", [THING, *NAMES])
def test_a_patch_goes_on_the_copy_another_mods_archive_brings(
        game, file, prio):  # noqa: F811
    theirs = b"another mod's copy, and that is longer than the game's own"
    game.mod(_pack((THING, theirs)), "Pack", prio)
    _patch(game, "One", 5, file, _change(1, data=theirs))
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == _with(theirs, _1=0x23)


@pytest.mark.parametrize("file", [ALONE, "0004/" + ALONE, "alone.pasound"])
def test_a_mods_new_file_of_that_name_is_another(bench, file):  # noqa: F811
    """In another folder, with the same short path sound/alone.pasound."""
    theirs = b"a new file of another mod " * 6
    pamt, paz = _archive({"sound/mymod/alone.pasound": theirs})
    bench.drop({"0036/0.paz": paz, "0036/0.pamt": pamt}, "Pack")
    p = bench.tmp / "P.stored.json"
    p.write_text(json.dumps({"patches": [_menu(file, GAME[ALONE])]}))
    bench.db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, json_source) "
        "VALUES ('P', 'paz', 1, 9, ?)", (str(p),))
    bench.db.connection.commit()
    served, said = bench.apply()
    assert served.get(ALONE) == b"##" + GAME[ALONE][2:], said
    assert not [s for s in said if "the base for" in s or "skipped" in s]


@pytest.mark.parametrize("order", [1, -1])
def test_two_files_of_one_name_stay_two(bench, order):  # noqa: F811
    for n, target in enumerate([SOUND, "0004/" + SOUND, COMMON][::order]):
        real = target.removeprefix("0004/")
        at = 4 if "0004" in target else 0
        bench.drop({"patch.json": json.dumps({"name": f"P{n}", "patches": [{
            "game_file": target, "changes": [
                {"offset": at, "original": GAME[real][at:at + 2].hex(),
                 "patched": b"##".hex()}]}]})}, f"P{n}")
    served, _ = bench.apply()
    assert served == {
        SOUND: b"##" + GAME[SOUND][2:4] + b"##" + GAME[SOUND][6:],
        COMMON: b"##" + GAME[COMMON][2:]}


def _added(root, *paths: str) -> dict:
    """The files an archive of a mod brings, as Apply has them."""
    out = {}
    for n, p in enumerate(paths):
        _put(root, f"{n:04}", p)
        (e,) = parse_pamt(str(root / f"{n:04}/0.pamt"),
                          paz_dir=str(root / f"{n:04}"))
        out[e.path] = e
    return out


def test_names(game, tmp_path):  # noqa: F811
    of = file_namer(game.game.dir / "none", game.game.dir,
                    added=_added(tmp_path / "m1", "ui/Added.html"))
    assert {of(n) for n in [THING, *NAMES]} == {THING}
    assert of("0036/UI/added.html") == "ui/Added.html"
    # two archives of mods, the one higher in the list first
    of = file_namer(game.game.dir, added=_added(
        tmp_path / "m2", "ui/X.html", "ui/x.html"))
    assert of("ui/x.html") == of("ui/X.html") == "ui/X.html"
    # not the game's, data tables and DLC files: as the mod wrote them
    for n in ("ui/nothing.html", "iteminfo.pabgb", "0008/iteminfo.pabgb",
              "dlc/dlc_01/thing.prefab"):
        assert of(n) == n


def test_an_index_with_a_slash_after_the_folder(tmp_path):
    _put(tmp_path / "game", "0012", "ui//x.html")
    of = file_namer(tmp_path / "game")
    assert {of(n) for n in ("ui/x.html", "x.html", "0012/ui/x.html",
                            "UI\\X.html")} == {"ui/x.html"}


def _text(lang: str) -> str:
    return f"gamedata/stringtable/binary__/{lang}/talk.paloc"


def _put(root, number: str, path: str) -> None:
    pamt, paz = _archive({path: path.encode() * 9})
    d = root / number
    d.mkdir(parents=True)
    (d / "0.pamt").write_bytes(pamt)
    (d / "0.paz").write_bytes(paz)


@pytest.mark.parametrize("mods", [None, "eng", "ara", "ita"])
def test_a_file_every_language_has(tmp_path, mods):
    """Their short path is the same: gamedata/talk.paloc. A mod's archive
    can bring one of them."""
    root = tmp_path / "game"
    for number, lang in (("0020", "eng"), ("0027", "ger"), ("0033", "ara")):
        _put(root, number, _text(lang))
    of = file_namer(root, added=_added(tmp_path / "mod", _text(mods))
                    if mods else None)
    got = [{of(n) for n in (
        f"{number}/{_text(lang)}", _text(lang), _text(lang).upper(),
        _text(lang).replace("/", "\\"))}
        for number, lang in (("0020", "eng"), ("0027", "ger"),
                             ("0033", "ara"))]
    assert [len(g) for g in got] == [1, 1, 1]
    for (name,), number, lang in zip(
            got, ("0020", "0027", "0033"), ("eng", "ger", "ara"),
            strict=True):
        # the mod's own copy goes by the name it has there
        assert (name == "gamedata/talk.paloc") == (
            lang == (mods or "ara")), name
        if lang != mods:
            assert _find_pamt_entry(name, root).paz_file.replace(
                "\\", "/").endswith(f"{number}/0.paz")


@pytest.mark.parametrize("as_written", [False, True])
def test_a_backup_of_some_archives_renames_no_file(tmp_path, as_written):
    root, backup = tmp_path / "game", tmp_path / "vanilla"
    _put(root, "0000", "object/a.hkx")
    _put(root, "0009", "character/a.hkx")
    _put(backup, "0000", "object/a.hkx")
    of = file_namer(root, backup, as_written=as_written)
    assert of("character/a.hkx") == "character/a.hkx"
    assert of("object/a.hkx") == "object/a.hkx"


@pytest.mark.parametrize("other", [False, True])
def test_one_mod_and_a_file_of_that_name_in_another_archive(tmp_path, other):
    root = tmp_path / "game"
    path = "ui/a/x.prefab"
    _put(root, "0012", path)
    if other:
        _put(root, "0014", "object/b/x.prefab")
    data = path.encode() * 9
    out = convert_json_patch_to_paz({"patches": [
        {"game_file": path, "changes": [_change(1, data=data)]},
        {"game_file": f"0012/{path}", "changes": [_change(20, data=data)]}]},
        root, tmp_path / "work")
    (e,) = parse_pamt(str(out / "0012/0.pamt"), paz_dir=str(out / "0012"))
    assert _extract_from_paz(e) == _with(data, _1=0x23, _20=0x23)


@pytest.mark.parametrize("prio", [1, 9])
@pytest.mark.parametrize("file", ["regioninfo.pabgb",
                                  "0008/gamedata/regioninfo.pabgb"])
def test_a_data_table_written_in_two_ways(
        tmp_path, monkeypatch, file, prio):
    tables = make_game(tmp_path, monkeypatch)
    _intent, off, new = _settable_206()
    assert off != 40
    db = tables.db()
    tables.add_mod(db, "One (for game 2.07.02)", {"t206": [
        tables.change("t206", off, new)]}, priority=prio)
    (p,) = tables.cdmods.glob("One*.json")
    doc = json.loads(p.read_text(encoding="utf-8"))
    doc["patches"][0]["game_file"] = file
    p.write_text(json.dumps(doc), encoding="utf-8")
    tables.add_mod(db, TWEAK, {"t206": [tables.change("t206", 40, b"\x05")]},
                   priority=5)
    db.close()
    errors, said, done = _install(tables)
    assert done and not errors, errors
    got = tables.read_entry("t206")
    assert (got[off:off + len(new)], got[40]) == (new, 5), said
