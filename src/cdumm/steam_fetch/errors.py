"""The one exception the Steam fetcher raises.

Its message is always built by CDUMM, never ``str()`` of a library
exception (those can quote a URL with a manifest request code, or a
response body), so it is safe to log and to show.
"""
from __future__ import annotations

__all__ = ["KINDS", "SteamFetchError"]

#: Failure kinds, each with the player-facing sentence for it.
KINDS = {
    "network": "Couldn't reach Steam. Check your connection and try again.",
    "busy": "Steam answered, but its servers are busy or didn't have these "
            "files ready. Try again in a few minutes.",
    "ended": "Steam ended the connection. Try again in a few minutes.",
    "signin": "Steam didn't accept the sign-in.",
    "token": "Steam no longer accepts this sign-in.",
    "badcode": "Steam didn't accept that Steam Guard code; type it again.",
    "expired": "The sign-in was declined or ran out of time; start it "
               "again.",
    "disk": "Couldn't save the fetched files; check there is free space "
            "on the drive CDUMM keeps its data on.",
    "decoder": "This copy of CDUMM can't unpack Steam's files (it has no "
               "zstd decoder); an updated CDUMM is needed.",
    "ratelimit": "Steam asks to wait a while before trying again.",
    "access": "Your Steam account doesn't have access to these files of "
              "Crimson Desert.",
    "nocode": "Steam no longer offers this game version's files for "
              "download.",
    "noid": "CDUMM doesn't know which Steam files hold this game version, "
            "so it can't fetch them.",
    "chunk": "Steam's servers didn't deliver part of this game version's "
             "files; try again later.",
    "verify": "Files of this game version from Steam didn't check out, so "
              "they weren't saved.",
    "layout": "CDUMM doesn't recognise the layout of this game version's "
              "files.",
    "missing": "This game version has no such table.",
    "failed": "Something went wrong while fetching this game version.",
    "cancelled": "Cancelled.",
}


class SteamFetchError(Exception):
    """``kind`` (a key of :data:`KINDS`) and a CDUMM-written detail; for an
    HTTP answer also its status, the seconds its ``Retry-After`` asks to
    wait, and which cache answered (``via``, for the log). ``broken``: a
    server answered, but cut short or with more than it should."""

    def __init__(self, kind: str, detail: str = "", *,
                 status: int | None = None,
                 retry_after: float | None = None, via: str = "",
                 broken: bool = False):
        self.status = status
        self.broken = broken
        self.retry_after = retry_after
        self.via = via
        self.kind = kind if kind in KINDS else "verify"
        self.detail = detail
        super().__init__(detail or KINDS[self.kind])

    def message(self) -> str:
        base = KINDS[self.kind]
        return f"{base} ({self.detail})" if self.detail else base
