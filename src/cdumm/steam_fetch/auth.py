"""Steam sign-in through ``IAuthenticationService`` (HTTPS, Valve only).

Two ways in, both ending in a refresh token for the CM logon (``cm``):

* **QR** (default): ``BeginAuthSessionViaQR`` gives a ``s.team/q/...``
  link; the player scans it with the Steam mobile app and approves.
  CDUMM never sees a password.
* **Name and password** (fallback): the password is RSA-encrypted with
  Steam's key for the account (``GetPasswordRSAPublicKey``) and sent
  only to Steam; then Steam Guard (approve in the app, or a code from
  e-mail or the authenticator).

Every call but one is a POST with form fields: client ids, request
ids, codes and tokens never go in a URL. The exception is
``GetPasswordRSAPublicKey``, which Steam serves only as a GET (a POST
answers ``405 Method Not Allowed, Allow: GET``, measured 2026-12-18): the
account name goes in that HTTPS URL to Valve, and CDUMM never logs a
URL. Steam reports a failed call with HTTP 200, an empty response and
an ``X-eresult`` header other than 1 (measured: an unknown sign-in
session polls as ``X-eresult: 9``); every call checks it. Tokens are
asked for with
``platform_type = SteamClient``: a WebBrowser token can't sign in to a
CM (SteamKit; the MIT ``solsticegamestudios/steam`` fork's
``webauth.py`` notes the same). Every secret is registered with
``redact`` as it arrives.
"""
from __future__ import annotations

import base64
import logging
import time
from dataclasses import dataclass, field

from cdumm.steam_fetch import redact
from cdumm.steam_fetch.cm import REVOKE_PERMANENT
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.net import API, Http
from cdumm.steam_fetch.waits import run_waiting

logger = logging.getLogger(__name__)

__all__ = ["DEVICE_NAME", "AuthSession", "Guard", "SignOut", "Tokens",
           "WebAuth"]

#: What the Steam app's approval prompt and the account's device list
#: show: who is asking, honestly.
DEVICE_NAME = "CDUMM (Crimson Desert mod manager)"
PLATFORM_STEAM_CLIENT = 1

#: ``EResult`` values a sign-in call can answer with (SteamKit's
#: ``EResult``) and the failure kind each becomes.
ER_OK = 1
ER_DUPLICATE = 29
_ER_KIND = {
    5: ("signin", "wrong account name or password"),          # InvalidPassword
    18: ("signin", "no such account"),                         # AccountNotFound
    9: ("expired", "Steam no longer knows this sign-in"),      # FileNotFound
    27: ("expired", "the sign-in ran out of time"),            # Expired
    65: ("badcode", "wrong Steam Guard code"),                 # InvalidLoginAuthCode
    88: ("badcode", "wrong Steam Guard code"),                 # TwoFactorCodeMismatch
    84: ("ratelimit", "too many sign-in attempts"),            # RateLimitExceeded
    87: ("ratelimit", "too many sign-in attempts"),            # AccountLoginDeniedThrottle
    3: ("network", "Steam had no connection"),                 # NoConnection
    10: ("network", "Steam was busy"),                         # Busy
    16: ("network", "Steam timed out"),                        # Timeout
    20: ("network", "Steam's service was down"),               # ServiceUnavailable
}
PERSIST_EPHEMERAL = 0
PERSIST_PERSISTENT = 1
WEBSITE_ID = "Client"
#: Seconds signing out may take in all, those of them that Steam's
#: connections may use up, and those its web address may take.
SIGN_OUT_S = 60.0
SIGN_OUT_CM_S = 45.0
SIGN_OUT_WEB_S = 15.0


class SignOut:
    """What CDUMM knows after asking Steam to end a sign-in."""
    DONE = "done"           # Steam confirmed it
    ENDED = "ended"         # the sign-in no longer works; Steam didn't say
                            # whether the device list still has it
    FAILED = "failed"       # the sign-in still works
    UNKNOWN = "unknown"     # Steam couldn't be asked


class Guard:
    """``EAuthSessionGuardType``."""
    NONE = 1
    EMAIL_CODE = 2
    DEVICE_CODE = 3
    DEVICE_CONFIRMATION = 4
    EMAIL_CONFIRMATION = 5
    MACHINE_TOKEN = 6


