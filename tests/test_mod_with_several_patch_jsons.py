"""A mod with a manifest can bring a folder of byte-patch JSONs
(``patches_dir``). Two of them that change the same game file are both made,
and its loose files leave the patched ones in the same archive alone.

The game is test_same_name_files' synthetic one; the mods are made up.
"""
from __future__ import annotations

import json

import pytest

from cdumm.engine import import_handler as I
from cdumm.engine.snapshot_manager import SnapshotManager
from tests.test_same_name_files import (  # noqa: F401
    ALONE,
    COMMON,
    GAME,
    MENU,
    bench,
)

MANIFEST = json.dumps({
    "format": "crimson_sharp_mod_v1", "id": "Made Up",
    "files_dir": "files", "patches_dir": "patches"})
OLD = GAME[ALONE]


def _change(at: int, new: bytes, n: int = 1, data: bytes = OLD) -> dict:
    return {"offset": at, "original": data[at:at + n].hex(),
            "patched": new.hex()}


def _json(*changes, file: str = ALONE, **more) -> str:
    return json.dumps({"patches": [
        {"game_file": file, "changes": list(changes)}], **more})


def _mod(patches: dict, files: dict | None = None) -> dict:
    return {"manifest.json": MANIFEST,
            **{f"patches/{n}": b for n, b in patches.items()},
            **{f"files/{n}": b for n, b in (files or {}).items()}}


def _made(bench, patches, files=None):  # noqa: F811
    res = bench.drop(_mod(patches, files))
    assert not res.error, res.error
    served, _said = bench.apply()
    return served, res.info or ""


@pytest.mark.parametrize("name", [
    ALONE, "0004/" + ALONE, "alone.pasound", ALONE.upper(),
    ALONE.replace("/", "\\")])
def test_both_jsons_are_made(bench, name):  # noqa: F811
    served, info = _made(bench, {
        "a.json": _json(_change(1, b"#")),
        "b.json": _json(_change(9, b"%"), file=name)})
    assert served == {ALONE: OLD[:1] + b"#" + OLD[2:9] + b"%" + OLD[10:]}
    assert "installed" not in info


@pytest.mark.parametrize("sizes", [
    (1, 40, 1), (40, 1, 1), (40, 40, 40), (1, 1, 40), (1, 1, 1), (30, 1, 1)])
def test_jsons_that_make_the_file_longer_or_shorter(bench, sizes):  # noqa: F811
    """Five bytes each at 10, 20 and 30 become ``sizes`` many."""
    served, _ = _made(bench, {
        f"{i}.json": _json(_change(10 * i, b"#" * n, 5))
        for i, n in enumerate(sizes, 1)})
    want = OLD
    for i, n in reversed(list(enumerate(sizes, 1))):
        want = want[:10 * i] + b"#" * n + want[10 * i + 5:]
    assert served == {ALONE: want}


def test_one_json_that_makes_the_file_longer(bench):  # noqa: F811
    served, _ = _made(bench, {"a.json": _json(_change(10, b"#" * 40, 5))})
    assert served == {ALONE: OLD[:10] + b"#" * 40 + OLD[15:]}


@pytest.mark.parametrize("order", [("a", "B"), ("B", "a")])
def test_the_later_name_wins_a_place_both_change(bench, order):  # noqa: F811
    served, _ = _made(bench, {
        f"{n}.json": _json(_change(3, n.encode())) for n in order})
    assert served == {ALONE: OLD[:3] + b"B" + OLD[4:]}


LONG = _change(10, b"#" * 12, 5)
SHORT = _change(10, b"~", 5)
INSERT = {"type": "insert", "offset": 10, "bytes": b"++++".hex()}


@pytest.mark.parametrize(("edit", "new", "n"), [
    (LONG, b"#" * 12, 5), (SHORT, b"~", 5), (INSERT, b"++++", 0)])
def test_an_edit_several_jsons_have_is_made_once(
        bench, edit, new, n):  # noqa: F811
    served, info = _made(bench, {
        "a.json": _json(edit, _change(60, b"A")),
        "b.json": _json(edit, _change(80, b"B")),
        "c.json": _json(edit)})
    want = bytearray(OLD)
    want[60:61], want[80:81] = b"A", b"B"
    want[10:10 + n] = new
    assert served == {ALONE: bytes(want)} and not info


