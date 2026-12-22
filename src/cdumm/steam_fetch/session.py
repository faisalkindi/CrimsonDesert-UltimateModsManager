"""A signed-in Steam session as the fetcher sees it.

The fetcher needs three things from Steam: a depot's key, a manifest
request code, and content servers to GET from. :class:`DepotSource` is
that interface; :class:`SteamSession` implements it over a real CM
connection and the Web API, and the tests implement it with a fake
depot served from 127.0.0.1.
"""
from __future__ import annotations

import logging
from typing import Protocol

from cdumm.steam_fetch import redact
from cdumm.steam_fetch.auth import Tokens
from cdumm.steam_fetch.cm import CMClient, WebSocketTransport
from cdumm.steam_fetch.errors import SteamFetchError
from cdumm.steam_fetch.net import Cdn, Http, cdn_hosts, cm_hosts

logger = logging.getLogger(__name__)

__all__ = ["DepotSource", "SteamSession", "TokenStore"]


class DepotSource(Protocol):
    app: int

    def depot_key(self, depot: int) -> bytes: ...

    def manifest_code(self, depot: int, gid: int) -> int: ...

    def cdn(self) -> Cdn: ...

    def close(self) -> None: ...


class SteamSession:
    """CM logon with the player's tokens, plus the content servers.
    Depot keys and request codes are kept in memory only."""

    def __init__(self, tokens: Tokens, app: int, *, http: Http | None = None,
                 macos: bool = False, transport_factory=None):
        self.app = app
        self.http = http or Http()
        self._keys: dict[int, bytes] = {}
        self._cdn: Cdn | None = None
        make = transport_factory or WebSocketTransport
        last: SteamFetchError | None = None
        for host in cm_hosts(self.http)[:3]:
            transport = None
            try:
                transport = make(host)
                self.cm = CMClient(transport, macos=macos)
                self.cm.logon(tokens.account_name, tokens.refresh_token)
                break
            except SteamFetchError as exc:
                if transport is not None:
                    transport.close()
                if exc.kind != "network":
                    raise
                last = exc
                logger.info("a Steam server didn't take the sign-in (%s); "
                            "trying another", exc.detail)
        else:
            raise last or SteamFetchError("network")

    def depot_key(self, depot: int) -> bytes:
        if depot not in self._keys:
            k = self.cm.depot_key(self.app, depot)
            redact.register(k)
            self._keys[depot] = k
        return self._keys[depot]

    def manifest_code(self, depot: int, gid: int) -> int:
        code = self.cm.manifest_code(self.app, depot, gid)
        redact.register(str(code))
        return code

    def cdn(self) -> Cdn:
        if self._cdn is None:
            self._cdn = Cdn(cdn_hosts(self.http, self.app), self.http)
        return self._cdn

    def close(self) -> None:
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
