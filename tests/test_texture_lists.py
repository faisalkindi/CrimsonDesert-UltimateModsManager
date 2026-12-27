"""The game's texture lists (ui/xml/texture/*.xml) keep every entry.

A mod's own list used to be served in place of the game's, which took every
other icon in the game away, and a ``<list>__<suffix>.xml`` was served under
a name the game never reads. The game and the mods are made up; the lists
have what the real ones have: a BOM, CRLF, tabs, comments, a name listed
twice, two spellings of GetRect, an animation.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from cdumm.engine import import_handler as I
from cdumm.engine import texture_lists as T
from cdumm.engine import xml_patch_handler as xph
from cdumm.engine.conflict_detector import ConflictDetector
from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
from cdumm.storage.database import Database

from .test_runtime_apply import (
    _add_entr_mod,
    _build_nested_pamt,
    _make_minimal_pathc,
    _make_signed_game,
    _make_uncompressed_dds,
    _run_apply,
    _run_revert,
)

D = "ui/xml/texture/"
ICONS = (
    '﻿<!-- 코드 -->\r\n'
    '<Texture Name="itemicon_empty"\t    Filename="UI/texture/icon/Pack.dds"'
    ' Type="Image" GetRect="0,0,256,256"/>\r\n\r\n\r\n'
    '<Texture Name="ItemIcon_Sword"\tFilename="UI/texture/icon/Sword.dds"'
    ' Type="Image" Getrect="0,0,256,256" Platform="windows,apple"/>\r\n'
    '<Texture Name="ItemIcon_Twin" Filename="UI/texture/icon/Twin.dds"'
    ' Type="Image" GetRect="0,0,256,256"/>\r\n'
    '<Texture Name="ItemIcon_Twin"  Filename=" ui/texture/icon/Twin.dds"'
    ' Type="Image" GetRect="0,0,128,128"/>').encode()
KEYS = (
    '﻿<Texture Name="key_a" Filename="UI/texture/keys.dds" '
    'Type="Image" GetRect="1,1,8,8"/>\r\n'
    '<Animation name="key_spin" size="64,64">\r\n'
    '    <Frame Texturename="key_a" Time="0.07" /> \r\n</Animation>\r\n'
).encode()
# One file the game keeps in that folder isn't a list.
CURSOR = (
    '﻿<Cursor Name="Normal" Filename="UI/texture/a.dds" HotSpot="0,0"/>\r\n'
    '<Cursor Name="Hand" Filename="UI/texture/b.dds" HotSpot="0,0"/>\r\n'
).encode()
# And lists with every entry in a comment.
NONE = '﻿<!--\r\n<Texture Name="old" Filename="UI/old.dds"/>\r\n-->\r\n'.encode()


def tex(name: str, file: str = "", rect: str = "0,0,256,256") -> str:
    return (f'<Texture Name="{name}" Filename="UI/texture/icon/'
            f'{file or name}.dds" Type="Image" GetRect="{rect}"/>')


def merged(game: bytes, *mods: str | bytes, known=lambda _p: True
           ) -> tuple[bytes, list[str]]:
    text, enc, bom = xph._decode_with_bom(game)
    now, stale = T.ListText(text), []
    for m in mods:
        _w, s = T.merge_entries(
            now, T.ListText(text),
            T.read_mod_list(m if isinstance(m, bytes) else m.encode()), known)
        stale += s
    return xph._encode_with_bom(now.text(), enc, bom), stale


# ── the merge ────────────────────────────────────────────────────────

@pytest.mark.parametrize("game", [ICONS, KEYS])
def test_the_games_own_list_as_a_mod_changes_nothing(game):
    body = game[3:]
    for mod in (game, game.replace(b"\r\n", b"\n"),
                b'<?xml version="1.0" encoding="utf-8"?>\n<MY>' + body
                + b"</MY>"):
        assert merged(game, mod) == (game, [])


@pytest.mark.parametrize("wrap", [
    "{}", "<MADE_UP_ICONS>\n{}\n</MADE_UP_ICONS>", "<a><b>{}</b></a>",
    '<?xml version="1.0"?>\r\n{}', "﻿<!-- mine -->{}"])
def test_new_entries_go_on_lines_of_their_own_at_the_end(wrap):
    out, _ = merged(ICONS, wrap.format(
        '<Texture  Name="New" Filename="UI\\texture\\icon\\New.dds" />'
        + tex("New2")))
    assert out == ICONS + (
        '\r\n<Texture Name="New" Filename="UI/texture/icon/New.dds"/>\r\n'
        + tex("New2")).encode()
    out, _ = merged(KEYS, tex("New"))
    assert out == KEYS + tex("New").encode() + b"\r\n"


def test_a_changed_entry_keeps_the_rest_of_the_games_line():
    # Another case in the name, no Platform, GetRect for Getrect.
    out, _ = merged(ICONS, tex("itemicon_sword", "Mine", "0,0,64,64"))
    assert out == ICONS.replace(b"icon/Sword.dds", b"icon/Mine.dds").replace(
        b'Getrect="0,0,256,256"', b'Getrect="0,0,64,64"')


def test_one_entry_speaks_for_a_name_the_game_lists_twice():
    out, _ = merged(ICONS, tex("ItemIcon_Twin", "Mine"))
    assert out.count(b"icon/Mine.dds") == 2 and b"Twin.dds" not in out
    assert out.count(b'Name="ItemIcon_Twin"') == 2


def test_an_animation_is_one_entry():
    ani = ('<Animation name="key_spin" size="64,64"><Frame Texturename='
           '"key_a" Time="0.5"/><Frame Texturename="key_b" Time="1"/>'
           '</Animation>')
    out, _ = merged(KEYS, ani, tex("key_b"))
    assert out == KEYS[:KEYS.index(b"<Animation")] + (
        '<Animation name="key_spin" size="64,64">\r\n'
        '    <Frame Texturename="key_a" Time="0.5"/>\r\n'
        '    <Frame Texturename="key_b" Time="1"/>\r\n'
        f'</Animation>\r\n{tex("key_b")}\r\n').encode()


def test_an_old_whole_list_doesnt_undo_another_mods_change():
    out, _ = merged(ICONS, tex("ItemIcon_Sword", "Mine"),
                    ICONS + tex("Added").encode())
    assert b"icon/Mine.dds" in out and out.endswith(tex("Added").encode())


def test_a_texture_nobody_has_doesnt_replace_one_the_game_has():
    out, stale = merged(ICONS, tex("ItemIcon_Sword", "Gone"),
                        known=lambda p: not p.endswith("gone.dds"))
    assert (out, stale) == (ICONS, ["ItemIcon_Sword"])


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
@pytest.mark.parametrize("enc", ["utf-16", "utf-16-be"])
def test_a_utf_16_list_is_read(enc, bom):
    """Also one an import stored with the game's UTF-8 BOM before it."""
    data = (tex("New") if enc == "utf-16" else "\ufeff" + tex("New")
            ).encode(enc)
    out, _ = merged(ICONS, bom + data)
    assert out == ICONS + b"\r\n" + tex("New").encode()
    from cdumm.engine.crimson_browser_handler import fix_xml_format
    assert fix_xml_format(data, ICONS) == data


