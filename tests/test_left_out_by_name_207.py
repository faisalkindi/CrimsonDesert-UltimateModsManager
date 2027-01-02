"""What the game can't be given from one mod (a damaged or outdated
archive, a file in a place nothing can load, a texture that isn't one, a
byte patch that can't be checked) is left out by name, and the rest of the
mods install.

Full Applies through the runtime plugin route on
``test_part_prefab_rows_207``'s made-up game.
"""
from __future__ import annotations

import json
import struct
from pathlib import Path

import pytest

from cdumm import i18n
from cdumm.archive.overlay_builder import build_overlay
from cdumm.engine import runtime_apply as RA
from tests.test_import_keeps_every_part import PREFAB
from tests.test_one_bad_mod_207 import THING, _changed_archive, _names, _raw_mod
from tests.test_part_prefab_rows_207 import (  # noqa: F401
    _new,
    _parts,
    _tail,
    game,
)
from tests.test_runtime_apply import _make_minimal_pathc
from tests.test_stale_repack_guard import _with_paz_table

TEX = "character/texture/zz.dds"


def _pack(*files: tuple[str, bytes]) -> dict[str, bytes]:
    paz, pamt = build_overlay([
        (body, {"entry_path": path, "pamt_dir": "0036",
                "compression_type": 0}) for path, body in files])[:2]
    return {"0036/0.paz": paz, "0036/0.pamt": pamt}


def _dds(side: int = 8, keep: int | None = None) -> bytes:
    head = bytearray(128)
    head[:4] = b"DDS "
    struct.pack_into("<7I", head, 4, 124, 0x1007, side, side, 0, 0, 1)
    struct.pack_into("<2I4s", head, 76, 32, 4, b"DXT1")
    struct.pack_into("<I", head, 108, 0x1000)
    body = bytes(range(1, 9)) * (side // 4) ** 2
    return bytes(head) + body[:keep]


def _entries(game):  # noqa: F811
    from cdumm.archive.paz_parse import parse_pamt
    folder = game.game.dir / "0008"
    return [e for e in parse_pamt(str(folder / "0.pamt"),
                                  paz_dir=str(folder)) if not e.paz_index]


def _good(game) -> None:  # noqa: F811
    game.mod({"a.field.json": _parts("A", _new("z1"))}, "A", 3)


def _apply(game) -> list[str]:  # noqa: F811
    """What an Apply that installed the good mod said."""
    t, said = game.apply()
    assert _tail(t) == ["z1"]
    return [m for m in said if "is providing the base for" not in m]


def _served(game, end: str) -> bytes | None:  # noqa: F811
    got = [n for n in _names(game) if n.endswith(end)]
    if not got:
        return None
    (name,) = got
    return (RA.runtime_dir(game.game.dir) / "files" / name).read_bytes()


def _pathc(game) -> None:  # noqa: F811
    """The game's list of textures."""
    p = game.game.dir / "meta" / "0.pathc"
    p.parent.mkdir(exist_ok=True)
    p.write_bytes(_make_minimal_pathc(["character/texture/aa.dds"]))


# ── archives ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("which", ["paz cut", "pamt cut", "pamt gone"])
def test_a_damaged_added_archive_is_left_out(game, which):  # noqa: F811
    mid = game.mod(_pack(("gamedata/new.prefab", b"n" * 20)), "Pack", 1)
    _good(game)
    kind, how = which.split()
    ((path,),) = game.db.connection.execute(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = ? AND file_path "
        "LIKE ?", (mid, f"%.{kind}"))
    p = Path(path)
    if how == "gone":
        p.unlink()
    else:
        p.write_bytes(p.read_bytes()[:20 if kind == "pamt" else 5])
    (msg,) = _apply(game)               # said once
    assert "'Pack'" in msg
    assert _served(game, "new.prefab") is None


def _archive_row(game, name: str, prio: int, body: bytes,  # noqa: F811
                 index: bytes | None = None, folder: str = "0008") -> int:
    mid = game.db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority) "
        "VALUES (?, 'paz', 1, ?)", (name, prio)).lastrowid
    for path, data in ((f"{folder}/0.paz", body),
                       (f"{folder}/0.pamt", index)):
        if data is None:
            continue
        p = game.tmp / f"{mid}{path[-5:]}.full"
        p.write_bytes(b"FULL" + data)
        game.db.connection.execute(
            "INSERT INTO mod_deltas (mod_id, file_path, delta_path, "
            "byte_start, byte_end, is_new) VALUES (?, ?, ?, 0, 1, 0)",
            (mid, path, str(p)))
    game.db.connection.commit()
    return mid


