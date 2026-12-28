"""Mods that call the character's parts by the names of an earlier game
(``CD_Hand``), put right at Apply (old_part_names_207).

The ``.prefab`` files are made up here, byte for byte the way the game and
the mods build theirs. The Apply tests run on the synthetic game of
``test_part_prefab_rows_207``.
"""
from __future__ import annotations

import random
import struct

import pytest

from cdumm import i18n
from cdumm.engine import old_part_names_207 as O
from cdumm.engine import part_prefab_rows_207 as P
from cdumm.engine import runtime_apply as RA
from cdumm.engine.conflict_detector import ConflictDetector
from cdumm.engine.format3_handler import _parse_intents_block
from tests.test_part_prefab_rows_207 import (
    EXTRA,
    FULL,
    GAME,
    _new,
    _parts,
    _raw,
    _whole,
    _with_table,
    game,  # noqa: F401 - a fixture
)

PARTS = {"Hand", "Foot", "Helm", "Cloak", "Lowerbody"}


def _s(text: str) -> bytes:
    return struct.pack("<I", len(text)) + text.encode()


#: type name, its fields: (name, type, kind, size)
TYPES = [
    ("SceneObject", [
        ("_attachedSocketName", "IndexedStringA", 1, 1),
        ("_applyScale", "bool", 0, 1),
        ("_components", "ReflectObjectPtr", 7, 0),
        ("_childSceneObjects", "ReflectObjectPtr", 7, 0)]),
    ("SkinnedMeshComponent", [
        ("_offsetTransform", "Transform", 0, 40),
        ("_skinnedMeshFile", "ReflectObjectPtr", 5, 8),
        ("_shrinkTag", "IndexedStringA", 1, 1),
        ("_collisionShapeType", "Shape", 2, 1)]),
    ("ResourceReferencePath_SkinnedMesh", [
        ("_path", "NormalizedPathA", 1, 1)])]


def _prefab(*names: str, kids: int = 0, socket: str = "",
            kind: int = 2) -> bytes:
    """A ``.prefab`` with a component for each of ``names`` and ``kids``
    scene objects under it."""
    out = bytearray(b"\xff\xff\x04\x00" + bytes(range(14)))
    out += struct.pack("<H", len(TYPES))
    for name, fields in TYPES:
        out += _s(name) + struct.pack("<H", len(fields))
        for f, t, how, size in fields:
            if f == "_collisionShapeType":
                how = kind
            out += _s(f) + _s(t) + struct.pack("<HHI", how, size, 7)
    out += struct.pack("<II", 0, 1)
    total = len(out)
    out += bytes(4) + bytes(4) + b"\xff" * 8
    out += struct.pack("<I", len(out) + 8)
    size = len(out)
    out += bytes(4)

    def inner(mask: int, t: int, body) -> None:
        out.extend(struct.pack("<HBHB", 1, mask, t, 0) + b"\xff" * 8)
        out.extend(struct.pack("<I", len(out) + 4))
        start = len(out)
        body()
        out.extend(struct.pack("<I", len(out) - start))

    def component(name: str) -> None:
        def mesh() -> None:
            out.extend(bytes(4) + _s(f"character/{name}.pac"))

        def body() -> None:
            out.extend(b"\0\0\1\0\0\0" + _s(name) + b"\1")
            inner(1, 2, mesh)
            out.extend(_s(name.removeprefix("CD_")) + b"\x05")
        inner(0b1110, 1, body)

    out += struct.pack("<HBHH", 1, 0b1101 if kids else 0b0101, 0, 0)
    out += _s(socket)
    out += b"\0" + struct.pack("<I", len(names)) + bytes(13)
    for n in names:
        component(n)
    if kids:
        out += b"\0" + struct.pack("<I", kids) + bytes(13)
        for _ in range(kids):
            inner(0b10, 0, lambda: out.extend(bytes(4) + b"\1"))
    out += b"\1"
    struct.pack_into("<I", out, total, len(out))
    struct.pack_into("<I", out, size, len(out) - size - 4)
    return bytes(out)


def _names(data: bytes) -> list[str]:
    return [n for _at, n in O.read_prefab(data).names]


# ── the file ────────────────────────────────────────────────────────────

def test_a_prefab_reads_to_its_last_byte():
    assert _names(_prefab("CD_Hand", "Foot", kids=2)) == ["CD_Hand", "Foot"]
    assert _names(_prefab()) == []


