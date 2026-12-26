"""Progress from inside the long steps of an Apply.

A mod of tens of thousands of changes is built, and built again by the
final check, for minutes, and the window stops an Apply that says nothing
for ``gui.apply_watchdog.APPLY_STALL_THRESHOLD_S``. The code that does the
work is far below the worker that owns the progress signal, so the worker
opens ``reporting(emit)`` around the whole Apply, ``stage`` says what is
being done, and ``tick`` is called for every piece of it.

A tick repeats the stage with the seconds it has taken, at most every
``EVERY`` seconds. Only work that goes on ticks, so a step that hangs is
still stopped. Without a ``reporting`` around them (tests, an import)
``stage`` and ``tick`` do nothing.
"""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager

__all__ = ["EVERY", "hush", "reporting", "short", "stage", "tick"]

#: seconds between two messages of one stage
EVERY = 5.0


class _Report:
    def __init__(self, emit: Callable[[int, str], None], pct: int):
        self.emit, self.pct = emit, pct
        self.text = ""
        self.began = self.said = time.monotonic()


_now: _Report | None = None


@contextmanager
def reporting(emit: Callable[[int, str], None], pct: int) -> Iterator[None]:
    """Send the stages and ticks within to ``emit(pct, message)``."""
    global _now
    before, _now = _now, _Report(emit, pct)
    try:
        yield
    finally:
        _now = before


def stage(text: str, pct: int | None = None) -> None:
    """What the Apply does from here on, such as ``Building iteminfo``.
    ``pct`` stays what it was when it isn't given."""
    r = _now
    if r is None:
        return
    if pct is not None:
        r.pct = pct
    r.text = text.rstrip(".")
    r.began = r.said = time.monotonic()
    r.emit(r.pct, f"{r.text}...")


def short(name: str) -> str:
    """A mod's name cut so that the seconds behind it still fit the
    window's progress box."""
    return name if len(name) <= 22 else name[:21].rstrip() + "\u2026"


def hush() -> None:
    """The stage is over, and what comes next sends its own messages."""
    if _now is not None:
        _now.text = ""


def tick() -> None:
    """One more piece of the current stage is done."""
    r = _now
    if r is None or not r.text:
        return
    t = time.monotonic()
    if t - r.said >= EVERY:
        r.said = t
        r.emit(r.pct, f"{r.text}... {t - r.began:.0f} s")
