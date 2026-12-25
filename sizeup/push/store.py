"""Push's own tables in hub.sqlite, made on the first write (never at start: tests/test_startup_writes.py), additive:
an older release never reads them.

    push_phones    a registered phone: its sign-in device id, person, APNs environment, SNS endpoint (the token itself
                   is not kept), and what it last said the person allows
    push_choices   a person's level per kind (only the ones they set)
    push_alerts    every alert composed, sent or not: what stops a second sound after a restart or a hand-off
    push_outbox    one row per alert and phone, updated in place when the alert changes

hub.sqlite is replicated, and writes go through the fence (sizeup/fence.py): a task that is not the leader refuses."""
from __future__ import annotations

import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS push_phones (
  device_id TEXT PRIMARY KEY, email TEXT NOT NULL, env TEXT NOT NULL, endpoint TEXT NOT NULL, app TEXT NOT NULL,
  notifications TEXT NOT NULL, critical TEXT NOT NULL, disabled REAL, created REAL NOT NULL, updated REAL NOT NULL)""",
    # when the watcher last read the CAD: after a gap, what came in meanwhile is read once and counted
    "CREATE TABLE IF NOT EXISTS push_state (key TEXT PRIMARY KEY, at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS push_choices (email TEXT PRIMARY KEY, choices TEXT NOT NULL, updated REAL NOT NULL)",
    # id: what the CAD row is ("dispatch:7"); push_id: the notification's collapse id (a merge keeps the phone's);
    # born: when that CAD row was made (a restored database may give the number to another call)
    """CREATE TABLE IF NOT EXISTS push_alerts (
  id TEXT PRIMARY KEY, push_id TEXT NOT NULL, kind TEXT NOT NULL, rev INTEGER NOT NULL, sound_rev INTEGER NOT NULL,
  escalation INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, incident TEXT NOT NULL DEFAULT '',
  ended INTEGER NOT NULL, skipped TEXT NOT NULL DEFAULT '', born REAL NOT NULL, at REAL NOT NULL,
  expires REAL NOT NULL, created REAL NOT NULL)""",
    # a phone has heard the alert once accepted_rev >= sound_rev: until then whatever is sent sounds. heard_loud: it
    # has had the call as an emergency, which it is told once. owed: an ending overtook a sound it never had
    """CREATE TABLE IF NOT EXISTS push_outbox (
  alert TEXT NOT NULL, device_id TEXT NOT NULL, push_id TEXT NOT NULL, kind TEXT NOT NULL, rev INTEGER NOT NULL,
  sound_rev INTEGER NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL, incident TEXT NOT NULL DEFAULT '',
  ended INTEGER NOT NULL DEFAULT 0, drill INTEGER NOT NULL DEFAULT 0, quiet INTEGER NOT NULL DEFAULT 0,
  test TEXT NOT NULL DEFAULT '', at REAL NOT NULL, expires REAL NOT NULL, state TEXT NOT NULL,
  accepted_rev INTEGER NOT NULL DEFAULT 0, heard_loud INTEGER NOT NULL DEFAULT 0, owed INTEGER NOT NULL DEFAULT 0,
  attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '', updated REAL NOT NULL, PRIMARY KEY (alert, device_id))""",
    "CREATE INDEX IF NOT EXISTS push_outbox_state ON push_outbox (state, next_at)",
)


class Store:
    def __init__(self, path: str | Path, may_write: Callable[[], bool] | None = None):
        self.path = str(path)
        self._may_write = may_write
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._made = False

    def writable(self) -> bool:
        return self._may_write is None or bool(self._may_write())

    def _conn(self, create: bool) -> sqlite3.Connection | None:
        """The connection; None for a read while the file or the tables aren't there (a read creates nothing)."""
        if self._db is None:
            if not create and not os.path.exists(self.path):
                return None
            from sizeup.cloud.hubstore import _connect          # the hub's own settings (WAL, busy timeout, the fence)
            self._db = _connect(self.path)
        if self._may_write is not None:
            self._db.may_write = self._may_write                # type: ignore[attr-defined]
        if not self._made:
            if create:
                for stmt in SCHEMA:
                    self._db.execute(stmt)
                self._made = True
            elif self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'push_outbox'").fetchone():
                self._made = True
            else:
                return None
        return self._db

    def q(self, sql: str, args=()) -> list[dict]:
        with self._lock:
            db = self._conn(False)
            if db is None:
                return []
            cur = db.execute(sql, args)
            names = [d[0] for d in cur.description]
            return [dict(zip(names, r)) for r in cur.fetchall()]

    def one(self, sql: str, args=()) -> dict | None:
        rows = self.q(sql, args)
        return rows[0] if rows else None

    def run(self, sql: str, args=()) -> int:
        with self._lock:
            return self._conn(True).execute(sql, args).rowcount

    @contextmanager
    def locked(self):
        """Several statements with no other thread of this process between them."""
        with self._lock:
            yield self

    def close(self) -> None:
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db, self._made = None, False
