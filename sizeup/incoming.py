"""The incoming-page button (#1229, docs/mobile-api.md section 4.1): a second source of the phone pre-alert
(sizeup/prealert.py). A member whom an admin has allowed to ("can send incoming page", Settings > Users) warns that a
call is coming before it is in the system. A ring and a press for one call are one pre-alert, which the console shows,
matches, expires and dismisses as it does a ring.

Built only when the hub's `incoming_page` feature is on (PreAlerts.page); without it nothing here runs and the phone
pre-alert is as it was. No thread and no feed of its own. Writes go through the CAD store's write fence.

    prealerts            the pre-alert, as for a ring; one made by a press has ntfy_id "button:<person>:<key>"
    incoming_pages       the press on a pre-alert (who, when, cancelled, what the sender says it is), the ring's time, the
                         newest source's time, when the first press joined the open ring
    incoming_page_keys   what each press's key got, so a retry can never alert twice

The phones are not told here: the push service reads the pre-alerts (words() says what the button changes) and may set
`delivery` to say what became of its messages."""
from __future__ import annotations

import sqlite3
from typing import Callable, NamedTuple

from sizeup.cad import profiles
from sizeup.cad.store import CadError

SOURCE = "Incoming page"
MAX_AGE_S = 60.0               # a key not seen before, pressed longer ago than this: too_old
JOIN_S = 120.0                 # a ring and a press are one pre-alert only when this close in time
UNUSED_KEYS = 20               # of a person's keys that raised nothing, the newest this many are kept
ENDED_LIST_S = 600.0           # GET lists the ones ended this recently beside the open ones
NOTE_MAX = 200                 # characters of the sender's own words; longer is cut, never a reason to refuse a press
TYPES_FIRST = ("ALARM", "STRU", "MVA", "INVEST", "HAZARD", "RESCUE")       # the event types the app offers in one tap
TYPES_NEVER = ("DRILL", "NOTIF", "RECALL")                                 # not a call to warn of
SCHEMA = (
    "CREATE TABLE IF NOT EXISTS incoming_pages (prealert_id INTEGER PRIMARY KEY, ring_at REAL, paged_at REAL NOT NULL, "
    "person_id INTEGER NOT NULL, key TEXT NOT NULL, name TEXT NOT NULL, callsign TEXT NOT NULL DEFAULT '', "
    "cancelled_at REAL, last_at REAL NOT NULL, another_call INTEGER NOT NULL DEFAULT 0, "
    "type TEXT NOT NULL DEFAULT '', note TEXT NOT NULL DEFAULT '', joined_at REAL)",
    "CREATE TABLE IF NOT EXISTS incoming_page_keys (person_id INTEGER NOT NULL, key TEXT NOT NULL, prealert_id INTEGER, "
    "result TEXT NOT NULL, accepted_at REAL, at REAL NOT NULL, cancel TEXT, PRIMARY KEY (person_id, key))",
)


class IncomingError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status, self.code, self.message = status, code, message


class Words(NamedTuple):
    """A notification's words for a pre-alert with the button on it, and when its newest source was."""
    title: str                  # while the pre-alert stands
    body: str                   # while it stands: the call's type is in the title, so not said twice
    ended: str                  # once it has ended (its title says how): the type leads the body
    newest: float
    joined: float               # when the first press joined the open ring: the phones hear it once more. 0: none did


def words(store, pid: int, type_name: Callable[[str], str] | None = None) -> Words | None:
    """For whoever tells the phones about pre-alert `pid`: what the button makes of its notification; None: the phone
    alone, as before (also when the press was withdrawn: the words are the phone's again). type_name (code -> name)
    names the call's type when the sender gave one. Never their name or note: a notification is read on a locked phone.
    Reads only."""
    try:
        r = store.one("SELECT * FROM incoming_pages WHERE prealert_id = ?", (pid,))
    except sqlite3.OperationalError:              # the feature has never been on here
        return None
    if r is None:
        return None
    if r["ring_at"] is not None and r["cancelled_at"]:             # (withdrawn, and what its sender said with it)
        phone = "Station phone ringing"
        return Words("Possible call", phone, phone, r["last_at"], r.get("joined_at") or 0.0)
    body = SOURCE if r["ring_at"] is None else "Station phone ringing and incoming page"
    kind = type_name(r["type"]) if type_name is not None and r.get("type") else ""     # (no column: from before it)
    return Words(f"Incoming call: {kind}" if kind else "Incoming call", body,
                 f"{kind} · {body}" if kind else body, r["last_at"], r.get("joined_at") or 0.0)