def _outdated_index(game) -> bytes:  # noqa: F811
    return _with_paz_table(
        (game.game.dir / "0008" / "0.pamt").read_bytes(), [(1, 2)])


def test_an_archive_for_an_older_game_is_left_out(game):  # noqa: F811
    _v, changed, _at = _changed_archive(game)
    _archive_row(game, "Old", 1, changed, _outdated_index(game))
    _good(game)
    (msg,) = _apply(game)               # and not called corrupt too
    assert msg.startswith("Mod 'Old' was skipped for 0008/0.paz: ")
    assert "another game version" in msg
    assert _served(game, "thing.prefab") is None


def test_another_mods_change_to_that_archive_is_used(game):  # noqa: F811
    _v, changed, _at = _changed_archive(game)
    _archive_row(game, "Old", 1, changed, _outdated_index(game))
    _archive_row(game, "New", 5, changed)
    _good(game)
    (msg,) = _apply(game)
    assert "'Old'" in msg
    assert _served(game, "thing.prefab") not in (None, PREFAB)


def test_a_single_file_outlives_a_damaged_archive(game):  # noqa: F811
    """Its own row in the same archive is not part of the damaged one."""
    game.mod({THING: b"single"}, "Single", 5)
    _v, changed, _at = _changed_archive(game)
    _archive_row(game, "Old", 1, changed, _outdated_index(game))
    _good(game)
    assert any("'Old'" in m for m in _apply(game))
    assert _served(game, "thing.prefab") == b"single"


def _damage(game, mid: int, kind: str = "paz", keep: int = 5):  # noqa: F811
    ((path,),) = game.db.connection.execute(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = ? AND file_path "
        "LIKE ?", (mid, f"%.{kind}"))
    Path(path).write_bytes(Path(path).read_bytes()[:keep])


@pytest.mark.parametrize("old", [1, 9])
@pytest.mark.parametrize("name", ["New", "Old"])
def test_a_mods_fault_is_not_anothers(game, old, name):  # noqa: F811
    """The index of the one left out isn't read for the other, and two
    mods of one name stay two mods."""
    _v, changed, _at = _changed_archive(game)
    _archive_row(game, "Old", old, changed, _outdated_index(game))
    _archive_row(game, name, 5, changed)
    _good(game)
    (msg,) = _apply(game)
    assert msg.startswith("Mod 'Old' was skipped for 0008/0.paz: ")
    assert _served(game, "thing.prefab") == b"#" + PREFAB[1:]


@pytest.mark.parametrize(("prio", "want"), [
    (1, b"long" * 200), (9, b"#" + PREFAB[1:])])
def test_a_long_single_file_spoils_no_archive(
        game, prio, want):  # noqa: F811
    """The priority decides, the file is whole either way, and the other
    mod is named."""
    game.mod({THING: b"long" * 200}, "Single", prio)
    _v, changed, _at = _changed_archive(game)
    _archive_row(game, "Whole", 5, changed)
    _good(game)
    (msg,) = _apply(game)
    assert msg.startswith("'Whole'" if prio == 1 else "'Single'")
    assert _served(game, "thing.prefab") == want


def _with_change(game, *changes) -> bytes:  # noqa: F811
    """The game's archive with ``(file, place, new bytes)`` changed."""
    body = bytearray((game.game.dir / "0008" / "0.paz").read_bytes())
    at = {e.path.rsplit("/", 1)[-1]: e.offset for e in _entries(game)}
    for name, place, new in changes:
        body[at[name] + place:at[name] + place + len(new)] = new
    return bytes(body)


