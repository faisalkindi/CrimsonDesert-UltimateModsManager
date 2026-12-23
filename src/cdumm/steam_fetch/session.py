"""A signed-in Steam session as the fetcher sees it.

The fetcher needs three things from Steam: a depot's key, a manifest
request code, and content servers to GET from. :class:`DepotSource` is
that interface; :class:`SteamSession` implements it over a real CM
connection and the Web API, and the tests implement it with a fake
depot served from 127.0.0.1.
"""
from __future__ import annotations

import logging
import random
import threading
from typing import Protocol

from cdumm.steam_fetch import redact
from cdumm.steam_fetch.auth import Tokens
from cdumm.steam_fetch.cm import CMClient, WebSocketTransport
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.net import Cdn, Http, Trouble, cdn_hosts, cm_hosts
from cdumm.steam_fetch.waits import Clock, never, run_waiting

logger = logging.getLogger(__name__)

__all__ = ["DepotSource", "SteamSession", "TokenStore"]


class DepotSource(Protocol):
    app: int

    def depot_key(self, depot: int) -> bytes: ...

    def manifest_code(self, depot: int, gid: int) -> int: ...

    def cdn(self) -> Cdn: ...

    def close(self) -> None: ...


#: Connection managers tried for one sign-in, the seconds after which no
#: further one is tried, and tries for the list of content servers.
CM_TRIES = 8
CM_TOTAL_S = 120.0
LIST_TRIES = 3
#: Seconds for one connection to open, and for one of Steam's lists.
CONNECT_S = 30.0
#: Failures after which a question is asked once more, on a new connection,
#: and the pause before that when Steam said it was busy, in seconds.
ASK_AGAIN = ("network", "ended", "busy")
BUSY_PAUSE_S = 2.0


class SteamSession:
    """CM logon with the player's tokens, plus the content servers.
    Depot keys and request codes are kept in memory only.

    Steam drops a connection it hears nothing from, and a download can take
    longer than that, so a thread sends the heartbeats. A connection that
    went anyway is made again, once per question."""

    def __init__(self, tokens: Tokens, app: int, *, http: Http | None = None,
                 macos: bool = False, transport_factory=None, stopped=never,
                 notice=None, clock: Clock | None = None):
        """``stopped()``: the player cancelled; every wait ends at once.
        ``notice(Trouble | None)``: why it takes longer."""
        self.app = app
        self.http = http or Http()
        self.clock = clock or Clock()
        self._stopped = stopped
        self._notice = notice or (lambda _t: None)
        self._macos = macos
        self._make = transport_factory or WebSocketTransport
        self._keys: dict[int, bytes] = {}
        self._cdn: Cdn | None = None
        self._lock = threading.RLock()       # the CM takes one call at a time
        self._closed = threading.Event()
        self.cm = self._connect(tokens)
        self._tokens: Tokens | None = tokens
        threading.Thread(target=self._heartbeats, daemon=True,
                         name="steam-heartbeat").start()

    def _connect(self, tokens: Tokens) -> CMClient:
        hosts = run_waiting(lambda _g: cm_hosts(self.http),
                            "Steam's server list", CONNECT_S,
                            self._stopped)[:CM_TRIES]
        last: SteamFetchError | None = None
        end = self.clock.now() + CM_TOTAL_S
        try:
            for n, host in enumerate(hosts, 1):
                if last is not None and self.clock.now() >= end:
                    break
                transport = None
                try:
                    transport = run_waiting(
                        lambda _g, h=host: self._make(h),
                        "connecting to Steam", CONNECT_S, self._stopped,
                        late=lambda t: t.close())
                    cm = CMClient(transport, macos=self._macos,
                                  stopped=self._stopped)
                    cm.logon(tokens.account_name, tokens.refresh_token)
                    return cm
                except SteamFetchError as exc:
                    if transport is not None:
                        transport.close()
                    if exc.kind not in ("network", "ended"):
                        raise
                    last = exc
                    logger.info("Steam server %s didn't take the sign-in "
                                "(%s)", host, exc.detail)
                    if n < len(hosts):
                        self._notice(Trouble("no answer", n + 1, len(hosts),
                                             0.0))
        finally:
            self._notice(None)
        raise last or SteamFetchError("network")

    def _heartbeats(self) -> None:
        while not self._closed.wait(1.0):
            if not self._lock.acquire(blocking=False):
                continue                     # a call is waiting; it sends them
            try:
                if not self._closed.is_set():
                    self.cm.keep_alive()
            except SteamFetchError:
                pass                         # the next call connects again
            finally:
                self._lock.release()

    def _ask(self, call):
        """``call(cm)``; when the connection went, Steam ended it or was
        busy, once more on a new one."""
        with self._lock:
            try:
                return call(self.cm)
            except SteamFetchError as exc:
                if exc.kind not in ASK_AGAIN or self._tokens is None:
                    raise
                logger.info("no answer over this connection to Steam (%s); "
                            "connecting again", exc.detail)
                self.cm.t.close()
                if exc.kind == "busy":
                    self.clock.sleep(BUSY_PAUSE_S, self._stopped)
                self.cm = self._connect(self._tokens)
                return call(self.cm)

    def depot_key(self, depot: int) -> bytes:
        if depot not in self._keys:
            k = self._ask(lambda cm: cm.depot_key(self.app, depot))
            redact.register(k)
            self._keys[depot] = k
        return self._keys[depot]

    def manifest_code(self, depot: int, gid: int) -> int:
        code = self._ask(lambda cm: cm.manifest_code(self.app, depot, gid))
        redact.register(str(code))
        return code

    def _list(self) -> list[str]:
        return run_waiting(lambda _g: cdn_hosts(self.http, self.app),
                           "Steam's content servers", CONNECT_S,
                           self._stopped)

    def cdn(self) -> Cdn:
        n = 1
        while self._cdn is None:
            try:
                self._cdn = Cdn(self._list(), self.http, refresh=self._list,
                                clock=self.clock)
            except SteamFetchError as exc:
                if exc.kind == "cancelled" or n >= LIST_TRIES:
                    raise
                pause = max(2.0 ** n * (0.5 + 0.5 * random.random()),
                            min(exc.retry_after or 0.0, 60.0))
                logger.info("Steam's list of content servers didn't come "
                            "(%s); again in %.0f s", exc.detail, pause)
                n += 1
                self._notice(Trouble(f"HTTP {exc.status}" if exc.status
                                     else "no answer", n, LIST_TRIES, pause))
                try:
                    self.clock.sleep(pause, self._stopped)
                finally:
                    self._notice(None)
        return self._cdn

    def revoke(self, refresh_token: str, stopped=never) -> None:
        """End the sign-in over this connection, also after a cancel, until
        ``stopped()``. No new connection is made for it. Raises unless Steam
        confirmed it."""
        with self._lock:
            before, self.cm.stopped = self.cm.stopped, stopped
            try:
                self.cm.revoke(refresh_token)
            finally:
                self.cm.stopped = before

    def close(self) -> None:
        self._closed.set()
        self._tokens = None
        try:
            self.cm.close()
        finally:
            self._keys.clear()


