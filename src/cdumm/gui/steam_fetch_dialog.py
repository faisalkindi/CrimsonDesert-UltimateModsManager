"""After Apply: offer to fetch old game versions' tables from Steam.

Apply refuses a JSON byte-patch mod made for an older game when CDUMM
holds no copy of that game's table (``R-NOSOURCE``), or when a game
version CDUMM doesn't hold could read the mod differently
(``R-UNHELD``). This dialog lists what fetching would get (game
versions, tables, the mods they are for, a size estimate), signs the
player in to Steam with their own account, downloads just those
tables into CDUMM's source bank (``steam_fetch``), and offers to Apply
again. Nothing is written to the game folder.

It opens by itself once per mod and table (:func:`offer_fetch`); after
that, from the "Fetch old game data" button beside the refusal and on the
mod's card (:func:`open_fetch`).

Sign-in: the Steam mobile app's QR code when ``segno`` is installed,
else (or by choice) name and password plus Steam Guard. CDUMM never
stores the password; the sign-in token is kept only for this fetch
unless the player ticks "Stay signed in" (offered only when the OS
credential store is available), and is revoked otherwise.

Threads: sign-in, fetch and sign-out run in worker threads, and the GUI
thread never waits for one while CDUMM runs. A worker the dialog lets go
of (Cancel, a new sign-in, closing the dialog) is told to stop,
disconnected, and kept in ``_LIVE`` until it ends. Tokens that arrive for
a sign-in the player has let go of are revoked, never used. The fetch
worker revokes the sign-in (when the player didn't choose to stay signed
in) and drops its secrets from the log scrubber itself, after its last use
of the session. When Steam's servers let part of a fetch down, it first
asks whether to try again, still signed in, for up to ``RETRY_WAIT_S``. A
sign-out that fails after the dialog has closed is shown in a message box.
Quitting CDUMM stops them all and waits a few seconds for the sign-out
(:func:`shutdown`).
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from PySide6.QtCore import QCoreApplication, QObject, Qt, QTimer, Signal
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QTabWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from cdumm.steam_fetch import redact
from cdumm.steam_fetch.errors import SteamFetchError

logger = logging.getLogger(__name__)

__all__ = ["SteamFetchDialog", "offer_fetch", "open_fetch"]


def _t(key: str, default: str, **kw) -> str:
    """``tr(key)`` when a translation exists, else the English text."""
    try:
        from cdumm.i18n import tr
        got = tr(key, **kw)
        if got != key:
            return got
    except Exception:
        logger.debug("ignored", exc_info=True)
    return default.format(**kw) if kw else default


def _mb(n: int) -> str:
    return f"{max(n, 0) / 1_000_000:.0f} MB" if n >= 1_000_000 \
        else f"{max(n, 0) / 1000:.0f} kB"


# ── workers ─────────────────────────────────────────────────────────────

#: Every worker that hasn't ended yet, the ones the dialog let go of
#: included (see the module docstring). Only the GUI thread changes it.
_LIVE: set = set()

#: Message boxes that are open.
_BOXES: set = set()

#: How long quitting CDUMM waits for workers, in seconds: first for each to
#: end by itself, then in all, while it signs out for those that are stuck.
QUIT_GRACE_S = 2.0
QUIT_LIMIT_S = 10.0

#: How long a fetch that got only a part waits, signed in, for the player to
#: choose another try, in seconds.
RETRY_WAIT_S = 300.0
#: After this many milliseconds without news the dialog says it is waiting.
QUIET_MS = 8000


class _Worker(QObject):
    """Runs :meth:`run` on a daemon thread. The object lives on the GUI
    thread, so its signals are delivered there. Not a ``QThread``: Qt
    aborts CDUMM when one is destroyed while it runs, and a Steam call that
    is waiting for an answer can't be interrupted when the player quits."""

    finished = Signal()

    def __init__(self) -> None:
        super().__init__()
        self._thread: threading.Thread | None = None
        self._quitting = False
        #: the dialog, kept until this ends: it says that a sign-out failed
        self.owner: QDialog | None = None
        self.finished.connect(self._reap)

    def start(self) -> None:
        app = QCoreApplication.instance()
        if app is not None and not app.property("_cdumm_steam_quit"):
            app.setProperty("_cdumm_steam_quit", True)
            app.aboutToQuit.connect(shutdown)
        _LIVE.add(self)
        self._thread = threading.Thread(target=self._main, daemon=True,
                                        name=type(self).__name__)
        self._thread.start()

    def _main(self) -> None:
        try:
            self.run()
        except Exception:
            logger.warning("a Steam worker failed", exc_info=True)
        finally:
            self._tell(self.finished)

    def run(self) -> None:
        raise NotImplementedError

    def _tell(self, signal, *args) -> None:
        """Emit ``signal`` unless CDUMM is quitting."""
        if self._quitting:
            return
        try:
            signal.emit(*args)
        except RuntimeError:             # Qt has deleted the object
            logger.debug("ignored", exc_info=True)

    def _reap(self) -> None:
        self.wait()                      # it has nothing left to do
        _LIVE.discard(self)

    def isRunning(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def wait(self, ms: float | None = None) -> bool:
        """Whether it ended, after at most ``ms`` milliseconds."""
        if self._thread is not None:
            self._thread.join(None if ms is None else max(ms, 0) / 1000)
        return not self.isRunning()

    def let_go(self) -> None:
        """Ask it to stop. Never waits."""

    def sign_out_now(self) -> None:
        """Quitting, and it is stuck: end the sign-in it holds, if any."""

    def unfinished(self) -> bool:
        """Quitting: whether a sign-in may be left behind."""
        return self.isRunning()


def _retire(worker: _Worker | None) -> None:
    """Stop listening to ``worker`` and tell it to stop. It stays alive in
    ``_LIVE`` until it ends, and may still say that signing out failed."""
    if worker is None:
        return
    for name in ("challenge", "need_code", "approve", "code_wrong", "done",
                 "failed", "progress", "trouble", "ask", "signing_out",
                 "finished_with"):
        sig = getattr(worker, name, None)
        if sig is None:
            continue
        try:
            sig.disconnect()
        except (RuntimeError, TypeError):
            pass
    worker.let_go()


def shutdown() -> None:
    """CDUMM is quitting (``aboutToQuit``): stop every worker and give it a
    moment to end and sign out. One that is still waiting for Steam is left
    behind, its sign-in ended for it, and dies with the process."""
    if not _LIVE:
        return
    start = time.monotonic()

    def wait_all(until: float) -> bool:
        # letting go of a sign-in can start a sign-out: look again
        return all(w.wait((until - time.monotonic()) * 1000)
                   for w in list(_LIVE))
    for w in list(_LIVE):
        w._quitting = True
        w.let_go()
    if wait_all(start + QUIT_GRACE_S):
        return
    outs = [threading.Thread(target=w.sign_out_now, daemon=True)
            for w in list(_LIVE) if w.isRunning()]
    for t in outs:
        t.start()
    until = start + QUIT_LIMIT_S
    for t in outs:
        t.join(max(until - time.monotonic(), 0))
    for w in list(_LIVE):
        while w.unfinished() and time.monotonic() < until:
            w.wait(50)
        if w.unfinished():
            logger.warning("CDUMM quit while Steam was still answering; a "
                           "sign-in may be left on the account's device "
                           "list")


def _revoke_quietly(auth, tokens, session=None) -> str:
    """A ``steam_fetch.auth.SignOut``."""
    from cdumm.steam_fetch.auth import SignOut
    try:
        return auth.revoke(tokens, session)
    except Exception:
        logger.warning("Steam sign-out failed", exc_info=True)
        return SignOut.UNKNOWN


class _RevokeWorker(_Worker):
    """Signs ``tokens`` out of Steam; ``revoke_failed(SignOut)`` when Steam
    didn't confirm it. ``secrets``: the scrubber scope the tokens are in."""

    revoke_failed = Signal(str)

    def __init__(self, auth, tokens, secrets: redact.Scope):
        super().__init__()
        self.auth = auth
        self.tokens = tokens
        self.secrets = secrets
        self.for_worker = None

    def run(self) -> None:
        with self.secrets:
            how = _revoke_quietly(self.auth, self.tokens)
        self.secrets.close()
        if how != "done":
            self._tell(self.revoke_failed, how)


class _SignInWorker(_Worker):
    """Starts a sign-in (QR or password) and polls until Steam approves.
    Emits ``challenge(url)`` for a QR code; ``need_code(code type,
    approval type or 0)`` when a Steam Guard code may be typed (the
    approval type names the other way Steam allows); ``approve(type)``
    when only approving in the app or by e-mail works; ``code_wrong
    (text)`` when Steam turned a code down (the player may type another);
    then ``done()``, after which :meth:`take` gives the tokens, or
    ``failed(text)``. Steam is polled the whole time, so an approval in the
    app works while the code field shows.

    The tokens go to exactly one place: whoever calls :meth:`take`, or,
    when the worker is let go before that, back to Steam to be revoked
    (``revoke_failed(SignOut)`` when Steam didn't confirm that)."""

    challenge = Signal(str)
    need_code = Signal(int, int)
    approve = Signal(int)
    code_wrong = Signal(str)
    done = Signal()
    failed = Signal(str)
    revoke_failed = Signal(str)

    def __init__(self, auth, *, account: str = "", password: str = "",
                 remember: bool = False):
        super().__init__()
        self.auth = auth
        self.account = account
        self._password = password
        self.remember = remember
        self.secrets = redact.Scope()
        self.stop = threading.Event()
        self._code: tuple[str, int] | None = None
        self._code_ready = threading.Event()
        self._lock = threading.Lock()
        self._tokens = None

    def give_code(self, code: str, code_type: int) -> None:
        self._code = (code, code_type)
        self._code_ready.set()

    def take(self):
        """The tokens, once; None before ``done`` or after
        :meth:`let_go`."""
        with self._lock:
            t, self._tokens = self._tokens, None
        return t

    def let_go(self) -> None:
        with self._lock:
            self.stop.set()
            t, self._tokens = self._tokens, None
        if t is not None:
            w = _RevokeWorker(self.auth, t, self.secrets)
            w.for_worker = self          # alive until its signal is through
            w.revoke_failed.connect(self.revoke_failed)
            w.start()

    def run(self) -> None:
        with self.secrets:
            t = self._sign_in()
            if t is not None:
                with self._lock:
                    wanted = not self.stop.is_set()
                    if wanted:
                        self._tokens = t
                if wanted:
                    self._tell(self.done)
                    return               # the scope goes with the tokens
                how = _revoke_quietly(self.auth, t)
                if how != "done":
                    self._tell(self.revoke_failed, how)
        self.secrets.close()

    def _sign_in(self):
        try:
            if self.account:
                s = self.auth.begin_credentials(self.account, self._password,
                                                remember=self.remember)
                self._password = ""
                ct = s.needs_code()
                ap = s.approval() or 0
                if ct is not None:
                    self._tell(self.need_code, ct, ap)
                elif ap:
                    self._tell(self.approve, ap)
            else:
                s = self.auth.begin_qr()
                self._tell(self.challenge, s.challenge_url)
            last = s.challenge_url
            interval = max(s.interval, 1.0)
            next_poll = time.monotonic() + interval
            while not self.stop.wait(0.2):
                if self._code_ready.is_set():
                    self._code_ready.clear()
                    got, self._code = self._code, None
                    if got and got[0].strip():
                        try:
                            self.auth.submit_code(s, got[0], got[1])
                        except SteamFetchError as exc:
                            if exc.kind != "badcode":
                                raise
                            self._tell(self.code_wrong,
                                       redact.redact(exc.message()))
                            continue
                        next_poll = 0.0
                if time.monotonic() < next_poll:
                    continue
                next_poll = time.monotonic() + interval
                t = self.auth.poll(s)
                if t is not None:
                    return t
                if s.challenge_url != last:
                    last = s.challenge_url
                    self._tell(self.challenge, last)
        except SteamFetchError as exc:
            self._tell(self.failed, redact.redact(exc.message()))
        except Exception:
            logger.warning("Steam sign-in failed", exc_info=True)
            self._tell(self.failed, _t("steam_fetch.signin_failed",
                                       "Steam sign-in didn't work."))
        finally:
            self._password = ""
        return None


class _FetchWorker(_Worker):
    """Runs the fetch. When Steam's servers didn't deliver all of it, emits
    ``ask(results)`` and waits, still signed in, for :meth:`answer`. Then it
    ends the session: revokes the token, over the session, when ``end_session`` is given (the player didn't choose to stay
    signed in), closes it, and drops this sign-in's secrets (``secrets``) from the
    scrubber. Emits ``finished_with(results, error, note)``; ``note`` says
    when the sign-out didn't go through, a saved sign-in no longer works, or
    a later Apply may get the rest. ``trouble`` carries a
    ``steam_fetch.net.Trouble`` while a server lets it wait, then None;
    ``signing_out`` says that Stop can't do anything any more, and
    ``revoke_failed(SignOut)`` what ``note`` says about the sign-out, also
    to a dialog that has let it go."""

    progress = Signal(str, int, int)
    trouble = Signal(object)
    ask = Signal(list)
    signing_out = Signal()
    revoke_failed = Signal(str)
    finished_with = Signal(list, str, str)

    def __init__(self, open_source, plan, table, bank: Path,
                 oses: list[str], *, end_session=None,
                 secrets: redact.Scope | None = None, on_stale_token=None):
        super().__init__()
        self.open_source = open_source
        self.plan = plan
        self.table = table
        self.bank = bank
        self.oses = oses
        self.cancel = threading.Event()
        self.end_session = end_session
        self.secrets = secrets or redact.Scope()
        self.on_stale_token = on_stale_token
        self._replied = threading.Event()
        self._again = False
        self._end_lock = threading.Lock()
        self._ended: str | None = None

    def let_go(self) -> None:
        self.cancel.set()

    def answer(self, again: bool) -> None:
        """The player's reply to ``ask``."""
        self._again = again
        self._replied.set()

    def say_trouble(self, trouble) -> None:
        self._tell(self.trouble, trouble)

    def _try_again(self, got: list) -> bool:
        self._again = False
        self._replied.clear()
        self._tell(self.ask, list(got))
        until = time.monotonic() + RETRY_WAIT_S
        while not self._replied.wait(0.1):
            if self.cancel.is_set() or time.monotonic() > until:
                return False
        return self._again

    def sign_out_now(self) -> None:
        self._sign_out()

    def unfinished(self) -> bool:
        # once signed out, an unfinished download is worth no wait
        return self.isRunning() and self._ended is None

    def _sign_out(self, session=None) -> str:
        """Revoke the token, once, over ``session`` if there is one; a
        ``SignOut``."""
        with self._end_lock:
            if self._ended is None:
                self._ended = ("done" if self.end_session is None
                               else self.end_session(session))
            return self._ended

    def run(self) -> None:
        with self.secrets:
            got, error, note = self._fetch()
            error = redact.redact(error)
        self.secrets.close()
        self._tell(self.finished_with, got, error, note)

    def _fetch(self) -> tuple[list, str, str]:
        from cdumm.steam_fetch.fetcher import RETRYABLE, PlanRun
        src = None
        got, error, notes = [], "", []
        try:
            self._tell(self.progress, _t("steam_fetch.connecting",
                                         "Connecting to Steam…"), 0, 0)
            try:
                src = self.open_source(self)
            except SteamFetchError as exc:
                if exc.kind == "token" and self.on_stale_token is not None:
                    self.on_stale_token()
                    notes.append(_t(
                        "steam_fetch.stale_token",
                        "Your saved Steam sign-in no longer works, so CDUMM "
                        "forgot it; sign in again."))
                raise
            run = PlanRun(src, self.table, self.bank, self.plan, self.oses,
                          cancel=self.cancel, notice=self.say_trouble,
                          progress=lambda t, d, n: self._tell(
                              self.progress, t, d, n))
            got = run.run()
            while run.can_retry and self._try_again(got):
                got = run.run()
            if run.can_retry:
                notes.append(_later_text())
        except SteamFetchError as exc:
            error = exc.message()
            if exc.kind in RETRYABLE:
                notes.append(_later_text())
        except Exception:
            logger.warning("Steam fetch failed", exc_info=True)
            error = _t("steam_fetch.failed", "The fetch didn't work.")
        finally:
            if self.end_session is not None:
                self._tell(self.progress, _t("steam_fetch.signing_out",
                                             "Signing out of Steam…"), 0, 0)
                self._tell(self.signing_out)
            how = self._sign_out(src)
            if src is not None:
                try:
                    src.close()
                except Exception:
                    logger.debug("ignored", exc_info=True)
            if how != "done":
                notes.append(_revoke_failed_text(how))
                self._tell(self.revoke_failed, how)
        return got, error, "\n".join(notes)


def _later_text() -> str:
    return _t("steam_fetch.later",
              "You can get the rest later with “Fetch old game data” on "
              "the mod's card. CDUMM then asks Steam only for the tables it "
              "doesn't have.")


def _trouble_text(t) -> str:
    """What a ``steam_fetch.net.Trouble`` means, in one line."""
    if t.why == "HTTP 429" or t.why.startswith("HTTP 5"):
        text = _t("steam_fetch.trouble_busy",
                  "Steam's servers are busy ({why}); trying another one "
                  "(try {n} of {of}).", why=t.why, n=t.next_try, of=t.tries)
    elif t.why == "no answer":
        text = _t("steam_fetch.trouble_silent",
                  "A Steam server isn't answering; trying another one "
                  "(try {n} of {of}).", n=t.next_try, of=t.tries)
    else:
        text = _t("steam_fetch.trouble_other",
                  "A Steam server didn't deliver ({why}); trying another one "
                  "(try {n} of {of}).", why=t.why, n=t.next_try, of=t.tries)
    if t.pause >= 1:
        text += " " + _t("steam_fetch.trouble_wait",
                         "Waiting {s} seconds first.", s=round(t.pause))
    return text


def _revoke_failed_text(how: str) -> str:
    """What CDUMM knows (a ``SignOut`` other than ``DONE``), and where the
    player can see and remove the device. The mobile app, because a tester
    could remove a single device there but not in the desktop app."""
    from cdumm.steam_fetch.auth import SignOut
    if how == SignOut.ENDED:
        text = _t("steam_fetch.signout_ended",
                  "This Steam sign-in no longer works, but Steam didn't say "
                  "whether CDUMM is still on your account's device list.")
    elif how == SignOut.FAILED:
        text = _t("steam_fetch.signout_failed",
                  "CDUMM couldn't sign out of Steam: the sign-in still "
                  "works.")
    else:
        text = _t("steam_fetch.signout_unknown",
                  "CDUMM couldn't find out whether it is signed out of "
                  "Steam.")
    return text + " " + _t(
        "steam_fetch.signout_where",
        "You can check and remove it in the Steam mobile app: Steam Guard → "
        "gear icon → Authorized Devices, listed as “{device}”. Steam's "
        "website shows the list too: Account details → Security & Devices.",
        device=_device())


def _plain_label(text: str = "", *, wrap: bool = False) -> QLabel:
    """A label that never reads its text as HTML: mod names, account names
    and Steam's answers come from outside CDUMM."""
    lab = QLabel()
    lab.setTextFormat(Qt.TextFormat.PlainText)
    lab.setWordWrap(wrap)
    lab.setText(text)
    return lab


def _show_box(title: str, text: str, parent: QWidget | None) -> None:
    """A message box that doesn't stop the player from going on."""
    box = QMessageBox(QMessageBox.Icon.Warning, title, "",
                      QMessageBox.StandardButton.Ok, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText(text)
    box.setModal(False)
    box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
    _BOXES.add(box)
    box.finished.connect(lambda _r: _BOXES.discard(box))
    box.show()


# ── the dialog ──────────────────────────────────────────────────────────

class SteamFetchDialog(QDialog):
    """``exec()`` returns Accepted when the player asked to Apply again
    after a fetch that got at least one table."""

    PAGE_PLAN, PAGE_SIGNIN, PAGE_FETCH, PAGE_DONE, PAGE_RETRY = range(5)

    def __init__(self, needs: list, parent=None, *, bank: Path | None = None,
                 table=None, source_factory=None, auth=None,
                 token_store=None):
        """``needs``: ``FetchNeed`` dicts from Apply. ``source_factory
        (tokens) -> DepotSource`` and ``auth`` are injectable for tests;
        by default the real Steam session and web sign-in are used."""
        super().__init__(parent)
        from cdumm.steam_fetch.bank import default_bank_dir
        from cdumm.steam_fetch.builds import load_builds
        from cdumm.steam_fetch.plan import FetchNeed, os_order
        from cdumm.steam_fetch.session import TokenStore
        self.setWindowTitle(_t("steam_fetch.title",
                               "Fetch old game data from Steam"))
        self.setMinimumWidth(560)
        redact.install_handlers()
        self.bank = Path(bank) if bank is not None else default_bank_dir()
        self.table = table or load_builds(self.bank)
        self.needs = [n if isinstance(n, FetchNeed) else FetchNeed.from_dict(n)
                      for n in needs]
        self.oses = os_order()
        self._source_factory = source_factory
        self._auth = auth
        self._store = token_store or TokenStore
        self._remember = False
        self._signin: _SignInWorker | None = None
        self._fetch: _FetchWorker | None = None
        self.results: list = []
        self.picked: dict[int, str] = {}

        self._closed = False
        self.notice = _plain_label(wrap=True)
        self.notice.setVisible(False)
        self.pages = QStackedWidget()
        lay = QVBoxLayout(self)
        lay.addWidget(self.pages)
        lay.addWidget(self.notice)          # below every page
        self.pages.addWidget(self._plan_page())
        self.pages.addWidget(self._signin_page())
        self.pages.addWidget(self._fetch_page())
        self.pages.addWidget(self._done_page())
        self.pages.addWidget(self._retry_page())
        self._replan()

    # -- page 1: what would be fetched --------------------------------------

    def _plan_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        intro = QLabel(_t(
            "steam_fetch.intro",
            "Apply refused changes of byte-patch mods, because they may be "
            "for a game version whose data tables CDUMM doesn't have. It "
            "can download just those tables from Steam with your own Steam "
            "account (you own the game). They are kept in CDUMM's data "
            "folder; nothing in the game folder changes."))
        intro.setWordWrap(True)
        v.addWidget(intro)
        self.may_not = _plain_label(_t(
            "steam_fetch.may_not_help",
            "Fetching them may not make the mod work."), wrap=True)
        bold = self.may_not.font()
        bold.setBold(True)
        self.may_not.setFont(bold)
        v.addWidget(self.may_not)
        self.plan_text = QTextBrowser()
        self.plan_text.setOpenLinks(False)
        v.addWidget(self.plan_text, 1)
        self.unknown_box = QWidget()
        self.unknown_form = QFormLayout(self.unknown_box)
        v.addWidget(self.unknown_box)
        self.every = QCheckBox(_t(
            "steam_fetch.every",
            "For mods that don't say their game version, check every "
            "version CDUMM knows (larger download)"))
        self.every.toggled.connect(self._replan)
        v.addWidget(self.every)
        self.signed_as = _plain_label()
        v.addWidget(self.signed_as)
        from cdumm.steam_fetch.depot import have_zstd
        self.no_zstd = _plain_label(_t(
            "steam_fetch.no_zstd",
            "This copy of CDUMM has no zstd decoder. If Steam sends these "
            "files zstd-compressed, the fetch stops and saves nothing, and "
            "you need an updated CDUMM."), wrap=True)
        self.no_zstd.setVisible(not have_zstd())
        v.addWidget(self.no_zstd)
        row = QHBoxLayout()
        self.sign_out = QPushButton(_t("steam_fetch.sign_out", "Sign out"))
        self.sign_out.clicked.connect(self._on_sign_out)
        row.addWidget(self.sign_out)
        row.addStretch(1)
        self.not_now = QPushButton(_t("steam_fetch.not_now", "Not now"))
        self.not_now.clicked.connect(self.reject)
        self.go = QPushButton(_t("steam_fetch.go", "Fetch from Steam"))
        self.go.setDefault(True)
        self.go.clicked.connect(self._on_go)
        row.addWidget(self.not_now)
        row.addWidget(self.go)
        v.addLayout(row)
        from cdumm.steam_fetch.plan import offer_plan
        for n in offer_plan(self.needs, self.table, self.bank).unknown:
            self._add_picker(n)
        self.unknown_box.setVisible(self.unknown_form.rowCount() > 0)
        self.every.setVisible(self.unknown_form.rowCount() > 0)
        self._show_signed_in()
        return w

    def _add_picker(self, need) -> None:
        """A version list for a mod that names none: the versions that can
        be fetched and whose table (any the mod changes) isn't here yet."""
        from cdumm.steam_fetch.plan import open_rows
        if any(r == need.mod_id for r in getattr(self, "_pickers", {})):
            return
        self._pickers = getattr(self, "_pickers", {})
        cb = QComboBox()
        cb.addItem(_t("steam_fetch.pick_none", "(not sure: skip)"), "")
        rows = open_rows([n for n in self.needs if n.mod_id == need.mod_id],
                         self.table, self.bank)
        for r in reversed(rows):
            cb.addItem(r.label, r.version)
        cb.currentIndexChanged.connect(self._replan)
        self._pickers[need.mod_id] = cb
        self.unknown_form.addRow(_plain_label(
            _t("steam_fetch.pick_for", "Game version for “{mod}”:",
               mod=need.mod_name)), cb)

    def _replan(self, *_a) -> None:
        from cdumm.steam_fetch.plan import estimate, held_index, offer_plan
        self.picked = {mid: cb.currentData() for mid, cb in
                       getattr(self, "_pickers", {}).items()
                       if cb.currentData()}
        self.plan = offer_plan(self.needs, self.table, self.bank,
                               picked=self.picked,
                               every_version=self.every.isChecked())
        size = estimate(self.plan, held_index(self.bank))
        lines = []
        for b in self.plan.builds:
            mods = ", ".join(sorted(b.mods))
            lines.append(f"<li><b>{_html(b.row.label)}</b>: "
                         f"{_html(', '.join(sorted(b.stems)))} "
                         f"<span style='color:gray'>(for {_html(mods)})"
                         f"</span></li>")
        html = ""
        if lines:
            html += (f"<p>{_t('steam_fetch.will_get', 'CDUMM would fetch:')}"
                     f"</p><ul>{''.join(lines)}</ul><p>"
                     + _t("steam_fetch.size", "About {size} to download.",
                          size=_mb(size)) + "</p>")
        seen = set()
        for need, v, why in self.plan.unreachable:
            if (v, why) in seen:
                continue
            seen.add((v, why))
            html += ("<p style='color:gray'>"
                     + _html(_t("steam_fetch.unreachable",
                                "Game {v}: {why}.", v=v, why=why)) + "</p>")
        if not lines:
            if getattr(self, "_pickers", None):
                html += "<p>" + _t("steam_fetch.nothing",
                                   "Nothing to fetch yet: pick a game "
                                   "version above, or close this.") + "</p>"
            else:
                html += "<p>" + _t("steam_fetch.unfetchable",
                                   "CDUMM can't fetch any of these game "
                                   "versions from Steam yet.") + "</p>"
        self.plan_text.setHtml(html)
        self.go.setEnabled(bool(self.plan.builds))

    def _show_signed_in(self) -> None:
        who = None
        try:
            who = self._store.signed_in_as()
        except Exception:
            logger.debug("ignored", exc_info=True)
        self.signed_as.setVisible(bool(who))
        self.sign_out.setVisible(bool(who))
        if who:
            self.signed_as.setText(_t("steam_fetch.signed_in_as",
                                      "Signed in to Steam as {who}.",
                                      who=who))

    def _on_sign_out(self) -> None:
        t = None
        self.notice.setVisible(False)
        secrets = redact.Scope()
        try:
            with secrets:
                t = self._store.load()
            self._store.clear()
        except Exception:
            logger.debug("ignored", exc_info=True)
        if t is not None:
            # revoking can take Steam's whole timeout: never on the GUI
            # thread
            w = _RevokeWorker(self._web_auth(), t, secrets)
            w.owner = self
            w.revoke_failed.connect(self._on_revoke_failed)
            w.start()
        self._show_signed_in()

    def _on_revoke_failed(self, how: str) -> None:
        text = _revoke_failed_text(how)
        if self._closed:
            _show_box(self.windowTitle(), text, self.parentWidget())
            return
        self.notice.setText(text)
        self.notice.setVisible(True)

    def _on_fetch_revoke_failed(self, how: str) -> None:
        if self._closed:                 # else the last page says it
            self._on_revoke_failed(how)

    def _on_go(self) -> None:
        if self._source_factory is not None and self._auth is None:
            self._start_fetch(None)
            return
        t = None
        secrets = redact.Scope()
        try:
            with secrets:
                t = self._store.load()
        except Exception:  # noqa: BLE001 - a UI nicety must never crash the dialog
            t = None
        if t is not None:
            self._remember = True
            self._start_fetch(t, from_store=True, secrets=secrets)
            return
        self.pages.setCurrentIndex(self.PAGE_SIGNIN)
        if self._qr_ok:
            self._begin_qr()

    # -- page 2: sign in ----------------------------------------------------

    def _signin_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        note = QLabel(_t(
            "steam_fetch.signin_note",
            "Sign in with your Steam account. CDUMM sends your sign-in only "
            "to Steam and never saves your password. It shows up in your "
            "Steam account as “{device}”.", device=_device()))
        note.setWordWrap(True)
        v.addWidget(note)
        self.tabs = QTabWidget()
        # QR
        qr = QWidget()
        qv = QVBoxLayout(qr)
        self.qr_img = QLabel()
        self.qr_img.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.qr_img.setMinimumSize(240, 240)
        self.qr_help = QLabel(_t(
            "steam_fetch.qr_help",
            "In the Steam mobile app: Steam Guard → Scan a QR code. Then "
            "approve the sign-in."))
        self.qr_help.setWordWrap(True)
        qv.addWidget(self.qr_img)
        qv.addWidget(self.qr_help)
        self._qr_ok = _qr_image("test") is not None
        if not self._qr_ok:
            self.qr_help.setText(_t(
                "steam_fetch.no_qr",
                "This copy of CDUMM can't draw QR codes (the segno package "
                "is missing). Use your name and password instead."))
        self.tabs.addTab(qr, _t("steam_fetch.tab_qr", "Steam app (QR code)"))
        # name and password
        pw = QWidget()
        f = QFormLayout(pw)
        self.account = QLineEdit()
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        self.code = QLineEdit()
        self.code_label = QLabel(_t("steam_fetch.code",
                                    "Steam Guard code:"))
        self.code.setVisible(False)
        self.code_label.setVisible(False)
        f.addRow(_t("steam_fetch.account", "Steam account name:"),
                 self.account)
        f.addRow(_t("steam_fetch.password", "Password:"), self.password)
        f.addRow(self.code_label, self.code)
        self.pw_go = QPushButton(_t("steam_fetch.sign_in", "Sign in"))
        self.pw_go.clicked.connect(self._on_password)
        f.addRow(self.pw_go)
        self.tabs.addTab(pw, _t("steam_fetch.tab_password",
                                "Name and password"))
        if not self._qr_ok:
            self.tabs.setCurrentIndex(1)
        self.tabs.currentChanged.connect(self._on_tab)
        v.addWidget(self.tabs, 1)
        self.remember = QCheckBox(_t(
            "steam_fetch.remember",
            "Stay signed in (kept in your system's credential store)"))
        self.remember.setVisible(self._store.available())
        v.addWidget(self.remember)
        self.signin_status = _plain_label(wrap=True)
        v.addWidget(self.signin_status)
        row = QHBoxLayout()
        row.addStretch(1)
        back = QPushButton(_t("steam_fetch.cancel", "Cancel"))
        back.clicked.connect(self._cancel_signin)
        row.addWidget(back)
        v.addLayout(row)
        return w

    def _web_auth(self):
        if self._auth is None:
            from cdumm.steam_fetch.auth import WebAuth
            self._auth = WebAuth()
        return self._auth

    def _on_tab(self, i: int) -> None:
        self._stop_signin()
        if i == 0 and self._qr_ok:
            self._begin_qr()

    def _begin_qr(self) -> None:
        self._stop_signin()
        self._remember = False
        self.signin_status.setText(_t("steam_fetch.waiting",
                                      "Waiting for Steam…"))
        self._signin = _SignInWorker(self._web_auth())
        self._wire_signin()
        self._signin.start()

    def _on_password(self) -> None:
        if self._signin is not None and not self.code.isHidden() \
                and self.code.text().strip():
            self._signin.give_code(self.code.text(), self._code_type)
            self.code.clear()
            self.signin_status.setText(_t("steam_fetch.waiting",
                                          "Waiting for Steam…"))
            return
        acct = self.account.text().strip()
        pw = self.password.text()
        self.password.clear()
        if not acct or not pw:
            return
        self._stop_signin()
        self._remember = self.remember.isChecked()
        self.signin_status.setText(_t("steam_fetch.waiting",
                                      "Waiting for Steam…"))
        self._signin = _SignInWorker(self._web_auth(), account=acct,
                                     password=pw, remember=self._remember)
        del pw
        self._wire_signin()
        self._signin.start()

    def _wire_signin(self) -> None:
        s = self._signin
        s.owner = self
        s.challenge.connect(self._on_challenge)
        s.need_code.connect(self._on_need_code)
        s.approve.connect(self._on_approve)
        s.code_wrong.connect(self._on_code_wrong)
        s.done.connect(self._on_signed_in)
        s.failed.connect(self._on_signin_failed)
        s.revoke_failed.connect(self._on_revoke_failed)

    def _stale(self) -> bool:
        """Whether the signal being handled is from a sign-in the dialog
        has let go of: one already queued then is still delivered."""
        who = self.sender()
        return isinstance(who, _SignInWorker) and who is not self._signin

    def _on_signin_failed(self, text: str) -> None:
        if self._stale():
            return
        self.signin_status.setText(redact.redact(text))

    def _on_challenge(self, url: str) -> None:
        if self._stale():
            return
        img = _qr_image(url)
        if img is not None:
            self.qr_img.setPixmap(QPixmap.fromImage(img))

    def _on_need_code(self, code_type: int, approval: int = 0) -> None:
        if self._stale():
            return
        from cdumm.steam_fetch.auth import Guard
        self._code_type = code_type
        self.code.setVisible(True)
        self.code_label.setVisible(True)
        self.code.setFocus()
        if code_type == Guard.EMAIL_CODE:
            text = _t("steam_fetch.code_email",
                      "Enter the code Steam e-mailed you.")
        else:
            text = _t("steam_fetch.code_app",
                      "Enter the code from your Steam mobile app.")
        if approval == Guard.DEVICE_CONFIRMATION:
            text += " " + _t("steam_fetch.or_approve_app",
                             "Or approve the sign-in in the Steam mobile "
                             "app.")
        elif approval == Guard.EMAIL_CONFIRMATION:
            text += " " + _t("steam_fetch.or_approve_email",
                             "Or open the link in the e-mail Steam sent.")
        self.signin_status.setText(text)

    def _on_approve(self, approval: int) -> None:
        if self._stale():
            return
        from cdumm.steam_fetch.auth import Guard
        self.signin_status.setText(
            _t("steam_fetch.approve_email",
               "Open the link in the e-mail Steam sent you to approve the "
               "sign-in. CDUMM carries on by itself.")
            if approval == Guard.EMAIL_CONFIRMATION else
            _t("steam_fetch.approve_app",
               "Approve the sign-in in your Steam mobile app. CDUMM carries "
               "on by itself."))

    def _on_code_wrong(self, text: str) -> None:
        if self._stale():
            return
        self.code.setVisible(True)
        self.code_label.setVisible(True)
        self.code.setFocus()
        self.signin_status.setText(redact.redact(text))

    def _on_signed_in(self) -> None:
        w = self._signin
        tokens = w.take() if w is not None else None
        if tokens is None:               # let go of: they are being revoked
            return
        # what the box says now, whatever it said when the sign-in began
        self._remember = (self._store.available()
                          and self.remember.isChecked())
        self._stop_signin()
        self._start_fetch(tokens, secrets=w.secrets)

    def _stop_signin(self) -> None:
        """Tell the sign-in worker to stop and let go of it; never waits
        (it ends at its next check, at most one Steam call later)."""
        w, self._signin = self._signin, None
        _retire(w)
        self.code.setVisible(False)
        self.code_label.setVisible(False)

    def _cancel_signin(self) -> None:
        self._stop_signin()
        self._remember = False
        self.pages.setCurrentIndex(self.PAGE_PLAN)

    # -- page 3: fetching ---------------------------------------------------

    def _fetch_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.fetch_text = _plain_label(wrap=True)
        self.bar = QProgressBar()
        self.fetch_note = _plain_label(wrap=True)
        self._quiet = QTimer(self)
        self._quiet.setSingleShot(True)
        self._quiet.setInterval(QUIET_MS)
        self._quiet.timeout.connect(self._on_quiet)
        v.addWidget(self.fetch_text)
        v.addWidget(self.bar)
        v.addWidget(self.fetch_note)
        v.addStretch(1)
        row = QHBoxLayout()
        row.addStretch(1)
        self.stop_btn = QPushButton(_t("steam_fetch.stop", "Stop"))
        self.stop_btn.clicked.connect(self._on_stop)
        row.addWidget(self.stop_btn)
        v.addLayout(row)
        return w

    def _start_fetch(self, tokens, *, from_store: bool = False,
                     secrets: redact.Scope | None = None) -> None:
        if tokens is not None and self._remember and not from_store:
            try:
                self._remember = bool(self._store.save(tokens))
            except Exception:
                logger.debug("ignored", exc_info=True)
                self._remember = False
            if not self._remember:
                # not kept, so it is signed out after the fetch
                logger.warning("the Steam sign-in couldn't be kept in the "
                               "system's credential store")
                self._store.clear()
        self.pages.setCurrentIndex(self.PAGE_FETCH)
        self.bar.setRange(0, 0)
        self.stop_btn.setEnabled(True)
        self.stop_btn.setText(_t("steam_fetch.stop", "Stop"))
        end = None
        if tokens is not None and not self._remember:
            auth = self._web_auth()

            def end(session, a=auth, t=tokens):
                return _revoke_quietly(a, t, session)
        factory = self._source_factory
        table = self.table
        oses = self.oses
        store = self._store

        def open_source(worker, t=tokens):
            if factory is not None:
                return factory(t)
            from cdumm.steam_fetch.session import SteamSession
            return SteamSession(t, table.app, macos=oses[0] == "macos",
                                stopped=worker.cancel.is_set,
                                notice=worker.say_trouble)

        self._fetch = _FetchWorker(
            open_source, self.plan, self.table, self.bank, self.oses,
            end_session=end, secrets=secrets,
            on_stale_token=store.clear if from_store else None)
        self._fetch.progress.connect(self._on_progress)
        self._fetch.trouble.connect(self._on_trouble)
        self._fetch.ask.connect(self._on_ask)
        self._fetch.signing_out.connect(self._on_signing_out)
        self._fetch.owner = self
        self._fetch.revoke_failed.connect(self._on_fetch_revoke_failed)
        self._fetch.finished_with.connect(self._on_fetched)
        self.fetch_note.clear()
        self._quiet.start()
        self._fetch.start()

    def _on_progress(self, text: str, done: int, total: int) -> None:
        # after the player's answer, or the end of the wait for it
        self.pages.setCurrentIndex(self.PAGE_FETCH)
        self.fetch_text.setText(text)
        self._quiet.start()
        if self._quiet_note:
            self._note("")
        if total:
            self.bar.setRange(0, total)
            self.bar.setValue(done)
        else:
            self.bar.setRange(0, 0)

    #: whether :attr:`fetch_note` only says that nothing happens
    _quiet_note = False

    def _note(self, text: str, *, quiet: bool = False) -> None:
        self.fetch_note.setText(text)
        self._quiet_note = quiet

    def _on_trouble(self, trouble) -> None:
        self._note("" if trouble is None else _trouble_text(trouble))
        self._quiet.start()

    def _on_quiet(self) -> None:
        if self._fetch is not None and not self.fetch_note.text():
            self._note(_t("steam_fetch.still_waiting",
                          "Still waiting for Steam's servers…"), quiet=True)

    def _on_ask(self, results: list) -> None:
        """Steam's servers didn't deliver everything: try again now, while
        CDUMM is still signed in?"""
        w = self._fetch
        if w is None:
            return
        self._quiet.stop()
        self._note("")
        self.retry_text.setPlainText(redact.redact(
            "\n".join(r.summary() for r in results)))
        text = _t("steam_fetch.retry_kept",
                  "What arrived is kept: trying again only asks for the "
                  "rest.")
        if w.end_session is not None:
            text += " " + _t(
                "steam_fetch.retry_signed_in",
                "CDUMM is still signed in to Steam for this. It signs out "
                "when you click Finish or close this window, or by itself "
                "after {m} minutes.",
                m=round(RETRY_WAIT_S / 60))
        self.retry_note.setText(text)
        self.pages.setCurrentIndex(self.PAGE_RETRY)

    def _answer(self, again: bool) -> None:
        if self._fetch is not None:
            self.pages.setCurrentIndex(self.PAGE_FETCH)
            self.bar.setRange(0, 0)
            self._quiet.start()
            self._fetch.answer(again)

    def _on_stop(self) -> None:
        if self._fetch is not None:
            self._fetch.cancel.set()
            self.stop_btn.setEnabled(False)
            self.stop_btn.setText(_t("steam_fetch.stopping", "Stopping…"))

    def _on_signing_out(self) -> None:
        self.stop_btn.setEnabled(False)

    def _on_fetched(self, results: list, error: str, note: str = "") -> None:
        self.results = results
        w, self._fetch = self._fetch, None
        _retire(w)
        self._quiet.stop()
        lines = [r.summary() for r in results]
        if error:
            lines.append(error)
        if note:
            lines.append(note)
        self.done_text.setPlainText(redact.redact("\n".join(lines)))
        self.apply_again.setVisible(any(r.fetched for r in results))
        self.pages.setCurrentIndex(self.PAGE_DONE)
        self._show_signed_in()

    # -- page 4: done -------------------------------------------------------

    def _done_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.done_text = QTextBrowser()
        v.addWidget(self.done_text, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton(_t("steam_fetch.close", "Close"))
        close.clicked.connect(self.reject)
        self.apply_again = QPushButton(_t("steam_fetch.apply_again",
                                          "Apply again"))
        self.apply_again.setDefault(True)
        self.apply_again.clicked.connect(self.accept)
        row.addWidget(close)
        row.addWidget(self.apply_again)
        v.addLayout(row)
        return w

    # -- between: Steam's servers let it down --------------------------------

    def _retry_page(self) -> QWidget:
        w = QWidget()
        v = QVBoxLayout(w)
        self.retry_text = QTextBrowser()
        v.addWidget(self.retry_text, 1)
        self.retry_note = _plain_label(wrap=True)
        v.addWidget(self.retry_note)
        row = QHBoxLayout()
        row.addStretch(1)
        self.finish_btn = QPushButton(_t("steam_fetch.finish", "Finish"))
        self.finish_btn.clicked.connect(lambda: self._answer(False))
        self.retry_btn = QPushButton(_t("steam_fetch.try_again",
                                        "Try again"))
        self.retry_btn.setDefault(True)
        self.retry_btn.clicked.connect(lambda: self._answer(True))
        row.addWidget(self.finish_btn)
        row.addWidget(self.retry_btn)
        v.addLayout(row)
        return w

    def done(self, r: int) -> None:
        """Closing never waits: a running fetch is cancelled and left to
        end (and sign out) on its own thread."""
        self._closed = True
        self._stop_signin()
        w, self._fetch = self._fetch, None
        if w is not None:
            w.cancel.set()
            _retire(w)
        super().done(r)


def _device() -> str:
    from cdumm.steam_fetch.auth import DEVICE_NAME
    return DEVICE_NAME


def _html(s: str) -> str:
    import html
    return html.escape(str(s))


def _qr_image(text: str) -> QImage | None:
    """A QR code of ``text``, or None without ``segno``."""
    try:
        import segno
    except ImportError:
        return None
    import io
    buf = io.BytesIO()
    segno.make(text, error="m").save(buf, kind="png", scale=6, border=2)
    img = QImage()
    img.loadFromData(buf.getvalue(), "PNG")
    return img


def offer_fetch(parent, needs: list, on_apply_again, *, db=None,
                on_closed=None) -> None:
    """Open the dialog by itself after Apply, for its ``fetch_needs``
    (deferred, so it opens after Apply's own notices); ``on_apply_again()``
    when the player asks, ``on_closed()`` before that.

    Only for a mod and table it was never shown for (``db``,
    ``steam_fetch.offers``), and not when there is nothing left to fetch: a
    mod the fetched tables didn't help is still refused, but not offered
    again."""
    from cdumm.steam_fetch import offers
    needs = [n if isinstance(n, dict) else n.to_dict() for n in needs]
    if db is not None:
        needs = offers.not_offered(db.connection, needs)
    if not needs:
        return
    by_mod: dict[int, list[dict]] = {}
    for n in needs:
        by_mod.setdefault(n["mod_id"], []).append(n)
    needs = [n for ns in offers.fetchable(by_mod).values() for n in ns]
    if not needs:
        logger.info("Steam fetch: none of the %d mod(s) with refused byte "
                    "patches needs a game version CDUMM can fetch and "
                    "doesn't hold yet", len(by_mod))
        return

    def show():
        again = open_fetch(parent, needs, db)
        if on_closed is not None:
            on_closed()
        if again:
            on_apply_again()
    _later(show)


def open_fetch(parent, needs: list, db=None) -> bool:
    """Open the dialog now, and remember in ``db`` that it was shown for
    these ``needs``. Whether the player asked to Apply again."""
    try:
        dlg = SteamFetchDialog(needs, parent)
    except Exception:
        logger.warning("Steam fetch dialog didn't open", exc_info=True)
        return False
    if db is not None:
        from cdumm.steam_fetch import offers
        try:
            offers.mark_offered(db.connection, needs)
        except Exception:
            logger.warning("couldn't remember that the Steam fetch was "
                           "offered", exc_info=True)
    return dlg.exec() == QDialog.DialogCode.Accepted


def _later(fn) -> None:
    """Run ``fn`` once the event loop is free."""
    QTimer.singleShot(0, fn)
