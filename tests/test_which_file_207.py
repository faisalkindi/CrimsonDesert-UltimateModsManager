"""Which file of the game a mod's file is, and who wins it.

An archive's index leaves out the folders between the first one and the
name, several files can have one name, and several mods one file.
"""
from __future__ import annotations

import itertools
import json
import shutil
import struct
from pathlib import Path

import pytest

from cdumm.engine import import_handler as IH
from cdumm.engine import inplace_install as ip
from cdumm.engine import json_patch_handler as JPH
from cdumm.engine import runtime_apply as RA
from cdumm.engine.delta_engine import load_entry_delta, save_entry_delta
from cdumm.storage.config import Config
from tests import test_runtime_apply as RT
from tests.test_game_source import _snapshot
from tests.test_patches_and_copies_of_one_file import (
    BODY,
    CHART,
    GROUP,
    PLACES,
    PREFAB,
    TEXT,
    TWIN,
    world,
)

__all__ = ["world"]
PLAIN = "ui/deep/big.pac_xml"       # a text the game doesn't encrypt
ROUTES = pytest.mark.parametrize("route", ["json", "zip", "folder"])


def _change(body: bytes, letter: str, **more) -> dict:
    at = PLACES[letter]
    return {"offset": at, "original": body[at:at + 4].hex(),
            "patched": (letter * 4).encode().hex(), **more}


def _mod(world, route: str, patches: list[dict], priority: int = 1,
         **more) -> str | None:
    """Import a JSON mod; what the import says went wrong."""
    world.n += 1
    at = world.root / "in" / f"Mod{'x' * world.n}"
    at.mkdir(parents=True)
    src = at / "mod.json"
    src.write_text(json.dumps(
        {"name": at.name, **more, "patches": patches}), encoding="utf-8")
    if route == "json":
        got = IH.import_from_json_patch(src, *world._args())
    elif route == "folder":
        got = IH.import_from_folder(at, *world._args())
    else:
        shutil.make_archive(str(at), "zip", at)
        got = IH.import_from_zip(Path(f"{at}.zip"), *world._args())
    if not got.error:
        world._take(got, priority)
    return got.error


def _archive_with(world, files: dict[str, bytes], priority: int) -> None:
    """A mod that adds an archive of its own with these files."""
    world.n += 1
    top = world.root / "in" / f"Archive{'x' * world.n}"
    (top / "0036").mkdir(parents=True)
    pamt, paz = RT._build_nested_pamt(
        list(files.items()), compress=False, names_as_in_game=True)
    (top / "0036" / "0.pamt").write_bytes(pamt)
    (top / "0036" / "0.paz").write_bytes(paz)
    world._take(IH.import_from_folder(top, *world._args()), priority)


def _loose_with(world, file: str, body: bytes, priority: int) -> None:
    """A mod that ships ``file`` itself."""
    world.n += 1
    top = world.root / "in" / f"Loose{'x' * world.n}"
    at = top / "files" / GROUP.get(file, "0013") / file
    at.parent.mkdir(parents=True)
    at.write_bytes(body)
    (top / "mod.json").write_text(
        json.dumps({"modinfo": {"title": top.name}}), encoding="utf-8")
    world._take(IH.import_from_folder(top, *world._args()), priority)


def _game_has(world, group: str, files: dict[str, bytes]) -> None:
    """Make an archive of the game hold these files instead."""
    at = world.game / group
    pamt, paz = RT._build_nested_pamt(
        list(files.items()), compress=False, names_as_in_game=True)
    (at / "0.pamt").write_bytes(pamt)
    (at / "0.paz").write_bytes(paz)
    world.sql("DELETE FROM snapshots")
    _snapshot(world.db, world.game)
    JPH._pamt_index_cache.clear()


def _with(body: bytes, *letters: str) -> bytes:
    out = bytearray(body)
    for c in letters:
        out[PLACES[c]:PLACES[c] + 4] = (c * 4).encode()
    return bytes(out)


def _got(world, *files: str) -> tuple[list[bytes | None], list[str]]:
    errors, said = RT._run_apply(world.e)[1:]
    assert not errors, errors
    out = [RA.files_dir(world.game) / f for f in files]
    return [p.read_bytes() if p.exists() else None for p in out], said


@pytest.fixture(params=[False, True], ids=["plugin", "in place"])
def got(world, request, monkeypatch):
    """``_got`` by either route. In place a file nobody changed is there."""
    if not request.param:
        return lambda *files: _got(world, *files)
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    Config(world.db).set(RA.SETTING_KEY, "false")
    Config(world.db).set(ip.SETTING_KEY, "true")

    def in_place(*files: str) -> tuple[list[bytes], list[str]]:
        errors, said = RT._run_apply(world.e)[1:]
        assert not errors, errors
        JPH._pamt_index_cache.clear()
        return [bytes(JPH._extract_from_paz(JPH._find_pamt_entry(
            f, world.game))) for f in files], [
                m for m in said if "backup missing" not in m]
    return in_place


# ── one name, several files ───────────────────────────────────────────

@ROUTES
@pytest.mark.parametrize("name", ["a.paac", "foo/a.paac", "A.PAAC"])
def test_the_file_the_changes_fit(world, route, name):
    assert not _mod(world, route, [{"game_file": name, "changes": [
        _change(BODY[TWIN], "A"), _change(BODY[TWIN], "B")]}])
    assert _got(world, CHART, TWIN) == (
        [None, _with(BODY[TWIN], "A", "B")], [])


