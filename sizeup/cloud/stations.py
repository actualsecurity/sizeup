"""Who a station is, on the hub (multi-station design A1): each station's own token, and who may post as which
station id. docs/cloud.md "How station authentication works" explains it end to
end; this is the code.

Tokens
    sz1.<id>.<secret>   a station's own token: the format version, the station id ([station] id, e.g. "pcfd-hq": lower
                        case letters, digits, - and _, at most 40) and 32 random bytes (secrets.token_urlsafe: 43
                        characters). Made here, shown to the admin ONCE (Settings > Platform > Stations, or the CLI
                        below), never stored: hub.sqlite keeps sha256(token) only. The station keeps it in
                        /etc/sizeup/station.env as SIZEUP_STATION_TOKEN (the hub itself reads no token from its environment).
    status tokens       read only, GET /api/station/status (the deploy check): HMAC-SHA256(token, "sizeup-status-token-v1")
                        of a station's token (health.status_token), or
                        [cloud] status_token / SIZEUP_STATUS_TOKEN. hub.sqlite keeps sha256(status token) only.

Why a plain SHA-256 and not a password hash or a pepper: the secret is 256 random bits, not something a person chose,
so there is nothing to guess. A slow hash protects low-entropy secrets from a stolen database; here a stolen hub.sqlite
(or its replica) gives hashes no one can turn back into a token, and verifying stays a microsecond. Every comparison is
hmac.compare_digest, and an unknown id is compared against a dummy hash, so the time taken says nothing about a token.

Every /api/station/ request goes through Hub._principal (sizeup/cloud/hub.py): the bearer -> a Principal (the station id
it proves). The payload's own id ("station" on events and logs, status "id" on state) must be that id, or be absent (a
station from before this sends none on some posts): another id is refused (401, reason "id_mismatch") and logged once.
Everything after uses the authenticated id (the log stream's name, sizeup/cloud/cwlogs.py; the status "id").

Rotate never locks a station out (#1069): the old token keeps working until the station itself first posts on the new
one (state, events, the job poll: settle(); a hello, an admin's test, doesn't count), ROTATE_GRACE_S at most (time to
reach the firehouse PC); its status token keeps the whole ROTATE_GRACE_S (the deploy check's GitHub secret). Rotated
again before that, the token kept stays the station's (the never-used one in between ends). A leaked token is Revoked
(at once), then given a New token.

Failed attempts (FailLimit, #1069): past FAIL_MAX refusals in FAIL_WINDOW_S from one client (Cloudflare's
CF-Connecting-IP), its further unknown tokens are a bare 429 (rate_limited, not logged; a known station's
revoked token always gets its reason, so its log says what to do). A valid token is always served, so a
station behind the same NAT as a misconfigured one, or one just given its right token, is never locked out. (The secret
is 256 random bits behind Cloudflare Access: the limit bounds the noise, guessing was never possible.)

Refusals (401 JSON {error, reason}; the station's log says the reason, sizeup/cloud/client.py):
    no_token        no bearer
    token_unknown   not a token this hub knows (wrong, mistyped, or a rotated one the station has replaced or that is
                    past its ROTATE_GRACE_S)
    token_revoked   a station's own token, revoked by an admin (said only to the right token: a guess learns nothing)
    read_only       a status token on anything but GET /api/station/status
    id_mismatch     the payload names another station than the token's

The registry: hub.sqlite table "stations", made by the first add (never at the hub's start: tests/test_startup_writes.py).
Reads go to the database on each request (an indexed row, cheap), so a revoke from the CLI in another process takes
effect at the next request too. Last used: in memory, written at most every TOUCH_S (bookkeeping: skipped when fenced).

    python -m sizeup.cloud.stations [--state DIR] list
    python -m sizeup.cloud.stations [--state DIR] add <id> [--name NAME]       prints the token and its status token once
    python -m sizeup.cloud.stations [--state DIR] rotate <id>                  ... a new pair; the old token until the new
                                                                               one's first use (ROTATE_GRACE_S at most)
    python -m sizeup.cloud.stations [--state DIR] revoke <id>                  refused from its next request
    python -m sizeup.cloud.stations [--state DIR] delete <id>                  a revoked one's entry removed (its
                                                                               metrics left out when read, removed at
                                                                               the hub's next janitor turn)
    python -m sizeup.cloud.stations [--state DIR] rename <id> <name>
--state: the hub's state dir (SIZEUP_STATE_DIR, /data in the task). Meant for an emergency inside the hub task (aws ecs
execute-command): every change refuses unless this task holds the leader's lease now (leader_problem: the supervisor's
<SIZEUP_RUN_DIR>/lease.json; --no-lease only on a hub without the supervisor), and writes the Settings audit too.

The hub takes ONE station's word, the primary's (primary_id). Another station's events, state, jobs, aircraft and vessels
are refused (409, reason "multi_station_off") and shown on Health, unless an admin let it in to LISTEN (#1071 H3b, act
"listen" / "stop"): then its posts are taken and nothing it hears changes anything (sizeup/cloud/listen.py). Kept in
hub.sqlite meta "station_listen", {id: {at, by}}; none by default, never the primary, gone with a revoke or a delete. Its hello, status and logs (its own stream) still go through. The record is
hub.sqlite meta "station_legacy_id" (the key's name is from the shared token this hub once had, and an older build
reads it after a rollback). With none, the primary is the station added first among those whose token isn't revoked,
whichever posts first; the leader writes it down as soon as it is known (record_primary). Deleting the
primary's entry clears the record, so another station can take over. Adoption: the hub answers each state post with the
id it took it as ("station"); the station sends that id from then on (sizeup/cloud/station.py StationLink.adopt).

What renames left behind (the shared token's station could be given another id; nothing makes new ones):
    aliases     the primary's former ids (meta "station_legacy_aliases"): still taken from its own token as the current
                id, so a station whose [station] id still says one keeps working. Never another station's own id. Dropped
                once the station has posted as the current id, with its config saying it too, for ALIAS_DROP_S
    history     signal metrics still to move to the new id (meta "station_renames", moves()): moved in the background
                at each janitor turn (sizeup/cloud/metricstore.py rename_station), so a takeover's copy restored from
                before a rename moves too
A request whose payload names an id the token isn't (id_mismatch) is kept (mismatch()): Health raises "Station
rejected: id mismatch" while it goes on (sizeup/cloud/health.py), and the hub logs it at most once a minute.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Callable

from sizeup.cloud.health import status_token

PREFIX = "sz1"
ID = re.compile(r"[a-z0-9][a-z0-9_-]{0,39}")
TOKEN = re.compile(r"sz1\.([a-z0-9][a-z0-9_-]{0,39})\.([A-Za-z0-9_-]{43})")
NAME_MAX = 60
ROTATE_GRACE_S = 86400.0    # a rotated token still works until the new one's first use, this long at most (#1069)
FAIL_WINDOW_S = 60.0        # failed station auth counted per client over this window (FailLimit)
FAIL_MAX = 20               # ... past this many, its refusals are a bare 429 (a valid token still served)
FAIL_KEYS_MAX = 1024        # clients tracked at most (the stalest dropped first)
TOUCH_S = 300.0             # last used: written to hub.sqlite at most this often per station
OTHERS_SHOWN_S = 3600.0     # another station refused (multi-station off): said on Health and the card this long
MISMATCH_HOLD_S = 120.0     # an id_mismatch refusal this recent: Health's "Station rejected" holds (the station retries
                            # every few seconds, so a gap this long means it stopped)
REFUSALS_MAX = 64           # stations whose refusals are kept (refused(): the stalest dropped first)
ALIAS_DROP_S = 3600.0       # the station posting as the current id, from its config, this long: former ids dropped
META_LEGACY = "station_legacy_id"
META_ALIASES = "station_legacy_aliases"
META_RENAMES = "station_renames"
META_LISTEN = "station_listen"       # the stations let in to listen: id -> {at, by} (listening())
META_BEFORE = "station_primary_before"     # the primary deleted last: {was: [its ids], at, until, skew, deleted}, and of
                                           # the one after it {first, clock, sent, copies} (primary_since())
META_UNTIL = "station_primary_until"       # the primary revoked last: {id, revoked, until, skew} (_until())
SILENT_MAX_S = 600.0        # ... this long before its revoke at most
OVERLAP_S = 120.0           # the next one's events count from this long before: what was on the air at the revoke, whole
BEFORE_MAX_S = 3600.0       # ... and for this long after the next one's first state post at most
SENT_KEPT = 1000            # the next one's event ids kept meanwhile
STEP_S = 60.0               # a skew that moves by more: its clock was set
META_DELETED = "station_deleted"     # deleted stations: id -> {at, by, hash} (its token still refused as revoked)
DELETED_MAX = 32                     # ... the newest kept
_DUMMY = hashlib.sha256(b"sizeup: no such station").hexdigest()

SCHEMA = """CREATE TABLE IF NOT EXISTS stations (
  id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', hash TEXT NOT NULL, status_hash TEXT NOT NULL,
  prev_hash TEXT, prev_status_hash TEXT, prev_until REAL,
  created REAL NOT NULL, created_by TEXT NOT NULL DEFAULT '', rotated REAL, revoked REAL, last_used REAL)"""
COLUMNS = ("id", "name", "hash", "status_hash", "prev_hash", "prev_status_hash", "prev_until", "created", "created_by",
           "rotated", "revoked", "last_used")

REASONS = {
    "no_token": "no station token (Authorization: Bearer)",
    "token_unknown": "unknown station token",
    "token_revoked": "this station's token was revoked (Settings > Platform > Stations: Rotate issues a new one)",
    "read_only": "a status token: it opens GET /api/station/status only",
    "id_mismatch": "the token belongs to another station id than the one this request names",
    "multi_station_off": "multi-station isn't enabled yet: this hub takes one station",
}


class Refused(Exception):
    """A request the hub won't take as any station. reason: a key of REASONS (fixed text: never the token)."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(REASONS[reason] + (f": {detail}" if detail else ""))
        self.reason = reason


