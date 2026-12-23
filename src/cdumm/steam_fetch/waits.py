"""Waiting that notices Cancel at once and always ends.

A blocked socket call can't be interrupted from outside, so
:func:`run_waiting` makes it on a thread of its own and stops waiting for it
when the player cancels or the time is up; the thread ends by itself at its
next socket step. :class:`Clock` is what the retry pauses use, so the tests
can run them without waiting.
"""
from __future__ import annotations

import threading
import time

from cdumm.steam_fetch.errors import SteamFetchError

__all__ = ["Clock", "never", "run_waiting"]

#: How often a wait looks whether the player cancelled, in seconds.
TICK = 0.1


def never() -> bool:
    """A ``stopped`` for work nobody can cancel."""
    return False


class Clock:
    def now(self) -> float:
        return time.monotonic()

    def sleep(self, seconds: float, stopped=never) -> None:
        """Raises ``cancelled`` as soon as ``stopped()``."""
        until = self.now() + seconds
        while True:
            if stopped():
                raise SteamFetchError("cancelled")
            left = until - self.now()
            if left <= 0:
                return
            time.sleep(min(left, TICK))


def run_waiting(fn, what: str, limit: float, stopped=never, late=None):
    """``fn(gone)``'s result or exception, waited for at most ``limit``
    seconds. ``gone`` (an ``Event``) is set when nobody waits any more;
    ``late(result)`` then gets a result that came anyway (to close it)."""
    if stopped():
        raise SteamFetchError("cancelled")
    gone, done, lock = threading.Event(), threading.Event(), threading.Lock()
    got: list = []

    def call() -> None:
        try:
            r, exc = fn(gone), None
        except BaseException as e:  # noqa: BLE001 - raised again by the waiting thread
            r, exc = None, e
        with lock:
            got.append((r, exc))
            done.set()
        if gone.is_set() and exc is None and late is not None:
            late(r)
    threading.Thread(target=call, daemon=True, name="steam-call").start()
    until = time.monotonic() + limit
    while not done.wait(min(TICK, max(until - time.monotonic(), 0.001))):
        why = ("cancelled" if stopped() else
               "network" if time.monotonic() >= until else None)
        if why is None:
            continue
        with lock:
            if done.is_set():
                break
            gone.set()
        raise SteamFetchError(why, "" if why == "cancelled" else
                              f"{what}: no full answer in {limit:.0f} s")
    r, exc = got[0]
    if exc is not None:
        raise exc
    return r
