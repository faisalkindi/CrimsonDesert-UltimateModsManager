"""The post-Apply Steam fetch dialog, driven with a fake depot: the plan
it shows, the version picker for a mod that names none, a fetch, and
"Apply again". No Steam sign-in happens here."""
from __future__ import annotations

import zlib
from pathlib import Path

import pytest

pytest.importorskip("pytestqt")

from cdumm.steam_fetch.builds import BuildRow, BuildTable
from tests.steam_fake import CdnServer, FakeDepot, FakeSource

FIX = Path(__file__).parent / "fixtures" / "vanilla113"


class _NoStore:
    @staticmethod
    def available():
        return False

    @staticmethod
    def signed_in_as():
        return None

    @staticmethod
    def load():
        return None


def _need(stated, mod_id=1):
    return {"mod_id": mod_id, "mod_name": f"Mod {mod_id}", "stem": "skill",
            "game_file": "gamedata/skill.pabgb", "reason": "R-NOSOURCE",
            "versions": [], "stated": stated}


@pytest.fixture
def table():
    return BuildTable([BuildRow("1.13.00", "2026-07-04", (1,),
                                {"windows": 4}),
                       BuildRow("1.14.00", "2026-07-10", (2,), {})],
                      3321460, {"windows": 3321461, "macos": 3321462})


def test_the_plan_lists_builds_and_the_picker_fills_it(qtbot, tmp_path,
                                                       table):
    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    dlg = SteamFetchDialog([_need("Skill tweak for 1.13"),
                            _need("Mystery v5", mod_id=2)], bank=tmp_path,
                           table=table, token_store=_NoStore,
                           source_factory=lambda t: None)
    qtbot.addWidget(dlg)
    text = dlg.plan_text.toPlainText()
    assert "1.13.00" in text and "skill" in text and "Mod 1" in text
    assert "Mod 2" not in text
    assert set(dlg._pickers) == {2}
    cb = dlg._pickers[2]
    assert cb.findData("1.14.00") == -1        # no manifest id: not offered
    cb.setCurrentIndex(cb.findData("1.13.00"))
    assert "Mod 2" in dlg.plan_text.toPlainText()
    assert not dlg.remember.isVisible()


def test_fetch_then_apply_again(qtbot, tmp_path, table):
    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    skill = tuple(zlib.decompress((FIX / f"skill.{x}.zlib").read_bytes())
                  for x in ("pabgb", "pabgh"))
    cdn = CdnServer()
    try:
        src = FakeSource(cdn, [FakeDepot({"skill": skill}, gid=4)])
        dlg = SteamFetchDialog([_need("Skill tweak for 1.13")],
                               bank=tmp_path, table=table,
                               token_store=_NoStore,
                               source_factory=lambda t: src)
        qtbot.addWidget(dlg)
        dlg.go.click()
        qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                        timeout=30000)
    finally:
        cdn.close()
    assert "fetched skill" in dlg.done_text.toPlainText()
    assert dlg.apply_again.isVisibleTo(dlg)
    assert (tmp_path / "1.13.00" / "skill.pabgb.zlib").is_file()
    with qtbot.waitSignal(dlg.accepted, timeout=2000):
        dlg.apply_again.click()


# ── review fixes: threads, sign-in, when to open ───────────────────────

class _FakeAuth:
    """A web sign-in that asks for a code (or app approval), turns the
    first ``bad`` codes down, and approves after a good one."""

    def __init__(self, *, block=None, bad=1):
        import threading
        self.block = block
        self.bad = bad
        self.codes: list[str] = []
        self.revoke_threads: list = []
        self._lock = threading.Lock()

    def begin_qr(self):
        from cdumm.steam_fetch.auth import AuthSession
        if self.block is not None:
            self.block.wait(10)
        return AuthSession("1", "2", interval=0.05,
                           challenge_url="https://s.team/q/1/1")

    def begin_credentials(self, account, password, remember=False):
        from cdumm.steam_fetch.auth import AuthSession, Guard
        return AuthSession("1", "2", interval=0.05, steamid="7",
                           confirmations=[Guard.DEVICE_CONFIRMATION,
                                          Guard.DEVICE_CODE])

    def submit_code(self, s, code, code_type):
        from cdumm.steam_fetch.errors import SteamFetchError
        with self._lock:
            self.codes.append(code)
            if len(self.codes) <= self.bad:
                raise SteamFetchError("badcode", "wrong Steam Guard code")

    def poll(self, s):
        from cdumm.steam_fetch.auth import Tokens
        with self._lock:
            if len(self.codes) > self.bad:
                return Tokens("player", "eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dX")
        return None

    def revoke(self, t):
        import threading
        import time
        self.revoke_threads.append(threading.current_thread())
        time.sleep(0.5)
        return True