@pytest.mark.parametrize("kids", [0, 3])
@pytest.mark.parametrize("socket", ["", "Pelvis_CD_Hand"])
@pytest.mark.parametrize("names", [
    ["CD_Hand"], ["CD_Hand", "CD_Foot"], ["Helm", "CD_Hand", "Cloak"],
    ["CD_Hand", "CD_Foot", "CD_Helm", "CD_Cloak", "CD_Lowerbody"]])
def test_a_renamed_file_is_the_one_made_with_todays_names(
        names, kids, socket):
    """Byte for byte, apart from the mesh paths, which keep their text."""
    got, done = O.rename_prefab(_prefab(*names, kids=kids, socket=socket),
                                PARTS)
    want = _prefab(*[n.removeprefix("CD_") for n in names], kids=kids,
                   socket=socket)
    assert done == {n: n[3:] for n in names if n.startswith("CD_")}
    assert _names(got) == _names(want)
    assert len(got) == len(want) + 3 * len(done)    # the paths' own CD_
    for n in done:
        assert f"character/{n}.pac".encode() in got


@pytest.mark.parametrize("names", [
    ["Hand"],
    ["CD_LowerbodX"],               # how some mods hide a part
    ["cd_Hand"], ["CD_"], ["CD_hand"],
    ["CD_Hand", "Hand"],            # the name is taken
    ["CD_Hand", "CD_Hand"]])
def test_other_names_stay(names):
    data = _prefab(*names)
    assert O.rename_prefab(data, PARTS) == (data, {})


def test_a_name_the_game_has_stays():
    data = _prefab("CD_Hand")
    assert O.rename_prefab(data, PARTS | {"CD_Hand"}) == (data, {})


def test_a_damaged_file_is_refused_or_read_whole():
    """Never another error, and never a file that doesn't read back."""
    rnd = random.Random(1)
    good = _prefab("CD_Hand", "Foot", "CD_Helm", kids=1)
    for n in range(len(good)):
        with pytest.raises(O.PrefabError):
            O.rename_prefab(good[:n], PARTS)
    with pytest.raises(O.PrefabError):
        O.rename_prefab(good + b"\0", PARTS)
    for _ in range(3000):
        bad = bytearray(good)
        for _ in range(rnd.randint(1, 3)):
            bad[rnd.randrange(len(bad))] = rnd.randrange(256)
        try:
            new, _done = O.rename_prefab(bytes(bad), PARTS)
        except O.PrefabError:
            continue
        assert O.rename_prefab(new, PARTS) == (new, {})


def test_rows_are_put_right():
    old = ("z1", "f", "", 1, "", 0,
           (("CD_Hand", 1), ("CD_LowerbodX", 0), ("Foot", 1)))
    twice = ("z2", "f", "", 1, "", 0, (("CD_Hand", 1), ("Hand", 0)))
    t, done = O.rename_rows(P.PartTable([*GAME.rows, old, twice], GAME.pairs),
                            PARTS)
    assert done == {"z1": {"CD_Hand": "Hand"}}
    assert t.rows == [*GAME.rows, (*old[:6], (
        ("Hand", 1), ("CD_LowerbodX", 0), ("Foot", 1))), twice]
    assert t.pairs == GAME.pairs


@pytest.mark.parametrize("old", ["CD_Foot", "Foot"])
def test_a_row_the_game_has_is_the_same_under_an_old_name(old):
    """Neither refused nor a conflict: it is the same part."""
    def edit(mod, name, raw):
        return P.PartEdit(mod, name, 5, P.FILE, _parse_intents_block(
            [_raw(raw)], target=P.FILE)[0])
    kids = [{"sub_key": old, "sub_flag": 1}]
    res = P.add_rows(GAME, [
        edit(1, "A", _new("cd_aa_foot_1", children=kids)),
        edit(1, "A", _new("z1", children=kids)), edit(2, "B", _new("z1"))])
    assert not res.refused and res.same == {1: 1} and res.added == 1
    assert res.row_mods == {"z1": "B"}


# ── at Apply ────────────────────────────────────────────────────────────

FOLDER = "character/bin__/prefab/1_x/foot"