@ROUTES
def test_a_part_that_fits_the_first_file_doesnt_decide(world, route):
    body = bytearray(BODY[CHART])
    body[30:34] = BODY[TWIN][30:34]
    _game_has(world, "0010", {CHART: bytes(body)})
    assert not _mod(world, route, [{"game_file": "a.paac", "changes": [
        _change(BODY[TWIN], c) for c in "ABC"]}], allow_partial_apply=True)
    assert _got(world, CHART, TWIN) == (
        [None, _with(BODY[TWIN], "A", "B", "C")], [])


@ROUTES
def test_two_patches_of_one_name_for_two_files(world, route):
    assert not _mod(world, route, [
        {"game_file": "a.paac", "changes": [_change(BODY[CHART], "A")]},
        {"game_file": "a.paac", "changes": [_change(BODY[TWIN], "B")]}])
    assert _got(world, CHART, TWIN) == (
        [_with(BODY[CHART], "A"), _with(BODY[TWIN], "B")], [])


@ROUTES
def test_switched_off_changes_still_tell_the_file(world, route):
    both = bytearray(BODY[CHART])
    both[60:64] = BODY[TWIN][60:64]
    _game_has(world, "0010", {CHART: bytes(both)})
    assert not _mod(world, route, [{"game_file": "a.paac", "changes": [
        _change(BODY[TWIN], "A"), _change(BODY[TWIN], "B")]}])
    world.off(1, "[0]")         # the other one fits both files
    assert _got(world, CHART, TWIN) == (
        [None, _with(BODY[TWIN], "B")], [])


@ROUTES
def test_an_outdated_mod_isnt_moved_to_another_file(world, route):
    """Its bytes are somewhere in the other file by accident."""
    new, twin = bytearray(BODY[CHART]), bytearray(BODY[TWIN])
    new[30:34] = b"\1\2\3\4"
    twin[700:704] = BODY[CHART][30:34]
    _game_has(world, "0010", {CHART: bytes(new)})
    _game_has(world, "0016", {TWIN: bytes(twin)})
    _mod(world, route, [
        {"game_file": "a.paac", "changes": [_change(BODY[CHART], "A")]},
        {"game_file": PREFAB, "changes": [_change(BODY[PREFAB], "A")]}])
    got, said = _got(world, CHART, TWIN, PREFAB)
    assert got == [None, None, _with(BODY[PREFAB], "A")]
    assert said


@ROUTES
def test_two_files_of_one_archive(world, route):
    other = "act/deep/er/a.paac"
    body = bytes(i * 19 % 229 for i in range(1500))
    _game_has(world, "0010", {CHART: BODY[CHART], other: body})
    for name, letter in (("a.paac", "A"), ("act/a.paac", "B")):
        assert not _mod(world, route, [{
            "game_file": name, "changes": [_change(body, letter)]}])
    assert _got(world, CHART, other, TWIN) == (
        [None, _with(body, "A", "B"), None], [])


def test_two_equal_files_of_one_archive_are_not_guessed(world):
    other = "act/deep/er/a.paac"
    _game_has(world, "0010", {CHART: BODY[CHART], other: BODY[CHART]})
    _mod(world, "json", [
        {"game_file": "act/a.paac", "changes": [_change(BODY[CHART], "A")]},
        {"game_file": PREFAB, "changes": [_change(BODY[PREFAB], "A")]}])
    got, said = _got(world, CHART, other)
    assert got == [None, None]
    assert any("does not say which" in m for m in said)


@ROUTES
@pytest.mark.parametrize("name", [TWIN, "0016/" + TWIN, "a.paac"])
@pytest.mark.parametrize("held", ["0010", "0016"])
def test_a_backup_of_some_archives_changes_nothing(world, route, name, held):
    at = world.e["vanilla"] / held
    at.mkdir(parents=True, exist_ok=True)
    for f in ("0.pamt", "0.paz"):
        shutil.copy(world.game / held / f, at / f)
    JPH._pamt_index_cache.clear()
    assert not _mod(world, route, [{"game_file": name, "changes": [
        _change(BODY[TWIN], "A")]}])
    assert _got(world, CHART, TWIN) == ([None, _with(BODY[TWIN], "A")], [])


def test_the_backup_answers_when_the_game_lists_no_such_file(world):
    at = world.e["vanilla"] / "0010"
    shutil.copytree(world.game / "0010", at, dirs_exist_ok=True)
    shutil.rmtree(world.game / "0010")
    JPH._pamt_index_cache.clear()
    e = JPH.backup_entry("a.paac", world.e["vanilla"], world.game)
    assert e is not None and Path(e.paz_file).parent == at


@ROUTES
@pytest.mark.parametrize("offset", ["0x1E", "1E", "30", 30.0])
def test_an_offset_written_as_text_tells_the_file(world, route, offset):
    assert not _mod(world, route, [{"game_file": "a.paac", "changes": [
        _change(BODY[TWIN], "A", offset=offset)]}])
    assert _got(world, CHART, TWIN) == ([None, _with(BODY[TWIN], "A")], [])


@ROUTES
def test_a_long_value_that_moved_tells_the_file(world, route):
    was = BODY[TWIN][40:64]
    assert not _mod(world, route, [{"game_file": "a.paac", "changes": [
        {"offset": 20, "original": was.hex(), "patched": (b"M" * 24).hex()}]}])
    assert _got(world, CHART, TWIN) == (
        [None, BODY[TWIN][:40] + b"M" * 24 + BODY[TWIN][64:]], [])


@ROUTES
def test_most_changes_tell_the_file_when_a_part_will_do(world, route):
    assert not _mod(world, route, [{"game_file": "a.paac", "changes": [
        _change(BODY[TWIN], "A"), _change(BODY[TWIN], "C"),
        _change(BODY[TWIN], "B", original="fefefefe")]}],
        allow_partial_apply=True)
    assert _got(world, CHART, TWIN)[0] == [
        None, _with(BODY[TWIN], "A", "C")]


