"""Responder status, duty and "in the area" on the hub (#1223): the rules of the responder spec (#1224,
docs/mobile-api.md sections 10.3 and 10.4). Served by sizeup/api/v1/responding.py, only on a hub with `responders` in `[mobile] features` (off by default). The
handlers only translate: check the person and the device, call one method, add `server_time` and `rev`.

A person writes only their own rows; the caller takes `person` and `device` from the signed-in device, never from a
body. Nothing here writes the CAD: it reads calls and people from it (CadCalls, CadPeople) and keeps its own tables in
hub.sqlite (the MonitorDb, so the write fence applies: a task that isn't the leader raises FencedWrite and writes
nothing). The tables are made at the first write, never at the hub's start (tests/test_startup_writes.py).

Every answer and result carries `last_seq`, the highest `seq` the hub holds from the asking phone.

Ordering. A write carries `seq` (the phone's own counter) and `age_s` (seconds from the tap to the send). The same
person, phone, thing and seq again is a retry: nothing is written. One phone's changes are ordered by seq; two phones'
by the tap, dated as receive time less age_s. "Thing" is one call's answer, the duty, or the sharing switch.
Standing down (not coming, duty off, pause, off, out) is taken even with a low seq when it was tapped more than
RESTART_S after everything that phone sent before: its counter started over.

Automatic answers (#1334): an answer whose body has "auto" was sent by an automation. One given by hand always wins
over it: the automatic one is not applied over it, the hand one is applied over an automatic one whatever its tap or
seq, and of two cards read together the hand one counts. Withdrawing one (Undo) is a row of its own thing
"withdrawn:<incident>", never a status of an answer, and the automatic rows it takes back are marked not applied: a
version from before this, which reads only "call:" rows that applied, shows nothing for them.

Two cards for one call (CadCalls.family): a page merged into, or nested in, the county's card, a page card the hub
attached to the call (dismissed, its paging report moved there), and a feed's duplicate
folded into the kept call. Answers stay on the card they were given on and are read together: each person counts once,
by their latest tap on either card. Once two cards have been one call they stay one for the answers, however they are
arranged after (a nested page its own card again): the pair is written down (responder_linked) when an answer is taken
or read, and by settle(). Only a person saying it is another call parts them (Separate, or undoing a merge): each card
then has its own answers. A card that then moves to another call (a person merges it there, or the hub attaches its
page there) is that call's: no link it had to any other is followed. However two are split, a "not coming" tapped
before the split still counts (the table at _current), so that nobody who stood down shows
as responding again. Where nesting took a page back out for any other reason (page_full: the call over, someone worked on
the card, maybe another call, or none given), an answer tapped while the two were one keeps counting on both until that
person next answers on the card it was given on, and an answer tapped after the page was taken out counts on its own
card only. A closed call reads as at its close. A card a person dismissed by hand as a duplicate has no
stored link: its answers stay on it. An answer received before its incident was created belongs to an earlier one with
the same id (a restored database): ignored.

REQUIRED of whoever serves this: call settle() whenever calls change. Without it, two cards that were one call only
while nobody answered or looked are not known to have been. Right after the CAD's change, on the leader, is enough.

Automatic duty (#1275): a report may say at which firehouse the phone is, and the report and reconcile() turn that into
a duty. Beside a duty by hand that says no firehouse, the same is kept for the manned rigs alone (#1602). All of it,
where the phone is and the duty that follows, is in the area object only, as it is now: hub.sqlite (and so its
replicas and backups) gets nothing of it, so there is no history of anyone's movements.

"In the area" keeps only current values: who shares, and from which phone, in hub.sqlite; in or out in one object
(AreaBlob: an S3 object in a bucket WITHOUT versioning, overwritten), never in SQLite, whose replicas keep old pages.
The object is written with a compare-and-swap, so an old leader and a new one can't undo each other."""
from __future__ import annotations

import functools
import hashlib
import json
import math
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Callable, NamedTuple, Protocol

from sizeup import area_circles
from sizeup.cad import driverlists, profiles
from sizeup.cad.mapview import QUARTERS_GRACE_S
from sizeup.cad.store import APP_OPS, app_left, assumed
from sizeup.fence import FencedWrite, refuse

RESPONDING_S = 2 * 3600.0          # "responding" ends this long after the later of the tap and the ETA
DUTY_S = 24 * 3600.0               # duty with no end ends this long after the tap that set it
DUTY_MAX_S = 7 * 86400.0           # duty can't be set to end later than this after the tap
KEEP_S = 365 * 86400.0             # the history of answers and duty
RESTART_S = 30.0                   # a stand-down tapped this long after the phone's other changes: its seq started over
AREA_S = 12 * 3600.0               # an "in" found longer ago than this turns nothing on; nothing expires (below)
# A silent phone ends nothing (admin 2026-12-29): in or out, and an automatic duty, stand until the phone says otherwise,
# sharing is off or paused, the phone or the person is taken off, or "Off duty" is tapped. An automatic record still
# carries "until" while they are there, this long after the phone's last word: a hub from before this requires a number
# (a rollback, the other task of a deploy). This hub reads it only once they have left (_ends).
OLD_END_S = 12 * 3600.0
AGE_MAX_S = 86400.0
FOR_MAX_S = 7 * 86400.0             # how long ago a report may say a stay or an absence began
ARRIVE_S = 120.0                    # automatic duty (#1275): on this long after arriving at a firehouse
SILENT_S = 6 * 3600.0             # a phone not heard this long: "Off duty" by another ends its "in the area" too
LEAVE_S = 120.0                     # ... off this long after leaving
AFTER_CALL_S = 1800.0               # ... after a department call, this long after its close: a crew driving back stays on
HOLD_S = 4 * 3600.0                 # ... held while a department call is open, at most this long after leaving
SAME_S = 120.0                      # two reports' times this close are one arrival (for_s is worked out per send)
FIREHOUSE_M = 150.0
REGIONS = 20                        # iOS watches no more
ETA_MAX_S = 7200
AUTO_OPEN_S = 1800.0               # an automation gives a first answer to a call opened this recently
WAITING = ("AK",)                  # beside the "dispatched" ones: told of the call, not left yet
SETTLE_S = 2 * 86400.0             # settle() looks at cards made this recently
BLOB_RELOAD_S = 30.0               # the area object read again after this long (another task may have written it)
BLOB_TRIES = 5
WRITE_WAIT_S = 8.0                  # a report waits this long for this hub's other writes of the area object
# Requests writing it or waiting on the writer's lock, each holding one of the app API's 8 request slots. The next waits
# this long for one of these places, which covers everyone arriving together, and then is told 503: a store that hangs
# keeps WRITERS slots for as long as it does, and any more only this long.
WRITERS = 4
PLACE_WAIT_S = 2.0
BUSY_RETRY_S = 2

SCHEMA = (
    # every distinct change to an answer or to duty, applied or not (audit, and what a retry is recognised by).
    # The person's value now is their newest applied row of the thing.
    "CREATE TABLE IF NOT EXISTS responder_changes (id INTEGER PRIMARY KEY AUTOINCREMENT, person TEXT NOT NULL, "
    "device TEXT NOT NULL, thing TEXT NOT NULL, seq INTEGER NOT NULL, digest TEXT NOT NULL, acted_at REAL NOT NULL, "
    "received_at REAL NOT NULL, applied INTEGER NOT NULL, body TEXT NOT NULL)",
    "CREATE INDEX IF NOT EXISTS responder_changes_phone ON responder_changes (person, device, thing, seq)",
    "CREATE INDEX IF NOT EXISTS responder_changes_thing ON responder_changes (thing, person, id)",
    # location from the rig choice (#1380, follow.py): each phone's yes or no, the marks of one seen at a firehouse or
    # in the rig, and "not in the rig". Times and ids, never a place
    "CREATE TABLE IF NOT EXISTS responder_rig_sharing (person TEXT NOT NULL, device TEXT NOT NULL, sharing TEXT NOT "
    "NULL, acted_at REAL NOT NULL, PRIMARY KEY (person, device))",
    "CREATE TABLE IF NOT EXISTS responder_follow (person TEXT NOT NULL, device TEXT NOT NULL, doc TEXT NOT NULL, "
    "PRIMARY KEY (person, device))",
    "CREATE TABLE IF NOT EXISTS responder_follow_no (person TEXT NOT NULL, unit TEXT NOT NULL, incident INTEGER NOT NULL, "
    "PRIMARY KEY (person, unit, incident))",
    # a tied person on the way in their own car (follow.py): seen at the firehouse, or over; ids and times alone
    "CREATE TABLE IF NOT EXISTS responder_follow_own (person TEXT NOT NULL, device TEXT NOT NULL, doc TEXT NOT NULL, "
    "PRIMARY KEY (person, device))",
    # ... and their yes or no to being shown in it (follow.py): for the rig they were tied to when they said it, and never
    # the rig pick's yes above
    "CREATE TABLE IF NOT EXISTS responder_own_sharing (person TEXT NOT NULL, device TEXT NOT NULL, unit TEXT NOT NULL, "
    "sharing TEXT NOT NULL, acted_at REAL NOT NULL, PRIMARY KEY (person, device))",
    # who came to a rig's firehouse from away on a call, and when (#1482): times alone, never a place
    "CREATE TABLE IF NOT EXISTS responder_follow_came (person TEXT NOT NULL, unit TEXT NOT NULL, incident INTEGER NOT NULL, "
    "gone INTEGER NOT NULL, at REAL, noted REAL NOT NULL, PRIMARY KEY (person, unit, incident))",
    # cards that have been one call (the made columns: each incident's created_at, so a reused id is not it)
    "CREATE TABLE IF NOT EXISTS responder_linked (card INTEGER NOT NULL, card_made REAL NOT NULL, call INTEGER NOT NULL, "
    "call_made REAL NOT NULL, PRIMARY KEY (card, card_made, call, call_made))",
    # in the area: the switch only, one row a person, overwritten (no history)
    "CREATE TABLE IF NOT EXISTS responder_area_off (at REAL NOT NULL)",       # (_note_area_off)
    "CREATE TABLE IF NOT EXISTS responder_sharing (person TEXT PRIMARY KEY, sharing TEXT NOT NULL, device TEXT NOT NULL, "
    "acted_at REAL NOT NULL, gen TEXT NOT NULL, changed_by TEXT NOT NULL)",   # device: who reports; changed_by
    # ... and each phone's last change of it (what a retry is recognised by), one row a phone, overwritten
    "CREATE TABLE IF NOT EXISTS responder_sharing_seq (person TEXT NOT NULL, device TEXT NOT NULL, seq INTEGER NOT NULL, "
    "digest TEXT NOT NULL, acted_at REAL NOT NULL, PRIMARY KEY (person, device))",
)


HUB = "hub"                       # the "device" of an answer the hub wrote itself (#1401)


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


class NotNotice(ResponderError):
    code, status = "not_notice", 409


class AutoRefused(ResponderError):
    code, status = "auto_not_allowed", 409


class AreaOff(ResponderError):
    code, status = "area_off", 409


class OtherDevice(ResponderError):
    code, status = "other_device", 409


class SeqReused(ResponderError):
    code, status = "seq_reused", 422


class Unavailable(ResponderError):
    code, status = "unavailable", 503


class Busy(Unavailable):
    retry_after_s = BUSY_RETRY_S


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


class Scope(NamedTuple):
    """One call's answers: which stored rows are read for it."""
    call: Call
    since: dict[str, float]      # thing -> its card's created_at: every card that is, or has been, one call with it
    cuts: dict[str, float]       # thing -> only its answers tapped by then count here (taken out of the call since)
    # thing -> (made, split, moved): a card that was one with this call until `split`, whose "not coming" tapped by then
    # still counts (_current's table). moved: None when this is the call it left; else the things here that left it
    stood: dict[str, tuple[float, float, frozenset[str] | None]] = {}


