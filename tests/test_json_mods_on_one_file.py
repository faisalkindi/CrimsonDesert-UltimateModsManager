"""Several JSON mods that change one game file, which isn't a data table.

Their changes were made one after the other by place. Where two reach into
each other the later place won, not the better mod, and a number could get
bytes of both: 200 and 1000 made 968. Next to a file another mod ships
whole, all of them counted as the best one of them.
"""
from __future__ import annotations

import json
import random
import time

import pytest

from cdumm.engine import import_handler as IH
from cdumm.engine import json_patch_handler as JPH
from cdumm.engine import runtime_apply as RA
from tests import test_runtime_apply as RT
from tests.test_inplace_install import _apply, game  # noqa: F401
from tests.test_patches_and_copies_of_one_file import (  # noqa: F401
    BODY,
    CHART,
    PREFAB,
    TEXT,
    world,
)

AT = 200        # a number of the game's file
FAR = 600       # and a place nobody else changes


def _u32(n: int) -> bytes:
    return n.to_bytes(4, "little")


@pytest.fixture(autouse=True)
def _numbers(monkeypatch):
    """The game's number at AT is 100, with 9 1 1 before it, and at 700 are
    bytes it has nowhere else."""
    for file in (CHART, PREFAB):
        body = bytearray(BODY[file])
        body[AT - 3:AT + 4] = bytes((9, 1, 1)) + _u32(100)
        body[700:716] = b"only-once-in-it!"
        monkeypatch.setitem(BODY, file, bytes(body))


def _json(w, priority: int, *changes: tuple, file: str = CHART,
          **more) -> int:
    """A JSON mod; a change is its place, the new bytes and, where it isn't
    what the game has there, the old ones."""
    w.n += 1
    src = w.root / "in" / f"P{priority}-{w.n}" / "mod.json"
    src.parent.mkdir(parents=True)
    src.write_text(json.dumps({
        "name": src.parent.name, **more, "patches": [{
            "game_file": file, "changes": [
                {"offset": at, "patched": new.hex(), "original": (
                    old[0] if old else BODY[file][at:at + len(new)]).hex()}
                for at, new, *old in changes]}]}), encoding="utf-8")
    return w._take(IH.import_from_json_patch(src, *w._args()),
                       priority)


def _served(w, file: str = CHART) -> tuple[bytes, list[str]]:
    errors, said = RT._run_apply(w.e)[1:]
    assert not errors, errors
    out = RA.files_dir(w.game) / file
    return out.read_bytes() if out.exists() else BODY[file], said


def _number(body: bytes) -> int:
    return int.from_bytes(body[AT:AT + 4], "little")


@pytest.mark.parametrize("file", [CHART, PREFAB])
@pytest.mark.parametrize("part, number, first, want", [
    ((0, b"\xc8"), 1000, "part", 200),
    ((0, b"\xc8"), 1000, "number", 1000),
    ((1, b"\x07"), 1000, "part", 1892),
    ((1, b"\x07"), 1000, "number", 1000),
])
def test_a_number_is_the_better_mods(world, file, part, number, first, want):  # noqa: F811
    """One mod writes a byte of it, the other all four."""
    at, new = part
    _json(world, 2 if first == "part" else 5, (AT + at, new), file=file)
    _json(world, 5 if first == "part" else 2, (AT, _u32(number)), file=file)
    body, said = _served(world, file)
    assert (_number(body), said) == (want, [])


@pytest.mark.parametrize("archive", [1, 9])
def test_a_number_in_the_file_of_an_added_archive(world, archive):  # noqa: F811
    world.archive(archive)
    _json(world, 2, (AT, b"\xc8"))
    _json(world, 5, (AT, _u32(1000)))
    body, _said = _served(world)
    assert _number(body) == 200 and b"ZZZZ" in body


@pytest.mark.parametrize("before", [1, 2, 3])
@pytest.mark.parametrize("best, other", [
    (1000, 70000), (70000, 1000), (1000, 99999999)])