@ROUTES
@pytest.mark.parametrize("case", ["one of two", "two files", "moved"])
def test_a_part_tells_the_file_when_a_part_will_do(world, route, case):
    """And the import says so, not that all of it is left out."""
    bad = _change(BODY[TWIN], "B", original="fefefefe")
    if case == "two files":
        body = BODY[TWIN]
        _game_has(world, "0029", {"fxx/deep/a.paac": body})
    good, want = [_change(BODY[TWIN], "A")], _with(BODY[TWIN], "A")
    if case == "moved":
        good = [{"offset": 20, "original": BODY[TWIN][40:64].hex(),
                 "patched": (b"M" * 24).hex()}]
        want = BODY[TWIN][:40] + b"M" * 24 + BODY[TWIN][64:]
    elif case == "two files":
        good.append(_change(BODY[TWIN], "C"))
        want = _with(BODY[TWIN], "A", "C")
    assert not _mod(world, route, [{
        "game_file": "a.paac", "changes": [*good, bad]}],
        allow_partial_apply=True)
    assert _got(world, CHART, TWIN)[0] == [None, want]


OUTDATED = {"offset": 1400, "original": "deadbeef", "patched": "4e4f5045"}


def _put(body: bytes, at: int, its: bytes) -> bytes:
    return body[:at] + its + body[at + len(its):]


@ROUTES
def test_a_part_stays_where_more_of_it_fits(world, route):
    """Two values moved in the first file; the other one has a 1.0."""
    one, v1, v2 = bytes.fromhex("0000803f"), b"\x11\xf2\xf3\xf4\xf5\xf6", \
        b"\x21\xf3\xf5\xf7\xf9\xfb"
    body = _put(_put(_put(BODY[CHART], 200, bytes(400)), 480, v1), 530, v2)
    _game_has(world, "0010", {CHART: body})
    _game_has(world, "0016", {TWIN: _put(BODY[TWIN], 700, one)})
    assert not _mod(world, route, [{"game_file": "a.paac", "changes": [
        {"offset": 300, "original": v1.hex(), "patched": "41" * 6},
        {"offset": 350, "original": v2.hex(), "patched": "42" * 6},
        {"offset": 700, "original": one.hex(), "patched": "00000040"},
        OUTDATED]}], allow_partial_apply=True)
    assert _got(world, CHART, TWIN)[0] == [
        _put(_put(body, 480, b"A" * 6), 530, b"B" * 6), None]


@ROUTES
def test_zeros_both_files_have_dont_keep_a_part(world, route):
    for group, file in (("0010", CHART), ("0016", TWIN)):
        _game_has(world, group, {file: _put(BODY[file], 90, bytes(4))})
    assert not _mod(world, route, [{"game_file": "a.paac", "changes": [
        _change(BODY[TWIN], "A"), _change(BODY[TWIN], "B"),
        _change(BODY[TWIN], "C", original="00000000"), OUTDATED]}],
        allow_partial_apply=True)
    assert _got(world, CHART, TWIN)[0] == [
        None, _with(BODY[TWIN], "A", "B", "C")]


@ROUTES
def test_patches_of_one_name_go_to_their_own_files_in_part(world, route):
    other = "fxx/deep/a.paac"
    body = bytes(i * 19 % 229 for i in range(1500))
    _game_has(world, "0029", {other: body})
    assert not _mod(world, route, [
        {"game_file": "a.paac", "changes": [_change(BODY[TWIN], "W")]},
        {"game_file": "a.paac", "changes": [
            _change(body, c) for c in "ABC"]}], allow_partial_apply=True)
    assert _got(world, CHART, TWIN, other) == (
        [None, _with(BODY[TWIN], "W"), _with(body, "A", "B", "C")], [])


@ROUTES
def test_patches_of_one_file_stay_together_in_part(world, route):
    """The zeros fit only there; with an outdated change they prove little."""
    _game_has(world, "0016", {TWIN: _put(BODY[TWIN], 90, bytes(4))})
    assert not _mod(world, route, [
        {"game_file": "a.paac", "changes": [
            _change(BODY[TWIN], "C", original="00000000"), OUTDATED]},
        {"game_file": "a.paac", "changes": [
            _change(BODY[TWIN], "A"), _change(BODY[TWIN], "B")]}],
        allow_partial_apply=True)
    assert _got(world, CHART, TWIN)[0] == [
        None, _with(BODY[TWIN], "A", "B", "C")]


@ROUTES
@pytest.mark.parametrize("case", ["first", "other", "both"])
def test_no_half_of_a_mod_that_doesnt_allow_it(world, route, case):
    """One of its two patches of that name is outdated."""
    one = TWIN if case == "other" else CHART
    two = CHART if case == "first" else TWIN
    _mod(world, route, [
        {"game_file": "a.paac", "changes": [
            _change(BODY[one], "A"), _change(BODY[one], "B")]},
        {"game_file": "a.paac", "changes": [
            _change(BODY[two], "C"), OUTDATED]},
        {"game_file": PREFAB, "changes": [_change(BODY[PREFAB], "A")]}])
    got, said = _got(world, CHART, TWIN, PREFAB)
    assert got == [None, None, _with(BODY[PREFAB], "A")]
    assert not any("produced no game changes" in m for m in said)


