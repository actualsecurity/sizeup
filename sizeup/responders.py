"""Responder status, duty and "in the area" on the hub (#1223): the rules of the responder spec (#1224,
docs/mobile-api.md sections 10.3 and 10.4). NOTHING SERVES THIS YET: no route, and nothing constructs it, so it is off.
The handlers come later and only translate: check the person and the device, call one method, add `server_time` and
`rev`.

A person writes only their own rows; the caller takes `person` and `device` from the signed-in device, never from a
body. Nothing here writes the CAD: it reads calls and people from it (CadCalls, CadPeople) and keeps its own tables in
hub.sqlite (the MonitorDb, so the write fence applies: a task that isn't the leader raises FencedWrite and writes
nothing). The tables are made at the first write, never at the hub's start (tests/test_startup_writes.py).

Ordering. A write carries `seq` (the phone's own counter) and `age_s` (seconds from the tap to the send). The same
person, phone, thing and seq again is a retry: nothing is written. One phone's changes are ordered by seq; two phones'
by the tap, dated as receive time less age_s. "Thing" is one call's answer, the duty, or the sharing switch.

Two cards for one call (CadCalls.family). Answers stay on the card they were given on and are read together: a page
merged into, or nested in, the county's card, and a feed's duplicate folded into the kept call. Each person counts once,
by their latest tap; the kept card's state says whether the call is open. Undoing a merge or "Separate", or a nested
page no longer shown in its call, takes the answers back to their own card with nothing moved. A card a person dismissed by hand as a duplicate has no stored link:
its answers stay on it.

"In the area" keeps only current values: who shares, and from which phone, in hub.sqlite; in or out in one object
(AreaBlob: an S3 object in a bucket WITHOUT versioning, overwritten), never in SQLite, whose replicas keep old pages.
The object is written with a compare-and-swap, so an old leader and a new one can't undo each other."""
from __future__ import annotations

import hashlib
import json
import math
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Callable, NamedTuple, Protocol

from sizeup.fence import refuse

RESPONDING_S = 2 * 3600.0          # "responding" ends this long after the later of the tap and the ETA
DUTY_S = 24 * 3600.0               # duty with no end ends this long after the tap that set it
KEEP_S = 365 * 86400.0             # the history of answers and duty
AREA_S = 12 * 3600.0               # an in / out value is forgotten this long after the phone found it
AGE_MAX_S = 86400.0
ETA_MAX_S = 7200
BLOB_RELOAD_S = 30.0               # the area object read again after this long (another task may have written it)
BLOB_TRIES = 3

SCHEMA = (
    # every distinct change to an answer or to duty, applied or not (audit, and what a retry is recognised by).
    # The person's value now is their newest applied row of the thing.
    "CREATE TABLE IF NOT EXISTS responder_changes (id INTEGER PRIMARY KEY AUTOINCREMENT, person TEXT NOT NULL, "
    "device TEXT NOT NULL, thing TEXT NOT NULL, seq INTEGER NOT NULL, digest TEXT NOT NULL, acted_at REAL NOT NULL, "
    "received_at REAL NOT NULL, applied INTEGER NOT NULL, body TEXT NOT NULL, UNIQUE (person, device, thing, seq))",
    "CREATE INDEX IF NOT EXISTS responder_changes_thing ON responder_changes (thing, person, id)",
    # in the area: the switch only, one row a person, overwritten (no history)
    "CREATE TABLE IF NOT EXISTS responder_sharing (person TEXT PRIMARY KEY, sharing TEXT NOT NULL, device TEXT NOT NULL, "
    "acted_at REAL NOT NULL, gen TEXT NOT NULL, changed_by TEXT NOT NULL)",   # device: who reports; changed_by
    # ... and each phone's last change of it (what a retry is recognised by), one row a phone, overwritten
    "CREATE TABLE IF NOT EXISTS responder_sharing_seq (person TEXT NOT NULL, device TEXT NOT NULL, seq INTEGER NOT NULL, "
    "digest TEXT NOT NULL, PRIMARY KEY (person, device))",
)


class ResponderError(Exception):
    """A refusal: `code` and `status` are the API error's."""
    code, status = "bad_request", 400


