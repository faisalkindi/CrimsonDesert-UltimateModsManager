"""Regression tests for:
1. XML / CSS / HTML partial patches inside Crimson Browser and loose-file mods
   (pure-patch and mixed loose+patch across ZIP, 7z, and folder imports,
   target path normalisation, canonical multi-mod composition, and 2.06+
   runtime-plugin vanilla fallback without CDMods/vanilla/).
2. Mixed-content and multi-variant guards in detect_texture_mod() and direct
   multi-variant loose-file imports (prevents silent dropping of meshes,
   prefabs, physics, XMLs, tables, and sibling sub-mods).
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import py7zr
import pytest

from cdumm.archive.overlay_builder import build_overlay
from cdumm.archive.paz_parse import parse_pamt
from cdumm.engine.crimson_browser_handler import (
    convert_to_paz_mod,
    detect_crimson_browser,
)
from cdumm.engine.css_patch_handler import (
    derive_target_from_patch_path as derive_css_target,
)
from cdumm.engine.css_patch_handler import (
    process_css_patches_for_overlay,
)
from cdumm.engine.html_patch_handler import (
    derive_target_from_patch_path as derive_html_target,
)
from cdumm.engine.html_patch_handler import (
    process_html_patches_for_overlay,
)
from cdumm.engine.import_handler import (
    find_loose_file_variants,
    import_from_7z,
    import_from_folder,
    import_from_zip,
)
from cdumm.engine.snapshot_manager import SnapshotManager, hash_file
from cdumm.engine.texture_mod_handler import detect_texture_mod
from cdumm.engine.xml_patch_handler import (
    derive_target_from_patch_path as derive_xml_target,
)
from cdumm.engine.xml_patch_handler import (
    process_xml_patches_for_overlay,
    strip_paz_dir_prefix,
)
from cdumm.storage.database import Database

# ── Helpers ──────────────────────────────────────────────────────────


_VANILLA_ALPHA_XML = b'<?xml version="1.0" encoding="utf-8"?>\n<Alpha><Val v="1"/></Alpha>\n'
_VANILLA_BETA_XML = b'<Beta><Item Key="1" Val="old"/><Item Key="2" Val="keep"/></Beta>\n'
_VANILLA_MENU_CSS = b".btn { color: red; padding: 4px; }\n"
_VANILLA_MENU_HTML = b'<div id="hud" class="base"><span id="label">Old</span></div>\n'

_XML_PATCH_ADD_ATTR = (
    '<xml-patch>\n'
    '  <set target="//Item[@Key=\'1\']" attr="Val" value="patched" />\n'
    '</xml-patch>\n'
)
_XML_PATCH_SECOND = (
    '<xml-patch>\n'
    '  <set target="//Item[@Key=\'2\']" attr="Val" value="second" />\n'
    '</xml-patch>\n'
)
_CSS_PATCH = ".btn { color: green; }\n"
_HTML_PATCH = '<inner at="#label">New</inner>\n'


def _make_mini_game(tmp_path: Path) -> tuple[Path, Path, Database, SnapshotManager]:
    """Create a minimal synthetic game_dir with real PAZ/PAMT in 0008/ (gamedata)
    and 0012/ (encrypted+LZ4 ui), matching Crimson Desert's real archive layout."""
    game_dir = tmp_path / "game"
    paz_0008 = game_dir / "0008"
    paz_0012 = game_dir / "0012"
    paz_0008.mkdir(parents=True)
    paz_0012.mkdir(parents=True)

    paz8, pamt8, _ = build_overlay(
        [
            (_VANILLA_ALPHA_XML, {
                "entry_path": "gamedata/alpha.xml",
                "pamt_dir": "0008",
                "compression_type": 2,
            }),
            (_VANILLA_BETA_XML, {
                "entry_path": "gamedata/beta.xml",
                "pamt_dir": "0008",
                "compression_type": 2,
            }),
        ],
        game_dir=game_dir,
    )
    (paz_0008 / "0.paz").write_bytes(paz8)
    (paz_0008 / "0.pamt").write_bytes(pamt8)

    paz12, pamt12, _ = build_overlay(
        [
            (_VANILLA_MENU_CSS, {
                "entry_path": "ui/menu.css",
                "pamt_dir": "0012",
                "compression_type": 2,
                "encrypted": True,
            }),
            (_VANILLA_MENU_HTML, {
                "entry_path": "ui/menu.html",
                "pamt_dir": "0012",
                "compression_type": 2,
                "encrypted": True,
            }),
        ],
        game_dir=game_dir,
    )
    (paz_0012 / "0.paz").write_bytes(paz12)
    (paz_0012 / "0.pamt").write_bytes(pamt12)

    deltas_dir = tmp_path / "deltas"
    deltas_dir.mkdir()
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    for rel, path in (
        ("0008/0.paz", paz_0008 / "0.paz"),
        ("0008/0.pamt", paz_0008 / "0.pamt"),
        ("0012/0.paz", paz_0012 / "0.paz"),
        ("0012/0.pamt", paz_0012 / "0.pamt"),
    ):
        digest, size = hash_file(path)
        db.connection.execute(
            "INSERT INTO snapshots (file_path, file_hash, file_size) VALUES (?, ?, ?)",
            (rel, digest, size),
        )
    db.connection.commit()
    snapshot = SnapshotManager(db)
    return game_dir, deltas_dir, db, snapshot