def _sparse_row(game, name: str, prio: int, *changes,  # noqa: F811
                index: bytes | None = None) -> int:
    """A mod stored as byte changes of a few places in the archive."""
    from cdumm.engine.delta_engine import _make_sparse_patch
    at = {e.path.rsplit("/", 1)[-1]: e.offset for e in _entries(game)}
    mid = _archive_row(game, name, prio, b"", index)
    ((path,),) = game.db.connection.execute(
        "SELECT delta_path FROM mod_deltas WHERE mod_id = ? AND file_path "
        "LIKE '%.paz'", (mid,))
    Path(path).write_bytes(_make_sparse_patch(
        [(at[f] + place, new) for f, place, new in changes]))
    return mid


def _prefab(*changes) -> bytes:
    out = bytearray(PREFAB)
    for place, new in changes:
        out[place:place + len(new)] = new
    return bytes(out)


T3, T9 = ("thing.prefab", 3, b"@"), ("thing.prefab", 9, b"#")


def test_two_whole_archives_are_both_used(game):  # noqa: F811
    """Each changes another file of one archive; only the first was
    installed before."""
    _archive_row(game, "One", 1, _with_change(game, T9))
    _archive_row(game, "Two", 5, _with_change(
        game, ("notes.bin", 0, b"NEW")))
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == _prefab((9, b"#"))
    assert _served(game, "notes.bin")[:3] == b"NEW"


def _taken(mod: str, file: str, by: str) -> str:
    return RA.left_out(mod, file, f"'{by}' has a file or folder of the "
                                  f"same name and a higher priority")


@pytest.mark.parametrize(("one", "two"), [(1, 5), (5, 1)])
def test_two_whole_archives_with_one_file(game, one, two):  # noqa: F811
    """The one whose copy isn't used is told."""
    _archive_row(game, "One", one, _with_change(game, T9))
    _archive_row(game, "Two", two, _with_change(game, T3))
    _good(game)
    (msg,) = _apply(game)
    if one < two:
        assert msg == _taken("Two", "thing.prefab", "One")
        assert _served(game, "thing.prefab") == _prefab((9, b"#"))
    else:
        assert msg == _taken("One", "thing.prefab", "Two")
        assert _served(game, "thing.prefab") == _prefab((3, b"@"))


def test_two_whole_archives_with_the_same_copy(game):  # noqa: F811
    for name in ("One", "Two"):
        _archive_row(game, name, 1, _with_change(game, T9))
    _good(game)
    assert _apply(game) == []


@pytest.mark.parametrize("whole", [1, 9])
def test_byte_changes_go_on_top_of_a_whole_archive(
        game, whole):  # noqa: F811
    """A byte both change is the higher mod's."""
    _archive_row(game, "Whole", whole, _with_change(
        game, T9, ("thing.prefab", 12, b"W")))
    _sparse_row(game, "Bytes", 5, T3, ("thing.prefab", 12, b"B"))
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == _prefab(
        (3, b"@"), (9, b"#"), (12, b"W" if whole < 5 else b"B"))


def test_a_damaged_mod_does_not_part_the_others(game):  # noqa: F811
    _sparse_row(game, "One", 1, T3)
    _sparse_row(game, "Two", 2, T9)
    _damage(game, _sparse_row(
        game, "Bad", 7, ("thing.prefab", 20, b"$"),
        index=_outdated_index(game)), "pamt", 6)
    _good(game)
    (msg,) = _apply(game)               # named once
    assert "'Bad'" in msg
    assert _served(game, "thing.prefab") == _prefab((3, b"@"), (9, b"#"))


def test_byte_changes_keep_their_own_mods_priority(game):  # noqa: F811
    """Not that of another mod changing the same archive."""
    _sparse_row(game, "First", 1, ("notes.bin", 0, b"NEW"))
    _sparse_row(game, "Last", 9, T3)
    game.mod({THING: b"single"}, "Single", 5)
    _good(game)
    (msg,) = _apply(game)
    assert msg.startswith("'Last' was installed without")
    assert _served(game, "thing.prefab") == b"single"
    assert _served(game, "notes.bin")[:3] == b"NEW"


def test_changed_bytes_on_another_copy():
    old = bytes(9000)
    under, over = bytearray(old), bytearray(old)
    under[1] = under[8000] = 1
    over[1] = over[4096] = over[8999] = 2
    want = bytearray(under)
    want[1] = want[4096] = want[8999] = 2
    assert RA.with_changed_bytes(bytes(under), bytes(over), old) == want
    assert RA.with_changed_bytes(old, bytes(over), old) == over
    assert RA.with_changed_bytes(old, bytes(over)[1:], old) is None


