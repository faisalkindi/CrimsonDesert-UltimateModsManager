"""The archive index says which entries are encrypted, and CDUMM reads
them by that, whatever their size and file name.

It used to guess: text files such as ``.xml`` counted as encrypted, and
others only from 1,024 bytes on, so small ``.app_xml``, ``.pac_xml``,
``.prefabdata_xml`` and ``.pami`` files came out as ciphertext.
"""
from __future__ import annotations

import os
import random
import sqlite3
from pathlib import Path

import pytest

from cdumm.archive.paz_crypto import decrypt, encrypt, lz4_compress
from cdumm.archive.paz_parse import PazEntry, parse_pamt
from cdumm.engine.json_patch_handler import decompress_entry

from .test_format3_207_storeinfo_game import GAME

SMALL = b'<Prefab Name="cd_phm_00_hel_0001.prefab" Slot="Helm"/>\r\n'
MARK, LZ4 = 3 << 20, 2 << 16


def entry(name: str, raw: bytes, flags: int, size: int | None = None
          ) -> PazEntry:
    return PazEntry(path=f"character/{name}", paz_file="x", offset=0,
                    comp_size=len(raw), orig_size=size or len(raw),
                    flags=flags, paz_index=0)


@pytest.mark.parametrize("name", [
    "a.app_xml", "a.pac_xml", "a.prefabdata_xml", "a.pami", "a.material",
    "a.xml", "a.css", "a.uianiminit"])
@pytest.mark.parametrize("times", [1, 60])
def test_a_marked_file_is_decrypted(name, times):
    plain = SMALL * times
    raw = encrypt(plain, name)
    e = entry(name, raw, MARK)
    assert e.encrypted is True
    assert decompress_entry(raw, e) == plain
    assert e.encrypted is True          # so it is stored the same way again


@pytest.mark.parametrize("name", ["a.xml", "a.css", "a.html", "a.js",
                                  "a.app_xml"])
@pytest.mark.parametrize("times", [1, 60])
def test_a_plain_file_without_the_mark_stays_as_it_is(name, times):
    """The game's own ``sound/soundconfig.xml`` is one."""
    plain = SMALL * times
    e = entry(name, plain, 0)
    assert decompress_entry(plain, e) == plain
    assert e.encrypted is False


def test_an_encrypted_text_file_without_the_mark_still_reads():
    """Of an archive made without it."""
    raw = encrypt(SMALL, "a.xml")
    e = entry("a.xml", raw, 0)
    assert decompress_entry(raw, e) == SMALL
    assert e.encrypted is True


@pytest.mark.parametrize("name", ["a.app_xml", "a.xml"])
@pytest.mark.parametrize("times", [1, 60])
def test_a_plain_file_with_the_mark_still_reads(name, times):
    plain = SMALL * times
    e = entry(name, plain, MARK)
    assert decompress_entry(plain, e) == plain
    assert e.encrypted is False


@pytest.mark.parametrize("plain", [
    SMALL + bytes(40), SMALL * 40 + bytes(3000),
    SMALL.decode().encode("utf-16-le"), "\ufeff한국어 이름 목록".encode("utf-16-le"),
    "<이름>한국어</이름>".encode()])
@pytest.mark.parametrize("flags", [0, MARK])
def test_filled_up_and_wide_text(plain, flags):
    """A shorter file put in an archive's place is filled up with zeros."""
    raw = encrypt(plain, "a.xml")
    e = entry("a.xml", raw, flags)
    assert decompress_entry(raw, e) == plain
    assert e.encrypted is True
    e = entry("a.xml", plain, flags)
    assert decompress_entry(plain, e) == plain
    assert e.encrypted is False


@pytest.mark.parametrize("size", [1, 4, 8, 16, 64, 500])
def test_small_marked_binary_files_are_decrypted(size):
    """Few bytes of ciphertext may read as text by chance."""
    pick = random.Random(size)
    for _ in range(300):
        plain = bytes(pick.choices((0, 1, 2, 200, 255), k=size))
        raw = encrypt(plain, "a.pami")
        assert decompress_entry(raw, entry("a.pami", raw, MARK)) == plain