def test_bytes_before_the_number(world, before, best, other):  # noqa: F811
    """Two mods that write the same place, which starts before the number."""
    at = AT - before
    for priority, number in ((1, best), (5, other)):
        _json(world, priority, (at, BODY[CHART][at:AT] + _u32(number)))
    body, said = _served(world)
    assert (_number(body), said) == (best, [])


@pytest.mark.parametrize("before", [0, 1, 2, 3])
def test_the_number_after_it_stays(world, before):  # noqa: F811
    """The lower mod writes two numbers from a place before the first."""
    at = AT - before
    _json(world, 1, (AT, _u32(1000)))
    _json(world, 5, (at, BODY[CHART][at:AT] + _u32(555) + _u32(70000)))
    body, said = _served(world)
    assert (_number(body), body[AT + 4:AT + 8], said) == (
        1000, _u32(70000), [])


def test_a_lower_mod_takes_nothing_from_two_above_it(world):  # noqa: F811
    _json(world, 1, (AT, b"\x51"))
    _json(world, 3, (AT + 3, b"\x53"))
    _json(world, 9, (AT, b"\x77" * 4))
    body, _said = _served(world)
    assert (body[AT], body[AT + 3]) == (0x51, 0x53)


@pytest.mark.parametrize("priority, want", [
    (1, b"DRIFTED-SIXTEEN!"), (9, b"AAAATED-SIXTEEN!")])
def test_a_change_the_game_moved(world, priority, want):  # noqa: F811
    """It is looked for in the game's file, not in what another mod left."""
    _json(world, priority, (900, b"DRIFTED-SIXTEEN!", BODY[CHART][700:716]))
    _json(world, 5, (700, b"AAAA"))
    body, said = _served(world)
    assert (body[700:716], said) == (want, [])


def test_the_game_has_the_better_mods_number(world):  # noqa: F811
    _json(world, 1, (AT, _u32(100), _u32(50)))
    _json(world, 5, (AT, _u32(1000)), (FAR, b"FFFF"))
    body, said = _served(world)
    assert (_number(body), body[FAR:FAR + 4], said) == (100, b"FFFF", [])


@pytest.mark.parametrize("best, want", [
    ("digit", b"15px"), ("word", b"99px")])
def test_a_word_is_the_better_mods(world, best, want):  # noqa: F811
    at = BODY[TEXT].index(b"10px")
    _json(world, 1 if best == "digit" else 5, (at + 1, b"5"), file=TEXT)
    _json(world, 5 if best == "digit" else 1, (at, b"99px"), file=TEXT)
    body, said = _served(world, TEXT)
    assert (body[at:at + 4], said) == (want, [])


def test_two_mods_in_one_word_and_line(world):  # noqa: F811
    at = BODY[TEXT].index(b"10px")
    _json(world, 1, (at, b"20"), (at + 6, b"\t"), file=TEXT)
    _json(world, 5, (at + 2, b"em"), file=TEXT)
    body, said = _served(world, TEXT)
    assert (body[at:at + 7], said) == (b"20em; \t", [])


# ── next to a file another mod ships whole ─────────────────────────────


@pytest.mark.parametrize("best, whole, last, want", [
    (1, 3, 5, 3333), (1, 7, 5, 5555), (3, 1, 5, 3333), (1, 5, 5, 5555)])
def test_each_json_mod_has_its_own_place(world, best, whole, last, want):  # noqa: F811
    """The best one changes something else. It lent the last one its rank."""
    _json(world, best, (FAR, b"FFFF"))
    world.whole(whole, at=AT, to=_u32(3333))
    _json(world, last, (AT, _u32(5555)))
    body, said = _served(world)
    assert (_number(body), body[FAR:FAR + 4], said) == (want, b"FFFF", [])


