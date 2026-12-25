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


def test_the_window_warns_before_any_sign_in(qtbot, tmp_path, table):
    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    dlg = SteamFetchDialog([_need("Skill tweak for 1.13")], bank=tmp_path,
                           table=table, token_store=_NoStore,
                           source_factory=lambda t: None)
    qtbot.addWidget(dlg)
    assert dlg.pages.currentIndex() == dlg.PAGE_PLAN
    assert dlg.may_not.isVisibleTo(dlg)
    assert dlg.may_not.text() == "Fetching them may not make the mod work."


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

    def revoke(self, t, session=None):
        import threading
        import time
        self.revoke_threads.append(threading.current_thread())
        time.sleep(0.5)
        return "done"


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
    assert len(D._LIVE) == 1           # kept alive, not dropped
    gate.set()
    qtbot.waitUntil(lambda: not D._LIVE, timeout=10000)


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
    assert len(D._LIVE) == 1
    gate.set()
    qtbot.waitUntil(lambda: not D._LIVE, timeout=10000)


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


# ── the sign-in is always ended or kept on purpose ──────────────────────

class _Store:
    """A credential store in memory."""

    def __init__(self, tokens=None, saves=True):
        self.tokens = tokens
        self.saves = saves

    def available(self):
        return True

    def signed_in_as(self):
        return self.tokens.account_name if self.tokens else None

    def load(self):
        return self.tokens

    def save(self, t):
        self.tokens = t if self.saves else None
        return self.saves

    def clear(self):
        self.tokens = None


class _QrAuth:
    """A QR sign-in approved once ``approved`` is set (the poll waits for
    it); passwords are always refused."""

    def __init__(self, *, revokes=True):
        import threading
        self.approved = threading.Event()
        self.polling = threading.Event()
        self.revokes = revokes
        self.how = "unknown"
        self.over = None
        self.revoked: list[str] = []

    def begin_qr(self):
        from cdumm.steam_fetch.auth import AuthSession
        return AuthSession("11111", "22222", interval=0.05,
                           challenge_url="https://s.team/q/1/1")

    def begin_credentials(self, account, password, remember=False):
        from cdumm.steam_fetch.errors import SteamFetchError
        raise SteamFetchError("signin", "wrong name or password")

    def poll(self, s):
        from cdumm.steam_fetch.auth import Tokens
        self.polling.set()
        self.approved.wait(10)
        return Tokens("player", "tok-of-player")

    def revoke(self, t, session=None):
        import threading
        assert threading.current_thread() is not threading.main_thread()
        self.revoked.append(t.refresh_token)
        self.over = session
        return "done" if self.revokes else self.how


def _dialog(qtbot, tmp_path, table, store, auth, source=None, needs=None):
    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    from cdumm.steam_fetch.errors import SteamFetchError

    def offline(_t):
        raise SteamFetchError("network", "test")
    dlg = SteamFetchDialog(needs or [_need("Skill tweak for 1.13")],
                           bank=tmp_path, table=table, token_store=store,
                           auth=auth, source_factory=source or offline)
    qtbot.addWidget(dlg)
    dlg.tabs.setCurrentIndex(0)           # as with segno, which may be
    dlg._qr_ok = True                     # missing here
    return dlg


def _idle():
    from cdumm.gui import steam_fetch_dialog as D
    return not D._LIVE


@pytest.mark.parametrize("ticked_at_the_end", [False, True])
def test_stay_signed_in_is_what_the_box_says_at_the_end(
        qtbot, tmp_path, table, ticked_at_the_end):
    store, auth = _Store(), _QrAuth()
    auth.approved.set()
    dlg = _dialog(qtbot, tmp_path, table, store, auth)
    dlg.pages.setCurrentIndex(dlg.PAGE_SIGNIN)
    dlg.tabs.setCurrentIndex(1)
    dlg.remember.setChecked(True)
    dlg.account.setText("player")
    dlg.password.setText("wrong-pw")
    dlg.pw_go.click()
    qtbot.waitUntil(lambda: "accept" in dlg.signin_status.text())
    dlg.remember.setChecked(ticked_at_the_end)
    dlg.tabs.setCurrentIndex(0)           # now by QR code
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                    timeout=10000)
    assert (store.tokens is not None) == ticked_at_the_end
    assert auth.revoked == ([] if ticked_at_the_end else ["tok-of-player"])