class Invalid(ResponderError):
    pass


class Inactive(ResponderError):
    code, status = "user_inactive", 403


class NoSuchCall(ResponderError):
    code, status = "not_found", 404


class CallClosed(ResponderError):
    code, status = "call_closed", 409


class AreaOff(ResponderError):
    code, status = "area_off", 409


class OtherDevice(ResponderError):
    code, status = "other_device", 409


class SeqReused(ResponderError):
    code, status = "seq_reused", 422


class Unavailable(ResponderError):
    code, status = "unavailable", 503


class BlobChanged(Exception):
    """AreaBlob.put: the object is no longer the one `tag` named."""


class AreaBlob(Protocol):
    """One small object, overwritten in place. get() -> (bytes, tag), or (None, None) when there is none. put(data,
    tag) writes only if the object still has `tag` (None: only if there is none), else BlobChanged; -> the new tag.
    Any other failure raises."""

    def get(self) -> tuple[bytes | None, str | None]: ...

    def put(self, data: bytes, tag: str | None) -> str: ...


class Call(NamedTuple):
    open: bool
    closed_at: float | None


class CadCalls:
    """Calls as this module needs them, read from the CAD's store (never written)."""

    def __init__(self, store):
        self.store = store

    def state(self, iid: int) -> Call | None:
        r = self.store.one("SELECT status, closed_at FROM incidents WHERE id = ?", (iid,))
        if r is None:
            return None
        is_open = r["status"] not in ("closed", "dismissed")
        return Call(is_open, None if is_open else r["closed_at"])

    def family(self, iid: int) -> tuple[int, list[int]]:
        """(the card that stands for the call, every card of it)."""
        root, seen = iid, {iid}
        while (up := self._parent(root)) is not None and up not in seen:
            root = up
            seen.add(up)
        cards, todo = [root], [root]
        while todo:
            for c in self._children(todo.pop()):
                if c not in cards:
                    cards.append(c)
                    todo.append(c)
        return root, cards

    def _q(self, sql: str, args) -> list[dict]:
        try:
            return self.store.q(sql, args)
        except sqlite3.OperationalError as e:        # no incident sources here, or a build before nesting (#1228)
            if "no such table" in str(e) or "no such column" in str(e):
                return []
            raise

    def _parent(self, card: int) -> int | None:
        rows = self._q("SELECT into_id FROM page_merges WHERE card_id = ? AND merged_at IS NOT NULL "
                       "ORDER BY merged_at DESC LIMIT 1", (card,))
        # nested (#1228), and still shown there: its row can outlive that (the call closed, the page's card taken up or
        # that call given a page of its own), and then the card is its own again, open for answers
        rows = rows or self._q(
            "SELECT m.into_id FROM page_merges m JOIN incidents c ON c.id = m.card_id JOIN incidents t ON t.id = m.into_id "
            "WHERE m.card_id = ? AND m.nested = 1 AND m.separate_at IS NULL AND c.status = 'queued' AND t.status NOT IN "
            "('closed', 'dismissed') AND NOT EXISTS (SELECT 1 FROM assignments a WHERE a.incident_id = c.id AND "
            "a.cleared_at IS NULL) AND NOT EXISTS (SELECT 1 FROM source_reports r WHERE r.incident_id = t.id AND "
            "r.source = 'paging') LIMIT 1", (card,))
        if rows:
            return rows[0]["into_id"]
        # a feed's duplicate folded into the kept call: its own report was retired and moved there (sources._merge)
        rows = self._q("SELECT r.incident_id AS into_id FROM incidents i JOIN source_reports r ON "
                       "i.source_ref = 'feed:' || r.source || ':' || r.ref WHERE i.id = ? AND r.merged_into != '' "
                       "AND r.incident_id IS NOT NULL AND r.incident_id != i.id LIMIT 1", (card,))
        return rows[0]["into_id"] if rows else None

    def _children(self, card: int) -> list[int]:
        maybe = [r["card_id"] for r in self._q("SELECT card_id FROM page_merges WHERE into_id = ?", (card,))]
        for r in self._q("SELECT source, ref FROM source_reports WHERE incident_id = ? AND merged_into != ''", (card,)):
            maybe += [i["id"] for i in self._q("SELECT id FROM incidents WHERE source_ref = ?",
                                              (f"feed:{r['source']}:{r['ref']}",))]
        return [c for c in maybe if c != card and self._parent(c) == card]


