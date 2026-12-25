"""The devices of the app's sign-in (#558, docs/mobile-api.md section 3.3), in hub.sqlite beside the stations' tokens.

Three tables, made on first use by the first write (never at the hub's start: tests/test_startup_writes.py), additive,
named mobile_*: an older release never reads them and a newer one finds them as they are. cad.sqlite is untouched.

    mobile_devices   id, email, operator_id (the person's row: the sign-in is good only while it holds that email), name, platform, app_version, client_id, created, last_seen, revoked_at (+ by, why)
    mobile_refresh   sha256 of each refresh token, its device, when it was issued, its idle and absolute limits, the
                     token it was issued for (`parent`), `used` (its first exchange) and `dead`; kept, dead ones too,
                     until the sign-in's absolute limit (rotate() has the rule)
    mobile_codes     sha256 of each authorization code, bound to the PKCE challenge (the real binding), client id and
                     redirect uri, with the Access session id (for the activity log) and the device name; 60 s,
                     single use (`used` is set the first time it is presented, whether or not the rest checks
                     out), and the device it made (a replay revokes that device)

Everything runs under the MonitorDb's lock in one transaction, so two requests never both spend a code or a refresh
token. A fenced hub task (not the leader, sizeup/fence.py) refuses every write (FencedWrite), which the server answers
as a 503 to try again; reads work anywhere. D6 (#556): everyone signed in and active may enroll; at most MAX_DEVICES
active devices per person (an admin's revoke frees a slot)."""

from __future__ import annotations

import secrets
import threading
from typing import Callable

from .tokens import digest

MAX_DEVICES = 3
CODE_TTL_S = 60
IDLE_S = 30 * 86400  # a refresh token unused this long is dead
ABSOLUTE_S = 180 * 86400  # the device signs in again through Access after this
RETRY_S = 24 * 3600  # a token may be exchanged again this long after its first exchange, while no child was presented
MAX_CHILDREN = 5  # ... for at most this many children in all
ALERT_GRACE_S = 7 * 86400  # idle expiry waits this long after alerts were last seen working (#1252)
ALERT_SEEN_EVERY_S = 86400  # ... which is written at most this often per device
TOUCH_S = 300  # last_seen is written at most this often per device
KEEP_REVOKED_S = 30 * 86400  # a revoked device is shown (Settings) this long
NAME_MAX, VERSION_MAX = 60, 32
CODE_PRUNE_S = 3600  # a code expired this long ago is deleted (used or not)
MAX_OUTSTANDING_CODES = 5  # unexpired, unspent codes per person: the oldest beyond this are dropped
PRUNE_EVERY_S, PRUNE_BATCH = 3600, 2000  # refresh tokens past their sign-in's end: how often, how many a statement
CACHE_S = 5  # device(): a row is reused this long; every write of this module clears the cache
# take_code / rotate outcomes
OK, REPLAY, EXPIRED, UNKNOWN, REVOKED, REUSE, LIMIT = "ok", "replay", "expired", "unknown", "revoked", "reuse", "limit"