@ROUTES
@pytest.mark.parametrize("was", ["00", "0000803f"])
def test_a_value_found_by_chance_isnt_another_files(world, route, was):
    other, its = "fxx/deep/a.paac", bytes.fromhex(was)
    body = _put(bytes(i * 19 % 229 for i in range(1500)), 700, its)
    _game_has(world, "0029", {other: body})
    assert not _mod(world, route, [
        {"game_file": "a.paac", "changes": [
            _change(BODY[TWIN], c) for c in "ABC"]},
        {"game_file": "a.paac", "changes": [
            {"offset": 700, "original": was, "patched": "41" * len(its)}]}],
        allow_partial_apply=True)
    assert _got(world, CHART, TWIN, other)[0] == [
        None, _with(BODY[TWIN], "A", "B", "C"), None]


@ROUTES
@pytest.mark.parametrize("part", [True, False])
@pytest.mark.parametrize("was", ["00", "01000000", "0000803f"])
def test_nor_when_the_rest_is_the_first_files(world, route, was, part):
    its = bytes.fromhex(was)
    _game_has(world, "0016", {TWIN: _put(BODY[TWIN], 700, its)})
    _mod(world, route, [
        {"game_file": "a.paac", "changes": [
            _change(BODY[CHART], c) for c in "ABC"]},
        {"game_file": "a.paac", "changes": [
            {"offset": 700, "original": was, "patched": "41" * len(its)}]},
        {"game_file": PREFAB, "changes": [_change(BODY[PREFAB], "A")]}],
        allow_partial_apply=part)
    assert _got(world, CHART, TWIN, PREFAB)[0] == [
        _with(BODY[CHART], "A", "B", "C") if part else None, None,
        _with(BODY[PREFAB], "A")]


@ROUTES
@pytest.mark.parametrize("part", [True, False])
def test_zeros_both_files_have_dont_hold_a_patch(world, route, part):
    """Two of its three changes fit the other patch's file too."""
    bodies = {f: _put(_put(BODY[f], 700, bytes(4)), 800, bytes(4))
              for f in (CHART, TWIN)}
    for group, file in (("0010", CHART), ("0016", TWIN)):
        _game_has(world, group, {file: bodies[file]})
    its = bodies[CHART][900:916]
    assert not _mod(world, route, [
        {"game_file": "a.paac", "changes": [
            _change(BODY[TWIN], c) for c in "ABC"]},
        {"game_file": "a.paac", "changes": [
            {"offset": 700, "original": "00000000", "patched": "41" * 4},
            {"offset": 800, "original": "00000000", "patched": "41" * 4},
            {"offset": 900, "original": its.hex(), "patched": "41" * 16}]}],
        allow_partial_apply=part)
    want = bodies[CHART]
    for at, n in ((700, 4), (800, 4), (900, 16)):
        want = _put(want, at, b"A" * n)
    assert _got(world, CHART, TWIN) == (
        [want, _with(bodies[TWIN], "A", "B", "C")], [])


@ROUTES
@pytest.mark.parametrize("names", [(CHART, TWIN), ("a.paac", "a.paac")])
def test_no_note_when_all_fits_two_files_of_one_name(world, route, names):
    patches = [
        {"game_file": names[0], "changes": [_change(BODY[CHART], "A")]},
        {"game_file": names[1], "changes": [
            _change(BODY[TWIN], "A"), _change(BODY[TWIN], "B")]}]
    assert not _mod(world, route, patches, allow_partial_apply=True)
    assert not JPH.unfit_note(
        {"allow_partial_apply": True, "patches": patches},
        world.game, world.db, 1)
    assert _got(world, CHART, TWIN) == (
        [_with(BODY[CHART], "A"), _with(BODY[TWIN], "A", "B")], [])


@pytest.mark.parametrize("zipped", [False, True])
def test_the_import_says_a_part_is_left_out(world, zipped):
    doc = {"allow_partial_apply": True, "patches": [
        {"game_file": TWIN, "changes": [
            _change(BODY[TWIN], "A"),
            _change(BODY[TWIN], "B", original="fefefefe")]}]}
    assert not _mod(world, "zip" if zipped else "json", doc["patches"],
                    allow_partial_apply=True)
    note = JPH.unfit_note(doc, world.game, world.db, 1)
    assert note.startswith("Some changes of this mod don't fit")
    assert "leaves out everything" not in note


@ROUTES
@pytest.mark.parametrize("more", [
    [{"offset": 60, "original": BODY[TWIN][900:904].hex(),
      "patched": "42424242"}],                      # moved, but not as far
    [{"offset": 60, "type": "insert", "bytes": "4242"}],        # says nothing
])
def test_short_values_found_elsewhere_dont_tell_the_file(world, route, more):
    _game_has(world, "0016", {TWIN: BODY[TWIN][:700] + bytes(
        [1, 2, 3, 4]) + BODY[TWIN][704:900] + bytes(
        [5, 6, 7, 8]) + BODY[TWIN][904:]})
    if "original" in more[0]:
        more = [{**more[0], "original": "05060708"}]
    _mod(world, route, [{"game_file": "a.paac", "changes": [
        {"offset": 30, "original": "01020304", "patched": "41414141"},
        *more]}])
    got, _said = [None, None], ""
    if world.sql("SELECT COUNT(*) FROM mods").fetchone() != (0,):
        got, _said = _got(world, CHART, TWIN)
    assert got == [None, None]


def test_a_backup_that_grew_is_read_again(world):
    """The copies CDUMM makes keep the dates of the game's files."""
    vanilla = world.e["vanilla"]
    for held in ("0010", "0016"):
        shutil.copytree(world.game / held, vanilla / held, dirs_exist_ok=True)
        JPH._pamt_index_cache.clear()
        JPH._get_pamt_index(vanilla)
    JPH._pamt_index_cache.clear()
    assert JPH._find_pamt_entry(TWIN, vanilla) is not None