class StationError(ValueError):
    """An admin's request that can't be done (fixed text, safe to show)."""


@dataclass(frozen=True)
class Principal:
    """Who a request is. id: the station id it proves. via: "own" (its sz1 token) | "status" (a read-only one)."""
    id: str
    via: str
    read_only: bool = False
    # its own token's CURRENT one while a rotated-out one still opens: the hub ends the old one once the station itself
    # posts on this one (settle(); never on a hello, an admin's test)
    replaces: bool = field(default=False, compare=False)


def digest(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def make_token(sid: str) -> str:
    return f"{PREFIX}.{sid}.{secrets.token_urlsafe(32)}"


def _same(a: str, b: str | None) -> bool:
    return hmac.compare_digest(a.encode(), (b or _DUMMY).encode())


def grace_words(s: float = ROTATE_GRACE_S) -> str:
    return f"{s / 3600:g} h" if s >= 3600 else f"{s / 60:g} min"


class FailLimit:
    """Failed station auth per client (#1069): failed(key) counts one and says whether the client is past FAIL_MAX in
    FAIL_WINDOW_S. Only refusals are ever counted or limited: the caller resolves the token first, so a valid one is
    always served (never a lockout)."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._f: dict[str, deque] = {}
        self._lock = threading.Lock()
        self.limited = 0                      # refusals answered 429 since the start (Health / tests)

    def failed(self, key: str) -> bool:
        now = self.clock()
        with self._lock:
            q = self._f.get(key)
            if q is None:
                if len(self._f) >= FAIL_KEYS_MAX:
                    for k in [k for k, v in self._f.items() if not v or now - v[-1] > FAIL_WINDOW_S]:
                        del self._f[k]
                    if len(self._f) >= FAIL_KEYS_MAX:
                        del self._f[min(self._f, key=lambda k: self._f[k][-1])]
                q = self._f[key] = deque(maxlen=FAIL_MAX + 1)
            q.append(now)
            while q and now - q[0] > FAIL_WINDOW_S:
                q.popleft()
            over = len(q) > FAIL_MAX
            if over:
                self.limited += 1
            return over


class StationRegistry:
    """The hub's stations (hub.sqlite "stations") and which of them it takes. mdb: the hub's MonitorDb."""

    def __init__(self, mdb, configured_status: str = "",
                 clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        """configured_status: [cloud] status_token / SIZEUP_STATUS_TOKEN, a read-only bearer of its own besides each
        station's status token."""
        self.mdb, self.clock, self.log = mdb, clock, log
        self.configured_status = configured_status or ""
        self._used: dict[str, float] = {}         # id -> last used (memory)
        self._written: dict[str, float] = {}      # id -> last used as written to hub.sqlite
        self._others: dict[str, float] = {}       # other stations refused (multi-station off): id -> when
        self._mismatch: dict | None = None        # the last id_mismatch refusal: {said, token, at, since, n}
        self._refusals: dict[str, dict] = {}      # each token id's refusals now (refused()): its row says so
        self.heard: Callable[[str, float], tuple[float | None, float]] | None = None    # the hub's: last heard, skew
        self.on_delete: Callable[[str], None] | None = None        # the hub's: drop what it keeps per station id
        self._before_lock = threading.RLock()     # a change of META_BEFORE
        self.on_carry: Callable[..., tuple[str, str]] | None = None     # ... a channel given to a station (failover.py set)
        self.on_listen: Callable[[], None] | None = None           # ... and told when who listens has changed
        self._reconf_since: float | None = None   # reconfigured(): posting as the current id from its config since
        self._lock = threading.Lock()
        self._letting = threading.Lock()          # station_listen's read-modify-writes
        self._deleting = threading.Lock()         # station_deleted's read-modify-writes (delete, add, deletion_done)

    # -- the database -------------------------------------------------------------------------------------------

    def _q(self, sql: str, params=()) -> list[tuple]:
        """A read; [] while the table doesn't exist (nobody has added a station yet)."""
        try:
            with self.mdb._lock:
                return self.mdb.db.execute(sql, params).fetchall()
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                return []
            raise

    def _w(self, sql: str, params=()) -> int:
        with self.mdb._lock:
            self.mdb.db.execute(SCHEMA)          # on first use, never at the hub's start
            return self.mdb.db.execute(sql, params).rowcount

    def row(self, sid: str) -> dict | None:
        r = self._q(f"SELECT {', '.join(COLUMNS)} FROM stations WHERE id = ?", (sid,))
        return dict(zip(COLUMNS, r[0])) if r else None

    def rows(self) -> list[dict]:
        return [dict(zip(COLUMNS, r)) for r in self._q(f"SELECT {', '.join(COLUMNS)} FROM stations ORDER BY created, id")]

    def any(self) -> bool:
        return bool(self._q("SELECT 1 FROM stations WHERE revoked IS NULL LIMIT 1"))

    # -- the primary: the one station this hub takes until multi-station ------------------------------------------

    def live_ids(self) -> list[str]:
        """The stations whose token isn't revoked, the one added first first."""
        return [r[0] for r in self._q("SELECT id FROM stations WHERE revoked IS NULL ORDER BY created, id")]

    def primary_id(self) -> str:
        """The one station this hub takes: the recorded one (hub.sqlite meta); with no record, the live station added
        first (never whichever posts first); "" with none. Read from hub.sqlite each time, so a change from the CLI
        counts at once."""
        return self.mdb.get(META_LEGACY, "") or next(iter(self.live_ids()), "")

    def primary_live(self) -> bool:
        """The primary's token isn't revoked. After a Revoke the record stays until a Delete or a new token."""
        return self._own(self.primary_id())

    def _before(self, sid: str) -> dict | None:
        """What META_BEFORE says for this station; None: nothing (primary_since)."""
        try:
            d = json.loads(self.mdb.get(META_BEFORE, "") or "{}")
            at, was, deleted = float(d["at"]), d["was"], float(d["deleted"])
        except (ValueError, TypeError, KeyError):
            return None
        first = d.get("first")
        on = sid and sid not in was and sid == self.primary_id() and (
            first is None or self.clock() - first <= BEFORE_MAX_S)
        return {**d, "at": at, "deleted": deleted} if on else None

    def primary_since(self, sid: str) -> float | None:
        """Since when the hub counts on this station, when it took over from a DIFFERENT one: OVERLAP_S before that one
        went (_until). What it heard before, the other one had (Hub._events drops it). None: no limit: not the primary,
        the same station again after a delete, or the rule is over (backlog_over; BEFORE_MAX_S after its first state
        post as the primary: a station that comes online days later brings its backlog then)."""
        d = self._before(sid)
        return d["at"] if d is not None else None

    def _until(self, sid: str, now: float) -> tuple[float, float]:
        """(until when a station revoked `now` was there, its clock's skew): now while it is connected, else when this
        process last heard it, but at most SILENT_MAX_S ago: that too when it never did (since a hub restart, or in the
        CLI's process). Its token's last use says nothing here: its logs and metrics move that too."""
        t, skew = self.heard(sid, now) if self.heard is not None else (None, 0.0)
        return min(now, max(now - SILENT_MAX_S, t or 0.0)), skew

    def _keep(self, d: dict) -> None:
        self.mdb.put(META_BEFORE, json.dumps(d, separators=(",", ":")))

    def backlog_over(self, sid: str, why: str) -> None:
        """All the primary sends from now on is taken as new, whatever its time."""
        with self._before_lock:
            if self._before(sid) is None:
                return
            self.forget_meta(META_BEFORE)
        self.log(f"stations: {sid}: its events are no longer checked for being old: {why}")

    def primary_clock(self, sid: str, was: tuple | None, now: tuple) -> None:
        """A state post of the primary's: (skew, boot_id, wall_steps) as it says them now, and in its post before (None: a
        part it can't tell). While primary_since holds, a clock that was set ends it: an event queued under the old one
        can't be dated. That is a skew that moved by more than STEP_S since the first known, or a new boot that stepped
        its clock already (what it was before isn't known). A reboot or a small step alone changes nothing."""
        with self._before_lock:
            d = self._before(sid)
            if d is None:
                return
            (skew0, boot0, _), (skew, boot, steps) = d.get("clock") or was or (None, None, None), now
            if None not in (skew0, skew) and abs(skew - skew0) > STEP_S or (
                    None not in (boot0, boot) and boot != boot0 and steps):
                return self.backlog_over(sid, "its clock changed")
            new = {**d, "first": d["first"] if d.get("first") is not None else self.clock(),
                   "clock": [skew if skew0 is None else skew0, boot or boot0, steps]}
            if (new["first"], new["clock"][:2]) != (d.get("first"), (d.get("clock") or [])[:2]):
                self._keep(new)

    def primary_sent(self, sid: str, ids: list[str]) -> dict | None:
        """These ids are the primary's own (written down before its events are applied: never taken for the old one's).
        -> _before() with them."""
        with self._before_lock:
            d = self._before(sid)
            if d is None:
                return None
            sent = list(dict.fromkeys([*(d.get("sent") or []), *ids]))[-SENT_KEPT:]
            d = {**d, "sent": sent}
            if ids:
                self._keep(d)
            return d

    def primary_copy(self, sid: str, old: str, new: str) -> None:
        """The primary's `new` was dropped as its copy of the old one's `old`: no other event of its can be that too."""
        with self._before_lock:
            d = self._before(sid)
            if d is not None and (d.get("copies") or {}).get(old) != new:
                self._keep({**d, "copies": {**(d.get("copies") or {}), old: new}})

    def record_primary(self) -> str:
        """primary_id(), written down the first time it is known, by a task that may write (the leader; never a standby
        or a fenced one): it then stays through a revoke, and a build from before this finds it after a rollback."""
        with self._lock:
            rec = self.mdb.get(META_LEGACY, "")
            cur = rec or next(iter(self.live_ids()), "")
            if cur and not rec and self.mdb.may_write():
                try:
                    self.mdb.put(META_LEGACY, cur)
                    self.log(f"stations: {cur} is the hub's station")
                    self._listen(cur, None)
                except Exception as e:  # noqa: BLE001 - the same answer without it; the next post records it
                    self.log(f"stations: the hub's station not saved: {type(e).__name__}")
            return cur

    def aliases(self) -> list[str]:
        """The primary's former ids, still taken from it as the current one (oldest first)."""
        v = self.mdb.get(META_ALIASES, "")
        return [a for a in v.split("\n") if a] if v else []

    def forget_meta(self, *keys: str) -> None:
        """hub.sqlite meta keys gone."""
        with self.mdb._lock:
            for k in keys:
                self.mdb.db.execute("DELETE FROM meta WHERE key = ?", (k,))

    def _own(self, sid: str) -> bool:
        """sid is a station with its own (not revoked) token."""
        row = self.row(sid) if sid and ID.fullmatch(sid) else None
        return row is not None and row["revoked"] is None

    def moves(self) -> dict[str, tuple[str, float]]:
        """Renames whose history still moves (hub.sqlite meta "station_renames", replicated): each former id -> (the id
        it is now, when it was renamed away from). Chains followed (a -> b -> c: a and b -> c), a rename back undone
        (a -> b -> a: b -> a only). Never the primary, nor an id a station has its own token for (its rows are that
        station's). Only rows from before that time move (MetricStore.rename_station before): after it the hub filed the
        station's posts under the new id, so a later row under the old id is another station's. The hub applies them to
        metrics.sqlite (not replicated) at its janitor's turns and after a takeover's settle, so a copy restored from
        before a rename still ends up under the current id."""
        try:
            log = json.loads(self.mdb.get(META_RENAMES, "") or "[]")
        except ValueError:
            return {}
        out: dict[str, tuple[str, float]] = {}
        for e in log if isinstance(log, list) else []:
            if not isinstance(e, dict):
                continue
            f, t = str(e.get("from") or ""), str(e.get("to") or "")
            try:
                at = float(e.get("at"))
            except (TypeError, ValueError):
                continue
            if not f or not t:
                continue
            for k, (v, when) in list(out.items()):
                if v == f:
                    out[k] = (t, when)
            out[f] = (t, at)
        cur = self.primary_id()
        return {k: v for k, v in out.items() if k != v[0] and k != cur and not self._own(k)}

    def reconfigured(self, claimed, config_id) -> None:
        """The primary's status: the id it posted as (claimed) and its config's [station] id. Once both have been the
        current id for ALIAS_DROP_S (it was reconfigured, and anything it still had stamped with a former id has gone
        up), the former ids aren't needed and are dropped. Anything else starts that clock again."""
        cur = self.primary_id()
        now = self.clock()
        with self._lock:
            if not (cur and isinstance(claimed, str) and claimed == cur and config_id == cur) or not self.aliases():
                self._reconf_since = None
                return
            if self._reconf_since is None:
                self._reconf_since = now
            if now - self._reconf_since < ALIAS_DROP_S:
                return
            dropped = self.aliases()
            self.forget_meta(META_ALIASES)
            self._reconf_since = None
        self.log(f"stations: {cur} is reconfigured: {', '.join(dropped)} no longer taken from it")

    # -- who is this ----------------------------------------------------------------------------------------------

    def resolve(self, bearer: str, read_only: bool = False) -> Principal:
        """The bearer -> a Principal, or Refused. read_only: GET /api/station/status, where status tokens count too."""
        now = self.clock()
        if not bearer:
            raise Refused("no_token")
        if bearer.startswith(PREFIX + "."):
            m = TOKEN.fullmatch(bearer)
            row = self.row(m.group(1)) if m else None
            h = digest(bearer)
            cur = _same(h, row["hash"] if row else None)
            prev = _same(h, row["prev_hash"] if row and (row["prev_until"] or 0) > now else None)
            if not row and m:
                gone = self.deleted().get(m.group(1))
                if gone is not None and _same(h, gone.get("hash")):
                    raise Refused("token_revoked", "deleted")       # its row deleted (#1113): still said as revoked
            if not row or not (cur or prev):
                raise Refused("token_unknown")
            if row["revoked"] is not None:
                raise Refused("token_revoked")
            return Principal(row["id"], "own", replaces=bool(cur and row["prev_hash"] is not None))
        # a status token (64 hex digits, or [cloud] status_token): read only
        st = None
        if self.configured_status and hmac.compare_digest(bearer.encode(), self.configured_status.encode()):
            st = Principal(self.primary_id(), "status", True)
        else:
            h = digest(bearer)
            for sid, sh, ph, until, revoked in self._q(
                    "SELECT id, status_hash, prev_status_hash, prev_until, revoked FROM stations"):
                if _same(h, sh) or ((until or 0) > now and _same(h, ph)):
                    if revoked is not None:
                        raise Refused("token_revoked")
                    st = Principal(sid, "status", True)
                    break
        if st is None:
            raise Refused("token_unknown")
        if not read_only:
            raise Refused("read_only")
        return st

    def settle(self, p: Principal) -> None:
        """The station itself posted on its new token (the hub calls this on its state, events and job polls, never on
        a hello: an admin testing the token must not cut the station off): the rotated-out token ends now (its status
        token keeps the rest of its grace, for the deploy check's secret). A bookkeeping write: on a fenced task the
        leader does it."""
        if not p.replaces or p.via != "own" or not p.id:
            return
        from sizeup import fence as fence_mod
        try:
            with fence_mod.bookkeeping():
                n = self._w("UPDATE stations SET prev_hash = NULL WHERE id = ? AND prev_hash IS NOT NULL", (p.id,))
        except Exception as e:  # noqa: BLE001 - the old token then ends at prev_until: never in the station's way
            self.log(f"stations: {p.id}: old token not ended yet: {type(e).__name__}")
            return
        if n:
            self.log(f"stations: {p.id} is on its new token: the old one is refused from now on")

    def claim(self, p: Principal, claimed) -> str:
        """The station id a request may act as: the principal's. claimed: the id the payload names (None / "": an
        older station that sends none). Another id: Refused("id_mismatch")."""
        c = str(claimed).strip() if isinstance(claimed, str) else ""
        if not c or c == p.id:
            return p.id
        if p.via == "own" and p.id == self.primary_id() and c in self.aliases() and not self._own(c):
            # the primary, whose config still says an id it had before a rename: as the current one. The token proves
            # the id; the former one was an admin's rename (never learned from a claim), never another station's own
            return p.id
        raise Refused("id_mismatch")

    def mismatched(self, said: str, token: str) -> dict:
        """An id_mismatch refusal: kept for Health ("Station rejected") and the card. The episode's start is kept while
        they keep coming (each within MISMATCH_HOLD_S of the last)."""
        now = self.clock()
        m = self._mismatch
        since = m["since"] if m and now - m["at"] < MISMATCH_HOLD_S else now
        self._mismatch = {"said": said, "token": token, "at": now, "since": since,
                          "n": (m["n"] + 1) if m and since == m["since"] else 1}
        return self._mismatch

    def refused(self, sid: str, reason: str, said: str = "") -> dict:
        """A request of this station's token refused (sid: the token's id): kept for its row on the Stations card,
        counted. One episode while they keep coming (each within MISMATCH_HOLD_S of
        the last): n in it, total since the hub started. An id mismatch outranks the multi-station refusal in the same
        episode (a station whose config names the hub's station but whose token is another id gets both), and the id
        the station says is kept."""
        now = self.clock()
        with self._lock:
            r = self._refusals.get(sid)
            on = r is not None and now - r["at"] < MISMATCH_HOLD_S
            if on and r["reason"] == "id_mismatch" and reason == "multi_station_off":
                reason = "id_mismatch"
            out = {"reason": reason, "said": said or (r["said"] if on and r["reason"] == reason else ""),
                   "at": now, "since": r["since"] if on else now, "n": r["n"] + 1 if on else 1,
                   "total": (r["total"] if r else 0) + 1}
            self._refusals[sid] = out
            if len(self._refusals) > REFUSALS_MAX:
                del self._refusals[min(self._refusals, key=lambda k: self._refusals[k]["at"])]
            return dict(out)

    def refusals(self, within: float = MISMATCH_HOLD_S) -> dict[str, dict]:
        """The stations whose requests are being refused now (the last one within `within` s): token id -> {reason,
        said, at, since, n, total}."""
        now = self.clock()
        with self._lock:
            return {k: dict(v) for k, v in self._refusals.items() if now - v["at"] < within}

    def mismatch(self, within: float = MISMATCH_HOLD_S) -> dict | None:
        """The id_mismatch refusals going on now (the last one within `within` s): {said, token, at, since, n}."""
        m = self._mismatch
        return dict(m) if m and self.clock() - m["at"] < within else None

    def touch(self, p: Principal) -> None:
        """A request went through: last used (memory now, hub.sqlite at most every TOUCH_S, never on a fenced task)."""
        from sizeup import fence as fence_mod
        now = self.clock()
        if p.via != "own":
            return
        key = p.id
        self._used[key] = now
        if now - self._written.get(key, 0.0) < TOUCH_S:
            return
        self._written[key] = now
        try:
            with fence_mod.bookkeeping(), self.mdb._lock:
                self.mdb.db.execute("UPDATE stations SET last_used = ? WHERE id = ?", (now, key))
        except Exception as e:  # noqa: BLE001 - bookkeeping: never in the way of the station's request
            self.log(f"stations: last used not saved: {type(e).__name__}")

    def last_used(self, sid: str, row: dict | None = None) -> float | None:
        mem = self._used.get(sid)
        db = (row or self.row(sid) or {}).get("last_used")
        return max(x for x in (mem, db) if x is not None) if (mem or db) else None

    # -- the stations let in to listen (#1071 H3b, sizeup/cloud/listen.py) -----------------------------------------------

    def listening(self) -> dict[str, dict]:
        """The stations an admin let in to listen: id -> {at: when, by}; never the primary. Read from hub.sqlite each
        time (a takeover keeps it)."""
        try:
            d = json.loads(self.mdb.get(META_LISTEN, "") or "{}")
        except ValueError:
            return {}
        if not d or not isinstance(d, dict):
            return {}
        primary = self.primary_id()
        return {k: {"at": float(v["at"]), "by": str(v.get("by") or "")} for k, v in d.items()
                if k != primary and isinstance(v, dict) and isinstance(v.get("at"), (int, float))}

    def _listen(self, sid: str, entry: dict | None) -> bool:
        """Its entry set, or (None) gone. False: there was none to drop."""
        with self._letting:
            try:
                d = json.loads(self.mdb.get(META_LISTEN, "") or "{}")
            except ValueError:
                d = {}
            d = d if isinstance(d, dict) else {}
            if entry is None and sid not in d:
                return False
            d = {**{k: v for k, v in d.items() if k != sid}, **({sid: entry} if entry is not None else {})}
            if d:
                self.mdb.put(META_LISTEN, json.dumps(d, separators=(",", ":")))
            else:
                self.forget_meta(META_LISTEN)
        if self.on_listen is not None:
            self.on_listen()
        return True

    def listen(self, sid, by: str = "") -> None:
        sid = self._id(sid)
        row = self.row(sid)
        if row is None:
            raise StationError(f"no station {sid}")
        if row["revoked"] is not None:
            raise StationError(f"{sid} is revoked: Rotate issues it a new token")
        if sid == self.primary_id():
            raise StationError(f"{sid} is the hub's station")
        if sid in self.listening():
            raise StationError(f"{sid} listens already")
        self._listen(sid, {"at": self.clock(), "by": by or ""})
        self.forget(sid)                          # (its refusals are over)
        self.log(f"stations: {sid} let in to listen by {by or 'someone'}")

    def stop(self, sid, by: str = "") -> None:
        sid = self._id(sid)
        if not self._listen(sid, None):
            raise StationError(f"{sid} doesn't listen")
        self.log(f"stations: {sid} stopped by {by or 'someone'}: refused again")

    # -- an admin's ----------------------------------------------------------------------------------------------

    @staticmethod
    def _id(sid) -> str:
        sid = str(sid or "").strip()
        if not ID.fullmatch(sid):
            raise StationError("id: lower case letters, digits, - and _ (at most 40), e.g. \"st-north\"")
        return sid

    @staticmethod
    def _name(name) -> str:
        name = " ".join(str(name or "").split())
        if len(name) > NAME_MAX:
            raise StationError(f"name: at most {NAME_MAX} characters")
        return name

    def add(self, sid, name="", by: str = "") -> str:
        """A new station: its token (shown once; only its hash kept)."""
        sid, name = self._id(sid), self._name(name)
        if self.row(sid) is not None:
            raise StationError(f"{sid} exists: Rotate issues it a new token")
        if (self.deleted().get(sid) or {}).get("pending"):
            # its old rows still being removed: a new station's must never mix with them (the hub's janitor finishes)
            raise StationError(f"{sid} was deleted and its old metrics are still being removed: try again in a few minutes")
        token = make_token(sid)
        try:
            self._w("INSERT INTO stations (id, name, hash, status_hash, created, created_by) VALUES (?, ?, ?, ?, ?, ?)",
                    (sid, name, digest(token), digest(status_token(token)), self.clock(), by or ""))
        except sqlite3.IntegrityError:
            raise StationError(f"{sid} exists: Rotate issues it a new token") from None
        with self._deleting:
            if sid in self.deleted():             # the id again, a new station: its metrics count from now on
                self._set_deleted({k: v for k, v in self.deleted().items() if k != sid})
        self.log(f"stations: {sid} added by {by or 'someone'}")
        return token

    def rotate(self, sid, by: str = "") -> str:
        """A new token for sid. The old one keeps working until the station first uses the new one, ROTATE_GRACE_S at
        most (its status token the whole ROTATE_GRACE_S); not after a revoke: then never again. A revoked station is
        active again with the new one."""
        sid = self._id(sid)
        row = self.row(sid)
        if row is None:
            raise StationError(f"no station {sid}")
        token = make_token(sid)
        now = self.clock()
        if row["revoked"] is not None:
            prev = (None, None, None)
        elif row["prev_hash"] is not None and (row["prev_until"] or 0) > now:
            # rotated again before the station came on the last new one: the token it really has stays the old one
            # (the never-used one in between ends), so a second Rotate never cuts it off
            prev = (row["prev_hash"], row["prev_status_hash"], row["prev_until"])
        else:
            prev = (row["hash"], row["status_hash"], now + ROTATE_GRACE_S)
        self._w("UPDATE stations SET hash = ?, status_hash = ?, prev_hash = ?, prev_status_hash = ?, prev_until = ?, "
                "rotated = ?, revoked = NULL WHERE id = ?",
                (digest(token), digest(status_token(token)), *prev, now, sid))
        self.log(f"stations: {sid} token rotated by {by or 'someone'}")
        return token

    def revoke(self, sid, by: str = "") -> None:
        """Refused from its next request, its previous token too."""
        sid = self._id(sid)
        row = self.row(sid)
        if row is None:
            raise StationError(f"no station {sid}")
        if row["revoked"] is not None:
            raise StationError(f"{sid} is revoked already")
        self._listen(sid, None)
        now = self.clock()
        self._w("UPDATE stations SET revoked = ?, prev_hash = NULL, prev_status_hash = NULL, prev_until = NULL "
                "WHERE id = ?", (now, sid))
        if sid == self.mdb.get(META_LEGACY, ""):         # (now: by the Delete this may be another process)
            try:
                until, skew = self._until(sid, now)
                self.mdb.put(META_UNTIL, json.dumps({"id": sid, "revoked": now, "until": until, "skew": skew},
                                                    separators=(",", ":")))
            except Exception as e:  # noqa: BLE001 - it is revoked; the Delete goes by SILENT_MAX_S then
                self.log(f"stations: {sid}: when it was last heard not saved: {type(e).__name__}")
        self.log(f"stations: {sid} revoked by {by or 'someone'}")

    def deleted(self) -> dict[str, dict]:
        """The stations deleted (#1113): id -> {at, by, hash} (hub.sqlite meta, the newest DELETED_MAX). The hash only
        so that token is still refused as revoked; never shown."""
        try:
            d = json.loads(self.mdb.get(META_DELETED, "") or "{}")
        except ValueError:
            return {}
        return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}

    def pending_deletions(self) -> list[str]:
        """Deleted stations whose metric rows the hub hasn't finished removing (the leader's janitor resumes them)."""
        return [k for k, v in self.deleted().items() if v.get("pending")]

    def deletion_done(self, sid: str) -> None:
        """Its metric rows removed (or nothing left to remove): a new station may take the id."""
        with self._deleting:
            d = self.deleted()
            if sid in d and d[sid].get("pending"):
                d[sid] = {k: v for k, v in d[sid].items() if k != "pending"}
                self._set_deleted(d)

    def _set_deleted(self, d: dict[str, dict]) -> None:
        old = sorted(d.items(), key=lambda kv: (bool(kv[1].get("pending")), kv[1].get("at") or 0))
        keep = dict(sorted(old[-DELETED_MAX:], key=lambda kv: kv[1].get("at") or 0))   # (a pending one kept first)
        if keep:
            self.mdb.put(META_DELETED, json.dumps(keep, separators=(",", ":")))
        else:
            with self.mdb._lock:
                self.mdb.db.execute("DELETE FROM meta WHERE key = ?", (META_DELETED,))

    def delete(self, sid, by: str = "") -> None:
        """A revoked station's entry removed (#1113): its row and token hash go (a minimal record stays, so its token
        is still refused as revoked), and on_delete drops what the hub keeps under its id (its signal metrics; "pending"
        until done, resumed by the leader's janitor, and the id can't be added again until then). Never an active token
        (revoke it first). The primary's: its record goes too, so another station can be the hub's."""
        sid = self._id(sid)
        row = self.row(sid)
        if row is None:
            raise StationError(f"no station {sid}")
        if row["revoked"] is None:
            raise StationError(f"{sid} is active: revoke it first")
        self._listen(sid, None)
        if sid == self.mdb.get(META_LEGACY, ""):         # (written first: while the record stands, it says nothing)
            try:
                d = json.loads(self.mdb.get(META_UNTIL, "") or "{}")
                known = (d["id"], d["revoked"]) == (sid, row["revoked"])
                until, skew = float(d["until"]), float(d["skew"])
            except (ValueError, TypeError, KeyError):
                known = False                            # (revoked by a build from before this)
            if not known:
                until, skew = row["revoked"] - SILENT_MAX_S, 0.0
            self.mdb.put(META_BEFORE, json.dumps({"was": [sid, *self.aliases()], "at": until - OVERLAP_S, "until": until,
                                                  "skew": skew, "deleted": self.clock()}, separators=(",", ":")))
        with self._deleting:             # (the janitor's deletion_done meanwhile must not drop this entry)
            self._w("DELETE FROM stations WHERE id = ?", (sid,))
            self._set_deleted({**self.deleted(), sid: {"at": self.clock(), "by": by or "", "hash": row["hash"],
                                                       "pending": True}})
        if sid == self.mdb.get(META_LEGACY, ""):
            with self._lock:
                self.forget_meta(META_LEGACY, META_ALIASES)
        self._used.pop(sid, None)
        self._written.pop(sid, None)
        self.forget(sid)
        self.log(f"stations: {sid} deleted by {by or 'someone'}")
        if self.on_delete is not None:
            try:
                self.on_delete(sid)
            except Exception as e:  # noqa: BLE001 - its rows are ignored when read anyway (metrics_ignored)
                self.log(f"stations: {sid}: its kept data not dropped: {type(e).__name__}: {e}")

    def metrics_ignored(self, sid: str) -> bool:
        """What the hub keeps per station id (its signal metrics: sizeup/cloud/metricstore.py, and all that is worked
        out from them) left out for this id, at read time: a station whose token is revoked or that was deleted, or an
        id that is none of this hub's stations (not an added one, not the primary or one of its former ids), once the
        hub knows any. Nothing is deleted: a station given a token again counts again."""
        if not sid:
            return False
        row = self.row(sid) if ID.fullmatch(sid) else None
        if row is not None:
            return row["revoked"] is not None
        if sid in self.deleted():
            return True
        primary = self.primary_id()
        if not primary and not self._q("SELECT 1 FROM stations LIMIT 1"):
            return False                          # nothing known yet (a hub before any station): all count
        return sid != primary and sid not in self.aliases()

    def rename(self, sid, name, by: str = "") -> tuple[str, str]:
        sid, name = self._id(sid), self._name(name)
        row = self.row(sid)
        if row is None:
            raise StationError(f"no station {sid}")
        self._w("UPDATE stations SET name = ? WHERE id = ?", (name, sid))
        return row["name"], name

    # -- Settings > Station > Stations -----------------------------------------------------------------------------

    def panel(self, live: Callable[[str], dict] | None = None) -> dict:
        """GET /api/cad/stations: each station (never a hash) and which one is the primary. live(id): the hub's row for
        that station (Hub.station_live: online, build, health; sizeup/cloud/stationview.py), under "live"."""
        now = self.clock()
        out = []
        for r in self.rows():
            grace = (r["prev_until"] or 0) > now
            out.append({"id": r["id"], "name": r["name"], "created": r["created"], "created_by": r["created_by"],
                        "rotated": r["rotated"], "revoked": r["revoked"], "last_used": self.last_used(r["id"], r),
                        "grace_until": r["prev_until"] if grace else None,
                        # the old token still opens (the station hasn't come on the new one yet)
                        "old_token_live": grace and r["prev_hash"] is not None,
                        **({"live": live(r["id"])} if live is not None else {})})
        return {"at": now, "stations": out,
                "primary": self.primary_id(), "aliases": self.aliases(),
                "others": self.others(),
                "mismatch": self.mismatch(),
                "refusals": self.refusals(),
                "grace_s": ROTATE_GRACE_S}

    def forget(self, sid: str) -> None:
        """A station deleted: its refusals and "other station" mark gone from memory (its card row is gone)."""
        with self._lock:
            self._refusals.pop(sid, None)
        self._others.pop(sid, None)

    def refused_other(self, sid: str) -> None:
        """A station other than the primary was refused (multi-station isn't on yet): for Health and the card."""
        self._others[sid] = self.clock()

    def others(self, within: float = OTHERS_SHOWN_S) -> dict[str, float]:
        """Other stations refused in the last `within` seconds: id -> when (the last time)."""
        now = self.clock()
        return {k: v for k, v in self._others.items() if now - v < within}

    def act(self, body: dict, by: str = "", note: Callable[[str, object, object], None] | None = None) -> dict:
        """POST /api/cad/stations {action: add {id, name?} | rename {id, name} | rotate {id} | revoke {id} |
        delete {id} | listen {id} | stop {id} | carry {unit, station, failover?}}. The answer of add / rotate carries the token and its status token: the only time they exist outside the station. note(key, old, new): the Settings audit (never a token)."""
        a = str(body.get("action") or "")
        note = note or (lambda k, o, n: None)
        if a == "add":
            token = self.add(body.get("id"), body.get("name"), by)
            sid = self._id(body.get("id"))
            note(f"stations/{sid}", None, f"added ({self._name(body.get('name')) or 'no name'})")
            return {"ok": True, "id": sid, "token": token, "status_token": status_token(token)}
        if a == "rotate":
            sid = self._id(body.get("id"))
            was = self.row(sid)
            token = self.rotate(sid, by)
            note(f"stations/{sid}", "revoked" if was and was["revoked"] is not None else "token in use",
                 "new token" + ("" if was and was["revoked"] is not None else
                                f" (old one until the station uses the new, {grace_words()} at most)"))
            # grace_s: the old token and its status token keep working this long (none after a revoke)
            return {"ok": True, "id": sid, "token": token, "status_token": status_token(token),
                    "grace_s": 0 if was and was["revoked"] is not None else ROTATE_GRACE_S}
        if a == "revoke":
            sid = self._id(body.get("id"))
            self.revoke(sid, by)
            note(f"stations/{sid}", "active", "revoked")
            return {"ok": True, "id": sid}
        if a == "delete":
            sid = self._id(body.get("id"))
            self.delete(sid, by)
            note(f"stations/{sid}", "revoked", "deleted")
            return {"ok": True, "id": sid}
        if a == "rename":
            sid = self._id(body.get("id"))
            old, new = self.rename(sid, body.get("name"), by)
            note(f"stations/{sid}/name", old, new)
            return {"ok": True, "id": sid}
        if a in ("listen", "stop"):
            sid = self._id(body.get("id"))
            (self.listen if a == "listen" else self.stop)(sid, by)
            note(f"stations/{sid}", *(("refused", "listening") if a == "listen" else ("listening", "refused")))
            return {"ok": True, "id": sid}
        if a == "carry" and self.on_carry is not None:
            if not isinstance(body.get("unit"), str) or not isinstance(body.get("station"), str) \
                    or not isinstance(body.get("failover", True), bool):
                raise StationError("carry: {unit, station: an id, \"auto\" or \"\", failover?: true or false}")
            try:
                old, new = self.on_carry(body["unit"], body["station"], body.get("failover", True))
            except ValueError as e:
                raise StationError(str(e)) from None
            note(f"carry/{body['unit'][:80]}", old, new)
            return {"ok": True, "unit": body["unit"]}
        raise StationError("action: add, rename, rotate, revoke, delete, listen or stop")