@dataclass
class AuthSession:
    client_id: str
    request_id: str
    interval: float = 5.0
    confirmations: list[int] = field(default_factory=list)
    challenge_url: str = ""
    steamid: str = ""

    def needs_code(self) -> int | None:
        """The code type the player may type (the app's code first), or
        None when no code is allowed and approving (in the app or by an
        e-mailed link) or nothing at all is enough. When Steam allows both
        a code and an approval, the code field is shown and the approval
        is named next to it (:meth:`approval`)."""
        c = self.confirmations
        for t in (Guard.DEVICE_CODE, Guard.EMAIL_CODE):
            if t in c:
                return t
        if Guard.DEVICE_CONFIRMATION in c or Guard.EMAIL_CONFIRMATION in c \
                or Guard.NONE in c or not c:
            return None
        raise SteamFetchError("signin", "Steam asked for a sign-in step "
                              "CDUMM doesn't support; use the QR code")

    def approval(self) -> int | None:
        """``Guard.DEVICE_CONFIRMATION`` or ``Guard.EMAIL_CONFIRMATION``
        when Steam lets the player approve this sign-in that way."""
        for t in (Guard.DEVICE_CONFIRMATION, Guard.EMAIL_CONFIRMATION):
            if t in self.confirmations:
                return t
        return None


@dataclass
class Tokens:
    account_name: str
    refresh_token: str
    access_token: str = ""

    def __repr__(self) -> str:  # never print a token
        return "Tokens(<redacted>)"


def _svc(method: str) -> str:
    return f"{API}/IAuthenticationService/{method}/v1/"


