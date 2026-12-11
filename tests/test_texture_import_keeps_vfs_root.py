"""A pure-DDS texture pack whose .dds files all sit under one game folder
(ui/, character/ ...) must keep that folder in the registered path.

detect_texture_mod collapsed any single top-level folder that held every
.dds, as if it were a mod wrapper. When that folder was a game VFS root,
ui/texture/icon/foo.dds was registered in the overlay PAMT and in
meta/0.pathc as texture/icon/foo.dds, a path the game never asks for, so
the vanilla texture kept loading while import reported success. A zip
named after a game folder (ui.zip holding ui/...) lost the folder earlier
still, in _extractall_collapsing_wrapper.

A wrapper that only shares a game folder's name (UI/ui/...,
Texture/ui/..., Sound.zip holding Sound/fix_audio.bat) is still a wrapper
and is still collapsed.

The game folders here are the real 2.06.1 roots (0012 holds ui/, 0009
character/, 0002 texture/); meta/0.pathc keys every vanilla .dds by its
full path, root included.
"""
from __future__ import annotations

import io
import json
import os
import struct
import zipfile
from pathlib import Path

import py7zr
import pytest

from cdumm.archive.overlay_builder import build_overlay
from cdumm.archive.pathc_handler import (
    PathcFile,
    PathcHeader,
    PathcMapEntry,
    get_path_hash,
    read_pathc,
    serialize_pathc,
)
from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine import import_handler
from cdumm.engine.delta_engine import apply_delta_from_file
from cdumm.engine.import_handler import (
    ModImportResult,
    _extractall_collapsing_wrapper,
    import_from_7z,
    import_from_folder,
    import_from_zip,
)
from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
from cdumm.engine.texture_mod_handler import (
    convert_texture_mod,
    detect_texture_mod,
)
from cdumm.storage.database import Database

UI_ICON = "ui/texture/icon/foo.dds"
UI_ICON_2 = "ui/texture/icon/bar.dds"
CHAR_SKIN = "character/texture/skin.dds"
TEX_ATLAS = "texture/atlas.dds"
VANILLA_PATHS = (UI_ICON, UI_ICON_2, CHAR_SKIN, TEX_ATLAS)
_VANILLA_MAP = PathcMapEntry(0, 128, 256, 512, 1024)


def _dds(payload: bytes = b"\xAA" * 1024) -> bytes:
    """A valid 64x64 BC7 DX10 DDS: header + DX10 extension + pixel bytes."""
    hdr = bytearray(128)
    hdr[0:4] = b"DDS "
    struct.pack_into("<I", hdr, 4, 124)
    struct.pack_into("<I", hdr, 8, 0x1007)
    struct.pack_into("<I", hdr, 12, 64)
    struct.pack_into("<I", hdr, 16, 64)
    struct.pack_into("<I", hdr, 20, len(payload))
    struct.pack_into("<I", hdr, 28, 1)
    struct.pack_into("<I", hdr, 76, 32)
    struct.pack_into("<I", hdr, 80, 0x4)
    hdr[84:88] = b"DX10"
    return bytes(hdr) + struct.pack("<5I", 98, 3, 0, 1, 0) + payload


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_bytes(content)


def _vanilla_pathc() -> bytes:
    """meta/0.pathc keying every vanilla texture by its full path."""
    pairs = sorted(((get_path_hash("/" + p), PathcMapEntry(0, 128, 256, 512, 1024))
                    for p in VANILLA_PATHS), key=lambda t: t[0])
    return serialize_pathc(PathcFile(
        header=PathcHeader(0, 0, 148, 1, len(pairs), 0, 0),
        dds_records=[b"DDS " + bytes(144)],
        key_hashes=[h for h, _ in pairs],
        map_entries=[m for _, m in pairs],
        collision_entries=[],
    ))