def test_a_left_over_archive_is_not_the_games_file(world):
    pamt, paz = RT._build_nested_pamt(
        [(TWIN, _with(BODY[TWIN], "W"))], compress=False,
        names_as_in_game=True)
    (world.game / "0036").mkdir()
    (world.game / "0036" / "0.pamt").write_bytes(pamt)
    (world.game / "0036" / "0.paz").write_bytes(paz)
    JPH._pamt_index_cache.clear()
    for name in (TWIN, "cfg/a.paac", "a.paac"):
        e = JPH._find_pamt_entry(name, world.game)
        assert Path(e.paz_file).parent.name in ("0010", "0016")


def test_inspect_mod_names_the_file_apply_changes(world):
    from cdumm.engine.mod_diagnostics import _diagnose_json_patch
    out: list[str] = []
    _diagnose_json_patch({"patches": [{"game_file": "a.paac", "changes": [
        _change(BODY[TWIN], "A"), _change(BODY[TWIN], "B")]}]},
        "mod.json", world.game, out)
    report = "\n".join(out)
    assert "FOUND in 0016/" in report
    assert "MISMATCH" not in report


@pytest.mark.parametrize("name", ["act/a.paac", "a.paac"])
def test_inspect_mod_doesnt_look_in_another_file(world, name):
    """The mod is outdated; its bytes are in the twin by accident."""
    from cdumm.engine.mod_diagnostics import _diagnose_json_patch
    was = bytes([0xFA, 0xF3, 0xFC, 0xF5])
    _game_has(world, "0016", {
        TWIN: _put(_put(BODY[TWIN], 0, bytes(400)), 500, was)})
    out: list[str] = []
    _diagnose_json_patch({"patches": [{"game_file": name, "changes": [
        {"offset": 200, "original": was.hex(), "patched": "41414141"}]}]},
        "mod.json", world.game, out)
    report = "\n".join(out)
    assert "MISMATCH in " in report and "at offset 200" in report
    assert "0 verified, 1 mismatched" in report


# ── files of archives mods add ────────────────────────────────────────

def test_two_files_of_an_added_archive_with_one_short_path(world):
    other = "act/deep/er/a.paac"
    _archive_with(world, {
        CHART: _with(BODY[CHART], "W"), other: _with(BODY[CHART], "Z")}, 5)
    world.patch("json", "A", 1)
    got, _said = _got(world, CHART, other)
    assert got == [_with(BODY[CHART], "A", "W"), _with(BODY[CHART], "Z")]


@pytest.mark.parametrize("name", ["a.paac", "act/a.paac"])
def test_two_equal_files_of_an_added_archive_are_not_guessed(world, name):
    other = "act/deep/er/a.paac"
    _game_has(world, "0010", {CHART: BODY[CHART], other: BODY[CHART]})
    its = [_with(BODY[CHART], "W"), _with(BODY[CHART], "Z")]
    _archive_with(world, dict(zip((CHART, other), its, strict=True)), 5)
    _mod(world, "json", [
        {"game_file": name, "changes": [_change(BODY[CHART], "A")]}])
    got, said = _got(world, CHART, other)
    assert got == its
    assert any("does not say which" in m for m in said)


@pytest.mark.parametrize(("priority", "want"), [(1, "W"), (9, "Z")])
def test_a_patch_goes_on_the_better_mods_copy(world, priority, want):
    """Not always on that of the added archive."""
    world.whole(priority)
    world.archive(5)
    world.patch("json", "A", 3)
    got, said = world.apply()
    assert got == "A" + want
    (msg,) = [m for m in said if "was installed without" in m]
    assert msg.startswith("'Archive" if want == "W" else "'Whole")


# ── several mods ship one file ────────────────────────────────────────

@pytest.mark.parametrize("ways", [
    ("whole", "archive"), ("archive", "whole"), ("archive", "archive")])
def test_the_mod_that_loses_a_file_is_named_once(world, ways):
    for i, way in enumerate(ways):
        if way == "archive":
            _archive_with(world, {PREFAB: _with(BODY[PREFAB], "AZ"[i])},
                          1 + 4 * i)
        else:
            world.whole(1 + 4 * i, file=PREFAB)
    said = world.apply(PREFAB)[1]
    (msg,) = said
    assert msg.startswith(f"'{ways[1].title()}xx' was installed without "
                          f"{PREFAB}: '{ways[0].title()}x'")


def test_one_message_for_all_files_two_mods_share(world):
    files = {f"obj/z/{n}.prefab": BODY[PREFAB] for n in "abcde"}
    for letter, priority in (("W", 1), ("Z", 5)):
        _archive_with(world, {
            f: _with(b, letter) for f, b in files.items()}, priority)
    (msg,) = _got(world, PREFAB)[1]
    assert "(+2)" in msg and msg.count(".prefab") == 3


@pytest.mark.parametrize("same", [True, False])
def test_a_copy_that_changes_nothing_isnt_named(world, same):
    body = _with(BODY[PREFAB], "W")
    _archive_with(world, {PREFAB: body}, 1)
    _archive_with(world, {PREFAB: body if same else BODY[PREFAB]}, 5)
    assert _got(world, PREFAB) == ([body], [])


def test_a_number_is_one_mods(world):
    """200 and 1000 share their low byte's place, not their value."""
    game = BODY[CHART]
    for priority, n in ((1, 200), (5, 1000)):
        world.whole(priority, at=40, to=n.to_bytes(4, "little"))
    assert world.sql("SELECT COUNT(*) FROM mods").fetchone() == (2,)
    (got,), (msg,) = _got(world, CHART)
    assert got[40:44] == (200).to_bytes(4, "little")
    assert got[:40] + got[44:] == game[:40] + game[44:]
    assert msg.startswith("'Wholexx'")


