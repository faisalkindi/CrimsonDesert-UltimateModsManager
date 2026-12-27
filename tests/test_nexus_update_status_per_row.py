"""Nexus update results are keyed by local row, not by Nexus page.

One Nexus page can host several files that are separate local mods
(page 208 hosts Better Subtitles and No Letterbox). check_mod_updates
worked out each row's status correctly, but every status carried only
the page id, and the window collapsed them with ``{u.mod_id: u}``, so
the row that came later in the SELECT won:

- current mod later: the other mod's update was hidden (both cards
  green, Update All hidden);
- outdated mod later: the current mod's card turned red with the other
  mod's successor file, and Update / Update All downloaded that file
  and imported it over the current mod, with no prompt.

The window tests drive the real update check (real worker thread, real
check_mod_updates, real _apply_nexus_update_colors), a real ModsPage
built from a tmp database, the real Update All path, the real import
pre-checks, and the real post-import pill clears. Only the Nexus HTTP
calls are stubbed, the download is recorded instead of made, the
import subprocess is a stand-in that reports the row it wrote, and a
variant pack's in-process import is a stand-in that writes its row.
Nothing outside tmp_path is read or written.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import pytest

PAGE = 208
A_OLD, A_NEW, B_FILE = 5001, 5101, 5002
A_NAME, B_NAME = "Better Subtitles", "No Letterbox"


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _page_208_files(mod_id, api_key):
    """/mods/208/files.json: A's old file (archived), A's successor, B's
    file, and the author's 5001 -> 5101 file_updates link."""
    from cdumm.engine.nexus_api import NexusFileInfo, NexusFileUpdate
    assert mod_id == PAGE
    files = [
        NexusFileInfo(file_id=A_NEW, name=A_NAME, version="1.1",
                      uploaded_timestamp=1_800_000_000,
                      file_name="Better Subtitles-208-1-1-1800000000.zip",
                      category_id=1),
        NexusFileInfo(file_id=B_FILE, name=B_NAME, version="1.0",
                      uploaded_timestamp=1_700_000_100,
                      file_name="No Letterbox-208-1-0-1700000100.zip",
                      category_id=1),
        NexusFileInfo(file_id=A_OLD, name=A_NAME, version="1.0",
                      uploaded_timestamp=1_700_000_000,
                      file_name="Better Subtitles-208-1-0-1700000000.zip",
                      category_id=4),
    ]
    updates = [NexusFileUpdate(old_file_id=A_OLD, new_file_id=A_NEW,
                               uploaded_timestamp=1_800_000_000)]
    return files, updates


@pytest.fixture
def nexus_stubs(monkeypatch):
    from cdumm.engine import nexus_api

    def _no_network(*a, **k):
        raise AssertionError("network access attempted")

    monkeypatch.setattr(nexus_api, "_api_request", _no_network)
    monkeypatch.setattr(nexus_api, "get_recently_updated",
                        lambda api_key, period="1w": {PAGE: 1_800_000_000})
    monkeypatch.setattr(nexus_api, "get_mod_files", _page_208_files)
    import webbrowser
    monkeypatch.setattr(webbrowser, "open", lambda *a, **k: True)
    import qfluentwidgets
    monkeypatch.setattr(qfluentwidgets.MessageBox, "exec", lambda self: 1)