@pytest.mark.parametrize(("first", "last", "new"), [
    (LONG, SHORT, b"~"), (SHORT, LONG, b"#" * 12)])
def test_the_later_name_wins_whatever_the_lengths(
        bench, first, last, new):  # noqa: F811
    served, info = _made(bench, {
        "a.json": _json(first), "b.json": _json(last, _change(80, b"B"))})
    assert served == {ALONE: OLD[:10] + new + OLD[15:80] + b"B" + OLD[81:]}
    assert not info


@pytest.mark.parametrize("edit", [
    _change(12, b"%"), _change(12, b"%" * 9, 8), _change(5, b"%" * 6, 6),
    {"type": "insert", "offset": 12, "bytes": "25"}])
@pytest.mark.parametrize("order", ["ab", "ba"])
def test_edits_of_parts_of_the_same_bytes_are_not_mixed(
        bench, edit, order):  # noqa: F811
    served, info = _made(bench, {
        f"{order[0]}.json": _json(LONG), f"{order[1]}.json": _json(edit)})
    first = LONG if order == "ab" else edit
    at = first["offset"]
    new = bytes.fromhex(first.get("patched") or first["bytes"])
    n = len(first.get("original", "")) // 2
    assert served == {ALONE: OLD[:at] + new + OLD[at + n:]}
    assert "b.json was not installed" in info and "put together" in info


@pytest.mark.parametrize(("a", "b", "want"), [
    ((12, 1), (10, 4), b"BBBB"), ((10, 4), (12, 1), b"AABA"),
    ((12, 4), (10, 4), b"BBBBAA"), ((10, 4), (12, 4), b"AABBBB")])
def test_the_later_name_wins_the_bytes_both_change(
        bench, a, b, want):  # noqa: F811
    served, info = _made(bench, {
        f"{x}.json": _json(_change(at, x.encode() * n, n))
        for x, (at, n) in (("A", a), ("B", b))})
    assert served == {ALONE: OLD[:10] + want + OLD[10 + len(want):]}
    assert not info


def test_an_insert_before_bytes_another_json_changes(bench):  # noqa: F811
    served, info = _made(bench, {
        "a.json": _json(INSERT), "b.json": _json(_change(10, b"B")),
        "c.json": _json({**INSERT, "bytes": "2B 2B 2B 2B"})})
    assert served == {ALONE: OLD[:10] + b"++++B" + OLD[11:]} and not info


#: Bytes 40 to 128 are each found there only
DRIFTED = bytes(40) + bytes(range(1, 90)) + bytes(271)


@pytest.mark.parametrize("order", ["ab", "ba"])
def test_a_change_found_at_another_offset(tmp_path, order):
    """Its place is where it was found, not where the mod says."""
    from cdumm.engine import json_patch_handler as J
    # Both moved back by 140, and the first makes the file longer
    one = [{"offset": at + 140, "original": DRIFTED[at:at + 8].hex(),
            "patched": new.hex()}
           for at, new in ((60, b"\xff" * 12), (80, b"\xdd" * 8))]
    two = [{"offset": 100, "original": DRIFTED[100:104].hex(),
            "patched": "ee" * 4}]
    made = []
    for changes in (one, two) if order == "ab" else (two, one):
        data, pieces = bytearray(DRIFTED), []
        J._apply_byte_patches(data, changes, vanilla_data=DRIFTED,
                              pieces_out=pieces)
        assert J._built(DRIFTED, pieces) == data
        made = J._joined(made, pieces)
    assert J._built(DRIFTED, made) == (
        DRIFTED[:60] + b"\xff" * 12 + DRIFTED[68:80] + b"\xdd" * 8
        + DRIFTED[88:100] + b"\xee" * 4
        + DRIFTED[104:])