@pytest.mark.parametrize("body, is_list", [
    (ICONS, True), (KEYS, True), (NONE, True), (CURSOR, False),
    (b"<a><Animation Name='x'/></a>", False), (b"<!-- a note -->", False),
    (b"", False)])
def test_what_a_texture_list_is(body, is_list):
    assert T.ListText(body.decode("utf-8-sig")).is_list is is_list


@pytest.mark.parametrize("bad, why", [
    ('<Texture Name="x" Filename="y>', "broken XML"),
    ("<A><Texture Name='x'/>", "broken XML"),
    ("<Icons/>", "no <Texture> entry"),
    ('<Texture Filename="y"/>', "without a Name")])
def test_a_bad_list_is_refused(bad, why):
    with pytest.raises(T.BadList, match=why):
        T.read_mod_list(bad.encode())


def patched(game: bytes, ops: str) -> tuple[str, int]:
    patch, err = xph._load_xml_patch(f"<xml-patch>{ops}</xml-patch>")
    assert patch is not None, err
    now, failed = T.patch_list(
        T.ListText(game.decode("utf-8-sig")), "m", patch)
    return now.text(), failed


def test_a_patch_changes_only_the_lines_it_names():
    text = ICONS.decode("utf-8-sig")
    got, failed = patched(ICONS, (
        "<insert-after find=\"Texture\" match-Name=\"itemicon_empty\">\n\t"
        + tex("A") + "\n\t" + tex("B") + "\n</insert-after>"
        '<set find="Texture" key="ItemIcon_Sword" attr="Filename" '
        'value="UI/texture/icon/Mine.dds"/>'
        '<set find="Texture" key="nope" attr="Filename" value="x"/>'))
    assert failed == 1
    first = 'GetRect="0,0,256,256"/>\r\n\r\n\r\n'
    assert got == text.replace(
        first, first + tex("A") + "\r\n" + tex("B") + "\r\n", 1).replace(
        "icon/Sword.dds", "icon/Mine.dds")
    # A list of one element has no parent to add beside but the made-up one.
    one = "﻿" + tex("only")
    assert patched(one.encode(), "<insert-after find='Texture'>" + tex("A")
                   + "</insert-after>") == (
        tex("only") + "\r\n" + tex("A") + "\r\n", 0)