def _add_rows(db, rows):
    from cdumm.storage.config import Config
    Config(db).set("nexus_api_key", "dummy-test-key")
    for rid, name, ver, fid in rows:
        db.connection.execute(
            "INSERT INTO mods (id, name, mod_type, enabled, priority, "
            "version, nexus_mod_id, nexus_real_file_id, "
            "nexus_last_checked_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (rid, name, "paz", 1, rid, ver, PAGE, fid, 0))
    db.connection.commit()


def _window(db):
    """A QWidget carrying CdummWindow's own update-check, Update All
    and post-import methods, unmodified; only the download is
    recorded."""
    from PySide6.QtWidgets import QWidget

    from cdumm.gui.fluent_window import CdummWindow as W

    class _Win(QWidget):
        _run_nexus_update_check = W._run_nexus_update_check
        _apply_nexus_update_colors = W._apply_nexus_update_colors
        update_all_mods = W.update_all_mods
        _update_all_tick = W._update_all_tick
        _update_all_busy = W._update_all_busy
        _handle_direct_update = W._handle_direct_update
        _launch_import_worker = W._launch_import_worker
        _store_nexus_metadata_on_row = W._store_nexus_metadata_on_row
        _get_drop_version = staticmethod(W._get_drop_version)
        _import_with_prechecks = W._import_with_prechecks
        _find_existing_mod = W._find_existing_mod

        def __init__(self, db):
            super().__init__()
            self._db = db
            self._nexus_rate_limited_until = 0
            self._nexus_auth_banner = None
            self._nexus_auth_banner_shown = False
            self._active_worker = None
            self._snapshot = SimpleNamespace(has_snapshot=lambda: True)
            self.nxm_calls = []

        def _handle_nxm_url(self, url, intended_mod_id=None):
            self.nxm_calls.append((url, intended_mod_id))

        def _make_state_tooltip(self, text):
            return SimpleNamespace(setContent=lambda *a: None,
                                   setState=lambda *a: None)

        def _sync_db(self):
            pass

        def _refresh_all(self):
            self.paz_mods_page.refresh()

        def _log_activity(self, *a, **k):
            pass

        def _process_next_import(self):
            pass

    return _Win(db)


def _build(db, tmp_path, rows):
    from cdumm.engine.mod_manager import ModManager
    from cdumm.gui.pages.mods_page import ModsPage
    _add_rows(db, rows)
    win = _window(db)
    page = ModsPage(parent=win)
    win.paz_mods_page = page
    game_dir = tmp_path / "game"
    game_dir.mkdir()
    win._game_dir = game_dir
    win._deltas_dir = tmp_path / "deltas"
    win._cdmods_dir = tmp_path / "CDMods"
    win._mod_manager = ModManager(db, win._deltas_dir)
    page.set_managers(win._mod_manager, None, db, game_dir=game_dir)
    return win, page


def _run_update_check(win, qapp):
    """Run the real background check and let its queued slot fire (it
    stores a new dict)."""
    before = getattr(win, "_nexus_updates", None)
    win._run_nexus_update_check()
    deadline = time.time() + 30
    while time.time() < deadline:
        qapp.processEvents()
        if getattr(win, "_nexus_updates", None) is not before:
            return
        time.sleep(0.02)
    raise AssertionError("update check never reached the GUI")


def _card(page, row_id):
    return next(c for c in page._mod_cards if c.mod_id == row_id)


def _red(card):
    return (bool(getattr(card, "_has_update", False)),
            int(getattr(card, "_latest_file_id", 0) or 0))


# ── check_mod_updates ──────────────────────────────────────────────


def test_each_status_names_the_row_it_was_worked_out_for(nexus_stubs):
    """Two PAZ rows and an ASI plugin on one page get three statuses
    with one page id, and each names its own row."""
    from cdumm.engine.nexus_api import (
        asi_update_key,
        check_mod_updates,
        mod_update_key,
    )
    mods = [
        {"id": 1, "name": A_NAME, "version": "1.0", "nexus_mod_id": PAGE,
         "nexus_real_file_id": A_OLD, "nexus_last_checked_at": 0},
        {"id": 2, "name": B_NAME, "version": "1.0", "nexus_mod_id": PAGE,
         "nexus_real_file_id": B_FILE, "nexus_last_checked_at": 0},
        {"id": None, "name": "NoLetterbox", "version": "1.0",
         "nexus_mod_id": PAGE, "nexus_real_file_id": B_FILE,
         "nexus_last_checked_at": 0},
    ]
    updates, _, _, _ = check_mod_updates(mods, "key")
    assert [u.mod_id for u in updates] == [PAGE, PAGE, PAGE]
    by_key = {u.local_key: u for u in updates}
    assert set(by_key) == {mod_update_key(1), mod_update_key(2),
                           asi_update_key("NoLetterbox")}
    assert (by_key[mod_update_key(1)].has_update,
            by_key[mod_update_key(1)].latest_file_id) == (True, A_NEW)
    assert (by_key[mod_update_key(2)].has_update,
            by_key[mod_update_key(2)].latest_file_id) == (False, B_FILE)


# ── window + ModsPage ──────────────────────────────────────────────


def test_a_current_sibling_no_longer_hides_an_update(db, tmp_path, qapp,
                                                     nexus_stubs):
    """A (row 1) has a successor, B (row 2) is current. Before the fix
    B's status replaced A's: both cards green, Update All hidden."""
    win, page = _build(db, tmp_path, [(1, A_NAME, "1.0", A_OLD),
                                      (2, B_NAME, "1.0", B_FILE)])
    _run_update_check(win, qapp)

    assert _red(_card(page, 1)) == (True, A_NEW)
    assert _red(_card(page, 2))[0] is False
    assert not page._update_all_btn.isHidden()
    assert page._update_all_btn.text().endswith("(1)")


def test_update_all_no_longer_downloads_a_siblings_file_into_a_current_mod(
        db, tmp_path, qapp, nexus_stubs):
    """B (row 1) is current, A (row 2) has a successor. Before the fix
    A's status replaced B's: B's card went red with A's successor
    5101, Update All counted 2, and queued 5101 for row 1 (B) as well
    as row 2 (A). Only A may be updated, with its own successor."""
    win, page = _build(db, tmp_path, [(1, B_NAME, "1.0", B_FILE),
                                      (2, A_NAME, "1.0", A_OLD)])
    _run_update_check(win, qapp)

    assert _red(_card(page, 1))[0] is False
    assert _red(_card(page, 2)) == (True, A_NEW)

    page._on_update_all_clicked()
    while getattr(win, "_update_all_queue", None):
        win._update_all_tick()
    win._update_all_timer.stop()
    win._update_all_active = False

    assert win.nxm_calls == [
        (f"nxm://crimsondesert/mods/{PAGE}/files/{A_NEW}", 2)]


# ── ASI page ───────────────────────────────────────────────────────


def test_asi_card_reads_its_own_plugins_entry(db, monkeypatch):
    """A plugin and a PAZ mod from one page: the plugin is current, the
    PAZ mod is outdated. The plugin's card must read its own entry
    (green, not counted), not the page's."""
    from cdumm.engine.nexus_api import (
        ModUpdateStatus,
        asi_update_key,
        mod_update_key,
    )
    from cdumm.gui.pages import asi_page
    monkeypatch.setattr(asi_page, "IS_MACOS", False)
    monkeypatch.setattr(asi_page, "IS_LINUX", False)
    db.connection.execute(
        "INSERT INTO asi_plugin_state (name, nexus_mod_id) VALUES (?, ?)",
        ("NoLetterbox", PAGE))
    db.connection.commit()

    def _status(key, has_update, file_id):
        return ModUpdateStatus(
            mod_id=PAGE, local_name=str(key[1]), local_version="1.0",
            latest_version="1.1" if has_update else "1.0",
            has_update=has_update, mod_url="u", latest_file_id=file_id,
            local_key=key)

    updates = {
        mod_update_key(2): _status(mod_update_key(2), True, A_NEW),
        asi_update_key("NoLetterbox"): _status(
            asi_update_key("NoLetterbox"), False, B_FILE),
    }
    painted = []
    card = SimpleNamespace(
        plugin_name="NoLetterbox",
        _checkbox=SimpleNamespace(isChecked=lambda: True),
        set_update_available=lambda has, *a, **k: painted.append(has),
        fill_missing_version=lambda v: None)
    stats = []
    page = SimpleNamespace(
        _db=db, _cards=[card],
        _summary_bar=SimpleNamespace(
            update_stats=lambda *a, **k: stats.append(k["outdated"])))
    page._update_stats = lambda: asi_page.AsiPluginsPage._update_stats(page)

    asi_page.AsiPluginsPage.set_nexus_updates(page, updates)

    assert painted == [False]
    assert stats == [0]


# ── post-update pill clears ────────────────────────────────────────


def _two_red_entries(first_key, second_key):
    from cdumm.engine.nexus_api import ModUpdateStatus
    return {
        k: ModUpdateStatus(
            mod_id=PAGE, local_name=str(k[1]), local_version="1.0",
            latest_version="1.1", has_update=True, mod_url="u",
            latest_file_id=fid, local_key=k)
        for k, fid in ((first_key, A_NEW), (second_key, 5102))
    }


def test_paz_post_update_clear_leaves_the_sibling_red(db, tmp_path):
    """Updating row 1 must clear row 1's red pill only. Row 2 shares
    the page but has its own pending update."""
    from cdumm.engine.nexus_api import mod_update_key
    from cdumm.gui.fluent_window import CdummWindow
    _add_rows(db, [(1, A_NAME, "1.1", A_NEW), (2, B_NAME, "1.0", B_FILE)])
    repainted = []
    win = SimpleNamespace(
        _db=db, _nexus_real_file_id_map={}, _nexus_nxm_mod_id_map={},
        _nexus_updates=_two_red_entries(mod_update_key(1),
                                        mod_update_key(2)),
        paz_mods_page=SimpleNamespace(set_nexus_updates=repainted.append))

    CdummWindow._store_nexus_metadata_on_row(
        win, 1, tmp_path / "Better Subtitles-208-1-1-1800000000.zip")

    assert win._nexus_updates[mod_update_key(1)].has_update is False
    assert win._nexus_updates[mod_update_key(2)].has_update is True
    assert repainted


def test_asi_post_install_clear_leaves_a_paz_sibling_red(db, tmp_path):
    """Installing plugin Alpha from page 500 clears Alpha's pill only,
    not a PAZ mod's from the same page."""
    from cdumm.engine.nexus_api import asi_update_key, mod_update_key
    from cdumm.gui.fluent_window import CdummWindow
    game = tmp_path / "game"
    (game / "bin64").mkdir(parents=True)
    (game / "bin64" / "Alpha.asi").write_bytes(b"x")
    win = SimpleNamespace(
        _db=db, _game_dir=game,
        _get_drop_version=CdummWindow._get_drop_version,
        _nexus_real_file_id_map={}, _nexus_nxm_mod_id_map={},
        _nexus_updates=_two_red_entries(asi_update_key("Alpha"),
                                        mod_update_key(7)))

    CdummWindow._store_asi_version(
        win, tmp_path / "dl" / "Alpha Pack-500-1-1-1775958271.zip",
        ["Alpha.asi"])

    assert win._nexus_updates[asi_update_key("Alpha")].has_update is False
    assert win._nexus_updates[mod_update_key(7)].has_update is True


# ── updates through the "Update Mod?" prompt ───────────────────────
#
# A download with no prebound row (dropped by hand, or downloaded
# from the website) that matches an installed mod by name goes through
# the "Update Mod?" prompt: the old row is parked, the new version is
# imported as a NEW row, and the old row is removed once the import
# succeeds. The old row's status has to follow it to the new row, and
# only to the row that replaced it.

A_ZIP = "Better Subtitles-208-1-1-1800000000.zip"


class _Signal:
    def __init__(self):
        self.slots = []

    def connect(self, slot):
        self.slots.append(slot)

    def disconnect(self, slot):
        self.slots.remove(slot)

    def emit(self, *args):
        for slot in list(self.slots):
            slot(*args)


class _ImportProcess:
    """Stands in for the import worker's QProcess: nothing is spawned,
    and the test delivers the worker's stdout and exit."""
    CrashExit = 1

    def __init__(self, parent=None):
        self.readyReadStandardOutput = _Signal()
        self.readyReadStandardError = _Signal()
        self.finished = _Signal()
        self.errorOccurred = _Signal()
        self.stdout = b""

    def setCreateProcessArgumentsModifier(self, modifier):
        pass

    def start(self, exe, args):
        pass

    def processId(self):
        return 0

    def state(self):
        return 0

    def kill(self):
        pass

    def deleteLater(self):
        pass

    def readAllStandardOutput(self):
        data, self.stdout = self.stdout, b""
        return SimpleNamespace(data=lambda: data)

    def readAllStandardError(self):
        return SimpleNamespace(data=lambda: b"")


@pytest.fixture
def import_process(monkeypatch):
    """Swap the import worker's QProcess for _ImportProcess and silence
    the InfoBars; returns the processes launched."""
    import PySide6.QtCore

    from cdumm.gui import fluent_window
    launched = []

    class _Proc(_ImportProcess):
        def __init__(self, parent=None):
            super().__init__(parent)
            launched.append(self)

    monkeypatch.setattr(PySide6.QtCore, "QProcess", _Proc)
    monkeypatch.setattr(fluent_window, "worker_command",
                        lambda args: ("cdumm-worker", list(args)))
    quiet = lambda *a, **k: None
    monkeypatch.setattr(fluent_window, "InfoBar", SimpleNamespace(
        success=quiet, warning=quiet, error=quiet, info=quiet))
    return launched


@pytest.fixture
def systemp(monkeypatch, tmp_path):
    """Point the system temp folder, where the pre-checks extract an
    archive, into the test."""
    import tempfile
    root = tmp_path / "systemp"
    root.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(root))
    return root