class CadPeople:
    """The active people, by id (operators.id as text): {id, name, callsign}. Never an email: a person nobody has
    named has an empty name. Operator rows are never deleted, so "removed" is "deactivated"."""

    def __init__(self, store):
        self.store = store

    def active(self) -> dict[str, dict]:
        rows = self.store.q("SELECT id, name, callsign FROM operators WHERE active = 1")
        return {str(r["id"]): {"id": str(r["id"]), "name": "" if "@" in r["name"] else r["name"],
                               "callsign": r["callsign"]} for r in rows}


def _int(v, what: str, lo: int, hi: int | None = None) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or v < lo or (hi is not None and v > hi):
        raise Invalid(f"{what}: a whole number, {lo} or more" + (f", at most {hi}" if hi is not None else ""))
    return v


def _number(v, what: str) -> float:
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
        raise Invalid(f"{what}: a number")
    return float(v)


def _order(body) -> tuple[int, float]:
    if not isinstance(body, dict):
        raise Invalid("a JSON object")
    age = _number(body.get("age_s"), "age_s")
    if not 0 <= age <= AGE_MAX_S:
        raise Invalid(f"age_s: 0 to {AGE_MAX_S:.0f}")
    return _int(body.get("seq"), "seq", 1, 2**62), age


def _digest(value: dict) -> str:
    """What a seq stood for: the body without age_s (which every retry works out again)."""
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:16]


