"""Switching between the two signed-game routes (#458, PR #519 review, major 1).

With a runtime install on disk, an in-place Apply would edit the archives
while the old manifest keeps serving files over them, and Revert used to undo
only the runtime half. These tests pin the guards: Apply refuses the in-place
route while runtime state exists (and the runtime route while an in-place
journal exists), Settings refuses to turn on a route while the other route's
state exists, and Revert undoes both when both are on record.
"""
from __future__ import annotations

import shutil

import pytest

from cdumm.engine import apply_engine as ae
from cdumm.engine import runtime_apply as ra
from cdumm.storage.config import Config
from cdumm.storage.database import Database

from .test_runtime_apply import (
    _add_json_mod,
    _make_signed_game,
    _run_apply,
    _snapshot_tree,
)


def _set_routes(env: dict, *, runtime: bool, inplace: bool) -> None:
    db = Database(env["db_path"])
    db.initialize()
    Config(db).set(ra.SETTING_KEY, "true" if runtime else "false")
    Config(db).set(ra.INPLACE_SETTING_KEY, "true" if inplace else "false")
    db.close()


def _same_size_xml_mod(env: dict) -> None:
    orig, patched = b"<speed>100</speed>", b"<speed>777</speed>"
    _add_json_mod(env["db_path"], env["deltas"], "speed", {
        "patches": [{"game_file": "ui/config.xml", "changes": [{
            "offset": env["xml_plain"].index(orig),
            "original": orig.hex(), "patched": patched.hex()}]}]})


@pytest.mark.parametrize("state", ["manifest", "files", "pathc"])
def test_inplace_apply_refused_while_runtime_state_exists(tmp_path, state):
    env = _make_signed_game(tmp_path, install_binaries=True)
    _same_size_xml_mod(env)
    pristine = _snapshot_tree(env["game"])
    if state == "manifest":
        ok, errors, _ = _run_apply(env)
        assert ok and not errors
        assert ra.has_active_manifest(env["game"])
    elif state == "files":
        (ra.files_dir(env["game"]) / "ui").mkdir(parents=True)
    else:
        ra.staged_pathc_path(env["game"]).parent.mkdir(parents=True)
        ra.staged_pathc_path(env["game"]).write_bytes(b"x")

    _set_routes(env, runtime=False, inplace=True)
    ok, errors, _ = _run_apply(env)
    assert not ok
    assert errors == [ra.RUNTIME_STATE_CONFLICT_MESSAGE]
    assert _snapshot_tree(env["game"]) == pristine
    assert not (env["cdmods"] / ra.INPLACE_JOURNAL_REL).exists()
    assert ra.has_runtime_state(env["game"])


@pytest.fixture
def ip_game(tmp_path, monkeypatch):
    """test_inplace_install's synthetic signed game, which the in-place
    route can write (the runtime test game's PAMT flags it can't)."""
    from cdumm.engine import inplace_install as ip
    from cdumm.engine import json_patch_handler as jph

    from .test_inplace_install import Game
    monkeypatch.setattr(
        "cdumm.engine.cdmods_paths.read_cdmods_path_pointer", lambda: None)
    monkeypatch.setattr(ip, "_game_running", lambda: False)
    jph._pamt_index_cache.clear()
    game = Game(tmp_path)
    db = game.db()
    game.add_mod(db, "m", {"raw": [game.change("raw", 100, b"ABCD")]})
    db.close()
    return game


def _ip_run(worker_cls, game):
    w = worker_cls(game.dir, game.cdmods / "vanilla", game.db_path)
    fin, errs, prog = [], [], []
    w.finished.connect(lambda: fin.append(True))
    w.error_occurred.connect(errs.append)
    w.progress_updated.connect(lambda p, m: prog.append(m))
    w.run()
    return bool(fin), errs, prog


def _ip_routes(game, *, runtime: bool, inplace: bool) -> None:
    db = Database(game.db_path)
    db.initialize()
    Config(db).set(ra.SETTING_KEY, "true" if runtime else "false")
    Config(db).set(ra.INPLACE_SETTING_KEY, "true" if inplace else "false")
    db.close()


def _fake_runtime_state(game_dir) -> None:
    """What a runtime Apply leaves: manifest.tsv, a staged 0.pathc and a
    served file under bin64/cdumm/."""
    f = ra.files_dir(game_dir) / "gamedata" / "notes.bin"
    f.parent.mkdir(parents=True)
    f.write_bytes(b"served")
    ra.staged_pathc_path(game_dir).write_bytes(b"staged")
    ra.manifest_path(game_dir).write_text(
        "cdumm-runtime-manifest\tv=1\n", encoding="utf-8")