@pytest.mark.parametrize(("under", "over", "want"), [
    (b"<a x=9 y=2>\n<b z=3>  ", b"<a x=1 y=8>\n<b z=3>  ",
     b"<a x=9 y=8>\n<b z=3>  "),                    # parts of one line
    (b"<a x=1 y=2>\n<b z=333>", b"<a x=7 y=2>\n<b z=3>  ",
     b"<a x=7 y=2>\n<b z=333>"),                    # two lines
    (b"<a x=1 y=9>\n<b z=3>  ", b"<a x=11 y=2\n<b z=3>  ", None),
    (b"<a x=9 y=2>\n<b z=3>  ", b"<a x=1 y=22>\n<b z=3> ", None),
    (b"<a x=9 y=2>\n<b z=3>  ", b"<a x=9 y=2>\n<b z=3>  ",
     b"<a x=9 y=2>\n<b z=3>  "),                    # the same change
])
def test_changes_to_one_text(under, over, want):
    old = b"<a x=1 y=2>\n<b z=3>  "
    assert RA.with_changed_bytes(under, over, old, "ui/a.xml") == want


@pytest.mark.parametrize("order", [(1, 3), (3, 1)])
def test_a_copy_of_another_size_parts_only_itself(game, order):  # noqa: F811
    """The two of the game's size go together still."""
    _sparse_row(game, "One", order[0], T3)
    _sparse_row(game, "Two", 2, T9)
    big, index = _grown(game)
    _archive_row(game, "Big", 9, big, index)
    _good(game)
    (msg,) = _apply(game)
    assert msg == _taken("Big", "thing.prefab", "One" if order[0] < 2
                         else "Two")
    assert _served(game, "thing.prefab") == _prefab((3, b"@"), (9, b"#"))


def _grown(game) -> tuple[bytes, bytes]:  # noqa: F811
    """The archive and its index with a longer ``thing.prefab`` at the end."""
    folder = game.game.dir / "0008"
    body = (folder / "0.paz").read_bytes()
    index = bytearray((folder / "0.pamt").read_bytes())
    (e,) = [e for e in _entries(game) if e.path.endswith("thing.prefab")]
    new = PREFAB + b" and more"
    old = struct.pack("<3I", e.offset, e.comp_size, e.orig_size)
    assert index.count(old) == 1
    at = index.index(old)
    index[at:at + 12] = struct.pack("<3I", len(body), len(new), len(new))
    return body + new, bytes(index)


@pytest.mark.parametrize("prio", [1, 9])
def test_a_broken_texture_parts_no_others(game, prio):  # noqa: F811
    _pathc(game)
    (e,) = [e for e in _entries(game) if e.path.endswith(".dds")]
    good = _dds(16)[:e.orig_size]
    folder = game.game.dir / "0008" / "0.paz"
    folder.write_bytes(_with_change(game, ("icon.dds", 0, good)))
    _sparse_row(game, "One", 2, ("icon.dds", 130, b"@@"))
    _sparse_row(game, "Two", 5, ("icon.dds", 140, b"##"))
    _archive_row(game, "Bad", prio, _with_change(
        game, ("icon.dds", 0, b"JUNK")))
    _good(game)
    said = _apply(game)
    (msg,) = said       # its picture is broken, or the others' is used
    assert "'Bad'" in msg and ("higher priority" in msg) == (prio == 9)
    want = bytearray(good)
    want[130:132], want[140:142] = b"@@", b"##"
    assert _served(game, "icon.dds") == want


def test_a_mod_whose_copy_is_used_is_not_told_it_lost(game):  # noqa: F811
    _archive_row(game, "One", 1, _with_change(game, T9))
    _archive_row(game, "Two", 5, _with_change(game, T9))
    _sparse_row(game, "Bytes", 9, T3)
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == _prefab((3, b"@"), (9, b"#"))