def _drop_archive(win, tmp_path, file_name):
    """Drop a real archive through the pre-checks. It holds only a
    readme, so no picker fires and the pre-checks launch the import
    worker."""
    import zipfile
    drop = tmp_path / "dl" / file_name
    drop.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(drop, "w") as zf:
        zf.writestr("readme.txt", "new version")
    win._import_with_prechecks(drop)
    return drop


def _finish_import(proc, db, row_id, name):
    """The worker INSERTs ``row_id`` for the drop, reports it, and
    exits."""
    db.connection.execute(
        "INSERT INTO mods (id, name, mod_type, enabled, priority) "
        "VALUES (?, ?, 'paz', 1, ?)", (row_id, name, row_id))
    db.connection.commit()
    proc.stdout = (json.dumps(
        {"type": "done", "name": name, "mod_id": row_id}) + "\n").encode()
    proc.readyReadStandardOutput.emit()
    proc.finished.emit(0, 0)


@pytest.fixture
def variant_pack(monkeypatch, tmp_path, systemp):
    """Drop a folder through the real pre-checks and have it take the
    archive-wide alternatives branch, which imports it in-process with
    import_multi_variant (no worker) and then calls
    _store_nexus_metadata_on_row. Only the alternatives scan and the
    variant import are stand-ins, for this drop only: the scan reports
    one option, and the import INSERTs the row the real one would
    write. Returns ``drop(win, folder_name, row_id, name, version)``."""
    from cdumm.engine import mutex_json_folder, variant_handler

    option = tmp_path / "pack-src" / "option.json"
    option.parent.mkdir()
    option.write_text("{}", encoding="utf-8")

    def drop(win, folder_name, row_id, name, version):
        pack = tmp_path / "dl" / folder_name
        pack.mkdir(parents=True)
        (pack / "readme.txt").write_text("one option", encoding="utf-8")

        def _import_multi_variant(presets, source, game_dir, mods_dir, db,
                                  **kwargs):
            db.connection.execute(
                "INSERT INTO mods (id, name, mod_type, enabled, priority, "
                "version) VALUES (?, ?, 'paz', 1, ?, ?)",
                (row_id, name, row_id, version))
            db.connection.commit()
            return {"mod_id": row_id, "mod_name": name,
                    "variants": [{"enabled": True}],
                    "info": f"{name}: what Apply will do"}

        with monkeypatch.context() as m:
            m.setattr(mutex_json_folder, "collect_archive_mutex_jsons",
                      lambda scan_dir: [(option, {"patches": []}, "Option")])
            m.setattr(variant_handler, "import_multi_variant",
                      _import_multi_variant)
            win._import_with_prechecks(pack)
        assert win._db.connection.execute(
            "SELECT 1 FROM mods WHERE id = ?", (row_id,)).fetchone()
        return pack

    return drop


