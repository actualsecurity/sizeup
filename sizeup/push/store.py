"""Push's own tables in hub.sqlite, made on the first write (never at start: tests/test_startup_writes.py), additive:
an older release never reads them.

    push_phones    a registered phone: its sign-in device id, person, APNs environment, SNS endpoint (the token itself
                   is not kept), and what it last said the person allows
    push_choices   a person's level per kind (only the ones they set)
    push_alerts    every alert composed, sent or not: what stops a second sound after a restart or a hand-off
    push_outbox    one row per alert and phone, updated in place when the alert changes
    push_sends     with `alert_times` (#1431): one row per send SNS took or may have taken, 2 days
    push_times     ... and how long one took to reach a phone, 30 days: nobody and no call named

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
  notifications TEXT NOT NULL, critical TEXT NOT NULL, disabled REAL, refused REAL, accepted REAL, created REAL NOT NULL, updated REAL NOT NULL)""",
    # when the watcher last read the CAD: after a gap, what came in meanwhile is read once and counted
    "CREATE TABLE IF NOT EXISTS push_state (key TEXT PRIMARY KEY, at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS push_choices (email TEXT PRIMARY KEY, choices TEXT NOT NULL, updated REAL NOT NULL)",
    # id: what the CAD row is ("dispatch:7"); push_id: the notification's collapse id; born: when that CAD row was made
    # (a restored database may give the number to another call). level, step, fresh, reopened, ended: the call as it
    # stands (rule.py); into_id: the alert it was merged into
    """CREATE TABLE IF NOT EXISTS push_alerts (
  id TEXT PRIMARY KEY, push_id TEXT NOT NULL, kind TEXT NOT NULL, rev INTEGER NOT NULL, level INTEGER NOT NULL,
  step INTEGER NOT NULL, fresh REAL NOT NULL, reopened REAL NOT NULL DEFAULT 0, held REAL NOT NULL DEFAULT 0, title TEXT NOT NULL, body TEXT NOT NULL,
  incident TEXT NOT NULL DEFAULT '', ended INTEGER NOT NULL, drill INTEGER NOT NULL DEFAULT 0,
  skipped TEXT NOT NULL DEFAULT '', into_id TEXT NOT NULL DEFAULT '', born REAL NOT NULL, expires REAL NOT NULL,
  created REAL NOT NULL)""",
    # what is still to be sent: a phone and an alert, no words and nothing about how it will sound
    """CREATE TABLE IF NOT EXISTS push_outbox (
  alert TEXT NOT NULL, device_id TEXT NOT NULL, kind TEXT NOT NULL, rev INTEGER NOT NULL, test TEXT NOT NULL DEFAULT '',
  expires REAL NOT NULL, state TEXT NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
  error TEXT NOT NULL DEFAULT '', updated REAL NOT NULL, PRIMARY KEY (alert, device_id))""",
    # what each phone has been given of each call (rule.py Given). Level 0: a send was tried and its outcome is not
    # known (it timed out), so the phone may have a notification; what it heard counts only when SNS accepted the send
    """CREATE TABLE IF NOT EXISTS push_given (
  device_id TEXT NOT NULL, call TEXT NOT NULL, level INTEGER NOT NULL, step INTEGER NOT NULL, sound_at REAL NOT NULL,
  rev INTEGER NOT NULL, push_id TEXT NOT NULL, loud_at REAL NOT NULL DEFAULT 0, PRIMARY KEY (device_id, call))""",
    "CREATE INDEX IF NOT EXISTS push_outbox_state ON push_outbox (state, next_at)",
    # sent_at: as the payload said; kept: the id of its row in push_times once a phone has reported it, the ONLY link
    # between a kept time and a phone or an alert, gone with this row
    """CREATE TABLE IF NOT EXISTS push_sends (
  device_id TEXT NOT NULL, push_id TEXT NOT NULL, rev INTEGER NOT NULL, sent_at REAL NOT NULL, kind TEXT NOT NULL,
  level TEXT NOT NULL, drill INTEGER NOT NULL, test INTEGER NOT NULL, kept INTEGER,
  PRIMARY KEY (device_id, push_id, rev, sent_at))""",
    # Nothing here names a person, a phone or a call, and no column is one to match them by: only the UTC day of the send
    # (its midnight; on a quiet day, or with a rare app version, who or which call can still be inferred, section 4.3),
    # and an id of chance, so that rows don't even lie in the order they came. received_s, delivered_s: seconds after the
    # send, null: not told
    """CREATE TABLE IF NOT EXISTS push_times (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, level TEXT NOT NULL, app_version TEXT NOT NULL, day INTEGER NOT NULL,
  received_s REAL, delivered_s REAL)""",
    "CREATE INDEX IF NOT EXISTS push_times_day ON push_times (day)",
    # (#1764) one row per alert, as little said as above: seconds from when the hub raised it, before it (heard_s: the
    # transmission's end, text_s: its words) and after it (the first phone's send and SNS's answer, ntfy's the same).
    # held_s: how long a page's alert was held back on purpose (sources.py _waits), NULL: it wasn't
    """CREATE TABLE IF NOT EXISTS push_steps (
  id INTEGER PRIMARY KEY, kind TEXT NOT NULL, day INTEGER NOT NULL, heard_s REAL, text_s REAL,
  app_sent_s REAL, app_taken_s REAL, ntfy_sent_s REAL, ntfy_taken_s REAL, held_s REAL)""",
    "CREATE INDEX IF NOT EXISTS push_sends_at ON push_sends (sent_at)",
)
# columns added since a table was first made: (table, column, its declaration), added before the first write
# push_given.loud_at: when a send with a sound was last made to the phone (accepted, or not known), 0: never
# push_alerts.matter, matter_at: what an alert whose words move all the time was last sent for (sources.py Alert.matter)
# and when; '': an alert of another kind, or one from a release before this. words: how many sends were only that
ADDED = (("push_given", "loud_at", "REAL NOT NULL DEFAULT 0"),
         ("push_alerts", "matter", "TEXT NOT NULL DEFAULT ''"),
         ("push_alerts", "matter_at", "REAL NOT NULL DEFAULT 0"),
         ("push_alerts", "words", "INTEGER NOT NULL DEFAULT 0"),
         ("push_times", "received_by", "TEXT NOT NULL DEFAULT 'wake'"))      # screen: on it when it came (#1764)