@pytest.mark.parametrize(("was", "one", "two"), [
    (struct.pack("<f", 1), struct.pack("<f", 1.5), struct.pack("<f", 4)),
    (struct.pack("<I", 100), struct.pack("<I", 200), struct.pack("<I", 356)),
    (struct.pack("<3f", 1, 1, 1), struct.pack("<3f", *[1.1] * 3),
     struct.pack("<3f", 5, 5, 5)),
])
@pytest.mark.parametrize("swap", [False, True])
def test_numbers_whose_bytes_only_touch_are_not_mixed(
        world, was, one, two, swap):
    game = bytearray(BODY[CHART])
    game[40:40 + len(was)] = was
    _game_has(world, "0010", {CHART: bytes(game)})
    for priority, n in ((1, two if swap else one), (5, one if swap else two)):
        body = bytearray(game)
        body[40:40 + len(n)] = n
        _loose_with(world, CHART, bytes(body), priority)
    got = _got(world, CHART)[0][0]
    assert got[40:40 + len(was)] == (two if swap else one)


@pytest.mark.parametrize("best", [1, 5])
def test_numbers_side_by_side_are_both_mods(world, got, best):
    """One changes the third of four, the other the second and the last."""
    def body(*numbers: float) -> bytes:
        return _put(BODY[CHART], 40, struct.pack("<4f", *numbers))

    _game_has(world, "0010", {CHART: body(1, 1, 0.5, 1)})
    _loose_with(world, CHART, body(1, 1, 0.3, 1), best)
    _loose_with(world, CHART, body(1, 4, 0.5, 2), 3)
    assert got(CHART) == ([body(1, 4, 0.3, 2)], [])


def test_a_line_two_mods_change_has_the_words_of_both(world, got):
    def text(hp: int, mp: int, st: int, last: int = 10) -> bytes:
        return (f'<a hp="{hp}" mp="{mp}" st="{st}"/>\n'
                f'<b hp="{last}"/>\n').encode()
    _game_has(world, "0013", {PLAIN: text(10, 20, 30)})
    _loose_with(world, PLAIN, text(99, 20, 88), 1)
    _loose_with(world, PLAIN, text(55, 77, 30, 66), 5)
    assert got(PLAIN) == ([text(99, 77, 88, 66)], [])


def _line(hp: int = 10, mp: int = 20, st: int = 30, last: int = 10) -> bytes:
    return (f'<a hp="{hp}" mp="{mp}" st="{st}"/>\n<b hp="{last}"/>\n'
            f'<c v="1"/>\n').encode()


@pytest.mark.parametrize("patch", [False, True])
@pytest.mark.parametrize("order", list(itertools.permutations((1, 3, 5))))
def test_three_mods_on_one_line(world, order, patch):
    """The middle word is no other mod's, whoever is best."""
    _game_has(world, "0013", {TEXT: _line()})
    mods = (_line(hp=91), _line(st=92), _line(mp=93, last=94))
    for priority, body in zip(order, mods, strict=True):
        _loose_with(world, TEXT, body, priority)
    want = _line(91, 93, 92, 94)
    if patch:
        at = want.index(b'v="1"') + 3
        want = want[:at] + b"7" + want[at + 1:]
        assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
            {"offset": at, "original": b"1".hex(),
             "patched": b"7".hex()}]}], 2)
    assert _got(world, TEXT) == ([want], [])


@pytest.mark.parametrize(("best", "other"), [
    (b"21", b"100"), (b"11", b"100"), (b"21", b"20"), (b"100", b"21"),
    (b"20", b"200"), (b"1", b"1000"), (b"-1", b"-10")])
@pytest.mark.parametrize("patch", [None, 1, 5])
def test_a_longer_value_leaves_nothing_behind(world, best, other, patch):
    """100 under 21 left ``h="21""``. Who loses the value is named, but not
    where a patch is all that takes it: that is what the order is for."""
    def line(h: bytes) -> bytes:
        return b"<a " + (b'h="' + h + b'"').ljust(9) + b'm="20"/>\n'

    game = line(b"10")
    _game_has(world, "0013", {TEXT: game})
    for priority, h in ((1, best), (5, other)):
        if patch != priority:
            _loose_with(world, TEXT, line(h), priority)
            continue
        start, end = 6, 6 + max(len(h), 2) + 2
        assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
            {"offset": start, "original": game[start:end].hex(),
             "patched": line(h)[start:end].hex()}]}], priority)
    got, said = _got(world, TEXT)
    assert got == [line(best)]
    if patch and len(other) <= len(best) and other != b"20":
        assert not said
        return
    assert len(said) == 1, said
    loser = "Mod" if patch == 5 else "Loose"
    assert said[0].startswith(f"'{loser}"), said


@pytest.mark.parametrize("patch", [1, 3, 5])
def test_a_whole_file_that_loses_is_named_beside_a_patch(world, patch):
    """Wherever the patch of another line is in the order."""
    _game_has(world, "0013", {TEXT: _line()})
    at = _line().index(b'v="1"') + 3
    assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
        {"offset": at, "original": "31", "patched": "37"}]}], patch)
    better, worse = [p for p in (1, 3, 5) if p != patch]
    _loose_with(world, TEXT, _line(hp=91), better)
    _loose_with(world, TEXT, _line(hp=92), worse)
    want = _line(hp=91)
    got, said = _got(world, TEXT)
    assert got == [want[:at] + b"7" + want[at + 1:]]
    (msg,) = said
    assert msg.startswith("'Loosexxx'") and "'Loosexx'" in msg


