"""A ReShade preset .ini or preset pack dropped on the main window goes to
the preset pack installer, not the import worker (which refused it as an
unknown format) and not the ASI installer.

Works in tmp_path only; the window is a SimpleNamespace stand-in.
"""
from __future__ import annotations

import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

import cdumm.gui.fluent_window as fw
from cdumm.engine.import_handler import detect_format

PRESET = "Techniques=Bloom@Bloom.fx\n[Bloom.fx]\nThreshold=0.5\n"


class _ReachedWorker(Exception):
    """Raised by the first call past the pre-import gates."""


def _preset_ini(tmp_path: Path) -> Path:
    p = tmp_path / "drops" / "Cinematic.ini"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(PRESET, encoding="utf-8")
    return p


def _pack_zip(tmp_path: Path) -> Path:
    z = tmp_path / "drops" / "Visual Redux.zip"
    z.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("Visual Redux/Visual Redux.ini", PRESET)
        zf.writestr("Visual Redux/reshade-shaders/Shaders/Bloom.fx", "//")
        zf.writestr("Visual Redux/reshade-shaders/Textures/lut.png", "PNG")
    return z


def _single_drop_route(tmp_path: Path, drop: Path) -> str:
    def _past_gate():
        raise _ReachedWorker

    packs: list[Path] = []
    asis: list[Path] = []
    win = SimpleNamespace(
        _active_worker=None,
        _game_dir=tmp_path / "game",
        _snapshot=SimpleNamespace(has_snapshot=_past_gate),
        _mod_manager=None,
        _process_next_import=lambda: None,
        _install_asi_mod=lambda p, mgr=None: asis.append(p),
        _install_reshade_pack=lambda p: packs.append(p),
    )
    try:
        fw.CdummWindow._import_with_prechecks(win, drop)
    except _ReachedWorker:
        assert packs == [] and asis == []
        return "worker"
    if packs:
        assert packs == [drop] and asis == []
        return "reshade_pack"
    assert asis == [drop]
    return "asi_only"


def test_dropped_preset_ini_was_unknown_to_the_worker(tmp_path) -> None:
    # The worker has no handler for a preset .ini; this is why it needs
    # routing before the worker.
    assert detect_format(_preset_ini(tmp_path)) == "unknown"


def test_single_drop_of_preset_ini_goes_to_pack_installer(tmp_path) -> None:
    assert _single_drop_route(tmp_path, _preset_ini(tmp_path)) == "reshade_pack"


def test_single_drop_of_pack_archive_goes_to_pack_installer(tmp_path) -> None:
    assert _single_drop_route(tmp_path, _pack_zip(tmp_path)) == "reshade_pack"


def test_plain_config_ini_is_not_routed_to_the_pack_installer(tmp_path) -> None:
    other = tmp_path / "drops" / "Settings.ini"
    other.parent.mkdir(parents=True)
    other.write_text("[General]\nEnabled=1\n", encoding="utf-8")
    assert _single_drop_route(tmp_path, other) == "worker"


def test_batch_drop_installs_packs_and_sends_the_rest_on(
        tmp_path, monkeypatch) -> None:
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    ini = _preset_ini(tmp_path)
    pack = _pack_zip(tmp_path)
    other = tmp_path / "drops" / "mod.json"
    other.write_text("{}", encoding="utf-8")
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    packs: list[Path] = []

    def _launch(_text):
        raise _ReachedWorker(list(win._batch_paths))

    win = SimpleNamespace(
        _active_worker=None,
        _mod_manager=None,
        _game_dir=game,
        _store_asi_version=lambda *_a: None,
        _warn_asi_build_specific=lambda: None,
        _refresh_all=lambda: None,
        _make_state_tooltip=_launch,
        _install_reshade_pack=lambda p: packs.append(p),
    )
    with pytest.raises(_ReachedWorker) as hit:
        fw.CdummWindow._launch_batch_import(win, [ini, pack, other])

    assert packs == [ini, pack]
    assert hit.value.args[0] == [other]


# ---- The ReShade page lists and removes installed packs --------------------

def test_reshade_page_installs_lists_and_removes_a_pack(
        qtbot, tmp_path, monkeypatch) -> None:
    import sqlite3

    from qfluentwidgets import BodyLabel

    from cdumm.engine import reshade_pack as rp
    from cdumm.gui.pages import reshade_page as page_mod
    from cdumm.i18n import load as load_translations

    load_translations("en")
    game = tmp_path / "game"
    bin64 = game / "bin64"
    bin64.mkdir(parents=True)
    (bin64 / "dxgi.dll").write_bytes(b"MZ fake reshade")
    db = SimpleNamespace(connection=sqlite3.connect(":memory:"))
    db.connection.execute(
        "CREATE TABLE config (key TEXT PRIMARY KEY, value TEXT)")
    shown: list[tuple[str, str]] = []

    page = page_mod.ReshadePage()
    qtbot.addWidget(page)
    page._db = db
    page._game_dir = game
    monkeypatch.setattr(page, "_show_infobar_success",
                        lambda t, b: shown.append(("ok", b)))
    monkeypatch.setattr(page, "_show_infobar_error",
                        lambda t, b: shown.append(("error", b)))

    assert page.install_pack(_pack_zip(tmp_path)) is True
    assert (bin64 / "Visual Redux.ini").is_file()
    assert (bin64 / "reshade-shaders" / "Shaders" / "Bloom.fx").is_file()
    texts = [w.text() for w in page.findChildren(BodyLabel)]
    assert "Visual Redux" in texts

    monkeypatch.setattr(page_mod, "_run_modal", lambda _box: True)
    page._on_remove_pack_clicked("Visual Redux")
    assert not (bin64 / "Visual Redux.ini").exists()
    assert not (bin64 / "reshade-shaders").exists()
    assert rp.installed_packs(rp.load_registry(db)) == {}
    assert shown[-1][0] == "ok"