class Store:
    def __init__(self, path: str | Path, may_write: Callable[[], bool] | None = None):
        self.path = str(path)
        self._may_write = may_write
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._made = False
        self._added = False
        self._aside: sqlite3.Connection | None = None
        self._aside_lock = threading.Lock()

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
        if create and not self._added:       # (a read having found an older release's tables never stands for this)
            for stmt in SCHEMA:
                self._db.execute(stmt)
            self._add_columns()
            self._made = True
        elif not self._made:
            if not self._db.execute("SELECT 1 FROM sqlite_master WHERE name = 'push_outbox'").fetchone():
                return None
            self._made = True
        return self._db

    def _add_columns(self) -> None:
        for table, column, decl in ADDED:
            if column not in {r[1] for r in self._db.execute(f"PRAGMA table_info({table})")}:
                self._db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
        self._added = True

    def has(self, table: str) -> bool:
        """Is that table there yet (one added since the file was made waits for the next write)? Creates nothing."""
        return bool(self.q("SELECT 1 AS x FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)))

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

    def run_all(self, sql: str, rows: list[tuple]) -> None:
        """One statement for many rows, in one transaction: all of them or none."""
        if not rows:
            return
        with self._lock:
            db = self._conn(True)
            db.execute("BEGIN IMMEDIATE")
            try:
                db.executemany(sql, rows)
                db.execute("COMMIT")
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    @contextmanager
    def briefly(self, wait_s: float = 0.2):
        """locked, for what may give up: waits wait_s at most for this process (else TimeoutError) and for another's
        lock on the file (else sqlite3.OperationalError)."""
        if not self._lock.acquire(timeout=wait_s):
            raise TimeoutError("push: the store is busy")
        try:
            self._conn(False)                      # (opens the file if it is there; creates nothing)
            db, usual = self._db, None
            if db is not None:
                usual = db.execute("PRAGMA busy_timeout").fetchone()[0]
                db.execute(f"PRAGMA busy_timeout = {int(wait_s * 1000)}")
            try:
                yield self
            finally:
                if usual is not None:
                    db.execute(f"PRAGMA busy_timeout = {int(usual)}")
        finally:
            self._lock.release()

    def run_briefly(self, sql: str, args=(), wait_s: float = 0.2) -> int:
        """run, inside briefly(): for a shutdown, and whatever nothing may wait for."""
        with self.briefly(wait_s):
            return self.run(sql, args)

    @contextmanager
    def locked(self):
        """Several statements with no other thread of this process between them."""
        with self._lock:
            yield self

    @contextmanager
    def aside(self):
        """Reads of one moment on a read-only connection of their own, never behind the lock a send holds (WAL: nor
        behind a writer). Yields q(sql, args), empty while there is nothing here. A wait is for another such read only."""
        if not self._aside_lock.acquire(timeout=1.0):
            raise TimeoutError("push: the store is busy")
        try:
            if self._aside is None and os.path.exists(self.path):
                self._aside = sqlite3.connect(f"{Path(self.path).resolve().as_uri()}?mode=ro", uri=True, timeout=0.2,
                                              check_same_thread=False, isolation_level=None)
            db = self._aside
            if db is None:
                yield lambda sql, args=(): []
                return

            def q(sql: str, args=()) -> list[dict]:
                cur = db.execute(sql, args)
                names = [d[0] for d in cur.description]
                return [dict(zip(names, r)) for r in cur.fetchall()]
            db.execute("BEGIN")
            try:
                yield q if q("SELECT 1 AS x FROM sqlite_master WHERE name = 'push_outbox'") else lambda sql, args=(): []
            finally:
                db.execute("COMMIT")
        finally:
            self._aside_lock.release()

    def close(self) -> None:
        with self._aside_lock:
            if self._aside is not None:
                self._aside.close()
                self._aside = None
        with self._lock:
            if self._db is not None:
                self._db.close()
                self._db, self._made, self._added = None, False, False
