"""The ASI loader belongs to the player. The fork reads it and never installs, changes or removes it."""
from __future__ import annotations

import _winapi
import ast
import os
import zipfile
from contextlib import contextmanager, nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from cdumm import fork_policy as policy
from cdumm.asi.asi_manager import ASI_LOADER_NAMES, AsiManager
from cdumm.engine import runtime_apply as ra
from cdumm.storage.config import Config
from cdumm.storage.database import Database
from tests.fork.bed import tree_state

NAMES = ("winmm.dll", "version.dll", "dinput8.dll", "dsound.dll")
SETTING = "asi_auto_install_loader"
OWN = b"the player's own loader"


@pytest.fixture
def game(tmp_path):
    """A small game folder with one plugin and no loader."""
    root = tmp_path / "game"
    (root / "bin64").mkdir(parents=True)
    (root / "bin64/CrimsonDesert.exe").write_bytes(b"inert")
    (root / "bin64/CdummRuntime.asi").write_bytes(b"inert runtime plugin")
    (root / "bin64/Other.asi").write_bytes(b"inert plugin")
    return root


@pytest.fixture
def db(tmp_path):
    database = Database(tmp_path / "library.db")
    database.initialize()
    yield database
    database.close()


@pytest.fixture
def refusals():
    """The refusals recorded since the test began, as (message, paths)."""
    start = policy.refusal_checkpoint()
    return lambda: [(r.message, r.paths) for r in policy.blocked_actions(start)]


@pytest.fixture
def no_bundle(monkeypatch):
    """CDUMM's own loader may not even be looked for."""
    found = Mock(side_effect=AssertionError("the packaged loader was looked for"))
    monkeypatch.setattr(ra, "_find_bundled_loader", found)
    return found


@contextmanager
def locked(path):
    """Hold a file as another program does that shares it with nobody."""
    handle = _winapi.CreateFile(str(path), 0x80000000, 0, 0, 3, 128, 0)
    try:
        yield
    finally:
        _winapi.CloseHandle(handle)


# ------------------------------------------------------------------ what a loader is

@pytest.mark.parametrize("names", [*zip(NAMES), ("WINMM.DLL",), ("DInput8.dll",), ("winmm.dll", "version.dll")],
                         ids=" and ".join)
def test_existing_loader(game, no_bundle, refusals, names):
    for name in names:
        (game / "bin64" / name).write_bytes(OWN)
    before = tree_state(game)
    assert AsiManager(game / "bin64").has_loader()
    assert policy.loader_present(game / "bin64")
    for wanted in (True, False):
        actions = ra.ensure_runtime_binaries(game, auto_install_loader=wanted)
        assert (actions["loader"], actions["plugin"]) == ("present", "present")
    assert tree_state(game) == before and not refusals()


def test_loader_names_match_upstream():
    """A name that a later upstream adds needs a decision, not a silent second list."""
    assert policy.LOADER_NAMES == ASI_LOADER_NAMES == set(NAMES)


def _no_folder(game):
    for path in (game / "bin64").iterdir():
        path.unlink()
    (game / "bin64").rmdir()


def _link(game):
    target = game.parent / "elsewhere.dll"
    target.write_bytes(OWN)
    os.symlink(target, game / "bin64/winmm.dll")


def _broken_link(game):
    os.symlink(game.parent / "gone.dll", game / "bin64/winmm.dll")


def _junction(game):
    (game.parent / "elsewhere").mkdir()
    _winapi.CreateJunction(str(game.parent / "elsewhere"), str(game / "bin64/dsound.dll"))


ABSENT = {
    "no folder": _no_folder,
    "empty folder": lambda game: None,
    "folder": lambda game: (game / "bin64/winmm.dll").mkdir(),
    "link": _link,
    "broken link": _broken_link,
    "junction": _junction,
    "other names": lambda game: [(game / "bin64" / name).write_bytes(OWN) for name in (
        "winmm.dll.bak", "winmm.dll.disabled", "d3d11.dll", "xinput1_3.dll", "winmm")],
}