def _pack_zip(src_dir: Path, zip_path: Path) -> Path:
    with zipfile.ZipFile(zip_path, "w") as zf:
        for f in sorted(src_dir.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(src_dir).as_posix())
    return zip_path


def _pack_7z(src_dir: Path, archive_path: Path) -> Path:
    with py7zr.SevenZipFile(archive_path, "w") as zf:
        for f in sorted(src_dir.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(src_dir).as_posix())
    return archive_path


def _write(path: Path, content: str | bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_bytes(content)


def _dummy_dds() -> bytes:
    return b"DDS " + b"\x00" * 124 + b"\x11" * 64


# ── Bug #1: Partial patch target normalisation & overlay composition ─


def test_derive_target_normalises_wrapper_and_files_prefixes(tmp_path: Path):
    root = tmp_path / "extract"
    p_xml = root / "MyMod" / "files" / "0008" / "gamedata" / "beta.xml.patch"
    p_css_files = root / "files" / "ui" / "menu.css.patch"
    p_css_plain = root / "ui" / "menu.css.patch"
    p_html_num = root / "Wrapper" / "0008" / "ui" / "menu.html.merge"
    for p in (p_xml, p_css_files, p_css_plain, p_html_num):
        _write(p, "")

    assert derive_xml_target(p_xml, root) == "0008/gamedata/beta.xml"
    assert derive_css_target(p_css_files, root) == "ui/menu.css"
    assert derive_css_target(p_css_plain, root) == "ui/menu.css"
    assert derive_html_target(p_html_num, root) == "0008/ui/menu.html"


def test_strip_paz_dir_prefix_preserves_unnumbered_dirs():
    assert strip_paz_dir_prefix("0008/gamedata/beta.xml") == "gamedata/beta.xml"
    assert strip_paz_dir_prefix("Wrapper/files/0008/gamedata/beta.xml") == "gamedata/beta.xml"
    assert strip_paz_dir_prefix("files/ui/menu.css") == "ui/menu.css"
    assert strip_paz_dir_prefix("ui/menu.css") == "ui/menu.css"
    assert strip_paz_dir_prefix("menu.css") == "menu.css"


def test_process_partial_patches_composes_different_path_shapes_without_vanilla_backup(
    tmp_path: Path,
):
    """Two mods patching the same XML with different path shapes
    ('0008/gamedata/beta.xml' vs 'gamedata/beta.xml') must compose onto one
    overlay entry, reading directly from game_dir when CDMods/vanilla/ does
    not exist (2.06+ runtime-plugin layout on Windows and macOS)."""
    game_dir, _deltas, db, _snap = _make_mini_game(tmp_path)
    try:
        p1 = tmp_path / "m1.xml.patch"
        p2 = tmp_path / "m2.xml.patch"
        _write(p1, _XML_PATCH_ADD_ATTR)
        _write(p2, _XML_PATCH_SECOND)

        entries = process_xml_patches_for_overlay(
            [
                {
                    "mod_id": 1,
                    "mod_name": "ModA",
                    "kind": "xml_patch",
                    "delta_path": str(p1),
                    "file_path": "0008/gamedata/beta.xml",
                    "priority": 1,
                },
                {
                    "mod_id": 2,
                    "mod_name": "ModB",
                    "kind": "xml_patch",
                    "delta_path": str(p2),
                    "file_path": "Wrapper/files/0008/gamedata/beta.xml",
                    "priority": 2,
                },
            ],
            game_dir,
        )
        assert len(entries) == 1, f"expected 1 composed entry, got {len(entries)}"
        body, meta = entries[0]
        assert meta["pamt_dir"] == "0008"
        assert meta["entry_path"].lower() == "gamedata/beta.xml"
        assert b'Val="patched"' in body
        assert b'Val="second"' in body

        # CSS and HTML also resolve cleanly without CDMods/vanilla/
        pc = tmp_path / "c.css.patch"
        ph = tmp_path / "h.html.patch"
        _write(pc, _CSS_PATCH)
        _write(ph, _HTML_PATCH)

        css_entries = process_css_patches_for_overlay(
            [{
                "mod_id": 3,
                "mod_name": "CssMod",
                "kind": "css_patch",
                "delta_path": str(pc),
                "file_path": "ui/menu.css",
                "priority": 1,
            }],
            game_dir,
        )
        assert len(css_entries) == 1
        assert b"color: green" in css_entries[0][0]
        assert b"padding: 4px" in css_entries[0][0]

        html_entries = process_html_patches_for_overlay(
            [{
                "mod_id": 4,
                "mod_name": "HtmlMod",
                "kind": "html_patch",
                "delta_path": str(ph),
                "file_path": "0012/ui/menu.html",
                "priority": 1,
            }],
            game_dir,
        )
        assert len(html_entries) == 1
        assert b">New<" in html_entries[0][0]
    finally:
        db.close()


def test_resolve_falls_back_when_vanilla_dir_has_pamt_without_paz(tmp_path: Path):
    """A partial CDMods/vanilla/0008/0.pamt without a backing 0.paz must fall
    back to game_dir rather than crashing with FileNotFoundError."""
    game_dir, _deltas, db, _snap = _make_mini_game(tmp_path)
    try:
        partial_vanilla = game_dir / "CDMods" / "vanilla" / "0008"
        partial_vanilla.mkdir(parents=True)
        (partial_vanilla / "0.pamt").write_bytes(
            (game_dir / "0008" / "0.pamt").read_bytes()
        )
        p1 = tmp_path / "m1.xml.patch"
        _write(p1, _XML_PATCH_ADD_ATTR)

        entries = process_xml_patches_for_overlay(
            [{
                "mod_id": 1,
                "mod_name": "ModA",
                "kind": "xml_patch",
                "delta_path": str(p1),
                "file_path": "0008/gamedata/beta.xml",
                "priority": 1,
            }],
            game_dir,
        )
        assert len(entries) == 1
        assert b'Val="patched"' in entries[0][0]
    finally:
        db.close()


# ── Bug #1: CB converter skips partial patches; never packs dead *.patch ─


def test_cb_convert_skips_partial_patches_and_only_packs_real_assets(tmp_path: Path):
    game_dir, _deltas, db, _snap = _make_mini_game(tmp_path)
    try:
        mod_dir = tmp_path / "MixedCb"
        _write(
            mod_dir / "manifest.json",
            json.dumps({
                "format": "crimson_browser_mod_v1",
                "id": "Mixed CB Mod",
                "files_dir": "files",
            }),
        )
        _write(
            mod_dir / "files" / "0008" / "gamedata" / "alpha.xml",
            b'<?xml version="1.0" encoding="utf-8"?>\n<Alpha><Val v="99"/></Alpha>\n',
        )
        _write(
            mod_dir / "files" / "0008" / "gamedata" / "beta.xml.patch",
            _XML_PATCH_ADD_ATTR,
        )
        _write(
            mod_dir / "files" / "0008" / "ui" / "menu.css.patch",
            _CSS_PATCH,
        )
        _write(
            mod_dir / "files" / "0008" / "ui" / "menu.html.patch",
            _HTML_PATCH,
        )
        # Content-sniffed <xml-patch> with bare .xml extension
        _write(
            mod_dir / "files" / "0008" / "gamedata" / "sniffed.xml",
            _XML_PATCH_SECOND,
        )

        manifest = detect_crimson_browser(mod_dir)
        assert manifest is not None
        work = tmp_path / "cb_work"
        out = convert_to_paz_mod(manifest, game_dir, work)
        assert out is not None

        # Only 0008/0.paz + 0.pamt (for alpha.xml); NO 0036/ new-file overlay
        # containing dead .patch files!
        paz_dirs = sorted(d.name for d in out.iterdir() if d.is_dir() and d.name.isdigit())
        assert paz_dirs == ["0008"], f"unexpected overlay dirs packed: {paz_dirs}"
        entries = parse_pamt(str(out / "0008" / "0.pamt"), paz_dir=str(out / "0008"), full_paths=True)
        entry_paths = {e.path.lower() for e in entries}
        assert not any(p.endswith((".patch", ".merge")) for p in entry_paths), (
            f"partial patch was packed literally into PAZ: {entry_paths}"
        )
    finally:
        db.close()


def test_cb_convert_returns_none_for_patch_only_mod(tmp_path: Path):
    game_dir, _deltas, db, _snap = _make_mini_game(tmp_path)
    try:
        mod_dir = tmp_path / "PatchOnlyCb"
        _write(
            mod_dir / "manifest.json",
            json.dumps({
                "format": "crimson_browser_mod_v1",
                "id": "Patch Only CB",
                "files_dir": "files",
            }),
        )
        _write(
            mod_dir / "files" / "0008" / "gamedata" / "beta.xml.patch",
            _XML_PATCH_ADD_ATTR,
        )
        manifest = detect_crimson_browser(mod_dir)
        assert manifest is not None
        assert convert_to_paz_mod(manifest, game_dir, tmp_path / "work") is None
    finally:
        db.close()


# ── Bug #1: All 6 CB/LFM branches (zip, 7z, folder × CB, LFM) ───────


@pytest.mark.parametrize("shape", ["zip", "7z", "folder"])
@pytest.mark.parametrize("kind_layout", ["cb_patch_only", "lfm_patch_only", "cb_mixed", "lfm_mixed"])
def test_cb_and_lfm_partial_patches_import_across_all_shapes(
    tmp_path: Path, shape: str, kind_layout: str,
):
    game_dir, deltas_dir, db, snapshot = _make_mini_game(tmp_path)
    try:
        mod_src = tmp_path / f"src_{kind_layout}"
        if kind_layout.startswith("cb_"):
            _write(
                mod_src / "manifest.json",
                json.dumps({
                    "format": "crimson_browser_mod_v1",
                    "id": f"My {kind_layout}",
                    "files_dir": "files",
                }),
            )
            patch_root = mod_src / "files" / "0008"
        else:
            _write(
                mod_src / "mod.json",
                json.dumps({
                    "modinfo": {
                        "title": f"My {kind_layout}",
                        "author": "Tester",
                        "version": "1.2",
                    }
                }),
            )
            patch_root = mod_src / "files" / "0008"

        _write(patch_root / "gamedata" / "beta.xml.patch", _XML_PATCH_ADD_ATTR)
        _write(mod_src / "files" / "0012" / "ui" / "menu.css.patch", _CSS_PATCH)
        _write(mod_src / "files" / "0012" / "ui" / "menu.html.patch", _HTML_PATCH)

        if kind_layout.endswith("_mixed"):
            _write(
                patch_root / "gamedata" / "alpha.xml",
                b'<?xml version="1.0" encoding="utf-8"?>\n<Alpha><Val v="42"/></Alpha>\n',
            )

        if shape == "zip":
            arc = _pack_zip(mod_src, tmp_path / f"{kind_layout}.zip")
            res = import_from_zip(arc, game_dir, db, snapshot, deltas_dir)
        elif shape == "7z":
            arc = _pack_7z(mod_src, tmp_path / f"{kind_layout}.7z")
            res = import_from_7z(arc, game_dir, db, snapshot, deltas_dir)
        else:
            res = import_from_folder(mod_src, game_dir, db, snapshot, deltas_dir)

        assert res.error is None, f"{shape}/{kind_layout} failed: {res.error}"
        assert res.mod_id is not None

        rows = db.connection.execute(
            "SELECT kind, file_path, delta_path FROM mod_deltas WHERE mod_id = ?",
            (res.mod_id,),
        ).fetchall()
        by_kind = {(r[0], r[1]): r[2] for r in rows}

        assert ("xml_patch", "0008/gamedata/beta.xml") in by_kind, f"missing xml_patch: {rows}"
        assert ("css_patch", "0012/ui/menu.css") in by_kind, f"missing css_patch: {rows}"
        assert ("html_patch", "0012/ui/menu.html") in by_kind, f"missing html_patch: {rows}"
        for dp in by_kind.values():
            assert Path(dp).exists(), f"delta file missing: {dp}"

        # No dead overlay PAZ (0036+) should ever have been created for the patch files
        paz_files = [r[1] for r in rows if r[1].endswith(".paz")]
        assert not any(p.startswith("0036/") for p in paz_files), (
            f"partial patches leaked into overlay PAZ: {rows}"
        )

        if kind_layout.endswith("_mixed"):
            # The real loose replacement alpha.xml must ALSO be imported on the same mod_id
            assert any(r[1].startswith("0008/") and r[0] not in ("xml_patch", "css_patch", "html_patch") for r in rows), (
                f"mixed mod missing alpha.xml PAZ/ENTR delta: {rows}"
            )

        # Verify end-to-end XML patch application against game_dir produces the patched XML
        xml_items = [
            {
                "mod_id": res.mod_id,
                "mod_name": res.name,
                "kind": "xml_patch",
                "delta_path": by_kind[("xml_patch", "0008/gamedata/beta.xml")],
                "file_path": "0008/gamedata/beta.xml",
                "priority": 1,
            }
        ]
        xml_out = process_xml_patches_for_overlay(xml_items, game_dir)
        assert len(xml_out) == 1
        assert b'Val="patched"' in xml_out[0][0]
    finally:
        db.close()


def test_patch_only_lfm_reimport_reuses_existing_mod_id(tmp_path: Path):
    """Re-importing a patch-only LFM mod with existing_mod_id must replace
    its deltas in place instead of inserting a duplicate mod row."""
    game_dir, deltas_dir, db, snapshot = _make_mini_game(tmp_path)
    try:
        mod_src = tmp_path / "PatchOnlyReimport"
        _write(mod_src / "mod.json", json.dumps({"modinfo": {"title": "Patch Mod", "version": "1.0"}}))
        _write(mod_src / "files" / "0008" / "gamedata" / "beta.xml.patch", _XML_PATCH_ADD_ATTR)

        first = import_from_folder(mod_src, game_dir, db, snapshot, deltas_dir)
        assert first.error is None and first.mod_id is not None
        old_delta = db.connection.execute(
            "SELECT delta_path FROM mod_deltas WHERE mod_id = ?",
            (first.mod_id,),
        ).fetchone()[0]

        _write(mod_src / "mod.json", json.dumps({"modinfo": {"title": "Patch Mod", "version": "2.0"}}))
        _write(mod_src / "files" / "0008" / "gamedata" / "beta.xml.patch", _XML_PATCH_SECOND)

        again = import_from_folder(
            mod_src, game_dir, db, snapshot, deltas_dir,
            existing_mod_id=first.mod_id,
        )
        assert again.error is None
        assert again.mod_id == first.mod_id

        mod_count = db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()[0]
        assert mod_count == 1
        ver = db.connection.execute(
            "SELECT version FROM mods WHERE id = ?", (first.mod_id,)
        ).fetchone()[0]
        assert ver == "2.0"
        delta_rows = db.connection.execute(
            "SELECT delta_path FROM mod_deltas WHERE mod_id = ?", (first.mod_id,)
        ).fetchall()
        assert len(delta_rows) == 1
        assert b'value="second"' in Path(delta_rows[0][0]).read_bytes()
        if delta_rows[0][0] != old_delta:
            assert not Path(old_delta).exists()
    finally:
        db.close()


# ── Bug #2: detect_texture_mod mixed-content & multi-variant guards ──


def test_detect_texture_mod_accepts_pure_dds_with_sidecars(tmp_path: Path):
    mod = tmp_path / "PureTexMod"
    _write(mod / "ui" / "texture" / "icon" / "a.dds", _dummy_dds())
    _write(mod / "ui" / "texture" / "icon" / "B.DDS", _dummy_dds())
    _write(mod / "README.txt", "install notes")
    _write(mod / "LICENSE", "MIT")
    _write(mod / "preview.png", b"\x89PNG\r\n\x1a\n")
    _write(mod / "modinfo.json", json.dumps({"name": "Pure Tex"}))
    _write(mod / ".DS_Store", b"\x00")

    info = detect_texture_mod(mod)
    assert info is not None
    assert info["dds_count"] == 2


@pytest.mark.parametrize(
    "extra_rel,extra_content",
    [
        ("character/model/hair.pac", b"PACDATA"),
        ("character/modelproperty/hair.pac_xml", b"<pac/>"),
        ("character/bin__/prefab/armor.prefab", b"PREFAB"),
        ("character/bin__/meshphysics/hair.hkx", b"HKX"),
        ("character/bin__/partprefabtable.pappt", b"PAPPT"),
        ("character/descriptors/cond.xml", b"<root/>"),
        ("character/descriptors/pbdconfig.xml.patch", _XML_PATCH_ADD_ATTR),
        ("ui/menu.css.patch", _CSS_PATCH),
        ("ui/menu.html.patch", _HTML_PATCH),
        ("gamedata/table.staticinfobody", b"\x00" * 16),
        ("gamedata/iteminfo.pabgb", b"\x00" * 16),
        ("sound/voice.wem", b"RIFF"),
        ("ui/style.css", b"body{}"),
        ("armor_icons.field.json", '{"format": 3, "target": "iteminfo.pabgb", "intents": []}'),
        ("install.bat", "echo hi"),
    ],
)
def test_detect_texture_mod_declines_mixed_game_content(
    tmp_path: Path, extra_rel: str, extra_content: str | bytes,
):
    mod = tmp_path / "MixedMod"
    _write(mod / "ui" / "texture" / "icon" / "a.dds", _dummy_dds())
    _write(mod / extra_rel, extra_content)

    assert detect_texture_mod(mod) is None, (
        f"detect_texture_mod hijacked mixed archive containing {extra_rel}"
    )


def test_detect_texture_mod_declines_multi_variant_dds_bundle(tmp_path: Path):
    bundle = tmp_path / "SkinVariants"
    _write(bundle / "[01] Light" / "files" / "0009" / "character" / "texture" / "skin.dds", _dummy_dds())
    _write(bundle / "[02] Dark" / "files" / "0009" / "character" / "texture" / "skin.dds", _dummy_dds())

    assert detect_texture_mod(bundle) is None


# ── Bug #2: Real-archive multi-variant mirrors (3029, 4662, 3318) ────


def _build_3029_layout(root: Path) -> Path:
    """Mirror Nexus 3029 (Female Armor Module): 2 sibling mod.json folders,
    451 .dds + 31 .prefab + 2 .xml + .pappt + .staticinfo{header,body}."""
    _write(root / "Female Armor Module" / "mod.json", json.dumps({"modinfo": {"title": "Female Armor Module"}}))
    _write(root / "Female Armor Module" / "0009" / "character" / "descriptors" / "cond.xml", "<root/>")
    _write(root / "Female Armor Module" / "0009" / "character" / "bin__" / "prefab" / "a.prefab", b"PREFAB")
    _write(root / "Female Armor Module" / "0009" / "character" / "bin__" / "partprefabtable.pappt", b"PAPPT")
    _write(root / "Female Armor Module" / "0012" / "ui" / "texture" / "icon" / "i1.dds", _dummy_dds())
    _write(root / "Female Armor Module Dyes" / "mod.json", json.dumps({"modinfo": {"title": "Female Armor Module Dyes"}}))
    _write(root / "Female Armor Module Dyes" / "0008" / "gamedata" / "dyes.staticinfoheader", b"\x00" * 16)
    _write(root / "Female Armor Module Dyes" / "0008" / "gamedata" / "dyes.staticinfobody", b"\x00" * 16)
    return root


def _build_4662_layout(root: Path) -> Path:
    """Mirror Nexus 4662 (Vanilla Hair Physics): [01] Original + [02] Full Bang,
    each with files/0009/ containing .pac, .hkx, .prefab, .xml, .xml.patch, .dds."""
    _write(root / "modinfo.json", json.dumps({"name": "Vanilla Hair Physics"}))
    for var in ("[01] Original", "[02] Full Bang"):
        base = root / var / "files" / "0009" / "character"
        _write(base / "model" / "hair.pac", b"PACDATA")
        _write(base / "bin__" / "meshphysics" / "hair.hkx", b"HKXDATA")
        _write(base / "bin__" / "prefab" / "hair.prefab", b"PREFAB")
        _write(base / "descriptors" / "pbd" / "pbdconfig.xml.patch", _XML_PATCH_ADD_ATTR)
        _write(base / "texture" / "undercoat.dds", _dummy_dds())
    return root


def _build_3318_layout(root: Path) -> Path:
    """Mirror Nexus 3318 (Venus Body Damiane): top-level mod.json wrapping
    Venus Body/[01] Human Body/mod.json + [02] Elf Body/mod.json."""
    _write(root / "mod.json", json.dumps({"modinfo": {"title": "Venus Body for Damiane"}}))
    for var, title in (("[01] Human Body", "Venus Body | Human"), ("[02] Elf Body", "Venus Body | Elf")):
        vdir = root / "Venus Body" / var
        _write(vdir / "mod.json", json.dumps({"modinfo": {"title": title}}))
        _write(vdir / "files" / "0009" / "character" / "model" / "body.pac", b"PAC")
        _write(vdir / "files" / "0009" / "character" / "descriptors" / "partshrinkdesc.xml.patch", _XML_PATCH_ADD_ATTR)
    return root


@pytest.mark.parametrize("shape", ["zip", "7z", "folder"])
@pytest.mark.parametrize("layout_name,builder,expected_ids", [
    ("3029", _build_3029_layout, ["Female Armor Module", "Female Armor Module Dyes"]),
    ("4662", _build_4662_layout, ["[01] Original", "[02] Full Bang"]),
    ("3318", _build_3318_layout, ["Venus Body | Human", "Venus Body | Elf"]),
])
def test_multi_variant_loose_archives_never_hijacked_by_texture_handler(
    tmp_path: Path, shape: str, layout_name: str, builder, expected_ids: list[str],
):
    game_dir, deltas_dir, db, snapshot = _make_mini_game(tmp_path)
    try:
        src = builder(tmp_path / f"src_{layout_name}")

        # Picker detector finds every variant cleanly
        variants = find_loose_file_variants(src)
        assert sorted(v["id"] for v in variants) == sorted(expected_ids)

        # Texture detector refuses it
        assert detect_texture_mod(src) is None

        # Direct import refuses to silently drop files and names the variants
        if shape == "zip":
            arc = _pack_zip(src, tmp_path / f"{layout_name}.zip")
            res = import_from_zip(arc, game_dir, db, snapshot, deltas_dir)
        elif shape == "7z":
            arc = _pack_7z(src, tmp_path / f"{layout_name}.7z")
            res = import_from_7z(arc, game_dir, db, snapshot, deltas_dir)
        else:
            res = import_from_folder(src, game_dir, db, snapshot, deltas_dir)

        assert res.error is not None, (
            f"{shape}/{layout_name} must not silently succeed with dropped files"
        )
        assert res.mod_id is None
        for vid in expected_ids:
            assert vid in res.error, f"error should mention {vid!r}: {res.error}"
        # Zero partial mod rows created in DB
        assert db.connection.execute("SELECT COUNT(*) FROM mods").fetchone()[0] == 0
    finally:
        db.close()


def test_apply_worker_file_deltas_and_reverts_exclude_partial_patch_kinds(tmp_path: Path):
    """Phase 1's _get_file_deltas and _get_files_to_revert must skip partial
    patch kinds (handled by Phase 1a-xml/css/html) so Apply never emits
    spurious 'Game file not found' warnings or treats patch text as binary deltas."""
    from cdumm.engine.apply_engine import ApplyWorker

    game_dir, deltas_dir, db, snapshot = _make_mini_game(tmp_path)
    try:
        mod_src = tmp_path / "PatchOnly"
        _write(mod_src / "mod.json", json.dumps({"modinfo": {"title": "PatchOnly"}}))
        _write(mod_src / "files" / "0008" / "gamedata" / "beta.xml.patch", _XML_PATCH_ADD_ATTR)
        _write(mod_src / "files" / "0012" / "ui" / "menu.css.patch", _CSS_PATCH)
        _write(mod_src / "files" / "0012" / "ui" / "menu.html.patch", _HTML_PATCH)

        res = import_from_folder(mod_src, game_dir, db, snapshot, deltas_dir)
        assert res.error is None and res.mod_id is not None

        w = ApplyWorker.__new__(ApplyWorker)
        w._db = db

        # Disabled -> _get_files_to_revert must NOT include partial-patch target paths
        assert w._get_files_to_revert(set()) == []

        # Enabled -> _get_file_deltas must NOT include partial-patch target paths
        db.connection.execute("UPDATE mods SET enabled = 1 WHERE id = ?", (res.mod_id,))
        db.connection.commit()
        assert w._get_file_deltas() == {}
    finally:
        db.close()