class CadCalls:
    """Calls as this module needs them, read from the CAD's store (never written)."""

    def __init__(self, store):
        self.store = store
        self._memo = threading.local()

    @contextmanager
    def once(self):
        """Each card's family is worked out once inside this (one look at the calls, on this thread)."""
        if getattr(self._memo, "families", None) is not None:
            yield
            return
        self._memo.families = {}
        try:
            yield
        finally:
            self._memo.families = None

    def state(self, iid: int) -> Call | None:
        r = self.store.one("SELECT status, closed_at FROM incidents WHERE id = ?", (iid,))
        if r is None:
            return None
        is_open = r["status"] not in ("closed", "dismissed")
        return Call(is_open, None if is_open else r["closed_at"])

    def department(self, since: float, units: list) -> list[tuple[float, float | None, bool, int]]:
        """[(made, closed or None while open, waiting, id)] of the department's calls open at some time after `since`: our
        page's, those our page joined (a paging report on a county call), and those one of these units is on. waiting: a
        card nobody has accepted and no unit is on."""
        paged = {r["incident_id"] for r in self._q("SELECT incident_id FROM source_reports WHERE source = 'paging'", ())}
        ids = ",".join("?" * len(units))
        on = f" OR EXISTS (SELECT 1 FROM assignments a WHERE a.incident_id = i.id AND a.unit_id IN ({ids}))" if units else ""
        ours = "i.source_ref LIKE 'monitor:%'"
        idle = ("i.accepted_at IS NULL AND NOT EXISTS (SELECT 1 FROM assignments w WHERE w.incident_id = i.id AND "
                "w.cleared_at IS NULL)")
        rows = self.store.q(f"SELECT i.id, i.created_at, i.status, i.closed_at, ({idle}) AS waiting, ({ours}{on}) AS mine "
                            f"FROM incidents i WHERE "
                            f"i.status != 'dismissed' AND (i.status != 'closed' OR i.closed_at > ?)", (*units, since))
        return [(r["created_at"], r["closed_at"] if r["status"] == "closed" else None,
                 bool(r["waiting"]) and r["status"] != "closed", r["id"])
                for r in rows if r["mine"] or r["id"] in paged]

    def rig_back(self, iid: int, person: str, rig: str, ours: list[dict],
                 home_at: Callable[[int, float], float | None] = lambda unit, cleared: None) -> float | None:
        """When their rig for this call was back at its firehouse after going out on it; None: not known. rig: the unit
        their answer names, else "": the one their account is tied to. Back: the in-quarters status dated after it went
        out, as long as nothing has taken it back, or its phone's place (home_at). Not the status that comes with the
        call's close (the rig is still on the road then: #453), nor the full department rule's or the app's own."""
        if rig:
            unit = next((u for u in ours if str(u["id"]) == rig), None)
        else:
            try:
                r = self.store.one("SELECT rig_unit FROM operators WHERE id = ?", (person,))
            except sqlite3.OperationalError:
                return None
            unit = next((u for u in ours if r and u["name"] == r["rig_unit"]), None)
        if unit is None:
            return None
        cards = self.family(iid)[1]
        marks = ",".join("?" * len(cards))
        a = self.store.one(f"SELECT a.assigned_at, a.enroute_at, a.onscene_at, a.cleared_at FROM assignments a WHERE "
                           f"a.unit_id = ? AND a.incident_id IN ({marks}) AND NOT {assumed('a')} AND NOT {app_left('a')} "
                           "ORDER BY a.id DESC LIMIT 1", (unit["id"], *cards))
        if a is None:
            return None
        went = next((t for t in (a["enroute_at"], a["onscene_at"]) if t is not None), None)
        if went is None:
            return None          # put on it and never rolled: in quarters is where it has been all along
        quarters, cleared = self.store.quarters_status(), a["cleared_at"]
        # (every close there was: a reopening takes closed_at off the call, not what the close released)
        closes = [r["at"] for r in self.store.q(
            f"SELECT closed_at AS at FROM incidents WHERE id IN ({marks}) AND closed_at IS NOT NULL UNION ALL SELECT at "
            f"FROM events WHERE incident_id IN ({marks}) AND kind IN ('closed', 'dismissed')", (*cards, *cards))]
        back = None
        for r in self.store.q(
                "SELECT new_status, at, incident_id, operator FROM unit_history h WHERE unit_id = ? AND at > ? AND NOT "
                "EXISTS (SELECT 1 FROM full_rigs f JOIN assignments x ON x.id = f.assignment_id WHERE f.taken_at = h.at "
                "AND x.unit_id = h.unit_id) ORDER BY id", (unit["id"], went)):
            if r["new_status"] == quarters:
                released = any(abs(r["at"] - c) <= QUARTERS_GRACE_S for c in closes)
                if back is None and not released and not r["operator"].endswith(APP_OPS):
                    back = r["at"]
            elif back is not None:
                if self.store.lists.role(r["new_status"]) == "oos" or r["incident_id"] not in (None, *cards):
                    break                                   # moved on from there: it was back
                back = None                                 # corrected, or undone
        if cleared is not None and (home := home_at(unit["id"], cleared)) is not None and home > went:
            back = home if back is None else min(back, home)
        return back

    def made(self, iid: int) -> float | None:
        r = self.store.one("SELECT created_at FROM incidents WHERE id = ?", (iid,))
        return None if r is None else r["created_at"]

    def no_automation(self, iid: int, now: float, aged: bool = True) -> str | None:
        """Why an automation may not answer the call this card counts on now (after a merge: the one it went into);
        None: it may. aged: an old call is refused. Ours: as the phones' alerts have it (sizeup/push/sources.py)."""
        from sizeup.push.sources import CALL_SOURCES
        root = self.family(iid)[0]
        r = self.store.one("SELECT source, emergency, created_at FROM incidents WHERE id = ?", (root,))
        if aged and now - r["created_at"] > AUTO_OPEN_S:
            return "opened more than 30 minutes ago"
        if self.store.notice(root):
            return "a notice"
        if not (r["source"] in CALL_SOURCES or r["emergency"] or self.store.page_emergencies([root])):
            return "not one of our calls"
        return None

    def parted(self, card: int, calls: list[int]) -> bool:
        """A person said this card is another call than these: its Separate (#1228), or a merge of it undone."""
        if (self.taken_out(card) or ("", 0.0))[0] == "separated":
            return True
        marks = ",".join("?" * len(calls))
        return any(self._q(f"SELECT 1 AS x FROM page_merges WHERE card_id = ? AND into_id IN ({marks}) AND {what} LIMIT 1",
                           (card, *calls))
                   for what in ("separate_at IS NOT NULL", "undone_at IS NOT NULL AND merged_at IS NULL"))

    def split(self, card: int, call: int) -> float | None:
        """When this card stopped being one with that call for the answers; None: it hasn't. A person says so
        (parted()), or the card has moved to another call (moved())."""
        calls = [call, *self.family(call)[1]]
        to = self.moved(card)
        times = [to[1]] if to and self.family(to[0])[0] != self.family(call)[0] else []
        if not times and not self.parted(card, calls):
            return None
        marks = ",".join("?" * len(calls))
        for column, more in (("separate_at", ""), ("undone_at", " AND merged_at IS NULL")):
            times += [r["at"] for r in self._q(f"SELECT {column} AS at FROM page_merges WHERE card_id = ? AND into_id IN "
                                               f"({marks}) AND {column} IS NOT NULL{more}", (card, *calls))]
        out = self._q("SELECT * FROM page_full WHERE card_id = ?", (card,))
        if out and (out[0].get("why") or "") != "never":
            # taken out of this very call before the split: what was tapped after that was never read there
            if out[0].get("into_id") in calls or not times:
                times.append(out[0]["at"])
        return min(times) if times else 0.0

    def linked(self, since: float) -> list[int]:
        """Cards made since then that may be part of another card's call now (family() decides)."""
        cards = []
        for what in ("m.nested = 1", "m.merged_at IS NOT NULL"):          # (nested: a column of #1228)
            cards += [r["card_id"] for r in self._q(f"SELECT m.card_id FROM page_merges m JOIN incidents i ON i.id = "
                                                    f"m.card_id WHERE {what} AND i.created_at >= ?", (since,))]
        # recent cards first, each report found by its key: reports are never purged (CROSS JOIN: in this order)
        cards += [r["id"] for r in self._q(
            "SELECT i.id FROM incidents i CROSS JOIN source_reports r ON "
            "r.source = substr(i.source_ref, 6, instr(substr(i.source_ref, 6), ':') - 1) AND "
            "r.ref = substr(i.source_ref, 6 + instr(substr(i.source_ref, 6), ':')) "
            "WHERE i.created_at >= ? AND i.source_ref LIKE 'feed:%' AND r.merged_into != ''", (since,))]
        cards += [r["id"] for r in self._q(
            "SELECT i.id FROM incidents i CROSS JOIN source_reports r ON r.source = 'paging' AND "
            "r.ref = substr(i.source_ref, 9) WHERE i.created_at >= ? AND i.source_ref LIKE 'monitor:%' AND "
            "i.status = 'dismissed' AND r.incident_id != i.id", (since,))]
        return sorted(set(cards))

    def taken_out(self, card: int) -> tuple[str, float] | None:
        """(why, when) nesting (#1228) took this page's card out of a county call for good: "separated" (a person said
        another call), "never" (it was never in one), or anything else, "" when none is recorded. None: it hasn't."""
        r = self._q("SELECT * FROM page_full WHERE card_id = ?", (card,))
        return (r[0].get("why") or "", r[0]["at"]) if r else None

    def family(self, iid: int) -> tuple[int, list[int]]:
        """(the card that stands for the call, every card of it)."""
        memo = getattr(self._memo, "families", None)
        if memo is not None and iid in memo:
            return memo[iid]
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
        if memo is not None:
            memo.update(dict.fromkeys([iid, *cards], (root, cards)))
        return root, cards

    def _q(self, sql: str, args) -> list[dict]:
        try:
            return self.store.q(sql, args)
        except sqlite3.OperationalError as e:        # no incident sources here, or a build before nesting (#1228)
            if "no such table" in str(e) or "no such column" in str(e):
                return []
            raise

    def moved(self, card: int) -> tuple[int, float] | None:
        """(the call this card's page has gone to, when): a person merged the card into it, or else the hub attached
        the page to it (the card dismissed, its paging report on that incident: sources._sweep_pages, rematch_page).
        None: it is where it was."""
        rows = self._q("SELECT into_id, merged_at AS at FROM page_merges WHERE card_id = ? AND merged_at IS NOT NULL "
                       "ORDER BY merged_at DESC LIMIT 1", (card,))
        if rows:
            return rows[0]["into_id"], rows[0]["at"] or 0.0
        c = self._card(card)
        kind, _, ref = str(c.get("source_ref") or "").partition(":")
        if kind != "monitor" or c["status"] != "dismissed":
            return None
        r = self._q("SELECT incident_id FROM source_reports WHERE source = 'paging' AND ref = ?", (ref,))
        if not r or r[0]["incident_id"] in (None, card):
            return None
        return r[0]["incident_id"], c["closed_at"] or 0.0

    def _card(self, card: int) -> dict:
        rows = self._q("SELECT status, source_ref, closed_at FROM incidents WHERE id = ?", (card,))
        return rows[0] if rows else {}

    def _parent(self, card: int) -> int | None:
        if (to := self.moved(card)) is not None:
            return to[0]
        rows = self._nested(card)
        if rows:
            return rows[0]["into_id"]
        # a feed's duplicate folded into the kept call: its own report was retired and moved there (sources._merge)
        kind, _, rest = str(self._card(card).get("source_ref") or "").partition(":")
        source, _, ref = rest.partition(":")
        if kind != "feed":
            return None
        r = self._q("SELECT incident_id FROM source_reports WHERE source = ? AND ref = ? AND merged_into != ''",
                    (source, ref))
        return r[0]["incident_id"] if r and r[0]["incident_id"] not in (None, card) else None

    def _nested(self, card: int) -> list[dict]:
        """[{into_id}] while the page's card is shown inside a county call's (#1228), by the conditions its
        sources._shown_nested has: the row alone can outlive that. Then the card is its own, open for answers."""
        rows = self._q(
            "SELECT m.into_id FROM page_merges m JOIN incidents c ON c.id = m.card_id JOIN incidents t ON t.id = m.into_id "
            "WHERE m.card_id = ? AND m.nested = 1 AND m.separate_at IS NULL AND m.merged_at IS NULL AND c.status = 'queued' "
            "AND t.status NOT IN ('closed', 'dismissed') AND NOT EXISTS (SELECT 1 FROM source_reports r WHERE "
            "r.incident_id = t.id AND r.source = 'paging') LIMIT 1", (card,))
        if not rows or self.taken_out(card) is not None or self._touched(card) or not self._live_feed(rows[0]["into_id"]):
            return []
        closed = self._q("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind IN ('closed', 'reopened') LIMIT 1",
                         (rows[0]["into_id"],))                      # a call once closed takes nothing back
        return [] if closed else rows

    def _touched(self, card: int) -> bool:
        """Someone, or something but its page, has worked on the page's card (sources._touched_page)."""
        return any(self._q(f"SELECT 1 AS x FROM {where} LIMIT 1", (card,)) for where in (
            "manual_edits WHERE incident_id = ?", "assignments WHERE incident_id = ?", "alarms WHERE incident_id = ?",
            "events WHERE incident_id = ? AND kind IN ('note', 'dispatch', 'remarks', 'attach', 'status', 'edit', 'alarm', "
            "'upgrade', 'reopened')", "radio_links WHERE incident_id = ? AND why != 'page'"))

    def _live_feed(self, iid: int) -> bool:
        """The county's event is still on its feed's list, not closed and not in service (sources._live_feed)."""
        best = self._q("SELECT source FROM source_reports WHERE incident_id = ? AND source != 'paging' AND merged_into = '' "
                       "ORDER BY rank, first_seen LIMIT 1", (iid,))
        if not best:
            return False
        for r in self._q("SELECT data, gone_at FROM source_reports WHERE incident_id = ? AND source = ? AND "
                         "merged_into = ''", (iid, best[0]["source"])):
            d = json.loads(r["data"] or "{}")
            if r["gone_at"] is None and not d.get("closed") and (d.get("times") or {}).get("in_service") is None:
                return True
        return False

    def _children(self, card: int) -> list[int]:
        maybe = [r["card_id"] for r in self._q("SELECT card_id FROM page_merges WHERE into_id = ?", (card,))]
        for r in self._q("SELECT source, ref FROM source_reports WHERE incident_id = ? AND merged_into != ''", (card,)):
            maybe += [i["id"] for i in self._q("SELECT id FROM incidents WHERE source_ref = ?",
                                              (f"feed:{r['source']}:{r['ref']}",))]
        maybe += [i["id"] for i in self._q("SELECT i.id FROM source_reports r JOIN incidents i ON i.source_ref = "
                                           "'monitor:' || r.ref WHERE r.source = 'paging' AND r.incident_id = ?", (card,))]
        return [c for c in maybe if c != card and self._parent(c) == card]