def test_the_best_of_two_whole_files(world):  # noqa: F811
    for priority, number in ((2, 2222), (4, 4444)):
        world.whole(priority, at=AT, to=_u32(number))
    _json(world, 1, (FAR, b"FFFF"))
    _json(world, 3, (AT, _u32(3333)))
    _json(world, 5, (AT, _u32(5555)))
    body, _said = _served(world)
    assert (_number(body), body[FAR:FAR + 4]) == (2222, b"FFFF")


def test_a_flag_next_to_the_number(world):  # noqa: F811
    """The best mod's two bytes end where the others' number starts. They
    took half of it to be theirs."""
    _json(world, 1, (AT - 2, b"\7\7"))
    world.whole(3, at=AT, to=_u32(70000))
    _json(world, 5, (AT, _u32(99999999)))
    body, said = _served(world)
    assert (body[AT - 2:AT], _number(body), said) == (b"\7\7", 70000, [])


@pytest.mark.parametrize("best", [True, False])
def test_a_flag_below_the_whole_file(world, best):  # noqa: F811
    """It lies next to the number, and nobody else changes it."""
    if best:
        _json(world, 1, (FAR, b"FFFF"))
    world.whole(3, at=AT, to=_u32(70000))
    _json(world, 5, (AT - 2, b"\7\7"))
    body, said = _served(world)
    assert (body[AT - 2:AT], _number(body), said) == (b"\7\7", 70000, [])


def test_two_low_mods_dont_outvote_the_whole_file(world):  # noqa: F811
    """Both change its word. As one with the best mod they would fit."""
    at, far = BODY[TEXT].index(b"10px"), BODY[TEXT].index(b"10px", FAR)
    _json(world, 1, (far, b"66px"), file=TEXT)
    world.whole(3, at=at, file=TEXT, to=b"77px")
    for priority, word in ((5, b"55px"), (6, b"88px")):
        _json(world, priority, (at, word), file=TEXT)
    body, said = _served(world, TEXT)
    assert (body[at:at + 4], body[far:far + 4]) == (b"77px", b"66px")
    text = " ".join(said)
    assert "P5 " in text and "P6 " in text
    assert not text.startswith("'Whole")


def test_a_lower_mods_place_takes_nothing_from_a_whole_file():
    """It only says where a number ends."""
    got = RA.with_changed_bytes(
        b"\0\3\0\0", b"\0\0\0\1", b"\0\0\0\0", "a.paac", [(3, 4)], {0, 4})
    assert got == b"\0\3\0\1"
    assert RA.with_changed_bytes(
        b"\0\0\5\5", b"\7\7\0\0", b"\0" * 4, "a.paac", [(0, 2)], {2}
    ) == b"\7\7\5\5"


@pytest.mark.parametrize("whole", [0, 3])
def test_a_mod_that_clashes_with_nobody_stays(world, whole):  # noqa: F811
    """Two mods below the whole file are one copy, but only one clashes."""
    text = BODY[TEXT]
    at = text.index(b"10px")
    far = text.index(b"10px", FAR)
    last = text.index(b"10px", far + 4)
    _json(world, 1, (far, b"66px"), file=TEXT)
    world.whole(whole, at=at, file=TEXT, to=b"77px")
    _json(world, 5, (at, b"55px"), file=TEXT)
    _json(world, 6, (last, b"88px"), file=TEXT)
    body, (said,) = _served(world, TEXT)
    assert [body[i:i + 4] for i in (at, far, last)] == [
        b"77px", b"66px", b"88px"]
    assert said.startswith("'P5 ") and "P6" not in said


def test_the_mod_that_lost_the_word_is_named(world):  # noqa: F811
    """And not the whole file, which is above it."""
    at, far = BODY[TEXT].index(b"10px"), BODY[TEXT].index(b"10px", FAR)
    _json(world, 1, (far, b"66px"), file=TEXT)
    world.whole(3, at=at, file=TEXT, to=b"77px")
    _json(world, 5, (at, b"55px"), file=TEXT)
    body, (said,) = _served(world, TEXT)
    assert (body[at:at + 4], body[far:far + 4]) == (b"77px", b"66px")
    assert said.startswith("'P5 ")


