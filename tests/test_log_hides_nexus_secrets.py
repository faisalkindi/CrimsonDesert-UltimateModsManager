"""Nexus addresses carry secrets: the sign-in address the sign-in's session
id, an nxm:// link and a download address a key made for the player. They
don't belong in the log, which players share."""
from __future__ import annotations

import json
import logging
import sys
import threading
import types
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from PySide6.QtCore import QMimeData, QObject, QUrl

LINK = ("nxm://crimsondesert/mods/774/files/3148"
        "?key=SECRET-KEY&expires=1700000000&user_id=4242")


def test_the_session_id_is_not_logged(monkeypatch, caplog):
    from cdumm.engine import nexus_sso

    sent: list[dict] = []
    opened: list[str] = []
    ran = threading.Event()

    class FakeWebSocketApp:
        def __init__(self, url, **kwargs):
            self.on = kwargs

        def send(self, text):
            sent.append(json.loads(text))

        def close(self):
            pass

        def run_forever(self, **kwargs):
            self.on["on_open"](self)
            self.on["on_message"](self, json.dumps(
                {"success": True, "data": {"connection_token": "token-1"}}))
            self.on["on_close"](self, None, None)
            ran.set()

    fake_ws = types.ModuleType("websocket")
    fake_ws.WebSocketApp = FakeWebSocketApp
    monkeypatch.setitem(sys.modules, "websocket", fake_ws)
    monkeypatch.setattr(nexus_sso.webbrowser, "open", opened.append)

    errors: list[str] = []
    with caplog.at_level(logging.DEBUG):
        nexus_sso.start_sso_flow(on_key=lambda key: None,
                                 on_error=errors.append)
        assert ran.wait(timeout=10)

    assert not errors
    session_id = sent[0]["id"]
    assert [session_id in url for url in opened] == [True]
    assert "SSO: browser opened" in caplog.text
    assert session_id not in caplog.text
    assert "token-1" not in caplog.text


@pytest.fixture
def win(tmp_path, monkeypatch):
    """A stand-in with CdummWindow's own nxm:// and drop code."""
    from cdumm.gui import fluent_window as fw
    from cdumm.storage import config

    class Win(QObject):
        _process_pending_nxm = fw.CdummWindow._process_pending_nxm
        _handle_nxm_url = fw.CdummWindow._handle_nxm_url
        dropEvent = fw.CdummWindow.dropEvent
        _app_data_dir = tmp_path
        _db = object()
        _drop_overlay = SimpleNamespace(hide_overlay=lambda: None)

    bar = lambda **kwargs: None
    monkeypatch.setattr(fw, "InfoBar", SimpleNamespace(
        info=bar, warning=bar, error=bar))
    monkeypatch.setattr(config, "Config", lambda db: {"nexus_api_key": "k"})
    stand_in = Win()
    yield stand_in
    # a download tells the window after it has put its result in the queue
    for t in threading.enumerate():
        if t.name == "cdumm-nxm":
            t.join(30)


def _nothing_secret(text: str) -> bool:
    return not any(s in text for s in ("SECRET", "4242", "1700000000"))


def test_a_link_that_came_twice_or_failed_is_logged_without_its_key(
        win, tmp_path, monkeypatch, caplog):
    def fails(_url):
        raise ValueError("no luck")

    monkeypatch.setattr(win, "_handle_nxm_url", fails)
    (tmp_path / "pending_nxm.txt").write_text(f"{LINK}\n{LINK}\n")
    win._process_pending_nxm()

    said = [r.getMessage() for r in caplog.records]
    assert ["duplicate" in s for s in said] == [False, True]
    assert "no luck" in said[0]
    assert all("mods/774/files/3148" in s for s in said)
    assert _nothing_secret(caplog.text)


def test_a_malformed_link_is_logged_without_its_key(win, caplog):
    win._handle_nxm_url(LINK.replace("crimsondesert", "othergame"))
    assert "Malformed nxm:// URL: nxm://othergame/mods/774" in caplog.text
    assert _nothing_secret(caplog.text)


def test_a_refused_download_is_logged_without_its_signature(
        win, monkeypatch, caplog):
    from cdumm.engine import nexus_api
    address = "https://cdn.example/1/Mod.zip?md5=SECRET&user_id=4242"
    monkeypatch.setattr(
        nexus_api, "get_download_link", lambda *a, **kw: address)

    def refused(req, **_kw):
        raise urllib.error.HTTPError(req.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", refused)
    with caplog.at_level(logging.DEBUG):
        win._handle_nxm_url(LINK)
        _result, error, *_ids = win._nxm_completion_queue.get(timeout=30)

    assert error[0] == "http"
    assert "CDN download failed, HTTP 403" in caplog.text
    assert caplog.text.count("https://cdn.example/1/Mod.zip") == 2
    assert _nothing_secret(caplog.text)


def test_a_link_dropped_on_the_window_is_logged_without_its_key(win, caplog):
    mime = QMimeData()
    mime.setUrls([QUrl(LINK)])
    win.dropEvent(SimpleNamespace(mimeData=lambda: mime))
    assert "Drop skipped non-local URL: nxm://crimsondesert" in caplog.text
    assert _nothing_secret(caplog.text)