@pytest.mark.parametrize("sparse", [True, False])
def test_the_next_archives_texture_is_used(game, sparse):  # noqa: F811
    """A broken one is named, and spoils no other mod's."""
    _pathc(game)
    (e,) = [e for e in _entries(game) if e.path.endswith(".dds")]
    good = _dds(16)[:e.orig_size]
    assert len(good) == e.orig_size and RA.texture_reason(good) is None
    bad = ("icon.dds", 0, b"JUNK")
    if sparse:
        _sparse_row(game, "Bad", 1, bad)
    else:
        _archive_row(game, "Bad", 1, _with_change(game, bad))
    _archive_row(game, "Fine", 5, _with_change(game, ("icon.dds", 0, good)))
    _good(game)
    (msg,) = _apply(game)
    assert msg.startswith("'Bad' was installed without ")
    assert msg.endswith(f"icon.dds: {RA.WHY_NOT_DDS}.")
    assert _served(game, "icon.dds") == good


def test_an_index_cut_to_nothing(game):  # noqa: F811
    _v, changed, _at = _changed_archive(game)
    _damage(game, _archive_row(
        game, "Cut", 1, changed, _outdated_index(game)), "pamt", 6)
    _good(game)
    (msg,) = _apply(game)
    assert msg == RA.left_out("Cut", "0008/0.paz", RA.WHY_ARCHIVE)


def test_an_archive_the_game_does_not_have(game):  # noqa: F811
    _archive_row(game, "Far", 1, b"x" * 90, folder="0029")
    _good(game)
    (msg,) = _apply(game)
    assert msg == RA.left_out("Far", "0029/0.paz", RA.WHY_NO_ARCHIVE)


def test_an_added_archive_is_not_read_with_another_mods_index(
        game):  # noqa: F811
    """Old cards may share a folder number."""
    a = game.mod(_pack(("gamedata/a.prefab", b"a" * 20)), "A pack", 1)
    b = game.mod(_pack(("gamedata/b.prefab", b"b" * 20)), "B pack", 5)
    con = game.db.connection
    con.execute("DELETE FROM mod_deltas WHERE mod_id = ? AND file_path "
                "LIKE '%.pamt'", (a,))
    for end in ("0.paz", "0.pamt"):
        con.execute("UPDATE mod_deltas SET file_path = ? WHERE mod_id IN "
                    "(?, ?) AND file_path LIKE ?", (f"0036/{end}", a, b,
                                                    f"%/{end}"))
    con.commit()
    _good(game)
    (msg,) = _apply(game)
    assert "'A Pack'" in msg or "'A pack'" in msg
    assert _served(game, "b.prefab") == b"b" * 20


@pytest.mark.parametrize("second", [True, False])
def test_a_patch_is_not_made_on_a_damaged_archive(
        game, second):  # noqa: F811
    """It is made on the next mod's file, or the game's."""
    bad = game.mod(_pack((THING, PREFAB + b" one")), "Damaged", 5)
    if second:
        game.mod(_pack((THING, PREFAB + b" two")), "Second", 6)
    _damage(game, bad)
    _patch(game, "Fine", 1, _change(0))
    _good(game)
    said = _apply(game)
    assert len(said) == 1, said
    (msg,) = said
    assert "'Damaged'" in msg
    assert _served(game, "thing.prefab") == \
        b"#" + PREFAB[1:] + b" two" * second


# ── files ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("path", "body", "why"), [
    ("dlc/dlc_01/x/zz.prefab", b"d" * 20, RA.WHY_DLC),
    ("character/my mod /zz.prefab", b"d" * 20, RA.WHY_PATH),
    ("meta/zz.txt", b"d" * 20, RA.WHY_PATH),
    (TEX, b"\x89PNG" + bytes(200), RA.WHY_NOT_DDS),
    (TEX, _dds(64, 100), RA.WHY_TEXTURE),
])
def test_a_file_nothing_can_load_is_left_out(
        game, path, body, why):  # noqa: F811
    """The mod's other files install."""
    _pathc(game)
    game.mod(_pack((path, body), ("gamedata/ok.prefab", b"o" * 20)),
             "Pack", 1)
    _good(game)
    (msg,) = _apply(game)
    assert msg.startswith("'Pack' was installed without ")
    assert msg.endswith(f"{path}: {why}.")
    assert _served(game, "ok.prefab") == b"o" * 20
    assert _served(game, path.rsplit("/", 1)[1]) is None