class WebAuth:
    def __init__(self, http: Http | None = None, *,
                 device_name: str = DEVICE_NAME):
        self.http = http or Http(timeout=20)
        self.device_name = device_name

    def _call(self, method: str, fields: dict, *, get: bool = False,
              ok: tuple[int, ...] = (ER_OK,)) -> dict:
        what = f"Steam sign-in ({method})"
        if get:
            got = self.http.get_json(_svc(method), what, fields)
        else:
            got = self.http.post_json(_svc(method), fields, what)
        er = self.http.eresult()
        if er is not None and er not in ok:
            kind, why = _ER_KIND.get(er, ("signin", f"Steam answered {er}"))
            raise SteamFetchError(kind, f"{why} ({method}, EResult {er})")
        r = got.get("response")
        return r if isinstance(r, dict) else {}

    def _session(self, r: dict, *, rid_key: str = "request_id"
                 ) -> AuthSession:
        cid = str(r.get("client_id") or "")
        rid = str(r.get(rid_key) or "")
        if not cid or not rid:
            raise SteamFetchError("signin", "Steam didn't start a sign-in")
        redact.register(cid, rid, r.get("challenge_url"), r.get("steamid"))
        return AuthSession(
            cid, rid, float(r.get("interval") or 5.0),
            [int(c.get("confirmation_type", 0))
             for c in r.get("allowed_confirmations") or []
             if isinstance(c, dict)],
            str(r.get("challenge_url") or ""), str(r.get("steamid") or ""))

    # -- QR ------------------------------------------------------------------

    def begin_qr(self) -> AuthSession:
        return self._session(self._call("BeginAuthSessionViaQR", {
            "device_friendly_name": self.device_name,
            "platform_type": PLATFORM_STEAM_CLIENT,
            "website_id": WEBSITE_ID,
        }))

    # -- name and password ---------------------------------------------------

    def _rsa_key(self, account: str) -> tuple[int, int, str]:
        fields = {"account_name": account}
        try:
            r = self._call("GetPasswordRSAPublicKey", fields, get=True)
        except SteamFetchError as exc:
            if exc.kind in ("ratelimit", "access", "network"):
                raise
            r = {}
        if not r.get("publickey_mod"):
            raise SteamFetchError("signin", "Steam didn't give its "
                                  "password key")
        return (int(r["publickey_mod"], 16), int(r["publickey_exp"], 16),
                str(r.get("timestamp") or ""))

    def begin_credentials(self, account: str, password: str, *,
                          remember: bool = False) -> AuthSession:
        """Start a sign-in with a name and password. The password is
        encrypted for Steam here and not kept: the scrubber forgets it too
        when this returns or raises."""
        redact.register(account, password)
        try:
            return self._begin_credentials(account, password, remember)
        finally:
            if password != account:
                redact.forget(password)

    def _begin_credentials(self, account: str, password: str,
                           remember: bool) -> AuthSession:
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        n, e, ts = self._rsa_key(account)
        pub = rsa.RSAPublicNumbers(e, n).public_key()
        enc = base64.b64encode(pub.encrypt(password.encode("utf-8"),
                                           padding.PKCS1v15())).decode()
        redact.register(enc)
        r = self._call("BeginAuthSessionViaCredentials", {
            "device_friendly_name": self.device_name,
            "account_name": account,
            "encrypted_password": enc,
            "encryption_timestamp": ts,
            "remember_login": 1 if remember else 0,
            "platform_type": PLATFORM_STEAM_CLIENT,
            "persistence": PERSIST_PERSISTENT if remember
            else PERSIST_EPHEMERAL,
            "website_id": WEBSITE_ID,
        })
        if not r.get("client_id"):
            raise SteamFetchError("signin", "Steam didn't accept the name "
                                  "or password")
        return self._session(r)

    def submit_code(self, s: AuthSession, code: str, code_type: int) -> None:
        """Raises ``badcode`` when Steam turns the code down (the player
        may type another); ``DuplicateRequest`` (the code was already
        taken) counts as accepted."""
        code = code.strip()
        redact.register(code)
        self._call("UpdateAuthSessionWithSteamGuardCode", {
            "client_id": s.client_id, "steamid": s.steamid,
            "code": code, "code_type": code_type},
            ok=(ER_OK, ER_DUPLICATE))

    # -- both ----------------------------------------------------------------

    def poll(self, s: AuthSession) -> Tokens | None:
        """Tokens once the player approved, else None (keep polling at
        ``s.interval``). A rotated QR challenge updates
        ``s.challenge_url``. Raises ``expired`` when Steam no longer
        knows the sign-in (``X-eresult`` 9, measured for an unknown
        session; a declined or timed-out QR code is expected to answer
        the same way, unmeasured)."""
        try:
            r = self._call("PollAuthSessionStatus", {
                "client_id": s.client_id, "request_id": s.request_id})
        except SteamFetchError as exc:
            if exc.kind == "signin":
                raise SteamFetchError("expired", exc.detail) from None
            raise
        if r.get("new_client_id"):
            s.client_id = str(r["new_client_id"])
            redact.register(s.client_id)
        if r.get("new_challenge_url"):
            s.challenge_url = str(r["new_challenge_url"])
            redact.register(s.challenge_url)
        if r.get("refresh_token"):
            t = Tokens(str(r.get("account_name") or ""),
                       str(r["refresh_token"]),
                       str(r.get("access_token") or ""))
            redact.register(t.account_name, t.refresh_token, t.access_token)
            return t
        return None

    def revoke(self, t: Tokens, session=None) -> str:
        """Ask Steam to end the sign-in ``t`` belongs to (used when the
        player didn't choose to stay signed in); a :class:`SignOut`. In
        order: over ``session``, the fetch's own connection, while it lasts;
        over a new one; over Steam's web address, which needs neither. When
        none got a yes, signing in once more shows whether the sign-in still
        works. When Steam stays silent it gives up after ``SIGN_OUT_S``. The
        log names each step and Steam's answer."""
        start = time.monotonic()

        def cm_late() -> bool:
            return time.monotonic() - start > SIGN_OUT_CM_S

        def late() -> bool:
            return time.monotonic() - start > SIGN_OUT_S
        if session is not None and self._step(
                "the fetch's connection",
                lambda: session.revoke(t.refresh_token, cm_late)) is None:
            return SignOut.DONE
        from cdumm.steam_fetch.session import SteamSession
        s = None

        def connect():
            nonlocal s
            s = SteamSession(t, 0, http=self.http, stopped=cm_late)
        exc = self._step("a new connection's sign-in", connect)
        if exc is not None and exc.kind == "token":
            return SignOut.ENDED
        if s is not None:
            try:
                if self._step("a new connection",
                              lambda: s.revoke(t.refresh_token, cm_late)) is None:
                    return SignOut.DONE
            finally:
                s.close()
        if self._step("Steam's web address",
                      lambda: run_waiting(
                          lambda _gone: self._web_revoke(t),
                          "sign-out", SIGN_OUT_WEB_S, late)) is None:
            return SignOut.DONE
        if s is None:
            return SignOut.UNKNOWN         # it can't be checked either
        exc = self._step("the check", lambda: SteamSession(
            t, 0, http=self.http, stopped=late).close())
        if exc is None:
            return SignOut.FAILED
        return SignOut.ENDED if exc.kind == "token" else SignOut.UNKNOWN

    @staticmethod
    def _step(name: str, do) -> SteamFetchError | None:
        try:
            do()
        except SteamFetchError as exc:
            logger.warning("Steam sign-out, %s: %s (%s)", name,
                           "no time left" if exc.kind == "cancelled"
                           else exc.detail or exc.kind, exc.kind)
            return exc
        logger.info("Steam sign-out, %s: OK", name)
        return None

    def _web_revoke(self, t: Tokens) -> None:
        self._call("RevokeToken", {"token": t.refresh_token,
                                   "revoke_action": REVOKE_PERMANENT})
        if self.http.eresult() != ER_OK:
            raise SteamFetchError("signin", "Steam didn't confirm it")