def test_a_change_that_does_not_fit_stays_out(bench):  # noqa: F811
    """Also when another JSON changes bytes near it."""
    stale = {"offset": 100, "original": OLD[160:168].hex(),
             "patched": b"########".hex()}
    alone, said = _made(bench, {"a.json": _json(_change(5, b"A"), stale)})
    assert alone == {ALONE: OLD[:5] + b"A" + OLD[6:]}
    assert "1 of 2 changes to" in said
    bench.db.connection.execute("DELETE FROM mods WHERE name = 'Made Up'")
    served, info = _made(bench, {
        "a.json": _json(_change(5, b"A"), stale),
        "b.json": _json(_change(98, b"B"))})
    assert info == said
    assert served == {ALONE: alone[ALONE][:98] + b"B" + alone[ALONE][99:]}


def test_edits_side_by_side_are_both_made(bench):  # noqa: F811
    served, info = _made(bench, {
        "a.json": _json(LONG),
        "b.json": _json(_change(15, b"%%", 1), _change(9, b"!!", 1)),
        "c.json": _json({"type": "insert", "offset": 40, "bytes": "2b"}),
        "d.json": _json({"type": "insert", "offset": 40, "bytes": "2d"})})
    assert served == {ALONE: OLD[:9] + b"!!" + b"#" * 12 + b"%%"
                      + OLD[16:40] + b"-+" + OLD[40:]} and not info


def test_one_signature_read_in_two_ways(bench):  # noqa: F811
    """The offsets of the first count from the start of the file."""
    sig = OLD[:4].hex()

    def one(*changes):
        return json.dumps({"patches": [{
            "game_file": ALONE, "signature": sig, "changes": changes}]})
    served, info = _made(bench, {
        "a.json": one(_change(60, b"A" * 6, 6)),
        "b.json": one({**_change(20, b"B" * 6, 6), "offset": 16})})
    assert served == {ALONE: OLD[:20] + b"B" * 6 + OLD[26:60] + b"A" * 6
                      + OLD[66:]} and not info


@pytest.mark.parametrize(("body", "why"), [
    (_json({"offset": 5, "original": "0001", "patched": "0002"}),
     "1 of 1 changes to"),
    (_json(_change(9, b"%"), {"offset": 999, "original": "00",
                              "patched": "01"}), "1 of 2 changes to"),
    (_json({**INSERT, "bytes": "zz"}), "1 of 1 changes to"),
    (_json({**INSERT, "offset": 999}), "1 of 1 changes to"),
    (json.dumps({"patches": [{"changes": [_change(9, b"%")]}]}),
     "doesn't name its game file"),
    (json.dumps({"patches": None}), "it changes nothing in any game file"),
    ("", "it is damaged or no patch"),
    (json.dumps({"changes": []}), "no byte patches"),
    ("[1]", "no byte patches")])
def test_a_json_that_does_not_fit_is_named(bench, body, why):  # noqa: F811
    served, info = _made(bench, {
        "a.json": _json(_change(1, b"#")), "b.json": body})
    assert served[ALONE][:9] == OLD[:1] + b"#" + OLD[2:9]
    assert "patches/b.json was not installed, or only in part" in info
    assert why in info


@pytest.mark.parametrize("more", [[], [_change(60, b"B")]])
def test_a_change_to_what_the_game_has_takes_nothing_back(
        bench, more):  # noqa: F811
    same = _change(10, OLD[10:15], 5)
    served, info = _made(bench, {
        "a.json": _json(LONG), "b.json": _json(same, *more)})
    want = bytearray(OLD)
    if more:
        want[60:61] = b"B"
    want[10:15] = b"#" * 12
    assert served == {ALONE: bytes(want)} and not info


def test_a_growing_change_the_file_has_already(bench):  # noqa: F811
    there = {"offset": 10, "original": b"\1".hex(), "patched": OLD[10:14].hex()}
    served, info = _made(bench, {
        "a.json": _json(there, _change(5, b"A")),
        "b.json": _json(_change(50, b"B"))})
    assert served == {ALONE: OLD[:5] + b"A" + OLD[6:50] + b"B" + OLD[51:]}
    assert not info


def test_a_loose_json_is_not_called_a_bad_patch(bench):  # noqa: F811
    mod = _mod({"a.json": _json(_change(1, b"#"))},
               {"0004/sound/menu.json": '{"a": 1}'})
    mod["manifest.json"] = MANIFEST.replace('"patches"', '"."')
    assert "no byte patches" not in (bench.drop(mod).info or "")


