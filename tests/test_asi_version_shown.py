"""The ASI page shows a plugin's version also when only the plugin's own file,
or a zip named like WorldChat-0.3.0.zip, tells it."""
from __future__ import annotations

import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

from cdumm.asi.asi_manager import AsiPlugin
from cdumm.engine import version_detector
from cdumm.gui.fluent_window import CdummWindow
from cdumm.gui.pages.asi_page import AsiCard
from cdumm.storage.database import Database


@pytest.mark.parametrize("text, shown", (
    ("0.3.0", "0.3.0"), ("1.2.3.4", "1.2.3.4"), ("1.0.0.0", "1.0.0"),
    ("1, 2, 0, 0", "1.2.0"), ("v2.1 (x64)", "2.1"), ("7", "7"),
    ("0.0.0.0", ""), ("dev", ""), ("", ""), (None, ""),
))
def test_the_files_version_is_written_as_people_write_it(
        monkeypatch, text, shown):
    monkeypatch.setattr(version_detector, "read_exe_file_version",
                        lambda _p: text)
    assert version_detector.read_plugin_version(Path("x.asi")) == shown


@pytest.mark.skipif(sys.platform != "win32", reason="Windows reads it")
def test_it_is_read_from_a_real_file(tmp_path):
    assert version_detector.read_plugin_version(
        Path(os.environ["SYSTEMROOT"]) / "System32" / "version.dll")
    plain = tmp_path / "Plain.asi"
    plain.write_bytes(b"MZ")
    assert version_detector.read_plugin_version(plain) == ""


def _card(qtbot, monkeypatch, path: Path, own: str, version="") -> AsiCard:
    monkeypatch.setattr(version_detector, "read_exe_file_version",
                        lambda _p: own)
    name = path.name.split(".")[0]
    card = AsiCard(AsiPlugin(name, path, True, None), 1, version=version)
    qtbot.addWidget(card)
    return card


def test_the_card_asks_the_file_last(qtbot, monkeypatch, tmp_path):
    def shown(*a, **k) -> str:
        card = _card(qtbot, monkeypatch, *a, **k)
        return card._version_pill.text()
    assert shown(tmp_path / "Chat.asi", "0.3.0") == "0.3.0"
    assert shown(tmp_path / "Chat.asi", "") == "\u2014"
    assert shown(tmp_path / "Chat.asi", "0.3.0", version="0.4") == "0.4"
    assert shown(tmp_path / "Chat_v2.asi", "0.3.0") == "2"


@pytest.mark.parametrize("green", (False, True))
def test_the_pill_has_room_for_seven_characters(
        qtbot, monkeypatch, tmp_path, green):
    """Seven take up to 50 pixels in the fonts of the two looks."""
    card = _card(qtbot, monkeypatch, tmp_path / "Chat.asi", "", "0.5.190")
    if green:
        card.set_update_available(False)
    pill = card._version_pill
    pill.ensurePolished()
    assert pill.contentsRect().width() >= 50


@pytest.mark.parametrize("red_first", (False, True))
def test_what_nexus_says_comes_before_the_file(
        qtbot, monkeypatch, tmp_path, red_first):
    card = _card(qtbot, monkeypatch, tmp_path / "Chat.asi", "1.0.0.0")
    if red_first:
        card.set_update_available(True, "https://example.com")
    card.fill_missing_version("2.3")
    card.set_update_available(False)
    assert card._version_pill.text() == "2.3"


def test_a_disabled_plugin_shows_the_version_beside_it(
        qtbot, monkeypatch, tmp_path):
    (tmp_path / "Chat.version").write_text("1.5", encoding="utf-8")
    card = _card(qtbot, monkeypatch, tmp_path / "Chat.asi.disabled", "0.3.0")
    assert card._version_pill.text() == "1.5"


# ── what an install stores ─────────────────────────────────────────────