def test_runtime_apply_refused_while_inplace_journal_exists(ip_game):
    ok, errors, _ = _ip_run(ae.ApplyWorker, ip_game)
    assert ok and not errors, errors
    journal = ip_game.cdmods / ra.INPLACE_JOURNAL_REL
    assert journal.exists()
    applied = ip_game.hashes()

    _ip_routes(ip_game, runtime=True, inplace=False)
    ok, errors, _ = _ip_run(ae.ApplyWorker, ip_game)
    assert not ok
    assert errors == [ra.INPLACE_JOURNAL_CONFLICT_MESSAGE]
    assert not ra.has_runtime_state(ip_game.dir)
    assert ip_game.hashes() == applied


def test_revert_undoes_both_routes_when_both_are_on_record(ip_game):
    ok, errors, _ = _ip_run(ae.ApplyWorker, ip_game)
    assert ok and not errors, errors
    journal = ip_game.cdmods / ra.INPLACE_JOURNAL_REL
    assert journal.exists() and ip_game.hashes() != ip_game.pristine
    # The state an older CDUMM left after a route switch.
    _fake_runtime_state(ip_game.dir)

    ok, errors, prog = _ip_run(ae.RevertWorker, ip_game)
    assert ok and not errors, errors
    assert prog[-1] == ae.REVERT_BOTH_MESSAGE
    assert not journal.exists()
    assert not ra.has_runtime_state(ip_game.dir)
    assert {k: v for k, v in ip_game.hashes().items()
            if not k.startswith("bin64/")} == ip_game.pristine


def test_inplace_apply_with_runtime_state_writes_nothing(ip_game):
    _fake_runtime_state(ip_game.dir)
    ok, errors, _ = _ip_run(ae.ApplyWorker, ip_game)
    assert not ok and errors == [ra.RUNTIME_STATE_CONFLICT_MESSAGE]
    assert not (ip_game.cdmods / ra.INPLACE_JOURNAL_REL).exists()
    assert {k: v for k, v in ip_game.hashes().items()
            if not k.startswith("bin64/")} == ip_game.pristine


# ── Settings page ────────────────────────────────────────────────────


@pytest.fixture
def page_env(tmp_path):
    pytest.importorskip("pytestqt")
    from PySide6.QtWidgets import QApplication

    from cdumm.gui.pages.settings_page import SettingsPage
    from cdumm.i18n import load as load_translations

    load_translations("en")
    _app = QApplication.instance() or QApplication([])
    env = _make_signed_game(tmp_path, install_binaries=True)
    _set_routes(env, runtime=False, inplace=False)
    db = Database(env["db_path"])
    db.initialize()
    page = SettingsPage()
    page.set_managers(db=db, game_dir=env["game"])
    yield env, page, Config(db)
    db.close()


def test_settings_refuse_inplace_while_runtime_state_exists(page_env):
    env, page, cfg = page_env
    ra.files_dir(env["game"]).mkdir(parents=True)
    page._inplace_switch.setChecked(True)
    assert page._inplace_switch.isChecked() is False
    assert cfg.get(ra.INPLACE_SETTING_KEY) == "false"

    shutil.rmtree(ra.runtime_dir(env["game"]))
    page._inplace_switch.setChecked(True)
    assert page._inplace_switch.isChecked() is True
    assert cfg.get(ra.INPLACE_SETTING_KEY) == "true"


def test_settings_refuse_runtime_while_inplace_journal_exists(page_env):
    env, page, cfg = page_env
    journal = env["cdmods"] / ra.INPLACE_JOURNAL_REL
    journal.parent.mkdir(parents=True, exist_ok=True)
    journal.write_text("{}", encoding="utf-8")
    page._runtime_plugin_switch.setChecked(True)
    assert page._runtime_plugin_switch.isChecked() is False
    assert cfg.get(ra.SETTING_KEY) == "false"

    journal.unlink()
    page._runtime_plugin_switch.setChecked(True)
    assert page._runtime_plugin_switch.isChecked() is True
    assert cfg.get(ra.SETTING_KEY) == "true"


def test_route_state_messages_are_translated():
    from cdumm.i18n import load as load_translations
    from cdumm.i18n import tr

    load_translations("en")
    for key in ("settings.runtime_plugin_inplace_state_body",
                "settings.inplace_runtime_state_body"):
        assert tr(key) != key and "Revert" in tr(key)
