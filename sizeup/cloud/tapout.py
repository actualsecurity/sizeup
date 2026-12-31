"""Tapout posts to the hub (docs/mobile-api.md section 4.2): the ring detector's own key and its two routes.

Tapout is the ESP32 on the fire station's phone line. sizeup/prealert.py hears it through ntfy; with a key made here it
also posts to the hub. A ring that arrives both ways is one pre-alert (PreAlerts.hub_event / ring pair them). With no
active key nothing here does anything and the phone pre-alert is as it was.

Key
    tp1.<id>.<secret>   the same scheme as a station's sz1 and a worker's sw1 (sizeup/cloud/stations.py says why
                        SHA-256 is enough for 256 random bits). Made in Settings > Platform > Stations > Tapout, shown
                        once, never stored: hub.sqlite table "tapout_keys" keeps sha256(token) only. The table is made
                        by the first add, never at the hub's start (tests/test_startup_writes.py).
    It opens the two routes below and nothing else, and no station, status or worker token opens them. It is not a
    station: no row on the Stations card, no part in which station is the hub's, in coverage or in updates.
    One key is active at a time (one device, and one health for it).
    Rotate              a new token; the old one works until the new one's first event, ROTATE_GRACE_S at most.
    Revoke              refused from its next request.

Routes (Authorization: Bearer tp1...; at the edge a Cloudflare Access service token of its own)
    GET  /api/station/tapout/hello    {ok, device}: the key works. Writes nothing, not counted as heard.
    POST /api/station/tapout/events   one event, MAX_BODY at most -> 200 {ok, id, duplicate, prealert}, only once
                                      committed by the leader. 400 a bad event (don't retry), 401 {error, reason},
                                      413, 429, 503 (not the leader, or the pre-alert is off: retry, same id).
"""

from __future__ import annotations

import hmac
import json
import math
import re
import secrets
import sqlite3
import threading
import time
from typing import Callable

from sizeup import fence as fence_mod
from sizeup.cloud.stations import ID, NAME_MAX, ROTATE_GRACE_S, TOUCH_S, FailLimit, digest, grace_words

PREFIX = "tp1"
TOKEN = re.compile(r"tp1\.([a-z0-9][a-z0-9_-]{0,39})\.([A-Za-z0-9_-]{43})")
API = "/api/station/tapout/"
MAX_BODY = 4 * 1024
REFUSAL_LOG_S = 3600.0
_DUMMY = digest("sizeup: no such tapout key")

SCHEMA = """CREATE TABLE IF NOT EXISTS tapout_keys (
  id TEXT PRIMARY KEY, name TEXT NOT NULL DEFAULT '', hash TEXT NOT NULL, prev_hash TEXT, prev_until REAL,
  created REAL NOT NULL, created_by TEXT NOT NULL DEFAULT '', rotated REAL, revoked REAL, last_used REAL)"""
COLUMNS = ("id", "name", "hash", "prev_hash", "prev_until", "created", "created_by", "rotated", "revoked", "last_used")

REASONS = {
    "no_token": "no Tapout key (Authorization: Bearer)",
    "token_unknown": "unknown Tapout key",
    "token_revoked": "this Tapout key was revoked (Settings > Platform > Stations > Tapout: New key issues another)",
}

# -- the event ---------------------------------------------------------------------------------------------------

TYPES = ("ring", "heartbeat", "boot", "fault", "recovered", "note")
CODES = ("", "line_stuck", "not_armed", "low_memory", "page_failed", "page_late", "ntfy_refused", "restart_unexpected",
         "update", "other")
EVENT_ID = re.compile(r"[A-Za-z0-9_.-]{1,40}")
LINES = ("idle", "active", "stuck")
STATUS_NUMBERS = ("up_s", "boots", "seq", "rssi", "wifi_drops", "heap", "heap_block", "rings", "ignored", "ring_min_ms",
                  "hub_failed")
TITLE_MAX, TEXT_MAX = 200, 1400            # (the firmware cuts its longest, the restart report, at 1400 bytes)
AGO_MAX_S = 30 * 86400.0