class TokenStore:
    """The refresh token in the OS credential store (Windows Credential
    Manager, macOS Keychain) through ``keyring``, when the player opts
    in. Never a CDUMM file. :meth:`available` is False without
    ``keyring`` or with only an insecure backend, and then the option is
    hidden."""

    SERVICE = "cdumm-steam"
    _ACCOUNT_KEY = "account"

    @staticmethod
    def _kr():
        try:
            import keyring
            from keyring.backends import fail
        except Exception:  # noqa: BLE001 - keyring backends raise their own types
            return None
        try:
            kr = keyring.get_keyring()
        except Exception:  # noqa: BLE001 - keyring backends raise their own types
            return None
        name = type(kr).__module__ + "." + type(kr).__name__
        if isinstance(kr, fail.Keyring) or "plaintext" in name.lower() \
                or "null" in name.lower():
            return None
        return keyring

    @classmethod
    def available(cls) -> bool:
        return cls._kr() is not None

    @classmethod
    def load(cls) -> Tokens | None:
        kr = cls._kr()
        if kr is None:
            return None
        try:
            acct = kr.get_password(cls.SERVICE, cls._ACCOUNT_KEY)
            tok = kr.get_password(cls.SERVICE, acct) if acct else None
        except Exception:  # noqa: BLE001 - keyring backends raise their own types
            return None
        if not acct or not tok:
            return None
        redact.register(acct, tok)
        return Tokens(acct, tok)

    @classmethod
    def save(cls, t: Tokens) -> bool:
        kr = cls._kr()
        if kr is None:
            return False
        try:
            kr.set_password(cls.SERVICE, cls._ACCOUNT_KEY, t.account_name)
            kr.set_password(cls.SERVICE, t.account_name, t.refresh_token)
            return True
        except Exception:  # noqa: BLE001 - keyring backends raise their own types
            return False

    @classmethod
    def signed_in_as(cls) -> str | None:
        kr = cls._kr()
        if kr is None:
            return None
        try:
            return kr.get_password(cls.SERVICE, cls._ACCOUNT_KEY)
        except Exception:  # noqa: BLE001 - keyring backends raise their own types
            return None

    @classmethod
    def clear(cls) -> None:
        kr = cls._kr()
        if kr is None:
            return
        try:
            acct = kr.get_password(cls.SERVICE, cls._ACCOUNT_KEY)
        except Exception:
            logger.debug("ignored", exc_info=True)
            acct = None
        # each on its own: after a save that failed halfway only one exists
        for name in (acct, cls._ACCOUNT_KEY):
            if name:
                try:
                    kr.delete_password(cls.SERVICE, name)
                except Exception:
                    logger.debug("ignored", exc_info=True)