@pytest.mark.parametrize("asked", ["default", "auto", "supplied"])
@pytest.mark.parametrize("state", ABSENT)
def test_missing_loader(game, no_bundle, refusals, state, asked):
    ABSENT[state](game)
    options = {}
    if asked != "default":
        options["auto_install_loader"] = True
    if asked == "supplied":
        options["loader_src"] = game.parent / "supplied.dll"
        options["loader_src"].write_bytes(b"CDUMM's loader")
    before = tree_state(game)
    with pytest.raises(policy.PolicyRefusal, match="Restore your existing ASI loader before applying mods"):
        ra.ensure_runtime_binaries(game, **options)
    assert tree_state(game) == before
    assert not AsiManager(game / "bin64").has_loader()
    assert refusals() == [("CDUMM: Restore your existing ASI loader before applying mods.",
                           (str(game / "bin64"),))]


def test_unreadable_loader(game, no_bundle, refusals):
    """What the player's account can't read, the game can't load either."""
    (game / "bin64/winmm.dll").write_bytes(OWN)
    before = tree_state(game)
    with locked(game / "bin64/winmm.dll"):
        assert not AsiManager(game / "bin64").has_loader()
        with pytest.raises(policy.PolicyRefusal, match="Restore your existing ASI loader"):
            ra.ensure_runtime_binaries(game)
        (game / "bin64/version.dll").write_bytes(OWN)
        assert AsiManager(game / "bin64").has_loader(), "one unreadable file hid the next one"
        (game / "bin64/version.dll").unlink()
    assert tree_state(game) == before and len(refusals()) == 1


def test_loader_gone_after_the_check(game, no_bundle, monkeypatch):
    """The file can vanish between two looks. Even then nothing is installed."""
    monkeypatch.setattr(policy, "loader_present", Mock(side_effect=[True, False, False]), raising=False)
    before = tree_state(game)
    ra.ensure_runtime_binaries(game)
    assert tree_state(game) == before


# ------------------------------------------------------------------ the plugin page

def _page(qtbot):
    from cdumm.gui.pages.asi_page import AsiPluginsPage

    page = AsiPluginsPage()
    qtbot.addWidget(page)
    return page


def _wire(page, game, db):
    """What the window does when the game folder changes."""
    from cdumm.gui.fluent_window import CdummWindow

    CdummWindow._wire_managers(SimpleNamespace(
        _mod_manager=None, _conflict_detector=None, _db=db, _game_dir=game, _snapshot=None,
        _vanilla_dir=None, _deltas_dir=None, asi_plugins_page=page, settings_page=Mock()))


def _direct(page, game, db):
    page._db, page._asi_manager = db, AsiManager(game / "bin64")
    page._install_bundled_loader()
    page.refresh()


def _refresh(page, game, db):
    page._game_dir, page._db, page._asi_manager = game, db, AsiManager(game / "bin64")
    page.refresh()


WAYS = {"set_managers": lambda page, game, db: page.set_managers(game_dir=game, db=db),
        "refresh": _refresh, "wire_managers": _wire, "direct": _direct}


@pytest.mark.parametrize("loader", [None, "winmm.dll", "dsound.dll"])
@pytest.mark.parametrize("setting", [None, "true", "false", "broken"])
@pytest.mark.parametrize("way", WAYS)
def test_refresh_never_installs(qtbot, monkeypatch, game, db, refusals, way, setting, loader):
    from cdumm.i18n import tr

    if loader:
        (game / "bin64" / loader).write_bytes(OWN)
    if setting == "broken":
        monkeypatch.setattr(Config, "get", Mock(side_effect=RuntimeError("no such table: config")))
    elif setting:
        Config(db).set(SETTING, setting)
    before = tree_state(game)
    page = _page(qtbot)
    WAYS[way](page, game, db)
    page.refresh()
    assert tree_state(game) == before
    assert [plugin.name for plugin in page._plugins] == ["CdummRuntime", "Other"]
    assert page._summary_bar._loader_label.text() == tr(
        "asi.loader_installed" if loader else "asi.loader_missing")
    assert not refusals(), "looking at the page is no change to report"


def test_refresh_shows_a_folder_as_missing(qtbot, game, db):
    from cdumm.i18n import tr

    (game / "bin64/winmm.dll").mkdir()
    page = _page(qtbot)
    page.set_managers(game_dir=game, db=db)
    assert page._summary_bar._loader_label.text() == tr("asi.loader_missing")


# ------------------------------------------------------------------ Apply

