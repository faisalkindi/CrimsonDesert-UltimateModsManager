"""Follow-ups from the maintainer's reviews of #522 and #523 (AgentKush).

Each test fails on master 91e60b4 and passes with the fix.
"""
from __future__ import annotations

import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

# ── #522: the zip extractor matches zipfile.extractall ──────────────────


def _zip(tmp_path: Path, members: dict[str, bytes]) -> Path:
    p = tmp_path / "m.zip"
    with zipfile.ZipFile(p, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return p


def test_leading_slash_member_extracts_inside_dest(tmp_path):
    from cdumm.engine.safe_extract import safe_extract_zip

    with zipfile.ZipFile(_zip(tmp_path, {"/Mod/a.json": b"A"})) as zf:
        safe_extract_zip(zf, tmp_path / "out")
    assert (tmp_path / "out" / "Mod" / "a.json").read_bytes() == b"A"


@pytest.mark.skipif(os.name != "nt", reason="stdlib name cleanup is Windows-only")
def test_windows_illegal_names_match_extractall(tmp_path):
    from cdumm.engine.safe_extract import safe_extract_zip

    members = {"Mod/Part: 2.json": b"P", "Mod/what?.txt": b"Q", "Mod/trail. ": b"T"}
    z = _zip(tmp_path, members)
    with zipfile.ZipFile(z) as zf:
        zf.extractall(tmp_path / "std")
    with zipfile.ZipFile(z) as zf:
        safe_extract_zip(zf, tmp_path / "ours")
    std = sorted(p.relative_to(tmp_path / "std").as_posix()
                 for p in (tmp_path / "std").rglob("*") if p.is_file())
    ours = sorted(p.relative_to(tmp_path / "ours").as_posix()
                  for p in (tmp_path / "ours").rglob("*") if p.is_file())
    assert ours == std == ["Mod/Part_ 2.json", "Mod/trail", "Mod/what_.txt"]
    assert (tmp_path / "ours" / "Mod" / "Part_ 2.json").read_bytes() == b"P"


def test_traversal_still_skipped_after_normalising(tmp_path):
    from cdumm.engine.safe_extract import safe_extract_zip

    with zipfile.ZipFile(_zip(tmp_path, {"/../x.txt": b"X", "ok.txt": b"O"})) as zf:
        safe_extract_zip(zf, tmp_path / "out")
    assert not (tmp_path / "x.txt").exists()
    assert (tmp_path / "out" / "ok.txt").read_bytes() == b"O"


# ── #522: the GUI lock ──────────────────────────────────────────────────


@pytest.mark.skipif(sys.platform != "win32", reason="byte lock blocks reads on Windows only")
def test_cli_sees_running_gui_when_lock_file_is_unreadable(tmp_path):
    from cdumm import cli, main

    acquired, _ = main.try_acquire_gui_lock(tmp_path)
    assert acquired
    try:
        assert cli._is_gui_running(tmp_path) is True
    finally:
        main.release_gui_lock()


def test_release_gui_lock_works_from_a_second_module_copy(tmp_path):
    """The exe runs main.py as __main__; another import of cdumm.main has
    _lock_fh None. Release must still reach the real handle."""
    from cdumm import _gui_lock_handle, main

    acquired, _ = main.try_acquire_gui_lock(tmp_path)
    assert acquired
    fh = main._lock_fh
    main._lock_fh = None  # what the second copy sees
    main.release_gui_lock()
    assert fh.closed
    assert _gui_lock_handle.fh is None
    acquired_again, _ = main.try_acquire_gui_lock(tmp_path)
    assert acquired_again
    main.release_gui_lock()


# ── #523: texture packs with harmless extras ────────────────────────────


@pytest.mark.parametrize("extra", ["source.psd", "alpha.tga", "work.xcf",
                                   "info.nfo", "readme.html", "preview.mp4"])
def test_texture_pack_with_author_extras_is_still_a_texture_mod(tmp_path, extra):
    from cdumm.engine.texture_mod_handler import detect_texture_mod

    mod = tmp_path / "Tex"
    (mod / "ui" / "texture").mkdir(parents=True)
    (mod / "ui" / "texture" / "a.dds").write_bytes(b"DDS " + b"\x00" * 124)
    (mod / extra).write_bytes(b"<html>readme</html>" if extra.endswith("html") else b"x")
    assert detect_texture_mod(mod) is not None


# ── #523: no patch registration after a failed import ───────────────────


def test_partial_patches_not_registered_after_failed_import(tmp_path, monkeypatch):
    from cdumm.engine import import_handler
    from cdumm.engine.import_handler import (
        ModImportResult,
        _register_partial_patches_into_result,
    )

    calls = []
    monkeypatch.setattr(import_handler, "_register_xml_patches",
                        lambda *a, **k: calls.append(a) or [])

    root = tmp_path / "mod"
    (root / "ui").mkdir(parents=True)
    (root / "ui" / "menu.css.patch").write_text(".a{}", encoding="utf-8")
    result = ModImportResult("M")
    result.mod_id = 7
    result.error = "Failed to process 0012/0.paz: boom"

    class _NoDb:
        def __getattr__(self, name):
            raise AssertionError("database touched after a failed import")

    out = _register_partial_patches_into_result(
        root, result, "M", None, _NoDb(), tmp_path / "deltas")
    assert out is result and out.error
    assert calls == []
    assert not (tmp_path / "deltas").exists()


# ── #523: patches_dir byte patches kept when files/ has only partial patches ──


def test_cb_patches_dir_kept_when_files_hold_only_partial_patches(tmp_path, monkeypatch):
    from cdumm.engine import json_patch_handler
    from cdumm.engine.crimson_browser_handler import convert_to_paz_mod

    base = tmp_path / "mod"
    (base / "files" / "ui").mkdir(parents=True)
    (base / "files" / "ui" / "menu.css.patch").write_text(".a{}", encoding="utf-8")
    (base / "patches").mkdir()
    (base / "patches" / "p.json").write_text(
        json.dumps({"patches": [{"game_file": "x", "changes": []}]}), encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir()

    def fake_convert(patch_data, game_dir, work_dir, config=None, made=None):
        (work_dir / "0008").mkdir(exist_ok=True)
        (work_dir / "0008" / "0.paz").write_bytes(b"PAZ")
        made.writes += 1
        return True

    monkeypatch.setattr(json_patch_handler, "convert_json_patch_to_paz", fake_convert)
    game = tmp_path / "game"
    game.mkdir()
    manifest = {"_base_dir": base, "files_dir": "files", "patches_dir": "patches"}
    assert convert_to_paz_mod(manifest, game, work) == work


# ── #523: the game_dir fallback never picks CDUMM's own patched copy ────


def test_patch_target_prefers_game_copy_over_overlay_copy(tmp_path, monkeypatch):
    from cdumm.archive.paz_parse import PazEntry
    from cdumm.engine import json_patch_handler
    from cdumm.engine.xml_patch_handler import resolve_pamt_entry_for_patch

    game = tmp_path / "game"
    for d in ("0012", "0037"):
        (game / d).mkdir(parents=True)
        (game / d / "0.paz").write_bytes(b"x")

    def entry(d):
        return PazEntry(path="ui/menu.css", paz_file=str(game / d / "0.paz"),
                        offset=0, comp_size=1, orig_size=1, flags=0, paz_index=0)

    vanilla_copy, overlay_copy = entry("0012"), entry("0037")
    monkeypatch.setattr(json_patch_handler, "_find_pamt_entry",
                        lambda f, root: overlay_copy)  # live index is last-wins
    monkeypatch.setattr(json_patch_handler, "_find_pamt_entries",
                        lambda f, root: [overlay_copy, vanilla_copy])
    got = resolve_pamt_entry_for_patch("ui/menu.css", tmp_path / "no_vanilla", game)
    assert got is vanilla_copy


# ── #523: a main mod with Optional/A and Optional/B keeps its base files ─


def test_main_mod_with_optional_sub_mods_keeps_root(tmp_path):
    from cdumm.engine.import_handler import _find_loose_file_candidates

    root = tmp_path / "Main"
    (root / "gamedata").mkdir(parents=True)
    (root / "gamedata" / "base.pabgb").write_bytes(b"B")
    (root / "mod.json").write_text(json.dumps({"modinfo": {"title": "Main"}}), encoding="utf-8")
    for v in ("A", "B"):
        sub = root / "Optional" / v
        (sub / "gamedata").mkdir(parents=True)
        (sub / "gamedata" / f"{v}.pabgb").write_bytes(b"V")
        (sub / "mod.json").write_text(json.dumps({"modinfo": {"title": v}}), encoding="utf-8")

    cands = _find_loose_file_candidates(root, max_depth=5)
    assert any(Path(c["_base_dir"]) == root for c in cands)