@pytest.mark.parametrize("patch", [1, 5])
def test_one_longer_word_doesnt_cost_the_other_lines(world, patch):
    def text(h: bytes, last: bytes) -> bytes:
        return b"".join(b"<a " + (b'h="' + v + b'"').ljust(9) + b"/>\n"
                        for v in (h, last))

    game = text(b"10", b"10")
    _game_has(world, "0013", {TEXT: game})
    bodies = {1: text(b"1000", b"10"), 5: text(b"20", b"77")}
    for priority, body in bodies.items():
        if patch != priority:
            _loose_with(world, TEXT, body, priority)
            continue
        half = len(game) // 2
        assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
            {"offset": at, "original": game[at:at + 6].hex(),
             "patched": body[at:at + 6].hex()} for at in (6, half + 6)
            if game[at:at + 6] != body[at:at + 6]]}], priority)
    assert _got(world, TEXT) == ([text(b"1000", b"77")], [])


@pytest.mark.parametrize("patch", [1, 5])
def test_two_mods_make_one_word_longer_alike(world, patch):
    """And the worse one changes more, there and on another line."""
    def text(h: bytes, m: bytes, last: bytes) -> bytes:
        return (b'<a h="' + h + b'"').ljust(13) + b'm="' + m \
            + b'"/>\n<b k="' + last + b'"/>\n'

    game = text(b"10", b"20", b"7")
    _game_has(world, "0013", {TEXT: game})
    bodies = {1: text(b"100", b"20", b"7"), 5: text(b"100", b"30", b"9")}
    for priority, body in bodies.items():
        if patch != priority:
            _loose_with(world, TEXT, body, priority)
            continue
        places = [(6, 10), (16, 18), (game.index(b'k="') + 3,) * 2]
        assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
            {"offset": a, "original": game[a:b].hex(),
             "patched": body[a:b].hex()}
            for a, b in ((a, max(b, a + 1)) for a, b in places)
            if game[a:b] != body[a:b]]}], priority)
    assert _got(world, TEXT) == ([bodies[5]], [])


@pytest.mark.parametrize("order", list(itertools.permutations((1, 3, 5))))
def test_three_mods_on_one_line_by_either_route(world, got, order):
    _game_has(world, "0013", {PLAIN: _line()})
    for priority, body in zip(order, (
            _line(hp=91), _line(st=92), _line(mp=93, last=94)), strict=True):
        _loose_with(world, PLAIN, body, priority)
    assert got(PLAIN) == ([_line(91, 93, 92, 94)], [])


@pytest.mark.parametrize(("two", "named"), [
    (b'<r a="10" b="20" c="77"   />', True),
    (b'<r a="100" b="20" c="30"  />', False)])
def test_the_mod_that_has_nothing_in_is_named(world, got, two, named):
    one = b'<r a="100" b="20" c="30"  />'
    _game_has(world, "0013", {PLAIN: b'<r a="10" b="20" c="30"   />'})
    _loose_with(world, PLAIN, one, 1)
    _loose_with(world, PLAIN, two, 5)
    bodies, said = got(PLAIN)
    assert bodies == [one]
    assert [m.split("'")[1] for m in said] == ["Loosexx"] * named


@pytest.mark.parametrize("low", [True, False])
def test_a_lower_whole_file_doesnt_pull_the_best_one_down(world, got, low):
    """In place the two were one file, which then was below the patch."""
    def text(a: bytes, c: bytes, k: int = 10, z: int = 5) -> bytes:
        return (b'<i a="' + a + b'" c="' + c + b'"').ljust(22) \
            + f'/>\n<i k="{k}"/>\n<i z="{z}"/>\n'.encode()

    game = text(b"10", b"100")
    _game_has(world, "0013", {PLAIN: game})
    _loose_with(world, PLAIN, text(b"20", b"100", k=77), 3)
    if low:
        _loose_with(world, PLAIN, text(b"10", b"100", z=9), 7)
    assert not _mod(world, "json", [{"game_file": PLAIN, "changes": [
        {"offset": 5, "original": b'"10"'.hex(), "patched": b'"12"'.hex()},
        {"offset": 12, "original": b'"100"'.hex(),
         "patched": b'"12" '.hex()}]}], 5)
    bodies, said = got(PLAIN)
    assert bodies == [text(b"20", b"100", 77, 9 if low else 5)]
    assert [m.split("'")[1][:3] for m in said] == ["Mod"]


@pytest.mark.parametrize("folders", [1, 2])
@pytest.mark.parametrize("best", [1, 5])
def test_a_patch_and_the_archive_it_would_lose_to(world, folders, best):
    """Made on the archive's file the better patch found the other value."""
    def text(*values: bytes) -> bytes:
        return b"".join(b'<i a="' + v + b'"/>\n' for v in values)

    game = text(b"100", b"red", b"red")
    _game_has(world, "0013", {TEXT: game})
    _archive_with(world, {TEXT: text(b"200", b"red", b"low"), **(
        {CHART: _with(BODY[CHART], "Z")} if folders > 1 else {})}, 3)
    assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
        {"offset": 6, "original": b"100".hex(), "patched": b"150".hex()},
        {"offset": game.rindex(b"red"), "original": b"red".hex(),
         "patched": b"sky".hex()}]}], best)
    (body, chart), said = _got(world, TEXT, CHART)
    assert chart == (_with(BODY[CHART], "Z") if folders > 1 else None)
    if best < 3:
        assert body == text(b"150", b"red", b"sky")
        assert [m.split("'")[1][:7] for m in said] == ["Archive"]
    else:
        assert body == text(b"200", b"red", b"low")
        assert [m.split("'")[1][:3] for m in said] == ["Mod"]