@pytest.fixture
def bed(tmp_path):
    """The pinned made-up game with one enabled mod in its library."""
    from tests.fork.bed import make_20703_game
    from tests.test_runtime_apply import _add_entr_mod

    made = make_20703_game(tmp_path)
    _add_entr_mod(made.database, made.deltas, "Speed", file_path="0008/0.paz", pamt_dir="0008",
                  entry_path="ui/hud/config.xml", content=b"<config><speed>7</speed></config>\n")
    assert policy.enabled(), "upstream's conftest, imported with its helpers, switched the policy off"
    return made


def _set(bed, value):
    database = Database(bed.database)
    database.initialize()
    if value is not None:
        Config(database).set(SETTING, value)
    database.close()


def _apply(bed):
    from cdumm.engine.apply_engine import ApplyWorker

    worker = ApplyWorker(bed.root, bed.vanilla, bed.database)
    done, errors = [], []
    worker.finished.connect(lambda: done.append(True))
    worker.error_occurred.connect(errors.append)
    worker.run()
    return done, errors


@pytest.mark.parametrize("setting", [None, "true", "false"])
def test_apply_never_asks_for_a_loader(bed, no_bundle, monkeypatch, setting):
    _set(bed, setting)
    asked = []
    real = ra.apply_runtime_entries
    monkeypatch.setattr(ra, "apply_runtime_entries", lambda *args, **options: (
        asked.append(options["auto_install_loader"]), real(*args, **options))[1])
    loader = (bed.bin64 / "winmm.dll").read_bytes()
    done, errors = _apply(bed)
    assert done and not errors, errors
    assert asked == [False]
    assert (bed.bin64 / "winmm.dll").read_bytes() == loader
    assert ra.has_active_manifest(bed.root)


@pytest.mark.parametrize("setting", [None, "true", "false"])
def test_apply_without_a_loader(bed, no_bundle, refusals, setting):
    _set(bed, setting)
    (bed.bin64 / "winmm.dll").unlink()
    (bed.bin64 / "CdummRuntime.asi.tmp").write_bytes(b"left over")     # stays too
    before = tree_state(bed.root)
    done, errors = _apply(bed)
    assert not done and len(errors) == 1
    assert "Restore your existing ASI loader before applying mods." in errors[0]
    assert tree_state(bed.root) == before
    assert not (bed.library / ".apply_fingerprint").exists(), "the next Apply would say up to date"
    assert len(refusals()) == 1


@pytest.mark.parametrize("instead", ["nothing", "folder"])
def test_loader_gone_after_an_apply(bed, no_bundle, refusals, instead):
    """The second Apply may not call the mods up to date: the game can't load them."""
    assert _apply(bed) == ([True], [])
    (bed.bin64 / "winmm.dll").unlink()
    if instead == "folder":
        (bed.bin64 / "winmm.dll").mkdir()
    before = tree_state(bed.root)
    done, errors = _apply(bed)
    assert not done and errors == ["CDUMM: Restore your existing ASI loader before applying mods."]
    assert tree_state(bed.root) == before and len(refusals()) == 1


def test_refused_apply_in_a_real_worker(bed):
    from tests.fork.conftest import WorkerFailure, run_worker

    (bed.bin64 / "winmm.dll").unlink()
    before = tree_state(bed.root)
    with pytest.raises(WorkerFailure) as raised:
        run_worker(bed, "apply", bed.root, bed.vanilla, bed.database, "0")
    final = raised.value.lines[-1]
    assert (raised.value.status, final["type"]) == (1, "error")
    text = "CDUMM: Restore your existing ASI loader before applying mods."
    assert final["msg"] == text, "the player should read it once"
    assert [(record["message"], record["paths"]) for record in final["blocked"]] == [(text, [str(bed.bin64)])]
    assert not [line for line in raised.value.lines if line["type"] == "done"]
    assert tree_state(bed.root) == before


@pytest.mark.parametrize("command", ["apply", "launch-game"])
def test_refused_apply_on_the_command_line(bed, command):
    from tests.fork.test_reports import _child

    (bed.bin64 / "winmm.dll").unlink()
    result = _child(bed.root.parent, f"""
        from cdumm import cli
        cli._is_game_running = cli._is_gui_running = lambda: False
        cli.get_cdmods_root = cli._cdmods_root = lambda *args: Path({str(bed.library)!r})
        cli._attach_console = lambda: None
        sys.argv = ['cdumm', {command!r}, '--game-dir', {str(bed.root)!r}]
        cli.main()
    """)
    told = [line for line in (result.stdout + result.stderr).splitlines() if "Restore your" in line]
    assert result.returncode == 1 and "Apply complete" not in result.stderr
    assert told == [f"CDUMM: Restore your existing ASI loader before applying mods. {bed.bin64}"]