def test_a_sign_in_the_store_would_not_keep_is_signed_out(qtbot, tmp_path,
                                                          table):
    store, auth = _Store(saves=False), _QrAuth()
    auth.approved.set()
    dlg = _dialog(qtbot, tmp_path, table, store, auth)
    dlg.remember.setChecked(True)
    dlg.go.click()
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                    timeout=10000)
    assert auth.revoked == ["tok-of-player"]


@pytest.fixture
def boxes():
    """The texts of the open message boxes; closes them at the end."""
    from cdumm.gui import steam_fetch_dialog as D
    yield lambda: [b.text() for b in D._BOXES]
    for b in list(D._BOXES):
        b.accept()
    assert not D._BOXES


@pytest.mark.parametrize("how", ["_cancel_signin", "reject", "tab"])
@pytest.mark.parametrize("queued", [False, True])
def test_tokens_nobody_wants_any_more_are_revoked(qtbot, tmp_path, table,
                                                  boxes, how, queued):
    """The player cancels, closes or switches tab while Steam is approving:
    during the poll that brings the tokens, or (``queued``) after it but
    before the dialog has heard."""
    store, auth = _Store(), _QrAuth(revokes=False)
    dlg = _dialog(qtbot, tmp_path, table, store, auth)
    dlg.go.click()
    assert auth.polling.wait(10)
    if queued:
        auth.approved.set()
        assert dlg._signin.wait(10000)
    if how == "tab":
        dlg.tabs.setCurrentIndex(1)
    else:
        getattr(dlg, how)()
    auth.approved.set()
    qtbot.waitUntil(_idle, timeout=10000)
    qtbot.wait(50)
    assert auth.revoked == ["tok-of-player"]
    assert dlg._fetch is None and dlg.pages.currentIndex() not in (
        dlg.PAGE_FETCH, dlg.PAGE_DONE)
    # Steam didn't take the sign-out: the player is told where to do it
    if how == "reject":                 # the dialog has closed
        text, = boxes()
        assert "Authorized Devices" in text and dlg.notice.isHidden()
        return
    assert boxes() == [] and "Authorized Devices" in dlg.notice.text()
    dlg.show()                          # whatever page it is on
    assert dlg.notice.isVisible()


@pytest.mark.parametrize("revokes", [False, True])
def test_a_sign_out_that_fails_is_shown(qtbot, tmp_path, table, revokes):
    from cdumm.steam_fetch import redact
    from cdumm.steam_fetch.auth import Tokens
    store = _Store(Tokens("player", "tok-of-player"))
    auth = _QrAuth(revokes=revokes)
    dlg = _dialog(qtbot, tmp_path, table, store, auth)
    dlg.sign_out.click()
    qtbot.waitUntil(_idle, timeout=10000)
    qtbot.wait(50)
    assert store.tokens is None and auth.revoked == ["tok-of-player"]
    assert dlg.notice.isHidden() == revokes
    assert "tok-of-player" not in redact._SECRETS


@pytest.mark.parametrize("er,kept", [(48, True), (20, True), (3, True),
                                     (2, True), (5, False), (27, False)])
def test_a_saved_sign_in_goes_only_when_steam_says_it_is_bad(
        qtbot, tmp_path, table, monkeypatch, er, kept):
    from cdumm.steam_fetch import cm, pb
    from cdumm.steam_fetch import session as S
    from cdumm.steam_fetch.auth import Tokens

    class Refuses:
        def __init__(self, _host):
            pass

        def send(self, _b):
            pass

        def recv(self, _t):
            return cm.frame(cm.EMsg.ClientLogOnResponse, [],
                            pb.encode([(1, er)]))

        def close(self):
            pass
    monkeypatch.setattr(S, "cm_hosts", lambda _h: ["a:1", "b:2"])
    store = _Store(Tokens("player", "tok-of-player"))
    dlg = _dialog(qtbot, tmp_path, table, store, _QrAuth(),
                  lambda t: S.SteamSession(t, 1, http=object(),
                                           transport_factory=Refuses))
    dlg.go.click()
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                    timeout=10000)
    assert (store.tokens is not None) == kept
    assert ("no longer works" in dlg.done_text.toPlainText()) != kept