def test_a_name_two_files_of_the_game_have(tmp_path):
    from tests.test_runtime_apply import _make_signed_game
    env = _make_signed_game(tmp_path, extra_entries=[
        ("ui/a/dup.xml", b"one"), ("ui/b/dup.xml", b"two")])
    left: list[str] = []
    planned = RA.plan_runtime_entries(env["game"], [
        (b"x", {"pamt_dir": "0008", "entry_path": "ui/dup.xml",
                "mod_name": "Dup"}),
        (b"y", {"pamt_dir": "0008", "entry_path": "ui/a/dup.xml",
                "mod_name": "Full"})], left_out_msgs=left)
    assert [p.body for p in planned] == [b"y"]
    assert left == [RA.left_out("Dup", "0008/ui/dup.xml", RA.WHY_WHICH)]


@pytest.mark.parametrize("broken", ["junk", "cut", "row"])
def test_the_next_single_files_texture_is_used(game, broken):  # noqa: F811
    """Both are stored for one archive, where only the best was looked at."""
    from cdumm.engine.delta_engine import load_entry_delta, save_entry_delta
    _pathc(game)
    (e,) = [e for e in _entries(game) if e.path.endswith(".dds")]
    good = _dds(16)
    for name, prio in (("Bad", 1), ("Fine", 5)):
        mid = game.mod({THING: name.encode() * 9}, name, prio)
        ((row, path),) = game.db.connection.execute(
            "SELECT id, delta_path FROM mod_deltas WHERE mod_id = ?", (mid,))
        _body, meta = load_entry_delta(Path(path))
        meta["entry_path"] = e.path
        body = good if name == "Fine" else \
            b"JUNK" + good[4:] if broken == "junk" else good[:-1]
        save_entry_delta(body, meta, Path(path))
        game.db.connection.execute(
            "UPDATE mod_deltas SET entry_path = ? WHERE id = ?", (e.path, row))
        if name == "Bad" and broken == "row":
            Path(path).write_bytes(Path(path).read_bytes()[:9])
    game.db.connection.commit()
    _good(game)
    (msg,) = _apply(game)
    assert "'Bad'" in msg
    if broken != "row":
        assert msg.endswith("icon.dds: " + (
            RA.WHY_NOT_DDS if broken == "junk" else RA.WHY_TEXTURE) + ".")
    assert _served(game, "icon.dds") == good


def test_the_next_mods_texture_is_used(game):  # noqa: F811
    _pathc(game)
    game.mod(_pack((TEX, _dds(64, 100))), "Cut", 1)
    game.mod(_pack((TEX, _dds())), "Whole", 5)
    _good(game)
    (msg,) = _apply(game)
    assert msg.startswith("'Cut' ")
    assert _served(game, "zz.dds")[128:] == _dds()[128:]


@pytest.mark.parametrize("first", ["File", "Folder"])
def test_a_file_where_another_mod_has_a_folder(game, first):  # noqa: F811
    prio = {"File": 5, "Folder": 5, first: 1}
    game.mod(_pack(("character/aaa", b"f" * 20)), "File", prio["File"])
    game.mod(_pack(("character/aaa/zz.prefab", b"d" * 20)), "Folder",
             prio["Folder"])
    _good(game)
    (msg,) = _apply(game)
    other = {"File": "Folder", "Folder": "File"}[first]
    assert msg.startswith(f"'{other}' was installed without character/aaa")
    assert f"'{first}' has a file or folder of the same name" in msg
    assert (_served(game, "character/aaa") is None) == (first == "Folder")
    assert (_served(game, "zz.prefab") is None) == (first == "File")


def test_a_mod_with_a_file_and_a_folder_of_one_name(game):  # noqa: F811
    mid = game.mod(_pack(("character/aaa", b"f" * 20)), "Both", 1)
    more = game.mod(_pack(("character/aaa/zz.prefab", b"d" * 20)), "B", 1)
    game.db.connection.execute(
        "UPDATE mods SET name = 'Both' WHERE id IN (?, ?)", (mid, more))
    game.db.connection.commit()
    _good(game)
    (msg,) = _apply(game)
    assert msg.endswith(f": {RA.WHY_BOTH}.")