def test_the_same_fault_is_named_once(bench):  # noqa: F811
    _, info = _made(bench, {"a.json": json.dumps({"patches": [
        {"changes": []}] * 30 + [
            {"game_file": ALONE, "changes": [_change(1, b"#")]}]})})
    assert info.count("doesn't name its game file") == 1


def test_the_mods_own_info_files_are_not_named(bench):  # noqa: F811
    mod = _mod({"a.json": _json(_change(1, b"#")), "modinfo.json": "{}"})
    mod["manifest.json"] = MANIFEST.replace('"patches"', '"."')
    res = bench.drop(mod)
    assert not res.error and not res.info
    served, _ = bench.apply()
    assert served == {ALONE: OLD[:1] + b"#" + OLD[2:]}


def test_a_mod_whose_only_json_does_not_fit(bench):  # noqa: F811
    res = bench.drop(_mod({"a.json": _json(
        {"offset": 5, "original": "0001", "patched": "0002"})}))
    assert res.error and "manifest" not in res.error, res.error


def test_the_one_that_does_not_work_is_named(bench):  # noqa: F811
    served, info = _made(bench, {
        "a.json": _json(_change(1, b"#")),
        "bad.json": _json(_change(1, b"#"), file="no/such.pasound"),
        "broken.json": "{ not json",
        "sub/c.json": _json(_change(9, b"%"))})
    assert served == {ALONE: OLD[:1] + b"#" + OLD[2:9] + b"%" + OLD[10:]}
    assert "patches/bad.json was not installed" in info
    assert "patches/broken.json was not installed" in info
    assert "a.json" not in info and "c.json" not in info


def test_a_json_with_a_mark_at_its_start_is_read(bench):  # noqa: F811
    served, info = _made(bench, {
        "a.json": b"\xef\xbb\xbf" + _json(_change(1, b"#")).encode()})
    assert served == {ALONE: OLD[:1] + b"#" + OLD[2:]} and not info


@pytest.mark.parametrize("new", [b"#", b"#" * 60])
def test_loose_files_keep_the_patches_in_their_archive(
        bench, new):  # noqa: F811
    whole = b"a whole new menu, and that is quite a bit longer " * 9
    served, info = _made(bench, {"a.json": _json(_change(1, new))},
                         {"0004/" + COMMON: whole})
    assert served == {ALONE: OLD[:1] + new + OLD[2:], COMMON: whole}
    assert "whole" not in info


@pytest.mark.parametrize("new", [b"#", b"#" * 60])
@pytest.mark.parametrize("whole", [b"short", b"long " * 90])
def test_a_file_that_is_patched_and_brought_whole(
        bench, new, whole):  # noqa: F811
    served, info = _made(bench, {"a.json": _json(_change(1, new))},
                         {"0004/" + ALONE: whole})
    assert served == {ALONE: whole}
    assert "installed, without the patches" in info


def test_a_folder_imports_the_same(bench, tmp_path):  # noqa: F811
    root = tmp_path / "Made Up"
    for name, body in _mod({
            "a.json": _json(_change(1, b"#")),
            "b.json": _json(_change(9, b"%"))}).items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(body, encoding="utf-8")
    res = I.import_from_folder(root, bench.game, bench.db,
                               SnapshotManager(bench.db), bench.env["deltas"])
    assert not res.error, res.error
    bench.db.connection.execute("UPDATE mods SET enabled = 1")
    bench.db.connection.commit()
    served, _ = bench.apply()
    assert served == {ALONE: OLD[:1] + b"#" + OLD[2:9] + b"%" + OLD[10:]}


def test_jsons_for_different_files(bench):  # noqa: F811
    served, _ = _made(bench, {
        "a.json": _json(_change(1, b"#" * 50)),
        "b.json": _json(_change(1, b"%" * 50, data=GAME[COMMON]),
                        file=COMMON)})
    assert served == {ALONE: OLD[:1] + b"#" * 50 + OLD[2:],
                      COMMON: GAME[COMMON][:1] + b"%" * 50 + GAME[COMMON][2:]}
    assert MENU not in served