def test_other_errors_stay_on_the_command_line(bed, monkeypatch, capsys):
    """Only a recorded refusal is left to run_cli. Nobody else prints any other error."""
    from cdumm import cli
    from cdumm.engine.apply_engine import ApplyWorker

    monkeypatch.setattr(ApplyWorker, "run", lambda self: self.error_occurred.emit("disk full"))
    assert cli._run_apply_worker(bed.root, bed.vanilla, bed.database) == ["disk full"]
    assert "ERROR: disk full" in capsys.readouterr().err


# ------------------------------------------------------------------ names that are taken

@pytest.fixture
def new_plugin(bed, tmp_path, monkeypatch):
    """The app brings a newer runtime plugin than the one installed."""
    source = tmp_path / "bundled.asi"
    source.write_bytes(b"a newer runtime plugin")
    monkeypatch.setattr(ra, "_find_bundled_runtime_plugin", lambda *, macos=False: source)
    return bed


TARGETS = {"plugin": "CdummRuntime.asi", "manifest": "cdumm/manifest.tsv",
           "served file": "cdumm/files/ui/hud/config.xml"}


def _temp(bed, target):
    path = bed.bin64 / (TARGETS[target] + ".tmp")
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("again", [False, True], ids=["first", "second"])
def test_temp_name_of_the_loader(new_plugin, refusals, target, again):
    """A leftover temporary name may be a second name of the loader. Writing to it would destroy both."""
    bed, loader = new_plugin, new_plugin.bin64 / "winmm.dll"
    if again:
        assert _apply(bed) == ([True], [])
        (bed.bin64 / TARGETS[target]).write_bytes(b"out of date")
    own = loader.read_bytes()
    os.link(loader, _temp(bed, target))
    assert _apply(bed) == ([True], [])
    assert loader.read_bytes() == own and loader.stat().st_nlink == 1
    assert (bed.bin64 / "CdummRuntime.asi").read_bytes() == b"a newer runtime plugin"
    assert not list(bed.bin64.rglob("*.tmp")) and not refusals()
    assert ra.post_apply_issues(bed.root) == []


@pytest.mark.parametrize("target", TARGETS)
@pytest.mark.parametrize("taken", ["folder", "locked"])
def test_temp_name_that_cannot_be_freed(new_plugin, refusals, target, taken):
    """Refused by name, before the plugin or any served file is touched."""
    bed, temp = new_plugin, _temp(new_plugin, target)
    if taken == "folder":
        temp.mkdir()
        (temp / "keep.txt").write_bytes(b"mine")
    else:
        temp.write_bytes(b"in use")
    before = tree_state(bed.root)
    with locked(temp) if taken == "locked" else nullcontext():
        done, errors = _apply(bed)
    assert not done and len(errors) == 1 and temp.name in errors[0]
    assert tree_state(bed.root) == before
    assert refusals() == [(errors[0], (str(temp),))]


@pytest.mark.parametrize("name", ["_write_durable", "_copy_durable"])
def test_only_own_temp_files(game, monkeypatch, refusals, name):
    """Another program can take the name again at the last moment. Its file stays as it is."""
    from cdumm import fork_runtime

    loader, target = game / "bin64/winmm.dll", game / "bin64/CdummRuntime.asi"
    loader.write_bytes(OWN)
    source = game.parent / "source"
    source.write_bytes(b"new")
    call = {"_write_durable": lambda: ra._write_durable(target, b"new"),
            "_copy_durable": lambda: ra._copy_durable(source, target)}[name]
    real = fork_runtime.free_name
    monkeypatch.setattr(fork_runtime, "free_name", lambda path: (real(path), os.link(loader, path)))
    old = target.read_bytes()
    with pytest.raises(policy.PolicyRefusal, match="CdummRuntime.asi.tmp"):
        call()
    assert loader.read_bytes() == OWN and target.read_bytes() == old
    assert loader.samefile(game / "bin64/CdummRuntime.asi.tmp"), "a name that isn't ours was removed"
    assert len(refusals()) == 1