LINES = ('<Texture Name="a"/> <!-- a1 --><!-- a2 -->\r\n'
         '<!-- b --> <Texture Name="b"/>\r\n<Texture Name="c"/>\r\n'
         '\t<Texture Name="d"/>\r\n  <Texture Name="e"/>')
AB = '<Texture Name="x"/>\r\n<Texture Name="y"/>\r\n'


@pytest.mark.parametrize("op, at, want", [
    ("insert-after", "a", LINES.replace("<!-- b", AB + "<!-- b")),
    ("insert-before", "a", AB + LINES),
    ("insert-after", "b", LINES.replace('<Texture Name="c', AB
                                        + '<Texture Name="c')),
    ("insert-before", "b", LINES.replace("<!-- b", AB + "<!-- b")),
    ("replace", "a", LINES.replace('<Texture Name="a"/>', AB.rstrip())),
    ("replace", "b", LINES.replace('<Texture Name="b"/>\r\n', AB)),
    ("insert-before", "d", LINES.replace('\t<', AB + '\t<')),
    ("replace", "c", LINES.replace('<Texture Name="c"/>\r\n', AB)),
    ("replace", "d", LINES.replace('<Texture Name="d"/>\r\n', AB)),
    ("insert-after", "e", LINES + "\r\n" + AB),
    ("replace", "e", LINES.replace('<Texture Name="e"/>', AB.rstrip())),
])
def test_a_patch_leaves_the_other_lines_whole(op, at, want):
    assert patched(LINES.encode(), (
        f"<{op} find='Texture' key='{at}'><Texture Name='x'/>"
        f"<Texture Name='y'/></{op}>")) == (want, 0)


@pytest.mark.parametrize("before, want", [
    ("words ", 'words <Texture Name="x"/>\r\n<Texture Name="a"/>'),
    ("  ", '<Texture Name="x"/>\r\n  <Texture Name="a"/>')])
def test_a_patch_at_the_very_start(before, want):
    got = patched(f'{before}<Texture Name="a"/>'.encode(),
                  "<insert-before find='Texture'><Texture Name='x'/>"
                  "</insert-before>")
    assert got == (want, 0)


def test_a_patch_value_can_hold_several_elements():
    """On any XML file: the second one was dropped without a word."""
    doc = b"<r><a/>\n<b/>\n</r>"
    for op, want in (
            ("insert-after", b"<r><a/>\n<x/><y/><b/>\n</r>"),
            ("insert-before", b"<r><x/><y/><a/>\n<b/>\n</r>"),
            ("replace", b"<r><x/><y/>\n<b/>\n</r>"),
            ("insert", b"<r><a><x/><y/></a>\n<b/>\n</r>")):
        p, _ = xph._load_xml_patch(
            f'<xml-patch><{op} target="//a"><x/><y/></{op}></xml-patch>')
        out, _log = xph.apply_patches(doc, [("m", p)])
        assert out == want, op


