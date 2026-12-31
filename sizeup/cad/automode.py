"""Dispatch modes (#311): who moves an external CAD feed's incident through the call, 60 Control or us. On the CAD of
record (the hub, or all-in-one), on top of the incident sources (sizeup/cad/sources.py, #297).

    mode       department-wide, in the header: "60control" (60 Control dispatching, the default) or "pcfd" (PCFD
               dispatching). Dispatchers and admins switch it (POST /api/cad/dispatch-mode); each switch is a Settings
               audit row (section "dispatch", key "dispatch_mode", who: the Access identity) and a log line. Kept in
               settings_overrides (section "dispatch_mode", key "mode", with who set it last; not set: the default)
    tracked    an incident the feed reported while queued in 60 Control mode (auto_incidents.tracked_at), or a 60
               Control page a person accepted in 60 Control mode before the feed's first report (auto_early; #1385),
               when that report shows the call open and recent, no mode switch came since the event was made and it is
               not "possibly the same as" an open one. Any other first reported in PCFD mode or already accepted (an
               incident from before this code, one a person typed in: theirs, with no page or feed behind it) stays
               manual for good: that report is only its baseline. A switch affects only what comes after it: every
               feed report is remembered as processed (auto_incidents.seen, with whose report it was: seen_src) in either mode,
               and automation applies only the change from the last report processed, so nothing reported while in PCFD mode
               is replayed after switching back.
               When another feed's report starts to rule the incident, its times and statuses become the baseline (not
               replayed); its listed units are still dispatched and its in service still closes the call
    60 Control (a tracked incident, while in 60 Control mode):
      accept   queued -> numbered at once when the feed lists one of our units or a page attached (and it has a type: a
               feed type nobody maps waits for a person; a report already over, closed or in service, never: recorded,
               and said once on the timeline). Never when it is "possibly the same as" an open accepted
               incident (sources.py): it stays queued for a person, said once on its timeline. When a person accepts
               one that waited, the units the feed lists then are dispatched at the feed's dispatched time (their
               statuses come with the feed's next changes and the radio, never replayed)
      notification   a non-emergency Notification (NOTIF, any subtype: a Drill moved under it; Lists.is_notification,
               unless Settings > Lists makes it an emergency) is accepted like any other, but no unit is ever
               dispatched to it by automation (feed, page or radio): the units of ours listed or named are one line on
               the timeline, "Not dispatched (notification): E1, L2", for a person to attach if needed (as by
               hand: "Non-emergency: attach units, no dispatch"; each unit named once, never one already on it); the
               county's close still closes it. Made an emergency later (the feed's type or a person's), at the
               feed's next report the units it lists then are taken as new, once ("No longer a notification ..."). Any other
               non-emergency event keeps the feed's units (the admin, 2026-11-21). A feed that
               sends a type moved under another as a subtype (Drill retired, a Drill subtype of Notification) gets
               that subtype (Cad.moved_type)
      depts    a feed's department entry (Sources.department_units: a code that means a whole department, #370) is never
               dispatched as a unit, nor counted as one (the one-unit rule below counts apparatus only): "<department>
               paged" on the timeline when first listed. Alone it never accepts a call (a page attached does), unless
               the entry is set to ("accepts": true) and the department is ours (the monitor departments)
      paged    a page attached to it (the paging decoder's report): "Paged 14:31:02" at the tone time (source radio);
               still queued, the page accepts it as a feed report would. The units the page names that are exactly
               on our boards are dispatched at the page's time, by the units rules below (#365)
      placeholder a department's placeholder on our boards (cad_lists.json unit_placeholders: "department dispatched,
               no unit yet") the feed lists is dispatched first, like a unit; it never takes the feed's statuses, and
               the store frees it once a unit of its department signs on or responds there (store.py
               _release_placeholders: any source). Released, a repeat listing never puts it back; the feed listing
               it anew (dropped, then listed again) does, only while none of its department's units has signed on
               there (ever; units merely dispatched don't count), and never after a person freed it
      units    each unit the feed newly lists that is ours is dispatched at the feed's dispatched time: matched exactly
               against the board's codes and spoken names (spaces and dashes aside), or the data file's
               "feed_unit_aliases" {feed code: board code}. Another department's are assigned as outside units
               (mutual aid, sizeup/cad/outside.py: never board units, in either mode); the codes left (another
               agency's, a request code, our own unknown) are "<feed> units not assigned: ..." once, never
               dispatched. Never a unit out of service (the store refuses it: a notice instead, sizeup/cad/oos.py), on
               another open call (noted), or that was on this incident before (a cleared assignment stays cleared)
      statuses per unit, only for a unit on this incident now: the feed's unit_times (responding, on location, in
               service) move it, forward only against this assignment's own times and its status; the feed's
               incident times only when the feed lists one unit and it is ours (an incident time doesn't say which
               unit it was). The radio's status hints (sizeup/cad/statushints.py) for a unit on a tracked incident are
               taken at once (responding, on location, staging, back in service / quarters; never "clear", command or
               out of service, which stay suggestions). A unit on no call is put on one only by a "responding" said
               on that unit's own identified rig (the transmission's rig is that unit, and it isn't 60 Control's), and
               only when exactly one incident (tracked or not) is open and opened in the last ASSIGN_WINDOW_S, and
               that one is tracked
      close    the county's close is the last word (the admin, 2026-12-27), in 60 Control mode only: the report
               shows the call over (_ended: its in-service time, or closed, from the county's own in-service field;
               never "closed" because the call only dropped off the list, extra "gone") and the call is closed at once,
               COMPLETE, every unit still on it released whoever put it there (the county, the radio, a person, the app,
               the full department rule, only assumed, a placeholder), with no question. A unit's time on the call ends
               at the county's end time (never a made-up on scene or return); one also on another call keeps that one.
               One line, "Closed: <feed> in service 14:32:10; cleared E60, R40", naming every unit that came off with
               it, and one undo puts all of it back.
               Each county close counts once, when it is applied (auto_incidents.ended): one applied in PCFD mode, or
               while the mode can't be read, never closes it later; only a newer in-service time does. After a
               person reopened the call, only a close newer than that. After the county's close, the county showing
               the event open again opens the call again, once, with everything that close released back on it (none
               of it marked a person's) and a newly listed unit of ours dispatched (_shown_open); a close after that
               counts whatever its time. An older close sent again after that is ignored (sources.py over_at). A close
               stored but not applied (the hub died between) is applied once after a restart (_unapplied).
               Never by this rule: PCFD mode (nothing closed, released or asked: the dispatcher does it), a call that is
               not tracked, a failed or empty read, a source backing off.
               Never, in either mode, for good (the admin, 2026-12-27; county_never): a call that began under PCFD
               dispatching (the event here, or the county's dispatched time, by the switch on record then, _pcfd_at),
               or that has a card folded into it which did (until unmerged). No close, release or "close?" from the county
               or a timer; units it adds, their other statuses and the rest go on as for any call.
               A queued card begun so, or whose county event is over while PCFD dispatches, stays queued for a person
               (keep_card; sources.py _keep_card); in 60 Control mode, cards that came in then are dismissed as before.
               Held open (_hold_reason says why; one timeline line, "<feed> in service 14:32:10: kept open until
               18:00", no "close?"): a notification holding hydrants out of service (the units listed are released),
               and a notice still out (sizeup/cad/notices.py why_held, the one rule: its end ahead, or one with no end that stays
               up; every unit comes off; its time closes it, Store.expire_until, even one a unit was sent to; not when the
               hold was only seen as a drop off the list). One whose end is past or said, one that says nothing of an end,
               or a regular call's: closed.
               Only a source whose report was seen OPEN here (open_srcs: this very report: not closed, not first seen
               over ASSIGN_WINDOW_S after its dispatch, by when the station first had it, never when the hub applied it)
               closes; one first seen closed or late records its times and asks "close?" (it may be matched to the wrong
               call). A report missed in an outage whose end comes late closes. A call that dropped off the list asks
               "<feed> no longer lists it: close?" once no live run of it is still listed (on_gone). A "close?" left
               from before this rule ("still on it") is closed once if its report still shows it over (_asked_before)
      source   every automatic step is an auto_steps row with its source (county | radio) and its timeline entry; each
               (but accept) is undone with one click (POST /api/cad/incident/<id>/auto-undo {step}), which marks the
               unit (or the close) as a person's
    released   (#1385; the rules in full: autorelease.py) a unit comes off by itself, each its own step with its undo, when
               its own radio, another rig of ours or 60 Control by name says it goes back in service, or all other
               units are sent back with none named (grouprelease.py); when the county
               gives its in-service time or takes it off the list (seen twice, 25 s apart; never from an empty list);
               and, on a call that is mutual aid for us, when all mutual aid is sent back (mareturn.py) and it hasn't
               arrived: one on location or staging is asked instead, "Mutual aid returned: release R40?". Also a unit a
               person put on or moved: news newer than the person's last action on it wins, never older or repeated news
    closed     without the county's in service too, COMPLETE, one undo: mutual aid for us 2 minutes after our last unit is
               off, however it came off; our own call 10 minutes after the radio or the feed freed the last one, nothing
               said on it since and no other department's unit on it. Not sure: "All units back: close?". Never with a
               unit on it, one that had none of ours, one reopened by a person, a notice, a queued page or PCFD mode
    full dept  a full department call with no rig named: the department's rigs put on, assumed until something says
               they went (sizeup/cad/fulldept.py)
    manual     a person's change wins: a unit a person dispatched, attached, set a status on, returned or had a radio
               suggestion accepted for, on that incident (manual_edits field "unit:<code>", #304's table), and an
               incident a person reopened ("close"), are left alone by automation from then on, but for the unit's own
               release later than that ("released"). A person can always work the call by hand in either mode
    PCFD       nothing automatic: feed incidents arrive queued (sources.py), as before
    by hand    a dispatch or an upgrade sent from this CAD (tones and voice: POST .../dispatch, .../upgrade) only in PCFD
               mode: in 60 Control mode the county dispatches, the page hides the Dispatch card and the server refuses
               them (hand_dispatch(); fails closed: a mode that can't be read is 60 Control's). The rest of working the
               call by hand stays: accepting, notes, units' statuses, Add unit (heard responding), attaching
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from string import ascii_uppercase

import re

from sizeup.cad.autorelease import ASK, TIMED, AutoRelease
from sizeup.cad.fulldept import FullDept
from sizeup.cad.grouprelease import GroupRelease
from sizeup.cad.mareturn import MaReturn
from sizeup.cad.sources import FEED_SOURCE, PAGING, county_ended, is_placeholder
from sizeup.cad.oos import cause as oos_cause
from sizeup.cad.statushints import CALLED
from sizeup.cad.store import AUTO, OPEN, PERSON, TZ, CadError, OosLocked, _when, app_left, app_only, assumed
from sizeup.cad import offcall
from sizeup.cad import worse as worse_mod
from sizeup.cad.talking import Talking

WHY = {"rig": "App and radio"}    # a status line's "why", where it is not the county's
MODES = {"60control": "60 Control dispatching", "pcfd": "PCFD dispatching"}
SHORT = {"60control": "60 Control", "pcfd": "PCFD"}
SAID = {m: f"{who} is dispatching" for m, who in SHORT.items()}      # the app's words (#1398)
DEFAULT = "60control"
PAGE_SOURCE = "60 Control page"  # an event a page made (service.py _create_from_page)
HAND_DISPATCH = "pcfd"            # the one mode a person dispatches in from this CAD
NOT_HERE = "60 Control dispatching: switch to PCFD to dispatch"
SECTION, KEY = "dispatch_mode", "mode"
ASSIGN_WINDOW_S = 20 * 60.0
OPEN_AGAIN_S = 1800.0             # open again within this of the close: its units come back
JUST_S = 60.0                    # automation put it on this long ago: a person's "Add unit" raced it (add_heard)
SOURCES = ("county", "radio", "rig")
RANK = {"dispatched": 1, "enroute": 2, "onscene": 3}
HINT_INTENTS = ("enroute", "onscene", "staging", "free", "quarters")
FEED_STATUS = {"responding": "enroute", "on_location": "onscene", "in_service": "free"}
QUIET = "Not dispatched (notification): "          # automode's line for units left off a non-emergency event
UPGRADED = "No longer a notification: the listed units go on"
COLS = {"dispatched": "dispatched_at", "enroute": "enroute_at", "onscene": "onscene_at", "free": "cleared_at"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS auto_incidents (
  incident_id INTEGER PRIMARY KEY,
  tracked_at REAL,                      -- NULL: manual for good (begun in PCFD mode, or already accepted when first seen)
  seen TEXT NOT NULL DEFAULT '{}',      -- the feed's report as last processed (FeedEvent.as_dict)
  seen_src TEXT NOT NULL DEFAULT '',    -- whose report that was (source_reports.source): another feed's re-baselines
  open_srcs TEXT NOT NULL DEFAULT '[]', -- the sources whose report was seen OPEN here (not closed, not late): only
                                        -- they may release units or close it automatically
  paged_at REAL,
  started_at REAL,                      -- automation first took it while pending / active (units listed before: new then)
  held TEXT NOT NULL DEFAULT '',        -- why it was left queued for a person (said once)
  full_ok INTEGER,                      -- 1: opened in 60 Control mode with the full department switch on (fulldept.py)
  ended REAL                            -- the county close last applied to it, its in-service time (0: none given)
);
CREATE TABLE IF NOT EXISTS auto_steps (
  id INTEGER PRIMARY KEY,
  incident_id INTEGER NOT NULL,
  at REAL NOT NULL,                     -- when it happened: the feed's time, the tone time, the transmission's start
  made_at REAL NOT NULL,
  kind TEXT NOT NULL,                   -- accept | paged | assign | status | close | close? (a suggestion) | worse
  source TEXT NOT NULL,                 -- county | radio | units (our units are all back: autorelease.py)
  unit TEXT NOT NULL DEFAULT '',
  unit_id INTEGER,
  prev TEXT NOT NULL DEFAULT '',        -- the unit's status before
  status TEXT NOT NULL DEFAULT '',      -- the status it set
  col TEXT NOT NULL DEFAULT '',         -- the assignment time it stamped (enroute_at ...)
  ref TEXT NOT NULL DEFAULT '',         -- the feed's time key, the transmission (radio_traffic.id), a close's released units
  text TEXT NOT NULL,
  event_id INTEGER,                     -- its timeline entry
  undone_at REAL,
  undone_by TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS auto_steps_incident ON auto_steps(incident_id);
CREATE INDEX IF NOT EXISTS auto_steps_kind_unit ON auto_steps(kind, unit_id);   -- the questions asked (talking.py)
CREATE TABLE IF NOT EXISTS auto_runs (         -- co-runs: one call run in two of our towns, each run's report as last
  incident_id INTEGER NOT NULL,                 -- processed (sources.py "cross town": both live on one incident)
  ref TEXT NOT NULL,
  seen TEXT NOT NULL DEFAULT '{}',
  PRIMARY KEY (incident_id, ref)
);
CREATE TABLE IF NOT EXISTS auto_early (        -- page events a person accepted in 60 Control mode before any feed
  incident_id INTEGER PRIMARY KEY,              -- report: tracked when it comes (_early)
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auto_possibly (     -- incidents sources.py noted "possibly the same" (both ways)
  incident_id INTEGER NOT NULL,
  other_id INTEGER NOT NULL,
  at REAL NOT NULL,
  PRIMARY KEY (incident_id, other_id)
);
-- a call that began under PCFD dispatching, or has a part that did: never the county's or a timer's
CREATE TABLE IF NOT EXISTS auto_waiting (incident_id INTEGER PRIMARY KEY);    -- a close held back (_waited)
CREATE TABLE IF NOT EXISTS auto_pcfd (incident_id INTEGER PRIMARY KEY);
"""