@pytest.mark.parametrize("name", ["_write_durable", "_copy_durable"])
def test_failed_write_leaves_nothing(game, monkeypatch, name):
    target, source = game / "bin64/CdummRuntime.asi", game.parent / "source"
    source.write_bytes(b"new")
    before = tree_state(game)
    monkeypatch.setattr(os, "fsync", Mock(side_effect=OSError("disk full")))
    with pytest.raises(OSError, match="disk full"):
        ra._write_durable(target, b"new") if name == "_write_durable" else ra._copy_durable(source, target)
    assert tree_state(game) == before


@pytest.mark.parametrize("place", ["cdumm", "cdumm/files", "cdumm/files/old", "cdumm/files/ui/hud"])
def test_junction_to_the_loader(new_plugin, refusals, place):
    """The clean-up after an Apply deletes what the mods don't need. Through a link that was bin64 itself."""
    bed, link = new_plugin, new_plugin.bin64 / place
    link.parent.mkdir(parents=True, exist_ok=True)
    _winapi.CreateJunction(str(bed.bin64), str(link))
    before = tree_state(bed.root)
    done, errors = _apply(bed)
    assert (bed.bin64 / "winmm.dll").exists() and (bed.bin64 / "CrimsonDesert.exe").exists()
    assert tree_state(bed.root) == before
    assert not done and len(errors) == 1 and "is a link" in errors[0] and link.name in errors[0]
    assert refusals() == [(errors[0], (str(link),))]


# ------------------------------------------------------------------ Remove, Revert and the settings

@pytest.fixture
def owned(game):
    """A game in which an older CDUMM recorded the loader as its own."""
    import hashlib

    (game / "bin64/winmm.dll").write_bytes(OWN)
    (game / "bin64/CdummRuntime.asi.disabled").write_bytes(b"parked")
    (game / "bin64/Other.asi").unlink()     # nothing else would keep the loader
    (game / "bin64/cdumm").mkdir()
    (game / "bin64/cdumm/runtime.log").write_bytes(b"log")
    (game / "bin64/cdumm" / ra.LOADER_MARKER_NAME).write_text(
        f"winmm.dll\t{hashlib.sha256(OWN).hexdigest()}\n", encoding="utf-8")
    return game


def _settings(qtbot, monkeypatch, game, db):
    """The real page and what it tells the player itself."""
    from cdumm.engine import nxm_handler
    from cdumm.gui.pages import settings_page

    monkeypatch.setattr(nxm_handler, "_is_handler_registered_windows", lambda: False)
    bar = Mock()
    monkeypatch.setattr(settings_page, "InfoBar", bar)
    page = settings_page.SettingsPage()
    qtbot.addWidget(page)
    page.set_managers(db=db, game_dir=game)
    return page, bar


@pytest.mark.parametrize("change", ["remove", "record"])
def test_remove_and_record(owned, refusals, change):
    before = tree_state(owned)
    with pytest.raises(policy.PolicyRefusal, match="CDUMM leaves your ASI loader"):
        if change == "remove":
            ra.remove_runtime_plugin(owned)
        else:
            ra._record_loader_installed(owned, owned / "bin64/winmm.dll")
    assert tree_state(owned) == before and len(refusals()) == 1


def test_remove_button(qtbot, monkeypatch, owned, db, refusals):
    page, bar = _settings(qtbot, monkeypatch, owned, db)
    before = tree_state(owned)
    page._on_remove_runtime_plugin()
    assert tree_state(owned) == before
    assert not bar.mock_calls, "the notice for refusals tells it, once"
    assert [text for text, _ in refusals()] == [
        "CDUMM leaves your ASI loader and the runtime plugin as they are."]


LEFT = "Revert complete! CDUMM left the runtime plugin and your ASI loader as they are."


def test_revert_keeps_them(owned, refusals):
    (owned / "bin64/cdumm/manifest.tsv").write_bytes(b"manifest")
    keep = [owned / "bin64" / name for name in (
        "winmm.dll", "CdummRuntime.asi", "cdumm/" + ra.LOADER_MARKER_NAME)]
    before = [path.read_bytes() for path in keep]
    told = []
    ra.revert_runtime_install(owned, progress=lambda pct, text: told.append(text))
    assert [path.read_bytes() for path in keep] == before
    assert not (owned / "bin64/cdumm/manifest.tsv").exists() and not refusals()
    assert told[-1] == LEFT, "true with and without the files, and no pointer to the hidden card"