# ── byte patches ────────────────────────────────────────────────────────

def _change(at: int, new: str = "23", **more) -> dict:
    return {"offset": at, "original": PREFAB[at:at + 1].hex(),
            "patched": new, **more}


def _patch(game, name: str, prio: int, *changes: dict,  # noqa: F811
           file: str = THING) -> int:
    return _raw_mod(game, name, json.dumps({"patches": [
        {"game_file": file, "changes": list(changes)}]}), prio)


@pytest.mark.parametrize(("bad", "why"), [
    ({"offset": 3, "patched": "54"}, RA.WHY_UNCHECKED),
    ({"offset": 3, "original": "", "patched": "54"}, RA.WHY_UNCHECKED),
    ({"type": "insert", "offset": 3, "bytes": "5454"}, RA.WHY_UNCHECKED),
    (_change(3, "zz"), RA.WHY_BAD_BYTES),
])
def test_a_patch_that_cannot_be_checked_is_left_out(
        game, bad, why):  # noqa: F811
    """With the rest of that mod's changes to the file, not half of them.
    Another mod's patch of the same file is made."""
    _patch(game, "Odd", 1, _change(0, "40"), bad)
    _patch(game, "Fine", 5, _change(9))
    _good(game)
    (msg,) = _apply(game)
    assert msg == f"'Odd' was installed without {THING}: {why}."
    want = bytearray(PREFAB)
    want[9] = 0x23
    assert _served(game, "thing.prefab") == bytes(want)


@pytest.mark.parametrize("file", [
    "dlc/dlc_01/thing.prefab", "dlc/dlc_01/formationinfo.staticinfobody"])
def test_a_patch_of_a_dlc_file_is_left_out(game, file):  # noqa: F811
    _patch(game, "Dlc", 1, _change(0), file=file)
    _good(game)
    (msg,) = _apply(game)
    assert msg == RA.left_out("Dlc", file, RA.WHY_DLC)


def _import_patch(game, name: str, prio: int, *changes: dict):  # noqa: F811
    """As a player does: the import stores a patched copy besides."""
    return game.mod({"b.json": json.dumps({"name": name, "patches": [
        {"game_file": THING, "changes": list(changes)}]})}, name, prio)


@pytest.mark.parametrize("other", [True, False])
def test_the_stored_copy_goes_with_the_patch(game, other):  # noqa: F811
    _import_patch(game, "Odd", 1, _change(0, "40"),
                  {"offset": 3, "patched": "54"})
    if other:
        _import_patch(game, "Fine", 5, _change(9))
    _good(game)
    (msg,) = _apply(game)
    assert msg == RA.left_out("Odd", THING, RA.WHY_UNCHECKED)
    want = bytearray(PREFAB)
    want[9] = 0x23
    assert _served(game, "thing.prefab") == (bytes(want) if other else None)


@pytest.mark.parametrize("changes", [
    [{"offset": 3, "patched": "54"}],
    [{"offset": 3, "original": "fe", "patched": "54"}]])
def test_a_file_shipped_whole_outlives_the_patch_on_it(
        game, changes):  # noqa: F811
    """The patch is left out, or fits no byte of it."""
    game.mod(_pack((THING, PREFAB + b" pack")), "Pack", 5)
    _patch(game, "Odd", 1, *changes)
    _good(game)
    said = _apply(game)
    if "original" in changes[0]:        # the two notes such a patch gets
        assert len(said) == 2
        assert "bytes they expect don't match" in said[0]
        assert "'Odd'" in said[1]
    else:
        assert said == [RA.left_out("Odd", THING, RA.WHY_UNCHECKED)]
    assert _served(game, "thing.prefab") == PREFAB + b" pack"


@pytest.mark.parametrize("pack", [1, 9])
def test_a_patch_is_made_on_the_file_a_mod_ships(game, pack):  # noqa: F811
    game.mod(_pack((THING, PREFAB + b" pack")), "Pack", pack)
    _patch(game, "Fine", 5, _change(0))
    _good(game)
    assert _apply(game) == []
    assert _served(game, "thing.prefab") == b"#" + PREFAB[1:] + b" pack"


