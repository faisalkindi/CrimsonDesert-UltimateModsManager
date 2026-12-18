"""Steam sign-in through ``IAuthenticationService`` (HTTPS, Valve only).

Two ways in, both ending in a refresh token for the CM logon (``cm``):

* **QR** (default): ``BeginAuthSessionViaQR`` gives a ``s.team/q/...``
  link; the player scans it with the Steam mobile app and approves.
  CDUMM never sees a password.
* **Name and password** (fallback): the password is RSA-encrypted with
  Steam's key for the account (``GetPasswordRSAPublicKey``) and sent
  only to Steam; then Steam Guard (approve in the app, or a code from
  e-mail or the authenticator).

Every call is a POST with form fields: client ids, request ids, codes
and tokens never go in a URL. Tokens are asked for with
``platform_type = SteamClient``: a WebBrowser token can't sign in to a
CM (SteamKit; the MIT ``solsticegamestudios/steam`` fork's
``webauth.py`` notes the same). Every secret is registered with
``redact`` as it arrives.
"""
from __future__ import annotations

import base64
import logging
from dataclasses import dataclass, field

from cdumm.steam_fetch import redact
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.net import API, Http

logger = logging.getLogger(__name__)

__all__ = ["DEVICE_NAME", "AuthSession", "Guard", "Tokens", "WebAuth"]

#: What the Steam app's approval prompt and the account's device list
#: show: who is asking, honestly.
DEVICE_NAME = "CDUMM (Crimson Desert mod manager)"
PLATFORM_STEAM_CLIENT = 1
PERSIST_EPHEMERAL = 0
PERSIST_PERSISTENT = 1
WEBSITE_ID = "Client"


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
        """The code type to ask the player for, or None when approving
        (in the app or by e-mail link) is enough."""
        c = self.confirmations
        if Guard.DEVICE_CONFIRMATION in c or Guard.EMAIL_CONFIRMATION in c \
                or Guard.NONE in c or not c:
            return None
        for t in (Guard.DEVICE_CODE, Guard.EMAIL_CODE):
            if t in c:
                return t
        raise SteamFetchError("signin", "Steam asked for a sign-in step "
                              "CDUMM doesn't support; use the QR code")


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

    def _call(self, method: str, fields: dict) -> dict:
        got = self.http.post_json(_svc(method), fields, f"Steam sign-in "
                                  f"({method})")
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
            r = self._call("GetPasswordRSAPublicKey", fields)
        except SteamFetchError as exc:
            if exc.kind in ("ratelimit", "access"):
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
        encrypted for Steam here and not kept."""
        from cryptography.hazmat.primitives.asymmetric import padding, rsa
        redact.register(account, password)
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
        code = code.strip()
        redact.register(code)
        self._call("UpdateAuthSessionWithSteamGuardCode", {
            "client_id": s.client_id, "steamid": s.steamid,
            "code": code, "code_type": code_type})

    # -- both ----------------------------------------------------------------

    def poll(self, s: AuthSession) -> Tokens | None:
        """Tokens once the player approved, else None (keep polling at
        ``s.interval``). A rotated QR challenge updates
        ``s.challenge_url``."""
        r = self._call("PollAuthSessionStatus", {
            "client_id": s.client_id, "request_id": s.request_id})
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

    def revoke(self, t: Tokens) -> bool:
        """Best effort: ask Steam to end the session the token belongs to
        (used when the player didn't choose to stay signed in)."""
        try:
            self.http.post(_svc("RevokeToken"), {
                "access_token": t.access_token or None,
                "token": t.refresh_token, "revoke_action": 1},
                "Steam sign-out")
            return True
        except SteamFetchError as exc:
            logger.info("Steam sign-out didn't go through (%s)", exc.kind)
            return False
