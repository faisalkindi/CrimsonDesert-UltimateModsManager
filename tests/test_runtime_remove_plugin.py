"""Revert leaves the runtime plugin installed; CDUMM now says so, and Settings
can remove it (#458, PR #519 review, minor h)."""
from __future__ import annotations

import pytest

from cdumm.engine import apply_engine as ae
from cdumm.engine import runtime_apply as ra

from .test_runtime_apply import _add_entr_mod, _make_signed_game, _run_apply


def _game_with_cdumm_binaries(tmp_path, monkeypatch):
    env = _make_signed_game(tmp_path, install_binaries=False)
    loader = tmp_path / "src_winmm.dll"
    plugin = tmp_path / "src_CdummRuntime.asi"
    loader.write_bytes(b"BUNDLED-WINMM")
    plugin.write_bytes(b"BUNDLED-ASI")
    monkeypatch.setattr(ra, "_find_bundled_loader", lambda: loader)
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin",
                        lambda *, macos=False: None if macos else plugin)
    _add_entr_mod(env["db_path"], env["deltas"], "ui", file_path="0008/0.paz",
                  pamt_dir="0008", entry_path="ui/config.xml",
                  content=b"<config><speed>42</speed></config>")
    ok, errors, _ = _run_apply(env)
    assert ok and not errors, errors
    return env


def _revert_progress(env):
    w = ae.RevertWorker(env["game"], env["vanilla"], env["db_path"])
    prog, errs = [], []
    w.progress_updated.connect(lambda p, m: prog.append(m))
    w.error_occurred.connect(errs.append)
    w.run()
    assert not errs, errs
    return prog


def test_revert_says_the_plugin_stays_installed(tmp_path, monkeypatch):
    env = _game_with_cdumm_binaries(tmp_path, monkeypatch)
    prog = _revert_progress(env)
    assert prog[-1] == ra.plugin_left_installed_message(env["game"])
    assert "still installed but does nothing" in prog[-1]
    assert "Remove runtime plugin" in prog[-1]
    assert (env["game"] / "bin64" / ra.PLUGIN_FILENAME).is_file()


def test_remove_refuses_while_a_manifest_is_active(tmp_path, monkeypatch):
    env = _game_with_cdumm_binaries(tmp_path, monkeypatch)
    with pytest.raises(ra.RuntimeApplyRefused) as ei:
        ra.remove_runtime_plugin(env["game"])
    assert str(ei.value) == ra.REMOVE_PLUGIN_ACTIVE_MESSAGE
    assert (env["game"] / "bin64" / ra.PLUGIN_FILENAME).is_file()
    assert ra.has_active_manifest(env["game"])


def test_remove_takes_out_the_plugin_and_cdumms_loader(tmp_path, monkeypatch):
    env = _game_with_cdumm_binaries(tmp_path, monkeypatch)
    _revert_progress(env)
    bin64 = env["game"] / "bin64"
    (bin64 / "cdumm" / "runtime.log").write_text("log", encoding="utf-8")
    rep = ra.remove_runtime_plugin(env["game"])
    assert rep["kept"] == []
    assert not (bin64 / ra.PLUGIN_FILENAME).exists()
    assert not (bin64 / ra.LOADER_FILENAME).exists()
    assert not (bin64 / "cdumm").exists()
    assert sorted(p.name for p in bin64.iterdir()) == ["CrimsonDesert.exe"]
    # Nothing left: a second run removes nothing and says so.
    assert ra.remove_runtime_plugin(env["game"]) == {"removed": [], "kept": []}


@pytest.mark.parametrize("why", ["not_ours", "changed", "other_asi"])
def test_remove_keeps_a_loader_cdumm_shouldnt_remove(tmp_path, monkeypatch, why):
    env = _game_with_cdumm_binaries(tmp_path, monkeypatch)
    _revert_progress(env)
    bin64 = env["game"] / "bin64"
    if why == "not_ours":
        (bin64 / "cdumm" / ra.LOADER_MARKER_NAME).unlink()
    elif why == "changed":
        (bin64 / ra.LOADER_FILENAME).write_bytes(b"SOMEONE ELSE'S LOADER")
    else:
        (bin64 / "scripts").mkdir()
        (bin64 / "scripts" / "OtherMod.asi").write_bytes(b"asi")
    rep = ra.remove_runtime_plugin(env["game"])
    assert not (bin64 / ra.PLUGIN_FILENAME).exists()
    assert (bin64 / ra.LOADER_FILENAME).is_file()
    assert len(rep["kept"]) == 1 and ra.LOADER_FILENAME in rep["kept"][0]
    want = {"not_ours": "no record of installing it", "changed": "changed since",
            "other_asi": "OtherMod.asi"}[why]
    assert want in rep["kept"][0]
    # The marker stays only while the loader is still CDUMM's.
    assert (bin64 / "cdumm" / ra.LOADER_MARKER_NAME).is_file() is (
        why == "other_asi")


def test_loader_kept_for_another_asi_is_removed_once_that_asi_is_gone(
        tmp_path, monkeypatch):
    env = _game_with_cdumm_binaries(tmp_path, monkeypatch)
    _revert_progress(env)
    bin64 = env["game"] / "bin64"
    other = bin64 / "scripts" / "OtherMod.asi"
    other.parent.mkdir()
    other.write_bytes(b"asi")
    first = ra.remove_runtime_plugin(env["game"])
    assert (bin64 / ra.LOADER_FILENAME).is_file()
    assert "OtherMod.asi" in first["kept"][0]
    other.unlink()
    second = ra.remove_runtime_plugin(env["game"])
    assert second["kept"] == []
    assert str(bin64 / ra.LOADER_FILENAME) in second["removed"]
    assert not (bin64 / ra.LOADER_FILENAME).exists()
    assert not (bin64 / "cdumm").exists()


def test_settings_remove_button(tmp_path, monkeypatch):
    pytest.importorskip("pytestqt")
    from PySide6.QtWidgets import QApplication

    from cdumm.gui.pages.settings_page import SettingsPage
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr
    from cdumm.storage.database import Database

    load_translations("en")
    _app = QApplication.instance() or QApplication([])
    env = _game_with_cdumm_binaries(tmp_path, monkeypatch)
    db = Database(env["db_path"])
    db.initialize()
    page = SettingsPage()
    page.set_managers(db=db, game_dir=env["game"])
    assert not page._remove_runtime_card.isHidden()
    asi = env["game"] / "bin64" / ra.PLUGIN_FILENAME
    page._on_remove_runtime_plugin()      # manifest active: refused
    assert asi.is_file()
    _revert_progress(env)
    page._on_remove_runtime_plugin()
    assert not asi.exists()
    db.close()
    assert tr("settings.remove_runtime_plugin_done", count=2) == (
        "Removed 2 runtime plugin file(s).")