def test_update_through_the_prompt_turns_the_new_card_green(
        db, tmp_path, qapp, nexus_stubs, import_process, systemp):
    """Row 1 is red. Its new version is dropped by hand, so it goes
    through "Update Mod?": the importer writes row 9 and the old row
    is removed. Row 9's card must read green straight away, and no red
    entry may be left behind for the removed row."""
    from cdumm.engine.nexus_api import filter_outdated
    win, page = _build(db, tmp_path, [(1, A_NAME, "1.0", A_OLD)])
    _run_update_check(win, qapp)
    assert _red(_card(page, 1)) == (True, A_NEW)

    _drop_archive(win, tmp_path, A_ZIP)
    (proc,) = import_process
    _finish_import(proc, db, 9, A_NAME)

    assert [c.mod_id for c in page._mod_cards] == [9]
    assert getattr(_card(page, 9), "_has_update", None) is False
    assert filter_outdated(win._nexus_updates.values()) == []


def test_a_failed_removal_leaves_the_old_row_its_status(
        db, tmp_path, qapp, nexus_stubs, import_process, systemp,
        monkeypatch):
    """The same update, but removing the old row raises (remove_mod
    deletes its deltas folder before the row, so a file there that
    can't be deleted does this). The old row is still listed, so it
    keeps its own red entry, and the new row gets no entry it didn't
    earn."""
    from cdumm.engine.nexus_api import mod_update_key
    win, page = _build(db, tmp_path, [(1, A_NAME, "1.0", A_OLD)])
    _run_update_check(win, qapp)
    assert _red(_card(page, 1)) == (True, A_NEW)

    def _cannot_remove(mod_id):
        raise PermissionError(f"deltas/{mod_id}: access is denied")

    monkeypatch.setattr(win._mod_manager, "remove_mod", _cannot_remove)
    _drop_archive(win, tmp_path, A_ZIP)
    (proc,) = import_process
    _finish_import(proc, db, 9, A_NAME)

    assert sorted(c.mod_id for c in page._mod_cards) == [1, 9]
    assert _red(_card(page, 1)) == (True, A_NEW)
    assert mod_update_key(9) not in win._nexus_updates