def _line(text: str) -> str:
    """The sender's words as one line of printable text."""
    return " ".join("".join(c if c.isprintable() else " " for c in text).split())[:NOTE_MAX].rstrip()


def _shown(name: str) -> str:
    """A person as text: never their email (one nobody has named is shown by its first part)."""
    return name.split("@")[0]


class IncomingPages:
    def __init__(self, prealerts, delivery: Callable[[int], dict] | None = None):
        self.pa, self.store = prealerts, prealerts.store
        self.settings, self.activity = prealerts.cad.settings, prealerts.cad.activity
        self.delivery = delivery or (lambda pid: {"state": "none", "phones": None})
        with self.store.lock:
            for stmt in SCHEMA:
                self.store.db.execute(stmt)
            have = {r[1] for r in self.store.db.execute("PRAGMA table_info(incoming_pages)")}
            for col, kind in (("another_call", "INTEGER NOT NULL DEFAULT 0"), ("type", "TEXT NOT NULL DEFAULT ''"),
                              ("note", "TEXT NOT NULL DEFAULT ''"),        # a table from before the press recorded it
                              ("joined_at", "REAL")):
                if col not in have:
                    self.store.db.execute(f"ALTER TABLE incoming_pages ADD COLUMN {col} {kind}")

    def may_send(self, email: str) -> dict | None:
        """The person's operators row when they may send an incoming page now, else None. Anything unclear is None."""
        try:
            return self.settings.may_send_page(email)
        except (CadError, sqlite3.Error):
            return None

    def row(self, pid: int) -> dict | None:
        return self.store.one("SELECT * FROM incoming_pages WHERE prealert_id = ?", (pid,))

    def types(self) -> list[dict]:
        """The event types a sender may pick, the usual ones first: {code, name}."""
        have = {t["code"]: t["name"] for t in self.pa.cad.lists.event_types if not t.get("retired")}
        order = [c for c in TYPES_FIRST if c in have] + [c for c in have if c not in TYPES_FIRST + TYPES_NEVER]
        return [{"code": c, "name": have[c]} for c in order]

    def _details(self, kind: str, note: str) -> tuple[str, str]:
        """What a sender said, as it is kept. A type not on the list (changed since the app read it) is left out: it is
        never a reason to refuse a press."""
        return (kind if any(t["code"] == kind for t in self.types()) else ""), _line(note)

    def _said(self, r: dict) -> str:
        """"Structure fire, smoke showing" for the console's own lines, "" when nothing was said."""
        return ", ".join(x for x in (self.pa.cad.lists.name("event_types", r["type"]) if r["type"] else "", r["note"]) if x)

    # -- what PreAlerts asks ----------------------------------------------------------------------------------------

    def button_only(self, pid: int) -> bool:
        """The phone never rang for this pre-alert: its lines say "Incoming page"."""
        r = self.row(pid)
        return r is not None and r["ring_at"] is None

    def join_ring(self, db, mid: str, topic: str, source: str, ring: dict, now: float) -> int | None:
        """A ring (inside PreAlerts.ring's transaction) for a pre-alert the button made and the phone has not rung for:
        that row is the ring's too. -> its id, or None: the ring is its own pre-alert. Only a ring within JOIN_S of the
        press, and for a matched one only a ring from before its call was entered (a later ring may be the next call)."""
        hit = db.execute("SELECT p.id, i.last_at FROM incoming_pages i JOIN prealerts p ON p.id = i.prealert_id LEFT JOIN "
                         "incidents c ON c.id = p.incident_id WHERE i.ring_at IS NULL AND p.test = 0 AND i.paged_at "
                         "BETWEEN ? AND ? AND (p.status = 'open' OR (p.status = 'matched' AND c.created_at >= ?)) "
                         "ORDER BY p.at DESC, p.id DESC LIMIT 1",
                         (ring["at"] - JOIN_S, ring["at"] + JOIN_S, ring["at"])).fetchone()
        if hit is None:
            return None
        db.execute("UPDATE prealerts SET ntfy_id = ?, topic = ?, source = ?, title = ?, message = ?, received_at = ? "
                   "WHERE id = ?", (mid, topic, source, ring["title"], ring["message"], now, hit[0]))
        db.execute("UPDATE incoming_pages SET ring_at = ?, last_at = ? WHERE prealert_id = ?",
                   (ring["at"], max(ring["at"], hit[1]), hit[0]))
        return hit[0]

    def expired(self, cutoff: float) -> list[dict]:
        """PreAlerts.tick: the open ones whose newest source is older than the window."""
        return self.store.q("SELECT p.id, p.at FROM prealerts p LEFT JOIN incoming_pages i ON i.prealert_id = p.id "
                            "WHERE p.status = 'open' AND COALESCE(i.last_at, p.at) < ?", (cutoff,))

    def decorate(self, items: list[dict]) -> None:
        """The console's state: each pre-alert with the button on it gets `page` {by, at, rang, cancelled}."""
        if not items:
            return
        marks = ",".join("?" * len(items))
        rows = {r["prealert_id"]: r for r in self.store.q(
            f"SELECT * FROM incoming_pages WHERE prealert_id IN ({marks})", [p["id"] for p in items])}
        for p in items:
            if (r := rows.get(p["id"])) is not None:
                by = _shown(r["name"]) + (f" ({r['callsign']})" if r["callsign"] else "")
                p["page"] = {"by": by, "at": r["paged_at"], "rang": r["ring_at"] is not None,
                             "cancelled": r["cancelled_at"] is not None}
                if said := self._said(r):
                    p["page"]["said"] = said

    def csv_note(self, pid: int) -> str:
        r = self.row(pid)
        if r is None:
            return ""
        said = self._said(r)
        return (f"incoming page: {_shown(r['name'])}{' (cancelled)' if r['cancelled_at'] else ''}"
                + (f": {said}" if said else ""))

    def prune(self, cutoff: float) -> None:
        with self.store.tx() as db:
            db.execute("DELETE FROM incoming_pages WHERE prealert_id NOT IN (SELECT id FROM prealerts)")
            db.execute("DELETE FROM incoming_page_keys WHERE at < ?", (cutoff,))

    # -- what the app sees ------------------------------------------------------------------------------------------

    def _view(self, p: dict, me: int | None, now: float) -> dict:
        """One pre-alert as the API shows it (schemas/IncomingPage.yaml). p: a prealerts row with incident_number."""
        r = self.row(p["id"])
        last = r["last_at"] if r else p["at"]
        status = p["status"]
        if status == "open" and last < now - self.pa.expire_s:
            status = "expired"                     # (a read writes nothing: the next tick records it)
        sources, details = [], None
        if r is None or r["ring_at"] is not None:
            sources.append({"kind": "phone", "at": r["ring_at"] if r else p["at"], "by": None, "cancelled_at": None})
        if r is not None:
            by = {"id": str(r["person_id"]), "name": "" if "@" in r["name"] else r["name"], "callsign": r["callsign"],
                  **self._titles(r["person_id"])}
            sources.append({"kind": "button", "at": r["paged_at"], "by": by, "cancelled_at": r["cancelled_at"]})
            if (r["type"] or r["note"]) and r["cancelled_at"] is None:
                name = self.pa.cad.lists.name("event_types", r["type"]) if r["type"] else None
                details = {"type": r["type"] or None, "type_name": name, "note": r["note"]}
        sources.sort(key=lambda s: s["at"])
        mine = r is not None and r["person_id"] == me and r["cancelled_at"] is None
        inc = p["incident_id"]
        return {"id": str(p["id"]), "status": status, "at": sources[0]["at"], "expires_at": last + self.pa.expire_s,
                "sources": sources, "incident_id": None if inc is None else str(inc),
                "incident_number": p.get("incident_number") or None, "my_key": r["key"] if mine else None,
                "details": details,
                "delivery": self.delivery(p["id"])}

    def _titles(self, person_id: int) -> dict:
        """The sender's company and titles as they are now (#1273); {} with profiles off."""
        if not self.pa.cad.profiles:
            return {}
        row = self.store.one("SELECT id, company, rank, quals, primary_unit, rig_unit FROM operators WHERE id = ?",
                             (person_id,))
        have = self.settings.profile_lists()
        units = profiles.primary_units(self.store, have["companies"], [row] if row else [])
        return profiles.person_fields(row or {}, have, units.get(person_id, ""))

    def _page(self, pid: int | None, me: int | None) -> dict | None:
        if pid is None:
            return None
        rows = self.pa._rows("p.id = ?", (pid,))
        return self._view(rows[0], me, self.pa.clock()) if rows else None

    def listing(self, email: str) -> dict:
        """GET /api/v1/incoming-page, without server_time and rev. Writes nothing."""
        now = self.pa.clock()
        who = self.settings.known_member(email)
        rows = self.pa._rows("p.test = 0 AND p.note != 'received late' AND (p.status = 'open' OR p.outcome_at >= ?)",
                             (now - ENDED_LIST_S,), 50)
        return {"items": [self._view(p, who and who["id"], now) for p in rows],
                "can_raise": self.may_send(email) is not None, "cooldown_until": None,     # (no wait; the app reads the field)
                "types": self.types()}

    # -- the press and its cancel ------------------------------------------------------------------------------------

    def raise_page(self, email: str, key: str, age_s: float, another_call: bool = False, kind: str = "",
                   note: str = "") -> dict:
        """PUT /api/v1/me/incoming-pages/{key}, without server_time. IncomingError 403, 409."""
        try:
            out, changed = self._raise(email, key, age_s, another_call, kind, note)
        except IncomingError as e:
            self._note(email, "refused", f"Incoming page refused: {e.code}", False)
            raise
        if changed:
            self.pa.on_change()
        return out

    def _note(self, email: str, kind: str, summary: str, ok: bool = True) -> None:
        self.activity.record(email, kind, "/api/v1/me/incoming-pages", summary, None, ok)

    def _answer(self, result: str, pid: int | None, me: int, accepted: float | None) -> dict:
        retry = None
        if result == "cooling_down":               # its cancel came first: nothing was raised, and there is no wait
            retry, pid = 0, None
        return {"result": result, "page": self._page(pid, me), "retry_after_s": retry, "accepted_at": accepted}

    def _keep(self, db, me: int, key: str, pid: int | None, result: str, accepted: float | None, now: float) -> None:
        db.execute("INSERT INTO incoming_page_keys (person_id, key, prealert_id, result, accepted_at, at) "
                   "VALUES (?, ?, ?, ?, ?, ?)", (me, key, pid, result, accepted, now))
        self._cap(db, me)

    @staticmethod
    def _cap(db, me: int) -> None:
        db.execute("DELETE FROM incoming_page_keys WHERE person_id = ? AND accepted_at IS NULL AND rowid NOT IN (SELECT "
                   "rowid FROM incoming_page_keys WHERE person_id = ? AND accepted_at IS NULL ORDER BY at DESC, rowid DESC "
                   "LIMIT ?)", (me, me, UNUSED_KEYS))

    def _raise(self, email: str, key: str, age_s: float, another_call: bool, kind: str, note: str) -> tuple[dict, bool]:
        """(the answer, whether a pre-alert changed)."""
        too_old = IncomingError(409, "too_old", "pressed too long ago: nothing was raised")
        pa = self.pa
        with pa._lock:
            pa.tick()
            now = pa.clock()
            who = self.settings.known_member(email)
            if who is not None:                    # a key already answered: its answer, whatever has changed since
                seen = self.store.one("SELECT * FROM incoming_page_keys WHERE person_id = ? AND key = ?", (who["id"], key))
                if seen is not None:
                    if seen["result"] == "too_old":    # the sender was told so: an earlier copy arriving now is too
                        raise too_old
                    return self._answer(seen["result"], seen["prealert_id"], who["id"], seen["accepted_at"]), False
            who = self.may_send(email)
            if who is None:
                raise IncomingError(403, "forbidden", "you may not send an incoming page")
            if age_s > MAX_AGE_S:
                with self.store.tx() as db:
                    self._keep(db, who["id"], key, None, "too_old", None, now)
                raise too_old
            at = now - age_s
            result, pid = self._decide(another_call, at)
            accepted = now if result in ("raised", "joined") else None
            with self.store.tx() as db:
                if accepted is not None:
                    pid = self._add(db, pid, who, key, at, now, another_call, *self._details(kind, note))
                self._keep(db, who["id"], key, pid, result, accepted, now)
            if result == "raised":
                pa._match_recent(pid, at)          # a call made just before it, as for a ring
            if accepted is not None:
                self._note(email, "action", "Sent an incoming page")
            return self._answer(result, pid, who["id"], accepted), accepted is not None

    def _decide(self, another_call: bool, at: float) -> tuple[str, int | None]:
        """What a new press does: (result, the pre-alert it is about; None for a new one)."""
        if another_call:                 # the sender says it is not the one shown: its own pre-alert, which alerts
            return "raised", None
        is_open = self.store.one("SELECT p.id FROM incoming_pages i JOIN prealerts p ON p.id = i.prealert_id WHERE "
                                 "p.status = 'open' AND i.cancelled_at IS NULL ORDER BY p.at DESC LIMIT 1")
        if is_open:
            return "already_raised", is_open["id"]
        hit = self.store.one(
            "SELECT p.id, p.status, i.prealert_id AS paged, i.cancelled_at FROM prealerts p LEFT JOIN incoming_pages i ON "
            "i.prealert_id = p.id WHERE p.test = 0 AND p.note != 'received late' AND p.status IN ('open', 'matched') AND "
            "COALESCE(i.ring_at, p.at) >= ? ORDER BY p.at DESC, p.id DESC LIMIT 1", (at - JOIN_S,))
        if hit is None:
            return "raised", None
        if hit["paged"] is not None and hit["cancelled_at"] is None:     # its call is in, and someone has pressed for it
            return "already_raised", hit["id"]
        return "joined", hit["id"]

    def _add(self, db, pid: int | None, who: dict, key: str, at: float, now: float, another_call: bool, kind: str,
             note: str) -> int:
        shown, ring_at, last, joined = _shown(who["name"]), None, at, None
        if pid is None:
            pid = db.execute("INSERT INTO prealerts (ntfy_id, topic, at, received_at, source, title, message, test, status, "
                             "note) VALUES (?, '', ?, ?, ?, 'INCOMING PAGE', ?, 0, 'open', '')",
                             (f"button:{who['id']}:{key}", at, now, SOURCE, f"Sent by {shown}")).lastrowid
        else:
            p = db.execute("SELECT p.at, i.ring_at, p.status, i.prealert_id, i.joined_at FROM prealerts p LEFT JOIN "
                           "incoming_pages i ON i.prealert_id = p.id WHERE p.id = ?", (pid,)).fetchone()
            ring_at = p[1] if p[1] is not None else p[0]       # no press row yet: the row is the ring's
            last = max(at, ring_at)
            # the first press on an open ring, and no other one: a row already there keeps what it has
            joined = last if p[3] is None and p[2] == "open" else p[4]
        db.execute("INSERT OR REPLACE INTO incoming_pages (prealert_id, ring_at, paged_at, person_id, key, name, callsign, "
                   "cancelled_at, last_at, another_call, type, note, joined_at) VALUES "
                   "(?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?)",
                   (pid, ring_at, at, who["id"], key, who["name"], who["callsign"], last, int(another_call), kind,
                    note, joined))
        said = self._said({"type": kind, "note": note})
        self.pa._log(db, f"Incoming page sent by {shown}" + (f": {said}" if said else ""), operator=self.settings.recorded(who["name"], who["email"]), at=at)
        return pid

    def describe(self, email: str, key: str, kind: str, note: str) -> dict:
        """PUT /api/v1/me/incoming-pages/{key}/details, without server_time: what the sender now says of their own open
        page, all of it (nothing given: taken back). Phones that have the alert are updated without a sound.
        IncomingError 403."""
        pa, changed = self.pa, False
        with pa._lock:
            pa.tick()
            who = self.may_send(email)
            if who is None:
                raise IncomingError(403, "forbidden", "you may not send an incoming page")
            r = self.store.one("SELECT i.*, p.status FROM incoming_pages i JOIN prealerts p ON p.id = i.prealert_id WHERE "
                               "i.person_id = ? AND i.key = ?", (who["id"], key))
            if r is None:
                return {"result": "not_raised", "page": None}
            pid = r["prealert_id"]
            if r["status"] != "open" or r["cancelled_at"] is not None:
                return {"result": "already_ended", "page": self._page(pid, who["id"])}
            kind, note = self._details(kind, note)
            if (kind, note) != (r["type"], r["note"]):
                said, changed = self._said({"type": kind, "note": note}), True
                with self.store.tx() as db:
                    db.execute("UPDATE incoming_pages SET type = ?, note = ? WHERE prealert_id = ?", (kind, note, pid))
                    pa._log(db, f"Incoming page details from {_shown(r['name'])}: {said or 'taken back'}",
                            operator=self.settings.recorded(r["name"], who["email"]), at=pa.clock())
                self._note(email, "action", "Changed their incoming page's details")
            out = {"result": "saved", "page": self._page(pid, who["id"])}
        if changed:
            pa.on_change()
        return out

    def cancel(self, email: str, key: str) -> dict:
        """PUT /api/v1/me/incoming-pages/{key}/cancellation, without server_time. A person's own, whatever their
        permission says now. A key not seen is kept as cancelled, so a press still on its way cannot alert."""
        out, changed = self._cancel(email, key)
        if changed:
            self.pa.on_change()
        return out

    def _cancel(self, email: str, key: str) -> tuple[dict, bool]:
        pa = self.pa
        with pa._lock:
            pa.tick()
            now = pa.clock()
            who = self.settings.known_member(email)
            if who is None:
                return {"result": "not_raised", "page": None}, False
            me = who["id"]
            seen = self.store.one("SELECT * FROM incoming_page_keys WHERE person_id = ? AND key = ?", (me, key))
            if seen is not None and seen["cancel"]:
                pid = None if seen["cancel"] == "not_raised" else seen["prealert_id"]
                return {"result": seen["cancel"], "page": self._page(pid, me)}, False
            r = self.row(seen["prealert_id"]) if seen is not None and seen["prealert_id"] else None
            if r is None or r["person_id"] != me or r["key"] != key:     # never raised, or nothing of theirs came of it
                with self.store.tx() as db:
                    db.execute("INSERT INTO incoming_page_keys (person_id, key, result, at, cancel) VALUES "
                               "(?, ?, 'cooling_down', ?, 'not_raised') ON CONFLICT(person_id, key) DO UPDATE SET "
                               "cancel = 'not_raised'", (me, key, now))
                    self._cap(db, me)
                return {"result": "not_raised", "page": None}, False
            pid = r["prealert_id"]
            if self.store.one("SELECT status FROM prealerts WHERE id = ?", (pid,))["status"] != "open":
                return {"result": "already_ended", "page": self._page(pid, me)}, False
            result = "cancelled" if r["ring_at"] is None else "withdrawn"
            shown, by = _shown(r["name"]), self.settings.recorded(r["name"], who["email"])
            with self.store.tx() as db:
                db.execute("UPDATE incoming_pages SET cancelled_at = ?, last_at = COALESCE(ring_at, last_at) WHERE "
                           "prealert_id = ?", (now, pid))
                if result == "cancelled":
                    db.execute("UPDATE prealerts SET status = 'cancelled', outcome_at = ?, operator = ? WHERE id = ?",
                               (now, by, pid))
                db.execute("UPDATE incoming_page_keys SET cancel = ? WHERE person_id = ? AND key = ?", (result, me, key))
                pa._log(db, f"Incoming page cancelled by {shown}"
                        + (" (the phone rang too: still open)" if result == "withdrawn" else ""), operator=by, at=now)
            self._note(email, "action", "Cancelled their incoming page")
            return {"result": result, "page": self._page(pid, me)}, True
