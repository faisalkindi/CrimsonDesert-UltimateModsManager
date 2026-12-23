"""Fetch old game builds' data tables from Steam into CDUMM's source bank.

A JSON byte-patch mod made for an older game build can be translated to
the installed build only when CDUMM holds that build's vanilla table
(``engine.source_bank``, ``engine.bytepatch_translate``). This package
downloads just those tables from Steam's build history with the
player's own Steam sign-in (the player owns the game; nothing is
redistributed), into a bank folder outside the game:

* ``builds``: the shipped version -> buildid -> manifest id table;
* ``auth``: QR / name-and-password sign-in (``IAuthenticationService``);
* ``cm``: the websocket CM session (depot keys, manifest request codes);
* ``net``: HTTPS to the Web API and content servers;
* ``depot``: manifests, chunks, and the trimmed per-build recipe;
* ``waits``: waiting that ends, and that notices Cancel;
* ``fetcher``: one build's tables, checked, written atomically;
* ``plan``: Apply's refusals -> builds to fetch;
* ``bank``: the bank folder;
* ``redact``: secrets never reach a log.
"""
from __future__ import annotations

from cdumm.steam_fetch import redact as _redact
from cdumm.steam_fetch.errors import KINDS, SteamFetchError

__all__ = ["KINDS", "SteamFetchError"]

_redact.install(*(f"cdumm.steam_fetch.{m}" for m in (
    "auth", "bank", "builds", "cm", "depot", "fetcher", "net", "plan",
    "session")), "cdumm.gui.steam_fetch_dialog")
# and the root handlers (cdumm.log, the console), for every other logger
_redact.install_handlers()