class Refused(Exception):
    def __init__(self, reason: str):
        super().__init__(REASONS[reason])
        self.reason = reason


class TapoutError(ValueError):
    """An admin's request that can't be done (fixed text, safe to show)."""


class BadEvent(ValueError):
    """An event the hub will never take (fixed text, safe to answer)."""


def _number(v, lo: float, hi: float) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and lo <= v <= hi and math.isfinite(v)


def _text(d: dict, key: str, most: int) -> str:
    v = d.get(key, "")
    if not isinstance(v, str) or len(v) > most:
        raise BadEvent(f"{key}: text, at most {most} characters")
    # one line of printable text: it goes to the event log, the console and a health push
    return " ".join("".join(c if c.isprintable() else " " for c in v).split())


def _status(v) -> dict:
    """The event's status, its known fields checked; the others left out."""
    if not isinstance(v, dict):
        raise BadEvent("status: an object")
    out = {}
    for k in STATUS_NUMBERS:
        if k in v:
            if not _number(v[k], -1e12, 1e12):
                raise BadEvent(f"status.{k}: a number")
            out[k] = v[k]
    if "armed" in v:
        if not isinstance(v["armed"], bool):
            raise BadEvent("status.armed: true or false")
        out["armed"] = v["armed"]
    for k, allowed in (("line", LINES), ("ntfy", ("ok", "refused"))):
        if k in v:
            if v[k] not in allowed:
                raise BadEvent(f"status.{k}: {' | '.join(allowed)}")
            out[k] = v[k]
    if "version" in v:
        out["version"] = _text(v, "version", 40)
    if "ring_mode" in v:
        m = v["ring_mode"]
        if not (_number(m, -1e6, 1e6) or (isinstance(m, str) and len(m) <= 20)):
            raise BadEvent("status.ring_mode: a short word or a number")
        out["ring_mode"] = m
    return out


def parse_event(raw: bytes) -> dict:
    """The body of an event, checked. Unknown fields are ignored; a code this build doesn't know is "other" (a newer
    firmware's fault still shows)."""
    def constant(_):
        raise BadEvent("not a finite number")
    try:
        d = json.loads(raw.decode("utf-8"), parse_constant=constant)
    except BadEvent:
        raise
    except (ValueError, RecursionError):
        raise BadEvent("not JSON") from None
    if not isinstance(d, dict):
        raise BadEvent("a JSON object")
    if type(d.get("v")) is not int or d["v"] != 1:
        raise BadEvent("v: 1")
    eid, kind = d.get("id"), d.get("type")
    if not isinstance(eid, str) or not EVENT_ID.fullmatch(eid):
        raise BadEvent("id: letters, digits, . - _ (at most 40)")
    if not isinstance(kind, str) or kind not in TYPES:
        raise BadEvent(f"type: {' | '.join(TYPES)}")
    if not _number(d.get("ago_s"), 0, AGO_MAX_S):
        raise BadEvent("ago_s: seconds since it happened")
    at = d.get("at")
    if at is not None and not _number(at, 1, 4e9):
        raise BadEvent("at: the device's clock (seconds), or left out")
    test = d.get("test", False)
    if not isinstance(test, bool):
        raise BadEvent("test: true or false")
    code = d.get("code", "")
    if not isinstance(code, str) or len(code) > 40:
        raise BadEvent("code: a short word")
    return {"id": eid, "type": kind, "ago_s": float(d["ago_s"]), "at": None if at is None else float(at), "test": test,
            "code": code if code in CODES else "other", "title": _text(d, "title", TITLE_MAX),
            "text": _text(d, "text", TEXT_MAX), "status": _status(d.get("status", {}))}


# -- the keys ----------------------------------------------------------------------------------------------------

def make_token(kid: str) -> str:
    return f"{PREFIX}.{kid}.{secrets.token_urlsafe(32)}"


def _same(a: str, b: str | None) -> bool:
    return hmac.compare_digest(a.encode(), (b or _DUMMY).encode())