def test_variant_update_through_the_prompt_turns_the_new_card_green(
        db, tmp_path, qapp, nexus_stubs, variant_pack):
    """The same update through a variant pack: the pre-checks ask
    "Update Mod?" for row 1, park it, and import the pack in-process,
    which writes row 9. _store_nexus_metadata_on_row then stores its
    Nexus ids and clears its pill."""
    from cdumm.engine.nexus_api import filter_outdated
    win, page = _build(db, tmp_path, [(1, A_NAME, "1.0", A_OLD)])
    _run_update_check(win, qapp)
    assert _red(_card(page, 1)) == (True, A_NEW)

    variant_pack(win, "Better Subtitles-208-1-1-1800000000", 9, A_NAME, "1.1")

    assert getattr(_card(page, 9), "_has_update", None) is False
    assert filter_outdated(win._nexus_updates.values()) == []


def test_a_variant_import_shows_what_the_importer_says(
        db, tmp_path, qapp, nexus_stubs, variant_pack, monkeypatch):
    """No worker carries the message here (which changes to the game's
    data tables can be applied), so the pre-checks show it themselves."""
    from cdumm.gui import fluent_window
    told = []
    monkeypatch.setattr(fluent_window, "_tell_parts_lost",
                        lambda _win, note: told.append(note))
    win, _page = _build(db, tmp_path, [])
    variant_pack(win, "Quests", 9, "Quests", "1.1")
    assert "Quests: what Apply will do" in told