def _make_game(tmp_path: Path) -> tuple[Path, Database, SnapshotManager, Path]:
    """Game dir with 0012 (ui/), 0009 (character/), 0002 (texture/) and a
    meta/0.pathc, plus a DB with their snapshot rows."""
    game = tmp_path / "game"
    for pamt_dir, rel in (("0012", UI_ICON), ("0009", CHAR_SKIN),
                          ("0002", TEX_ATLAS)):
        paz, pamt, _ = build_overlay([(_dds(b"\x11" * 1024), {
            "entry_path": rel, "pamt_dir": pamt_dir, "compression_type": 1,
        })])
        _write(game / pamt_dir / "0.paz", paz)
        _write(game / pamt_dir / "0.pamt", pamt)
    _write(game / "meta" / "0.pathc", _vanilla_pathc())
    (game / "bin64").mkdir()
    deltas = game / "CDMods" / "deltas"
    deltas.mkdir(parents=True)
    db = Database(game / "CDMods" / "cdumm.db")
    db.initialize()
    for rel in ("0012/0.paz", "0012/0.pamt", "0009/0.paz", "0009/0.pamt",
                "0002/0.paz", "0002/0.pamt", "meta/0.pathc"):
        digest, size = hash_file(game / rel)
        db.connection.execute(
            "INSERT INTO snapshots (file_path, file_hash, file_size) "
            "VALUES (?, ?, ?)", (rel, digest, size))
    db.connection.commit()
    return game, db, SnapshotManager(db), deltas


def _pamt_paths(pamt: Path) -> list[str]:
    ents = parse_pamt(str(pamt), paz_dir=str(pamt.parent), full_paths=True)
    return sorted(e.path.replace("\\", "/").lstrip("/") for e in ents)


def _map_entry(pathc: PathcFile, path: str) -> PathcMapEntry | None:
    h = get_path_hash("/" + path)
    if h not in pathc.key_hashes:
        return None
    return pathc.map_entries[pathc.key_hashes.index(h)]


def _assert_registered_at_game_path(pamt_paths: list[str], pathc: PathcFile,
                                    expected: list[str]) -> None:
    assert pamt_paths == sorted(expected)
    for path in expected:
        stripped = path.split("/", 1)[1]
        entry = _map_entry(pathc, path)
        assert entry is not None and entry != _VANILLA_MAP, (
            f"/{path} was not re-registered in meta/0.pathc")
        assert _map_entry(pathc, stripped) is None, (
            f"/{stripped} (root folder stripped) was registered")


# ── detect + convert ────────────────────────────────────────────────


PACKS = {
    # A dropped folder with sidecars (the layout of
    # test_detect_texture_mod_accepts_pure_dds_with_sidecars).
    "ui_with_sidecars": {
        UI_ICON: None,
        "README.txt": "install notes",
        "modinfo.json": json.dumps({"name": "UI Icons"}),
        "preview.png": b"\x89PNG\r\n\x1a\n",
    },
    "ui_two_icons": {UI_ICON: None, UI_ICON_2: None, "readme.txt": "x"},
    "character": {CHAR_SKIN: None},
    "texture": {TEX_ATLAS: None},
    "upper_case_root": {"UI/texture/icon/foo.dds": None},
}


@pytest.mark.parametrize("pack", sorted(PACKS))
def test_single_game_root_folder_is_kept_in_the_path(tmp_path, pack):
    game, db, _snap, _deltas = _make_game(tmp_path)
    db.close()
    mod = tmp_path / "MyPack"
    expected = []
    for rel, body in PACKS[pack].items():
        _write(mod / rel, _dds() if body is None else body)
        if body is None:
            expected.append(rel)

    info = detect_texture_mod(mod)
    assert info is not None
    assert info["dds_root"] == mod

    work = tmp_path / "work"
    assert convert_texture_mod(info, game, work) == work
    pamts = list(work.glob("[0-9][0-9][0-9][0-9]/0.pamt"))
    assert len(pamts) == 1
    pathc = read_pathc(work / "meta" / "0.pathc")
    _assert_registered_at_game_path(
        [p.lower() for p in _pamt_paths(pamts[0])], pathc,
        [p.lower() for p in expected])