def test_cancelling_a_busy_sign_in_never_blocks_or_crashes(qtbot, tmp_path,
                                                           table):
    import threading
    import time

    from cdumm.gui import steam_fetch_dialog as D
    gate = threading.Event()
    dlg = D.SteamFetchDialog([_need("Skill tweak for 1.13")], bank=tmp_path,
                             table=table, token_store=_NoStore,
                             auth=_FakeAuth(block=gate),
                             source_factory=lambda t: None)
    qtbot.addWidget(dlg)
    dlg._begin_qr()                       # the worker sits in begin_qr
    t0 = time.monotonic()
    dlg._cancel_signin()
    assert time.monotonic() - t0 < 0.5
    assert len(D._RETIRED) == 1           # kept alive, not dropped
    gate.set()
    qtbot.waitUntil(lambda: not D._RETIRED, timeout=10000)


def test_closing_mid_fetch_never_blocks_or_crashes(qtbot, tmp_path, table):
    import threading
    import time

    from cdumm.gui import steam_fetch_dialog as D
    from cdumm.steam_fetch.errors import SteamFetchError
    gate = threading.Event()

    def slow_source(_t):
        gate.wait(10)
        raise SteamFetchError("network", "test")
    dlg = D.SteamFetchDialog([_need("Skill tweak for 1.13")], bank=tmp_path,
                             table=table, token_store=_NoStore,
                             source_factory=slow_source)
    qtbot.addWidget(dlg)
    dlg.go.click()
    assert dlg.pages.currentIndex() == dlg.PAGE_FETCH
    t0 = time.monotonic()
    dlg.reject()
    assert time.monotonic() - t0 < 0.5
    assert len(D._RETIRED) == 1
    gate.set()
    qtbot.waitUntil(lambda: not D._RETIRED, timeout=10000)


def test_a_wrong_code_can_be_typed_again_and_sign_out_is_off_the_gui(
        qtbot, tmp_path, table):
    import threading

    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    skill = tuple(zlib.decompress((FIX / f"skill.{x}.zlib").read_bytes())
                  for x in ("pabgb", "pabgh"))
    auth = _FakeAuth(bad=1)
    cdn = CdnServer()
    try:
        src = FakeSource(cdn, [FakeDepot({"skill": skill}, gid=4)])
        dlg = SteamFetchDialog([_need("Skill tweak for 1.13")],
                               bank=tmp_path, table=table,
                               token_store=_NoStore, auth=auth,
                               source_factory=lambda t: src)
        qtbot.addWidget(dlg)
        dlg.go.click()
        assert dlg.pages.currentIndex() == dlg.PAGE_SIGNIN
        dlg.tabs.setCurrentIndex(1)
        dlg.account.setText("player")
        dlg.password.setText("pw-1234")
        dlg.pw_go.click()
        qtbot.waitUntil(lambda: not dlg.code.isHidden(), timeout=10000)
        # both a code and app approval are allowed: both are named
        assert "approve" in dlg.signin_status.text().lower()
        dlg.code.setText("AAAAA")
        dlg.pw_go.click()
        qtbot.waitUntil(lambda: "Steam Guard code" in
                        dlg.signin_status.text(), timeout=10000)
        dlg.code.setText("BBBBB")
        dlg.pw_go.click()
        qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                        timeout=30000)
    finally:
        cdn.close()
    assert auth.codes == ["AAAAA", "BBBBB"]
    assert "fetched skill" in dlg.done_text.toPlainText()
    # the token was revoked on the fetch thread, never the GUI thread
    assert len(auth.revoke_threads) == 1
    assert auth.revoke_threads[0] is not threading.main_thread()


def test_the_dialog_opens_only_when_it_has_something_to_offer(qtbot,
                                                              monkeypatch):
    from cdumm.gui import steam_fetch_dialog as D
    opened = []
    monkeypatch.setattr(D, "_later", opened.append)
    # 1.13.x: no manifest id in the shipped build table
    D.offer_fetch(None, [_need("Skill tweak for game 1.13")], lambda: None)
    assert opened == []
    D.offer_fetch(None, [_need("Skill tweak for game 1.04")], lambda: None)
    assert len(opened) == 1
    D.offer_fetch(None, [_need("no version named")], lambda: None)
    assert len(opened) == 2               # the player can pick one
