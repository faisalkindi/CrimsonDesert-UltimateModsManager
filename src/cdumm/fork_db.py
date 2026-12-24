"""SQLite opens side files and executes SQL in C, beyond Python's file audit events."""
from __future__ import annotations

import os
import sqlite3
import threading

from cdumm import fork_guard, fork_policy


def connect_db(database, **kwargs) -> sqlite3.Connection:
    if not fork_policy.enabled():
        return sqlite3.connect(database, **kwargs)
    if kwargs.get("check_same_thread", True) is not True:
        fork_guard.refuse("CDUMM uses a database connection in one thread only.", event="sqlite3.connect")
    if "factory" in kwargs:
        fork_guard.refuse("CDUMM requires its own database connection.", event="sqlite3.connect")

    # Argument conversion can open another connection on this thread.
    name = os.fspath(database)
    tls = fork_guard._S.tls
    outer = getattr(tls, "sqlite_open", None)
    tls.sqlite_open = (name, kwargs.get("uri", False))
    try:
        return sqlite3.connect(name, factory=_Connection, **kwargs)
    finally:
        tls.sqlite_open = outer


class _Connection(sqlite3.Connection):
    _cdumm_guarded = True

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pending = threading.local()
        super().set_authorizer(self._authorize)

    def _authorize(self, action, first, second, schema, source):
        if action == sqlite3.SQLITE_ATTACH and first != "":
            # Plain VACUUM attaches ''. Bound and computed names arrive as None.
            event = "sqlite3.attach"
        elif (action == sqlite3.SQLITE_PRAGMA and second is not None
              and first.lower() in ("temp_store_directory", "data_store_directory")):
            event = "sqlite3.pragma"
        elif action == sqlite3.SQLITE_FUNCTION and second.lower() == "load_extension":
            event = "sqlite3.load_extension"
        else:
            return sqlite3.SQLITE_OK

        # SQLite swallows exceptions in authorizers. Save the recorded refusal
        # for the cursor that is preparing this statement.
        try:
            fork_guard.refuse("CDUMM stopped a database operation that could access other files.",
                              event=event, paths=(first, second))
        except fork_guard.PolicyRefusal as exc:
            self._pending.refusal = exc
        return sqlite3.SQLITE_DENY

    def set_authorizer(self, authorizer_callback):
        fork_guard.refuse("CDUMM keeps database file checks enabled.", event="sqlite3.set_authorizer")

    def cursor(self, factory=None):
        if factory is not None:
            fork_guard.refuse("CDUMM requires its own database cursor.", event="sqlite3.cursor")
        return super().cursor(factory=_Cursor)

    def execute(self, *args, **kwargs):
        return self.cursor().execute(*args, **kwargs)

    def executemany(self, *args, **kwargs):
        return self.cursor().executemany(*args, **kwargs)

    def executescript(self, *args, **kwargs):
        return self.cursor().executescript(*args, **kwargs)


class _Cursor(sqlite3.Cursor):
    def _run(self, method, *args, **kwargs):
        pending = self.connection._pending
        pending.refusal = None
        try:
            return method(*args, **kwargs)
        except sqlite3.Error:
            if pending.refusal is not None:
                raise pending.refusal from None
            raise
        finally:
            pending.refusal = None

    def execute(self, *args, **kwargs):
        return self._run(super().execute, *args, **kwargs)

    def executemany(self, *args, **kwargs):
        return self._run(super().executemany, *args, **kwargs)

    def executescript(self, *args, **kwargs):
        return self._run(super().executescript, *args, **kwargs)