@pytest.mark.parametrize("wrapper,rel", [
    # Not a game folder name: a plain wrapper.
    ("AnyName", UI_ICON),
    # Named after the game folder it wraps (ui/ui/... is no vanilla path).
    ("UI", UI_ICON),
    ("character", CHAR_SKIN),
    ("Texture", TEX_ATLAS),
    # Named after a game folder the game never nests the next one in
    # (only texture/ sits inside another game folder).
    ("Texture", UI_ICON),
    ("Sound", CHAR_SKIN),
])
def test_wrapper_folder_around_a_game_root_is_still_collapsed(
        tmp_path, wrapper, rel):
    """MyMod/ui/texture/... keeps working: MyMod is a wrapper, not a game
    folder, so it is stripped and ui/ stays. The same holds for a wrapper
    that only shares a game folder's name, such as UI/ui/texture/..."""
    game, db, _snap, _deltas = _make_game(tmp_path)
    db.close()
    mod = tmp_path / "Pack"
    _write(mod / wrapper / rel, _dds())
    _write(mod / wrapper / "readme.txt", "x")

    info = detect_texture_mod(mod)
    assert info is not None
    assert info["dds_root"] == mod / wrapper
    work = tmp_path / "work"
    assert convert_texture_mod(info, game, work) == work
    pamt = next(work.glob("[0-9][0-9][0-9][0-9]/0.pamt"))
    _assert_registered_at_game_path(
        _pamt_paths(pamt), read_pathc(work / "meta" / "0.pathc"), [rel])


# ── zip extraction ──────────────────────────────────────────────────


def _zip(entries: list[tuple[str, bytes]]) -> zipfile.ZipFile:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, content in entries:
            z.writestr(name, content)
    buf.seek(0)
    return zipfile.ZipFile(buf)


def _files(root: Path) -> list[str]:
    out = []
    for base, _dirs, files in os.walk(root):
        for f in files:
            out.append(os.path.relpath(
                os.path.join(base, f), root).replace("\\", "/"))
    return sorted(out)


@pytest.mark.parametrize("top,stem,rel", [
    ("ui", "ui", "texture/a.dds"),
    ("Character", "character", "texture/a.dds"),
    ("texture", "TEXTURE", "icon/a.dds"),
])
def test_zip_named_after_a_game_root_keeps_that_folder(tmp_path, top, stem, rel):
    z = _zip([(f"{top}/{rel}", b"x"), (f"{top}/readme.txt", b"y")])
    _extractall_collapsing_wrapper(z, str(tmp_path), stem)
    assert _files(tmp_path) == sorted([f"{top}/readme.txt", f"{top}/{rel}"])


@pytest.mark.parametrize("stem,entries,expected", [
    # A script mod: no textures, so Sound/ is a wrapper.
    ("Sound", [("Sound/fix_audio.bat", b"x"), ("Sound/readme.txt", b"y")],
     ["fix_audio.bat", "readme.txt"]),
    # A UI mod whose wrapper is called UI.
    ("UI", [("UI/ui/texture/a.dds", b"x"), ("UI/readme.txt", b"y")],
     ["readme.txt", "ui/texture/a.dds"]),
])
def test_zip_self_named_wrapper_sharing_a_game_folder_name_is_collapsed(
        tmp_path, stem, entries, expected):
    _extractall_collapsing_wrapper(_zip(entries), str(tmp_path), stem)
    assert _files(tmp_path) == expected


def test_script_zip_named_after_a_game_folder_reaches_the_script_route(
        tmp_path, monkeypatch):
    """Sound.zip holding Sound/fix_audio.bat is a wrapper around a script:
    Sound/ must still be collapsed, or the root-level script check never
    sees the .bat and the import fails as an unsupported mod."""
    game, db, snap, deltas = _make_game(tmp_path)
    routed: list[str] = []

    def _fake_import_from_script(script, *_args, **_kwargs):
        routed.append(script.name)
        return ModImportResult(script.stem, mod_type="script")

    monkeypatch.setattr(
        import_handler, "import_from_script", _fake_import_from_script)
    zp = tmp_path / "src" / "Sound.zip"
    zp.parent.mkdir()
    with zipfile.ZipFile(zp, "w") as zf:
        zf.writestr("Sound/fix_audio.bat", "@echo off\r\n")
        zf.writestr("Sound/readme.txt", "x")
    try:
        res = import_from_zip(zp, game, db, snap, deltas)
    finally:
        db.close()
    assert not res.error, res.error
    assert routed == ["fix_audio.bat"]