class TapoutKeys:
    """The hub's Tapout keys (hub.sqlite "tapout_keys"). mdb: the MonitorDb."""

    def __init__(self, mdb, clock: Callable[[], float] = time.time, log: Callable[[str], None] = print):
        self.mdb, self.clock, self.log = mdb, clock, log
        self.on_revoke: Callable[[], None] = lambda: None    # the pre-alert forgets what the device said on the hub
        self._active: tuple[float, str | None] = (0.0, None)     # (read at, the active key): read at most once a second
        self._written: dict[str, float] = {}
        self._lock = threading.Lock()

    def _q(self, sql: str, params=()) -> list[tuple]:
        try:
            with self.mdb._lock:
                return self.mdb.db.execute(sql, params).fetchall()
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                return []
            raise

    def _w(self, sql: str, params=()) -> int:
        with self.mdb._lock:
            self.mdb.db.execute(SCHEMA)
            n = self.mdb.db.execute(sql, params).rowcount
        self._active = (0.0, None)
        return n

    def row(self, kid: str) -> dict | None:
        r = self._q(f"SELECT {', '.join(COLUMNS)} FROM tapout_keys WHERE id = ?", (kid,))
        return dict(zip(COLUMNS, r[0])) if r else None

    def rows(self) -> list[dict]:
        return [dict(zip(COLUMNS, r)) for r in self._q(f"SELECT {', '.join(COLUMNS)} FROM tapout_keys ORDER BY created, id")]

    def active_id(self) -> str | None:
        """The key not revoked; None: the feature is off."""
        now = self.clock()
        at, kid = self._active
        if at and 0 <= now - at < 1.0:
            return kid
        r = self._q("SELECT id FROM tapout_keys WHERE revoked IS NULL LIMIT 1")
        kid = r[0][0] if r else None
        self._active = (now, kid)
        return kid

    def resolve(self, bearer: str) -> str:
        """The bearer -> the key's id, or Refused."""
        if not bearer:
            raise Refused("no_token")
        m = TOKEN.fullmatch(bearer)
        row = self.row(m.group(1)) if m else None
        h = digest(bearer)
        cur = _same(h, row["hash"] if row else None)
        prev = _same(h, row["prev_hash"] if row and (row["prev_until"] or 0) > self.clock() else None)
        if not row or not (cur or prev):
            raise Refused("token_unknown")
        if row["revoked"] is not None:
            raise Refused("token_revoked")
        return row["id"]

    def used(self, kid: str, bearer: str) -> None:
        """An event went through: the rotated-out token ends once the new one is used; last used (at most every
        TOUCH_S). Bookkeeping: never in the way of the event."""
        now = self.clock()
        try:
            with fence_mod.bookkeeping():
                if (row := self.row(kid)) and row["prev_hash"] is not None and _same(digest(bearer), row["hash"]):
                    self._w("UPDATE tapout_keys SET prev_hash = NULL, prev_until = NULL, last_used = ? WHERE id = ?",
                            (now, kid))
                    self._written[kid] = now
                    self.log(f"tapout: {kid} is on its new key: the old one is refused from now on")
                elif now - self._written.get(kid, 0.0) >= TOUCH_S:
                    self._written[kid] = now
                    self._w("UPDATE tapout_keys SET last_used = ? WHERE id = ?", (now, kid))
        except Exception as e:  # noqa: BLE001
            self.log(f"tapout: last used not saved: {type(e).__name__}")

    # -- an admin's ----------------------------------------------------------------------------------------------

    @staticmethod
    def _id(kid) -> str:
        kid = str(kid or "").strip()
        if not ID.fullmatch(kid):
            raise TapoutError("id: lower case letters, digits, - and _ (at most 40), e.g. \"tapout-hq\"")
        return kid

    @staticmethod
    def _name(name) -> str:
        name = " ".join(str(name or "").split())
        if len(name) > NAME_MAX:
            raise TapoutError(f"name: at most {NAME_MAX} characters")
        return name

    def _existing(self, kid: str) -> dict:
        row = self.row(kid)
        if row is None:
            raise TapoutError(f"no key {kid}")
        return row

    def _one_active(self, but: str = "") -> None:
        for r in self.rows():
            if r["revoked"] is None and r["id"] != but:
                raise TapoutError(f"one Tapout at a time: {r['id']} is active (Rotate it, or revoke it first)")

    def add(self, kid, name="", by: str = "") -> str:
        kid, name = self._id(kid), self._name(name)
        with self._lock:
            if self.row(kid) is not None:
                raise TapoutError(f"{kid} exists: Rotate issues it a new key")
            self._one_active()
            token = make_token(kid)
            self._w("INSERT INTO tapout_keys (id, name, hash, created, created_by) VALUES (?, ?, ?, ?, ?)",
                    (kid, name, digest(token), self.clock(), by or ""))
        self.log(f"tapout: key {kid} added by {by or 'someone'}")
        return token

    def rotate(self, kid, by: str = "") -> str:
        kid = self._id(kid)
        with self._lock:
            row = self._existing(kid)
            now = self.clock()
            if row["revoked"] is not None:
                self._one_active(but=kid)
                prev = (None, None)
            elif row["prev_hash"] is not None and (row["prev_until"] or 0) > now:
                prev = (row["prev_hash"], row["prev_until"])     # rotated again before use: the device's stays the old one
            else:
                prev = (row["hash"], now + ROTATE_GRACE_S)
            token = make_token(kid)
            self._w("UPDATE tapout_keys SET hash = ?, prev_hash = ?, prev_until = ?, rotated = ?, revoked = NULL "
                    "WHERE id = ?", (digest(token), *prev, now, kid))
        self.log(f"tapout: key {kid} rotated by {by or 'someone'}")
        return token

    def revoke(self, kid, by: str = "") -> None:
        kid = self._id(kid)
        with self._lock:
            if self._existing(kid)["revoked"] is not None:
                raise TapoutError(f"{kid} is revoked already")
            self._w("UPDATE tapout_keys SET revoked = ?, prev_hash = NULL, prev_until = NULL WHERE id = ?",
                    (self.clock(), kid))
        self.log(f"tapout: key {kid} revoked by {by or 'someone'}")
        self.on_revoke()

    def delete(self, kid, by: str = "") -> None:
        kid = self._id(kid)
        with self._lock:
            if self._existing(kid)["revoked"] is None:
                raise TapoutError(f"{kid} is active: revoke it first")
            self._w("DELETE FROM tapout_keys WHERE id = ?", (kid,))
        self.log(f"tapout: key {kid} deleted by {by or 'someone'}")

    def rename(self, kid, name, by: str = "") -> tuple[str, str]:
        kid, name = self._id(kid), self._name(name)
        old = self._existing(kid)["name"]
        self._w("UPDATE tapout_keys SET name = ? WHERE id = ?", (name, kid))
        return old, name

    def panel(self) -> dict:
        """GET /api/cad/tapout: each key, never a hash."""
        now = self.clock()
        out = []
        for r in self.rows():
            grace = r["prev_hash"] is not None and (r["prev_until"] or 0) > now
            out.append({"id": r["id"], "name": r["name"], "created": r["created"], "rotated": r["rotated"],
                        "revoked": r["revoked"], "last_used": r["last_used"],
                        "old_token_live": grace, "grace_until": r["prev_until"] if grace else None})
        return {"at": now, "keys": out, "grace_s": ROTATE_GRACE_S}

    def act(self, body: dict, by: str = "", note: Callable[[str, object, object], None] | None = None) -> dict:
        """POST /api/cad/tapout {action: add {id, name?} | rename {id, name} | rotate {id} | revoke {id} |
        delete {id}}. add and rotate answer the token, the only time it exists outside the device. note: the Settings
        audit (never a token)."""
        a = str(body.get("action") or "")
        note = note or (lambda k, o, n: None)
        if a not in ("add", "rotate", "revoke", "delete", "rename"):
            raise TapoutError("action: add, rename, rotate, revoke or delete")
        kid = self._id(body.get("id"))
        key = f"tapout/{kid}"
        if a == "add":
            token = self.add(kid, body.get("name"), by)
            note(key, None, f"added ({self._name(body.get('name')) or 'no name'})")
            return {"ok": True, "id": kid, "token": token}
        if a == "rotate":
            revoked = self._existing(kid)["revoked"] is not None
            token = self.rotate(kid, by)
            note(key, "revoked" if revoked else "key in use",
                 "new key" + ("" if revoked else f" (old one until the new is used, {grace_words()} at most)"))
            return {"ok": True, "id": kid, "token": token, "grace_s": 0 if revoked else ROTATE_GRACE_S}
        if a == "revoke":
            self.revoke(kid, by)
            note(key, "active", "revoked")
        elif a == "delete":
            self.delete(kid, by)
            note(key, "revoked", "deleted")
        else:
            old, new = self.rename(kid, body.get("name"), by)
            note(f"{key}/name", old, new)
        return {"ok": True, "id": kid}


