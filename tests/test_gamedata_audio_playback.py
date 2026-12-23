"""Game Data audio: Play works on macOS, stops on switch, and decodes banks.

- Play only knew winsound, which macOS Python doesn't have, so every Play on
  the Mac app said "Playback failed: No module named 'winsound'" and Stop did
  nothing. macOS now plays through /usr/bin/afplay and Stop terminates it.
- Selecting another asset left the sound and its timer running.
- A .bnk was handed to vgmstream as a temp ".wem", so vgmstream parsed the
  bank as a bare stream.
- The "needs vgmstream" note told Mac users to drop "vgmstream-cli.exe" into a
  folder inside the read-only .app; it now names the real install folder.

macOS is simulated by patching IS_MACOS / IS_WINDOWS and blocking winsound;
afplay itself is never run (Popen is replaced). Headless; no game needed.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import wave

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

pytest.importorskip("PySide6")
pytest.importorskip("qfluentwidgets")


@pytest.fixture(scope="module")
def _qapp():
    from PySide6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])
    yield app


def _pump(app, cond, timeout):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return False


def _write_wav(path, seconds=1.0):
    with wave.open(path, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(8000)
        w.writeframes(b"\0\0" * int(8000 * seconds))
    return True


class _FakeProc:
    """Stands in for the afplay process."""

    def __init__(self, argv, **kw):
        self.argv = list(argv)
        self.kw = kw
        self.returncode = None
        self.terminated = False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated = True
        self.returncode = -15

    def wait(self, timeout=None):
        return self.returncode


def _as_platform(monkeypatch, *, mac):
    import cdumm.gui.pages.game_data_page as gdp
    import cdumm.platform as plat
    for mod in (plat, gdp):
        monkeypatch.setattr(mod, "IS_MACOS", mac)
        monkeypatch.setattr(mod, "IS_WINDOWS", not mac)
    if mac:
        monkeypatch.setitem(sys.modules, "winsound", None)   # not on macOS
    return gdp


@pytest.fixture
def mac(monkeypatch):
    gdp = _as_platform(monkeypatch, mac=True)
    procs: list[_FakeProc] = []

    def fake_popen(argv, **kw):
        p = _FakeProc(argv, **kw)
        procs.append(p)
        return p

    monkeypatch.setattr(gdp.subprocess, "Popen", fake_popen)
    return gdp, procs


def _decoding_vgmstream(monkeypatch, calls=None):
    from cdumm.engine import game_index

    def fake_convert(data, out, src_ext=".wem"):
        if calls is not None:
            calls.append(src_ext)
        return _write_wav(out)

    monkeypatch.setattr(game_index, "find_vgmstream", lambda: "vgmstream-cli")
    monkeypatch.setattr(game_index, "convert_to_wav", fake_convert)


def _play(app, page, path="sound/foo.wem"):
    page._preview_ref = (path, None)
    page._preview_bytes = b"RIFF" + b"\0" * 100
    page._preview_name = os.path.basename(path)
    page._on_play_audio()
    assert _pump(app, lambda: not page._pv_jobs, 30), "decode never finished"
    app.processEvents()


def test_mac_play_runs_afplay_and_stop_terminates_it(_qapp, mac, monkeypatch):
    gdp, procs = mac
    _decoding_vgmstream(monkeypatch)
    page = gdp.GameDataPage()
    _play(_qapp, page)
    status = page._status_label.text()
    assert "Playback failed" not in status, status
    assert len(procs) == 1
    argv = procs[0].argv
    assert os.path.basename(argv[0]) == "afplay"
    assert argv[1].endswith(".wav") and os.path.exists(argv[1])
    assert page._play_timer.isActive()
    page._stop_playback()
    assert procs[0].terminated
    assert not page._play_timer.isActive()
    os.unlink(argv[1])


def test_mac_afplay_exit_ends_the_timer(_qapp, mac, monkeypatch):
    gdp, procs = mac
    _decoding_vgmstream(monkeypatch)
    page = gdp.GameDataPage()
    _play(_qapp, page)
    procs[0].returncode = 1            # afplay could not play the file
    page._tick_play()
    assert not page._play_timer.isActive()
    assert "afplay exited with code 1" in page._status_label.text()
    os.unlink(procs[0].argv[1])


def test_mac_afplay_is_not_cut_off_at_the_wav_length(_qapp, mac, monkeypatch):
    # afplay starts a little after Popen returns, so at the WAV length it can
    # still be playing the tail. The timer waits for it to exit by itself.
    import time
    gdp, procs = mac
    page = gdp.GameDataPage()
    page._start_playback("x.wav", "x.wem", 0.3)
    page._play_started = time.monotonic() - 0.31     # just past the length
    page._tick_play()
    assert not procs[0].terminated
    assert page._play_timer.isActive()
    assert "0.3 / 0.3s" in page._status_label.text()   # clamped, not 0.31
    procs[0].returncode = 0                           # afplay finishes
    page._tick_play()
    assert not page._play_timer.isActive()
    assert page._status_label.text() == "Finished: x.wem"


def test_mac_hung_afplay_is_stopped_after_the_grace(_qapp, mac, monkeypatch):
    import time
    gdp, procs = mac
    page = gdp.GameDataPage()
    page._start_playback("x.wav", "x.wem", 0.3)
    page._play_started = time.monotonic() - (0.3 + gdp._AFPLAY_GRACE_S + 0.01)
    page._tick_play()
    assert procs[0].terminated
    assert not page._play_timer.isActive()
    assert page._status_label.text() == "Finished: x.wem"


def test_selecting_another_asset_stops_playback(_qapp, mac, monkeypatch,
                                                tmp_path):
    gdp, procs = mac
    _decoding_vgmstream(monkeypatch)
    page = gdp.GameDataPage()
    page._index_path = str(tmp_path / "index.sqlite")
    _play(_qapp, page)
    assert page._play_timer.isActive()
    token = page._play_token
    page._selected_ref = lambda: ("ui/other.png", None)
    page._on_asset_selected()
    try:
        assert procs[0].terminated
        assert not page._play_timer.isActive()
        assert page._play_token != token
        # A decode for the old asset that lands now must not start playing.
        late = str(tmp_path / "late.wav")
        _write_wav(late)
        page._on_audio_decoded({"token": token, "wav": late,
                                "name": "foo.wem", "dur": 1.0})
        assert len(procs) == 1
        assert not os.path.exists(late)
    finally:
        _pump(_qapp, lambda: not page._pv_jobs, 30)
        os.unlink(procs[0].argv[1])


@pytest.mark.skipif(sys.platform != "win32", reason="winsound is Windows-only")
def test_windows_switch_purges_winsound(_qapp, monkeypatch, tmp_path):
    gdp = _as_platform(monkeypatch, mac=False)
    import winsound
    calls = []
    monkeypatch.setattr(winsound, "PlaySound", lambda *a: calls.append(a))
    _decoding_vgmstream(monkeypatch)
    page = gdp.GameDataPage()
    page._index_path = str(tmp_path / "index.sqlite")
    _play(_qapp, page)
    played = [a for a in calls if a[0] is not None]
    assert len(played) == 1 and played[0][0].endswith(".wav")
    calls.clear()
    page._selected_ref = lambda: ("ui/other.png", None)
    page._on_asset_selected()
    _pump(_qapp, lambda: not page._pv_jobs, 30)
    assert not page._play_timer.isActive()
    assert any(a[0] is None and a[1] == winsound.SND_PURGE for a in calls)
    os.unlink(played[0][0])


def test_no_player_disables_play_but_keeps_export(_qapp, monkeypatch):
    import cdumm.gui.pages.game_data_page as gdp
    monkeypatch.setattr(gdp, "_audio_backend", lambda: None)
    page = gdp.GameDataPage()
    page._show_audio({"audio": {"kind": "wem", "codec": "vorbis"},
                      "vgmstream": True})
    assert not page._pv_play_btn.isEnabled()
    assert page._pv_export_btn.isEnabled()
    assert "no audio player" in page._pv_text.toPlainText()


def test_backend_choice_per_platform(monkeypatch):
    import types

    import cdumm.gui.pages.game_data_page as gdp
    _as_platform(monkeypatch, mac=True)
    assert gdp._audio_backend() == "afplay"
    _as_platform(monkeypatch, mac=False)
    monkeypatch.setitem(sys.modules, "winsound", types.ModuleType("winsound"))
    assert gdp._audio_backend() == "winsound"
    # Neither Windows nor macOS, and no Qt Multimedia in the build.
    monkeypatch.setattr(gdp, "IS_WINDOWS", False)
    monkeypatch.setitem(sys.modules, "PySide6.QtMultimedia", None)
    assert gdp._audio_backend() is None


def test_mac_note_names_the_real_install_folder(_qapp, mac, monkeypatch):
    gdp, _ = mac
    from cdumm.engine import game_index
    folder = "/Users/u/Library/Application Support/CDUMM/tools/vgmstream"
    monkeypatch.setattr(game_index, "vgmstream_install_dir", lambda: folder)
    page = gdp.GameDataPage()
    page._show_audio({"audio": {"kind": "wem", "codec": "vorbis"},
                      "vgmstream": False})
    text = page._pv_text.toPlainText()
    assert ".exe" not in text
    assert "Windows" not in text
    assert folder in text
    assert "vgmstream-cli" in text
    wem_help = next(ln for ln in gdp.file_type_guide().splitlines()
                    if ln.startswith(".wem "))
    assert "Windows" not in wem_help


def test_windows_note_still_names_the_exe(_qapp, monkeypatch):
    gdp = _as_platform(monkeypatch, mac=False)
    from cdumm.engine import game_index
    folder = r"C:\Users\u\AppData\Local\CDUMM\tools\vgmstream"
    monkeypatch.setattr(game_index, "vgmstream_install_dir", lambda: folder)
    page = gdp.GameDataPage()
    page._show_audio({"audio": {"kind": "wem", "codec": "vorbis"},
                      "vgmstream": False})
    text = page._pv_text.toPlainText()
    assert "vgmstream-cli.exe" in text and folder in text


def test_convert_to_wav_keeps_the_bank_suffix(monkeypatch, tmp_path):
    from cdumm.engine import game_index
    seen = []

    def fake_run(argv, **kw):
        src = argv[-1]
        with open(src, "rb") as f:
            seen.append((os.path.splitext(src)[1], f.read(4)))
        _write_wav(argv[argv.index("-o") + 1])
        return subprocess.CompletedProcess(argv, 0)

    monkeypatch.setattr(game_index, "find_vgmstream", lambda: "vgmstream-cli")
    monkeypatch.setattr(subprocess, "run", fake_run)
    out = str(tmp_path / "x.wav")
    assert game_index.convert_to_wav(b"BKHD" + b"\0" * 60, out, ".bnk")
    assert seen[-1] == (".bnk", b"BKHD")
    assert game_index.convert_to_wav(b"RIFF" + b"\0" * 60, out)
    assert seen[-1][0] == ".wem"                 # default unchanged
    assert game_index.convert_to_wav(b"RIFF" + b"\0" * 60, out, "BNK")
    assert seen[-1][0] == ".bnk"
    assert game_index.convert_to_wav(b"RIFF" + b"\0" * 60, out, "../x")
    assert seen[-1][0] == ".wem"                 # nothing odd in a temp name


def test_page_passes_the_asset_extension_to_the_decoder(_qapp, monkeypatch):
    import cdumm.gui.pages.game_data_page as gdp
    calls: list[str] = []
    _decoding_vgmstream(monkeypatch, calls)
    page = gdp.GameDataPage()
    page._preview_bytes = b"BKHD" + b"\0" * 60
    wav = page._audio_wav("sound/bank.bnk")            # Export as WAV path
    assert wav and calls == [".bnk"]
    os.unlink(wav)
    done = []
    w = gdp._AudioDecodeWorker("", "", "sound/bank.bnk",
                               b"BKHD" + b"\0" * 60, "bank.bnk", 1)
    w.done.connect(done.append)
    w.run()                                            # Play path
    assert calls == [".bnk", ".bnk"]
    assert done and done[0].get("wav")
    os.unlink(done[0]["wav"])