# -- the CLI (an emergency, inside the hub task) ----------------------------------------------------------------------

def _when(t) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(t)) if t else "-"


def leader_problem(no_lease: bool = False, env=None) -> str | None:
    """None when this process may write the hub's databases, else why not. The hot/cold supervisor (sizeup/handoff.py)
    writes the leader's lease to <SIZEUP_RUN_DIR>/lease.json (default /tmp/sizeup-run) and hands SIZEUP_LEASE_FILE only
    to its app child, so a shell from `aws ecs execute-command` has to find the file itself. A lease file: it must be
    ours now (fence.Fence.ok, the container's monotonic clock). None at all: refused, unless no_lease (--no-lease: a hub
    without the supervisor, one process, e.g. compose or a Mac) and nothing says this is a supervised task."""
    from pathlib import Path
    from sizeup.fence import Fence
    env = os.environ if env is None else env
    run = Path(env.get("SIZEUP_RUN_DIR", "").strip() or "/tmp/sizeup-run")
    for p in [Path(x) for x in (env.get("SIZEUP_LEASE_FILE", "").strip(),) if x] + [run / "lease.json"]:
        if p.is_file():
            return None if Fence(p, log=lambda s: None).ok() else \
                f"this task isn't the leader (its lease {p} isn't current): run this in the task that is"
    if env.get("LITESTREAM_BUCKET", "").strip() or run.is_dir():
        return (f"no lease at {run / 'lease.json'}: this task can't show it is the leader (a standby, or the supervisor "
                "isn't up): run this in the leader task")
    if not no_lease:
        return "no lease file found: on a hub without the hot/cold supervisor (one process) add --no-lease"
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m sizeup.cloud.stations",
                                 description="The hub's station tokens (docs/cloud.md: How station authentication works)")
    ap.add_argument("--state", default=os.environ.get("SIZEUP_STATE_DIR", ""),
                    help="the hub's state dir, with hub.sqlite (default: SIZEUP_STATE_DIR)")
    ap.add_argument("--by", default=os.environ.get("USER", "") or "cli", help="who is doing this (the audit)")
    ap.add_argument("--no-lease", action="store_true",
                    help="a hub without the hot/cold supervisor (one process): no lease file to check")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    p = sub.add_parser("add")
    p.add_argument("id")
    p.add_argument("--name", default="")
    sub.add_parser("rotate").add_argument("id")
    sub.add_parser("revoke").add_argument("id")
    sub.add_parser("delete").add_argument("id")
    p = sub.add_parser("rename")
    p.add_argument("id")
    p.add_argument("name")
    a = ap.parse_args(argv)
    if not a.state:
        print("stations: --state DIR (or SIZEUP_STATE_DIR): the hub's state dir", file=sys.stderr)
        return 2
    from pathlib import Path
    path = Path(a.state) / "hub.sqlite"
    if not path.is_file():
        print(f"stations: no hub.sqlite in {a.state}", file=sys.stderr)
        return 2
    if a.cmd != "list" and (why := leader_problem(a.no_lease)) is not None:
        print(f"stations: {why}", file=sys.stderr)
        return 3
    from sizeup.cloud.hubstore import MonitorDb
    reg = StationRegistry(MonitorDb(path), log=lambda s: None)

    def note(key, old, new) -> None:
        cad = Path(a.state) / "cad.sqlite"
        if not cad.is_file():
            return
        db = sqlite3.connect(cad, isolation_level=None)
        try:
            db.execute("PRAGMA busy_timeout = 5000")
            db.execute("INSERT INTO settings_audit (at, operator, section, key, old, new) VALUES (?, ?, ?, ?, ?, ?)",
                       (time.time(), f"{a.by} (CLI)", "system", key, "" if old is None else str(old),
                        "" if new is None else str(new)))
        except sqlite3.Error as e:
            print(f"stations: not in the Settings audit ({type(e).__name__})", file=sys.stderr)
        finally:
            db.close()
    try:
        if a.cmd == "list":
            pan = reg.panel()
            for s in pan["stations"]:
                state = f"revoked {_when(s['revoked'])}" if s["revoked"] else "active"
                print(f"{s['id']:<20} {s['name'] or '-':<24} {state:<28} last used {_when(s['last_used'])}")
            print(f"the hub's station: {pan['primary'] or '(none added)'}"
                  f"{' (also takes ' + ', '.join(pan['aliases']) + ')' if pan['aliases'] else ''}")
            return 0
        out = reg.act({"action": a.cmd, "id": getattr(a, "id", None), "name": getattr(a, "name", None)}, a.by, note)
    except (StationError, sqlite3.Error) as e:
        print(f"stations: {e}", file=sys.stderr)
        return 1
    if out.get("token"):
        print(f"SIZEUP_STATION_TOKEN={out['token']}")
        print(f"status token (read only, the deploy check): {out['status_token']}")
        print("Shown once: put the token in the station's /etc/sizeup/station.env (sizeup-station secrets).", file=sys.stderr)
    else:
        print("done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