def test_a_damaged_pack_lifts_no_patch(game, monkeypatch):  # noqa: F811
    """The patch isn't made on it, so it has its own mod's priority; and
    the copy made of the pack to read it is removed."""
    from cdumm.engine import temp_workspace
    bad = game.mod(_pack((THING, PREFAB + b" one")), "Damaged", 1)
    _damage(game, bad)
    game.mod({THING: b"single"}, "Single", 5)
    _patch(game, "Late", 9, _change(0))
    _good(game)
    made, make = [], temp_workspace.make_temp_dir

    def noted(*a, **k):
        made.append(make(*a, **k))
        return made[-1]
    monkeypatch.setattr(temp_workspace, "make_temp_dir", noted)
    damaged, late = _apply(game)
    assert "'Damaged'" in damaged
    assert late.startswith("'Late'") and "'Single'" in late
    assert _served(game, "thing.prefab") == b"single"
    assert any("cdumm_xlayer_" in p.name for p in made)
    assert not any(p.exists() for p in made if "xlayer" in p.name)


@pytest.mark.parametrize("pack", [1, 9])
def test_a_patched_file_keeps_its_folders(game, pack):  # noqa: F811
    """An index names files without the folders between; served there, the
    game never loads one."""
    deep = "character/model/sub/deep.prefab"
    for path, data in _pack((deep, b"0123456789 game")).items():
        p = game.game.dir / path.replace("0036", "0010")
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(data)
    game.mod(_pack((deep, b"0123456789 pack")), "Pack", pack)
    _patch(game, "Fine", 5, {"offset": 0, "original": "30",
                             "patched": "23"}, file="character/deep.prefab")
    _good(game)
    assert _apply(game) == []
    assert [n for n in _names(game) if n.endswith("deep.prefab")] == [deep]
    assert _served(game, "deep.prefab") == b"#123456789 pack"


def test_another_file_of_that_name_is_served_too(game):  # noqa: F811
    one, two = (f"character/model/{d}/deep.prefab" for d in "ab")
    game.mod(_pack((one, b"0123456789 one"), (two, b"0123456789 two")),
             "Pack", 1)
    _patch(game, "Fine", 5, {"offset": 0, "original": "30",
                             "patched": "23"}, file="character/deep.prefab")
    _good(game)
    assert _apply(game) == []
    assert _served(game, "a/deep.prefab") == b"#123456789 one"
    assert _served(game, "b/deep.prefab") == b"0123456789 two"


def test_a_file_named_in_two_ways_is_one_file(game):  # noqa: F811
    _raw_mod(game, "Two", json.dumps({"patches": [
        {"game_file": THING, "changes": [_change(0)]},
        {"game_file": f"0008/{THING}",
         "changes": [{"offset": 3, "patched": "54"}]}]}))
    _good(game)
    (msg,) = _apply(game)
    assert "'Two'" in msg
    assert _served(game, "thing.prefab") is None


def test_a_patch_left_out_alone_changes_nothing(game):  # noqa: F811
    """No second message says the game was updated."""
    _patch(game, "Odd", 1, {"offset": 3, "patched": "54"})
    _errors, said = game.apply()
    assert [m for m in said if "'Odd'" in m] == [
        RA.left_out("Odd", THING, RA.WHY_UNCHECKED)]
    assert not any("produced no game changes" in m for m in said), said


# ── what is said ────────────────────────────────────────────────────────

@pytest.mark.parametrize("lang", sorted(
    p.stem for p in i18n.TRANSLATIONS_DIR.glob("*.json") if p.stem != "en"))
def test_the_reasons_are_translated(lang):
    was = i18n.current_language()
    try:
        i18n.load(lang)
        for name in [n for n in vars(RA) if n.startswith("WHY_")]:
            why = getattr(RA, name)
            said = i18n.localize(RA.left_out("Mod X", "a/b.dds", why))
            assert "Mod X" in said and "a/b.dds" in said
            assert why not in said, name
            assert "installed without" not in said
        said = i18n.localize(RA.left_out(
            "X", "a/b", "'Y' has a file or folder of the same name and a "
            "higher priority"))
        assert "higher priority" not in said and "Y" in said
    finally:
        i18n.load(was)