@pytest.mark.parametrize("clash", [False, True])
def test_mods_that_fit_only_together_stay(world, clash):  # noqa: F811
    """Two JSON mods take turns in a line. Apart they don't fit, so they
    stay as one, and only who doesn't fit that is left out."""
    text = BODY[TEXT]
    at = text.index(b"10px")
    far = text.index(b"10px", FAR)
    last = text.index(b"10px", far + 4)
    _json(world, 1, (at, b"20"), (at + 6, b"\t"),
          *([(far, b"66px")] if clash else []), file=TEXT)
    world.whole(3, at=far, file=TEXT, to=b"77px")
    _json(world, 5, (at + 2, b"em"), (last, b"88px"), file=TEXT)
    body, said = _served(world, TEXT)
    assert (body[at:at + 4], body[last:last + 4]) == (b"20em", b"88px")
    assert body[far:far + 4] == (b"66px" if clash else b"77px")
    assert [s.split("'")[1][:5] for s in said] == ["Whole"] * clash


def test_in_place(game):  # noqa: F811
    """The same where CDUMM writes into the archives."""
    db = game.db()
    old = game.bodies["raw"][4]
    for name, priority, at, new in (
            ("Best", 1, 50, b"AAAA"), ("Part", 2, 10, b"\1"),
            ("Number", 5, 10, b"\2\3\4\5")):
        game.add_mod(db, name, {"raw": [game.change("raw", at, new)]},
                     priority=priority)
    db.connection.commit()
    db.close()
    errors, _said, done = _apply(game)
    assert done and not errors, errors
    new = game.read_entry("raw")
    assert (new[10:14], new[50:54]) == (b"\1" + old[11:14], b"AAAA")


# ── how the pieces are put together ────────────────────────────────────


@pytest.mark.parametrize("was, low, best, want", [
    # a flag in front of the number, behind it, and two small numbers
    ("01 64000000", (0, "07 46000000"), (1, "e8030000"), "07 e8030000"),
    ("01 64000000 01", (0, "07 46000000 07"), (1, "e8030000"),
     "07 e8030000 07"),
    ("3200 3c00", (2, "6300"), (0, "3300 3c00"), "3300 6300"),
    ("01 01 01 01", (0, "01 01 01 05"), (0, "07"), "07 01 01 05"),
    # one byte of a number, with and without bytes that show the place
    ("01 64000000", (0, "01 e8030000"), (1, "c8"), "01 c8000000"),
    ("01 64000000", (1, "e8030000"), (0, "01 c8"), "01 c8000000"),
    ("64000000", (0, "70110100"), (0, "c800"), "c8000000"),
    # the lower mod's two small numbers, and the best one's first
    ("0a00 1400", (0, "3200 3c00"), (0, "6300"), "6300 3c00"),
    # the second of two numbers: 2.0 over 1.0 was 4.0, and 5 over 256 was 261
    ("0000803f 0000003f", (0, "00000040 0000803f"), (4, "00000040"),
     "00000040 00000040"),
    ("00000000 00000000", (0, "01000000 00010000"), (4, "05000000"),
     "01000000 05000000"),
    # 1.5 and 2.0, where the game has 1.0
    ("0000803f", (0, "00000040"), (2, "c0"), "0000c03f"),
])
def test_what_is_one_number(was, low, best, want):
    body = bytes.fromhex(was)
    layers = JPH._each_mods(body, [
        _change(body, mod, at, bytes.fromhex(new))
        for mod, (at, new) in enumerate((low, best))])
    assert JPH.laid_over(body, layers.values(), False) == bytes.fromhex(want)


@pytest.mark.parametrize("file, more, used", [
    (CHART, {}, True), (CHART, {"signature": "00070e"}, False),
    ("gamedata/iteminfo.pabgb", {}, False)])