SCHEMA = """
CREATE TABLE IF NOT EXISTS mobile_devices (
  id TEXT PRIMARY KEY, email TEXT NOT NULL, operator_id INTEGER NOT NULL DEFAULT 0, name TEXT NOT NULL DEFAULT '', platform TEXT NOT NULL DEFAULT '',
  app_version TEXT NOT NULL DEFAULT '', client_id TEXT NOT NULL DEFAULT '', created REAL NOT NULL,
  last_seen REAL NOT NULL, revoked_at REAL, revoked_by TEXT NOT NULL DEFAULT '', revoked_why TEXT NOT NULL DEFAULT '');
CREATE INDEX IF NOT EXISTS mobile_devices_email ON mobile_devices (email);
CREATE TABLE IF NOT EXISTS mobile_refresh (
  hash TEXT PRIMARY KEY, device_id TEXT NOT NULL, issued REAL NOT NULL, idle_until REAL NOT NULL,
  absolute_until REAL NOT NULL, used REAL, parent TEXT NOT NULL DEFAULT '', dead INTEGER NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS mobile_refresh_device ON mobile_refresh (device_id);
CREATE INDEX IF NOT EXISTS mobile_refresh_parent ON mobile_refresh (parent);
CREATE INDEX IF NOT EXISTS mobile_refresh_absolute ON mobile_refresh (absolute_until);
CREATE TABLE IF NOT EXISTS mobile_codes (
  hash TEXT PRIMARY KEY, email TEXT NOT NULL, session TEXT NOT NULL DEFAULT '', challenge TEXT NOT NULL,
  client_id TEXT NOT NULL, redirect_uri TEXT NOT NULL, device_name TEXT NOT NULL DEFAULT '', expires REAL NOT NULL,
  used REAL, device_id TEXT NOT NULL DEFAULT '', operator_id INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS mobile_alerts (
  device_id TEXT PRIMARY KEY, seen REAL NOT NULL DEFAULT 0, over INTEGER NOT NULL DEFAULT 0);
"""
DEVICE_COLUMNS = (
    "id",
    "email",
    "operator_id",
    "name",
    "platform",
    "app_version",
    "client_id",
    "created",
    "last_seen",
    "revoked_at",
    "revoked_by",
    "revoked_why",
)
# a device's columns and when its sign-in ends: every refresh row of a sign-in carries the same absolute_until
SELECT_DEVICE = (
    f"SELECT {', '.join(DEVICE_COLUMNS)}, (SELECT absolute_until FROM mobile_refresh r WHERE r.device_id = "
    "mobile_devices.id LIMIT 1) FROM mobile_devices"
)


class DeviceLimit(Exception):
    """The person already has MAX_DEVICES active devices."""