# ── the import flows ────────────────────────────────────────────────


def _import(kind: str, src: Path, game, db, snap, deltas):
    src.mkdir(parents=True)
    if kind == "zip_self_named_wrapper":
        zp = src / "UIIcons.zip"
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("UIIcons/" + UI_ICON, _dds())
            zf.writestr("UIIcons/readme.txt", "x")
        return import_from_zip(zp, game, db, snap, deltas), [UI_ICON]
    if kind == "zip_bare_ui_root":
        zp = src / "BetterIcons.zip"
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr(UI_ICON, _dds())
            zf.writestr(UI_ICON_2, _dds())
            zf.writestr("readme.txt", "x")
        return import_from_zip(zp, game, db, snap, deltas), [UI_ICON, UI_ICON_2]
    if kind == "zip_named_after_root":
        zp = src / "ui.zip"
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr(UI_ICON, _dds())
            zf.writestr("ui/readme.txt", "x")
        return import_from_zip(zp, game, db, snap, deltas), [UI_ICON]
    if kind == "zip_self_named_ui_wrapper":
        zp = src / "UI.zip"
        with zipfile.ZipFile(zp, "w") as zf:
            zf.writestr("UI/" + UI_ICON, _dds())
            zf.writestr("UI/readme.txt", "x")
        return import_from_zip(zp, game, db, snap, deltas), [UI_ICON]
    if kind == "7z_bare_character_root":
        ap = src / "Skins.7z"
        with py7zr.SevenZipFile(ap, "w") as zf:
            zf.writestr(_dds(), CHAR_SKIN)
        return import_from_7z(ap, game, db, snap, deltas), [CHAR_SKIN]
    if kind == "folder_drop":
        mod = src / "UIIcons"
        _write(mod / UI_ICON, _dds())
        _write(mod / "modinfo.json", json.dumps({"name": "UI Icons"}))
        _write(mod / "README.txt", "x")
        return import_from_folder(mod, game, db, snap, deltas), [UI_ICON]
    if kind == "folder_drop_ui_wrapper":
        mod = src / "BetterUI"
        _write(mod / "UI" / UI_ICON, _dds())
        _write(mod / "readme.txt", "x")
        return import_from_folder(mod, game, db, snap, deltas), [UI_ICON]
    raise AssertionError(kind)


@pytest.mark.parametrize("kind", [
    "zip_self_named_wrapper", "zip_bare_ui_root", "zip_named_after_root",
    "zip_self_named_ui_wrapper", "7z_bare_character_root", "folder_drop",
    "folder_drop_ui_wrapper",
])
def test_texture_import_registers_the_full_game_path(tmp_path, kind):
    game, db, snap, deltas = _make_game(tmp_path)
    try:
        res, expected = _import(kind, tmp_path / "src", game, db, snap, deltas)
        rows = db.connection.execute(
            "SELECT file_path, delta_path, is_new FROM mod_deltas "
            "ORDER BY file_path").fetchall()
    finally:
        db.close()
    assert not res.error, res.error

    pamt_rows = [r for r in rows if r[0].endswith("/0.pamt") and r[2]]
    assert len(pamt_rows) == 1
    overlay = tmp_path / "_overlay" / "0.pamt"
    _write(overlay, Path(pamt_rows[0][1]).read_bytes())

    pathc_deltas = {r[1] for r in rows if r[0] == "meta/0.pathc"}
    assert len(pathc_deltas) == 1
    staged = tmp_path / "_pathc" / "0.pathc"
    _write(staged, apply_delta_from_file(
        (game / "meta" / "0.pathc").read_bytes(), Path(pathc_deltas.pop())))

    _assert_registered_at_game_path(
        _pamt_paths(overlay), read_pathc(staged), expected)