def _key(s: str) -> str:
    """A unit code compared as written: 'E-60' / 'e 60' -> 'E60'; 'Engine 60' -> 'ENGINE60' (never shortened)."""
    return re.sub(r"[\s-]+", "", str(s or "")).upper()




def _hm(t: float | None) -> str:
    return datetime.fromtimestamp(t, TZ).strftime("%H:%M:%S") if t else "—"


class AutoDispatch:
    def __init__(self, cad, clock=time.time, log=print):
        self.cad, self.store, self.clock, self.log = cad, cad.store, clock, log
        self._lock = threading.RLock()
        with self.store.lock:
            fresh = not self.store.db.execute("SELECT 1 FROM sqlite_master WHERE name = 'auto_pcfd'").fetchone()
            self.store.db.executescript(SCHEMA)
            have = {r[1] for r in self.store.db.execute("PRAGMA table_info(auto_incidents)")}
            if "seen_src" not in have:
                self.store.db.execute("ALTER TABLE auto_incidents ADD COLUMN seen_src TEXT NOT NULL DEFAULT ''")
            if "open_srcs" not in have:
                self.store.db.execute("ALTER TABLE auto_incidents ADD COLUMN open_srcs TEXT NOT NULL DEFAULT '[]'")
            if "full_ok" not in have:
                self.store.db.execute("ALTER TABLE auto_incidents ADD COLUMN full_ok INTEGER")
            if "county_held" not in have:
                self.store.db.execute("ALTER TABLE auto_incidents ADD COLUMN county_held INTEGER")
            if "ended" not in have:
                self._add_ended()
            if fresh:
                self._add_pcfd()
        self.full = FullDept(self)
        self.ma = MaReturn(self)
        self.rel = AutoRelease(self)
        self.group = GroupRelease(self)
        self.talking = Talking(self)        # a rig talking with 60 Control is responding (talking.py)
        hints = getattr(cad, "hints", None)
        if hints is not None:                            # a call's operating channel, for that call's units
            hints.channel_units = self.rel.channel_units
        self.store.county_held = self._county_held       # an Until closes what the county's close left up
        cad.sources.keeps_card = self.keep_card

    def _add_ended(self) -> None:
        """The column, and the closes applied before it: an open call's report already over counts as applied."""
        with self.store.tx() as db:
            db.execute("ALTER TABLE auto_incidents ADD COLUMN ended REAL")
            for r in db.execute("SELECT a.incident_id, a.seen FROM auto_incidents a JOIN incidents i ON i.id = a.incident_id "
                                "WHERE i.status IN ('pending', 'active')").fetchall():
                d = json.loads(r["seen"] or "{}")
                if self._ended(d):
                    db.execute("UPDATE auto_incidents SET ended = ? WHERE incident_id = ?",
                               ((d.get("times") or {}).get("in_service") or 0.0, r["incident_id"]))

    def _add_pcfd(self) -> None:
        """The table, and the calls tracked before it that began under PCFD dispatching, marked."""
        for r in self.store.q("SELECT a.incident_id AS id, a.seen FROM auto_incidents a JOIN incidents i ON i.id = "
                              "a.incident_id WHERE a.tracked_at IS NOT NULL"):     # (closed ones too: _shown_open reopens)
            if self._began_pcfd(r["id"], json.loads(r["seen"] or "{}")):
                with self.store.tx() as db:
                    self._mark_pcfd(db, r["id"])

    # -- begun under PCFD dispatching: never the county's ------------------------------------------------------------

    def _pcfd_at(self, t: float | None) -> bool:
        """Was it PCFD dispatching at t? By the switch on record then (settings audit); before the first one, by what it
        switched from; with none on record, anything before the stored mode was set counts as PCFD (not known: the side
        that closes nothing). So does anything that can't be read."""
        if t is None:
            return False
        on_record = "FROM settings_audit WHERE section = 'dispatch' AND key = ?"
        try:
            r = self.store.one(f"SELECT new AS m {on_record} AND at <= ? ORDER BY at DESC, id DESC LIMIT 1", (SECTION, t)) \
                or self.store.one(f"SELECT old AS m {on_record} ORDER BY at, id LIMIT 1", (SECTION,))
            if r is not None:
                return json.loads(r["m"]) != MODES["60control"]
            r = self._row()
            return r is not None and (t < r["updated_at"] or json.loads(r["value"]) != "60control")
        except Exception:  # noqa: BLE001
            return True

    def _began_pcfd(self, iid: int, data: dict | None = None) -> bool:
        """The call, or the county's dispatch of it (data), began under PCFD dispatching, or a part of it did."""
        if self.store.one("SELECT 1 AS x FROM auto_pcfd WHERE incident_id = ?", (iid,)):
            return True
        times = (data or {}).get("times") or {}
        disp = times.get("dispatched") or (min(times.values()) if times else None)
        return self._pcfd_at(self.store.incident(iid)["created_at"]) or self._pcfd_at(disp)

    def _pcfd_since(self, t: float) -> bool:
        """Is a switch to PCFD dispatching on record at or after t?"""
        return any(json.loads(r["new"]) != MODES["60control"] for r in self.store.q(
            "SELECT new FROM settings_audit WHERE section = 'dispatch' AND key = ? AND at >= ?", (SECTION, t)))

    def _mark_pcfd(self, db, iid: int) -> None:
        db.execute("INSERT OR IGNORE INTO auto_pcfd (incident_id) VALUES (?)", (iid,))

    def county_never(self, iid: int, data: dict | None = None) -> bool:
        """Never closed, released or asked about by the county or a timer: the call began under PCFD dispatching, or a
        card folded into it did (read from the merges there are now, so unmerging takes it back)."""
        if self._began_pcfd(iid, data):
            return True
        seen, todo = {iid}, [iid]
        while todo:
            for r in self.store.q("SELECT incident_id FROM incident_merges WHERE into_id = ?", (todo.pop(),)):
                if r["incident_id"] not in seen:
                    if self._began_pcfd(r["incident_id"]):
                        return True
                    seen.add(r["incident_id"])
                    todo.append(r["incident_id"])
        return False

    def keep_card(self, iid: int, data: dict) -> bool:
        """A queued card whose county event is over (Sources._keep_card): kept for a person when PCFD dispatches now,
        or it began under it. Kept, it is a person's for good: accepted later, nothing automatic happens on it."""
        if self._sure_60() and not self.county_never(iid, data):
            return False
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO auto_incidents (incident_id, tracked_at, seen) VALUES (?, NULL, '{}')", (iid,))
            db.execute("UPDATE auto_incidents SET tracked_at = NULL WHERE incident_id = ?", (iid,))
        return True

    # -- the mode --------------------------------------------------------------------------------------------------

    def _row(self) -> dict | None:
        return self.store.one("SELECT value, updated_at, operator FROM settings_overrides WHERE section = ? AND key = ?",
                              (SECTION, KEY))

    def mode(self) -> str:
        return self._mode_of(self._row())

    @staticmethod
    def _mode_of(r: dict | None) -> str:
        try:
            m = json.loads(r["value"]) if r else DEFAULT
        except ValueError:
            m = DEFAULT
        return m if m in MODES else DEFAULT

    def _sure_60(self) -> bool:
        """60 Control mode, read for certain: the county's close does nothing when the mode can't be read (closing is
        the harmful side here, unlike hand_dispatch)."""
        try:
            r = self._row()
            return r is None or json.loads(r["value"]) == "60control"
        except Exception:  # noqa: BLE001
            return False

    def state(self) -> dict:
        r = self._row()
        m = self.mode()
        return {"mode": m, "label": MODES[m], "short": SHORT[m], "modes": [{"mode": k, "label": v, "short": SHORT[k]}
                                                                          for k, v in MODES.items()],
                "at": r["updated_at"] if r else None, "by": r["operator"] if r else ""}

    def said(self) -> dict:
        """Who is dispatching, as /api/v1 says it (#1398, schemas/Dispatching.yaml): never who switched it. `since`
        is the stored mode's time, left out when no switch of it is on record."""
        r = self._row()
        m = self._mode_of(r)
        out = {"mode": m, "label": SAID[m]}
        if r and r["updated_at"] is not None and r["value"] == json.dumps(m):
            out["since"] = r["updated_at"]
        return out

    def set_mode(self, mode: str, operator: str = "") -> dict:
        """The header's switch: audited (Settings > Audit, section dispatch) and logged with who did it."""
        if mode not in MODES:
            raise CadError(f"mode: {' or '.join(MODES)}")
        with self._lock:
            return self._set_mode(mode, operator)

    def hand_dispatch(self) -> None:
        """A dispatch or an upgrade by hand: refused unless in PCFD mode (CadError, the operator's 400)."""
        if self.mode() != HAND_DISPATCH:
            raise CadError(NOT_HERE)

    def _set_mode(self, mode: str, operator: str) -> dict:
        old = self.mode()
        if mode != old:
            now = self.clock()
            with self.store.tx() as db:
                db.execute("INSERT INTO settings_overrides (section, key, value, updated_at, operator) VALUES (?, ?, ?, ?, ?) "
                               "ON CONFLICT(section, key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at, "
                               "operator = excluded.operator", (SECTION, KEY, json.dumps(mode), now, operator))
                db.execute("INSERT INTO settings_audit (at, operator, section, key, old, new) VALUES (?, ?, 'dispatch', ?, ?, ?)",
                           (now, operator or "", SECTION, json.dumps(MODES[old]), json.dumps(MODES[mode])))
            self.log(f"CAD: dispatch mode {MODES[old]} -> {MODES[mode]}" + (f" by {operator}" if operator else ""))
        return {"ok": True, "changed": mode != old, **self.state()}

    # -- a person's changes win ------------------------------------------------------------------------------------

    def mark(self, iid: int | None, fields, operator: str = "") -> None:
        """A person changed these on the incident ("unit:E61", "close"): automation leaves them alone from now on."""
        fields = [f for f in dict.fromkeys(fields) if f]
        if not iid or not fields:
            return
        now = self.clock()
        with self._lock, self.store.tx() as db:      # never between automation's check and its write (L4)
            for f in fields:
                db.execute("INSERT INTO manual_edits (incident_id, field, at, operator) VALUES (?, ?, ?, ?) "
                           "ON CONFLICT(incident_id, field) DO UPDATE SET at = excluded.at, operator = excluded.operator",
                           (iid, f, now, operator))

    def mark_units(self, iid: int | None, names, operator: str = "") -> None:
        self.mark(iid, [f"unit:{n}" for n in names if n], operator)
        self.talking.reaffirmed(iid, [n for n in names if n], operator)

    def _manual(self, iid: int, field: str) -> bool:
        return self.store.one("SELECT 1 AS x FROM manual_edits WHERE incident_id = ? AND field = ?", (iid, field)) is not None

    def _marked_at(self, iid: int, field: str) -> float | None:
        r = self.store.one("SELECT at FROM manual_edits WHERE incident_id = ? AND field = ?", (iid, field))
        return r["at"] if r else None

    # -- the feed ----------------------------------------------------------------------------------------------------

    def _tracking(self, iid: int) -> dict | None:
        return self.store.one("SELECT * FROM auto_incidents WHERE incident_id = ?", (iid,))

    def tracked(self, iid: int) -> bool:
        r = self._tracking(iid)
        return bool(r and r["tracked_at"] is not None)

    def _feed(self, iid: int) -> tuple[dict | None, str]:
        data, label, _ = self._best(iid)
        return data, label

    def _best(self, iid: int) -> tuple[dict | None, str, str]:
        """The best-ranked feed report on the incident: (its data, its label, its source)."""
        r = self.store.one("SELECT data, label, source FROM source_reports WHERE incident_id = ? AND source != ? "
                           "AND merged_into = '' ORDER BY rank, first_seen LIMIT 1", (iid, PAGING))
        return (json.loads(r["data"] or "{}"), r["label"] or "County feed", r["source"]) if r else (None, "", "")

    def on_feed(self, iid: int | None) -> None:
        """A feed's report applied to an incident (Cad.source_event): tracked or not, and in 60 Control mode the change
        since the last report processed, carried out. Never raises (the report stands whatever this does)."""
        if not iid:
            return
        first = False
        try:
            with self._lock:
                first = self._on_feed(iid)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
        try:
            with self._lock:
                if self.mode() == "60control":
                    self.ma.on_feed(iid)                 # all mutual aid sent back (mareturn.py)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: mutual aid returned: {type(e).__name__}")
        try:
            with self._lock:
                self.rel.on_feed(iid)                    # a unit it no longer lists (autorelease.py)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: automatic release: {type(e).__name__}")
        self._note_reports(iid)                          # the creation's version of each report (fulldept.py)
        self.sweep()                                     # full department rigs (fulldept.py)
        if first:                                        # the radio log's backfill: after, outside the lock (M3)
            self.cad.radiolog.backfill_soon(iid)
        self.cad.radiolog.units_soon(iid)                # units it lists now: their radio since dispatch (#370)

    def _on_feed(self, iid: int) -> bool:
        """True: the first report on this incident."""
        data, label, src = self._best(iid)
        if data is None:
            return False
        row = self._tracking(iid)
        auto = self.mode() == "60control"
        first = row is None
        runs = self._co_runs(iid, src) if row is not None else []
        if len(runs) > 1:                                # one call run in two of our towns: every run rules
            self._on_co_runs(iid, row, src, runs, auto)
            return False
        seen = json.dumps(data, separators=(",", ":"))
        if first:
            inc = self.store.incident(iid)
            if self._began_pcfd(iid, data):              # marked, then taken as any other (county_never)
                with self.store.tx() as db:
                    self._mark_pcfd(db, iid)
            if inc["status"] != "queued" and not (auto and self._early(inc, data)):
                # already accepted when the feed's first report reached automation, and not a page a person just took
                # in under this code (_early): manual for good, what the feed says now is only the baseline, nothing
                # applied (M1)
                with self.store.tx() as db:
                    db.execute("INSERT OR IGNORE INTO auto_incidents (incident_id, tracked_at, seen, seen_src) "
                               "VALUES (?, NULL, ?, ?)", (iid, seen, src))
                return True
            since = self._row()
            full = auto and getattr(self.cad, "full_dept_rigs", True) \
                and not (since and self.store.incident(iid)["created_at"] < since["updated_at"])
            with self.store.tx() as db:
                db.execute("INSERT OR IGNORE INTO auto_incidents (incident_id, tracked_at, seen, seen_src, full_ok) "
                           "VALUES (?, ?, '{}', ?, ?)", (iid, self.clock() if auto else None, src, 1 if full else None))
            row = self._tracking(iid)
        elif row["seen_src"] and row["seen_src"] != src:
            # another feed's report rules it now (a better-ranked one attached, or the old one merged away): its times
            # and statuses are the new baseline, never diffed against the other feed's (L2). Its listed units are still
            # dispatched (_assign: never twice, never a cleared one back) and its in service still closes the call
            if auto and row["tracked_at"] is not None:
                self._ruler_changed(iid, data, label, self._seen_open(iid, src, data))
            with self.store.tx() as db:
                db.execute("UPDATE auto_incidents SET seen = ?, seen_src = ? WHERE incident_id = ?", (seen, src, iid))
            self._applied(iid, [data])
            return first
        live = self._seen_open(iid, src, data)
        if auto and row["tracked_at"] is not None:
            old = json.loads(row["seen"] or "{}")
            self._shown_open(iid, old, data, label)
            self._apply(iid, old, data, label, live)
        with self.store.tx() as db:
            db.execute("UPDATE auto_incidents SET seen = ?, seen_src = ? WHERE incident_id = ?", (seen, src, iid))
        self._applied(iid, [data])
        return first

    def _early(self, inc: dict, data: dict) -> bool:
        """An accepted event at the feed's first report that is tracked all the same (#1385): a 60 Control page a person
        accepted in 60 Control mode under this code (auto_early), no mode switch since it was made, still open, the
        report open and about now, and not "possibly the same as" an open call. False on any doubt or fault."""
        iid = inc["id"]
        try:
            since = self._row()
            if (inc["source"] != PAGE_SOURCE or inc["status"] not in ("pending", "active")
                    or not self.store.one("SELECT 1 AS x FROM auto_early WHERE incident_id = ?", (iid,))
                    or (since and inc["created_at"] < since["updated_at"]) or self._possibly_open(iid) is not None
                    or self._over(data)):
                return False
            times = data.get("times") or {}
            disp = times.get("dispatched") or (min(times.values()) if times else None)
            r = self.store.one("SELECT first_seen FROM source_reports WHERE incident_id = ? AND source != ? AND "
                               "merged_into = '' ORDER BY rank, first_seen LIMIT 1", (iid, PAGING))
            seen = min(self.clock(), float(r["first_seen"])) if r and r["first_seen"] is not None else self.clock()
            if seen - inc["created_at"] > ASSIGN_WINDOW_S:
                return False
            return disp is None or (seen - disp <= ASSIGN_WINDOW_S and inc["created_at"] - disp <= ASSIGN_WINDOW_S)
        except Exception as e:  # noqa: BLE001 - manual, as before
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
            return False

    def _co_runs(self, iid: int, src: str) -> list[tuple[str, dict, str]]:
        """The live reports of one source on the incident: two or more only for one call run in two of our towns
        (sources.py "cross town"; a re-dispatch or a merge retires the other report). [(ref, data, label)]."""
        return [(r["ref"], json.loads(r["data"] or "{}"), r["label"] or "County feed") for r in self.store.q(
            "SELECT ref, data, label FROM source_reports WHERE incident_id = ? AND source = ? AND merged_into = '' "
            "ORDER BY first_seen, ref", (iid, src))]

    def _on_co_runs(self, iid: int, row: dict, src: str, runs: list, auto: bool) -> None:
        """Co-runs: each run against what was last processed of it (auto_runs; the run processed alone before its
        partner joined: auto_incidents.seen; a new one: nothing, so the units it lists are dispatched), applied with the
        others beside it (_apply others: a run's in service releases what it alone lists; the call closes only when
        every run is over)."""
        base = json.loads(row["seen"] or "{}")
        seen = {r["ref"]: json.loads(r["seen"] or "{}")
                for r in self.store.q("SELECT ref, seen FROM auto_runs WHERE incident_id = ?", (iid,))}
        for ref, data, label in runs:
            prev = seen.get(ref, base if base.get("event_id") == ref else {})
            others = [d for r, d, _ in runs if r != ref]
            if auto and row["tracked_at"] is not None:
                self._shown_open(iid, prev, data, label)
            if auto and row["tracked_at"] is not None and self.store.incident(iid)["status"] in ("pending", "active"):
                live = self._seen_open(iid, src if base.get("event_id") == ref else f"{src}#{ref}", data)
                self._started(iid)
                self._apply(iid, prev, data, label, live, others=others)
            with self.store.tx() as db:
                db.execute("INSERT OR REPLACE INTO auto_runs (incident_id, ref, seen) VALUES (?, ?, ?)",
                           (iid, ref, json.dumps(data, separators=(",", ":"))))
        best = self._best(iid)[0] or {}
        with self.store.tx() as db:
            db.execute("UPDATE auto_incidents SET seen = ?, seen_src = ? WHERE incident_id = ?",
                       (json.dumps(best, separators=(",", ":")), src, iid))
        self._applied(iid, [d for _, d, _ in runs])

    @staticmethod
    def _over(d: dict) -> bool:
        """Not live in the feed any more: closed there, or (also "closed") dropped off its list."""
        return bool(d.get("closed")) or (d.get("times") or {}).get("in_service") is not None

    @classmethod
    def _ended(cls, d: dict) -> bool:
        """The county closed it (sources.county_ended)."""
        return county_ended(d)

    def _applied(self, iid: int, reports: list[dict], had_only: bool = False) -> None:
        """The county's close of the call (every run over) has had its turn, whatever the mode did with it: never again.
        Not while it is held open (_hold_reason: it closes by a later report once nothing holds it), nor queued."""
        if not all(self._ended(d) for d in reports):
            if not any(self._over(d) for d in reports):      # open again: a close with no time counts anew
                with self.store.tx() as db:
                    db.execute("UPDATE auto_incidents SET ended = NULL WHERE incident_id = ? AND ended = 0", (iid,))
            return
        if not had_only and (self.store.incident(iid)["status"] == "queued" or self.county_never(iid)
                             or (self._sure_60() and self._hold_reason(iid)[0])):
            return
        t = max((d.get("times") or {}).get("in_service") or 0.0 for d in reports)
        with self.store.tx() as db:
            db.execute("UPDATE auto_incidents SET ended = MAX(COALESCE(ended, 0), ?) WHERE incident_id = ?", (t, iid))

    def _new_end(self, iid: int, t: float | None) -> bool:
        r = self._tracking(iid)
        return bool(r) and (r["ended"] is None or (t is not None and t > r["ended"]))

    def _county_end(self, iid: int, reports: list[dict], op: str, label: str, live: bool, listed, alone=()) -> None:
        """Every run of the call is over in this report: closed (the county's close), asked (never seen open here), or,
        one that only dropped off the list, asked "no longer lists it". alone: see _close."""
        if self.county_never(iid):
            if all(self._ended(d) for d in reports):     # not had: applied if the card is unmerged (_unapplied)
                with self.store.tx() as db:
                    db.execute("INSERT OR IGNORE INTO auto_waiting (incident_id) VALUES (?)", (iid,))
            return
        if not all(self._ended(d) for d in reports):
            self.on_gone(iid, self.clock(), label)
            return
        times = [t for d in reports if (t := (d.get("times") or {}).get("in_service")) is not None]
        t = max(times) if times else None
        if not self._new_end(iid, t):
            return                                       # that close was applied already (PCFD mode, a reopening)
        if live:
            self._close(iid, t, op, label, listed, alone)
        else:
            self._ask_close(iid, t or self.clock(), op, label)

    def _run_over(self, iid: int, t: float, op: str, label: str, listed, others) -> None:
        """A co-run in service while another run of the call is still live: the units it alone lists released (in
        service, undoable; a placeholder off this call), the call left open for the other run."""
        if not self._sure_60() or self.county_never(iid):
            return
        ours = self._ours()
        keys = {_key(n) for n in listed or []}
        still = {_key(n) for d in others for n in d.get("units") or []}
        for r in self.store.q("SELECT u.id, u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                              "WHERE a.incident_id = ? AND a.cleared_at IS NULL ORDER BY a.id", (iid,)):
            mine = [k for k in keys if ours.get(k, {}).get("id") == r["id"]]
            if not mine or any(k in still for k in mine) or not self.rel.after_person(iid, r["name"], t):
                continue
            if self.store.lists.placeholder(r["name"]):
                self.store.placeholder_off_call(iid, r["id"], op, f"{label} in service")
            else:
                self._unit_step(iid, self.store.unit(r["id"]), "free", t, op, "county", "in_service")

    def _seen_open(self, iid: int, src: str, data: dict) -> bool:
        """The invariant (seventh review): automation releases units and closes an incident only from a source whose
        report it saw OPEN here at least once (not closed, no in-service time, and not first seen over
        ASSIGN_WINDOW_S after its dispatch). A report first seen closed or late only records its times; its end is a
        "close?" for a person. True when src is such a source (this report may make it one)."""
        r = self._tracking(iid)
        try:
            srcs = set(json.loads(r["open_srcs"] or "[]")) if r else set()
        except ValueError:
            srcs = set()
        times = data.get("times") or {}
        disp = times.get("dispatched") or (min(times.values()) if times else None)
        # late: by when the station first had the report (source_reports.first_seen), never by when the hub applied it
        # (an outbox backlog, a hub restart or a takeover made an on-time report "late" and its close a question)
        rep = self.store.one("SELECT first_seen FROM source_reports WHERE source = ? AND ref = ?",
                             (src.partition("#")[0], str(data.get("event_id") or "")))
        seen = min(self.clock(), float(rep["first_seen"])) if rep and rep["first_seen"] is not None else self.clock()
        base = src.partition("#")[0]
        this = f"{base}|{data.get('event_id') or ''}"       # this very report of it, seen open
        if (not {src, this} <= srcs and not data.get("closed") and times.get("in_service") is None
                and (disp is None or seen - disp <= ASSIGN_WINDOW_S)):
            srcs |= {src, this}
            with self.store.tx() as db:
                db.execute("UPDATE auto_incidents SET open_srcs = ? WHERE incident_id = ?", (json.dumps(sorted(srcs)), iid))
        if any(x.startswith(f"{base}|") for x in srcs):
            return this in srcs
        return src in srcs                                   # (a call tracked before reports were told apart)

    def on_page(self, iid: int | None, units=(), at: float | None = None, named: bool = False) -> None:
        """A page attached to an incident a feed has, in 60 Control mode, on a tracked one: still queued, it is taken as a
        feed report would take it (a page attached: accepted when it has a type); then "paged", and the units the page
        names that are exactly on our boards (as _ours: codes, spoken names, aliases) are dispatched at the page's time
        (#365; _assign: never twice, never a cleared one back, never off another open call). named: an upgrade page's
        own units, the first time (#1650): one of them taken off comes back."""
        if not iid:
            return
        try:
            with self._lock:
                if self.mode() == "60control" and self.tracked(iid):
                    inc = self.store.incident(iid)
                    if inc["status"] == "queued":
                        data, label, src = self._best(iid)
                        row = self._tracking(iid)
                        if data is not None and row is not None and (not row["seen_src"] or row["seen_src"] == src):
                            self._apply(iid, json.loads(row["seen"] or "{}"), data, label, self._seen_open(iid, src, data))
                            with self.store.tx() as db:
                                db.execute("UPDATE auto_incidents SET seen = ?, seen_src = ? WHERE incident_id = ?",
                                           (json.dumps(data, separators=(",", ":")), src, iid))
                        inc = self.store.incident(iid)
                    if inc["status"] in ("pending", "active"):
                        self._paged(iid)
                        self._quiet(iid, units or (), "Paging · auto")
                        ours = self._ours()
                        for name in units or ():
                            u = ours.get(_key(name))
                            if u is not None:
                                self._assign(iid, u, at, "Paging · auto", f"dispatched (named on the page {_hm(at)})"
                                             if at else "dispatched (named on the page)",
                                             sent="named on the upgrade page" if named else "")
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
        self.sweep()
        self.cad.outside.sync(iid)                       # accepted by the page: the feed's outside units (mutual aid)

    def _aliases(self) -> dict[str, str]:
        """The data file's "feed_unit_aliases": {feed code: board code} (optional), read where the incident sources read
        them (Sources.feed_unit_aliases: one source of truth, again when the file changes)."""
        return {_key(k): str(v) for k, v in self.cad.sources.feed_unit_aliases().items()}

    def _depts(self) -> dict[str, str]:
        """A feed's department entry code (as _key writes it) -> the department (#370)."""
        return {_key(k): v for k, v in self.cad.sources.department_units().items() if _key(k)}

    def _our_dept(self, name: str) -> bool:
        from sizeup.radio.tones import base_name
        return base_name(name) in set(self.cad.s.monitor_departments) | set(self.cad.monitor_names)

    def _ours(self, everyone: list[dict] | None = None) -> dict[str, dict]:
        """A feed's unit code as written -> our board unit (the fire response: PCFD and the joint response): the board
        code or its spoken name, exactly (spaces, dashes and case aside), or an alias. Nothing looser (M1). Never a
        department entry (#370)."""
        units = [u for u in (self.store.units() if everyone is None else everyone) if u["response"] == "fire" and u["board"]]
        out: dict[str, dict] = {}
        for u in units:
            for k in (_key(u["name"]), _key(u["spoken"])):
                if k:
                    out.setdefault(k, u)
        by = {u["name"]: u for u in units}
        for k, code in self._aliases().items():
            if code in by:
                out[k] = by[code]
        L = self.store.lists
        for u in units:                                  # a placeholder with a letter after it: the same department's
            if L.placeholder(u["name"]):
                for a in ascii_uppercase:
                    if L.placeholder_unit(u["name"] + a) == u["name"]:
                        out.setdefault(_key(u["name"] + a), u)
        for k in self._depts():
            if k in out and not L.placeholder(out[k]["name"]):   # a placeholder on the board is assigned (_assign)
                out.pop(k, None)
        return out

    def _held(self, iid: int, why: str, op: str) -> None:
        r = self._tracking(iid)
        if r is not None and r["held"] == why:
            return
        with self.store.tx() as db:
            db.execute("UPDATE auto_incidents SET held = ? WHERE incident_id = ?", (why, iid))
            self.store._event(db, iid, "auto", why, op)

    def possibly(self, a: int, b: int) -> None:
        """sources.py noted these two "possibly the same" (Sources.on_possibly)."""
        with self.store.tx() as db:
            for x, y in ((a, b), (b, a)):
                db.execute("INSERT OR IGNORE INTO auto_possibly (incident_id, other_id, at) VALUES (?, ?, ?)", (x, y, self.clock()))

    def _possibly_open(self, iid: int) -> dict | None:
        """An open accepted incident this one is possibly the same as (auto_possibly), else None."""
        rows = self.store.q("SELECT i.* FROM auto_possibly p JOIN incidents i ON i.id = p.other_id WHERE p.incident_id = ? "
                            "AND i.status IN ('pending', 'active') ORDER BY i.id", (iid,))
        notices = getattr(self.cad, "notices", None)         # a notice kept up is no call already running (notices.py)
        held = notices.up() if rows and notices is not None else {}
        return next((r for r in rows if r["id"] not in held), None)

    def _apply(self, iid: int, old: dict, new: dict, label: str, live: bool = True, others=None) -> None:
        """others: the other live runs of a co-run call (_on_co_runs): what they list stays; the call closes only when
        every run is over."""
        op = f"{label} · auto"
        inc = self.store.incident(iid)
        ours = self._ours()
        units = list(new.get("units") or [])
        depts = self._depts()
        accepts = {_key(k) for k in self.cad.sources.department_accepts()}
        mine = [n for n in units if _key(n) in ours or _key(n) in accepts and self._our_dept(depts[_key(n)])]
        if inc["status"] == "queued":
            paged = self.store.one("SELECT 1 AS x FROM source_reports WHERE incident_id = ? AND source = ?", (iid, PAGING))
            same = self._possibly_open(iid)
            if same is not None:                         # a likely duplicate of a call already running: a person decides
                self._held(iid, f"Not accepted automatically: possibly the same as {same['number'] or '#' + str(same['id'])}",
                           op)
                return
            if not mine and not paged:
                return                                   # none of ours, no page: not our call (yet)
            if new.get("closed") or (new.get("times") or {}).get("in_service") is not None:
                self._held(iid, f"Not accepted automatically: {label} shows it over", op)
                return                                   # a report already over: recorded, a person decides
            if not inc["type"]:
                return                                   # a type nobody maps: a person accepts it, then it goes on
            self.store.accept(iid, op)
            self._step(iid, "accept", "county", f"Accepted ({label})", self.clock(), event_kind="accepted")
            inc = self.store.incident(iid)
            old = {}                                     # accepted by automation now: everything listed so far is new
            self._started(iid)
        if inc["status"] not in ("pending", "active"):
            return
        self._started(iid)                               # else: what was seen stays the baseline (N2, never replayed)
        self._paged(iid)
        times, otimes = new.get("times") or {}, old.get("times") or {}
        uts, outs = new.get("unit_times") or {}, old.get("unit_times") or {}
        had = set() if self._upgraded(iid, op) else set(old.get("units") or [])   # left off as a notification: new now
        fresh = [n for n in units if n not in had]
        oc = self.cad.outside.context()                  # another department's: assigned as outside units (outside.py)
        unknown = [n for n in fresh if _key(n) not in ours and _key(n) not in depts and not is_placeholder(n)
                   and not self.cad.outside.is_outside(n, oc)]
        for name in fresh:                               # a department entry: that department paged, never a unit
            if _key(name) in depts:
                t = (uts.get(name) or {}).get("dispatched") or times.get("dispatched")
                with self.store.tx() as db:
                    self.store._event(db, iid, "auto", f"{depts[_key(name)]} paged" + (f" (county {_hm(t)})" if t else ""),
                                      op, at=t or self.clock())
        if unknown:
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"{label} units not assigned: {', '.join(unknown)}", op)
        L = self.store.lists
        kept = {n for d in others or [] if not self._over(d) for n in d.get("units") or []}   # another live run's
        held = {_key(n) for n in kept}                   # (a co-run's: never released while another run lists it)
        for name in [n for n in (old.get("units") or []) if n not in units and n not in kept]:   # a placeholder unlisted
            u = ours.get(_key(name))
            if u is not None and any(ours.get(_key(n)) is u for n in [*units, *kept]):
                continue                                 # listed still, with another letter
            if u is not None and L.placeholder(u["name"]) and not self._manual(iid, f"unit:{u['name']}") \
                    and not self.county_never(iid):
                self.store.placeholder_off_call(iid, u["id"], op, f"{label} no longer lists it")
        first = sorted(fresh, key=lambda n: not (_key(n) in ours and L.placeholder(ours[_key(n)]["name"])))
        self._quiet(iid, first, op)                      # a non-emergency event: listed, never dispatched
        for name in first:                               # newly listed: dispatched at the feed's time, placeholders first
            u = ours.get(_key(name))
            if u is not None:
                t = (uts.get(name) or {}).get("dispatched") or times.get("dispatched")
                self._assign(iid, u, t, op, f"dispatched (county {_hm(t)})" if t else "dispatched (county)", again=True)
        rigs = [n for n in units if _key(n) not in depts and not is_placeholder(n)]   # apparatus only (#370)
        single = rigs[0] if len(rigs) == 1 and _key(rigs[0]) in ours and not uts.get(rigs[0]) else None
        alone: list[int] = []                            # released by the call's own in service: undone with the close
        for name in dict.fromkeys([*uts, *([single] if single else [])]):
            u = ours.get(_key(name))
            if u is None or L.placeholder(u["name"]):    # a placeholder never responds: its department's units do
                continue
            if name in uts:
                now_t, was = uts.get(name) or {}, outs.get(name) or {}
            else:
                now_t, was = times, otimes
            for k in ("responding", "on_location", "in_service"):
                t = now_t.get(k)
                if k == "in_service" and _key(name) in held:
                    continue                             # another live run lists it: it stays on (the line is the feed's)
                if t is not None and t != was.get(k) and (live or k != "in_service"):
                    sid = self._unit_step(iid, u, FEED_STATUS[k], t, op, "county", k)
                    if sid and k == "in_service" and name not in uts:
                        alone.append(sid)
        if others is not None:                           # a co-run: only its own end, once
            if self._over(new) and not self._over(old) or self._ended(new) and not self._ended(old):
                if any(not self._over(d) for d in others):
                    if live and self._ended(new):        # (one that only dropped off the list releases nothing)
                        t = times.get("in_service") or self.clock()
                        self._run_over(iid, t, op, label, units, [d for d in others if not self._over(d)])
                else:
                    every = list(dict.fromkeys([*units, *(n for d in others for n in d.get("units") or [])]))
                    self._county_end(iid, [new, *others], op, label, live, every, alone)
        elif self._over(new):
            self._county_end(iid, [new], op, label, live, units, alone)

    def _started(self, iid: int) -> None:
        with self.store.tx() as db:
            db.execute("UPDATE auto_incidents SET started_at = ? WHERE incident_id = ? AND started_at IS NULL", (self.clock(), iid))

    def accepted(self, iid: int, operator: str = "") -> None:
        """A person accepted it (any mode): automation goes on from what was seen, never replaying its times (N2). In
        60 Control mode a tracked incident's units the feed lists now (while it waited for a person: held, or a type
        nobody maps) are dispatched as the feed has them, at its dispatched time; their statuses come with the feed's
        next changes and the radio (M2)."""
        try:
            with self._lock:
                self._started(iid)
                if self.mode() == "60control" and self.tracked(iid):
                    self._dispatch_listed(iid)
        except Exception as e:  # noqa: BLE001 - the accept stands whatever this does
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
        self.sweep()

    def note_early(self, db, iid: int) -> None:
        """In the accept's own write (Store.accept), so neither a report that lands with it nor a restart comes between:
        a page's event accepted by a person in 60 Control mode, no feed report yet: kept, for the one to come (_early).
        Never raises (the accept stands)."""
        try:
            if self.mode() == "60control" and self._tracking(iid) is None \
                    and self.store.incident(iid)["source"] == PAGE_SOURCE:
                db.execute("INSERT OR IGNORE INTO auto_early (incident_id, at) VALUES (?, ?)", (iid, self.clock()))
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")

    def on_radio_text(self, tid: str) -> None:
        """A transcript: 60 Control sending all mutual aid back (mareturn.py), and every other unit sent back with
        none named (grouprelease.py). Never raises."""
        try:
            with self._lock:
                if self.mode() == "60control":
                    self.ma.on_radio(tid)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: mutual aid returned: {type(e).__name__}")
        try:
            with self._lock:
                if self.mode() == "60control":
                    self.group.on_radio(tid)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: group release: {type(e).__name__}")
        try:
            with self._lock:
                self.talking.sweep(heard=True)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: radio responding: {type(e).__name__}")

    def before_words(self) -> None:
        """A transcript is about to be read: a status taken on the sound alone that its words speak against is taken
        back first (talking.py). Never raises."""
        try:
            with self._lock:
                self.talking.yield_()
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: radio responding: {type(e).__name__}")

    def radio_responding(self, iid: int, sid: int, responding: bool, operator: str = "") -> dict:
        """POST /api/cad/incident/<id>/radio-responding: "E61 talked with 60 Control: responding?" answered."""
        with self._lock:
            out = self.talking.answer(iid, sid, responding, operator)
        if responding:
            self.cad.radiolog.units_soon(iid)
            self.sweep()
        return out

    def _after_back(self, iid: int) -> None:
        """A unit back on its call by the radio (grouprelease.py)."""
        self.store.staffed(iid, "Radio · auto")
        self.cad.radiolog.units_soon(iid)

    def ma_return(self, iid: int, sid: int, release: bool, operator: str = "") -> dict:
        """POST /api/cad/incident/<id>/ma-return: the offered release taken or dismissed."""
        with self._lock:
            out = self.ma.answer(iid, sid, release, operator)
        if release:
            self.recheck_close([iid])                    # the last unit off a call that waits to close (#311 N1)
            self.cad.radiolog.units_soon(iid)
            self.sweep()
        return out

    def just_put(self, iid: int, uid: int) -> bool:
        """On this call since a moment ago by automation (never a person's): a person's "Add unit" made meanwhile is the
        same thing said twice, not an error."""
        return self.store.one("SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND "
                              "a.cleared_at IS NULL AND a.assigned_at >= ? AND NOT EXISTS (SELECT 1 FROM hand_rigs h "
                              "WHERE h.assignment_id = a.id)", (iid, uid, self.clock() - JUST_S)) is not None

    def add_heard(self, iid: int, uid: int, status: str, operator: str) -> None:
        """That "Add unit" (responding, on location) for a unit automation had just put on: the person's status, forward
        only; theirs from now on."""
        u = self.store.unit(uid)
        if self._rank(status) > self._rank(u["status"]):
            self.store.set_unit_status_on(uid, status, iid, operator, by=PERSON)
        else:
            self.store.assign(iid, [uid], operator, by=PERSON)      # already on: only firm, and a person's

    def _note_reports(self, iid: int) -> None:
        try:
            with self._lock:
                self.full.note_reports(iid)
        except Exception as e:  # noqa: BLE001 - the report stands whatever this does
            self.log(f"CAD: full department: {type(e).__name__}")

    def sweep(self) -> None:
        """The full department rigs looked at again (fulldept.py), and the calls our units are all back from
        (autorelease.py): after anything that may change them, and on the sources' ticker (no page yet; a restart; a
        close that is due). Never raises."""
        try:
            with self._lock:
                self.full.sweep()
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: full department: {type(e).__name__}")
        try:
            with self._lock:
                self.talking.sweep()
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: radio responding: {type(e).__name__}")
        try:
            with self._lock:
                self.rel.sweep()
                if self.rel.settled():                   # (what the station sent meanwhile goes first)
                    self._unapplied()
                    self._waited()
                    self._asked_before()
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: automatic close: {type(e).__name__}")

    def _unapplied(self) -> None:
        """A close the hub stored and died before applying (an unchanged report isn't sent again): applied now, once,
        as it would have been. One stored under PCFD dispatching, or with a spell of it since, counts as had."""
        if not self._sure_60():
            return                                       # PCFD now, or not known: looked at again
        for r in self.store.q("SELECT a.incident_id AS id, a.seen, a.seen_src FROM auto_incidents a JOIN incidents i ON "
                              "i.id = a.incident_id WHERE a.tracked_at IS NOT NULL AND i.status IN ('pending', 'active')"):
            try:
                iid = r["id"]
                src = self._best(iid)[2]
                rows = self.store.q("SELECT ref, data, updated_at FROM source_reports WHERE incident_id = ? AND source = ? "
                                    "AND merged_into = ''", (iid, src))
                had = {x["ref"]: x["seen"] for x in self.store.q("SELECT ref, seen FROM auto_runs WHERE incident_id = ?", (iid,))}
                late = []
                for x in rows:
                    d = json.loads(x["data"] or "{}")
                    done = had.get(x["ref"]) if len(rows) > 1 else r["seen"]
                    if self._ended(d) and json.loads(done or "{}") != d \
                            and self._new_end(iid, (d.get("times") or {}).get("in_service")):
                        late.append((x, d))
                if not late:
                    continue
                if any(self._pcfd_at(x["updated_at"]) or self._pcfd_since(x["updated_at"]) for x, _ in late):
                    self._applied(iid, [json.loads(x["data"] or "{}") for x in rows], had_only=True)
                    continue
                self._on_feed(iid)
            except Exception as e:  # noqa: BLE001 - one call's fault never stops the others
                self.log(f"CAD: automatic close: {type(e).__name__}")

    def _waited(self) -> None:
        """A close that came while a PCFD card was merged in, the card since unmerged: applied now, once, as a stored
        close is (not after a spell of PCFD dispatching)."""
        for r in self.store.q("SELECT a.incident_id AS id FROM auto_waiting w JOIN auto_incidents a ON a.incident_id = "
                              "w.incident_id JOIN incidents i ON i.id = a.incident_id WHERE a.tracked_at IS NOT NULL AND "
                              "i.status IN ('pending', 'active')"):
            iid = r["id"]
            try:
                if self.county_never(iid):
                    continue
                _, label, src = self._best(iid)
                rows = self.store.q("SELECT data, updated_at FROM source_reports WHERE incident_id = ? AND source = ? "
                                    "AND merged_into = ''", (iid, src))
                reports = [json.loads(x["data"] or "{}") for x in rows]
                with self.store.tx() as db:
                    db.execute("DELETE FROM auto_waiting WHERE incident_id = ?", (iid,))
                if not reports or not all(self._ended(d) for d in reports):
                    continue
                if any(self._pcfd_at(x["updated_at"]) or self._pcfd_since(x["updated_at"]) for x in rows):
                    self._applied(iid, reports, had_only=True)
                    continue
                self._county_end(iid, reports, f"{label} · auto", label, self._seen_open(iid, src, reports[0]),
                                 [n for d in reports for n in d.get("units") or []])
                self._applied(iid, reports)
            except Exception as e:  # noqa: BLE001 - one call's fault never stops the others
                self.log(f"CAD: automatic close: {type(e).__name__}")

    def _ruler_changed(self, iid: int, data: dict, label: str, live: bool) -> None:
        """A new feed rules a tracked incident: queued, it is taken as any first report; pending or active, its listed
        units are dispatched (unless its report is already over) and its in service (or closed) runs the close, with
        no times replayed. A report never seen open (live False) only asks "close?"."""
        status = self.store.incident(iid)["status"]
        if status == "queued":
            self._apply(iid, {}, data, label, live)
            return
        if status not in ("pending", "active"):
            return
        self._started(iid)                               # when automation took it, if not before
        if not self._over(data):
            self._dispatch_listed(iid)
        else:
            self._county_end(iid, [data], f"{label} · auto", label, live, data.get("units") or [])

    def _ask_close(self, iid: int, t: float, op: str, label: str) -> None:
        """The end of a report never seen open here: "close?" for a person (one click), never closed by itself."""
        if self._manual(iid, "close") or self.store.incident(iid)["status"] not in ("pending", "active"):
            return
        if self._held_open(iid, t, op, label):
            return
        ref = f"ask:{t}"
        if not self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'close?' AND ref = ?", (iid, ref)):
            self._step(iid, "close?", "county", f"{label} in service {_hm(t)}: close?", t, ref=ref, own_event=True,
                       operator=op)

    def on_gone(self, iid: int, at: float, label: str) -> None:
        """The feed stopped listing a report still open here (Sources.on_seen): its close may never come (the feed's
        own close lost), so a tracked call left pending or active asks "close?" (one click), never closing by itself.
        Never raises."""
        try:
            with self._lock:
                if self.mode() != "60control" or not self.tracked(iid) or self._manual(iid, "close") \
                        or self.county_never(iid):
                    return
                if self.store.incident(iid)["status"] not in ("pending", "active") or self.close_pending(iid) is not None:
                    return                           # (a close already waiting for its units: it goes ahead as it was)
                if self._held_open(iid, at, f"{label} · auto", label, gone=True):
                    return
                ref = f"ask:gone:{at}"
                if not self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'close?' AND ref = ?",
                                      (iid, ref)):
                    self._step(iid, "close?", "county", f"{label} no longer lists it: close?", at, ref=ref, own_event=True,
                               operator=f"{label} · auto")
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")

    def _dispatch_listed(self, iid: int) -> None:
        data, label = self._feed(iid)
        if not data or self.store.incident(iid)["status"] not in ("pending", "active"):
            return
        ours, op = self._ours(), f"{label} · auto"
        times, uts = data.get("times") or {}, data.get("unit_times") or {}
        L = self.store.lists
        self._quiet(iid, data.get("units") or [], op)    # a non-emergency event: listed, never dispatched
        for name in sorted(data.get("units") or [], key=lambda n: not (_key(n) in ours and L.placeholder(ours[_key(n)]["name"]))):
            u = ours.get(_key(name))
            if u is not None:                            # placeholders first
                t = (uts.get(name) or {}).get("dispatched") or times.get("dispatched")
                self._assign(iid, u, t, op, f"dispatched (listed by {label}" + (f" {_hm(t)})" if t else ")"))

    def _paged(self, iid: int) -> None:
        r = self._tracking(iid)
        if r is None or r["paged_at"] is not None:
            return
        if self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'paged'", (iid,)):
            return                                       # recorded before (a person's undo sticks: L1)
        p = self.store.one("SELECT MIN(first_seen) AS t FROM source_reports WHERE incident_id = ? AND source = ?", (iid, PAGING))
        if not p or p["t"] is None:
            return
        with self.store.tx() as db:
            db.execute("UPDATE auto_incidents SET paged_at = ? WHERE incident_id = ?", (p["t"], iid))
        self._step(iid, "paged", "radio", f"Paged {_hm(p['t'])}", p["t"], own_event=True, operator="Paging · auto")

    # -- one step --------------------------------------------------------------------------------------------------

    def _step(self, iid: int, kind: str, source: str, text: str, at: float, unit: dict | None = None, prev: str = "",
              status: str = "", col: str = "", ref: str = "", event_kind: str = "", own_event: bool = False,
              operator: str = "") -> int:
        with self.store.tx() as db:
            return self._step_in(db, iid, kind, source, text, at, unit, prev, status, col, ref, event_kind, own_event,
                                 operator)

    def _step_in(self, db, iid: int, kind: str, source: str, text: str, at: float, unit: dict | None = None,
                 prev: str = "", status: str = "", col: str = "", ref: str = "", event_kind: str = "",
                 own_event: bool = False, operator: str = "") -> int:
        """_step inside the caller's transaction."""
        eid = None
        if own_event:
            self.store._event(db, iid, "auto", text, operator, at=at)
            eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
        elif event_kind:
            q = "SELECT MAX(id) FROM events WHERE incident_id = ? AND kind = ?" + (" AND unit_id = ?" if unit else "")
            eid = db.execute(q, (iid, event_kind, *([unit["id"]] if unit else []))).fetchone()[0]
        cur = db.execute("INSERT INTO auto_steps (incident_id, at, made_at, kind, source, unit, unit_id, prev, status, col, "
                         "ref, text, event_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (iid, at, self.clock(), kind, source, unit["name"] if unit else "", unit["id"] if unit else None,
                          prev, status, col, ref, text, eid))
        return cur.lastrowid

    def _on_here(self, iid: int, uid: int) -> dict | None:
        return self.store.one("SELECT * FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NULL", (iid, uid))

    def _quiet(self, iid: int, names, op: str) -> None:
        """Units of ours a feed lists (or a page names) on a non-emergency event (a notification and its subtypes, a
        drill there: Lists.is_emergency): never dispatched by automation, said once on the timeline; a person attaches
        them if they are needed (as by hand: "Non-emergency: attach units, no dispatch")."""
        if not self._notif_held(iid):
            return
        ours = self._ours()
        said = {n for r in self._quiet_lines(iid) for n in r["text"][len(QUIET):].split(", ")}
        names = [n for n in dict.fromkeys(ours[_key(x)]["name"] for x in names or () if _key(x) in ours)
                 if n not in said and self._on_here(iid, ours[_key(n)]["id"]) is None]   # each unit once; one on it: not
        if names:
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", QUIET + ", ".join(names), op)

    def _notif_held(self, iid: int) -> bool:
        """A notification (the Notification type, any subtype: a drill moved under it) that is non-emergency: automation
        never dispatches to it (_quiet, _assign, a radio's responding). Other non-emergency events keep today's rule:
        the units the feed lists go on (the admin, 2026-11-21). A rule making it an emergency (*/DRILL) brings it back."""
        inc = self.store.incident(iid)
        return not inc["emergency"] and self.store.lists.is_notification(inc["type"])

    def _quiet_lines(self, iid: int) -> list[dict]:
        return self.store.q("SELECT text FROM events WHERE incident_id = ? AND kind = 'auto' AND substr(text, 1, ?) = ?",
                            (iid, len(QUIET), QUIET))

    def _upgraded(self, iid: int, op: str) -> bool:
        """A non-emergency event whose units were left off (_quiet) is an emergency now (the feed's type, or a
        person's): once, True, so the units listed now are taken as new (dispatched, by the usual rules)."""
        if self._notif_held(iid) or not self._quiet_lines(iid):
            return False
        if self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind = 'auto' AND text = ?", (iid, UPGRADED)):
            return False
        with self.store.tx() as db:
            self.store._event(db, iid, "auto", UPGRADED, op)
        return True

    def _assign(self, iid: int, u: dict, t: float | None, op: str, verb: str, again: bool = False,
                sent: str = "") -> bool:
        """again: the feed newly lists it now (not a repeat): a department's placeholder released here before comes
        back only then, and only while none of its department's units has signed on there (an en route or on location
        time, ever): units merely dispatched don't keep it off. Never after a person freed it (manual_edits), but for
        a rig of ours the county sends again (sent: autorelease.sent_again's word for it, when asked already)."""
        L = self.store.lists
        if self._notif_held(iid):
            return False                                 # a notification (non-emergency): never dispatched (_quiet)
        u = self.store.unit(u["id"])
        ph = L.placeholder(u["name"])
        if ph:                                           # not a rig: may be on several calls at once (only this one counts)
            u = dict(u, incident_id=iid if self._on_here(iid, u["id"]) else None)
        if u["incident_id"] == iid and not ph:
            self.store.full_firm(iid, u["id"])           # listed or named: really on it
            self.store.app_dispatched(iid, u["id"], t, op)
            if again:
                self.talking.reaffirmed(iid, [u["name"]], op)
        sent = sent or (self.rel.sent_again(iid, u) if again else "")    # after its release (autorelease.py)
        if (self._manual(iid, f"unit:{u['name']}") and not sent) or u["incident_id"] == iid:
            return u["incident_id"] == iid
        if ph and self.store.dept_signed_on(iid, u["name"]):
            return False                                 # its department's unit signed on here (ever): nothing to hold
        if self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND NOT "
                          f"{app_left('a')}", (iid, u["id"])):
            if not (ph and again) and not sent and not self.store.full_dropped(iid, u["id"]):
                # (a placeholder re-listed: dept_signed_on checked above; a rig the full department rule took off)
                return False                             # was on it and cleared: never put back by automation (H1)
        page = op.startswith("Paging")
        # (a rig only assumed there moves to where it is wanted; never one a page asked for by kind for another town)
        # (one only the app put there yields too: the county or a page has it here)
        if u["incident_id"] and (not u.get("assumed") or page and self.full.lent(iid, u["name"])) and not self.store.one(
                f"SELECT 1 AS x FROM assignments a WHERE a.unit_id = ? AND a.cleared_at IS NULL AND {app_only('a')}",
                (u["id"],)):
            other = self.store.incident(u["incident_id"])
            if other["status"] in OPEN:
                text = f"{u['name']} on {other['number'] or '#' + str(other['id'])}: not moved"
                if not sent or not self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND text = ?", (iid, text)):
                    with self.store.tx() as db:          # (a list that flaps: said once)
                        self.store._event(db, iid, "auto", text, op)
                return False
        try:                                             # out of service: refused, a notice instead (sizeup/cad/oos.py)
            self.store.assign(iid, [u["id"]], op, verb=verb, by="page" if page else "county",
                              cause=oos_cause("page" if page else "county",
                                              "named on the page" if page else f"{op.removesuffix(' · auto')} lists it",
                                              "dispatched", incident_id=iid))
        except OosLocked:
            return False
        a = self._on_here(iid, u["id"])
        if a is not None and t:
            with self.store.tx() as db:
                db.execute("UPDATE assignments SET dispatched_at = ? WHERE id = ?", (t, a["id"]))
                self.store.dispatch_not_after_status(db, a["id"])
        self._step(iid, "assign", "county", f"{u['name']} {verb}", t or self.clock(), unit=u, prev=u["status"],
                   status=L.status_for("dispatched"), col="dispatched_at", event_kind="status", ref=sent)
        return True

    def _code(self, intent: str) -> str:
        return self.cad.hints.status_for(intent)

    def _rank(self, status: str) -> int:
        L = self.store.lists
        if status == L.command_status:
            return 4
        return RANK.get(L.role(status), 0)

    def _unit_step(self, iid: int, u: dict, intent: str, t: float, op: str, source: str, ref: str) -> int | None:
        """A unit's status from the feed's time: only a unit on this incident now, forward only against this
        assignment's own times and its status (H1: never (re)assigns; a late time never undoes a later step)."""
        L = self.store.lists
        if intent == "enroute" and source == "county":
            self._county_left(iid, u["id"], t)

        def person():                                    # a person's, but for its release after what they did
            return not self.rel.after_person(iid, u["name"], t) if intent == "free" else self._manual(iid, f"unit:{u['name']}")
        if person() or (intent == "free" and source == "county" and self.county_never(iid)):
            return
        code = self._code(intent)
        if not code:
            return
        u = self.store.unit(u["id"])
        a = self._on_here(iid, u["id"])
        if a is None or u["incident_id"] != iid:
            return                                       # not on it (never was, or cleared): nothing to move
        if source == "county":
            self.store.app_heard(iid, u["id"])           # any time of the county's: really on it
        if intent == "enroute" and (a["enroute_at"] is not None or a["onscene_at"] is not None):
            return
        if intent == "onscene" and a["onscene_at"] is not None:
            return
        if intent != "free" and self._rank(code) <= self._rank(u["status"]):
            return                                       # already there, or further along
        col = COLS.get(L.role(code), "")
        fresh = bool(col) and a.get(col) is None
        if person():
            return                                       # re-checked just before the write (L4)
        try:
            code = self.store.set_unit_status(u["id"], code, op, why=f"{WHY.get(source, 'County')} {_hm(t)}", by=source,
                                              release=intent == "free", cause=oos_cause(
                                                  source, f"{op.removesuffix(' · auto')}: {L.status_phrase(code)} {_hm(t)}",
                                                  intent, incident_id=iid))["status"]
        except OosLocked:
            return None                                  # out of service: a notice instead (sizeup/cad/oos.py)
        if fresh:
            with self.store.tx() as db:
                db.execute(f"UPDATE assignments SET {col} = ? WHERE id = ?", (t, a["id"]))
                self.store.dispatch_not_after_status(db, a["id"])
        return self._step(iid, "status", source, f"{u['name']} {L.status_phrase(code, u['name'], u['board'])}", t, unit=u,
                          prev=u["status"], status=code, col=col if fresh else "", ref=ref, event_kind="status")

    def _county_left(self, iid: int, uid: int, t: float) -> None:
        """A unit already Responding with no en route time (set by hand, the app or the radio): the county's time is
        kept, and nothing else: no step, no event, no status. Not an earlier trip's time, and never one a person took
        back by undoing."""
        u, a = self.store.unit(uid), self._on_here(iid, uid)
        if a is None or u["incident_id"] != iid or u["status"] != self._code("enroute") or a["enroute_at"] is not None \
                or a["onscene_at"] is not None:
            return
        since = a["dispatched_at"]
        # (one the app put on may have been elsewhere at its dispatch time: as one with none)
        if since is None or self.store.one("SELECT 1 AS x FROM app_units WHERE assignment_id = ?", (a["id"],)):
            last = self.store.one(f"SELECT MAX(a.cleared_at) AS at FROM assignments a WHERE a.unit_id = ? AND NOT "
                                  f"{app_left('a')}", (uid,))["at"]
            since = max(self.store.incident(iid)["created_at"], last or 0, since or 0)
        if t < since:
            return
        if self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND unit_id = ? AND col = 'enroute_at' "
                          "AND undone_at IS NOT NULL AND made_at >= ?", (iid, uid, since)):
            return
        with self.store.tx() as db:
            db.execute("UPDATE assignments SET enroute_at = ? WHERE id = ?", (t, a["id"]))
            self.store.dispatch_not_after_status(db, a["id"])
        self.store.app_heard(iid, uid)

    def _close(self, iid: int, t: float | None, op: str, label: str, listed, alone=()) -> None:
        """The county closed it (the head's "close"): closed, COMPLETE, everything on it released, one undo. The units
        it lists are released first, each its own step (they are, too, when hydrants keep the call open), then the rest
        with the call. t: its in-service time (None: it gave none). alone: this report's steps that already released a
        unit by the call's own in service: undone with the close."""
        if not self._sure_60() or self.county_never(iid):
            return
        inc = self.store.incident(iid)
        if inc["status"] not in ("pending", "active"):
            return
        marked = self._marked_at(iid, "close")           # a person reopened it: only a close newer than that
        if marked is not None and (t is None or t <= marked):
            return
        at = t or self.clock()
        why, everyone = self._hold_reason(iid, at)
        if everyone and self._said(iid, self._held_line(at, label, why)):
            return                                       # that close had its turn: what a person put on since stays
        was = self.store.q("SELECT id FROM assignments WHERE incident_id = ? AND cleared_at IS NULL", (iid,))
        try:                                             # full department rigs never heard from: taken off as such
            released = self.full.release(iid, at, op, label)
        except Exception as e:  # noqa: BLE001 - the county's close goes on whatever this does
            self.log(f"CAD: full department: {type(e).__name__}")
            released = []                                # (the close releases them)
        released = [*alone, *released, *self._release_listed(iid, at, op, label, listed)]
        if self._held_open(iid, at, op, label):          # the call stays open
            if everyone:
                with self.store.tx() as db:              # its Until closes it (_county_held)
                    db.execute("UPDATE auto_incidents SET county_held = 1 WHERE incident_id = ?", (iid,))
                self._release_rest(iid, at, op, label)
            return
        said = f"Closed: {label} in service {_hm(t)}" if t else f"Closed: {label} shows it closed"
        self._end_call(iid, at, op, "county", said, released, said)
        with self.store.tx() as db:                      # their time on it ends at the county's, never before their own
            for a in was:
                db.execute("UPDATE assignments SET cleared_at = MAX(?, COALESCE(dispatched_at, 0), COALESCE(enroute_at, 0), "
                           "COALESCE(onscene_at, 0)) WHERE id = ? AND cleared_at IS NOT NULL",
                           (min(at, self.clock()), a["id"]))
        self.cad.radiolog.units_soon(iid)

    def _release_listed(self, iid: int, t: float, op: str, label: str, listed) -> list[int]:
        """The units the county lists that no person moved since, and the placeholders: released, each a step (-> them).
        What a person moved stays for the close itself."""
        steps: list[int] = []
        ours = self._ours()
        L = self.store.lists
        keys = {_key(n) for n in listed or []}
        for r in self.store.q("SELECT u.id, u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                              "WHERE a.incident_id = ? AND a.cleared_at IS NULL ORDER BY a.id", (iid,)):
            if L.placeholder(r["name"]):                 # listed or not: off this call (its other calls keep it)
                if not self._manual(iid, f"unit:{r['name']}"):
                    u = self.store.unit(r["id"])
                    if self.store.placeholder_off_call(iid, r["id"], op, f"{label} in service"):
                        steps.append(self._step(iid, "status", "county", f"{r['name']} off this call", t, unit=u,
                                   prev=L.status_for("dispatched"), status=self.store.unit(r["id"])["status"],
                                   ref="in_service"))
            elif any(ours.get(k, {}).get("id") == r["id"] for k in keys):
                sid = self._unit_step(iid, self.store.unit(r["id"]), "free", t, op, "county", "in_service")
                if sid:
                    steps.append(sid)
        return steps

    def _release_rest(self, iid: int, t: float, op: str, label: str) -> None:
        """A notice held until its time: what is still on it (a person's, unlisted) comes off too, each a step."""
        L = self.store.lists
        for r in self.store.q("SELECT * FROM assignments WHERE incident_id = ? AND cleared_at IS NULL ORDER BY id", (iid,)):
            u = self.store.unit(r["unit_id"])
            if L.placeholder(u["name"]):
                if self.store.placeholder_off_call(iid, u["id"], op, f"{label} in service"):
                    self._step(iid, "status", "county", f"{u['name']} off this call", t, unit=u,
                               prev=L.status_for("dispatched"), status=self.store.unit(u["id"])["status"], ref="in_service")
            else:
                self.rel._free(iid, u, r, t, "county", op, f"{label} in service {_hm(t)}", "in service", "in_service")
        self.cad.radiolog.units_soon(iid)

    def _blocking(self, iid: int, skip_assumed: bool = False) -> list[str]:
        return [r["name"] for r in self.store.q(
            "SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.incident_id = ? AND a.cleared_at IS NULL "
            f"AND NOT {app_only('a')} "                  # (one only the app put on never holds a close)
            + (f"AND NOT {assumed('a')} " if skip_assumed else "") + "ORDER BY a.id", (iid,))]

    def _do_close(self, iid: int, t: float, op: str, label: str, released=(), source: str = "county", text: str = "") -> None:
        """A close that waited, or a timer's (autorelease.py; source, text): never one a person reopened."""
        if self._manual(iid, "close") or self.county_never(iid) or self._held_open(iid, t, op, label):
            return
        self._end_call(iid, t, op, source, text or f"Closed: {label} in service {_hm(t)}", released)

    def _end_call(self, iid: int, t: float, op: str, source: str, text: str, released=(), why: str = "") -> None:
        """Closed; the step remembers what was on it, the units the close released and those released by steps of their
        own (released), so one undo of the close puts them all back (round 3). why: the timeline's line."""
        codes = self.store.lists.disposition_codes
        disp = "COMPLETE" if "COMPLETE" in codes else codes[0]
        now = self.clock()
        with self.store.tx() as db:                      # what the close releases, to put back on an undo
            if db.execute("SELECT status FROM incidents WHERE id = ?", (iid,)).fetchone()["status"] not in ("pending", "active"):
                return                                   # closed meanwhile
            left = [{"unit_id": r["id"], "status": r["status"]} for r in self.store._left_on(db, iid)]
            on = [dict(r) for r in db.execute(
                "SELECT a.id AS aid, a.unit_id, u.status FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                "a.incident_id = ? AND a.cleared_at IS NULL ORDER BY a.id", (iid,)).fetchall()]
            gone = [r["unit"] for x in released if why and (r := db.execute(
                "SELECT unit FROM auto_steps WHERE id = ?", (x,)).fetchone())]
            self.store.close_in(db, iid, disp, op, now, why=why, also=gone)
            db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE incident_id = ? AND kind = 'close' AND "
                       "undone_at IS NULL", (now, op, iid))    # (one before: reopened since)
        self._step(iid, "close", source, text, t, event_kind="closed",
                   ref=json.dumps({"left": left, "released": list(released), "on": on}))

    def _shown_open(self, iid: int, old: dict, new: dict, label: str) -> None:
        """The county shows the event open again after its close, once per call: the call opens again with all that the
        close released back on it (as its undo would, none of it marked a person's), and a unit of ours it newly lists
        goes on (as after a timer's close: autorelease._again)."""
        if not (self._ended(old) and not self._over(new)) or not self._sure_60() or self._manual(iid, "close") \
                or self.store.incident(iid)["status"] != "closed":
            return
        s = self.store.one("SELECT * FROM auto_steps WHERE incident_id = ? AND kind = 'close' AND source = 'county' AND "
                           "undone_at IS NULL", (iid,))
        if s is None or self.rel._reopened(iid) is not None or self._notif_held(iid):
            return
        ref = json.loads(s["ref"] or "{}")
        took = {r["unit_id"] for r in ref.get("on") or []} | {r["unit_id"] for r in self.store.q(
            "SELECT unit_id FROM auto_steps WHERE id IN (%s)" % ",".join(str(int(x)) for x in ref.get("released") or [0]))}
        ours, L, uts = self._ours(), self.store.lists, new.get("unit_times") or {}
        go, left = [], set()                             # left: the county still has it in service
        for name in new.get("units") or []:
            u = ours.get(_key(name))
            if u is None:
                continue
            if (uts.get(name) or {}).get("in_service") is not None:
                left.add(u["id"])
                continue
            u = self.store.unit(u["id"])
            if L.role(u["status"]) == "oos" or (u["incident_id"] not in (None, iid) and not L.placeholder(u["name"])):
                continue
            if u["id"] not in took and not (self._manual(iid, f"unit:{u['name']}") or self.store.one(
                    f"SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND NOT {app_left('a')}",
                    (iid, u["id"]))):
                go.append((name, u))
        if not go and not took:
            return
        op = f"{label} · auto"
        self.store.reopen(iid, op)
        with self.store.tx() as db:                      # done with: the county may close it again, at any time
            db.execute("UPDATE auto_steps SET kind = 'close-past', undone_at = ?, undone_by = ? WHERE id = ?",
                       (self.clock(), op, s["id"]))
            db.execute("UPDATE auto_incidents SET ended = NULL, county_held = NULL WHERE incident_id = ?", (iid,))
        self._restore(iid, s, op, person=False, skip=left)
        self.store.staffed(iid, op)
        for name, u in go:
            t = (uts.get(name) or {}).get("dispatched")
            self._assign(iid, u, t, op, f"dispatched (county {_hm(t)})" if t else "dispatched (county)", again=True,
                         sent="reopened")

    def _asked_before(self) -> None:
        """A "County in service: close? (still on it: ...)" asked before the county's close became the last word: once,
        closed when its report is still there and closed (never in PCFD mode, nor later for one seen in it)."""
        for s in self.store.q("SELECT s.* FROM auto_steps s JOIN incidents i ON i.id = s.incident_id AND i.status IN "
                              "('pending', 'active') WHERE s.kind = 'close?' AND s.source = 'county' AND s.ref GLOB '[0-9]*'"):
            r = self._row()
            if r is not None and self._mode_of(r) == "60control" and not self._sure_60():
                return                                   # can't be read: looked at again
            iid = s["incident_id"]
            with self.store.tx() as db:                  # ("kept:": it stays a question recheck_close may answer)
                db.execute("UPDATE auto_steps SET ref = ? WHERE id = ?", (f"kept:{s['ref']}", s["id"]))
            data, label, src = self._best(iid)
            reports = self.store.q("SELECT data, gone_at FROM source_reports WHERE incident_id = ? AND source = ? AND "
                                   "merged_into = ''", (iid, src))
            if data is None or not self.tracked(iid) or not all(
                    x["gone_at"] is None and self._ended(json.loads(x["data"] or "{}")) for x in reports):
                continue
            t = (data.get("times") or {}).get("in_service") or s["at"]
            self._close(iid, t, f"{label} · auto", label, data.get("units") or [])

    def _hold_reason(self, iid: int, at: float | None = None) -> tuple[str, bool]:
        """Held open: why the county's close leaves this call open, as the timeline words it after "kept open" ("":
        nothing holds it), and whether every unit on it comes off all the same (else only the ones listed). The one
        place for a reason to hold. at: the timeline line's own time, so it reads the same when said again."""
        notices = getattr(self.cad, "notices", None)
        why = notices.why_held(iid, at) if notices is not None else ""
        if why:                                          # a notice still out (notices.py, the one place that says so)
            return why, True
        notif = getattr(self.cad, "notif", None)
        n = notif.held(iid) if notif is not None else 0
        if n:                                            # its hydrants back in service close it or ask then
            return f"({n} hydrant{'' if n == 1 else 's'} OOS)", False
        return "", False

    def _held_line(self, t: float, label: str, why: str, gone: bool = False) -> str:
        return f"{label} {'no longer lists it' if gone else f'in service {_hm(t)}'}: kept open {why}"

    def _said(self, iid: int, text: str) -> bool:
        return self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind = 'auto' AND text = ?",
                              (iid, text)) is not None

    def _held_open(self, iid: int, t: float, op: str, label: str, gone: bool = False) -> bool:
        """True: something holds it (_hold_reason): neither closed nor asked, said once on its timeline."""
        why, everyone = self._hold_reason(iid, t)
        if not why:
            return False
        if everyone and not gone:                        # remembered: its time closes it (never on a drop off the list)
            self.cad.notices.hold(iid)
        text = self._held_line(t, label, why, gone)
        if not self._said(iid, text):
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", text, op, at=t)
                if everyone:                             # a question asked before it was held goes away
                    db.execute("UPDATE auto_steps SET kind = 'asked' WHERE incident_id = ? AND kind = 'close?' AND "
                               "source = 'county'", (iid,))
        return True

    def _county_held(self, iid: int) -> bool:
        """The county's close (never a drop off its list) found it held until its time: the Until closes it though a
        unit was once sent (Store.expire_until)."""
        notices = getattr(self.cad, "notices", None)
        return bool((self._tracking(iid) or {}).get("county_held")) or (notices is not None and notices.held(iid))

    def close_pending(self, iid: int) -> dict | None:
        """The latest "close?" on an open incident not closed by automation since: the step, else None."""
        inc = self.store.one("SELECT status FROM incidents WHERE id = ?", (iid,))
        if not inc or inc["status"] not in ("pending", "active") or self._manual(iid, "close"):
            return None
        if self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'close'", (iid,)):
            return None
        return self.store.one("SELECT * FROM auto_steps WHERE incident_id = ? AND kind = 'close?' ORDER BY id DESC LIMIT 1", (iid,))

    def holds_active(self, iid: int) -> bool:
        """An active event with no unit left on it that automation still has (Store.settle_unstaffed leaves it active
        for now): 60 Control mode, a tracked incident, and either its close is waiting ("close?": the feed's in service
        came and automation closes it; never an "ask:" one, a person's), or the feed's report is still live (listed
        by the county: no gone_at, not over) and lists one of our units
        that was on this call, no in-service time for it, and no person took it off (manual_edits): the county still
        has it there, and its in service (or the radio) settles the call. Never raises (False on a fault)."""
        try:
            if self.mode() != "60control" or not self.tracked(iid):
                return False
            s = self.close_pending(iid)
            if s is not None and not str(s["ref"]).startswith(ASK):   # automation's close comes; an "ask:" one is a
                return not str(s["ref"]).startswith("ask:")           # person's, any time
            if self.rel.closing(iid):
                return True                              # mutual aid, our units back: closed in a moment
            r = self.store.one("SELECT gone_at FROM source_reports WHERE incident_id = ? AND source != ? "
                               "AND merged_into = '' ORDER BY rank, first_seen LIMIT 1", (iid, PAGING))
            if r is not None and r["gone_at"] is not None:
                return False                             # the county stopped listing it: nothing will settle it
            data, _ = self._feed(iid)
            if not data or self._over(data):
                return False
            ours, uts = self._ours(), data.get("unit_times") or {}
            for name in data.get("units") or []:
                u = ours.get(_key(name))
                if u is None or (uts.get(name) or {}).get("in_service") is not None:
                    continue
                if self._manual(iid, f"unit:{u['name']}"):
                    continue
                if self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND "
                                  f"NOT {app_only('a')} LIMIT 1", (iid, u["id"])):
                    return True
            return False
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
            return False

    def recheck_close(self, iids) -> None:
        """A unit cleared off these incidents (the radio, the board, by hand): a pending close goes ahead once no unit is
        left on it (60 Control mode, a tracked incident). Never raises."""
        try:
            with self._lock:
                if self.mode() != "60control":
                    return
                for iid in {i for i in iids if i}:
                    s = self.close_pending(iid)
                    if s is None or not self.tracked(iid) or self._blocking(iid) or str(s["ref"]).startswith("ask:"):
                        continue                         # ("ask:": a report never seen open: a person closes it)
                    _, label = self._feed(iid)
                    self._do_close(iid, s["at"], f"{label or 'County feed'} · auto", label or "County feed")
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")

    # -- the radio's status hints -------------------------------------------------------------------------------------

    def _own_rig(self, h: dict, u: dict) -> bool:
        """The words came from that unit's own identified radio."""
        t = self.store.one("SELECT rig, dispatcher FROM radio_traffic WHERE id = ?", (h["traffic_id"],))
        rigs = {_key(x) for x in str((t or {}).get("rig") or "").split(",") if x.strip()}
        return bool(t) and not t["dispatcher"] and rigs == {_key(u["name"])}

    def _just_opened(self) -> list[int]:
        """The open calls opened in the last ASSIGN_WINDOW_S."""
        return [r["id"] for r in self.store.q("SELECT id FROM incidents WHERE status IN ('pending', 'active') "
                                              "AND created_at >= ?", (self.clock() - ASSIGN_WINDOW_S,))]

    def on_hints(self, made: list[dict]) -> None:
        """Suggestions just made from a transcript: in 60 Control mode, taken at once for a tracked incident's unit."""
        if not made:
            return
        try:
            with self._lock:
                if self.mode() != "60control":
                    return
                for h in made:
                    self._hint(h)
        except Exception as e:  # noqa: BLE001
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
        self.sweep()

    def _hint(self, h: dict) -> None:
        if h.get("outcome", "pending") != "pending" or h["intent"] not in HINT_INTENTS:
            return
        if h["intent"] == "free" and h["phrase"].startswith("clear"):
            return                                       # "clear" alone is loose: stays a suggestion
        u = self.store.unit(h["unit_id"])
        if u["response"] != "fire":
            return
        on = u["incident_id"]
        was_assumed = bool(u.get("assumed"))
        if on is None and h["intent"] == "quarters":
            self._in_quarters(h, u)
            return
        if on is not None and was_assumed and h["intent"] in ("enroute", "onscene", "staging"):
            # assumed there (fulldept.py): with another call just opened it may be going to that one. Not tied to the
            # first: placed as a unit on no call is (below), else left a suggestion
            if any(c != on and not self._notif_held(c) for c in self._just_opened()):
                on = None
        if on is not None:                               # on a call: its status, on that call only (H4)
            iid = on
            if not self.tracked(iid):
                return
        else:                                            # on no call: placed only by its own "responding", one call open
            if h["intent"] != "enroute" or h["who"] not in ("talker", "named"):
                return
            if not self._own_rig(h, u):
                return                                   # only that unit's own identified rig saying it: never 60 Control
                                                         # sending it, a radio nobody named, or another rig (#163, L1)
            cands = self._just_opened()
            if len(cands) != 1 or not self.tracked(cands[0]):
                return                                   # none, or which? (any open call counts, tracked or not)
            iid = cands[0]
            if self._notif_held(iid):
                return                                   # a notification (non-emergency): never put on by itself
        if self.store.incident(iid)["status"] not in ("pending", "active"):
            return
        if on is None and not self.store.full_dropped(iid, u["id"]) and self.store.one(
                f"SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND NOT {app_left('a')}",
                (iid, u["id"])):
            return                                       # it was on this one and cleared: a person puts it back
        if h["who"] == CALLED:
            return                                       # only called before another unit's status: a person decides

        def person():                                    # a person's, but for its release heard after what they did
            return not self.rel.after_person(iid, u["name"], h["heard_at"]) if h["intent"] in ("free", "quarters") \
                else self._manual(iid, f"unit:{u['name']}")
        if person():
            return
        a = self._on_here(iid, u["id"])
        L = self.store.lists
        col = COLS.get(L.role(h["status"]), "")
        fresh = bool(col) and col != "cleared_at" and (a is None or a.get(col) is None)
        with self.store.tx() as db:
            db.execute("UPDATE status_hints SET incident_id = ? WHERE id = ?", (iid, h["id"]))
        if person():
            return                                      # re-checked just before the write (L4)
        if was_assumed and h["intent"] in ("free", "quarters") and self._own_rig(h, u):
            self.store.full_firm(iid, u["id"])           # heard going back: it went, and the record keeps it
        if h["intent"] in ("free", "quarters"):
            self.store.app_heard(iid, u["id"])
        try:
            self.cad.hints.accept(h["id"], "Radio · auto", by="radio")   # out of service: OosLocked, a notice
        except CadError:
            return
        if h["intent"] in ("free", "quarters"):
            self.recheck_close([iid])                    # the last unit off: a pending close goes ahead (N1)
        a = self._on_here(iid, u["id"]) or a
        if was_assumed and h["intent"] not in ("free", "quarters"):
            with self.store.tx() as db:                  # assumed until now: the words that placed it are the call's
                self.cad.comms._auto(db, h["traffic_id"], iid, "unit", u["name"])
        if fresh and a is not None:
            with self.store.tx() as db:
                db.execute(f"UPDATE assignments SET {col} = ? WHERE id = ? AND {col} IS NOT NULL", (h["heard_at"], a["id"]))
                self.store.dispatch_not_after_status(db, a["id"])
        self._step(iid, "status", "radio", f"{u['name']} {L.status_phrase(h['status'], u['name'], u['board'])}: “{h['said']}”",
                   h["heard_at"], unit=u, prev=u["status"], status=h["status"], col=col if fresh else "", ref=h["traffic_id"],
                   event_kind="status")

    def _in_quarters(self, h: dict, u: dict) -> None:
        """"In quarters", said by or of a rig of ours that is Available on no call: taken (#1655)."""
        free = self.store.lists.free_for(u["name"], u["board"])
        if h["who"] not in ("talker", "named") or u["status"] != free or not offcall.ours(self.store.lists, u):
            return
        try:
            self.cad.hints.accept(h["id"], "Radio · auto", by="radio")
        except CadError:
            return

    # -- one click: undo -------------------------------------------------------------------------------------------

    def heard_responding(self, cards: set[int], name: str, uid: int) -> bool:
        """Does the county's report have an en route time for this unit, or has the radio heard it: its words, or it
        talking with 60 Control (talking.py)?"""
        return self.county_or_words_responding(cards, name, uid) \
            or any(m["unit_id"] == uid and m["incident_id"] in cards for m in self.talking._live())

    def county_or_words_responding(self, cards: set[int], name: str, uid: int) -> bool:
        return self.county_or_words(cards, name, uid, "enroute")

    def county_or_words(self, cards: set[int], name: str, uid: int, intent: str) -> bool:
        """The rig's own understood words, or the county's time for it: responding (enroute) or on location."""
        said = "responding" if intent == "enroute" else "on_location"
        for card in cards:
            a = self._on_here(card, uid)
            if a is not None and self.store.one(
                    "SELECT 1 AS x FROM status_hints WHERE unit_id = ? AND intent = ? AND who IN "
                    "('talker', 'named') AND outcome NOT IN ('dismissed', 'unplaced') AND heard_at >= ? AND "
                    "(incident_id IS NULL OR incident_id = ?)", (uid, intent, a["assigned_at"], card)):
                return True
            for r in [*self.store.q("SELECT seen FROM auto_incidents WHERE incident_id = ?", (card,)),
                      *self.store.q("SELECT seen FROM auto_runs WHERE incident_id = ?", (card,))]:
                seen = json.loads(r["seen"] or "{}")
                units = [_key(n) for n in seen.get("units") or []]
                times = {_key(n): v for n, v in (seen.get("unit_times") or {}).items()}
                mine = times.get(_key(name)) or (seen.get("times") if units == [_key(name)] and not times else None)
                if (mine or {}).get(said) is not None:
                    return True
        return False

    def rig_step(self, iid: int, uid: int, t: float, person: str) -> bool:
        """A phone left with a rig as its radio keyed up (#1482): responding, as the radio's own word would make it, on
        a tracked call. While PCFD dispatches nothing is automatic: said once to the dispatcher. person: whose phone, so
        that only their "Not in the rig" takes it back. False: it failed, to be tried again."""
        try:
            with self._lock:
                u = self.store.unit(uid)
                a = self._on_here(iid, uid)
                if a is None or u["response"] != "fire" or not self.tracked(iid) \
                        or self.store.incident(iid)["status"] not in ("pending", "active"):
                    return True
                ref = f"{a['id']}:{person}"
                if self.mode() == "60control":
                    self._unit_step(iid, u, "enroute", t, "App and radio · auto", "rig", ref)
                    self.talking.confirm(iid, uid)       # its place says it too
                elif a["enroute_at"] is None and a["onscene_at"] is None and not self.store.one(
                        "SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'rig?' AND ref LIKE ?",
                        (iid, f"{a['id']}:%")):
                    self._step(iid, "rig?", "rig", f"{u['name']} looks to be responding (app and radio): set its status",
                               t, ref=ref, own_event=True, operator="App and radio · auto")
        except Exception as e:  # noqa: BLE001 - never costs the phone its answer
            self.log(f"CAD: dispatch mode: {type(e).__name__}")
            return False
        return True

    def undo(self, iid: int, sid: int, operator: str = "", mark: bool = True) -> dict:
        """POST /api/cad/incident/<id>/auto-undo {step}: an automatic step taken back; the unit (or the close) is then
        a person's."""
        with self._lock:
            s = self.store.one("SELECT * FROM auto_steps WHERE id = ? AND incident_id = ?", (sid, iid))
            if s is None:
                raise CadError(f"no automatic step {sid} on this event")
            if s["undone_at"] is not None:
                raise CadError("already undone")
            L = self.store.lists
            inc = self.store.incident(iid)
            if s["kind"] in ("accept", "asked", "close?", "release?", "rig?", "responding?"):
                raise CadError("an accepted event stays accepted: close it" if s["kind"] == "accept" else "nothing to undo")
            if s["unit"]:
                at = self._marked_at(iid, f"unit:{s['unit']}")
                if at is not None and at > s["made_at"]:
                    raise CadError(f"{s['unit']} was changed by hand since: set its status")   # L2
            if s["kind"] in ("full", "swap") and inc["status"] in ("closed", "dismissed"):
                raise CadError("the call is closed: undo the close first")
            if s["kind"] == "full":
                self.full.undo(iid, s, operator)
            elif s["kind"] == "swap":                    # the rig taken off goes back: a person's now
                u = self.store.unit(s["unit_id"])
                if u["incident_id"] not in (None, iid) and not u["assumed"]:
                    raise CadError(f"{u['name']} is on another call now")
                if L.role(u["status"]) == "oos":
                    raise CadError(f"{u['name']} is {L.status_phrase(u['status'])} now: set its status")
                self.mark_units(iid, [u["name"]], operator)
                self.store.assign(iid, [u["id"]], operator, verb="dispatched", by=PERSON)
                self.cad.radiolog.units_soon(iid)
            elif s["kind"] == "close":
                if inc["status"] != "closed":
                    raise CadError(f"event is {inc['status']}")
                self.store.reopen(iid, operator)
                self.cad.notices.reopened(iid)
                self.mark(iid, ["close"], operator)
                self._restore(iid, s, operator)
                self.store.staffed(iid, operator)        # reopened pending; its units back on it: active
            elif s["kind"] == "worse":                  # "Now: Structure fire" (cad/worse.py): the type as it was
                worse_mod.undo(self.cad, inc, s, operator)
            elif s["kind"] == "paged":
                with self.store.tx() as db:
                    db.execute("UPDATE auto_incidents SET paged_at = NULL WHERE incident_id = ?", (iid,))
            else:
                u = self.store.unit(s["unit_id"])
                a = self._on_here(iid, u["id"])
                if s["kind"] == "assign" and L.placeholder(u["name"]):
                    if not self.store.placeholder_off_call(iid, u["id"], operator, "automatic dispatch undone"):
                        raise CadError(f"{u['name']} is no longer on this event")
                elif s["kind"] == "assign":
                    if a is None:
                        raise CadError(f"{u['name']} is no longer on this event")
                    if u["status"] != s["status"]:
                        raise CadError(f"{u['name']} has moved on since: set its status")
                    back = s["prev"] if L.role(s["prev"]) in ("free", "oos") else L.free_for(u["name"], u["board"])
                    now = self.clock()
                    with self.store.tx() as db:              # cleared, not deleted: its record stays (L2)
                        db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, a["id"]))
                        db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (back, now, u["id"]))
                        self.store._history(db, u["id"], u["status"], back, iid, operator, now, "automatic dispatch undone",
                                            hand=self.store._hand_back(db, u["id"], iid, back))
                        self.store._event(db, iid, "status", f"{u['name']} off this call (automatic dispatch undone)",
                                          operator, u["id"], now)
                elif L.placeholder(u["name"]):           # a placeholder taken off by the feed: back on, Dispatched
                    if inc["status"] in ("closed", "dismissed"):
                        raise CadError("the call is closed: undo the close first")
                    if a is None:
                        self.store.return_to_incident(iid, u["id"], L.status_for("dispatched"), operator, by=PERSON)
                elif L.role(s["status"]) == "free":      # cleared by the feed / the radio: back on it as it was
                    if inc["status"] in ("closed", "dismissed"):
                        raise CadError("the call is closed: undo the close first")
                    if u["incident_id"] is not None:
                        raise CadError(f"{u['name']} is on another call now")
                    if L.role(u["status"]) == "oos":         # put out of service since: a person sets its status
                        raise CadError(f"{u['name']} is {L.status_phrase(u['status'])} now: set its status")
                    if s["prev"] in self.store.return_statuses():
                        self.store.return_to_incident(iid, u["id"], s["prev"], operator, by=PERSON)
                    else:
                        self.store.set_unit_status_on(u["id"], s["prev"], iid, operator, by=PERSON)
                else:
                    if a is None:
                        raise CadError(f"{u['name']} is no longer on this event")
                    if u["status"] != s["status"]:
                        raise CadError(f"{u['name']} has moved on since: set its status")
                    self.store.set_unit_status(u["id"], s["prev"], operator, why="Automatic status undone", by=PERSON)
                    if s["col"]:
                        with self.store.tx() as db:
                            db.execute(f"UPDATE assignments SET {s['col']} = NULL WHERE id = ?", (a["id"],))
                    if L.role(s["status"]) in ("enroute", "onscene"):     # its sign-on undone: a placeholder it freed
                        self.store.restore_placeholders(iid, u["id"], operator)
                if mark:
                    self.mark_units(iid, [u["name"]], operator)
                self.cad.radiolog.units_soon(iid)        # taken off: its unkept mentions there go too (#370)
            now = self.clock()
            with self.store.tx() as db:
                db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?", (now, operator, sid))
                self.store._event(db, iid, "auto", f"Undone: {s['text']}", operator, at=now)
            return {"ok": True, "step": sid, "incident_id": iid}

    def _restore(self, iid: int, s: dict, operator: str, person: bool = True, skip=()) -> None:
        """An automatic close undone: the units its in service released back on the call at the status they had (their
        assignment reopened, its times kept; each release step undone too), and those the close itself released back
        as they were, each when still free and on no other call. person False (the county shows it open again,
        _shown_open): nothing is marked a person's, an assumed rig stays assumed, and a unit that did anything since
        the close (its history, a person's mark), or is in skip, stays off; all of them past OPEN_AGAIN_S."""
        try:
            ref = json.loads(s["ref"] or "[]")
        except ValueError:
            ref = []
        left = ref if isinstance(ref, list) else ref.get("left") or []
        released = [] if isinstance(ref, list) else ref.get("released") or []
        on = [] if isinstance(ref, list) else ref.get("on") or []
        L = self.store.lists
        now = self.clock()
        why = "automatic close undone" if person else "the county shows it open again"
        late = now - s["made_at"] > OPEN_AGAIN_S         # open again only long after: without its units

        def stays(u) -> bool:
            return not person and (late or u["id"] in skip
                                   or (self._marked_at(iid, f"unit:{u['name']}") or 0) > s["made_at"]
                                   or self.store.one("SELECT 1 AS x FROM unit_history WHERE unit_id = ? AND at > ? "
                                                     "AND operator != ?", (u["id"], s["made_at"], offcall.OP)) is not None)

        def kept(db, aid: int) -> None:
            if person:
                self.store._firm(db, aid, now)           # put back by a person: really on it
            else:
                db.execute("UPDATE full_rigs SET taken_at = NULL WHERE assignment_id = ?", (aid,))

        def marks(name: str) -> None:
            if person:
                self.mark_units(iid, [name], operator)
        for sid in released:
            r = self.store.one("SELECT * FROM auto_steps WHERE id = ? AND incident_id = ? AND undone_at IS NULL", (sid, iid))
            if r is None:
                continue
            u = self.store.unit(r["unit_id"])
            if stays(u):
                continue
            if L.placeholder(u["name"]):                 # a placeholder: back on this call, Dispatched (other calls kept)
                if not self._on_here(iid, u["id"]):
                    try:
                        self.store.return_to_incident(iid, u["id"], L.status_for("dispatched"), operator, by=PERSON if person else AUTO)
                    except CadError:
                        continue
                with self.store.tx() as db:
                    db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?", (now, operator, sid))
                marks(u["name"])
                continue
            a = self.store.one("SELECT id FROM assignments WHERE incident_id = ? AND unit_id = ? AND cleared_at IS NOT NULL "
                               "ORDER BY cleared_at DESC, id DESC LIMIT 1", (iid, u["id"]))
            if a is None or u["incident_id"] is not None or L.role(u["status"]) != "free" or r["prev"] not in L.status_ids:
                continue
            with self.store.tx() as db:
                db.execute("UPDATE assignments SET cleared_at = NULL WHERE id = ?", (a["id"],))
                kept(db, a["id"])
                db.execute("UPDATE units SET status = ?, status_at = ?, out_of_service = '' WHERE id = ?", (r["prev"], now, u["id"]))
                self.store._history(db, u["id"], u["status"], r["prev"], iid, operator, now, why)
                self.store._event(db, iid, "status", f"{u['name']} back on this call ({L.status_phrase(r['prev'], u['name'], u['board'])})",
                                  operator, u["id"], now)
                db.execute("UPDATE auto_steps SET undone_at = ?, undone_by = ? WHERE id = ?", (now, operator, sid))
            marks(u["name"])
        for r in on:                                     # what was on it at the close, back as it was
            u = self.store.unit(int(r["unit_id"]))
            a = self.store.one("SELECT id FROM assignments WHERE id = ? AND cleared_at IS NOT NULL", (r["aid"],))
            ph = L.placeholder(u["name"])
            if a is None or stays(u) or r.get("status") not in L.status_ids or (ph and self._on_here(iid, u["id"])) \
                    or (not ph and (u["incident_id"] is not None
                                    or not (L.role(u["status"]) == "free" or u["status"] == r["status"]))):
                continue                                 # on another call, or moved since
            with self.store.tx() as db:
                db.execute("UPDATE assignments SET cleared_at = NULL WHERE id = ?", (a["id"],))
                kept(db, a["id"])
                if u["status"] != r["status"] and not (ph and u["incident_id"] is not None):
                    db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (r["status"], now, u["id"]))
                    self.store._history(db, u["id"], u["status"], r["status"], iid, operator, now, why)
                self.store._event(db, iid, "status", f"{u['name']} back on this call "
                                  f"({L.status_phrase(r['status'], u['name'], u['board'])})", operator, u["id"], now)
            marks(u["name"])
        for r in left if isinstance(left, list) else []:
            u = self.store.unit(int(r["unit_id"]))
            if not stays(u) and u["incident_id"] is None and L.role(u["status"]) == "free" and r.get("status") in L.status_ids:
                with self.store.tx() as db:
                    db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (r["status"], now, u["id"]))
                    self.store._history(db, u["id"], u["status"], r["status"], iid, operator, now, why)

    # -- shown -------------------------------------------------------------------------------------------------------

    def decorate(self, incs: list[dict]) -> list[dict]:
        """inc["auto"] = {tracked, paged_at, steps: [{id, at, kind, source, unit, text, event_id, undone, undo}]}."""
        ids = [i["id"] for i in incs]
        rows: dict[int, dict] = {}
        steps: dict[int, list] = {}
        closed_by_hand: set[int] = set()
        for k in range(0, len(ids), 500):
            part = ids[k:k + 500]
            marks = ",".join("?" * len(part))
            for r in self.store.q(f"SELECT * FROM auto_incidents WHERE incident_id IN ({marks})", part):
                rows[r["incident_id"]] = r
            closed_by_hand |= {r["incident_id"] for r in self.store.q(
                f"SELECT incident_id FROM manual_edits WHERE field = 'close' AND incident_id IN ({marks})", part)}
            for s in self.store.q(f"SELECT * FROM auto_steps WHERE incident_id IN ({marks}) ORDER BY id", part):
                steps.setdefault(s["incident_id"], []).append(
                    {"id": s["id"], "at": s["at"], "kind": s["kind"], "source": s["source"], "unit": s["unit"],
                     "status": s["status"], "text": s["text"], "event_id": s["event_id"], "undone": s["undone_at"] is not None,
                     "undo": s["kind"] not in ("accept", "asked", "close?", "release?", "rig?", "responding?") and s["undone_at"] is None,
                     "ask_close": s["kind"] == "close?", "ask_release": s["kind"] == "release?"})
        for inc in incs:
            r = rows.get(inc["id"])
            st = steps.get(inc["id"], [])
            ask = next((x for x in reversed(st) if x["kind"] == "close?"), None)
            pending = (ask is not None and inc["status"] in ("pending", "active") and not any(x["kind"] == "close" for x in st)
                       and inc["id"] not in closed_by_hand
                       and (ask["source"] != TIMED or self.rel.still_asks(inc["id"])))   # "All units back": while they are
            inc["auto"] = None if r is None and inc["id"] not in steps else {
                "tracked": bool(r and r["tracked_at"] is not None), "paged_at": r["paged_at"] if r else None,
                "steps": st, "close_pending": ask if pending else None, "release_pending": self.ma.pending(inc, st)}
        try:
            self.talking.decorate(incs)
        except Exception as e:  # noqa: BLE001 - the console is shown whatever this does
            self.log(f"CAD: radio responding: {type(e).__name__}")
        return incs

    @staticmethod
    def is_feed(inc: dict) -> bool:
        return inc.get("source") == FEED_SOURCE