class CadPeople:
    """The active people, by id (operators.id as text): {id, name, callsign}. Never an email: a person nobody has
    named has an empty name. Operator rows are never deleted, so "removed" is "deactivated"."""

    def __init__(self, store, cad=None):
        self.store, self.cad = store, cad          # cad: for profiles (#1273), where they are on

    def active(self) -> dict[str, dict]:
        """With profiles on, each also has their company, rank, quals and primary unit, where there is something to
        say."""
        titled = self._titled()
        rows = self.store.q(f"SELECT id, name, callsign{', company, rank, quals, primary_unit, rig_unit' if titled else ''} "
                            "FROM operators "
                            "WHERE active = 1")
        have = self.cad.settings.profile_lists() if titled else None
        units = profiles.primary_units(self.cad.store, have["companies"], rows) if titled else {}
        return {str(r["id"]): {"id": str(r["id"]), "name": "" if "@" in r["name"] else r["name"],
                               "callsign": r["callsign"], **(profiles.person_fields(r, have, units.get(r["id"], "")) if titled else {})}
                for r in rows}

    def quals(self) -> list[dict]:
        """The admins' qualifications in their order; [] with profiles off."""
        return self.cad.settings.profile_lists()["quals"] if self._titled() else []

    def _titled(self) -> bool:
        return self.cad is not None and self.cad.profiles


class CadRigs:
    """The rigs a driver or an officer can be getting, read from the CAD (never written)."""

    def __init__(self, cad):
        self.cad, self.store = cad, cad.store
        self._units: tuple[int, list[dict]] | None = None        # (the CAD's rev, ours(): 60 phones ask for one board)

    def may(self, person: str) -> bool:
        """Is this person asked which rig (see asked)."""
        return self.asked(person)[0]

    def asked(self, person: str) -> tuple[bool, set[str] | None]:
        """(is this person asked, the codes they may be offered: None, all)."""
        return self.choosing(person)[:2]

    def choosing(self, person: str) -> tuple[bool, set[str] | None, list[str] | None]:
        """asked(), and for somebody with a driver list their company's rigs, first in what they are offered (None: no
        list). Asked: an officer (any rank on their profile, #1273) or a driver (a driving qualification), or both; with
        `driver_lists`, also whoever has a list of the rigs they drive (#1393), who is offered those and the unit they
        are tied to. Only a list narrows the choice (#1475): what a qualification's kinds stand for decides what counts
        as driving (manning.py), never what is offered. No permission role, of the website or the app, is looked at. A CAD from before
        profiles has no such columns: nobody is. Profiles off: no title counts (what is stored stays, and counts again
        when they are on). One read, whatever is on."""
        lists, titles = getattr(self.cad, "driver_lists", False), self.cad.profiles
        if not (lists or titles):
            return False, None, None
        cols = [*(("rank", "quals", "company") if titles else ()), *(("rigs", "rig_unit") if lists else ())]
        try:
            r = self.store.one(f"SELECT {', '.join(cols)} FROM operators WHERE id = ? AND active = 1", (person,))
        except sqlite3.OperationalError as e:
            if "no such column" in str(e):
                return False, None, None
            raise
        if r is None:
            return False, None, None
        if lists and (mine := driverlists.codes(r["rigs"])):
            have = self.cad.settings.profile_lists()["companies"] if titles else []
            company = next((c["rigs"] for c in have if c["id"] == r["company"]), [])
            return True, {*mine, r["rig_unit"]}, company
        if not titles:
            return False, None, None
        drivers = {q["id"] for q in self.cad.settings.profile_lists()["quals"] if q["driver"] is True}
        return bool(r["rank"]) or bool(drivers & set((r["quals"] or "").split(","))), None, None

    def ours(self) -> list[dict]:
        """The department's apparatus, in the board's order: no chief's car, placeholder or other agency's unit."""
        rev, kept = self.store.rev, self._units
        if kept is None or kept[0] != rev:
            kept = self._units = (rev, driverlists.ours(self.store.units(), self.store.lists.unit_kinds))
        return kept[1]

    def find(self, rig: str) -> dict | None:
        return next(({"id": str(u["id"]), "name": u["name"]} for u in self.ours() if str(u["id"]) == rig), None)

    def scene(self, cards: set[int]) -> list[dict]:
        """Those "Responding with the rig" can name (#1401): available, in quarters, or on this call, out or not."""
        ready = {self.store.lists.status_for("free"), self.store.quarters_status()}
        out = [{"id": str(u["id"]), "name": u["name"], "title": u["title"] or "", "kind": u["kind"],
                "spare": u["spare"], "due": bool(set(u["incident_ids"]) & cards), "station": u["station"]}
               for u in self.ours() if not u["out_of_service"]
               and (set(u["incident_ids"]) & cards or not u["incident_ids"] and u["status"] in ready)]
        return sorted(out, key=lambda u: (not u["due"], u["spare"]))

    def available(self, cards: set[int]) -> list[dict]:
        """Those still there to be taken: available or in quarters and on no call, or dispatched to this one (cards: its
        incidents) and not out yet. One on another call only by the full department rule (Store.units "assumed") is
        offered too. The due ones first, spares last."""
        lists = self.store.lists
        ready = {lists.status_for("free"), self.store.quarters_status()}
        out = []
        for u in self.ours():
            on = set(u["incident_ids"])
            due = bool(on & cards) and (lists.role(u["status"]) == "dispatched" or u["status"] in WAITING)
            if due or (u.get("assumed") and not on & cards or not on and u["status"] in ready) and not u["out_of_service"]:
                out.append({"id": str(u["id"]), "name": u["name"], "title": u["title"] or "", "kind": u["kind"],
                            "spare": u["spare"], "due": due, "station": u["station"]})
        return sorted(out, key=lambda u: (not u["due"], u["spare"]))


def _int(v, what: str, lo: int, hi: int | None = None) -> int:
    if not isinstance(v, int) or isinstance(v, bool) or v < lo or (hi is not None and v > hi):
        raise Invalid(f"{what}: a whole number, {lo} or more" + (f", at most {hi}" if hi is not None else ""))
    return v


def _number(v, what: str) -> float:
    try:
        if not isinstance(v, (int, float)) or isinstance(v, bool) or not math.isfinite(v):
            raise Invalid(f"{what}: a number")
        return float(v)
    except OverflowError:                                    # a whole number too big to be one
        raise Invalid(f"{what}: a number") from None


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


def _but_times(records: dict) -> dict:
    """Automatic records without what a confirming report alone moves."""
    return {p: {k: v for k, v in r.items() if k not in ("there", "until", "held")} for p, r in records.items()}


def _ends(record: dict) -> float:
    """When an automatic record ends by itself: only once they have left (OLD_END_S)."""
    return math.inf if record["left"] is None else record["until"]


def _kept(record: dict) -> float:
    """Until when the record stays in the object. "held": where their rig being back has ended the duty, how long the
    call alone would have held it: a status corrected meanwhile puts them on again."""
    return max(_ends(record), record.get("held", 0.0))


