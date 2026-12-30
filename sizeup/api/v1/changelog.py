"""The change log (docs/mobile-api.md section 3.4, #561): one append-only sequence of REFERENCES `(seq, epoch, kind, id,
rev, at)`, built once and shared by /api/v1/changes, /api/v1/stream and the planned machine feed (each reads it with
its own kinds). A reference carries no payload, no position and no transcript: the app fetches the object (with its
own role's filter) when it sees a new rev. `rev` is a hash of the whole row (rev.py): it is no more than a
confirmation oracle for a row someone could already guess.

Storage: hub.sqlite only (the log never writes to cad.sqlite: it only reads it), three tables created on first use
while the `stream` flag is on (a hub with mobile off never creates them), through their own connection behind the fence
(a fenced task writes nothing):

    mobile_changelog       seq (AUTOINCREMENT: not reused within one database; a restored copy can be behind and
                           reuse a seq, which is why every start has its own epoch, below), kind, id, rev, at
    mobile_changelog_head  the last rev logged per (kind, id): what a change is measured against (rebuilt at each start)
    mobile_changelog_meta  floor (the highest seq pruned)

EPOCH: a new random epoch at every start of the log (one per process, held in memory). A cursor is `<epoch>-<seq>`,
so a cursor from an earlier run answers 409 and the app resnapshots. That is what makes a restore safe without any
check: after a crash failover Litestream may give back a hub.sqlite a second behind, with a lower `sqlite_sequence`,
and the next process would hand out seqs a stream already sent; under a new epoch no old cursor can be mistaken for a
new one. The cost: every hub restart or deploy makes connected apps resnapshot once. Rows of an earlier epoch stay
until retention prunes them; a new epoch's first seq is above them (`start_seq`, the head when the log is first
opened as leader), so nothing of them is ever served again.

ALARMS have a Recorder of their own (kind "alarm"): a mayday is never held behind the unit scan or the batch window.
Its thread scans on the poke at once (at most one scan per ALARM_GAP_S), drops the reads' cached alarm list before it
says anything (else the app's GET could answer with the list from before), and, while anything is listed, looks again
every EXPIRY_S: an alarm also leaves the list by time alone, with no commit. Its rows are exactly GET /api/v1/alarms's.
Both drop the reads' cached lists (alarms; incidents and units) before they announce, so a phone that reads on a
change is never served the list from before it.
Both recorders append and announce under one lock, so a stream is told in seq order.

Writes: a CAD commit only pokes the Recorders (an Event.set; never a lock a request thread can hold). The thread for
incidents and units wakes on a poke, waits BATCH_S so the commits of a busy minute become one transaction, and appends what changed
since the last rev it logged. Nothing runs on a request thread (a GET never writes: the first reader is told 503
`unavailable` + Retry-After 1 while the recorder makes the tables and the baseline: the heads of what is on the board
now), nothing at startup, and with the flag off a poke returns at once.

Why `Broadcaster.poke` (the console's state stream, sizeup/web/server.py) is not reused: its ids reset on every handoff,
it holds no history and its payload is the UI blob for everyone (docs/mobile-api.md section 3.4).

LOCK ORDER (a CAD commit calls poke() while holding the CAD's `store.lock`, so nothing poke touches may ever be held
by a thread that is waiting for `store.lock`):

    store.lock  ->  Recorder._start (poke: leaf, held only to start the thread; never across a store call)
    Recorder._base  ->  store.lock   (the baseline's scan; poke never takes _base)
    ChangeLog._lock  (the log's connection: leaf, nothing is called from under it but sqlite)
    Feed._mu, Subscription._cv   (leaves)

Cost (tests/test_api_v1_changes.py): about one 4 KB page per change in the log plus its head row, in one transaction
per batch; a change of an object that keeps its rev writes nothing. Each flush also reads the open incidents and the
board (a few small queries, hashed outside the CAD's lock; no chronology row is read, so a long call costs no more),
skipped when nothing the console's state is built from has changed (store.state_rev: most radio traffic has not).

Retention: RETENTION_S (7 days) and at most MAX_ROWS rows, pruned an hour at a time in passes of PRUNE_ROWS; a cursor
older than what is kept (`floor`) is a 410 and the app resnapshots. A deletion is a row whose rev is ""."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, NamedTuple

from sizeup import rbac
from sizeup.fence import FencedWrite, GuardedConnection

from .prealerts import AIRPORT
from .responding import RESPONDING_S
from .rev import rev_of
from .serialize import unit

RETENTION_S = 7 * 86400
MAX_ROWS = 100_000
# rows deleted per pass (one transaction, so a prune never writes a table's worth at once)
PRUNE_ROWS = 5000
BATCH_S = 1.0                  # a poke waits this long so a burst of commits is one write
ALARM_GAP_S = 0.2              # the alarm recorder's scans are at least this far apart (no wait before the first)
EXPIRY_S = 5.0                 # while an alarm is listed: how soon one that left by time alone is noticed
RETRY_S = 1.0                  # a recorder tries a failed (or fenced) write again after this, commit or not ...
RETRY_MAX_S = 60.0             # ... doubling up to this
REPORT_EVERY_S = 60.0          # a failure that goes on is said again this often
RADIO_EVERY_S = 5.0            # radio rows alone announce a given call at most this often
WAIT_FLOOR_S = 0.2             # a recorder never flushes again sooner than this with no commit: no state may spin it
PRUNE_EVERY_S = 3600.0
SUBSCRIBER_QUEUE = 256         # one stream's queue: past it the stream is dropped (it resumes from the database)
# the stream's timing, in one place
HEARTBEAT_S = 15.0
TICK_S = 1.0                   # how often an open stream looks at its stop conditions
RETRY_MS = 3000                # EventSource's reconnect delay (the console's is 2000: a phone's radio is dearer)
STREAM_WRITE_S = 10.0          # a client that takes no bytes for this long is dropped (it resumes by id)
BACKLOG_ROWS = 500
VALID_EVERY_S = 5.0            # a stream asks whether its device is still valid this often
MAX_AGE_S = 1800.0             # a stream is ended this long after it opened, at most ...
MAX_AGE_SPREAD = 0.1           # ... each up to this share sooner, so they don't all reconnect at once

CREW_BATCH_S = 0.1             # responders, duty, incoming pages, pre-alerts: the first change goes at once ...
CREW_GAP_S = 1.0               # ... and what comes within this long after it goes out as one

MOBILE_KINDS = frozenset({"incident", "unit", "alarm", "responders", "duty", "incoming_page", "dispatching",
                          "prealert"})
PREALERT_GAP_S = 5.0           # an open pre-alert's next change of words alone, at the soonest this long after the last
PREALERT_RETRY_S = 10.0        # a list of pre-alerts that could not be read is looked at again after this long
ACCESS = "access"              # the `prealert` change that says who may see radio intel changed (no pre-alert's id)
PAGES_SEEN = 20                # the newest pre-alerts the incoming_page rev covers

SCHEMA = """
CREATE TABLE IF NOT EXISTS mobile_changelog (seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
                                             id TEXT NOT NULL, rev TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS mobile_changelog_head (kind TEXT NOT NULL, id TEXT NOT NULL, rev TEXT NOT NULL,
                                                  PRIMARY KEY (kind, id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS mobile_changelog_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Change(NamedTuple):
    seq: int
    kind: str
    id: str
    rev: str          # "" : the object is gone
    at: float


AREA_PING = "area"          # told to open streams only: "refetch GET /area". Never in the log, no id, no data
MANNING_PING = "manning"    # likewise: "refetch GET /units" (#1441). A log of it would say when people came and went


def public(c: Change, epoch: str) -> dict:
    """The only fields a consumer ever gets: a reference, nothing else."""
    return {"seq": c.seq, "epoch": epoch, "kind": c.kind, "id": c.id, "rev": c.rev, "at": c.at}


class ChangeLogClosed(RuntimeError):
    """The log was closed (the hub is draining): it is not opened again."""


class ChangeLog:
    """The log itself. `path`: hub.sqlite. may_write: the fence's ok() (None: always). Opened and created on first
    use."""

    def __init__(self, path: str | Path, may_write: Callable[[], bool] | None = None, clock=time.time,
                 retention_s: float = RETENTION_S, max_rows: int = MAX_ROWS):
        self.path, self.may_write, self.clock = str(path), may_write, clock
        self.retention_s, self.max_rows = retention_s, max_rows
        self._lock = threading.RLock()
        self._db: sqlite3.Connection | None = None
        self._closed = False
        self._epoch = secrets.token_hex(6)    # new at every start (see the module docstring)
        # the head when this run first opened the log as leader: its entries all come after it
        self._start_seq = 0
        self._pruned_at = 0.0
        self.commits = 0                      # transactions committed through this log (a test counts them)

    # -- opening ------------------------------------------------------------------------------------------------

    def _open(self) -> sqlite3.Connection:
        with self._lock:
            if self._closed:
                raise ChangeLogClosed("the change log is closed")
            if self._db is not None:
                return self._db
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, factory=GuardedConnection)
            if self.may_write is not None:
                db.may_write = self.may_write
            db.execute("PRAGMA journal_mode = WAL")
            db.execute("PRAGMA busy_timeout = 5000")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name = 'mobile_changelog_meta'").fetchone():
                self._guard()
                db.executescript(SCHEMA)        # (a fenced task raises here: nothing made, and tried again later)
            r = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'mobile_changelog'").fetchone()
            self._start_seq = int(r[0]) if r else 0
            self._db = db
            return db

    def _guard(self) -> None:
        if self.may_write is not None and not self.may_write():
            raise FencedWrite("not the leader")

    @contextmanager
    def _txn(self):
        """One write transaction under the log's lock: refused when fenced, rolled back when the body raises."""
        db = self._open()
        with self._lock:
            self._guard()
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
                self.commits += 1
            except BaseException:
                if db.in_transaction:
                    try:
                        db.execute("ROLLBACK")
                    except Exception:  # noqa: BLE001 - the body's error is the one raised
                        pass
                raise

    def close(self) -> None:
        with self._lock:
            self._closed = True
            if self._db is not None:
                self._db.close()
                self._db = None

    # -- reading ------------------------------------------------------------------------------------------------

    @property
    def epoch(self) -> str:
        return self._epoch

    def _meta(self, key: str) -> str | None:
        db = self._open()
        with self._lock:
            r = db.execute("SELECT value FROM mobile_changelog_meta WHERE key = ?", (key,)).fetchone()
        return r[0] if r else None

    def floor(self) -> int:
        """The smallest cursor (`after`) that is still served: entries up to it were pruned, or are an earlier run's."""
        self._open()
        return max(int(self._meta("floor") or 0), self._start_seq)

    def head(self) -> int:
        db = self._open()
        with self._lock:
            r = db.execute("SELECT seq FROM sqlite_sequence WHERE name = 'mobile_changelog'").fetchone()
        return int(r[0]) if r else 0

    def since(self, after: int, limit: int, kinds: frozenset | None = None) -> list[Change]:
        """The entries after `after`, oldest first, up to `limit`, only of `kinds` (None: all)."""
        db = self._open()
        sql, args = "SELECT seq, kind, id, rev, at FROM mobile_changelog WHERE seq > ?", [int(after)]
        if kinds is not None:
            sql += f" AND kind IN ({','.join('?' * len(kinds))})"
            args += sorted(kinds)
        with self._lock:
            return [Change(*r) for r in db.execute(sql + " ORDER BY seq LIMIT ?", args + [int(limit)]).fetchall()]

    def heads(self) -> dict[tuple[str, str], str]:
        db = self._open()
        with self._lock:
            rows = db.execute("SELECT kind, id, rev FROM mobile_changelog_head").fetchall()
        return {(k, i): r for k, i, r in rows}

    # -- writing (the Recorder's; one transaction per batch) -------------------------------------------------------

    @staticmethod
    def _put_meta(db, key: str, value: str) -> None:
        db.execute("INSERT INTO mobile_changelog_meta (key, value) VALUES (?, ?) "
                   "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))

    def append(self, entries: list[tuple[str, str, str | None]]) -> list[Change]:
        """(kind, id, rev) each, in one transaction: the entries and the heads. rev "" is a deletion; rev None only
        drops the head (an object that left the followed window, as a long-closed incident: no entry). FencedWrite when
        this task is not the leader (nothing written). Entries whose rev is already the head's are skipped."""
        out: list[Change] = []
        with self._txn() as db:
            now = self.clock()
            for kind, id_, rev in entries:
                if rev is None:
                    db.execute("DELETE FROM mobile_changelog_head WHERE kind = ? AND id = ?", (kind, id_))
                    continue
                cur = db.execute("SELECT rev FROM mobile_changelog_head WHERE kind = ? AND id = ?",
                                 (kind, id_)).fetchone()
                if cur is not None and cur[0] == rev or cur is None and rev == "":
                    continue
                c = db.execute("INSERT INTO mobile_changelog (kind, id, rev, at) VALUES (?, ?, ?, ?)",
                               (kind, id_, rev, now))
                out.append(Change(int(c.lastrowid), kind, id_, rev, now))
                if rev == "":
                    db.execute("DELETE FROM mobile_changelog_head WHERE kind = ? AND id = ?", (kind, id_))
                else:
                    db.execute("INSERT INTO mobile_changelog_head (kind, id, rev) VALUES (?, ?, ?) "
                               "ON CONFLICT(kind, id) DO UPDATE SET rev = excluded.rev", (kind, id_, rev))
        return out

    def baseline(self, entries: list[tuple[str, str, str]], kinds: list[str]) -> None:
        """The heads of what exists now, no entries (rebuilt at each start: an earlier run's heads may be from a
        restored database). Nothing is announced that a cursor never had: an app takes its first cursor at the head."""
        with self._txn() as db:
            db.executemany("DELETE FROM mobile_changelog_head WHERE kind = ?", [(k,) for k in kinds])
            db.executemany("INSERT INTO mobile_changelog_head (kind, id, rev) VALUES (?, ?, ?)", entries)

    def prune(self, force: bool = False) -> int:
        """Entries older than the retention, and any beyond MAX_ROWS: deleted, at most PRUNE_ROWS a pass (a pass that
        finds more leaves the rest to the next flush); `floor` is the highest seq gone. At most once an hour.
        Returns the rows removed."""
        now = self.clock()
        if not force and now - self._pruned_at < PRUNE_EVERY_S:
            return 0
        with self._lock:
            floor = int(self._meta("floor") or 0)
            db = self._open()
            old = db.execute("SELECT MAX(seq) FROM mobile_changelog WHERE at < ?", (now - self.retention_s,)).fetchone()
            cut = old[0] or 0
            cut = max(cut, self.head() - self.max_rows)
            if cut <= floor:
                self._pruned_at = now
                return 0
            step = db.execute("SELECT MAX(seq) FROM (SELECT seq FROM mobile_changelog WHERE seq <= ? "
                              "ORDER BY seq LIMIT ?)", (cut, PRUNE_ROWS)).fetchone()[0] or cut
            with self._txn() as db:
                n = db.execute("DELETE FROM mobile_changelog WHERE seq <= ?", (step,)).rowcount
                self._put_meta(db, "floor", str(step))
            if step >= cut:
                self._pruned_at = now                      # (done; else the next flush goes on)
            return n

    def reset(self) -> str:
        """Start a new epoch now (an operator's, in code): every cursor is refused with a 409 and the apps resnapshot.
        Nothing is deleted: the entries so far are never served again (`start_seq`). Returns the new epoch."""
        with self._lock:
            self._epoch = secrets.token_hex(6)
            self._start_seq = self.head()
            return self._epoch


# -- who is told -----------------------------------------------------------------------------------------------

class Subscription:
    """One stream's queue of new entries: bounded. A full queue drops the subscription (`dropped`): the client
    reconnects with its Last-Event-ID and is served from the database, so a slow client never costs unbounded memory."""

    def __init__(self, size: int = SUBSCRIBER_QUEUE):
        self._q: deque[Change] = deque()
        self._size = size
        self._cv = threading.Condition()
        self.dropped = False
        self.closed = False

    def put(self, entries: list[Change]) -> None:
        with self._cv:
            if self.dropped or self.closed:
                return
            if len(self._q) + len(entries) > self._size:
                self.dropped = True
                self._q.clear()
            else:
                self._q.extend(entries)
            self._cv.notify_all()

    def get(self, timeout: float) -> list[Change]:
        with self._cv:
            if not self._q and not self.dropped and not self.closed:
                self._cv.wait(timeout)
            out = list(self._q)
            self._q.clear()
            return out

    def close(self) -> None:
        with self._cv:
            self.closed = True
            self._cv.notify_all()


class Recorder:
    """Turns CAD commits into log entries, off every request thread. `follow`: [(kind, scan)], each scan(heads of that
    kind) -> {id: rev} for the objects it follows now (rev "": gone; None: left the followed window, head dropped).
    `active`: the `stream` flag (a poke with it off does nothing and starts nothing).
    `version`: the CAD's change counter (store.state_rev), so a flush with nothing new since the last reads nothing.
    `gap_s`: the least time between two flushes. `expiry_s`: while something is listed, flush this often even with no
    commit (a list that also changes by time). `before`: called when there is something to log, before it is told.
    `publish`: held across the append and the notify, shared by the recorders of one log (seq order).
    `prunes`: this one ages the log out."""

    def __init__(self, log: ChangeLog, follow: list[tuple[str, Callable[[dict], dict]]], active: Callable[[], bool],
                 notify: Callable[[list[Change]], None], batch_s: float = BATCH_S,
                 report: Callable[[str], None] | None = None, version: Callable[[], int] | None = None,
                 gap_s: float = 0.0, expiry_s: float | None = None, before: Callable[[], None] | None = None,
                 publish: threading.Lock | None = None, prunes: bool = True,
                 again: Callable[[], float | None] | None = None):
        self.log, self.follow, self.active, self.notify = log, follow, active, notify
        self.batch_s, self.report = batch_s, report or (lambda m: None)
        self.gap_s, self.expiry_s, self.before = gap_s, expiry_s, before
        self.publish, self.prunes, self.again = publish or threading.Lock(), prunes, again
        self.kinds = [k for k, _ in follow]
        self._listed = False
        self._failures = 0                    # writes failed in a row: the next try's backoff
        self.version = version
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._start = threading.Lock()        # poke's, held only to start the thread (see LOCK ORDER)
        self._base = threading.Lock()         # the baseline's, held across the CAD scan: poke never takes it
        self._ready = False
        self._said_at: float | None = None
        self._seen_version: int | None = None

    def poke(self) -> None:
        """A CAD commit happened (called with the CAD's lock held). Cheap and never raises: a flag read, an Event.set,
        once a thread. It takes only `_start`, which nobody holds across a call into the CAD."""
        try:
            if self._stop.is_set() or not self.active():
                return
            if self._thread is None:
                with self._start:
                    if self._thread is None and not self._stop.is_set():
                        t = threading.Thread(target=self._run, name="v1-changelog", daemon=True)
                        t.start()
                        self._thread = t
            self._wake.set()
        except Exception:  # noqa: BLE001 - the CAD's commit stands whatever this does
            pass

    @property
    def ready(self) -> bool:
        """The log has its baseline and has been checked against the CAD (a reader is served only then)."""
        return self._ready

    def _run(self) -> None:
        wait = None
        while not self._stop.is_set():
            poked = self._wake.wait(wait)
            if self._stop.is_set():
                break
            if poked and self.batch_s and self._stop.wait(self.batch_s):     # the batch window: a burst of commits is one write
                break
            self._wake.clear()
            self.flush(timed=not poked)
            if self.gap_s and self._stop.wait(self.gap_s):         # (a poke meanwhile is kept, and served next)
                break
            wait = self._next_wait()

    def _next_wait(self) -> float | None:
        """How long until the next flush with no commit (None: never), never under WAIT_FLOOR_S."""
        if not self.active():                 # (flush does nothing: whatever is waiting waits for the flag)
            return None
        if self._failures:                    # (on a quiet night no other commit would bring the change out)
            return min(RETRY_MAX_S, RETRY_S * 2 ** min(self._failures - 1, 16))
        waits = [self.expiry_s if self.expiry_s is not None and self._listed else None,
                 self.again() if self.again is not None else None]
        wait = min((w for w in waits if w is not None), default=None)
        return None if wait is None else max(WAIT_FLOOR_S, wait)

    def _written(self) -> None:
        """What the last scan found is in the log: a follower that keeps what it told takes it now, not before."""
        for _, scan in self.follow:
            done = getattr(scan, "written", None)
            if done is not None:
                done()

    def _scan(self, heads: dict) -> dict[tuple[str, str], str | None]:
        seen: dict[tuple[str, str], str | None] = {}
        for kind, scan in self.follow:
            for id_, got in scan({i: r for (k, i), r in heads.items() if k == kind}).items():
                seen[(kind, id_)] = got
        return seen

    def prepare(self) -> None:
        """Once per run: the log's tables and baseline (the heads of what is on the board now), so the first commit
        after the flag went on is a change and not the state to start from. Runs on the recorder's thread (a GET never
        writes); holds `_base` across the CAD scan, which poke never takes."""
        with self._base:
            if self._ready:
                return
            now = [(k, i, r) for (k, i), r in self._scan({}).items() if r]
            self.log.baseline(now, self.kinds)
            self._written()
            self._listed = bool(now)
            self._ready = True

    def flush(self, timed: bool = False) -> list[Change]:
        """Compare what is followed with the heads and append what differs. `timed`: look even with no commit since the
        last time. Never raises."""
        try:
            if not self.active():
                self._failures = 0
                return []
            self.prepare()
            if self.prunes:
                self.log.prune()                         # (hourly; before the gate: an idle board still ages out)
            # a time that has come is looked at even when this was a commit's poke: commits that move nothing
            # followed (radio), closer together than gap_s, would otherwise put it off for as long as they last
            timed = timed or (self.again is not None and self.again() == 0)
            v = self.version() if self.version is not None else None     # (before the scan: a commit during it is next)
            if v is not None and v == self._seen_version and not timed:
                return []
            heads = {(k, i): r for (k, i), r in self.log.heads().items() if k in self.kinds}
            seen = self._scan(heads)
            changes = [(k, i, r) for (k, i), r in seen.items()
                       if heads.get((k, i), "") != r and (r is not None or (k, i) in heads)]
            if changes and self.before is not None:
                self.before()
            with self.publish:
                out = self.log.append(changes) if changes else []
                self._written()
                if out:
                    self.notify(out)
            if any(getattr(scan, "failed", False) for _, scan in self.follow):
                self._seen_version = None                # (a follower could not look: again, though nothing moves)
                self._failures += 1
            else:
                self._seen_version, self._failures, self._said_at = v, 0, None
            self._listed = any(seen.values())
            return out
        except FencedWrite:
            self._seen_version = None
            self._failures += 1                          # (the lease may be fresh again with no further commit)
            return []                                    # not the leader: nothing written, nothing to say
        except ChangeLogClosed:
            return []
        except Exception as e:  # noqa: BLE001 - a failure here is the log's, never the CAD's
            self._seen_version = None
            self._failures += 1
            now = time.monotonic()
            if self._said_at is None or now - self._said_at >= REPORT_EVERY_S:
                self._said_at = now
                try:
                    again = f", {self._failures} in a row: {', '.join(self.kinds)}" if self._failures > 1 else ""
                    self.report(f"api v1: the change log could not be written ({type(e).__name__}{again})")
                except Exception:  # noqa: BLE001
                    pass
            return []

    def stop(self) -> None:
        """The hub is draining: the thread ends. What is still waiting is not written: the next run has a new epoch, so
        no cursor could ever reach it."""
        self._stop.set()
        self._wake.set()
        t = self._thread
        if t is not None and t is not threading.current_thread():
            t.join(2)


# -- the CAD's objects as references ----------------------------------------------------------------------------

def alarm_follow(reads) -> list[tuple[str, Callable[[dict], dict]]]:
    """The alarms GET /api/v1/alarms lists, built by the reads' own function (never their cache), so the ids and revs
    are the list's. An alarm no longer listed is rev "" (not deleted from the CAD: gone from the list). A list that
    cannot be built raises: never read as "no alarms"."""
    def alarms(heads: dict) -> dict:
        out = {v["id"]: v["rev"] for v in reads._build_alarms()}
        for i in heads:
            out.setdefault(i, "")
        return out
    return [("alarm", alarms)]

class IncidentFollow:
    """The calls the reads list, each with the rev the lists serve. A change to a call's radio rows alone is told at
    most once every RADIO_EVERY_S (a working fire keys up every few seconds, and every phone reads again on each
    change): the first after a quiet spell at once, one held goes out when the spell ends (`again`), and a change to
    anything else on the call always at once."""

    def __init__(self, reads, clock=time.monotonic):
        self.reads, self.clock = reads, clock
        self._told: dict[str, tuple] = {}           # id -> (rev of the rest, radio's hash, when radio was last told)
        self._seen: dict[str, tuple] = {}           # ... as the last scan would have it, once written
        self._due: float | None = None              # when the first held change may go

    def __call__(self, heads: dict) -> dict:
        now, out, told, due = self.clock(), {}, {}, None
        for i, (item, rest, radio) in self.reads.incident_parts():
            id_ = str(i["id"])
            was = self._told.get(id_)
            at = was[2] if was else None
            if (at is not None and now - at < RADIO_EVERY_S and id_ in heads and rest == was[0] and radio != was[1]):
                out[id_], told[id_] = heads[id_], was                                   # held
                due = at + RADIO_EVERY_S if due is None else min(due, at + RADIO_EVERY_S)
                continue
            out[id_], told[id_] = item["rev"], (rest, radio, now if was and radio != was[1] else at)
        self._seen, self._due = told, due
        for i in heads:
            out.setdefault(i, None)                      # it left the window (closed long ago): not a deletion
        return out

    def written(self) -> None:
        """The last scan's revs are in the log. A write that failed never gets here: what it would have said still
        counts as untold, so the 5 s spell cannot hold it back."""
        self._told = self._seen

    def again(self) -> float | None:
        """Seconds until a flush is wanted with no commit: a held change falls due, or a clip is still to come."""
        waits = [max(0.0, self._due - self.clock()) if self._due is not None else None,
                 EXPIRY_S if self.reads.audio_waited_for() else None]
        return min((w for w in waits if w is not None), default=None)


def cad_follow(reads) -> list[tuple[str, Callable[[dict], dict]]]:
    """Incidents and units, as what Recorder follows. The rev of each is the REV THE READS SERVE (docs/mobile-api.md
    section 3.4): the reads' own functions make it (Reads.incident_parts; serialize.unit through rev_of, as with_rev
    does), so a log entry's (kind, id, rev) equals the rev of that object in GET /api/v1/incidents (list items and the
    snapshot) and /api/v1/units. It is never a hash of a raw row. The detail GET /api/v1/incidents/{id} serves a
    different object, so its rev is its own; an incident's list rev moves when the detail does (serialize.incident_revs).
    Incidents are the ones the reads list (open, and closed in the last day), from the same scan the reads use:
    the rows come from the store under its lock and are serialized and hashed after it is released."""
    def units(heads: dict) -> dict:
        out = {str(u["id"]): rev_of(unit(u, reads._cad.store.lists)) for u in reads._cad.store.units()}
        for i in heads:
            out.setdefault(i, "")                        # it was followed and is gone
        return out
    return [("incident", IncidentFollow(reads)), ("unit", units)]


class _Timed:
    """A follower whose list also changes by time alone: `again` asks for a look when the next one is due. It never
    raises (the feed is served only once every recorder has its baseline): a failure says so, leaves the heads and
    sets `failed`, so the recorder looks again."""

    def __init__(self, reads, on: Callable[[str], bool], report: Callable[[str], None] | None = None,
                 clock: Callable[[], float] = time.time):
        self.reads, self.on, self.report, self.clock = reads, on, report or (lambda m: None), clock
        self.due: float | None = None
        self._said = ""
        self.failed = False

    def __call__(self, heads: dict) -> dict:
        try:
            due: list[float] = []
            out = self.look(heads, due)
            self.due, self._said = min((t for t in due if t > self.clock()), default=None), ""
            self.failed = False
            return out
        except Exception as e:  # noqa: BLE001 - the class only
            self.failed = True
            if type(e).__name__ != self._said:
                self._said = type(e).__name__
                self.report(f"api v1: {self.kind} changes could not be read ({self._said})")
            return {}

    def again(self) -> float | None:
        return None if self.due is None else max(0.0, self.due - self.clock())


class RespondersFollow(_Timed):
    """Who is coming, by call: the rev hashes what everyone sees (GET's items, and whether the call is open). A call
    nobody has answered is never announced."""
    kind = "responders"

    def look(self, heads: dict, due: list) -> dict:
        svc = self.reads.responders()
        if svc is None or not self.on("responders") or not svc.responders.answered():
            return {}
        out: dict = {}
        people = svc.responders.people.active()      # (once for the look, not once a call)
        with svc.responders.calls.once():
            listed = {str(i["id"]) for i in self.reads._cad.store.incidents_lean()}
            for iid in listed:
                is_open, items, quals = svc.responders.shown(int(iid), people)
                if items or iid in heads:
                    out[iid] = rev_of({"open": is_open, "items": items, **quals})
                if is_open:
                    due += [max(x["updated_at"], x["eta_at"] or 0) + RESPONDING_S
                            for x in items if x["status"] == "responding"]
        for i in heads:
            out.setdefault(i, None)                      # it left the window: not a deletion
        return out


# The duty entry's rev is kept in the log (hub.sqlite): keyed with this process's own key, so that it can't be worked
# back to who is listed or since when. A process that takes over the lead finds another rev than the one logged and logs
# one change, at which the apps read the list again. A restart logs none: its baseline is made anew.
_DUTY_KEY = secrets.token_bytes(32)


class DutyFollow(_Timed):
    kind = "duty"

    def look(self, heads: dict, due: list) -> dict:
        svc = self.reads.responders()
        if svc is None or not self.on("responders"):
            return {}
        items = svc.responders.on_duty()[0]
        due += [x["until"] for x in items if x["until"] is not None]      # (None: an automatic duty, ended by a write)
        listed = [{k: v for k, v in x.items() if k != "heard_at"} for x in items]     # (every "still here" moves it)
        return {"roster": hmac.new(_DUTY_KEY, rev_of({"items": listed}).encode(), hashlib.sha256).hexdigest()[:16]}


class IncomingPageFollow(_Timed):
    """The warnings of a call: raised, joined by the ring, its type or note said, cancelled, tied to a call, dismissed,
    run out. The rev is over their ids, states, times, type and note: no name, and not what became of the phone
    messages."""
    kind = "incoming_page"

    def look(self, heads: dict, due: list) -> dict:
        page = self.reads.incoming_pages()
        if page is None or not self.on("incoming_page"):
            return {}
        rows = page.store.q("SELECT p.id, p.status, p.incident_id, p.at, i.ring_at, i.paged_at, i.cancelled_at, "
                            "i.last_at, i.type, i.note FROM prealerts p LEFT JOIN incoming_pages i ON i.prealert_id = p.id WHERE "
                            "p.test = 0 AND p.note != 'received late' ORDER BY p.id DESC LIMIT ?", (PAGES_SEEN,))
        now = self.clock()
        for r in rows:
            if r["status"] == "open":
                ends = (r["last_at"] or r["at"]) + page.pa.expire_s
                due.append(ends)
                if ends <= now:
                    r["status"] = "expired"              # (as GET says it, before a tick records it)
        return {"current": rev_of({"pages": rows})}


class DispatchingFollow(_Timed):
    """Who is dispatching (#1398): the rev of what the snapshot serves, so a switch is one entry."""
    kind = "dispatching"

    def look(self, heads: dict, due: list) -> dict:
        said = self.reads.dispatching() if self.on("dispatching") else None
        return {} if said is None else {"current": rev_of(said)}


class PrealertsFollow(_Timed):
    """The pre-alerts the snapshot lists (prealerts.py), each by its id with the rev its row has there: raised, another
    title, tied to a call, one near it, dispatched, ended, run out. Its radio is not in the rev: the screen of one reads
    that again itself. While one stays open, another title or line goes out PREALERT_GAP_S after the last at the soonest.
    An intel one is told only to whom may see it (reads_visible); one not shown because its twin is, is gone. ACCESS: who
    may see intel changed.

    It never holds up the others of its recorder: when the list can't be read it says so once and looks again later."""
    kind = "prealert"

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._told: dict = {}                            # id -> (when, rev, its status and calls), as last told ...
        self._next: dict = {}                            # ... and as this look tells it
        self._broken = ""

    def look(self, heads: dict, due: list) -> dict:
        self._next = {}
        if not self.on("reads"):
            return {}
        now = self.clock()
        try:
            listed, ends = self.reads.prealerts.build()
            out = {ACCESS: hmac.new(_DUTY_KEY, rev_of({"access": self.reads.prealerts.access()}).encode(),
                                    hashlib.sha256).hexdigest()[:16]}
        except Exception as e:  # noqa: BLE001 - the class only
            if type(e).__name__ != self._broken:
                self._broken = type(e).__name__
                self.report(f"api v1: prealert changes could not be read ({self._broken})")
            self._next = self._told
            due.append(now + PREALERT_RETRY_S)
            return dict(heads)
        self._broken = ""
        if ends is not None:
            due.append(ends)
        for r in listed.rows:
            i, was = r["id"], self._told.get(r["id"])
            state = tuple(r.get(k) for k in ("status", "incident_id", "near_incident_id", "dispatched"))
            same = was is not None and i in heads and was[2] == state
            if same and was[1] != r["rev"] and now - was[0] < PREALERT_GAP_S:
                out[i], self._next[i] = heads[i], was
                due.append(was[0] + PREALERT_GAP_S)
            else:
                out[i] = r["rev"]
                self._next[i] = was if same and was[1] == r["rev"] else (now, r["rev"], state)
        for i in listed.covers:
            if i in heads and i not in out:
                out[i] = ""                              # its twin is shown for it
        if out != heads:
            self.reads.prealerts_changed()               # (a phone that reads on the change gets the new list)
        for i in heads:
            out.setdefault(i, None)                      # ended a day ago: not a deletion
        return out

    def written(self) -> None:
        self._told = self._next


def crew_follow(reads, on: Callable[[str], bool], report=None) -> list[tuple[str, Callable[[dict], dict]]]:
    """Responders, duty, incoming pages, who is dispatching and the pre-alerts; `on(feature)`: a feature that is off is never
    announced."""
    return [(c.kind, c(reads, on, report))
            for c in (RespondersFollow, DutyFollow, IncomingPageFollow, DispatchingFollow, PrealertsFollow)]


def reads_visible(reads) -> Callable[[object, Change], bool]:
    """Feed.visible for a signed-in device: the reads' own rule. Its person is active and may "read" (rbac), asked of
    Settings now; incidents, units and alarms are the same for every such role (the detail's notes, which differ by
    role, are not in the log). A radio intel pre-alert's only to whom may see it. A kind the app's API does not serve is
    never told."""
    def visible(principal, change: Change) -> bool:
        st = reads.standing(principal)
        if change.kind not in (*MOBILE_KINDS, AREA_PING, MANNING_PING) or st is None:
            return False
        if not (st["active"] and rbac.allows(st, "read")):
            return False
        return (change.kind != "prealert" or change.id == ACCESS or change.id.startswith(f"{AIRPORT}:")
                or reads.prealerts.allowed(st))
    return visible


class Feed:
    """What /api/v1/changes and /api/v1/stream share: the log, the recorder that fills it and the subscribers. Built
    once by the hub (server.py) and handed to V1.

    visible(principal, change) -> bool: may this person be told of this reference. FAILS CLOSED: with none supplied
    nothing is shown and the routes answer 503 `unavailable`; server.py supplies reads_visible with the sign-in.
    valid(principal) -> bool: is the device still signed in (AuthService.valid; a revoked one is cut off mid-stream).
    Both fail closed: with either missing the routes answer 503."""

    def __init__(self, log: ChangeLog, follow: list | None = None, active: Callable[[], bool] = lambda: True,
                 visible: Callable[[object, Change], bool] | None = None, kinds: frozenset = MOBILE_KINDS,
                 fence_ok: Callable[[], bool] | None = None, report=None, batch_s: float = BATCH_S,
                 heartbeat_s: float = HEARTBEAT_S, tick_s: float = TICK_S, queue: int = SUBSCRIBER_QUEUE,
                 valid: Callable[[object], bool] | None = None, version: Callable[[], int] | None = None,
                 alarms: list | None = None, alarms_changed: Callable[[], None] | None = None,
                 lists_changed: Callable[[], None] | None = None, crew: list | None = None,
                 crew_version: Callable[[], int] | None = None):
        self.log, self.kinds, self.visible, self.fence_ok = log, kinds, visible, fence_ok
        self.valid = valid
        self.heartbeat_s, self.tick_s, self.queue = heartbeat_s, tick_s, queue
        self.max_age_s = MAX_AGE_S
        self._subs: set[Subscription] = set()
        self._mu = threading.Lock()
        publish = threading.Lock()
        self.recorder = Recorder(log, follow or [], active, self._notify, batch_s, report, version, publish=publish,
                                 before=lists_changed,
                                 again=next((scan.again for _, scan in follow or [] if hasattr(scan, "again")), None))
        self.alarm_recorder = Recorder(log, alarms or [], active, self._notify, 0.0, report, version,
                                       gap_s=ALARM_GAP_S, expiry_s=EXPIRY_S, before=alarms_changed, publish=publish,
                                       prunes=False) if alarms else None
        # responders, duty, incoming pages. Answers and duty are written outside the CAD: crew_version (their module's
        # version()) says they moved, crew_changed() wakes the recorder
        self._store = None
        timed = [scan.again for _, scan in crew or [] if hasattr(scan, "again")]
        self.crew_recorder = Recorder(
            log, crew, active, self._notify, CREW_BATCH_S, report,
            lambda: (self._store.state_rev if self._store is not None else 0, crew_version() if crew_version else 0),
            gap_s=CREW_GAP_S,
            publish=publish, prunes=False,
            again=lambda: min((w for fn in timed if (w := fn()) is not None), default=None)) if crew else None
        self.recorders = [r for r in (self.alarm_recorder, self.recorder, self.crew_recorder) if r is not None]

    def poke(self) -> None:
        for r in self.recorders:
            r.poke()

    def crew_changed(self) -> None:
        """An answer or a duty was written (not a CAD commit). Cheap and never raises."""
        if self.crew_recorder is not None:
            self.crew_recorder.poke()

    def prepare(self) -> None:
        for r in self.recorders:
            r.prepare()

    def bind(self, store) -> None:
        """Tie the recorder to a CAD store's change counter (the gate that skips a flush with nothing new since)."""
        self._store = store
        for r in self.recorders:
            r.version = r.version or (lambda: store.state_rev)

    def attach(self, store) -> None:
        """Bind, and hook the store's commits (store.py commit_listeners): the one line that connects the CAD."""
        self.bind(store)
        store.commit_listeners.append(self.poke)

    def ready(self) -> bool:
        """May a reader be served: the baseline exists. If not, the recorder is woken to make it (a GET never
        writes)."""
        if all(r.ready for r in self.recorders):
            return True
        self.poke()
        return False

    def area_changed(self) -> None:
        """Who is in the area changed (not a CAD commit, and not logged)."""
        self._notify([Change(0, AREA_PING, "", "", 0.0)])

    def manning_changed(self) -> None:
        """Some unit's manning changed (likewise not logged)."""
        self._notify([Change(0, MANNING_PING, "", "", 0.0)])

    def serving(self) -> bool:
        """Both a visibility predicate and a device check are supplied: else the feed is not served (fail closed)."""
        return self.visible is not None and self.valid is not None

    def subscribe(self) -> Subscription:
        s = Subscription(self.queue)
        with self._mu:
            self._subs.add(s)
        return s

    def unsubscribe(self, s: Subscription) -> None:
        with self._mu:
            self._subs.discard(s)
        s.close()

    def _notify(self, entries: list[Change]) -> None:
        with self._mu:
            subs = list(self._subs)
        for s in subs:
            s.put(entries)

    def allowed(self, principal, c: Change) -> bool:
        """May this person be told of this reference: a kind this consumer reads, and the person's predicate says so."""
        return c.kind in self.kinds and self.visible is not None and bool(self.visible(principal, c))

    def writable(self) -> bool:
        return self.fence_ok is None or bool(self.fence_ok())

    def close(self) -> None:
        with self._mu:
            subs = list(self._subs)
        for s in subs:                  # the streams first: the drain is waiting on them
            s.close()
        for r in self.recorders:
            r.stop()
        self.log.close()