@pytest.mark.parametrize("best", [1, 5])
def test_a_patch_and_an_archive_share_a_file(world, best):
    """Each number is the better mod's, and both are in."""
    _archive_with(world, {CHART: _with(BODY[CHART], "W", "Z")}, 3)
    assert not _mod(world, "json", [{"game_file": CHART, "changes": [
        _change(BODY[CHART], "A"),
        {**_change(BODY[CHART], "W"), "patched": b"BBBB".hex()}]}], best)
    want = _with(BODY[CHART], "A", "W", "Z")
    if best < 3:
        want = _put(want, 120, b"BBBB")
    assert _got(world, CHART) == ([want], [])


def test_a_better_patch_that_makes_the_file_shorter(world):
    """The archive's file has another value where it does that."""
    def text(a: bytes, b: bytes) -> bytes:
        return b'<i a="' + a + b'"/>\n<i b="' + b + b'"/>\n'

    game = text(b"100", b"red")
    _game_has(world, "0013", {TEXT: game})
    _archive_with(world, {TEXT: text(b"100", b"low")}, 3)
    assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
        {"offset": 6, "original": b"100".hex(), "patched": b"150".hex()},
        {"offset": game.index(b"red"), "original": b"red".hex(),
         "patched": b"1".hex()}]}], 1, allow_partial_apply=True)
    bodies, said = _got(world, TEXT)
    assert bodies == [text(b"150", b"1")]
    assert [m.split("'")[1][:7] for m in said] == ["Archive"]


@pytest.mark.parametrize("part", [True, False])
def test_what_fits_of_a_worse_patch_stays_on_the_archive(world, part):
    def text(*values: bytes) -> bytes:
        return b"".join(b'<i a="' + v + b'"/>\n' for v in values)

    game = text(b"red", b"blue")
    _game_has(world, "0013", {TEXT: game})
    _archive_with(world, {TEXT: text(b"low", b"blue")}, 3)
    assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
        {"offset": game.index(was), "original": was.hex(),
         "patched": now.hex()}
        for was, now in ((b"red", b"sky"), (b"blue", b"pink"))]}], 5,
        allow_partial_apply=part)
    bodies, said = _got(world, TEXT)
    assert bodies == [text(b"low", b"pink" if part else b"blue")]
    assert said


def test_a_worse_patch_doesnt_tear_a_word_of_the_archive(world):
    """It changes 21 to -1 by the first letter; the archive has 20 there."""
    def text(a: bytes, b: bytes) -> bytes:
        return b'<i a="' + a + b'"/>\n<i b="' + b + b'"/>\n'

    game = text(b"21", b"red")
    _game_has(world, "0013", {TEXT: game})
    _archive_with(world, {TEXT: text(b"20", b"low")}, 3)
    assert not _mod(world, "json", [{"game_file": TEXT, "changes": [
        {"offset": game.index(b"21"), "original": b"2".hex(),
         "patched": b"-".hex()},
        {"offset": game.index(b"red"), "original": b"red".hex(),
         "patched": b"sky".hex()}]}], 5, allow_partial_apply=True)
    bodies, said = _got(world, TEXT)
    assert bodies == [text(b"20", b"low")]
    assert said


def test_half_a_number_isnt_left(world, got):
    """The worse mod's changed bytes of it lie apart."""
    def body(n: int, m: int) -> bytes:
        return _put(BODY[CHART], 40, struct.pack("<2I", n, m))

    _game_has(world, "0010", {CHART: body(1000, 5)})
    _loose_with(world, CHART, body(232, 5), 1)
    _loose_with(world, CHART, body(1 << 30, 7), 3)
    assert got(CHART) == ([body(232, 7)], [])


def test_a_texts_values_are_not_mixed(world):
    at = BODY[TEXT].index(b"10px")
    world.whole(1, at=at, file=TEXT, to=b"15px")
    world.whole(5, at=at, file=TEXT, to=b"90px")
    world.whole(6, at=at + 22 * 5, file=TEXT, to=b"77px")
    got = _got(world, TEXT)[0][0]
    assert got == BODY[TEXT][:at] + b"15px" + BODY[TEXT][
        at + 4:at + 110] + b"77px" + BODY[TEXT][at + 114:]


def test_equal_priorities_blame_the_mod_that_wins(world):
    world.archive(5, PREFAB)
    world.whole(5, file=PREFAB)
    got, (msg,) = world.apply(PREFAB)
    lost, won = ("Archive", "Whole") if got == "W" else ("Whole", "Archive")
    assert msg.startswith(f"'{lost}") and f": '{won}" in msg


def test_an_older_copy_of_a_patch_is_no_whole_file(world):
    """An older import didn't mark the patched copy it stored."""
    mod = world.patch("zip", "A", 1)
    world.archive(5)
    (stored,), = world.sql("SELECT delta_path FROM mod_deltas WHERE "
                           "mod_id = ?", (mod,)).fetchall()
    data, meta = load_entry_delta(Path(stored))
    del meta["byte_patch"]
    save_entry_delta(data, meta, Path(stored))
    got, said = world.apply()
    assert got == "AZ"
    assert not any("was installed without" in m for m in said)


@pytest.mark.parametrize("priority", [1, 9])
def test_a_patch_on_the_archive_after_a_damaged_one(world, priority):
    """Its copy is what the patch is on: not served besides, nor named."""
    world.archive(2)
    world.archive(5)
    (stored,), = world.sql(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = 1 AND file_path "
        "LIKE '%0.paz'").fetchall()
    Path(stored).write_bytes(b"short")
    world.patch("json", "A", priority)
    got, said = world.apply()
    assert got == "AZ"
    assert [m for m in said if "was installed without" in m and CHART in m] \
        == []