def test_compressed_files_go_by_the_mark_too():
    plain = SMALL * 30
    packed = lz4_compress(plain)
    e = entry("a.pami", encrypt(packed, "a.pami"), MARK | LZ4, len(plain))
    assert decompress_entry(encrypt(packed, "a.pami"), e) == plain
    assert e.encrypted is True
    e = entry("a.pami", packed, MARK | LZ4, len(plain))     # marked wrongly
    assert decompress_entry(packed, e) == plain
    assert e.encrypted is False


def test_what_was_found_before_counts():
    """A second read of an entry goes the way the first one did."""
    raw = encrypt(SMALL, "a.pami")
    e = entry("a.pami", raw, 0)
    e._encrypted_override = True
    assert decompress_entry(raw, e) == SMALL


def test_a_mod_archive_with_small_files(tmp_path):
    """An archive a mod adds, as the runtime plugin route unpacks it."""
    from cdumm.archive.overlay_builder import build_overlay
    from cdumm.engine.runtime_apply import unpack_standalone_paz_entries
    files = {
        "character/a.app_xml": True, "character/b.app_xml": False,
        "ui/c.xml": True, "ui/d.xml": False, "ui/e.css": False}
    paz, pamt = build_overlay([
        (SMALL, {"entry_path": path, "pamt_dir": "", "compression_type": 0,
                 "encrypted": enc}) for path, enc in files.items()])[:2]
    got, _skipped = unpack_standalone_paz_entries(
        pamt, paz, paz_index=0, pamt_dir="0040", mod_name="m", priority=1)
    assert {Path(m["entry_path"]).name: body for body, m in got} == {
        Path(p).name: SMALL for p in files}


def test_the_game_data_tab_reads_them(tmp_path):
    """Also with a catalog saved before CDUMM went by the mark."""
    from cdumm.archive.overlay_builder import build_overlay
    from cdumm.engine import game_index as G
    paz, pamt = build_overlay([
        (SMALL * n, {"entry_path": path, "pamt_dir": "", "encrypted": enc,
                     "compression_type": kind})
        for path, n, kind, enc in (
            ("character/a.app_xml", 1, 0, True),
            ("character/b.app_xml", 60, 2, True),
            ("character/c.xml", 1, 0, False))])[:2]
    folder = tmp_path / "game" / "0009"
    folder.mkdir(parents=True)
    (folder / "0.paz").write_bytes(paz)
    (folder / "0.pamt").write_bytes(pamt)
    db = str(tmp_path / "index.db")
    G.build_index(str(tmp_path / "game"), db)
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        for old in False, True:
            if old:                     # what the guess by file name gave
                con.execute("UPDATE assets SET encrypted = path LIKE '%.xml'")
            for path, n in (("character/a.app_xml", 1),
                            ("character/b.app_xml", 60), ("character/c.xml", 1)):
                assert G.extract_asset(
                    con, path, str(tmp_path / "game")) == SMALL * n
    finally:
        con.close()


@pytest.mark.skipif(GAME is None, reason="set CDUMM_GAME_DIR to a game "
                    "2.07.0x install (read only)")
def test_the_games_own_small_files():
    """Text files of every kind the game holds read as text."""
    kinds = (".app_xml", ".pac_xml", ".prefabdata_xml", ".pami", ".material",
             ".xml", ".css", ".thtml")
    pick, seen = random.Random(1), 0
    for folder in sorted(Path(GAME).glob("[0-9]" * 4)):
        if not (folder / "0.pamt").is_file():
            continue
        some = [e for e in parse_pamt(str(folder / "0.pamt"), str(folder))
                if e.path.endswith(kinds) and e.compression_type == 0
                and e.comp_size and os.path.isfile(e.paz_file)]
        for e in pick.sample(some, min(60, len(some))):
            with open(e.paz_file, "rb") as f:
                f.seek(e.offset)
                raw = f.read(e.comp_size)
            assert b"<" in decompress_entry(raw, e)[:64] \
                or e.path.endswith(".css"), e.path
            assert e.encrypted == (decompress_entry(raw, e) != raw)
            seen += 1
    if not seen:
        pytest.skip("this game folder holds none of them")


def test_decrypting_is_its_own_inverse():
    assert decrypt(encrypt(SMALL, "a.pami"), "a.pami") == SMALL