def _outfit(title: str, *files: tuple[str, str]) -> dict:
    """A mod that adds a row and a prefab for each (prefab, part)."""
    return {"a.field.json": _with_table(title, *[
        _new(k, children=[{"sub_key": part, "sub_flag": 1}])
        for k, part in files]),
        **{f"files/0009/{FOLDER}/{k}.prefab": _prefab(part)
           for k, part in files}}


def _put_on(bench, title: str, files: dict, prio: int) -> None:
    """Import a mod and switch on every card it came in as (its rows and
    its files can be two)."""
    before = set(bench.enabled())
    bench.mod(files, title, prio)
    for card in set(bench.enabled()) - before:
        bench.set(card, enabled=1, priority=prio)


def _served(bench, name: str) -> bytes:
    (got,) = RA.runtime_dir(bench.game.dir).rglob(name)
    return got.read_bytes()


def test_an_outfit_with_old_names_reaches_the_game_with_todays(game):  # noqa: F811
    _put_on(game, "A", _outfit("A", ("z1", "CD_Hand"), ("z2", "Foot")), 1)
    t, said = game.apply()
    assert [r[6] for r in t.rows[3:]] == [(("Hand", 1),), (("Foot", 1),)]
    assert _names(_served(game, "z1.prefab")) == ["Hand"]
    assert _served(game, "z2.prefab") == _prefab("Foot")
    (msg,) = said
    assert msg.startswith("'A' uses 1 old name(s)")
    assert msg.endswith("CD_Hand -> Hand")


def test_a_mod_with_todays_names_is_left_alone(game):  # noqa: F811
    _put_on(game, "A", _outfit("A", ("z1", "Hand")), 1)
    t, said = game.apply()
    assert t.rows[3][6] == (("Hand", 1),) and said == []
    assert _served(game, "z1.prefab") == _prefab("Hand")


def test_each_mod_is_named_for_its_own_names(game):  # noqa: F811
    _put_on(game, "A", _outfit("A", ("z1", "CD_Hand")), 2)
    _put_on(game, "B", _outfit("B", ("z2", "CD_Foot")), 1)
    _put_on(game, "C", _outfit("C", ("z3", "Foot")), 3)
    _t, said = game.apply()
    assert sorted(m[:4] + m.split(": ")[-1] for m in said
                  if "old name" in m) == [
        "'A' CD_Hand -> Hand", "'B' CD_Foot -> Foot"]


def test_a_whole_list_from_a_mod_is_put_right_too(game):  # noqa: F811
    row = (*EXTRA[:6], (("CD_Hand", 1),))
    game.mod({FULL: _whole(row)}, "Whole", 1)
    t, said = game.apply()
    assert t.rows[3] == (*EXTRA[:6], (("Hand", 1),))
    assert t.rows[:3] == GAME.rows
    assert "'Whole' uses 1 old name(s)" in said[0]


def test_a_prefab_that_cannot_be_followed_is_named(game):  # noqa: F811
    files = _outfit("A", ("z1", "CD_Hand"))
    (key,) = [k for k in files if k.endswith(".prefab")]
    files[key] = _prefab("CD_Hand", kind=4)
    _put_on(game, "A", files, 1)
    t, said = game.apply()
    assert _served(game, "z1.prefab") == files[key]
    assert t.rows[3][6] == (("CD_Hand", 1),)    # still the prefab's name
    (msg,) = said
    assert "'A': z1.prefab uses old names" in msg
    assert "may be invisible" in msg


@pytest.mark.parametrize("names", [("CD_Hand", "CD_Hand"),
                                   ("CD_Hand", "Hand")])
def test_a_row_stays_with_a_prefab_that_keeps_its_name(game, names):  # noqa: F811
    files = _outfit("A", ("z1", "CD_Hand"))
    (key,) = [k for k in files if k.endswith(".prefab")]
    files[key] = _prefab(*names)
    _put_on(game, "A", files, 1)
    t, said = game.apply()
    assert _served(game, "z1.prefab") == files[key]
    assert t.rows[3][6] == (("CD_Hand", 1),)
    assert [m for m in said if "gives it today's" in m] == []
    assert "z1.prefab uses old names" in said[0]


def test_only_the_mod_with_the_old_row_is_named(game):  # noqa: F811
    files = _outfit("A", ("z1", "CD_Hand"))
    (key,) = [k for k in files if k.endswith(".prefab")]
    files[key] = _prefab("Hand")
    _put_on(game, "A", files, 1)
    game.mod({"b.field.json": _parts("B", _new("z2"))}, "B", 2)
    t, said = game.apply()
    assert {r[0]: r[6][0][0] for r in t.rows[3:]} == {
        "z1": "Hand", "z2": "Foot"}
    (msg,) = said
    assert msg.startswith("'A' uses 1 old name(s)")