def test_a_failed_sign_in_leaves_no_secret_behind(qtbot, tmp_path, table):
    from cdumm.steam_fetch import redact
    from cdumm.steam_fetch.auth import WebAuth
    from cdumm.steam_fetch.errors import SteamFetchError
    redact.forget_all()

    class Offline:
        def get_json(self, *_a):
            raise SteamFetchError("network", "down")

        def eresult(self):
            return None
    dlg = _dialog(qtbot, tmp_path, table, _NoStore, WebAuth(Offline()))
    dlg.pages.setCurrentIndex(dlg.PAGE_SIGNIN)
    dlg.tabs.setCurrentIndex(1)
    dlg.account.setText("player")
    dlg.password.setText("hunter2pass")
    dlg.pw_go.click()
    qtbot.waitUntil(lambda: "reach" in dlg.signin_status.text())
    qtbot.waitUntil(_idle, timeout=10000)
    assert not redact._SECRETS and not redact._WORDS


# ── quitting ────────────────────────────────────────────────────────────

_QUIT = """
import sys, threading, time
from pathlib import Path
from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QWidget
from cdumm.gui import steam_fetch_dialog as D
from cdumm.steam_fetch.auth import AuthSession, Tokens
from cdumm.steam_fetch.builds import BuildRow, BuildTable
app = QApplication([])
D.QUIT_GRACE_S, D.QUIT_LIMIT_S = 0.3, 5.0
win = QWidget()
win.show()

class Auth:
    def begin_qr(self):
        return AuthSession("1", "2", interval=0.05, challenge_url="x")
    def poll(self, s):
        return Tokens("player", "tok-of-player")
    def revoke(self, t, session=None):
        print("revoked", flush=True)
        return "done"

class Store:
    available = staticmethod(lambda: False)
    signed_in_as = staticmethod(lambda: None)
    load = staticmethod(lambda: None)

connecting = threading.Event()

def source(_t):
    print("connecting", flush=True)
    connecting.set()
    time.sleep(60)                  # a Steam call that gets no answer
need = {"mod_id": 1, "mod_name": "M", "stem": "skill", "game_file": "x",
        "reason": "R-NOSOURCE", "versions": [], "stated": "for 1.13"}
table = BuildTable([BuildRow("1.13.00", "2026-07-04", (1,), {"windows": 4})],
                   3321460, {"windows": 3321461})
dlg = D.SteamFetchDialog([need], win, bank=Path(sys.argv[1]), table=table,
                         token_store=Store, auth=Auth(),
                         source_factory=source)
dlg._qr_ok = True
QTimer.singleShot(0, dlg.go.click)

def busy():
    if not connecting.is_set():
        QTimer.singleShot(50, busy)
        return
    dlg.reject()
    QTimer.singleShot(200, app.quit)
QTimer.singleShot(0, busy)
dlg.exec()
sys.exit(app.exec())
"""


def test_quitting_while_steam_does_not_answer(tmp_path):
    """Closing the dialog leaves its worker to end by itself. When it was a
    QThread, quitting CDUMM before that aborted the process, and the
    sign-in was never revoked."""
    import os
    import subprocess
    import sys
    import time
    script = tmp_path / "quit.py"
    script.write_text(_QUIT, encoding="utf-8")
    root = Path(__file__).resolve().parents[1]
    env = {**os.environ, "QT_QPA_PLATFORM": "offscreen",
           "PYTHONPATH": os.pathsep.join((str(root / "src"), str(root)))}
    t0 = time.monotonic()
    got = subprocess.run([sys.executable, str(script), str(tmp_path / "b")],
                         env=env, capture_output=True, text=True, timeout=50,
                         check=False)
    assert got.returncode == 0, (got.returncode, got.stderr[-2000:])
    assert got.stdout.split() == ["connecting", "revoked"]
    assert time.monotonic() - t0 < 40


# ── what is shown and offered ───────────────────────────────────────────

def test_names_from_outside_are_never_read_as_html(qtbot, tmp_path, table):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QFormLayout, QLabel
    name = '<img src="file:///nowhere.png">'
    need = {**_need("no version"), "mod_name": name}
    dlg = _dialog(qtbot, tmp_path, table, _NoStore, _QrAuth(), needs=[need])
    lab = dlg.unknown_form.itemAt(0, QFormLayout.ItemRole.LabelRole).widget()
    assert isinstance(lab, QLabel) and name in lab.text()
    for w in (lab, dlg.signed_as, dlg.signin_status, dlg.fetch_text,
              dlg.notice):
        assert w.textFormat() == Qt.TextFormat.PlainText