@pytest.mark.parametrize("setting", [None, "true", "false"])
def test_switch_inert(qtbot, monkeypatch, game, db, setting):
    if setting:
        Config(db).set(SETTING, setting)
    written = []
    real = Config.set
    monkeypatch.setattr(Config, "set", lambda self, key, value: (written.append(key), real(self, key, value)))
    page, _ = _settings(qtbot, monkeypatch, game, db)

    def shown():
        assert page._asi_loader_card.isHidden() and page._remove_runtime_card.isHidden()
        assert not page._runtime_plugin_card.isHidden()
        assert not page._asi_loader_switch.isChecked() and not page._asi_loader_switch.isEnabled()
        assert Config(db).get(SETTING) == setting

    shown()
    for checked in (True, False, True):
        page._asi_loader_switch.setChecked(checked)
        page._on_asi_loader_toggle_changed(checked)
        assert Config(db).get(SETTING) == setting
    page.refresh()
    shown()
    page.retranslate_ui()
    page.show()
    shown()
    assert SETTING not in written


def test_damaged_loader_setting(qtbot, monkeypatch, game, db):
    """A value nobody needs may not stop the page."""
    db.connection.execute("INSERT INTO config (key, value) VALUES (?, CAST(x'ff' AS TEXT))", (SETTING,))
    db.connection.commit()
    page, _ = _settings(qtbot, monkeypatch, game, db)
    page.refresh()
    assert page._config is not None and not page._asi_loader_switch.isChecked()


def test_texts_name_no_hidden_card(qtbot, monkeypatch, owned, db):
    """What is on screen may not send the player to a card that isn't there."""
    from cdumm import worker_process

    page, _ = _settings(qtbot, monkeypatch, owned, db)
    for _ in range(2):
        text = page._runtime_plugin_card.contentLabel.text()
        assert "Revert to Vanilla" in text and "Remove runtime plugin" not in text
        assert "installed" not in text, "the plugin may not be there"
        page.retranslate_ui()
    (owned / "bin64/cdumm/manifest.tsv").write_bytes(b"manifest")
    lines = []
    monkeypatch.setattr(worker_process, "_emit", lines.append)
    worker_process._run_fix(str(owned), str(owned.parent / "vanilla"), str(db.db_path), "1")
    told = [item["desc"] for item in lines[-1]["results"]]
    assert any("CDUMM left the runtime plugin and your ASI loader as they are." in text for text in told), told
    assert not any("Remove runtime plugin" in text or "installed" in text for text in told), told
    assert (owned / "bin64/winmm.dll").read_bytes() == OWN


# ------------------------------------------------------------------ reports

STATES = {"none": (lambda game: None, False),
          "winmm": (lambda game: (game / "bin64/winmm.dll").write_bytes(OWN), True),
          "dsound": (lambda game: (game / "bin64/dsound.dll").write_bytes(OWN), True),
          "folder": (lambda game: (game / "bin64/winmm.dll").mkdir(), False)}


@pytest.mark.parametrize("state", STATES)
def test_diagnosis(game, db, tmp_path, state):
    from cdumm.engine.mod_diagnostics import diagnose_mod

    prepare, present = STATES[state]
    prepare(game)
    with zipfile.ZipFile(tmp_path / "mod.zip", "w") as archive:
        archive.writestr("New.asi", b"plugin")
    report = diagnose_mod(tmp_path / "mod.zip", game, db.db_path, "")
    assert "New.asi: not yet installed" in report
    assert ("Restore your existing ASI loader." in report) is not present
    assert ("ASI mods won't work without it" in report) is not present
    assert "Install via CDUMM" not in report


@pytest.mark.parametrize("state", STATES)
def test_bug_report(game, db, tmp_path, monkeypatch, state):
    from cdumm.gui import bug_report

    for name in ("_is_admin_windows", "_renderer_diagnostics", "_exe_info"):
        monkeypatch.setattr(bug_report, name, lambda *args: "")
    monkeypatch.setattr(bug_report, "_read_compat_flags", lambda path: [])
    prepare, present = STATES[state]
    prepare(game)
    db.connection.execute("INSERT INTO asi_plugin_state (name) VALUES ('Other')")
    report = bug_report.generate_bug_report(db, game, tmp_path)
    assert ("ASI loader DLL(s): NONE FOUND" in report) is not present
    assert ("Restore your existing ASI loader." in report) is not present
    assert "Install Ultimate ASI Loader" not in report