def test_a_whole_list_that_does_not_read_is_named(game):  # noqa: F811
    row = (*EXTRA[:6], (("CD_Hand", 1),))
    entries = [(_whole(row) + b"\0", {"entry_path": FULL, "mod_name": "W"})]
    out, msgs = O.put_part_names_right(game.db, game.game.dir, entries)
    assert out == entries
    (msg,) = msgs
    assert msg.startswith("'W': partprefabtable.pappt uses old names")


def test_a_file_that_is_no_piece_is_not_named(game):  # noqa: F811
    entries = [(_prefab("CD_Hand", kind=4),
                {"entry_path": "object/lamp.prefab", "mod_name": "A"})]
    assert O.put_part_names_right(game.db, game.game.dir, entries) == (
        entries, [])


def _entries(*prefabs: tuple[bytes, dict]) -> list:
    row = ("z1", "1_x/foot", "", 1, "", 0, (("CD_Hand", 1),))
    return [(_whole(row), {"entry_path": FULL, "mod_name": "Win"}),
            *((data, {"entry_path": f"{FOLDER}/z1.prefab", **meta})
              for data, meta in prefabs)]


@pytest.mark.parametrize("name", ["CD_Hand", "Hand"])
@pytest.mark.parametrize("order", [1, -1])
def test_a_file_the_game_does_not_get_decides_nothing(game, name, order):  # noqa: F811
    """Another mod's copy of the prefab loses to the one that is used."""
    entries = _entries(*[
        (_prefab(name), {"mod_name": "Win", "priority": 1,
                         "pamt_dir": "0009"}),
        (_prefab("CD_Hand", kind=4), {"mod_name": "Lose", "priority": 9,
                                      "pamt_dir": "0036"})][::order])
    out, msgs = O.put_part_names_right(game.db, game.game.dir, entries)
    assert P.parse_part_table(out[0][0]).rows[3][6] == (("Hand", 1),)
    (msg,) = msgs
    assert msg.startswith("'Win' uses 1 old name(s)")


def test_two_mods_with_one_row_under_both_names_do_not_conflict(game):  # noqa: F811
    for mod, part in (("A", "CD_Hand"), ("B", "Hand"), ("C", "CD_Foot")):
        kids = [{"sub_key": part, "sub_flag": 1}]
        game.mod({f"{mod}.field.json": _parts(
            mod, _new("z1", children=kids))}, mod, 1)
    real = {frozenset((c.mod_a_name, c.mod_b_name))
            for c in ConflictDetector(game.db).detect_all()
            if c.level == "semantic"}
    assert real == {frozenset("AC"), frozenset("BC")}


def test_odd_entries_never_stop_an_apply(game):  # noqa: F811
    entries = [(_prefab("CD_Hand"), {"entry_path": f"{FOLDER}/z1.prefab",
                                     "mods": [None], "delta_hash": "x"})]
    ((data, meta),), msgs = O.put_part_names_right(
        game.db, game.game.dir, entries)
    assert _names(data) == ["Hand"] and "delta_hash" not in meta
    assert msgs[0].startswith("'a mod' uses 1 old name(s)")


def test_without_the_games_list_nothing_changes(tmp_path):
    entries = [(_prefab("CD_Hand"), {"entry_path": f"{FOLDER}/z1.prefab",
                                     "mod_name": "A"})]
    assert O.put_part_names_right(None, tmp_path, entries) == (entries, [])


@pytest.mark.parametrize("lang", sorted(
    p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json") if p.stem != "en"))
def test_what_the_player_is_told_is_translated(lang):
    names = {f"CD_P{i}": f"P{i}" for i in range(6)}
    said = [O._said("My; Mod", names), O._unread("My. Mod", "z1.prefab")]
    assert said[0].endswith("CD_P3 -> P3, ...")
    try:
        i18n.load(lang)
        for m in said:
            out = i18n.localize(m)
            assert out != m and "character" not in out
        assert "CD_P0 -> P0" in i18n.localize(said[0])
        assert "z1.prefab" in i18n.localize(said[1])
    finally:
        i18n.load("en")