@pytest.fixture
def install(tmp_path):
    (tmp_path / "bin64").mkdir()
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    win = SimpleNamespace(
        _db=db, _game_dir=tmp_path, _nexus_updates=None,
        _get_drop_version=CdummWindow._get_drop_version,
        _nexus_real_file_id_map={}, _nexus_nxm_mod_id_map={})

    def run(source: str, files=("Chat.asi",)):
        CdummWindow._store_asi_version(win, tmp_path / source, list(files))
        row = db.connection.execute(
            "SELECT version FROM asi_plugin_state WHERE name = 'Chat'"
        ).fetchone()
        return row and row[0]
    run.db = db.connection
    yield run
    db.close()


def test_a_zips_name_tells_the_version_without_a_v(install):
    assert install("WorldChat-0.3.0.zip") == "0.3.0"
    assert install("WorldChat_v0.4.zip") == "0.4"
    assert install("Chat-3814-0-5-1-1775958271.zip") == "0.5.1"


def test_a_file_without_a_version_does_not_keep_the_old_ones(
        install, tmp_path):
    beside = tmp_path / "bin64" / "Chat.version"
    other = tmp_path / "bin64" / "Other.version"
    install("WorldChat_v0.4.zip")
    for f in (beside, other):
        f.write_text("0.4", encoding="utf-8")
    assert install("WorldChat_v0.4.zip") == "0.4" and beside.exists()
    assert install("Chat.asi") is None
    assert not beside.exists() and other.exists()


def test_a_first_install_without_a_version_stores_nothing(install):
    assert install("Chat.asi") is None


def test_a_plugin_linked_to_nexus_keeps_the_version_to_compare(install):
    """Without one the update check says up to date, and hides an update."""
    install("Chat-3814-0-5-1-1775958271.zip")
    assert install("Chat.asi") == "0.5.1"
    assert install("Chat-0.6.0.zip") == "0.6.0"


def _rows(install):
    return dict(install.db.execute(
        "SELECT name, version FROM asi_plugin_state").fetchall())


@pytest.mark.parametrize("old, new", (
    ("Chat", "chat"), ("\u0427\u0430\u0442", "\u0447\u0430\u0442")))
def test_a_name_in_other_upper_and_lower_case(install, tmp_path, old, new):
    """On Windows it is the same file, and stays. Elsewhere it is another
    one, and the old version goes as after any other new name."""
    bin64 = tmp_path / "bin64"
    (bin64 / f"{old}.asi").write_bytes(b"1")
    install("Chat-3814-0-5-1-1775958271.zip", [f"{old}.asi"])
    same = (bin64 / f"{new}.asi").exists()
    (bin64 / f"{new}.asi").write_bytes(b"2")
    install("Chat-3814-0-6-1775958272.zip", [f"{new}.asi"])
    name = old if same else new
    assert [(f.name, f.read_bytes()) for f in bin64.iterdir()] == [
        (f"{name}.asi", b"2")]
    assert _rows(install) == {name: "0.6"}


def test_a_row_of_a_file_that_is_gone_is_not_taken(install, tmp_path):
    install("Chat-3814-0-5-1-1775958271.zip")
    (tmp_path / "bin64" / "chat.asi").write_bytes(b"2")
    install("Chat-3814-0-6-1775958272.zip", ["chat.asi"])
    assert _rows(install)["chat"] == "0.6"
    assert (tmp_path / "bin64" / "chat.asi").exists()


def test_a_folder_that_is_gone_keeps_its_last_number(install):
    assert install("WorldChat-0.3.0") == "0.3.0"
    assert install("WorldChat_v0.4.1") == "0.4.1"


def test_half_a_version_is_not_taken_from_the_name(install):
    assert install("WorldChat-0.3.0b.zip") is None


def test_a_mod_with_other_files_beside_the_plugin_stores_it_too():
    import inspect

    from cdumm.gui import fluent_window
    code = inspect.getsource(fluent_window.CdummWindow)
    after = code.split("_put = _asi_mgr.install(_stage)")[1][:500]
    assert "_record_asi_version(" in after
    assert '_ctx.get("original_drop_path")' in after