# ------------------------------------------------------------------ with the write guard installed

def test_page_with_guard(tmp_path):
    """Without the gate the guard would stop the copy, but report it with every refresh."""
    from tests.fork.test_guard import Case, _run

    _run(tmp_path, Case("integration", "loader_page", """
        for _ in range(2):
            page.set_managers(game_dir=G, db=None)
            page.refresh()
        assert page._summary_bar._loader_installed
        assert [plugin.name for plugin in page._plugins] == ['DmmRuntime']
    """, "allow", """
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()):
            from cdumm.gui.pages.asi_page import AsiPluginsPage
        from PySide6.QtWidgets import QApplication
        app = QApplication([])
        page = AsiPluginsPage()
    """))


def test_missing_loader_with_guard(tmp_path):
    """The player reads what to do, not that a folder could not be made."""
    from tests.fork.test_guard import Case, _run

    _run(tmp_path, Case("integration", "loader_missing", """
        try:
            ra.ensure_runtime_binaries(X/'stage', loader_src=X/'src.bin')
        except P.PolicyRefusal as exc:
            assert 'Restore your existing ASI loader' in str(exc), exc
            assert not (X/'stage/bin64').exists()
            raise
    """, "deny", "from cdumm.engine import runtime_apply as ra"))


def test_temp_name_with_guard(tmp_path, monkeypatch):
    """Both together: the write goes through and the loader keeps its bytes."""
    from tests.fork import test_guard as guard

    build = guard._build

    def with_link(root, case):
        watched = build(root, case)
        folder = root / guard._GAME / "bin64"
        os.link(folder / "winmm.dll", folder / "CdummRuntime.asi.tmp")
        return watched

    monkeypatch.setattr(guard, "_build", with_link)
    guard._run(tmp_path, guard.Case("integration", "loader_temp", """
        with P.runtime_writes(G, 'apply'):
            ra.ensure_runtime_binaries(G, plugin_src=X/'src.bin')
        assert plugin.read_bytes() == b'other' and L.read_bytes() == b'loader'
    """, "allow", "from cdumm.engine import runtime_apply as ra",
        changes=("bin64/CdummRuntime.asi", "bin64/CdummRuntime.asi.tmp")))


# ------------------------------------------------------------------ the places in the code

def places(words):
    """Every function of the app that uses one of these names or texts. Vendored and fork files aside."""
    import cdumm

    root = Path(cdumm.__file__).parent
    found = set()

    def walk(node, where):
        for child in ast.iter_child_nodes(node):
            here = where
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                here = f"{where}.{child.name}"
            for field in ("id", "attr", "value", "name"):
                if getattr(child, field, None) in words:
                    found.add(here)
            walk(child, here)

    for path in root.rglob("*.py"):
        name = path.relative_to(root).with_suffix("").as_posix()
        if not name.startswith(("_vendor/", "fork_")):
            walk(ast.parse(path.read_text(encoding="utf-8")), name)
    return found


def test_no_new_way_to_the_loader():
    """A place that a later upstream adds must be looked at before this list grows."""
    assert places({*NAMES, "asi_loader", "LOADER_FILENAME", "ASI_LOADER_NAMES",
                   "_find_bundled_loader", "_install_bundled_loader"}) == {
        # reads and names
        "asi/asi_manager", "asi/asi_manager.AsiManager.has_loader",
        "asi/asi_manager.AsiManager.left_by_single_file", "engine/mod_diagnostics._diagnose_asi",
        "gui/bug_report.generate_bug_report", "engine/runtime_apply",
        "engine/runtime_apply._find_bundled_runtime_plugin",
        # closed above
        "engine/runtime_apply._find_bundled_loader", "engine/runtime_apply.ensure_runtime_binaries",
        "engine/runtime_apply.remove_runtime_plugin", "gui/pages/asi_page.AsiPluginsPage.refresh",
        "gui/pages/asi_page.AsiPluginsPage._install_bundled_loader",
        # imports of plugins, closed with them
        "asi/asi_manager.AsiManager.install", "asi/asi_manager.AsiManager._install_tree",
        "engine/import_handler.gather_loose_loaders"}