# -- the routes --------------------------------------------------------------------------------------------------

def _json(code: int, d: dict) -> tuple[int, bytes, str]:
    return code, json.dumps(d, separators=(",", ":")).encode(), "application/json"


class TapoutApi:
    """Hub.handle's /api/station/tapout/ routes. prealerts(): the CAD's PreAlerts (None: off). may_write(): this task is
    the leader."""

    def __init__(self, keys: TapoutKeys, prealerts: Callable, may_write: Callable[[], bool] = lambda: True,
                 log: Callable[[str], None] = print):
        self.keys, self.prealerts, self.may_write, self.log = keys, prealerts, may_write, log
        self.fails = FailLimit()
        self._said: dict[tuple[str, str], float] = {}

    def _say(self, what: str, key: str, line: str) -> None:
        now = time.time()
        if now - self._said.get((what, key), 0.0) >= REFUSAL_LOG_S:
            self._said[(what, key)] = now
            self.log(line)

    def handle(self, method: str, path: str, headers, body: Callable[[int], bytes | None] | None):
        auth = str(headers.get("Authorization") or "").strip()
        bearer = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        try:
            kid = self.keys.resolve(bearer)
        except Refused as e:
            # (only a refusal is counted or limited: a good key is always served, as for stations)
            if e.reason != "token_revoked" and self.fails.failed((headers.get("CF-Connecting-IP") or "").strip()[:64] or "-"):
                return _json(429, {"error": "too many refused requests: wait a minute", "reason": "rate_limited"})
            m = TOKEN.fullmatch(bearer)
            hint = m.group(1) if m and self.keys.row(m.group(1)) is not None else ""
            self._say(e.reason, hint, f"tapout: request refused: {e.reason}" + (f" (key {hint})" if hint else ""))
            return _json(401, {"error": str(e), "reason": e.reason})
        if path == API + "hello":
            return _json(200, {"ok": True, "device": kid}) if method == "GET" else _json(405, {"error": "GET only"})
        if path != API + "events" or method != "POST":
            return _json(404, {"error": "not found"})
        # not the leader: 503 + Retry-After (sizeup/web/server.py), and the device sends the same id again
        if not self.may_write():
            fence_mod.refuse(f"{method} {path}")
        pa = self.prealerts()
        if pa is None:
            return _json(503, {"error": "the phone pre-alert is off on this hub"})
        raw = body(MAX_BODY) if body is not None else None
        if raw is None:
            return _json(413, {"error": "too large"})
        try:
            event = parse_event(raw)
        except BadEvent as e:
            self._say("bad_event", kid, f"tapout: {kid}: event refused: {e}")
            return _json(400, {"error": f"bad event: {e}"})
        refused = fence_mod.refused()
        duplicate, pid = pa.hub_event(kid, event)
        # 200 only for what was committed by a task that still leads: a lease lost meanwhile is a 503, sent again
        if fence_mod.refused() != refused or not self.may_write():
            fence_mod.refuse(f"{method} {path}")
        self.keys.used(kid, bearer)
        return _json(200, {"ok": True, "id": event["id"], "duplicate": duplicate, "prealert": pid})