# ── import and Apply ─────────────────────────────────────────────────

NEW_DDS = _make_uncompressed_dds(width=16, height=16, dx10=True,
                                 m_vals=(0, 0, 0, 0))


def _say_encrypted(pamt: bytes, of: int, files: tuple[int, ...]) -> bytes:
    """The flag the real index has on an encrypted file, which tells the
    importer how to pack a new one."""
    out = bytearray(pamt)
    for i in files:
        out[len(out) - 20 * (of - i) + 18] |= 0x30
    return bytes(out)


class Bench:
    def __init__(self, tmp: Path, monkeypatch) -> None:
        monkeypatch.setattr(
            "cdumm.engine.cdmods_paths.read_cdmods_path_pointer",
            lambda: None)
        from cdumm.engine import json_patch_handler as jph
        jph._pamt_index_cache.clear()
        self.env = _make_signed_game(tmp, install_binaries=True)
        self.tmp, self.n = tmp, 0
        game = self.env["game"]
        pamt, paz = _build_nested_pamt([
            (D + "cd_item_icon.xml", ICONS), (D + "cd_keys.xml", KEYS),
            (D + "cursor.xml", CURSOR), (D + "cd_none.xml", NONE),
            ("ui/texture/icon/sword.dds", NEW_DDS),
            ("ui/texture/icon/twin.dds", NEW_DDS),
            ("ui/xml/readme.xml", b"<a>not a list, long enough</a>"),
            ("character/model/old.pac", b"PAR a mesh of the game's")])
        (game / "0012/0.pamt").write_bytes(
            _say_encrypted(pamt, 8, (0, 1, 2, 3, 6)))
        (game / "0012/0.paz").write_bytes(paz)
        (game / "meta/0.pathc").write_bytes(_make_minimal_pathc(
            ["/ui/texture/icon/sword.dds", "/ui/texture/icon/twin.dds"]))
        self.db = Database(self.env["db_path"])
        self.db.initialize()
        for rel in ("0012/0.pamt", "0012/0.paz", "meta/0.pathc"):
            self.db.connection.execute(
                "UPDATE snapshots SET file_hash = ?, file_size = ? "
                "WHERE file_path = ?", (*hash_file(game / rel), rel))
        self.db.connection.commit()

    def card(self, name: str, body: str | bytes, prio: int,
             list_name: str = "cd_item_icon.xml") -> int:
        """A card as earlier versions stored it: the mod's own list."""
        return _add_entr_mod(
            self.env["db_path"], self.env["deltas"], name,
            file_path="0012/0.paz", pamt_dir="0012",
            entry_path=self.stored(list_name),
            content=body if isinstance(body, bytes) else body.encode(),
            priority=prio)

    def stored(self, list_name: str) -> str:
        from cdumm.engine.json_patch_handler import _find_pamt_entry
        return _find_pamt_entry(D + list_name, self.env["game"]).path

    def drop(self, files: dict, kind: str, name: str = "Made Up",
             mod_id: int | None = None) -> int:
        self.n += 1
        src = self.tmp / f"drop{self.n}" / name
        for rel, data in files.items():
            p = src / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data if isinstance(data, bytes) else data.encode())
        run = I.import_from_folder
        if kind == "zip":
            path = src.parent / f"{name}.zip"
            with zipfile.ZipFile(path, "w") as z:
                for rel in files:
                    z.write(src / rel, rel)
            src, run = path, I.import_from_zip
        r = run(src, self.env["game"], self.db, SnapshotManager(self.db),
                self.env["deltas"], existing_mod_id=mod_id)
        assert r.mod_id is not None and not r.error, r.error
        assert "not installed" not in (r.info or ""), r.info
        self.db.connection.execute(
            "UPDATE mods SET enabled = 1, priority = ? WHERE id = ?",
            (self.n, r.mod_id))
        self.db.connection.commit()
        return r.mod_id

    def switch(self, mod_id: int, on: bool) -> None:
        self.db.connection.execute(
            "UPDATE mods SET enabled = ? WHERE id = ?", (int(on), mod_id))
        self.db.connection.commit()

    def apply(self) -> dict[str, bytes]:
        done, errors, self.said = _run_apply(self.env)
        assert done and not errors, errors
        return self.served()

    def served(self) -> dict[str, bytes]:
        root = self.env["game"] / "bin64/cdumm/files"
        return {p.relative_to(root).as_posix(): p.read_bytes()
                for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def bench(tmp_path, monkeypatch):
    b = Bench(tmp_path, monkeypatch)
    yield b
    b.db.close()


CB = json.dumps({"format": "crimson_browser_mod_v1", "id": "Made Up",
                 "files_dir": "files"})


@pytest.mark.parametrize("kind", ["folder", "zip"])
@pytest.mark.parametrize("list_file", [
    "cd_item_icon.xml", "cd_item_icon__made-up.xml",
    "cd_item_icon__a__b.xml"])
@pytest.mark.parametrize("root", [
    "files/0012/", "0012/", "files/", "Made Up/files/0012/", ""])
def test_every_way_to_ship_one_adds_to_the_games_list(
        bench, root, list_file, kind):
    files = {f"{root}{D}{list_file}": f"<MY>\n{tex('Mine')}\n</MY>",
             f"{root}ui/texture/icon/mine.dds": NEW_DDS}
    if root.startswith("files"):
        files["manifest.json"] = CB
    bench.drop(files, kind)
    out = bench.apply()
    assert out.pop(D + "cd_item_icon.xml") == (
        ICONS + b"\r\n" + tex("Mine").encode())
    assert set(out) == {"ui/texture/icon/mine.dds"}
    assert bench.said == []


def test_an_update_of_a_bare_folder_replaces_its_icons(bench):
    old = bench.drop({D + "cd_item_icon__made-up.xml": tex("Old"),
                      "ui/texture/icon/old.dds": NEW_DDS}, "folder")
    new = {D + "cd_item_icon__made-up.xml": tex("New"),
           "ui/texture/icon/new.dds": NEW_DDS}
    assert bench.drop(new, "folder", mod_id=old) == old
    out = bench.apply()
    assert set(out) == {D + "cd_item_icon.xml", "ui/texture/icon/new.dds"}
    assert b'"Old"' not in out[D + "cd_item_icon.xml"]


def test_a_folder_number_the_game_doesnt_have_takes_nothing_away(bench):
    """Everything else in the mod, its icons included, was left out."""
    bench.drop({
        f"files/0012/{D}cd_item_icon__made-up.xml": tex("Mine"),
        "files/0012/ui/texture/icon/mine.dds": NEW_DDS,
        "files/0036/character/model/mine.pac": b"PAR a mesh of the mod's",
        "files/0036/character/model/mine_d.dds": NEW_DDS,
        "files/0036/ui/xml/readme.xml": "<a>the mod's, long enough</a>",
        "manifest.json": CB}, "zip")
    out = bench.apply()
    assert out.pop(D + "cd_item_icon.xml").startswith(ICONS)
    assert set(out) == {
        "ui/texture/icon/mine.dds", "character/model/mine.pac",
        "character/model/mine_d.dds", "ui/xml/readme.xml"}
    assert out["character/model/mine.pac"] == b"PAR a mesh of the mod's"


@pytest.mark.parametrize("kind", ["folder", "zip"])
@pytest.mark.parametrize("root", ["", "files/0012/" + D, D])
def test_a_list_alone_is_a_mod(bench, root, kind):
    bench.drop({root + "cd_item_icon__one.xml": tex("One"),
                root + "OG_cd_item_icon__two.xml": tex("Two"),
                root + "cd_keys.xml": tex("three")}, "folder")
    if kind == "zip":  # OG_ files are read on their own there
        bench.drop({root + "OG_cd_item_icon__two.xml": tex("Two")}, kind)
    out = bench.apply()
    assert set(out) == {D + "cd_item_icon.xml", D + "cd_keys.xml"}
    assert out[D + "cd_item_icon.xml"].startswith(ICONS)
    assert T.entries_in(out[D + "cd_item_icon.xml"]).keys() == {
        ("texture", n) for n in ("itemicon_empty", "itemicon_sword",
                                 "itemicon_twin", "one", "two")}
    assert out[D + "cd_keys.xml"] == KEYS + tex("three").encode() + b"\r\n"


def test_many_mods_by_priority_and_back_off_again(bench):
    top = bench.card("Top", tex("ItemIcon_Sword", "Twin") + tex("Top"), 1)
    bench.card("Whole", ICONS + tex("Whole").encode(), 2)
    bench.card("Low", tex("ItemIcon_Sword", "Sword", "0,0,9,9") + tex("Top"), 9)
    bench.card("Broken", "<Texture Name=", 4)
    bench.drop({"files/0012/" + D + "cd_item_icon.xml.patch":
                "<xml-patch><set find='Texture' key='itemicon_empty' "
                "attr='Filename' value='UI/texture/icon/Sword.dds'/>"
                "</xml-patch>",
                "files/0012/" + D + "cd_item_icon__p.xml.merge":
                "<Texture Name='Whole' Type='Other'/>",
                "manifest.json": CB}, "zip", "Patch")
    bench.db.connection.execute(
        "UPDATE mods SET priority = 3 WHERE name NOT IN "
        "('Top', 'Whole', 'Low', 'Broken')")
    bench.db.connection.commit()
    out = bench.apply()
    assert list(out) == [D + "cd_item_icon.xml"]
    got = out[D + "cd_item_icon.xml"].decode()
    want = ICONS.decode().replace("icon/Pack.dds", "icon/Sword.dds").replace(
        'Sword"\tFilename="UI/texture/icon/Sword.dds',
        'Sword"\tFilename="UI/texture/icon/Twin.dds')
    assert got.startswith(want)
    assert T.entries_in(got.encode()).keys() - T.entries_in(ICONS).keys() == {
        ("texture", "top"), ("texture", "whole")}
    said = "\n".join(bench.said)
    # Low's rect is not mixed into Top's texture, and only that is a clash.
    assert "'Low' and 'Top' change the same entries of cd_item_icon.xml: " \
           "itemicon_sword. 'Top' is higher" in said
    assert "'Broken' was left out of cd_item_icon.xml: broken XML" in said
    assert said.count("change the same") == 1

    bench.switch(top, False)
    assert b'Getrect="0,0,9,9"' in bench.apply()[D + "cd_item_icon.xml"]
    bench.db.connection.execute("UPDATE mods SET enabled = 0")
    bench.db.connection.commit()
    assert bench.apply() == {}
    bench.db.connection.execute("UPDATE mods SET enabled = 1")
    bench.db.connection.commit()
    assert bench.apply()
    assert _run_revert(bench.env)[0] and bench.served() == {}


def test_the_games_list_unreadable_leaves_the_mods_out(bench):
    bench.card("Mine", tex("Mine"), 1)
    (bench.env["game"] / "0012/0.paz").unlink()
    done, errors, _said = _run_apply(bench.env)
    assert D + "cd_item_icon.xml" not in bench.served()
    assert done or errors


@pytest.mark.parametrize("root", ["files/0012/", "0012/", ""])
def test_a_file_there_that_is_no_list_is_replaced_as_before(bench, root):
    mine = CURSOR.replace(b"a.dds", b"mine.dds")
    files = {f"{root}{D}cursor.xml": mine}
    if root.startswith("files"):
        files["manifest.json"] = CB
    bench.drop(files, "zip")
    assert bench.apply() == {D + "cursor.xml": mine}
    assert bench.said == []


def test_a_file_there_that_is_no_list_can_be_patched(bench):
    bench.drop({"files/0012/" + D + "cursor.xml.patch":
                "<xml-patch><set find='Cursor' key='Hand' attr='HotSpot' "
                "value='4,4'/></xml-patch>", "manifest.json": CB}, "zip")
    assert bench.apply()[D + "cursor.xml"].count(b'HotSpot="4,4"') == 1


def test_a_list_with_only_comments_takes_entries(bench):
    bench.card("Mine", tex("Mine"), 1, "cd_none.xml")
    assert bench.apply() == {
        D + "cd_none.xml": NONE + tex("Mine").encode() + b"\r\n"}


def test_a_utf_16_list_named_like_the_games_works(bench):
    bench.drop({"files/0012/" + D + "cd_item_icon.xml":
                tex("Mine").encode("utf-16"), "manifest.json": CB}, "zip")
    bench.drop({"OG_cd_keys__og.xml": tex("Key").encode("utf-16")}, "zip", "Og")
    out = bench.apply()
    assert out == {
        D + "cd_item_icon.xml": ICONS + b"\r\n" + tex("Mine").encode(),
        D + "cd_keys.xml": KEYS + tex("Key").encode() + b"\r\n"}
    assert bench.said == []


@pytest.mark.parametrize("patch", [False, True])
def test_two_cards_of_the_same_name_can_clash(bench, patch):
    row = bench.card("Same", tex("Both", "Else"), 1)
    # The two cards' files have the same name too, each in its own folder.
    first = bench.env["deltas"] / "Same.entr"
    first = first.rename(first.with_name("first.entr"))
    bench.db.connection.execute(
        "UPDATE mod_deltas SET delta_path = ? WHERE mod_id = ?",
        (str(first), row))
    bench.db.connection.commit()
    bench.card("Same", tex("Both"), 2)
    if patch:
        path = bench.tmp / "same.xml.merge"
        path.write_text(tex("Both", "Else"), encoding="utf-8")
        bench.db.connection.execute(
            "UPDATE mod_deltas SET kind = 'xml_merge', delta_path = ?, "
            "entry_path = NULL, file_path = ? WHERE mod_id = ?",
            (str(path), D + "cd_item_icon.xml", row))
    bench.db.connection.commit()
    assert b"icon/Else.dds" in bench.apply()[D + "cd_item_icon.xml"]
    assert len(bench.said) == 1
    assert "'Same' and 'Same' change the same entries" in bench.said[0]


def test_a_file_that_is_no_list_is_left_alone(bench):
    lists = T.TextureLists(bench.env["game"], bench.env["vanilla"])
    assert lists.target(D + "cursor.xml", "0012") is None
    assert lists.base_of("cursor__x.xml") is None
    assert lists.target("ui/xml/readme.xml", "0012") is None
    assert lists.target("ui/xml/readme__x.xml") is None
    assert lists.target(D + "my_own_list.xml", "0036") is None
    assert lists.target("some/where/cd_keys.xml", "0036") is None
    assert lists.target(D + "CD_Keys__x.xml", "0036") == "cd_keys.xml"
    assert lists.target(bench.stored("cd_keys.xml"), "0012") == "cd_keys.xml"


def test_only_the_same_name_with_other_content_is_a_conflict(bench):
    a = bench.card("A", tex("One") + tex("Both"), 1)
    b = bench.card("B", tex("Two") + tex("both"), 2)
    c = bench.card("C", tex("Both", "Else"), 3)
    found = {frozenset((x.mod_a_id, x.mod_b_id)): x.level
             for x in ConflictDetector(bench.db).detect_all()}
    assert found[frozenset((a, b))] == "paz"
    assert found[frozenset((a, c))] == found[frozenset((b, c))] == "semantic"


def test_every_message_is_said_in_the_users_language(bench):
    from cdumm import i18n
    bench.card("Bad", "<Texture Name=", 1)
    bench.card("Empty", "<Icons>none, and long enough</Icons>", 2)
    bench.card("A", tex("ItemIcon_Sword", "Gone") + tex("Both"), 3)
    bench.card("B", tex("Both", "Else"), 4)
    bench.drop({"files/0012/" + D + "cd_item_icon.xml.patch":
                "<xml-patch><set find='Texture' key='nope' attr='Type' "
                "value='x'/></xml-patch>", "manifest.json": CB}, "folder")
    bench.apply()
    (bench.env["game"] / "0012/0.paz").write_bytes(b"")
    assert len(bench.said) == 5
    said = bench.said + T.TextureLists(
        bench.env["game"], bench.env["vanilla"]).merge(
        [(b"", {"entry_path": D + "cd_keys.xml", "mod_name": "A"})], [])[1]
    assert len(said) == 6
    try:
        i18n.load("de")
        for text in said:
            assert i18n.localize(text) != text
            assert not set(i18n.localize(text).split()) & {"the", "of"}
    finally:
        i18n.load("en")