class Responders:
    def __init__(self, mdb, people, calls, blob: AreaBlob | None = None, clock: Callable[[], float] = time.time):
        """mdb: the hub's MonitorDb (hub.sqlite). blob: the area object (None: in the area is unavailable). Lock order:
        the area lock, then mdb's; the CAD and the object are never read or written under mdb's lock."""
        self.mdb, self.people, self.calls, self.blob, self.clock = mdb, people, calls, blob, clock
        self._area_lock = threading.RLock()
        self._cache: tuple[dict, str | None, float] | None = None       # (people's values, tag, read at)

    # -- the database ---------------------------------------------------------------------------------------------

    def _rows(self, sql: str, args=()) -> list[tuple]:
        """A read; [] while the tables don't exist (nobody has written yet)."""
        try:
            with self.mdb._lock:
                return self.mdb.db.execute(sql, args).fetchall()
        except sqlite3.OperationalError as e:
            if "no such table" in str(e):
                return []
            raise

    def _leader(self) -> None:
        """Every write, a retry too: a task that isn't the leader may be behind, so it answers nothing."""
        if not self.mdb.may_write():
            refuse("responder status")

    @contextmanager
    def _tx(self):
        """One transaction: the read that decides and the write are one step."""
        with self.mdb._lock:
            db = self.mdb.db
            for stmt in SCHEMA:
                db.execute(stmt)
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")             # (fenced meanwhile: the guard rolls back and raises FencedWrite)
            except BaseException:
                if db.in_transaction:
                    db.execute("ROLLBACK")
                raise

    def _person(self, person: str) -> dict:
        people = self.people.active()
        if person not in people:
            raise Inactive("this account is not active")
        return people

    # -- answers and duty: one history, two shapes ----------------------------------------------------------------

    @staticmethod
    def _current(db, person: str, things: list[str]) -> dict | None:
        """The person's value now over these things (a call's cards): each thing's newest applied row, then the latest
        tap among them."""
        best = None
        for thing in things:
            r = db.execute("SELECT id, device, acted_at, received_at, body, thing FROM responder_changes WHERE "
                           "thing = ? AND person = ? AND applied = 1 ORDER BY id DESC LIMIT 1", (thing, person)).fetchone()
            if r is not None and (best is None or (r[2], r[0]) > (best["acted_at"], best["id"])):
                best = {"id": r[0], "device": r[1], "acted_at": r[2], "received_at": r[3],
                        "body": json.loads(r[4]), "thing": r[5]}
        return best

    def _change(self, db, person: str, device: str, thing: str, things: list[str], seq: int, digest: str,
                acted: float, now: float, make: Callable[[dict | None], dict], check: Callable[[], None]) -> str:
        """Records one change -> applied | unchanged | superseded. make(current) -> the value to store; check()
        refuses a new change (never a retry)."""
        seen = db.execute("SELECT id, digest FROM responder_changes WHERE person = ? AND device = ? AND thing = ? "
                          "AND seq = ?", (person, device, thing, seq)).fetchone()
        cur = self._current(db, person, things)
        if seen is not None:
            if seen[1] != digest:
                raise SeqReused("this seq was used for something else")
            return "unchanged" if cur is not None and cur["id"] == seen[0] else "superseded"
        last = db.execute("SELECT MAX(seq) FROM responder_changes WHERE person = ? AND device = ? AND thing = ?",
                          (person, device, thing)).fetchone()[0]
        check()
        # (another phone's value, or this phone's on another card of the call: seq says nothing, the tap does)
        applied = not (last is not None and last > seq) and not (
            cur is not None and (cur["device"], cur["thing"]) != (device, thing) and cur["acted_at"] > acted)
        db.execute("INSERT INTO responder_changes (person, device, thing, seq, digest, acted_at, received_at, applied, "
                   "body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (person, device, thing, seq, digest, acted, now, int(applied), json.dumps(make(cur))))
        return "applied" if applied else "superseded"

    # -- answers --------------------------------------------------------------------------------------------------

    def _call(self, iid: int) -> tuple[Call, list[str]]:
        if self.calls.state(iid) is None:
            raise NoSuchCall("no such incident")
        root, cards = self.calls.family(iid)
        state = self.calls.state(root) or self.calls.state(iid)
        return state, [f"call:{c}" for c in cards]

    @staticmethod
    def _response(person: dict, row: dict | None, at: float) -> dict | None:
        """The answer as shown, at time `at` (now; a closed call: when it closed); None: none, or expired."""
        if row is None:
            return None
        b = row["body"]
        if b["status"] == "responding" and at >= max(row["acted_at"], b["eta_at"] or 0) + RESPONDING_S:
            return None
        return {"person": person, "status": b["status"], "to": b["to"], "eta_at": b["eta_at"],
                "updated_at": row["acted_at"]}

    def set_response(self, person: str, device: str, iid: int, body: dict) -> dict:
        """PUT /api/v1/me/incidents/{id}/response -> {result, current}."""
        self._leader()
        seq, age = _order(body)
        status, to, eta = body.get("status"), body.get("to"), body.get("eta_s")
        if status not in ("responding", "arrived", "not_coming"):
            raise Invalid("status: responding, arrived or not_coming")
        if to not in (None, "station", "scene") or (status == "responding" and to is None) \
                or (status == "not_coming" and to is not None):
            raise Invalid("to: station or scene; required when responding, not allowed with not_coming")
        if eta is not None and status != "responding":
            raise Invalid("eta_s: only while responding")
        if eta is not None:
            eta = _int(eta, "eta_s", 0, ETA_MAX_S)
        digest = _digest({"status": status, "to": to, "eta_s": eta})
        who = self._person(person)[person]
        call, things = self._call(iid)
        now = self.clock()
        acted = now - age

        def check():
            if not call.open:
                raise CallClosed("the call is closed")

        def make(cur):
            goes = to
            if goes is None and status == "arrived" and cur is not None:
                goes = cur["body"]["to"]                      # where they were responding to
            return {"status": status, "to": goes, "eta_at": None if eta is None else acted + eta}

        with self._tx() as db:
            result = self._change(db, person, device, f"call:{iid}", things, seq, digest, acted, now, make, check)
            cur = self._current(db, person, things)
        return {"result": result, "current": self._response(who, cur, call.closed_at or now)}

    def responders(self, iid: int, me: str) -> dict:
        """GET /api/v1/incidents/{id}/responders, without server_time and rev."""
        people = self.people.active()
        call, things = self._call(iid)
        at = call.closed_at or self.clock()
        marks = ",".join("?" * len(things))
        ids = [r[0] for r in self._rows(f"SELECT DISTINCT person FROM responder_changes WHERE applied = 1 AND thing IN "
                                        f"({marks})", things)]
        items = []
        if ids:
            with self.mdb._lock:
                rows = {p: self._current(self.mdb.db, p, things) for p in ids if p in people}
            items = [x for p, row in rows.items() if (x := self._response(people[p], row, at))]
        items.sort(key=lambda x: (x["updated_at"], x["person"]["id"]))
        counts = {"to_station": 0, "to_scene": 0, "arrived": 0, "not_coming": 0}
        for x in items:
            counts[f"to_{x['to']}" if x["status"] == "responding" else x["status"]] += 1
        return {"incident_id": str(iid), "open": call.open, "items": items, "counts": counts,
                "mine": next((x for x in items if x["person"]["id"] == me), None)}

    # -- duty -----------------------------------------------------------------------------------------------------

    def _duty(self, row: dict | None) -> dict:
        if row is None:
            return {"on": False, "since": None, "until": None, "updated_at": None}
        b = row["body"]
        on = b["on"] and b["until"] > self.clock()
        return {"on": on, "since": b["since"] if on else None, "until": b["until"] if on else None,
                "updated_at": row["acted_at"]}

    def set_duty(self, person: str, device: str, body: dict) -> dict:
        """PUT /api/v1/me/duty -> {result, current}. until is on the hub's clock."""
        self._leader()
        seq, age = _order(body)
        on, until = body.get("on"), body.get("until")
        if not isinstance(on, bool):
            raise Invalid("on: true or false")
        if until is not None and not on:
            raise Invalid("until: only with on")
        if until is not None:
            until = _number(until, "until")
        self._person(person)
        now = self.clock()
        acted = now - age

        def check():
            if until is not None and until <= acted:
                raise Invalid("until: after the tap")

        def make(cur):
            if not on:
                return {"on": False, "since": None, "until": None}
            was = cur["body"] if cur else None
            since = was["since"] if was and was["on"] and was["until"] > acted else acted
            return {"on": True, "since": since, "until": until if until is not None else acted + DUTY_S}

        with self._tx() as db:
            result = self._change(db, person, device, "duty", ["duty"], seq,
                                  _digest({"on": on, "until": until}), acted, now, make, check)
            cur = self._current(db, person, ["duty"])
        return {"result": result, "current": self._duty(cur)}

    def duty(self, me: str) -> dict:
        """GET /api/v1/duty, without server_time and rev: on duty now, longest first."""
        people = self.people.active()
        rows = self._rows("SELECT person, acted_at, body FROM responder_changes WHERE id IN (SELECT MAX(id) FROM "
                          "responder_changes WHERE thing = 'duty' AND applied = 1 GROUP BY person)")
        all_ = {p: {"acted_at": at, "body": json.loads(b)} for p, at, b in rows}
        items = []
        for p, row in all_.items():
            d = self._duty(row)
            if d["on"] and p in people:
                items.append({"person": people[p], "since": d["since"], "until": d["until"]})
        items.sort(key=lambda x: (x["since"], x["person"]["id"]))
        return {"items": items, "mine": self._duty(all_.get(me))}

    # -- in the area ----------------------------------------------------------------------------------------------

    def _load(self, fresh: bool = False) -> tuple[dict, str | None]:
        """(area lock held) {person: {inside, at, device, gen, seq}} and the object's tag."""
        if self.blob is None:
            raise Unavailable("in the area is not set up on this hub")
        if not fresh and self._cache is not None and self.clock() - self._cache[2] < BLOB_RELOAD_S:
            return self._cache[0], self._cache[1]
        try:
            data, tag = self.blob.get()
            values = json.loads(data)["people"] if data else {}
        except Exception as e:  # noqa: BLE001 - whatever the store raised: never the values in the message
            raise Unavailable(f"the area could not be read ({type(e).__name__})") from None
        self._cache = (values, tag, self.clock())
        return values, tag

    def _save(self, edit: Callable[[dict], None]) -> None:
        """(area lock held) edit(values) applied and written by compare-and-swap; expired values go with every write."""
        self._leader()
        for attempt in range(BLOB_TRIES):
            values, tag = self._load(fresh=attempt > 0)
            new = {p: v for p, v in values.items() if v["at"] + AREA_S > self.clock()}
            edit(new)
            if new == values:
                return
            try:
                tag = self.blob.put(json.dumps({"v": 1, "people": new}, sort_keys=True).encode(), tag)
            except BlobChanged:
                continue
            except Exception as e:  # noqa: BLE001
                self._cache = None
                raise Unavailable(f"the area could not be written ({type(e).__name__})") from None
            self._cache = (new, tag, self.clock())
            return
        raise Unavailable("the area is being written elsewhere: try again")

    def _sharing(self, person: str) -> dict | None:
        r = self._rows("SELECT sharing, device, acted_at, gen FROM responder_sharing WHERE person = ?", (person,))
        return dict(zip(("sharing", "device", "acted_at", "gen"), r[0])) if r else None

    def _value(self, consent: dict | None, entry: dict | None) -> dict | None:
        """The stored in / out, when it still counts: sharing on, this switch-on, this phone, not expired."""
        if consent and consent["sharing"] == "on" and entry and entry["gen"] == consent["gen"] \
                and entry["device"] == consent["device"] and entry["at"] + AREA_S > self.clock():
            return entry
        return None

    def _mine(self, person: str, device: str) -> dict:
        c = self._sharing(person)
        v = None
        if c and c["sharing"] == "on":
            v = self._value(c, self._load()[0].get(person))
        return {"sharing": c["sharing"] if c else "off", "this_device": bool(c) and c["device"] == device,
                "inside": v["inside"] if v else None, "reported_at": v["at"] if v else None,
                "expires_at": v["at"] + AREA_S if v else None}

    def set_sharing(self, person: str, device: str, body: dict) -> dict:
        """PUT /api/v1/me/area/sharing -> {result, current}. Paused and off forget in or out at once; if the object
        can't be written that is a 503 and the phone's retry finishes it (nothing shows it meanwhile)."""
        self._leader()
        seq, age = _order(body)
        if self.blob is None:
            raise Unavailable("in the area is not set up on this hub")
        sharing = body.get("sharing")
        if sharing not in ("on", "paused", "off") or set(body) - {"sharing", "seq", "age_s"}:
            raise Invalid("sharing (on, paused or off), seq and age_s only")
        digest = _digest({"sharing": sharing})
        self._person(person)
        with self._area_lock:
            now = self.clock()
            acted = now - age
            with self._tx() as db:
                cur = db.execute("SELECT sharing, device, acted_at, changed_by FROM responder_sharing WHERE person = ?",
                                 (person,)).fetchone()
                mark = db.execute("SELECT seq, digest FROM responder_sharing_seq WHERE person = ? AND device = ?",
                                  (person, device)).fetchone()
                if mark and seq == mark[0] and digest != mark[1]:
                    raise SeqReused("this seq was used for something else")
                if mark and seq <= mark[0]:
                    result = "unchanged" if seq == mark[0] and cur and cur[0] == sharing else "superseded"
                else:
                    db.execute("INSERT OR REPLACE INTO responder_sharing_seq (person, device, seq, digest) VALUES "
                               "(?, ?, ?, ?)", (person, device, seq, digest))
                    if cur and cur[3] != device and cur[2] > acted:       # another phone's later tap
                        result = "superseded"
                    else:
                        result = "applied"
                        phone = device if sharing == "on" or cur is None else cur[1]
                        db.execute("INSERT OR REPLACE INTO responder_sharing (person, sharing, device, acted_at, gen, "
                                   "changed_by) VALUES (?, ?, ?, ?, ?, ?)",
                                   (person, sharing, phone, acted, secrets.token_hex(8), device))
            if self._sharing(person) and self._sharing(person)["sharing"] != "on":
                self._save(lambda v: v.pop(person, None))
            elif result == "applied":
                try:
                    self._save(lambda v: v.pop(person, None))        # the old switch-on's value: not this one's
                except Unavailable:
                    pass                                             # (its gen no longer matches: never shown)
            return {"result": result, "current": self._mine(person, device)}

    def report_area(self, person: str, device: str, body: dict) -> dict:
        """PUT /api/v1/me/area -> {result, current}. In or out and nothing else: any other field is refused unread."""
        self._leader()
        if not isinstance(body, dict) or set(body) != {"inside", "seq", "age_s"}:
            raise Invalid("inside, seq and age_s only")
        seq, age = _order(body)
        inside = body["inside"]
        if not isinstance(inside, bool):
            raise Invalid("inside: true or false")
        self._person(person)
        with self._area_lock:
            consent = self._sharing(person)
            if consent is None or consent["sharing"] != "on":
                raise AreaOff("sharing is off or paused")
            if consent["device"] != device:
                raise OtherDevice("another of your phones reports")
            out = {"result": "applied"}

            def edit(values):
                out["result"] = "applied"
                old = values.get(person)
                if old and old["gen"] == consent["gen"]:
                    if old["seq"] == seq:
                        if old["inside"] != inside:
                            raise SeqReused("this seq was used for something else")
                        out["result"] = "unchanged"
                        return
                    if old["seq"] > seq:
                        out["result"] = "superseded"
                        return
                if age >= AREA_S:
                    out["result"] = "superseded"
                    return
                values[person] = {"inside": inside, "at": self.clock() - age, "device": device,
                                  "gen": consent["gen"], "seq": seq}

            self._save(edit)
            return {"result": out["result"], "current": self._mine(person, device)}

    def area(self, me: str, device: str) -> dict:
        """GET /api/v1/area, without boundary, server_time and rev: only who is in."""
        people = self.people.active()
        with self._area_lock:
            values = self._load()[0]
            items = []
            for p, entry in values.items():
                v = self._value(self._sharing(p), entry)
                if v and v["inside"] and p in people:
                    items.append({"person": people[p], "reported_at": v["at"], "expires_at": v["at"] + AREA_S})
            items.sort(key=lambda x: x["person"]["id"])
            return {"items": items, "mine": self._mine(me, device)}

    # -- what the hub calls ---------------------------------------------------------------------------------------

    def _off(self, where: str, args: tuple) -> None:
        """(area lock held) Sharing turned off for these rows, and their values forgotten."""
        gone = [r[0] for r in self._rows(f"SELECT person FROM responder_sharing WHERE {where}", args)]
        if not gone:
            return
        with self._tx() as db:
            for p in gone:
                db.execute("UPDATE responder_sharing SET sharing = 'off', acted_at = ?, gen = ?, changed_by = '' WHERE "
                           "person = ?", (self.clock(), secrets.token_hex(8), p))
        if self.blob is not None:
            self._save(lambda v: [v.pop(p, None) for p in gone])

    def forget(self, person: str) -> None:
        """A person was deactivated: sharing off, in or out forgotten. Their answers and duty stay for the history and
        are hidden while they are inactive (every read asks who is active)."""
        self._leader()
        with self._area_lock:
            self._off("person = ?", (person,))

    def device_revoked(self, device: str) -> None:
        self._leader()
        with self._area_lock:
            self._off("device = ? AND sharing != 'off'", (device,))

    def sweep(self) -> None:
        """Now and then, on the leader: inactive people forgotten, expired values dropped from the object (it is
        otherwise rewritten only by a report), and history older than a year deleted. Never a duty still running."""
        self._leader()
        active = self.people.active()
        with self._area_lock:
            for (p,) in self._rows("SELECT person FROM responder_sharing WHERE sharing != 'off'"):
                if p not in active:
                    self._off("person = ?", (p,))
            if self.blob is not None:
                self._save(lambda v: [v.pop(p) for p in list(v) if p not in active])
        now = self.clock()
        if not self._rows("SELECT 1 FROM responder_changes WHERE received_at < ? LIMIT 1", (now - KEEP_S,)):
            return
        with self._tx() as db:
            running = [r[0] for r in db.execute(
                "SELECT id, body FROM responder_changes WHERE id IN (SELECT MAX(id) FROM responder_changes WHERE "
                "thing = 'duty' AND applied = 1 GROUP BY person)").fetchall()
                if json.loads(r[1])["on"] and json.loads(r[1])["until"] > now]
            db.execute(f"DELETE FROM responder_changes WHERE received_at < ? AND id NOT IN "
                       f"({','.join('?' * len(running))})", (now - KEEP_S, *running))