def test_a_missing_zstd_decoder_is_said_before_signing_in(
        qtbot, tmp_path, table, monkeypatch):
    from cdumm.steam_fetch import depot
    for have in (True, False):
        monkeypatch.setattr(depot, "have_zstd", lambda h=have: h)
        dlg = _dialog(qtbot, tmp_path, table, _NoStore, _QrAuth())
        assert dlg.no_zstd.isHidden() == have


def test_a_mod_the_fetched_tables_did_not_help_is_offered_once(
        qtbot, tmp_path, table, monkeypatch):
    """The refusal after the fetch neither promises nor opens a fetch, and
    a version already fetched leaves the picker and "every version"."""
    from cdumm.engine import bytepatch_translate as T
    from cdumm.engine import format3_apply as fa
    from cdumm.gui import steam_fetch_dialog as D
    from cdumm.steam_fetch import bank, builds
    monkeypatch.setattr(bank, "default_bank_dir", lambda: tmp_path)
    monkeypatch.setattr(builds, "load_builds", lambda *_a: table)
    opened = []
    monkeypatch.setattr(D, "_later", opened.append)
    res = T.GroupResult(1, "m", "gamedata/skill.pabgb", "skill", 1)
    res.refusals.append(T.Refusal("R-NOSOURCE", [0], "refused"))
    both = [_need("Skill tweak for 1.13"), _need("no version", mod_id=2)]

    def hint(stated):
        return fa._fetch_need(res, 1, "m", "gamedata/skill.pabgb", stated)
    for n in both:
        assert hint(n["stated"]) is not None
        D.offer_fetch(None, [n], lambda: None)
    assert len(opened) == 2
    skill = tuple(zlib.decompress((FIX / f"skill.{x}.zlib").read_bytes())
                  for x in ("pabgb", "pabgh"))
    cdn = CdnServer()
    try:
        src = FakeSource(cdn, [FakeDepot({"skill": skill}, gid=4)])
        dlg = D.SteamFetchDialog(both, bank=tmp_path, table=table,
                                 token_store=_NoStore,
                                 source_factory=lambda t: src)
        qtbot.addWidget(dlg)
        assert set(dlg._pickers) == {2}
        dlg.go.click()
        qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                        timeout=30000)
    finally:
        cdn.close()
    opened.clear()
    for n in both:
        assert hint(n["stated"]) is None
    D.offer_fetch(None, both, lambda: None)
    assert opened == []
    dlg = D.SteamFetchDialog(both, bank=tmp_path, table=table,
                             token_store=_NoStore,
                             source_factory=lambda t: None)
    qtbot.addWidget(dlg)
    dlg.every.setChecked(True)
    assert not hasattr(dlg, "_pickers") and not dlg.plan.builds


# ── when Steam's servers are unwell ─────────────────────────────────────

def _skill():
    return tuple(zlib.decompress((FIX / f"skill.{x}.zlib").read_bytes())
                 for x in ("pabgb", "pabgh"))


@pytest.fixture
def unwell(qtbot, tmp_path, table):
    """A dialog whose only content server answers 503 to the last file part
    it needs: ``(dialog, server, auth)``, signed in and fetching."""
    cdn = CdnServer()
    src = FakeSource(cdn, [FakeDepot({"skill": _skill()}, gid=4)])
    auth = _QrAuth()
    auth.approved.set()
    from cdumm.steam_fetch.fetcher import Fetcher
    assert Fetcher(src, table, tmp_path / "probe", policies=[]).fetch(
        table.rows[0], ["skill"], ["windows"]).ok
    cdn.srv.sick, cdn.srv.sick_for = 503, cdn.requests[-1]
    dlg = _dialog(qtbot, tmp_path / "bank", table, _Store(), auth,
                  lambda t: src)
    yield dlg, cdn, auth
    dlg.reject()
    cdn.close()
    qtbot.waitUntil(_idle, timeout=10000)