class DeviceDb:
    """mdb: the hub's MonitorDb (its connection and lock). clock: unix seconds."""

    def __init__(self, mdb, clock: Callable[[], float]):
        self.mdb, self.clock = mdb, clock
        self._ready = False
        self._touched: dict[str, float] = {}
        self._pruned = float("-inf")
        self._lock = threading.Lock()
        # The resolver reads a device on EVERY request: a short cache keeps it off mdb._lock (the hub.sqlite
        # connection's lock, shared with the station's ingest). Every write here bumps a generation and clears it (see
        # _tx; a read that began before a write never stores its row), so a revoke is immediate in this process;
        # another task's cache (a standby across a handoff) can be at most CACHE_S stale.
        self._cache: dict[str, tuple[float, dict | None]] = {}
        self._gen = 0
        # fn(device_id) -> bool: its alert registration works (AuthService sets it). Never called inside a transaction.
        self.alerting: Callable[[str], bool] = lambda did: False

    # -- plumbing -------------------------------------------------------------------------------------------------

    def _q(self, sql: str, params=()) -> list[tuple]:
        """A read; [] while the tables don't exist yet (nobody has signed in)."""
        try:
            with self.mdb._lock:
                return self.mdb.db.execute(sql, params).fetchall()
        except Exception as e:  # sqlite3.OperationalError (not imported here: see test_api_v1)
            if "no such table" in str(e):
                return []
            raise

    def _tx(self, work: Callable):
        """work(db) in one IMMEDIATE transaction under the lock; the tables made first, once."""
        with self.mdb._lock:
            db = self.mdb.db
            if not self._ready:
                db.executescript(SCHEMA)
                self._ready = True
            db.execute("BEGIN IMMEDIATE")
            try:
                out = work(db)
                db.execute("COMMIT")
                with self._lock:             # after the commit: a reader that started before it never caches its row
                    self._gen += 1
                    self._cache.clear()
                return out
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    @staticmethod
    def _device(r) -> dict:
        d = dict(zip((*DEVICE_COLUMNS, "ends_at"), r))
        d["ends_at"] = d["ends_at"] or 0.0  # no refresh token left: the sign-in has ended and was pruned
        d["active"] = d["revoked_at"] is None
        return d

    # -- reads ----------------------------------------------------------------------------------------------------

    def device(self, did: str) -> dict | None:
        now = self.clock()
        with self._lock:
            hit = self._cache.get(did)
            if hit and now - hit[0] < CACHE_S:
                return dict(hit[1]) if hit[1] else None
            gen = self._gen                  # a write that lands during the read below moves it (see _tx)
        r = self._q(f"{SELECT_DEVICE} WHERE id = ?", (did,))
        row = self._device(r[0]) if r else None
        with self._lock:
            if gen == self._gen:             # no write since the read began: the row is not older than the database
                if len(self._cache) > 4096:
                    self._cache.clear()
                self._cache[did] = (now, row)
        return dict(row) if row else None

    def device_active(self, did: str) -> bool:
        """Is this device not revoked? (The person is checked by AuthService.device_active.)"""
        d = self.device(did)
        return bool(d and d["active"])

    @staticmethod
    def _fetch(db, did: str) -> dict | None:
        r = db.execute(f"{SELECT_DEVICE} WHERE id = ?", (did,)).fetchone()
        return DeviceDb._device(r) if r else None

    def devices(self, email: str = "") -> list[dict]:
        """Active devices and the ones revoked in the last KEEP_REVOKED_S, newest first; one person's or everyone's."""
        floor = self.clock() - KEEP_REVOKED_S
        rows = self._q(
            f"{SELECT_DEVICE} "
            "WHERE (revoked_at IS NULL OR revoked_at >= ?)"
            + (" AND email = ?" if email else "")
            + " ORDER BY created DESC, id",
            (floor, email) if email else (floor,),
        )
        return [self._device(r) for r in rows]

    def active_count(self, email: str) -> int:
        r = self._q("SELECT COUNT(*) FROM mobile_devices WHERE email = ? AND revoked_at IS NULL", (email,))
        return r[0][0] if r else 0

    def emails_with_devices(self) -> set[str]:
        return {r[0] for r in self._q("SELECT DISTINCT email FROM mobile_devices WHERE revoked_at IS NULL")}

    # -- how long a session lasts (#1252) -------------------------------------------------------------------------

    def alerts_seen(self, did: str) -> float:
        """When the device's alert registration was last noted as working; 0 when never."""
        r = self._q("SELECT seen FROM mobile_alerts WHERE device_id = ?", (did,))
        return r[0][0] if r else 0.0

    def saw_alerts(self, did: str) -> None:
        """Its registration works now: noted at most daily, as bookkeeping (a task that may not write skips it)."""
        now = self.clock()
        if now - self.alerts_seen(did) < ALERT_SEEN_EVERY_S:
            return
        from sizeup.fence import bookkeeping

        with bookkeeping():
            self._tx(lambda db: db.execute(
                "INSERT INTO mobile_alerts (device_id, seen) VALUES (?, ?) "
                "ON CONFLICT(device_id) DO UPDATE SET seen = excluded.seen", (did, now)))

    @staticmethod
    def _deadline(idle: float, absolute: float, alerts, working: bool) -> float:
        """THE rule for when a sign-in with these limits ends if the app is not opened again. alerts: the device's
        (seen, over) row or None. With a working alert registration only the absolute limit; without, the idle one, but
        not sooner than ALERT_GRACE_S after a registration was last seen working. A phone already told its session is
        over stays signed out, whatever a registration says later."""
        seen, over = alerts or (0.0, 0)
        if over:
            return 0.0
        if working:
            return absolute
        return min(absolute, max(idle, seen + ALERT_GRACE_S if seen else 0.0))

    def session_until(self, did: str) -> float:
        """When this device's sign-in ends if the app is not opened again; 0 with no live refresh token. rotate(), the
        push sender, a stream's check and the admin's list all go by it."""
        r = self._q("SELECT MAX(idle_until), MAX(absolute_until) FROM mobile_refresh WHERE device_id = ? AND dead = 0",
                    (did,))
        if not r or r[0][0] is None:
            return 0.0
        working = self.alerting(did)
        a = self._q("SELECT seen, over FROM mobile_alerts WHERE device_id = ?", (did,))
        return self._deadline(r[0][0], r[0][1], a[0] if a else None, working)

    # -- authorization codes --------------------------------------------------------------------------------------

    def put_code(
        self, code: str, email: str, session: str, challenge: str, client_id: str, redirect_uri: str, device_name: str,
        operator_id: int = 0,
    ) -> None:
        now = self.clock()

        def work(db):
            db.execute("DELETE FROM mobile_codes WHERE expires < ?", (now - CODE_PRUNE_S,))  # old ones, used or not
            db.execute(
                "DELETE FROM mobile_codes WHERE email = ? AND used IS NULL AND hash NOT IN (SELECT hash FROM "
                "mobile_codes WHERE email = ? AND used IS NULL AND expires >= ? "
                "ORDER BY expires DESC, rowid DESC LIMIT ?) AND expires >= ?",
                (email, email, now, MAX_OUTSTANDING_CODES - 1, now),
            )  # cap, newest kept
            db.execute(
                "INSERT INTO mobile_codes (hash, email, session, challenge, client_id, redirect_uri, "
                "device_name, expires, operator_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    digest(code),
                    email,
                    session[:64],
                    challenge,
                    client_id,
                    redirect_uri,
                    device_name[:NAME_MAX],
                    now + CODE_TTL_S,
                    operator_id,
                ),
            )

        self._tx(work)

    def take_code(self, code: str) -> tuple[str, dict | None]:
        """Spend a code: ("ok", row) the first time, while it lives; ("replay", row) when it was spent before (the
        device it made, if any, is revoked: its tokens are in the wrong hands or the app replayed them); ("expired",
        None); ("unknown", None). Spent on first presentation, whatever the caller does with the answer."""
        now, h = self.clock(), digest(code)

        def work(db):
            r = db.execute(
                "SELECT email, session, challenge, client_id, redirect_uri, device_name, expires, used, "
                "device_id, operator_id FROM mobile_codes WHERE hash = ?",
                (h,),
            ).fetchone()
            if r is None:
                return UNKNOWN, None
            row = dict(
                zip(
                    (
                        "email",
                        "session",
                        "challenge",
                        "client_id",
                        "redirect_uri",
                        "device_name",
                        "expires",
                        "used",
                        "device_id",
                        "operator_id",
                    ),
                    r,
                )
            )
            if row["used"] is not None:
                if row["device_id"]:
                    self._revoke(db, row["device_id"], now, "", "authorization code replayed")
                return REPLAY, row
            db.execute("UPDATE mobile_codes SET used = ? WHERE hash = ?", (now, h))
            return (EXPIRED, None) if row["expires"] < now else (OK, row)

        return self._tx(work)

    # -- enrollment and refresh -----------------------------------------------------------------------------------

    def enroll(
        self, code: str, email: str, name: str, platform: str, app_version: str, client_id: str, reuse: str = "",
        operator_id: int = 0,
    ) -> tuple[dict, str]:
        """A device for a spent code: (device, refresh token). reuse: the id of this person's own active device the
        app already holds (signing in again at its absolute limit): it is kept, its old refresh tokens dropped, so a
        re-sign-in never costs a slot. DeviceLimit when the person has MAX_DEVICES others."""
        now, token = self.clock(), secrets.token_urlsafe(32)

        def work(db):
            did = ""
            if reuse:
                r = db.execute(
                    "SELECT 1 FROM mobile_devices WHERE id = ? AND email = ? AND operator_id = ? AND revoked_at IS NULL",
                    (reuse, email, operator_id),
                ).fetchone()
                did = reuse if r else ""
            if did:
                db.execute("DELETE FROM mobile_refresh WHERE device_id = ?", (did,))
                db.execute("DELETE FROM mobile_alerts WHERE device_id = ?", (did,))  # a new sign-in starts afresh
                db.execute(
                    "UPDATE mobile_devices SET name = ?, platform = ?, app_version = ?, client_id = ?, "
                    "last_seen = ? WHERE id = ?",
                    (name[:NAME_MAX], platform, app_version[:VERSION_MAX], client_id, now, did),
                )
            else:
                n = db.execute(
                    "SELECT COUNT(*) FROM mobile_devices WHERE email = ? AND revoked_at IS NULL", (email,)
                ).fetchone()[0]
                if n >= MAX_DEVICES:
                    raise DeviceLimit(email)
                did = "dv" + secrets.token_hex(8)
                db.execute(
                    "INSERT INTO mobile_devices (id, email, operator_id, name, platform, app_version, client_id, "
                    "created, last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (did, email, operator_id, name[:NAME_MAX], platform, app_version[:VERSION_MAX], client_id, now, now),
                )
            db.execute(
                "INSERT INTO mobile_refresh (hash, device_id, issued, idle_until, absolute_until) "
                "VALUES (?, ?, ?, ?, ?)",
                (digest(token), did, now, now + IDLE_S, now + ABSOLUTE_S),
            )
            db.execute("UPDATE mobile_codes SET device_id = ? WHERE hash = ?", (did, digest(code)))
            return self._fetch(db, did)

        return self._tx(work), token

    def rotate(self, token: str, app_version: str = "") -> tuple[str, dict | None, str]:
        """Exchange a refresh token for a new one: (status, device, new token).

        A token's exchange issues a child. While none of its children has been presented it may be exchanged again (an
        answer that never arrived), for RETRY_S from its first exchange and for at most MAX_CHILDREN children; all of
        them stay good. The first child presented wins: its parent and its siblings are dead. A dead token presented,
        or an exchanged one past RETRY_S, is reuse: the device is revoked.

        "ok" (device["retried"]: how many children the token already had); "unknown" (never issued, or long gone);
        "expired" (past _deadline: sign in again); "revoked" (the device was); "reuse"; "limit" (it has
        MAX_CHILDREN: nothing is issued or revoked)."""
        now, h, new = self.clock(), digest(token), secrets.token_urlsafe(32)
        owner = self.device_of_refresh(token)
        working = bool(owner) and self.alerting(owner)  # asked before the transaction, and notes "seen"

        def work(db):
            r = db.execute(
                "SELECT device_id, idle_until, absolute_until, used, parent, dead FROM mobile_refresh WHERE hash = ?",
                (h,),
            ).fetchone()
            if r is None:
                return UNKNOWN, None, ""
            did, idle, absolute, used, parent, dead = r
            d = self._fetch(db, did)
            if d is None:
                return UNKNOWN, None, ""
            if d["revoked_at"] is not None:
                return REVOKED, d, ""
            if dead or (used is not None and now > used + RETRY_S):
                self._revoke(db, did, now, "", "refresh token reused")
                return REUSE, self._fetch(db, did), ""
            alerts = db.execute("SELECT seen, over FROM mobile_alerts WHERE device_id = ?", (did,)).fetchone()
            if now > self._deadline(idle, absolute, alerts, working):
                db.execute(
                    "INSERT INTO mobile_alerts (device_id, over) VALUES (?, 1) "
                    "ON CONFLICT(device_id) DO UPDATE SET over = 1", (did,))
                return EXPIRED, d, ""
            d["retried"] = 0
            if used is None:
                db.execute("UPDATE mobile_refresh SET used = ? WHERE hash = ?", (now, h))
                if parent:  # the first child presented: its parent and its siblings are dead
                    db.execute(
                        "UPDATE mobile_refresh SET dead = 1 WHERE hash = ? OR (parent = ? AND hash != ?)",
                        (parent, parent, h),
                    )
            else:
                d["retried"] = db.execute("SELECT COUNT(*) FROM mobile_refresh WHERE parent = ?", (h,)).fetchone()[0]
                if d["retried"] >= MAX_CHILDREN:
                    return LIMIT, d, ""
            db.execute(
                "INSERT INTO mobile_refresh (hash, device_id, issued, idle_until, absolute_until, parent) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (digest(new), did, now, min(now + IDLE_S, absolute), absolute, h),
            )
            db.execute(
                "UPDATE mobile_devices SET last_seen = ?, app_version = CASE WHEN ? != '' THEN ? "
                "ELSE app_version END WHERE id = ?",
                (now, app_version, app_version[:VERSION_MAX], did),
            )
            d["last_seen"] = now
            if app_version:
                d["app_version"] = app_version[:VERSION_MAX]
            return OK, d, new

        return self._tx(work)

    def prune(self) -> int:
        """Delete the refresh tokens whose sign-in has ended (until then dead and exchanged ones are kept, so reuse is
        seen however late): at most once an hour, from the hub's janitor, a batch at a time so the lock is let go.
        Bookkeeping: a task that may not write skips it. How many went."""
        now = self.clock()
        if now - self._pruned < PRUNE_EVERY_S:
            return 0
        self._pruned = now
        if not self._q("SELECT 1 FROM mobile_refresh WHERE absolute_until < ? LIMIT 1", (now,)):
            return 0
        from sizeup.fence import bookkeeping

        total = 0
        while True:
            with bookkeeping(), self.mdb._lock:
                n = self.mdb.db.execute(
                    "DELETE FROM mobile_refresh WHERE hash IN "
                    "(SELECT hash FROM mobile_refresh WHERE absolute_until < ? LIMIT ?)",
                    (now, PRUNE_BATCH),
                ).rowcount
            total += max(n, 0)
            if n < PRUNE_BATCH:
                return total

    def device_of_refresh(self, token: str) -> str:
        """The device a refresh token belongs to ("" when unknown): a logout proves the device by holding it."""
        r = self._q("SELECT device_id FROM mobile_refresh WHERE hash = ?", (digest(token),))
        return r[0][0] if r else ""

    # -- revoking -------------------------------------------------------------------------------------------------

    @staticmethod
    def _revoke(db, did: str, now: float, by: str, why: str) -> bool:
        n = db.execute(
            "UPDATE mobile_devices SET revoked_at = ?, revoked_by = ?, revoked_why = ? "
            "WHERE id = ? AND revoked_at IS NULL",
            (now, by[:254], why[:120], did),
        ).rowcount
        db.execute("DELETE FROM mobile_refresh WHERE device_id = ?", (did,))
        return n > 0

    def revoke(self, did: str, by: str = "", why: str = "") -> dict | None:
        """The device now revoked (its refresh tokens deleted), or None when there was no such active device."""
        now = self.clock()

        def work(db):
            if not self._revoke(db, did, now, by, why):
                return None
            return self._fetch(db, did)

        if not self._q("SELECT 1 FROM mobile_devices WHERE id = ? AND revoked_at IS NULL", (did,)):
            return None  # no write at all for a device that isn't there
        return self._tx(work)

    def revoke_all(self, email: str, by: str = "", why: str = "") -> list[dict]:
        """Every active device of a person (a deactivated user's): the ones revoked."""
        out = []
        for d in self.devices(email):
            if d["active"] and (done := self.revoke(d["id"], by, why)):
                out.append(done)
        return out

    def touch(self, did: str) -> None:
        """last_seen, at most every TOUCH_S per device: bookkeeping (a fenced task skips it, the request goes on)."""
        now = self.clock()
        with self._lock:
            if now - self._touched.get(did, -1e18) < TOUCH_S:
                return
            if len(self._touched) > 4096:
                self._touched.clear()
            self._touched[did] = now
        from sizeup.fence import bookkeeping

        with bookkeeping(), self.mdb._lock:  # one autocommit write: the device is there, so its table is
            self.mdb.db.execute(
                "UPDATE mobile_devices SET last_seen = ? WHERE id = ? AND revoked_at IS NULL", (now, did)
            )
