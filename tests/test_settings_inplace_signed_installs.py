"""#458: the Settings switch for the experimental in-place install on
signed (2.04+) games. Default OFF; the switch writes the config key the
apply engine reads (``inplace_install.SETTING_KEY``)."""
from __future__ import annotations

import pytest

pytest_qt = pytest.importorskip("pytestqt")

from cdumm.engine.inplace_install import SETTING_KEY, setting_enabled_in_db
from cdumm.i18n import load as load_translations
from cdumm.i18n import tr
from cdumm.storage.config import Config

load_translations("en")


@pytest.fixture
def app():
    from PySide6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


def _page(qtbot, db, tmp_path):
    from cdumm.gui.pages.settings_page import SettingsPage
    page = SettingsPage()
    qtbot.addWidget(page)
    page.set_managers(db=db, game_dir=tmp_path)
    return page


def test_default_is_off(qtbot, app, db, tmp_path):
    page = _page(qtbot, db, tmp_path)
    assert page._inplace_switch.isChecked() is False
    assert Config(db).get(SETTING_KEY) is None
    assert setting_enabled_in_db(db.db_path) is False


def test_switch_persists_and_the_engine_reads_it(qtbot, app, db, tmp_path):
    page = _page(qtbot, db, tmp_path)
    page._inplace_switch.setChecked(True)
    assert Config(db).get(SETTING_KEY) == "true"
    assert setting_enabled_in_db(db.db_path) is True
    page._inplace_switch.setChecked(False)
    assert Config(db).get(SETTING_KEY) == "false"
    assert setting_enabled_in_db(db.db_path) is False


def test_saved_value_loads(qtbot, app, db, tmp_path):
    Config(db).set(SETTING_KEY, "true")
    assert _page(qtbot, db, tmp_path)._inplace_switch.isChecked() is True


def test_the_card_says_untested_and_how_to_undo():
    title = tr("settings.inplace_signed_installs")
    desc = tr("settings.inplace_signed_installs_desc")
    assert "experimental" in title.lower()
    assert "Untested in game" in desc
    assert "Revert to Vanilla" in desc and "Steam" in desc