def test_a_failed_part_is_tried_again_without_a_new_sign_in(qtbot, tmp_path,
                                                            unwell):
    dlg, cdn, auth = unwell
    notes = []
    dlg.go.click()
    qtbot.waitUntil(lambda: dlg._fetch is not None, timeout=10000)
    dlg._fetch.trouble.connect(
        lambda t: notes.append(dlg.fetch_note.text()))
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_RETRY,
                    timeout=20000)
    assert any("busy (HTTP 503)" in n for n in notes) and notes[-1] == ""
    assert "HTTP 503" in dlg.retry_text.toPlainText()
    assert "still signed in" in dlg.retry_note.text()
    assert auth.revoked == []
    cdn.srv.sick = None
    dlg.retry_btn.click()
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                    timeout=20000)
    assert "fetched skill" in dlg.done_text.toPlainText()
    assert "later" not in dlg.done_text.toPlainText()
    assert auth.revoked == ["tok-of-player"]       # once, at the very end
    assert auth.over is not None                   # over that connection
    assert dlg.apply_again.isVisibleTo(dlg)


@pytest.mark.parametrize("how", ["finish", "time", "close"])
def test_not_trying_again_signs_out(qtbot, monkeypatch, unwell, how):
    from cdumm.gui import steam_fetch_dialog as D
    dlg, _cdn, auth = unwell
    if how == "time":
        monkeypatch.setattr(D, "RETRY_WAIT_S", 0.3)
    dlg.go.click()
    if how != "time":
        qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_RETRY,
                        timeout=20000)
    if how == "close":
        dlg.reject()
        qtbot.waitUntil(_idle, timeout=10000)
    else:
        if how == "finish":
            dlg.finish_btn.click()
        qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                        timeout=20000)
        assert "run Apply again later" in dlg.done_text.toPlainText()
    assert auth.revoked == ["tok-of-player"]


@pytest.mark.parametrize("when", ["fetching", "asking"])
@pytest.mark.parametrize("revokes", [True, False])
def test_a_sign_out_that_fails_after_closing_is_shown(
        qtbot, unwell, boxes, when, revokes):
    dlg, _cdn, auth = unwell
    auth.revokes, auth.how = revokes, "failed"
    dlg.go.click()
    page = dlg.PAGE_RETRY if when == "asking" else dlg.PAGE_FETCH
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == page, timeout=20000)
    dlg.reject()
    qtbot.waitUntil(_idle, timeout=10000)
    assert auth.revoked == ["tok-of-player"]
    if revokes:
        assert boxes() == []
    else:
        text, = boxes()
        assert "still works" in text and "Authorized Devices" in text


def test_the_box_comes_without_a_reference_to_the_dialog(
        qtbot, tmp_path, table, boxes):
    """``offer_fetch`` drops the dialog once it has closed."""
    import gc
    import threading

    from cdumm.gui.steam_fetch_dialog import SteamFetchDialog
    gate = threading.Event()
    auth = _QrAuth(revokes=False)
    auth.approved.set()

    def open_and_close():
        dlg = SteamFetchDialog([_need("Skill tweak for 1.13")],
                               bank=tmp_path, table=table,
                               token_store=_Store(), auth=auth,
                               source_factory=lambda t: gate.wait(10))
        dlg._qr_ok = True
        dlg.go.click()
        qtbot.waitUntil(lambda: dlg._fetch is not None, timeout=10000)
        dlg.reject()
    open_and_close()
    gc.collect()
    gate.set()
    qtbot.waitUntil(_idle, timeout=10000)
    assert len(boxes()) == 1


def test_stop_is_off_while_it_signs_out(qtbot, tmp_path, table):
    import threading
    gate = threading.Event()

    class Slow(_QrAuth):
        def revoke(self, t, session=None):
            gate.wait(10)
            return super().revoke(t, session)
    auth = Slow()
    auth.approved.set()
    dlg = _dialog(qtbot, tmp_path, table, _Store(), auth)
    dlg.go.click()
    qtbot.waitUntil(lambda: "Signing out" in dlg.fetch_text.text(),
                    timeout=10000)
    qtbot.waitUntil(lambda: not dlg.stop_btn.isEnabled(), timeout=2000)
    assert dlg.pages.currentIndex() == dlg.PAGE_FETCH
    gate.set()
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                    timeout=10000)
    dlg._start_fetch(None)
    assert dlg.stop_btn.isEnabled()
    qtbot.waitUntil(_idle, timeout=10000)


