"""Game Data preview: the 3D button and the video pane tell the truth.

- A build without Qt3D (the macOS app excluded it) showed "View in 3D" on
  every texture, and clicking it only said "3D preview unavailable: No module
  named 'PySide6.Qt3DExtras'". The page now looks Qt3D up once and hides the
  button when it is missing.
- An .mp4 that Qt Multimedia can't decode left a black box with "Pause" and no
  message, because QMediaPlayer.errorOccurred was never connected.

Runs headless (offscreen); no game install needed.
"""
from __future__ import annotations

import os
import sys
import time

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")

QT3D = ("PySide6.Qt3DCore", "PySide6.Qt3DRender", "PySide6.Qt3DExtras",
        "PySide6.Qt3DInput")


@pytest.fixture(scope="module")
def _qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _png() -> bytes:
    from PySide6.QtCore import QBuffer, QByteArray
    from PySide6.QtGui import QColor, QImage
    img = QImage(16, 16, QImage.Format.Format_RGBA8888)
    img.fill(QColor("red"))
    ba = QByteArray()
    buf = QBuffer(ba)
    buf.open(QBuffer.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(ba)


def _mac_without_qt3d(monkeypatch):
    """The Mac app as cdumm-macos.spec used to build it: no Qt3D modules."""
    import cdumm.gui.pages.game_data_page as gdp
    import cdumm.platform as plat
    for mod in (plat, gdp):
        monkeypatch.setattr(mod, "IS_MACOS", True)
        monkeypatch.setattr(mod, "IS_WINDOWS", False)
    for name in QT3D:
        monkeypatch.setitem(sys.modules, name, None)


def test_3d_button_hidden_when_build_has_no_qt3d(_qapp, monkeypatch):
    _mac_without_qt3d(monkeypatch)
    from cdumm.gui.pages.game_data_page import GameDataPage
    page = GameDataPage()
    page.show_view(maker=False)
    page._preview_name = "t.dds"
    page._show_image(_png())
    assert page._pv_saveimg_btn.isVisibleTo(page)   # the image did decode
    assert not page._pv_3d_btn.isVisibleTo(page)


def test_3d_button_shown_when_qt3d_is_present(_qapp):
    import importlib.util
    if any(importlib.util.find_spec(m) is None for m in QT3D):
        pytest.skip("this environment has no Qt3D")
    from cdumm.gui.pages.game_data_page import GameDataPage
    page = GameDataPage()
    page.show_view(maker=False)
    page._preview_name = "t.dds"
    page._show_image(_png())
    assert page._pv_3d_btn.isVisibleTo(page)


def _pump(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_undecodable_video_says_why(_qapp):
    from cdumm.gui.pages.game_data_page import GameDataPage
    page = GameDataPage()
    page.show_view(maker=False)
    if not page._video_ok:
        pytest.skip(f"no Qt Multimedia here: {page._video_err}")
    # An mp4 box header and then nothing playable.
    page._show_video({"data": b"\0\0\0\x18ftypmp42" + b"\0" * 2000})
    try:
        assert _pump(_qapp, lambda: not page._pv_text.isHidden(), 20), \
            "the player never reported the clip as unplayable"
        text = page._pv_text.toPlainText()
        assert text.startswith("Could not play this video")
        assert "Extract raw file" in text
        assert page._pv_video.isHidden()
        assert page._pv_vrow.isHidden()
    finally:
        page._stop_video()   # deletes the temp clip


def test_video_error_after_the_clip_is_gone_is_ignored(_qapp):
    from cdumm.gui.pages.game_data_page import GameDataPage
    page = GameDataPage()
    page.show_view(maker=False)
    if not page._video_ok:
        pytest.skip(f"no Qt Multimedia here: {page._video_err}")
    from PySide6.QtMultimedia import QMediaPlayer
    page._pv_text.setPlainText("table grid note")
    page._pv_text.setVisible(False)
    # No clip loaded (another asset is showing): a late error changes nothing.
    page._on_video_error(QMediaPlayer.Error.FormatError, "late")
    assert page._pv_text.isHidden()
    assert page._pv_text.toPlainText() == "table grid note"