def test_what_is_made_the_old_way(monkeypatch, tmp_path, file, more, used):
    """Data tables, and a signature for the whole patch."""
    body = BODY[CHART]
    asked = []
    monkeypatch.setattr(JPH, "_each_mods", lambda *a: asked.append(a))
    monkeypatch.setattr(JPH, "_extract_from_paz", lambda _e, *a: body)
    paz = tmp_path / "0010" / "0.paz"
    paz.parent.mkdir()
    paz.write_bytes(body)
    entry = JPH.PazEntry(file, str(paz), 0, len(body), len(body), 0, 0)
    src = tmp_path / "mods.json"
    src.write_text(json.dumps({"patches": [
        {"game_file": file, **more, "changes": [
            _change(body, 1, 30, b"AAAA"), _change(body, 2, 60, b"BBBB")]}]}),
        encoding="utf-8")
    (new, _meta), = JPH.process_json_patches_for_overlay(
        1, str(src), tmp_path, vanilla_source_resolver=lambda _f: entry)
    assert (new[30:34], new[60:64]) == (b"AAAA", b"BBBB")
    assert bool(asked) is used


def _change(body: bytes, mod: int, at: int, new: bytes) -> dict:
    return {"offset": at, "original": body[at:at + len(new)].hex(),
            "patched": new.hex(), "_source_mod_id": mod}


@pytest.mark.parametrize("text", [False, True])
def test_what_doesnt_overlap_is_as_before(text):
    """Pieces that share no byte, or are the same place, came out right."""
    rnd = random.Random(7)
    letters = b"01ab. ;" if text else bytes(range(256))
    tried = 0
    for _ in range(1500):
        body = bytes(rnd.choice(letters) for _ in range(120))
        changes, at = [], 0
        while at < 110:
            n = rnd.randint(1, 9)
            for mod in rnd.sample(range(3), rnd.choice((1, 1, 2))):
                changes.append(_change(body, mod, at, bytes(
                    x if rnd.random() < .5 else rnd.choice(letters)
                    for x in body[at:at + n])))
            at += n + rnd.choice((0, 1, 5))
        changes.sort(key=lambda c: c["_source_mod_id"])
        layers = JPH._each_mods(body, changes)
        if layers is None:
            continue
        tried += 1
        before = bytearray(body)
        JPH._apply_byte_patches(before, changes, vanilla_data=body)
        assert JPH.laid_over(body, layers.values(), text) == before
    assert tried > 1000


@pytest.mark.parametrize("changes", [
    [_change(b"abcdefgh", 1, 0, b"x")],                     # one mod
    [_change(b"abcdefgh", 1, 0, b"x"),
     {"offset": 2, "original": "63", "patched": "78"}],     # no mod's
    [_change(b"abcdefgh", 1, 0, b"x"),
     {**_change(b"abcdefgh", 2, 2, b"x"), "original": "6364"}],     # moves
    [_change(b"abcdefgh", 1, 0, b"x"),
     {**_change(b"abcdefgh", 2, 2, b"x"), "original": "7a7a"}],     # no fit
])
def test_what_cant_be_put_together_by_place(changes):
    assert JPH._each_mods(b"abcdefgh", changes) is None


def test_a_long_word_and_many_pieces_take_no_time():
    began = time.perf_counter()
    word = b"a" * 60_000
    all_of_it = b"b" * 60_000, [(0, 60_000, b"b" * 60_000)]
    the_rest = b"a" + b"c" * 59_999, [(1, 59_999, b"c" * 59_999)]
    assert JPH.laid_over(word, [all_of_it, the_rest], True) == the_rest[0]
    body = bytes(40_000)
    many = [(bytes([m]) * 40_000, [
        (at + m, 4, bytes([m]) * 4) for at in range(0, 39_990, 8)])
        for m in (1, 2)]
    JPH.laid_over(body, many, False)
    assert time.perf_counter() - began < 10