def test_a_later_variant_import_takes_no_other_rows_status(
        db, tmp_path, qapp, nexus_stubs, variant_pack):
    """Better Subtitles is updated through "Update Mod?" and a variant
    pack, as above. Where that in-process import leaves row 1 parked and
    listed (it doesn't go through the worker's finish, which removes
    it), a later check gives row 1 its own red entry. Then No Letterbox,
    another mod from the same page, is imported from a variant pack with
    no prompt. Its new row must not take any other row's entry: every
    entry stays as the check left it, and the new row's card stays
    grey."""
    from cdumm.engine.nexus_api import mod_update_key
    win, page = _build(db, tmp_path, [(1, A_NAME, "1.0", A_OLD)])
    _run_update_check(win, qapp)
    variant_pack(win, "Better Subtitles-208-1-1-1800000000", 9, A_NAME, "1.1")
    _run_update_check(win, qapp)
    checked = dict(win._nexus_updates)

    variant_pack(win, "No Letterbox-208-1-0-1700000100", 10, B_NAME, "1.0")

    assert mod_update_key(10) not in win._nexus_updates
    assert win._nexus_updates == checked
    assert getattr(_card(page, 10), "_has_update", None) is None


def test_a_later_worker_import_takes_no_parked_rows_status(
        db, tmp_path, qapp, nexus_stubs, variant_pack, import_process):
    """As above, but No Letterbox is dropped as a plain archive, so the
    pre-checks launch the import worker, again with no prompt. Where
    row 1 is still parked when that import finishes, the finish removes
    it (code that predates this test); its status must not go to No
    Letterbox's new row, which no check has looked at."""
    from cdumm.engine.nexus_api import mod_update_key
    win, page = _build(db, tmp_path, [(1, A_NAME, "1.0", A_OLD)])
    _run_update_check(win, qapp)
    variant_pack(win, "Better Subtitles-208-1-1-1800000000", 9, A_NAME, "1.1")
    _run_update_check(win, qapp)

    _drop_archive(win, tmp_path, "No Letterbox-208-1-0-1700000100.zip")
    (proc,) = import_process
    _finish_import(proc, db, 10, B_NAME)

    assert mod_update_key(10) not in win._nexus_updates
    assert getattr(_card(page, 10), "_has_update", None) is None


def test_only_the_replaced_rows_own_entry_moves():
    from cdumm.engine.nexus_api import (
        ModUpdateStatus,
        mod_update_key,
        move_update_status,
    )

    def _status(key, page):
        return ModUpdateStatus(
            mod_id=page, local_name="", local_version="1.0",
            latest_version="1.1", has_update=True, mod_url="u",
            latest_file_id=A_NEW, local_key=key)

    old, new, sibling = mod_update_key(1), mod_update_key(9), mod_update_key(2)
    updates = {old: _status(old, PAGE), sibling: _status(sibling, PAGE)}

    moved = move_update_status(updates, old, new, PAGE)
    assert sorted(moved) == [sibling, new]
    assert moved[new].local_key == new
    assert moved[sibling] is updates[sibling]
    assert old in updates  # the input is not mutated

    # Another page's status says nothing about the imported file.
    assert move_update_status(updates, old, new, 500) == updates
    # A row that already has an entry keeps it.
    taken = {**updates, new: _status(new, PAGE)}
    assert move_update_status(taken, old, new, PAGE) == taken