class Responders:
    def __init__(self, mdb, people, calls, blob: AreaBlob | None = None, clock: Callable[[], float] = time.time,
                 places: Callable[[], list[dict]] = list, rigs: CadRigs | None = None,
                 auto: Callable[[], bool] = lambda: False,
                 district: Callable[[], list[dict]] = list,
                 department: Callable[[float], list[tuple[float, float | None, bool, int]]] = lambda since: [],
                 back: Callable[[int, str, str], float | None] = lambda iid, person, rig: None,
                 live: Callable[[str, float], bool | None] = lambda device, said: True):
        """mdb: the hub's MonitorDb (hub.sqlite). blob: the area object (None: in the area is unavailable). auto: is
        automatic duty on now. No lock is held while the CAD or the object is read or written."""
        self.mdb, self.people, self.calls, self.blob, self.clock = mdb, people, calls, blob, clock
        self.places = places            # the firehouses as the maps load them (cad.mapview.load_firehouses)
        self.rigs = rigs                # None: nobody is asked which rig they are getting (`rig_choice` off)
        self.on_change: Callable[[], None] | None = None               # an answer or a duty was written
        self.on_area: Callable[[], None] | None = None                 # who is listed as in the area may have changed
        self.auto = auto                # automatic duty (#1275): both `area` and `responders`, asked at every look
        self.scene = False              # `rig_follow` (#1401): "Responding with the rig", and answers the hub writes
        self.district, self.department = district, department
        self.back = back                # (call, person, rig or ""): when that rig was back (CadCalls.rig_back)
        # (device, when it last spoke) -> is it still signed in (False: no), and its app not gone since (None: gone, for
        # now: nothing of it counts and nothing is thrown away). Asked where a value is read
        self.live = live
        self.started = clock()
        self._announced: frozenset | None = None      # who was in, as last told
        self._circles: tuple[list | None, list[dict]] = (None, [])     # (made from, the area circles)
        self._moves = 0                 # moves when automatic duty does (it has no row for version() to see)
        self._area_moves = 0            # ... and when who is in the area does
        self._cache_lock = threading.Lock()                            # the copy only: never held over a store call
        # writers of the object take turns, or reports arriving together lose the compare-and-swap. Only writers take
        # it: no read, sign-out or settle() waits here.
        self._write_lock = threading.Lock()
        self._writers = threading.BoundedSemaphore(WRITERS)            # requests only: reconcile() takes none
        self._cache: tuple[dict, str | None, float] | None = None       # (the area object, tag, read at)
        self.ack_rev = 0             # moves with each acknowledgement written here: what the calls' lists are made from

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

    def _changed(self) -> None:
        """After a commit: whoever tells the apps. version() says what moved. Never fails the write."""
        if self.on_change is not None:
            try:
                self.on_change()
            except Exception:  # noqa: BLE001
                pass

    def _person(self, person: str) -> dict:
        people = self.people.active()
        if person not in people:
            raise Inactive("this account is not active")
        return people

    # -- answers and duty: one history, two shapes ----------------------------------------------------------------

    @staticmethod
    def _current(db, person: str, since: dict[str, float], until: float | None = None,
                 cuts: dict[str, float] | None = None,
                 stood: dict[str, tuple[float, float, frozenset[str] | None]] | None = None) -> dict | None:
        """The person's value now over these things (a call's cards): each thing's newest applied row, then the latest
        tap among them. until: a closed call's close (what came after is not in its record). cuts: of another card, only
        the answer that stood by then, and not once they have answered that card again.

        stood (Scope): a "not coming" tapped before two were split (the person's latest there by then):

        given on          what moved                          counts on
        the card          the card left this call             this call, against its other answers by the tap
        the call it left  the card (we are on it, or on the   the card's older answer is replaced by it; but if they
                          call it went to)                    answered this new call itself, that answer counts and the
                                                              card's older one is dropped. No answer on the card: nothing
        """
        per = {}
        marks = ",".join("?" * len(since))
        for r in db.execute(f"SELECT id, device, acted_at, received_at, body, thing FROM responder_changes WHERE person "
                            f"= ? AND applied = 1 AND thing IN ({marks}) ORDER BY id", (person, *since)).fetchall():
            if r[3] >= since[r[5]] and (until is None or r[3] <= until):
                per[r[5]] = r
        per = {t: r for t, r in per.items() if not (cuts and t in cuts and r[2] > cuts[t])}
        withdrawn = bool(stood or any(Responders._auto(r) for r in per.values())) and \
            Responders._withdrawn(db, person, since, cuts)
        if withdrawn:
            per = {t: r for t, r in per.items() if not Responders._auto(r)}

        def tap(r):
            return r[2], r[0]

        kept, replaced, gone = {}, {}, set()
        for thing, (made, split, moved) in (stood or {}).items():
            gone |= moved or set()
            rows = [r for r in db.execute("SELECT id, device, acted_at, received_at, body, thing FROM responder_changes "
                                          "WHERE person = ? AND applied = 1 AND thing = ? ORDER BY id", (person, thing))
                    if r[3] >= made and r[2] <= split and (until is None or r[3] <= until)
                    and not (withdrawn and Responders._auto(r))]
            if not rows or json.loads(rows[-1][4])["status"] != "not_coming":
                continue
            if moved is None:
                kept[thing] = rows[-1]
                continue
            for m in moved:
                if m in per and (tap(per[m]) <= tap(rows[-1]) or Responders._auto(per[m]) and not Responders._auto(rows[-1])):
                    replaced[m] = max(replaced.get(m, rows[-1]), rows[-1], key=tap)
        # they answered this call itself (an automation's answer does not count against one given by hand)
        own = any(thing not in gone and not Responders._auto(r) for thing, r in per.items())
        for m, r in replaced.items():
            del per[m]
            if not own:
                per[m] = r
        per.update(kept)
        if not per:
            return None
        by_hand = [r for r in per.values() if not Responders._auto(r)]
        r = max(by_hand or per.values(), key=tap)
        return {"id": r[0], "device": r[1], "acted_at": r[2], "received_at": r[3], "body": json.loads(r[4]), "thing": r[5]}

    def _hand(self, person: str) -> dict | None:
        """The person's last duty statement: every duty row is their own (automatic duty has none)."""
        r = self._rows("SELECT id, acted_at, body FROM responder_changes WHERE person = ? AND thing = 'duty' AND applied "
                       "= 1 ORDER BY id DESC LIMIT 1", (person,))
        return {"id": r[0][0], "acted_at": r[0][1], "body": json.loads(r[0][2])} if r else None

    @staticmethod
    def _auto(row) -> bool:
        """Was this stored row's answer sent by an automation."""
        return bool(json.loads(row[4]).get("auto"))

    @staticmethod
    def _withdrawn(db, person: str, since: dict[str, float], cuts: dict[str, float] | None = None) -> bool:
        """Has the person withdrawn an automatic answer on any of these cards (of one taken out since: before it was)."""
        return any(db.execute("SELECT 1 FROM responder_changes WHERE person = ? AND thing = ? AND applied = 1 AND "
                              "received_at >= ? AND acted_at <= ? LIMIT 1",
                              (person, "withdrawn:" + thing[5:], made, (cuts or {}).get(thing, math.inf))).fetchone()
                   for thing, made in since.items() if thing.startswith("call:"))

    def _change(self, db, person: str, device: str, thing: str, current: Callable[[], dict | None], since: float,
                seq: int, digest: str, acted: float, now: float, down: bool,
                make: Callable[[dict | None], dict], check: Callable[[], None], auto: bool = False,
                withdrawn: Callable[[], bool] = lambda: False) -> str:
        """Records one change -> applied | unchanged | superseded. current() -> the value now; make(current) -> the
        value to store; check() refuses a new change (never a retry). down: it stands down. auto: an automation sent it;
        withdrawn(): the person has taken an automatic answer back."""
        mine = (person, device, thing, since)
        seen = db.execute("SELECT id, digest, acted_at FROM responder_changes WHERE person = ? AND device = ? AND thing = ? "
                          "AND received_at >= ? AND seq = ? ORDER BY id DESC LIMIT 1", (*mine, seq)).fetchone()
        # (by hand: what an automation sent never stands in its way)
        hand = "" if auto else " AND json_extract(body, '$.auto') IS NULL"
        last, tapped = db.execute("SELECT MAX(seq), MAX(CASE WHEN applied = 1 THEN acted_at END) FROM responder_changes "
                                  f"WHERE person = ? AND device = ? AND thing = ? AND received_at >= ?{hand}", mine).fetchone()
        restarted = down and tapped is not None and seq <= last and acted > tapped + RESTART_S
        cur = current()
        if seen is not None and not restarted:
            if seen[1] != digest:
                raise SeqReused("this seq was used for something else")
            return "unchanged" if cur is not None and cur["id"] == seen[0] else "superseded"
        check()
        # (another phone's value, or this phone's on another card of the call: seq says nothing, the tap does)
        applied = not (last is not None and last > seq and not restarted) and not (
            cur is not None and (cur["device"], cur["thing"]) != (device, thing) and cur["acted_at"] > acted)
        if auto:
            applied = applied and not (cur is not None and not cur["body"].get("auto")) and not withdrawn()
        elif cur is not None and cur["body"].get("auto"):
            applied = True
        elif cur is not None and cur["body"].get("by_hub"):       # by hand always replaces what the hub wrote
            applied = not (last is not None and last > seq and not restarted)
        db.execute("INSERT INTO responder_changes (person, device, thing, seq, digest, acted_at, received_at, applied, "
                   "body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                   (person, device, thing, seq, digest, acted, now, int(applied), json.dumps(make(cur))))
        return "applied" if applied else "superseded"

    def _last_seq(self, person: str, device: str) -> int | None:
        """The highest seq held from this phone (the app counts on from it)."""
        seqs = [r[0] for table in ("responder_changes", "responder_sharing_seq") for r in self._rows(
            f"SELECT MAX(seq) FROM {table} WHERE person = ? AND device = ?", (person, device))]
        return max((x for x in seqs if x is not None), default=None)

    # -- answers --------------------------------------------------------------------------------------------------

    def _call(self, iid: int) -> Scope:
        with self.calls.once():
            return self._scope(iid)

    def _scope(self, iid: int) -> Scope:
        if self.calls.state(iid) is None:
            raise NoSuchCall("no such incident")
        root, family = self.calls.family(iid)
        cards, todo = {iid, *family}, [iid, *family]
        # card no longer read -> (since when, the cards here that left it; None: it left a call that is here)
        left: dict[int, tuple[float, set[int] | None]] = {}
        while todo:
            card = todo.pop()
            for a, a_made, b, b_made in self._rows("SELECT card, card_made, call, call_made FROM responder_linked WHERE "
                                                   "card = ? OR call = ?", (card, card)):
                other = b if a == card else a
                if other in cards or (self.calls.made(a), self.calls.made(b)) != (a_made, b_made):
                    continue
                # (the call, or whatever it has since been folded into: a Separate from either parts them; a card
                # that has moved to another call is that call's)
                if (at := self.calls.split(a, b)) is not None:
                    here = card == b                         # we hold the call, and it is the card that left
                    for c in [other] if here else [other, *self.calls.family(other)[1]]:
                        was, moved = left.get(c, (at, set()))
                        left[c] = (min(at, was), None if here or moved is None else moved | {a})
                    continue
                new = [c for c in (other, *self.calls.family(other)[1]) if c not in cards]
                cards.update(new)
                todo += new
        state = self.calls.state(root) or self.calls.state(iid)
        own = {iid, *self.calls.family(iid)[1]}            # the cards that are one call now
        # ("separated" has parted them already; "never" was never in a call, so nothing was joined by it)
        outs = {c: out[1] for c in cards if (out := self.calls.taken_out(c)) and out[0] != "never"}
        cuts = {}
        for c in cards - own:
            when = [outs[x] for x in (c, *own) if x in outs]
            if when:
                cuts[f"call:{c}"] = min(when)
        stood = {f"call:{c}": (self.calls.made(c) or 0.0, at,
                               None if moved is None else frozenset(f"call:{m}" for m in moved))
                 for c, (at, moved) in sorted(left.items()) if c not in cards}
        return Scope(state, {f"call:{c}": self.calls.made(c) or 0.0 for c in sorted(cards)}, cuts, stood)

    def _link(self, iid: int) -> None:
        """The cards that are one call now are written down, so that they stay one for the answers."""
        root, family = self.calls.family(iid)
        if len(family) < 2 or not self.mdb.may_write():
            return
        made = self.calls.made(root)
        have = set(self._rows("SELECT card, card_made FROM responder_linked WHERE call = ? AND call_made = ?", (root, made)))
        new = [(c, self.calls.made(c), root, made) for c in family if c != root and (c, self.calls.made(c)) not in have]
        if not new:
            return
        try:
            with self._tx() as db:
                db.executemany("INSERT OR IGNORE INTO responder_linked (card, card_made, call, call_made) VALUES "
                               "(?, ?, ?, ?)", new)
        except FencedWrite:
            pass                                             # no longer the leader: the leader writes it

    def settle(self) -> None:
        """REQUIRED: the hub calls this whenever calls change (a card nested, merged, folded), so that the cards that are
        one call are on record before they are arranged otherwise, whether or not anyone has answered yet."""
        with self.calls.once():
            done: set[int] = set()
            for card in self.calls.linked(self.clock() - SETTLE_S):
                if card not in done:
                    self._link(card)
                    done.update(self.calls.family(card)[1])

    def _response(self, person: dict, row: dict | None, at: float, own: bool = False) -> dict | None:
        """The answer as shown, at time `at` (now; a closed call: when it closed); None: none, or expired."""
        if row is None:
            return None
        b = row["body"]
        if b["status"] == "responding" and at >= max(row["acted_at"], b["eta_at"] or 0) + RESPONDING_S:
            return None
        return {"person": person, "status": b["status"], "to": b["to"], "eta_at": b["eta_at"],
                "updated_at": row["acted_at"],
                **({"place": self._place(b["place"])} if b.get("place") else {}),
                **({"rig": b["rig"]} if b.get("rig") else {}),
                **({"by_hub": True} if self.scene and b.get("by_hub") else {}),
                **({"auto": True} if own and b.get("auto") else {})}      # (the person is told, nobody else)

    def _getting(self, person: str, place, rig, iid: int | None = None) -> dict:
        """{place?, rig?} as stored, of those we know; {} for a person who isn't asked. Never a refusal: that they are
        coming matters more. A rig that has left since the tap still counts (the tap may have waited for a signal)."""
        if self.rigs is None or not (place or rig):
            return {}
        may, only = self.rigs.asked(person)
        if not may:
            return {}
        where = next(({"id": s["id"], "name": s["name"]} for s in self._sites() if s["id"] == place), None)
        what = self.rigs.find(rig) if rig else None
        if what and only is not None and what["name"] not in only:
            # not on their list: as an id we don't know, unless their answer on this call has it (sent again)
            had = self.standing(iid).get(person) if iid is not None else None
            if not had or (had["body"].get("rig") or {}).get("id") != what["id"]:
                what = None
        return {**({"place": where} if where else {}), **({"rig": what} if what else {})}

    def _rig_choice(self, person: str, iid: int) -> dict | None:
        """What this person is asked after "to the station"; None: they aren't."""
        if self.rigs is None:
            return None
        may, only, company = self.rigs.choosing(person)
        if not may:
            return None
        sites = [{"id": s["id"], "name": s["name"]} for s in self._sites()]
        at = {s["name"]: s["id"] for s in sites}
        cards = {iid, *self.calls.family(iid)[1]}

        def options(rigs):                                   # of their driver list only, where they have one (#1393)
            got = [{**{k: v for k, v in r.items() if k != "station"}, "place_id": at.get(r["station"])} for r in rigs
                   if only is None or r["name"] in only]
            first = {code: n for n, code in enumerate(company or [])}
            # (dispatched to this call first, then their company's in their list, spares last)
            return sorted(got, key=lambda r: (not r["due"], r["spare"], first.get(r["name"], len(first))))

        return {**({} if company is None else {"from_list": True}), "places": sites,
                "rigs": options(self.rigs.available(cards)),
                **({"scene_rigs": options(self.rigs.scene(cards))} if self.scene else {})}

    def set_response(self, person: str, device: str, iid: int, body: dict, auto_answers: bool = False) -> dict:
        """PUT /api/v1/me/incidents/{id}/response -> {result, current}. auto_answers: that feature is on; without it
        `auto` and `withdrawn` are refused, so that nothing automatic is stored as given by hand."""
        self._leader()
        seq, age = _order(body)
        status, to, eta = body.get("status"), body.get("to"), body.get("eta_s")
        auto = body.get("auto", False)
        if not isinstance(auto, bool):
            raise Invalid("auto: true or false")
        if (auto or status == "withdrawn") and not auto_answers:
            raise Invalid("automatic answers are off: send only what a person did")
        if status == "withdrawn":
            if auto or any(body.get(k) not in (None, "") for k in ("to", "eta_s", "place", "rig")):
                raise Invalid("withdrawn: by hand, with no other field")
            return self._withdraw(person, device, iid, seq, age)
        if status not in ("responding", "arrived", "not_coming"):
            raise Invalid("status: responding, arrived or not_coming")
        if to not in (None, "station", "scene") or (status == "responding" and to is None) \
                or (status == "not_coming" and to is not None):
            raise Invalid("to: station or scene; required when responding, not allowed with not_coming")
        if eta is not None and status != "responding":
            raise Invalid("eta_s: only while responding")
        if eta is not None:
            eta = _int(eta, "eta_s", 0, ETA_MAX_S)
        getting = {k: body[k] for k in ("place", "rig") if body.get(k) not in (None, "")}
        if not all(isinstance(v, str) for v in getting.values()):
            raise Invalid("place, rig: an id")
        with_rig = self.scene and to == "scene" and set(getting) == {"rig"}      # "Responding with the rig"
        if getting and (status != "responding" or to != "station" and not with_rig):
            raise Invalid("place, rig: only while responding to the station")
        digest = _digest({"status": status, "to": to, "eta_s": eta, **getting, **({"auto": True} if auto else {})})
        who = self._person(person)[person]
        getting = self._getting(person, getting.get("place"), getting.get("rig"), iid)
        self._link(iid)
        scope = self._call(iid)
        call, now = scope.call, self.clock()
        acted = now - age

        def check():
            if not call.open:
                raise CallClosed("the call is closed")

        def make(cur):
            goes, has = to, getting
            if goes is None and status == "arrived" and cur is not None:
                goes = cur["body"]["to"]                      # where they were responding to
            if goes == "station" and status == "arrived" and cur is not None and cur["body"]["to"] == "station":
                has = {k: cur["body"][k] for k in ("place", "rig") if cur["body"].get(k)}      # ... and for what
            if self.scene and goes == "scene" and status == "arrived" and cur is not None \
                    and cur["body"]["to"] == "scene" and cur["body"].get("rig"):
                has = {"rig": cur["body"]["rig"]}                                              # ... and in what
            return {"status": status, "to": goes, "eta_at": None if eta is None else acted + eta, **has,
                    **({"auto": True} if auto else {})}

        # read ahead of the transaction: it takes the CAD's lock, and whoever holds that one may be waiting for this
        no_auto = {aged: self.calls.no_automation(iid, now, aged=aged) for aged in (True, False)} if auto else {}

        with self._tx() as db:
            def current():
                return self._current(db, person, scope.since, call.closed_at, scope.cuts, scope.stood)

            def allowed():
                check()
                if not auto:
                    return
                # (arriving, after an automation said they were coming: the age was for that first answer)
                cur = current() if status == "arrived" else None
                if why := no_auto[not (cur and cur["body"].get("auto"))]:
                    raise AutoRefused(f"no automatic answer for this call: {why}")

            result = self._change(db, person, device, f"call:{iid}", current, scope.since[f"call:{iid}"], seq, digest,
                                  acted, now, status == "not_coming", make, allowed, auto,
                                  lambda: self._withdrawn(db, person, scope.since, scope.cuts))
            cur = current()
        self._changed()
        return {"result": result, "current": self._response(who, cur, call.closed_at or now, auto_answers),
                "last_seq": self._last_seq(person, device)}

    def _withdraw(self, person: str, device: str, iid: int, seq: int, age: float) -> dict:
        """Takes back the person's automatic answers to a call, the one still on its way too. Never over an answer by
        hand, and never refused for its seq."""
        who = self._person(person)[person]
        self._link(iid)
        scope = self._call(iid)
        call, now = scope.call, self.clock()
        thing = f"withdrawn:{iid}"
        with self._tx() as db:
            def current():
                return self._current(db, person, scope.since, call.closed_at, scope.cuts, scope.stood)

            retry = db.execute("SELECT applied FROM responder_changes WHERE person = ? AND device = ? AND thing = ? AND "
                               "received_at >= ? AND seq = ?",
                               (person, device, thing, scope.since[f"call:{iid}"], seq)).fetchone()
            if not retry and not call.open:
                raise CallClosed("the call is closed")
            cur = current()
            if cur is not None and not cur["body"].get("auto") or retry and not retry[0]:
                result = "superseded"                        # given by hand
            elif retry:
                result = "unchanged"
            else:
                result = "applied"
            if not retry:
                applied = result == "applied"
                db.execute("INSERT INTO responder_changes (person, device, thing, seq, digest, acted_at, received_at, "
                           "applied, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, '{}')",
                           (person, device, thing, seq, _digest({"status": "withdrawn"}), now - age, now, int(applied)))
                if applied:
                    # only what counts on this call: never a card parted from it (`stood`), and of one taken out
                    # since, only what was tapped before that
                    for t in scope.since:
                        db.execute("UPDATE responder_changes SET applied = 0 WHERE person = ? AND thing = ? AND "
                                   "acted_at <= ? AND json_extract(body, '$.auto') IS NOT NULL",
                                   (person, t, scope.cuts.get(t, math.inf)))
                cur = current()
        self._changed()
        return {"result": result, "current": self._response(who, cur, call.closed_at or now, True),
                "last_seq": self._last_seq(person, device)}

    # -- answers the hub writes: the person was in a rig that went to another call (#1401) --------------------------

    def _hub_row(self, db, person: str, iid: int, body: dict) -> None:
        now = self.clock()
        seq = db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM responder_changes WHERE person = ? AND device = ?",
                         (person, HUB)).fetchone()[0]
        db.execute("INSERT INTO responder_changes (person, device, thing, seq, digest, acted_at, received_at, applied, "
                   "body) VALUES (?, ?, ?, ?, '', ?, ?, 1, ?)",
                   (person, HUB, f"call:{iid}", seq, now, now, json.dumps(body)))

    def hub_answer(self, person: str, iid: int, rig: dict) -> None:
        """Responding to the scene with this rig, unless they have answered this call by hand."""
        self._leader()
        self._link(iid)
        scope = self._call(iid)
        if not scope.call.open:
            return
        with self._tx() as db:
            cur = self._current(db, person, scope.since, None, scope.cuts, scope.stood)
            if cur is not None and not cur["body"].get("by_hub") and not cur["body"].get("auto"):
                return
            self._hub_row(db, person, iid, {"status": "responding", "to": "scene", "eta_at": None, "rig": rig,
                                            "by_hub": True})
        self._changed()

    def hub_leave(self, person: str, iid: int, rig: str, arrived: bool, only_hub: bool = False) -> None:
        """The answer with this rig on a call they are not going to any more: "arrived" where they got there, else
        not listed. A closed call, another answer, and with only_hub one of their own, are left as they are."""
        self._leader()
        if self.calls.state(iid) is None:
            return
        scope = self._call(iid)
        if not scope.call.open:
            return
        with self._tx() as db:
            cur = self._current(db, person, scope.since, None, scope.cuts, scope.stood)
            body = cur["body"] if cur else {}
            if str((body.get("rig") or {}).get("id")) != rig or body["status"] == "arrived" \
                    or only_hub and not body.get("by_hub"):
                return
            if arrived:
                self._hub_row(db, person, iid, {**body, "status": "arrived", "eta_at": None, "by_hub": True})
            else:
                for thing in scope.since:
                    db.execute("UPDATE responder_changes SET applied = 0 WHERE person = ? AND thing = ?",
                               (person, thing))
        if not arrived:
            self._moves += 1                  # (no row is added: version() has to move all the same)
        self._changed()

    def answered(self) -> bool:
        """Has anyone ever answered a call here."""
        return bool(self._rows("SELECT 1 FROM responder_changes WHERE thing LIKE 'call:%' LIMIT 1"))

    def shown(self, iid: int, people: dict) -> tuple[bool, list[dict], dict]:
        """(the call is open, who has answered, {qual_counts} where there are any) as GET lists them. people:
        people.active(), read once for the whole look. Reads only, unlike responders()."""
        call, items, _counts = self._answers(iid, people)
        return call.open, items, self._qual_counts(people, items)

    def responders(self, iid: int, me: str, device: str, auto_answers: bool = False) -> dict:
        """GET /api/v1/incidents/{id}/responders, without server_time and rev."""
        people = self.people.active()
        self._link(iid)
        call, items, counts = self._answers(iid, people)
        choice = self._rig_choice(me, iid) if call.open else None
        mine = next((x for x in items if x["person"]["id"] == me), None)
        if mine is not None and auto_answers and self._mine_is_auto(iid, me):
            mine = {**mine, "auto": True}                    # (a copy: `items` never says it)
        return {"incident_id": str(iid), "open": call.open, "items": items, "counts": counts, "mine": mine,
                **self._qual_counts(people, items),
                **({"rig_choice": choice} if choice is not None else {}),
                "last_seq": self._last_seq(me, device)}

    def _mine_is_auto(self, iid: int, me: str) -> bool:
        scope = self._call(iid)
        with self.mdb._lock:
            row = self._current(self.mdb.db, me, scope.since, scope.call.closed_at, scope.cuts, scope.stood)
        return row is not None and bool(row["body"].get("auto"))

    def _qual_counts(self, people: dict, items: list[dict]) -> dict:
        """{qual_counts} (#1273): of those coming, how many have each qualification some active member has, and how many
        of those are going to the station; {} with profiles off or nobody qualified."""
        held = {q["id"] for p in people.values() for q in p.get("quals", ())}
        quals = [q for q in (self.people.quals() if held else []) if q["id"] in held]
        if not quals:
            return {}
        coming = [(x["to"], {q["id"] for q in x["person"].get("quals", ())}) for x in items
                  if x["status"] in ("responding", "arrived")]
        return {"qual_counts": [{"id": q["id"], "short": q["short"], "name": q["name"],
                                 "coming": sum(q["id"] in has for _, has in coming),
                                 "to_station": sum(q["id"] in has and to == "station" for to, has in coming)}
                                for q in quals]}

    def _answers(self, iid: int, people: dict) -> tuple[Call, list[dict], dict]:
        """(the call, the answers as shown, their counts). Reads only."""
        scope = self._call(iid)
        call = scope.call
        at = call.closed_at or self.clock()
        things = [*scope.since, *scope.stood]
        marks = ",".join("?" * len(things))
        ids = [r[0] for r in self._rows(f"SELECT DISTINCT person FROM responder_changes WHERE applied = 1 AND thing IN "
                                        f"({marks})", things)]
        items = []
        if ids:
            with self.mdb._lock:
                rows = {p: self._current(self.mdb.db, p, scope.since, call.closed_at, scope.cuts, scope.stood)
                        for p in ids if p in people}
            items = [x for p, row in rows.items() if (x := self._response(people[p], row, at))]
        items.sort(key=lambda x: (x["updated_at"], x["person"]["id"]))
        counts = {"to_station": 0, "to_scene": 0, "arrived": 0, "not_coming": 0}
        for x in items:
            counts[f"to_{x['to']}" if x["status"] == "responding" else x["status"]] += 1
        return call, items, counts

    # -- acknowledging a notice (#1349): a thing of its own ("ack:<id>"), never among the answers ----------------

    @staticmethod
    def _ack_things(scope: Scope) -> dict[str, float]:
        """{thing: the incident's created_at} of the cards read as one call, as the answers are."""
        return {f"ack:{t[5:]}": made for t, made in scope.since.items()}

    @staticmethod
    def _ack_cuts(scope: Scope) -> dict[str, float]:
        """{thing: only taps by then count here}: Scope.cuts, for the acknowledgements."""
        return {f"ack:{t[5:]}": at for t, at in scope.cuts.items()}

    def acknowledge(self, person: str, device: str, iid: int, body: dict, notice: bool) -> dict:
        """PUT /api/v1/me/incidents/{id}/acknowledgement. The first tap stands. notice: the event is one now."""
        self._leader()
        seq, age = _order(body)
        self._person(person)
        self._link(iid)
        scope = self._call(iid)
        now = self.clock()
        things, thing, cuts = self._ack_things(scope), f"ack:{iid}", self._ack_cuts(scope)
        with self._tx() as db:
            marks = ",".join("?" * len(things))
            had = [r for r in db.execute(f"SELECT acted_at, received_at, thing, device, seq FROM responder_changes "
                                         f"WHERE person = ? AND thing IN ({marks})", (person, *things))
                   if r[1] >= things[r[2]] and not (r[2] in cuts and r[0] > cuts[r[2]])]
            retry = any((r[2], r[3], r[4]) == (thing, device, seq) for r in had)
            if not had:
                if not scope.call.open:
                    raise CallClosed("the event is closed")
                if not notice:
                    raise NotNotice("not a notice now")
            if not retry:
                db.execute("INSERT INTO responder_changes (person, device, thing, seq, digest, acted_at, received_at, "
                           "applied, body) VALUES (?, ?, ?, ?, '', ?, ?, ?, '{}')",
                           (person, device, thing, seq, now - age, now, int(not had)))
        at = min([r[0] for r in had] + ([] if retry else [now - age]))
        if not retry:
            self.ack_rev += 1
            self._changed()
        return {"incident_id": str(iid), "result": "unchanged" if had else "applied", "at": at,
                "last_seq": self._last_seq(person, device)}

    def acknowledged(self, iids: list[int]) -> dict[int, list[dict]]:
        """{incident: [{person, at}], earliest first} of those of `iids` somebody active has acknowledged. Reads only."""
        if not iids or not self._rows("SELECT 1 FROM responder_changes WHERE thing >= 'ack:' AND thing < 'ack;' LIMIT 1"):
            return {}
        cards: dict[int, tuple[dict[str, float], dict[str, float]]] = {}
        with self.calls.once():
            for iid in iids:
                try:
                    scope = self._scope(iid)
                    cards[iid] = self._ack_things(scope), self._ack_cuts(scope)
                except NoSuchCall:
                    continue
        rows = self._rows("SELECT person, acted_at, received_at, thing FROM responder_changes WHERE thing IN "
                          "(SELECT value FROM json_each(?))", (json.dumps(sorted({t for things, _ in cards.values() for t in things})),))
        if not rows:
            return {}
        people, out = self.people.active(), {}
        for iid, (things, cuts) in cards.items():
            first: dict[str, float] = {}
            for person, acted, received, thing in rows:
                if (thing in things and received >= things[thing] and person in people
                        and not (thing in cuts and acted > cuts[thing])):
                    first[person] = min(acted, first.get(person, acted))
            if first:
                out[iid] = [{"person": people[p], "at": at} for p, at in sorted(first.items(), key=lambda x: (x[1], x[0]))]
        return out

    # -- for a screen nobody is "me" on (the web console) ----------------------------------------------------------

    def standing(self, iid: int) -> dict[str, dict]:
        """person -> their answer that counts on this call, with the phone that gave it: {device, acted_at, body}."""
        scope = self._call(iid)
        things = [*scope.since, *scope.stood]
        marks = ",".join("?" * len(things))
        ids = [r[0] for r in self._rows(f"SELECT DISTINCT person FROM responder_changes WHERE applied = 1 AND thing IN "
                                        f"({marks})", things)]
        if not ids:
            return {}
        with self.mdb._lock:
            rows = {p: self._current(self.mdb.db, p, scope.since, scope.call.closed_at, scope.cuts, scope.stood)
                    for p in ids}
        return {p: r for p, r in rows.items() if r is not None}

    def version(self) -> int:
        """Moves with every change to an answer or to duty, automatic duty's too (none of them moves the CAD's rev)."""
        rows = self._rows("SELECT MAX(id) FROM responder_changes")
        return ((rows[0][0] if rows else None) or 0) + self._moves

    def glance(self, iids: list[int]) -> dict[int, dict]:
        """{call: {items, counts}} of those calls that have an answer to show. Reads only: nothing is linked (settle()
        does that) and nobody's rig choice or seq is looked up."""
        if not self._rows("SELECT 1 FROM responder_changes WHERE applied = 1 AND thing >= 'call:' AND thing < 'call;' "
                          "LIMIT 1"):
            return {}                                     # nobody has ever answered: the CAD isn't read at all
        people, out = self.people.active(), {}
        with self.calls.once():
            for iid in iids:
                try:
                    _call, items, counts = self._answers(iid, people)
                except NoSuchCall:
                    continue
                if items:
                    out[iid] = {"items": items, "counts": counts}
        return out

    # -- duty -----------------------------------------------------------------------------------------------------

    def _sites(self) -> list[dict]:
        """The firehouses duty can be at, in the file's order: those with an id of their own."""
        return [{"id": f["id"], "name": f["name"], "lat": f["ll"][1], "lon": f["ll"][0]} for f in self.places()
                if f.get("id")]

    def _place(self, stored: dict | None) -> dict | None:
        """A stored place as shown: today's name for its id; one since taken off the list keeps the name it had."""
        if stored is None:
            return None
        now = next((s["name"] for s in self._sites() if s["id"] == stored["id"]), None)
        return {"id": stored["id"], "name": now or stored["name"]}

    def house_of(self, person: str) -> str | None:
        """The firehouse their phone's own report has them at now (never anything typed); None: not said. From the copy
        in memory alone: this is asked under locks the CAD takes, so never a read of the store."""
        kept = self._cache
        if self.blob is None or kept is None:
            return None
        value = self._value(self._sharing(person), kept[0]["people"].get(person))
        return value.get("house") if value else None

    def _beside_of(self, person: str) -> dict | None:
        """The firehouse kept beside their own duty (_step), as _auto_of has theirs."""
        return self._auto_of(person, "beside")

    def _auto_of(self, person: str, kind: str = "auto") -> dict | None:
        """Their automatic duty as of now, from the copy in memory (no store call). It stands only while automatic duty
        is on, under the same yes to sharing, and until they say anything of their duty themselves."""
        if not self.auto() or self._cache is None:
            return None
        record = self._cache[0][kind].get(person)
        if record is None or _ends(record) <= self.clock():
            return None
        consent, hand = self._sharing(person), self._hand(person)
        if not consent or consent["sharing"] != "on" or consent["gen"] != record["gen"] \
                or not self.live(consent["device"], self._heard(person, record)) \
                or kind == "auto" and (hand["id"] if hand else 0) != record["hand"]:
            return None
        return record

    def _heard(self, person: str, record: dict) -> float:
        """When their phone last said anything, for a record of this switch-on."""
        entry = self._cache[0]["people"].get(person) if self._cache is not None else None
        return entry["at"] if entry and entry["gen"] == record["gen"] else record["there"]

    def _duty(self, row: dict | None, record: dict | None = None) -> dict:
        """The person's own duty; record: their automatic one, which stands over the last thing they said."""
        if record is not None:
            return {"on": True, "since": record["since"], "until": None if record["left"] is None else record["until"],
                    "updated_at": record["changed"],
                    "place": self._place(record["place"]), "auto": True}
        if row is None:
            return {"on": False, "since": None, "until": None, "updated_at": None, "place": None}
        b = row["body"]
        on = b["on"] and b["until"] > self.clock()
        return {"on": on, "since": b["since"] if on else None, "until": b["until"] if on else None,
                "updated_at": row["acted_at"], "place": self._place(b.get("place")) if on else None}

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
        # where: left out (the place stays), "" or null (not at a firehouse), else an id; off ignores it, so that a
        # stand-down is never refused for it
        said, place = on and "place" in body, body.get("place") if on else None
        if place is not None and not isinstance(place, str):
            raise Invalid("place: a firehouse's id, or null")
        place = place or None
        self._person(person)
        now = self.clock()
        acted = now - age

        def check():
            if until is not None and not acted < until <= acted + DUTY_MAX_S:
                raise Invalid("until: after the tap, and at most 7 days after it")

        record = self._auto_of(person)                    # (not under the database's lock)

        def make(cur):
            if not on:
                return {"on": False, "since": None, "until": None, "place": None}
            was = cur["body"] if cur else None
            running = bool(was and was["on"] and was["until"] > acted)
            ends = until
            if ends is None:                                  # only the place changed: the duty runs as it did
                # (an automatic one may be on its way out: made their own, it runs as any other)
                ends = was["until"] if said and running and record is None else acted + DUTY_S
            where = was.get("place") if running else None
            since = was["since"] if running else acted
            if record is not None:
                where, since = record["place"], record["since"]
            if said:                                          # (an id we don't know: no place, the duty stands)
                where = next(({"id": s["id"], "name": s["name"]} for s in self._sites() if s["id"] == place), None)
            return {"on": True, "since": since, "until": ends, "place": where}

        with self._tx() as db:
            def current():
                return self._current(db, person, {"duty": 0.0})

            asked = {"on": on, "until": until, **({"place": place} if said else {})}
            result = self._change(db, person, device, "duty", current, 0.0, seq, _digest(asked), acted, now, not on,
                                  make, check)
            cur = current()
        self._changed()
        return {"result": result, "current": self._duty(cur, self._auto_of(person)), "last_seq": self._last_seq(person, device)}

    def end_duty(self, person: str, by: str) -> None:
        """Somebody allowed to (a dispatcher or an admin, checked by who calls this) takes this person off duty: what
        their own "Off duty" does. Stored under the console, so no phone's count moves: a tap the phone made before this
        and has yet to send does not undo it, and the next one counts. Nobody on duty: nothing is written. by: who, kept
        with it."""
        self._leader()
        self._person(person)
        if self.blob is not None:
            self._state()                  # (also before the first look after a restart; unreadable: says so)
        items, _ = self.on_duty()
        if not any(x["person"]["id"] == person for x in items):
            return
        now = self.clock()
        if self.blob is not None:
            said = self._value(self._sharing(person), self._state()["people"].get(person))
            if said is not None and now - said["at"] > SILENT_S:
                # a dead phone's "in the area" would go on counting (a chief's car manned): until it speaks again.
                # (first: should the write fail, the next try finds them still on duty)
                def quiet(state):
                    if state["people"].get(person, {}).get("at") == said["at"]:
                        del state["people"][person]
                self._save(quiet)
        body = {"on": False, "since": None, "until": None, "place": None, "by": by}
        with self._tx() as db:
            db.execute("INSERT INTO responder_changes (person, device, thing, seq, digest, acted_at, received_at, applied, "
                       "body) VALUES (?, 'console', 'duty', ?, '', ?, ?, 1, ?)",
                       (person, time.time_ns() // 1000, now, now, json.dumps(body)))
        self._changed()

    def duty(self, me: str, device: str) -> dict:
        """GET /api/v1/duty, without server_time and rev: on duty now, longest first."""
        items, all_ = self.on_duty()
        return {"items": items, "mine": self._duty(all_.get(me), self._auto_of(me)), "places": self._sites(),
                "last_seq": self._last_seq(me, device)}

    def on_duty(self) -> tuple[list[dict], dict]:
        """(who is on duty now, longest first; everyone's newest duty row). An automatic duty is listed with no end:
        when it ends would tell others when the person left. It has "heard_at", when their phone was last heard: nothing
        else would tell others that it has been silent for days."""
        people = self.people.active()
        rows = self._rows("SELECT person, acted_at, body FROM responder_changes WHERE id IN (SELECT MAX(id) FROM "
                          "responder_changes WHERE thing = 'duty' AND applied = 1 GROUP BY person)")
        all_ = {p: {"acted_at": at, "body": json.loads(b)} for p, at, b in rows}
        items = []
        automatic = self._cache[0]["auto"] if self._cache is not None else {}
        for p in {*all_, *automatic}:
            record = self._auto_of(p)
            d = self._duty(all_.get(p), record)
            heard = {}
            if record is not None:
                d["until"] = None
                if record["left"] is None:           # (held after leaving: it would tell others when they left)
                    heard = {"heard_at": self._heard(p, record)}
            if d["on"] and p in people:
                items.append({"person": people[p], "since": d["since"], "until": d["until"], "place": d["place"], **heard})
        items.sort(key=lambda x: (x["since"], x["person"]["id"]))
        return items, all_

    # -- in the area ----------------------------------------------------------------------------------------------

    def _read(self) -> tuple[dict, str | None]:
        """The area object now: {n, people: {person: {inside, at, device, gen, seq, house, house_since, house_at}},
        auto: {person: {gen, hand, since, arrived, place, left, there, until, changed}}, beside: the same} and its tag.
        house: the firehouse's id, "" at none, absent: not said; house_at: when the phone last said it. auto: each running
        automatic duty as it is now, never what it was; there: the last word that they are at it. beside: the same for
        someone whose duty by hand says no firehouse; the manned rigs alone read it (counted_duty). n: counts the
        writes."""
        if self.blob is None:
            raise Unavailable("in the area is not set up on this hub")
        try:
            data, tag = self.blob.get()
            stored = json.loads(data) if data else {}
            return {"n": stored.get("n", 0), "people": stored.get("people", {}), "auto": stored.get("auto", {}),
                    "beside": stored.get("beside", {})}, tag
        except Exception as e:  # noqa: BLE001 - whatever the store raised: never the values in the message
            raise Unavailable(f"the area could not be read ({type(e).__name__})") from None

    def _keep(self, state: dict, tag: str | None) -> None:
        with self._cache_lock:
            if self._cache is None or state["n"] >= self._cache[0]["n"]:     # (not over a later write's)
                self._cache = (state, tag, self.clock())

    def _state(self) -> dict:
        """The object as last seen, read again after BLOB_RELOAD_S. Not to be changed."""
        kept = self._cache
        if kept is None or self.clock() - kept[2] >= BLOB_RELOAD_S:
            self._keep(*self._read())
        return self._cache[0]

    def _save(self, edit: Callable[[dict], None], request: bool = True) -> None:
        """edit(state) applied and written by compare-and-swap; ended duties go with every write."""
        self._leader()
        if request and not self._writers.acquire(timeout=PLACE_WAIT_S):
            raise Busy("the area is busy: try again")
        try:
            if not self._write_lock.acquire(timeout=WRITE_WAIT_S):
                raise Busy("the area is busy: try again")
            try:
                moved = self._swap(edit)
            finally:
                self._write_lock.release()
        finally:
            if request:
                self._writers.release()
        if moved:
            self._moves += 1
            self._changed()

    def _swap(self, edit: Callable[[dict], None]) -> bool:
        """(write lock held) -> did an automatic duty change. The tries are for a writer elsewhere (the other task of a
        deploy)."""
        for _ in range(BLOB_TRIES):
            old, tag = self._read()                 # never the copy: it can lack what must now go
            now = self.clock()
            new = {"n": old["n"], "people": dict(old["people"]),
                   **{k: {p: r for p, r in old[k].items() if _kept(r) > now} for k in ("auto", "beside")}}
            edit(new)
            if new == old:
                self._keep(old, tag)
                return False
            new["n"] += 1
            try:
                tag = self.blob.put(json.dumps({"v": 1, **new}, sort_keys=True).encode(), tag)
            except BlobChanged:
                continue
            except Exception as e:  # noqa: BLE001
                raise Unavailable(f"the area could not be written ({type(e).__name__})") from None
            self._keep(new, tag)
            return any(_but_times(new[k]) != _but_times(old[k]) for k in ("auto", "beside"))
        raise Unavailable("the area is being written elsewhere: try again")

    def _sharing(self, person: str) -> dict | None:
        r = self._rows("SELECT sharing, device, acted_at, gen FROM responder_sharing WHERE person = ?", (person,))
        return dict(zip(("sharing", "device", "acted_at", "gen"), r[0])) if r else None

    def _value(self, consent: dict | None, entry: dict | None) -> dict | None:
        """The stored in / out, when it counts: sharing on, this switch-on, this phone, still signed in (self.live). It
        does not expire."""
        if consent and consent["sharing"] == "on" and entry and entry["gen"] == consent["gen"] \
                and entry["device"] == consent["device"] and self.live(entry["device"], entry["at"]):
            return entry
        return None

    def _away(self, consent: dict | None, entry: dict) -> bool:
        """It would count, but its app is gone for now (self.live): kept as it is."""
        return bool(consent and consent["sharing"] == "on" and entry["gen"] == consent["gen"]
                    and entry["device"] == consent["device"] and self.live(entry["device"], entry["at"]) is None)

    def _mine(self, person: str, device: str) -> dict:
        c = self._sharing(person)
        v = None
        if c and c["sharing"] == "on":
            v = self._value(c, self._state()["people"].get(person))
        return {"sharing": c["sharing"] if c else "off", "this_device": bool(c) and c["device"] == device,
                "inside": v["inside"] if v else None, "reported_at": v["at"] if v else None,
                "expires_at": None, "updated_at": c["acted_at"] if c else None}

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
        listed = self._listed()
        now = self.clock()
        acted = now - age
        with self._tx() as db:
            cur = db.execute("SELECT sharing, device, acted_at, changed_by, gen FROM responder_sharing WHERE person = ?",
                             (person,)).fetchone()
            mark = db.execute("SELECT seq, digest, acted_at FROM responder_sharing_seq WHERE person = ? AND device = ?",
                              (person, device)).fetchone()
            restarted = bool(mark) and sharing != "on" and seq <= mark[0] and acted > mark[2] + RESTART_S
            if mark and seq == mark[0] and digest != mark[1] and not restarted:
                raise SeqReused("this seq was used for something else")
            gen = None
            if mark and seq <= mark[0] and not restarted:
                result = "unchanged" if seq == mark[0] and cur and cur[0] == sharing else "superseded"
            else:
                db.execute("INSERT OR REPLACE INTO responder_sharing_seq (person, device, seq, digest, acted_at) VALUES "
                           "(?, ?, ?, ?, ?)", (person, device, seq, digest, acted))
                if cur and cur[3] != device and cur[2] > acted:       # another phone's later tap
                    result = "superseded"
                else:
                    result = "applied"
                    phone = device if sharing == "on" or cur is None else cur[1]
                    # on while already on, from the same phone: the same switch-on, its value still counts
                    same = bool(cur) and sharing == "on" and cur[0] == "on" and cur[1] == device
                    gen = None if same else secrets.token_hex(8)
                    db.execute("INSERT OR REPLACE INTO responder_sharing (person, sharing, device, acted_at, gen, "
                               "changed_by) VALUES (?, ?, ?, ?, ?, ?)",
                               (person, sharing, phone, acted, cur[4] if same else gen, device))
        def forget(state):
            for kind in ("people", "auto", "beside"):
                state[kind].pop(person, None)

        if self._sharing(person) and self._sharing(person)["sharing"] != "on":
            self._moves += 1                             # (an automatic duty under the old yes no longer stands)
            self._changed()
            self._save(forget)
        elif gen is not None:
            try:
                self._save(forget)                       # the old switch-on's: not this one's
            except Unavailable:
                pass                                     # (its gen no longer matches: never shown)
        self._area_changed(listed)
        return {"result": result, "current": self._mine(person, device), "last_seq": self._area_seq(person, device)}

    def _area_seq(self, person: str, device: str) -> int | None:
        """_last_seq, and the reports' (kept with the value, not in the database)."""
        v = self._state()["people"].get(person) if self.blob is not None else None
        seqs = [self._last_seq(person, device), v["seq"] if v and v["device"] == device else None]
        return max((x for x in seqs if x is not None), default=None)

    def report_area(self, person: str, device: str, body: dict) -> dict:
        """PUT /api/v1/me/area -> {result, current}. In or out, which firehouse, and nothing else: any other field is
        refused unread."""
        self._leader()
        keys = set(body) if isinstance(body, dict) else set()
        if keys - {"at", "for_s"} != {"inside", "seq", "age_s"} or ("at" in keys) != ("for_s" in keys):
            raise Invalid("inside, seq and age_s, and at with for_s, only")
        seq, age = _order(body)
        inside = body["inside"]
        if not isinstance(inside, bool):
            raise Invalid("inside: true or false")
        at = for_s = None
        if "at" in body:
            at, for_s = body["at"], _number(body["for_s"], "for_s")
            if not isinstance(at, str) or len(at) > 64 or not 0 <= for_s <= FOR_MAX_S:
                raise Invalid(f"at: a firehouse's id or empty; for_s: 0 to {FOR_MAX_S:.0f}")
        self._person(person)
        consent = self._sharing(person)
        if consent is None or consent["sharing"] != "on":
            raise AreaOff("sharing is off or paused")
        if consent["device"] != device:
            raise OtherDevice("another of your phones reports")
        house = None if at is None else at if inside and any(s["id"] == at for s in self._sites()) else ""
        listed = self._listed()
        out = {"result": "applied"}

        def edit(state):
            out["result"] = "applied"
            values = state["people"]
            old = values.get(person)
            old = old if old and old["gen"] == consent["gen"] else None
            if old:
                restarted = not inside and seq <= old["seq"] and self.clock() - age > old["at"] + RESTART_S
                if old["seq"] == seq and not restarted:
                    if old["inside"] != inside or (house is not None and old.get("house") != house):
                        raise SeqReused("this seq was used for something else")
                    out["result"] = "unchanged"
                    return
                if old["seq"] > seq and not restarted:
                    out["result"] = "superseded"
                    return
            if inside and age >= AREA_S:          # (an "out" counts however late: it must not be lost)
                out["result"] = "superseded"
                return
            entry = {"inside": inside, "at": self.clock() - age, "device": device, "gen": consent["gen"], "seq": seq}
            if house is not None:
                since = self.clock() - for_s
                if old and old.get("house") == house and abs(old["house_since"] - since) <= SAME_S:
                    since = old["house_since"]
                entry.update(house=house, house_since=since, house_at=entry["at"])
            elif not inside:                                 # out of the area: at no firehouse either
                gone = old and old.get("house") == ""
                entry.update(house="", house_since=old["house_since"] if gone else entry["at"], house_at=entry["at"])
            elif old and "house" in old and not old.get("stale"):                     # says nothing of firehouses: what was said stands
                entry.update(house=old["house"], house_since=old["house_since"],
                             house_at=old.get("house_at", old["at"]))
            values[person] = entry
            if self.auto():
                self._step(state, person, self._calls())

        self._save(edit)
        self._area_changed(listed)
        return {"result": out["result"], "current": self._mine(person, device),
                "last_seq": self._area_seq(person, device)}

    def area(self, me: str, device: str) -> dict:
        """GET /api/v1/area, without server_time and rev: who is in, my own sharing, what to watch. When someone was
        found is told to that person only."""
        people = self.people.active()
        items = []
        state = self._state()
        for p, entry in state["people"].items():
            v = self._value(self._sharing(p), entry)
            if v and v["inside"] and p in people:
                own = {"reported_at": v["at"]} if p == me else {}
                held = any(r is not None and r["left"] is not None for r in (self._auto_of(p), self._beside_of(p)))
                items.append({"person": people[p], **({} if held else {"heard_at": v["at"]}), **own})
        items.sort(key=lambda x: x["person"]["id"])
        return {"items": items, "mine": self._mine(me, device), "boundary": None, "regions": self.regions(),
                "last_seq": self._area_seq(me, device)}

    def area_stamp(self) -> tuple:
        """Moves when who is listed as in the area may have."""
        return (self._area_moves,
                tuple(self._rows("SELECT person, sharing, device, gen FROM responder_sharing")))

    def in_area_off_duty(self) -> list[dict]:
        """The people in the area who are not on duty, in the area list's order, each with "heard_at". From the copy in
        memory alone, which the leader's reconcile() reads again every few seconds."""
        inside = self._listed()
        if not inside:
            return []
        on = {x["person"]["id"] for x in self.on_duty()[0]}
        people = self.people.active()
        reported = self._cache[0]["people"]
        return [{**people[p], "heard_at": reported[p]["at"]} for p in sorted(inside - on) if p in people and p in reported]

    def _houses(self) -> list[dict]:
        return [{"id": s["id"], "kind": "firehouse", "lat": s["lat"], "lon": s["lon"], "radius_m": FIREHOUSE_M}
                for s in self._sites()[:REGIONS]] if self.auto() else []

    def regions(self) -> list[dict]:
        """The circles a phone watches: each firehouse (where the hub does automatic duty), then the area's, as
        work_out_circles() last made them."""
        houses = self._houses()
        return houses + self._circles[1][:REGIONS - len(houses)]

    def work_out_circles(self) -> None:
        """The district of the first firehouse covered with what is left of iOS's 20. Takes a second or two, so it is
        done in the background, again only when the shapes or the firehouses change."""
        sites, shapes, room = self._sites(), self.district(), REGIONS - len(self._houses())
        made_from = [shapes, sites[:1], room]
        if self._circles[0] == made_from:
            return
        home = area_circles.around(shapes, sites[0]["lon"], sites[0]["lat"]) if sites else None
        self._circles = (made_from, [{"id": f"area-{i}", "kind": "area", "lat": lat, "lon": lon, "radius_m": r}
                                     for i, (lat, lon, r) in enumerate(area_circles.cover(home, room) if home else [], 1)])

    def _listed(self) -> frozenset | None:
        """Who is in, as far as the copy in memory knows, to tell whether that changed."""
        if self._cache is None:
            return None
        return frozenset(p for p, e in self._cache[0]["people"].items()
                         if (v := self._value(self._sharing(p), e)) and v["inside"])

    def _area_changed(self, before: frozenset | None) -> None:
        now = self._listed()
        was, self._announced = self._announced if self._announced is not None else before, now
        if was is None or now != was:
            self._area_moves += 1
            if self.on_area is not None:
                try:
                    self.on_area()
                except Exception:  # noqa: BLE001
                    pass

    # -- automatic duty (#1275, docs/mobile-api.md section 10.3) --------------------------------------------------

    def _calls(self) -> Callable[[float], list]:
        """department(), each time asked for once."""
        return functools.cache(self.department)

    def _leave_end(self, left: float, calls, person: str) -> tuple[float, float]:
        """(when the duty of someone who left then ends; when it would with no word of their rig). LEAVE_S after, or
        AFTER_CALL_S after the close of a department call open in that time, never more than HOLD_S after leaving. A card
        still waiting to be accepted holds until AFTER_CALL_S after it was made and no longer, so that a forgotten one
        ends by itself. Their rig for a call back at its firehouse ends that call's hold, and that of a card that was
        waiting when it returned, LEAVE_S after the return: the time their phone has to say they are there."""
        rows = calls(left)

        def returned(made: float) -> float | None:
            backs = [self._rig_back(person, i) for m, _, waiting, i in rows if not waiting]
            return max((b for b in backs if b is not None and b >= made), default=None)

        def until(rigs: bool) -> float:
            end, cap = left + LEAVE_S, left + HOLD_S
            more = True
            while more:
                more = False
                for made, closed, waiting, iid in rows:
                    over = made + AFTER_CALL_S if waiting else closed
                    if not (made < end and (over is None or over > left)):
                        continue
                    held = cap if over is None else min(cap, over if waiting else over + AFTER_CALL_S)
                    if rigs and held > end:
                        back = returned(made) if waiting else self._rig_back(person, iid)
                        if back is not None:
                            held = min(held, max(back, left) + LEAVE_S)
                    if held > end:
                        end, more = held, True
            return end

        held = until(False)
        return (until(True) if held > left + LEAVE_S else held), held

    def _rig_back(self, person: str, iid: int) -> float | None:
        """When the rig they were on for this call was back: the one their answer names, else the one their account is
        tied to. None also for "not coming", and for "to the scene" with no rig named (their own car)."""
        try:
            answer = self.standing(iid).get(person)
        except NoSuchCall:
            return None
        body = answer["body"] if answer else {}
        rig = (body.get("rig") or {}).get("id")
        if body.get("status") == "not_coming" or body.get("to") == "scene" and not rig:
            return None
        cards = [int(t[5:]) for t in self._call(iid).since]
        said_no = self._rows(f"SELECT unit FROM responder_follow_no WHERE person = ? AND incident IN "       # "Not in the rig"
                             f"({','.join('?' * len(cards))})", (person, *cards))
        if any(not rig or str(r[0]) == str(rig) for r in said_no):
            return None
        return self.back(iid, person, str(rig or ""))

    def _step(self, state: dict, person: str, calls) -> None:
        """state["auto"][person] brought up to what their phone last said, and to the calls. A duty that has ended is
        dropped, and only a new word from the phone brings it back. Duty set by hand is never changed: while one runs
        that says no firehouse, the same is kept in state["beside"] instead."""
        kept = {kind: state[kind].pop(person, None) for kind in ("auto", "beside")}
        consent, hand, now = self._sharing(person), self._hand(person), self.clock()
        hand_id = hand["id"] if hand else 0
        said = hand["body"] if hand else None
        running = bool(said and said["on"] and said["until"] > now)
        if running and said.get("place"):
            return
        kind = "beside" if running else "auto"
        record = kept[kind]
        if record and not (consent and consent["sharing"] == "on" and consent["gen"] == record["gen"]
                           and (running or hand_id == record["hand"]) and _kept(record) > now):
            record = None
        if record and not (counts := self.live(consent["device"], self._heard(person, record))):
            if counts is None:             # gone for now: it counts nowhere, and comes back with the registration
                state[kind][person] = record
                return
            record = None
        value = self._value(consent, state["people"].get(person))
        house = value.get("house") if value and not value.get("stale") else None
        since = value["house_since"] if house is not None else None
        there = value.get("house_at", value["at"]) if house is not None else None
        place = next(({"id": s["id"], "name": s["name"]} for s in self._sites() if s["id"] == house), None) \
            if house else None
        # a stay counts if it began after their last statement; one "on" that has run out holds nothing back
        ran_out = bool(said and said["on"] and not running)
        # (beside a duty that says no firehouse, when they tapped says nothing)
        after = -math.inf if hand is None or ran_out or running else hand["acted_at"]
        # (at the firehouse when their own duty ran out: nothing to wait)
        arrived = bool(place) and since > after and (now - since >= ARRIVE_S or ran_out and since <= said["until"])
        if record and _ends(record) <= now and house:
            record = None                        # off by their rig's return, and now at a firehouse: arriving anew
        if record:
            if house == record["place"]["id"]:
                if record["left"] is not None or record.get("there") != there:      # back, or said again
                    record = {**{k: v for k, v in record.items() if k != "held"}, "left": None, "there": there,
                              "until": there + OLD_END_S,
                              "changed": record["changed"] if record["left"] is None else now}
            elif arrived and since > record["arrived"]:            # another firehouse
                record = {**{k: v for k, v in record.items() if k != "held"}, "place": place, "arrived": since,
                          "left": None, "there": there,
                          "until": there + OLD_END_S, "changed": now}
            else:
                left = record["left"]
                if left is None and house is not None:
                    left = max(since, record["arrived"])
                if left is not None:
                    short = left - record["arrived"] < ARRIVE_S    # a short visit: at once
                    until, held = (now, now) if short else self._leave_end(left, calls, person)
                    if held <= now:
                        record = None
                    else:
                        new = {k: v for k, v in record.items() if k != "held"}
                        new.update(left=left, there=left, until=until, **({"held": held} if held > until else {}))
                        if new != record:
                            record = {**new, "changed": now}
        elif arrived:
            record = {"gen": consent["gen"], "hand": hand_id, "since": since, "arrived": since, "place": place,
                      "left": None, "there": there, "until": there + OLD_END_S, "changed": now}
            if ran_out and since <= said["until"]:     # taken over: no person did anything ("Not in the rig" stands)
                record["quiet"] = now
        if record:
            state[kind][person] = record

    def counted_duty(self) -> tuple[dict[str, str | None], list[float]]:
        """(person -> the firehouse's id or None, of those whose duty counts for a manned rig now; when that next
        changes by itself). The duty list's people, with the firehouse their phone has them at where their own duty says
        none."""
        out, ends = {}, []
        items = self.on_duty()[0]
        automatic = self._cache[0]["auto"] if self._cache is not None else {}
        for item in items:
            person, place = item["person"]["id"], item["place"]["id"] if item["place"] else None
            if item["until"] is None:                    # automatic (on_duty() has just checked it: no read again)
                if (record := automatic.get(person)) is None:
                    continue
                if record["left"] is not None:
                    ends.append(record["until"])
            else:
                ends.append(item["until"])
                beside = self._beside_of(person) if place is None else None
                if beside is not None:
                    place = beside["place"]["id"]
                    if beside["left"] is not None:
                        ends.append(beside["until"])
            out[person] = place
        return out, ends

    def reconcile(self) -> None:
        """REQUIRED with `area`: called every few seconds, on the leader. What no longer counts leaves the object, and
        nothing else turns a waiting arrival into duty or moves the end of a held one."""
        self._leader()
        if self.blob is None:
            self._note_area_off()
            return
        listed = self._listed()
        was_off = bool(self._rows("SELECT name FROM sqlite_master WHERE name = 'responder_area_off'")
                       and self._rows("SELECT at FROM responder_area_off"))

        def edit(state):
            if was_off:                              # what was said before the area was off does not count after it
                for p in [p for p, v in state["people"].items() if v["at"] < self.started]:
                    for kind in ("people", "auto", "beside"):
                        state[kind].pop(p, None)
            active, calls = self.people.active(), self._calls()
            for p in list(state["people"]):
                consent, entry = self._sharing(p), state["people"][p]
                if p not in active or self._value(consent, entry) is None and not self._away(consent, entry):
                    del state["people"][p]
                elif self.clock() - entry["at"] > SILENT_S and (hand := self._hand(p)) \
                        and hand["body"].get("by") and not hand["body"]["on"]:
                    del state["people"][p]    # taken off by another and silent long since: a dead phone's
            for p in sorted({*state["people"], *state["auto"], *state["beside"]}):
                if p in active and self.auto():
                    self._step(state, p, calls)
                else:                                        # automatic duty off: none is left to come back
                    state["auto"].pop(p, None)
                    state["beside"].pop(p, None)
                    if "house" in state["people"].get(p, {}):    # ... nor made again from what was said before
                        state["people"][p] = {**state["people"][p], "stale": True}

        self._save(edit, request=False)
        if was_off:
            with self._tx() as db:
                db.execute("DELETE FROM responder_area_off")
        self._area_changed(listed)

    def _note_area_off(self) -> None:
        """This hub runs with the area off: written once, so that what the object holds is not taken up again. Nothing
        where nobody ever shared."""
        if not self._rows("SELECT 1 FROM responder_sharing LIMIT 1"):
            return
        if not (self._rows("SELECT name FROM sqlite_master WHERE name = 'responder_area_off'")
                and self._rows("SELECT at FROM responder_area_off")):
            with self._tx() as db:
                db.execute("INSERT INTO responder_area_off (at) VALUES (?)", (self.clock(),))

    # -- what the hub calls ---------------------------------------------------------------------------------------

    def _off(self, where: str, args: tuple) -> None:
        """Sharing turned off for these rows. Their values and automatic duty stop counting with that; reconcile()
        takes them out of the object, so that signing out waits for no store."""
        gone = [r[0] for r in self._rows(f"SELECT person FROM responder_sharing WHERE {where}", args)]
        if not gone:
            return
        listed = self._listed()
        with self._tx() as db:
            for p in gone:
                db.execute("UPDATE responder_sharing SET sharing = 'off', acted_at = ?, gen = ?, changed_by = '' WHERE "
                           "person = ? AND sharing != 'off'", (self.clock(), secrets.token_hex(8), p))
        self._moves += 1
        self._changed()
        self._area_changed(listed)

    def forget(self, person: str) -> None:
        """A person was deactivated: sharing off. Their answers and duty stay for the history and are hidden while they
        are inactive (every read asks who is active)."""
        self._leader()
        self._off("person = ?", (person,))

    def device_revoked(self, device: str) -> None:
        self._leader()
        self._off("device = ?", (device,))

    def sweep(self) -> None:
        """Now and then, on the leader: inactive people's sharing off and history older than a year deleted."""
        self._leader()
        active = self.people.active()
        for (p,) in self._rows("SELECT person FROM responder_sharing WHERE sharing != 'off'"):
            if p not in active:
                self._off("person = ?", (p,))
        now = self.clock()
        if not self._rows("SELECT 1 FROM responder_changes WHERE received_at < ? LIMIT 1", (now - KEEP_S,)):
            return
        with self._tx() as db:                               # (no duty still running is this old: DUTY_MAX_S)
            db.execute("DELETE FROM responder_changes WHERE received_at < ?", (now - KEEP_S,))
            db.execute("DELETE FROM responder_linked WHERE call_made < ?", (now - KEEP_S,))
            if db.execute("SELECT 1 FROM sqlite_master WHERE name = 'responder_units'").fetchone():    # chiefcars.py
                db.execute("DELETE FROM responder_units WHERE at < ?", (now - KEEP_S,))