def test_stop_offers_apply_again_only_for_saved_tables(qtbot, tmp_path,
                                                       table):
    cdn = CdnServer()
    item = tuple(zlib.decompress((FIX / f"iteminfo.{x}.zlib").read_bytes())
                 for x in ("pabgb", "pabgh"))
    src = FakeSource(cdn, [FakeDepot({"iteminfo": item, "skill": _skill()},
                                     gid=4)])
    needs = [_need("Skill tweak for 1.13"),
             {**_need("tweak for 1.13", 2), "stem": "iteminfo",
              "game_file": "gamedata/iteminfo.pabgb"}]
    try:
        for part, saved in (("(1 of 2)", False), ("(2 of 2)", True)):
            bank = tmp_path / part[1]
            auth = _QrAuth()
            auth.approved.set()
            dlg = _dialog(qtbot, bank, table, _Store(), auth, lambda t: src,
                          needs=needs)
            dlg.go.click()
            qtbot.waitUntil(lambda d=dlg: d._fetch is not None,
                            timeout=10000)
            w = dlg._fetch
            tell = w._tell

            def told(sig, *a, w=w, tell=tell, part=part):
                if a and isinstance(a[0], str) and part in a[0]:
                    w.cancel.set()       # Stop, exactly then
                tell(sig, *a)
            w._tell = told
            qtbot.waitUntil(lambda d=dlg: d.pages.currentIndex()
                            == d.PAGE_DONE, timeout=20000)
            text = dlg.done_text.toPlainText()
            assert "Cancelled" in text
            assert ("did fetch iteminfo" in text) == saved
            assert dlg.apply_again.isVisibleTo(dlg) == saved
            assert bool(list(bank.rglob("iteminfo.pabgb.zlib"))) == saved
    finally:
        cdn.close()


def test_the_dialog_says_when_nothing_happens(qtbot, tmp_path, table):
    import threading
    gate = threading.Event()
    dlg = _dialog(qtbot, tmp_path, table, _NoStore, None,
                  lambda t: gate.wait(10))
    dlg._quiet.setInterval(50)
    dlg.go.click()
    qtbot.waitUntil(lambda: "Still waiting" in dlg.fetch_note.text(),
                    timeout=5000)
    dlg._on_progress("Downloading…", 0, 1)          # news again
    assert dlg.fetch_note.text() == ""
    gate.set()
    qtbot.waitUntil(_idle, timeout=10000)


def test_the_translation_files_hold_the_english_the_code_has():
    """``_t`` prefers en.json, so a text changed in one place only would
    show the old one; and the German has the same placeholders."""
    import ast
    import json
    import re

    from cdumm.gui import steam_fetch_dialog as D
    from cdumm.i18n import TRANSLATIONS_DIR
    en, de = (json.loads((TRANSLATIONS_DIR / f"{x}.json").read_text("utf-8"))
              for x in ("en", "de"))
    code = {}
    for n in ast.walk(ast.parse(Path(D.__file__).read_text("utf-8"))):
        if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "_t":
            code[n.args[0].value] = n.args[1].value
    keys = {k for k in en if k.startswith("steam_fetch.")}
    assert len(keys) > 10 and keys <= set(code)
    for k in keys:
        assert en[k] == code[k], k
        assert set(re.findall(r"{\w+}", en[k])) == set(
            re.findall(r"{\w+}", de[k])), k


@pytest.mark.parametrize(("how", "says"), [
    ("ended", "no longer works"), ("failed", "still works"),
    ("unknown", "couldn't find out"), ("done", None)])
def test_the_sign_out_note_says_only_what_is_known(qtbot, tmp_path, table,
                                                   how, says):
    auth = _QrAuth(revokes=how == "done")
    auth.how = how
    auth.approved.set()
    dlg = _dialog(qtbot, tmp_path, table, _Store(), auth)
    dlg.go.click()
    qtbot.waitUntil(lambda: dlg.pages.currentIndex() == dlg.PAGE_DONE,
                    timeout=10000)
    text = dlg.done_text.toPlainText()
    assert ("Steam mobile app" in text and "Steam's website" in text
            and "CDUMM (Crimson Desert mod manager)" in text) == bool(says)
    if says:
        assert says in text


def test_the_sign_out_note_is_translated(monkeypatch):
    from cdumm import i18n
    from cdumm.gui import steam_fetch_dialog as D
    monkeypatch.setattr(i18n, "_strings", i18n._load_file("de"))
    monkeypatch.setattr(i18n, "_fallback", i18n._load_file("en"))
    text = D._revoke_failed_text("failed")
    assert "Steam-App" in text and "CDUMM (Crimson Desert mod" in text
