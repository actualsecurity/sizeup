"""Automatic release and close (#1385), beside automode.py: 60 Control mode, tracked calls, mutual aid and our own.

RELEASE. Each one a step of its own on the timeline, with its source and its undo:
    sent back  all mutual aid returned (the words: mareturn.py): our rigs still dispatched or responding, a placeholder
               and rigs only assumed. One on location or staging: only by the two below, or a person's one click
    radio      the unit's own "returning" / "in service" / "available", a rig of ours or 60 Control saying it of a unit
               by name ("Rescue 40, you can go back in service"): statushints.py, taken by automode._hint. Also on the
               operating channel of the unit's own call, for that call's units (channel_units)
    group      "all (other / remaining) units back in service", no unit named, from 60 Control or a unit it confirms:
               ours still dispatched or responding, or asked (grouprelease.py)
    county     its in-service time for the unit (automode._unit_step), or the unit taken off the list: the ruling feed
               listed it before, now lists the call with other units and not this one, and still does CONFIRM_S later
               (another report, or a good poll that still has the call: still_listed). A list with no apparatus (empty, a
               placeholder alone) says nothing; a unit another live report lists stays on. Merely still listed STILL_S
               after the radio freed it: one line, "County still lists R40"
    on again   the county gives it a dispatch time of its own newer than its release: always, whatever freed it, however
               often, once per time. Else listed anew on the call it came off (a list may flap: off for less than
               CONFIRM_S it never was off): freed by the list alone, twice per call; by the radio, a person or mutual aid
               returned, once per call and only after AWAY_S off the list; else one line, "County lists R40 again", and the
               call is asked about as ever. One only the list freed is never left off while the county lists it: listed
               steadily for STILL_S it goes back on, and the list frees it no more on this call. Never one whose dispatch
               a person undid or that a person touched after an automatic release: a newer dispatch time is then a line of
               its own, "County dispatched R40 again 14:12:05: left off", as on a call that may not reopen
    a person   release news newer than the person's last action on the unit wins, so it frees a rig a person put on.
               Older news, the same report again, an undone release: never. Any other status stays a person's

CLOSE, COMPLETE, with one undo (_do_close), from stored times on the sources' ticker. Only when every rig that was on the
call is accounted for and nothing contradicts it; else asked, or nothing:
    mutual aid the last of our units off (by the above or by hand) and none on, assumed ones too, for MA_CLOSE_S
    our own    at the county's in service (automode._close: at once, everything on it released, whatever else this head
               says; a mutual aid call too). When the county never says it: OWN_CLOSE_S after the last
               unit was freed by the radio or the feed and after the last transmission on the call, no outside unit on it
    asked      "close?", one click, after the same quiet time, when not sure: an open county report still lists a unit of
               ours with no in-service time; only assumed rigs or a placeholder are left; a person took the last unit off
               our own call; a page came since; no report was seen open; the county types a call ours that a page made
               mutual aid; reopened by automation before; empty since before the last mode switch, or since before the
               first start with this module (auto_release_start: an upgrade)
    never      no unit of ours was ever on it (one only assumed was not); a unit on it; reopened, or its close undone, by
               a person; closed by automation before; possibly the same as an open call; another department's unit on our
               own call; a notice, one with an Until or holding hydrants; a queued page; PCFD mode
    late       nothing for SETTLE_S after a start, a takeover or a stall: what the station sent meanwhile goes first
    sent again a call closed by its timer while the county's event runs on, and the event lists anew (or sends again) a
               unit of ours that can go on: the call is reopened and the unit dispatched. Once per call: then only asked
"""

from __future__ import annotations

import json
import re

from sizeup.cad.oos import cause as oos_cause
from sizeup.cad.sources import PAGING, is_placeholder
from sizeup.cad.store import CadError, OosLocked, app_left, app_only, assumed

CONFIRM_S = 25.0                 # a unit off the county's list this long (polls are 30 s apart)
MA_CLOSE_S = 120.0
OWN_CLOSE_S = 600.0
AWAY_S = 300.0                   # off the county's list this long, listed anew: sent again, whoever freed it
STILL_S = 120.0                  # the county still lists a unit this long: after the radio freed it, said once
SETTLE_S = 30.0
STALL_S = 60.0                   # no sweep for this long: a start, a takeover, a stall
BACK = "All units back"
HEARD = "Units heard are back"   # only assumed rigs, a placeholder left
OP = "Units back · auto"
ASK = "ask:units:"               # a "close?" of ours (auto_steps.ref)
TIMED = "units"                  # its step's source: neither the county nor the radio said it
RETURNED, UNLISTED = "returned", "unlisted"       # a release step's ref
TIME, STAYS = "again:time:", "again:stays"        # back on by a newer dispatch time (which); listed steadily, for good
LIST, SAID = "list", "said"      # what freed a rig: the county's list alone; the radio, a person, mutual aid returned
AGAIN = {LIST: 2, SAID: 1}       # how often it goes back on, per rig and call (its dispatch step's ref: "again:list")

SCHEMA = """
CREATE TABLE IF NOT EXISTS auto_listed (         -- units of ours each county report lists, or listed
  source TEXT NOT NULL,
  ref TEXT NOT NULL,
  unit_id INTEGER NOT NULL,
  gone_at REAL,                                  -- first seen missing (the station's time for that report)
  sure_at REAL,                                  -- still missing CONFIRM_S later: off the list (this clock)
  back_at REAL,                                  -- on the list since (the station's time)
  PRIMARY KEY (source, ref, unit_id)
);
CREATE TABLE IF NOT EXISTS auto_release_start (  -- the first sweep of this module, ever: what was empty then is asked
  one INTEGER PRIMARY KEY CHECK (one = 1),
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auto_returned (       -- "all mutual aid returned", each time it was said, done with
  incident_id INTEGER NOT NULL,
  ref TEXT NOT NULL,                             -- the comment (feed:its time) or the transmission
  at REAL NOT NULL,
  PRIMARY KEY (incident_id, ref)
);
"""


def unit_key(s: str) -> str:
    """automode's: a unit code compared as written."""
    return re.sub(r"[\s-]+", "", str(s or "")).upper()


def _hm(t: float) -> str:
    from sizeup.cad.automode import _hm
    return _hm(t)


class AutoRelease:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock
        self._swept: float | None = None
        self._started: float | None = None           # auto_release_start
        self._since = 0.0                            # sweeping without a gap since
        self._said = ""
        with self.store.lock:
            self.store.db.executescript(SCHEMA)

    # -- whose units, and whose news -----------------------------------------------------------------------------------

    def on_call(self, iid: int) -> list[tuple[dict, dict]]:
        """Our rigs on the call now, with their assignment: never a placeholder, one out of service or only assumed."""
        L, out = self.store.lists, []
        for a in self.store.q(f"SELECT a.* FROM assignments a WHERE a.incident_id = ? AND a.cleared_at IS NULL AND NOT "
                              f"{assumed('a')} ORDER BY a.id", (iid,)):
            u = self.store.unit(a["unit_id"])
            if u["response"] == "fire" and u["board"] and not L.placeholder(u["name"]) and L.role(u["status"]) != "oos":
                out.append((u, a))
        return out

    def _here(self, iid: int, uid: int) -> tuple[dict, dict] | None:
        return next(((u, a) for u, a in self.on_call(iid) if u["id"] == uid), None)

    def after_person(self, iid: int, name: str, at: float) -> bool:
        """News from after the last thing a person did with the unit on this call (True when nobody did). A time ahead
        of the clock is no later than now."""
        marked = self.auto._marked_at(iid, f"unit:{name}")
        return marked is None or min(at, self.clock()) > marked

    def newer(self, iid: int, u: dict, a: dict, at: float) -> bool:
        """News about this unit's time on this call: it was on it then, no person touched it since, and it isn't from
        before the last mode switch."""
        since = self.auto._row()
        if (since and at <= since["updated_at"]) or not self.after_person(iid, u["name"], at):
            return False
        return at >= min([a["assigned_at"] or a["dispatched_at"] or 0.0, *self._sent_at(iid, u["id"])])

    def _sent_at(self, iid: int, uid: int) -> list[float]:
        """The county's own dispatch times for that unit on this call."""
        ours = self.auto._ours()
        return [times["dispatched"] for r in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND source != ? "
                                                          "AND merged_into = ''", (iid, PAGING))
                for code, times in (json.loads(r["data"] or "{}").get("unit_times") or {}).items()
                if times.get("dispatched") and ours.get(unit_key(code), {}).get("id") == uid]

    # -- release -------------------------------------------------------------------------------------------------------

    def _free(self, iid: int, u: dict, a: dict, at: float, source: str, op: str, why: str, short: str, ref: str) -> int | None:
        """One of ours back in service off this call: a step with its undo. None: out of service since."""
        L = self.store.lists
        try:
            code = self.store.set_unit_status(u["id"], L.free_for(u["name"], u["board"]), op, why=why, by=source, release=True,
                                              cause=oos_cause(source, why, "free", incident_id=iid))["status"]
        except OosLocked:
            return None
        with self.store.tx() as db:
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?",
                       (max(at, a["enroute_at"] or 0.0, a["onscene_at"] or 0.0), a["id"]))
        return self.auto._step(iid, "status", source, f"{u['name']} {L.status_phrase(code, u['name'], u['board'])}: {short}",
                               at, unit=u, prev=u["status"], status=code, col="cleared_at", ref=ref, event_kind="status")

    def _after(self, iid: int) -> None:
        self.auto.recheck_close([iid])                   # the last unit off a call the county has in service
        self.cad.radiolog.units_soon(iid)

    def said_before(self, iid: int, ref: str) -> bool:
        return self.store.one("SELECT 1 AS x FROM auto_returned WHERE incident_id = ? AND ref = ?", (iid, ref)) is not None

    def sent_back(self, iid: int) -> bool:
        """All mutual aid was returned on this call: the full department rule sends no other rig (fulldept.py)."""
        return self.store.one("SELECT 1 AS x FROM auto_returned WHERE incident_id = ?", (iid,)) is not None

    def note_said(self, iid: int, ref: str, at: float) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR IGNORE INTO auto_returned (incident_id, ref, at) VALUES (?, ?, ?)", (iid, ref, at))

    def returned(self, iid: int, units: list[dict], source: str, who: str, said: str, at: float, whole: bool) -> None:
        """All mutual aid sent back: these units, those still dispatched or responding. whole: no run of our own beside
        it, so the placeholders and the rigs only assumed too."""
        L, op = self.store.lists, f"{who} · auto"
        staging = self.auto._code("staging")
        n = 0
        for u in units:
            here = self._here(iid, u["id"])
            if here is None or here[1]["onscene_at"] is not None or here[0]["status"] == staging \
                    or L.role(here[0]["status"]) not in ("dispatched", "enroute"):
                continue
            if self._free(iid, *here, at, source, op, f"Mutual aid returned ({who} {_hm(at)}: “{said}”)",
                          "mutual aid returned", f"{RETURNED}:{at}"):
                n += 1
        if whole:
            for r in self.store.q("SELECT u.id, u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                                  "a.incident_id = ? AND a.cleared_at IS NULL AND a.assigned_at <= ? ORDER BY a.id", (iid, at)):
                if L.placeholder(r["name"]) and self.after_person(iid, r["name"], at):
                    u = self.store.unit(r["id"])
                    if self.store.placeholder_off_call(iid, r["id"], op, "mutual aid returned"):
                        self.auto._step(iid, "status", source, f"{r['name']} off this call: mutual aid returned", at, unit=u,
                                        prev=L.status_for("dispatched"), status=self.store.unit(r["id"])["status"],
                                        ref=f"{RETURNED}:{at}", event_kind="status")
                        n += 1
            n += len(self.auto.full.release(iid, at, op, who, said="Mutual aid returned"))
        if n:
            self._after(iid)

    def on_feed(self, iid: int) -> None:
        """A report reached the call: which of our units it lists, and one it took off the list. In either mode the list
        is kept; only in 60 Control mode does one missing count."""
        on = self.auto.mode() == "60control"
        ours, depts, L = self.auto._ours(), self.auto._depts(), self.store.lists
        for r in self.store.q("SELECT source, ref, label, data, COALESCE(seen_at, updated_at) AS at FROM source_reports "
                              "WHERE incident_id = ? AND source != ? AND merged_into = '' ORDER BY rank, first_seen", (iid, PAGING)):
            data = json.loads(r["data"] or "{}")
            codes = data.get("units") or []
            if self.auto._over(data) or not any(unit_key(n) not in depts and not is_placeholder(n) for n in codes):
                continue                                 # (no apparatus listed: that says nothing about who is off)
            by = {ours[k]["id"]: (ours[k], n) for n in codes if (k := unit_key(n)) in ours
                  and not L.placeholder(ours[k]["name"])}
            rows = self.store.q("SELECT unit_id, gone_at, sure_at FROM auto_listed WHERE source = ? AND ref = ?",
                                (r["source"], r["ref"]))
            had = {x["unit_id"]: x["gone_at"] for x in rows}
            off = {x["unit_id"] for x in rows if x["sure_at"] is not None}
            anew = [by[i] for i in by if i not in had or i in off]     # (missing for a moment only: never gone)
            back = [by[i] for i in by if i not in had or had[i] is not None]
            if on and by:
                try:                                     # before the list is written: sent_again reads it
                    self._back_on(iid, r["label"] or "County feed", data, list(by.values()), anew, r["at"])
                    self._not_again(iid, [u for u, _ in back], [u for u, _ in by.values()])
                except Exception as e:  # noqa: BLE001 - the list is kept whatever this does
                    self.auto.log(f"CAD: automatic release: {type(e).__name__}")
            if back or any(i not in by for i in had):
                with self.store.tx() as db:
                    db.executemany("INSERT OR REPLACE INTO auto_listed (source, ref, unit_id, back_at) VALUES (?, ?, ?, ?)",
                                   [(r["source"], r["ref"], u["id"], r["at"]) for u, _ in back])
                    for i in had:
                        if i not in by and not on:
                            db.execute("DELETE FROM auto_listed WHERE source = ? AND ref = ? AND unit_id = ?",
                                       (r["source"], r["ref"], i))
                        elif i not in by and had[i] is None:
                            db.execute("UPDATE auto_listed SET gone_at = ? WHERE source = ? AND ref = ? AND unit_id = ?",
                                       (r["at"], r["source"], r["ref"], i))
            if not on:
                continue
            for i, gone in had.items():
                if i not in by and i not in off and gone is not None and r["at"] - gone >= CONFIRM_S:
                    self._unlisted(iid, r, i, gone)

    def still_listed(self, source: str, refs: list[str], at: float) -> None:
        """A good poll at that time still had these calls, their reports unchanged (Sources.on_seen). Never raises."""
        try:
            with self.auto._lock:
                if self.auto.mode() != "60control":
                    return
                rows = self.store.q("SELECT l.*, r.incident_id, r.label FROM auto_listed l JOIN source_reports r ON r.source "
                                    "= l.source AND r.ref = l.ref AND r.merged_into = '' WHERE l.source = ? AND l.gone_at "
                                    "IS NOT NULL AND l.sure_at IS NULL AND l.gone_at <= ? AND r.incident_id IS NOT NULL", (source, at - CONFIRM_S))
                for r in rows:
                    if r["ref"] in refs:
                        self._unlisted(r["incident_id"], r, r["unit_id"], r["gone_at"])
                for r in self.store.q("SELECT l.unit_id, r.ref, r.incident_id, r.label, r.data FROM auto_listed l JOIN source_reports "
                                      "r ON r.source = l.source AND r.ref = l.ref AND r.merged_into = '' AND r.gone_at IS NULL "
                                      "WHERE l.source = ? AND l.gone_at IS NULL AND l.back_at <= ? AND NOT EXISTS (SELECT 1 FROM "
                                      "assignments a WHERE a.incident_id = r.incident_id AND a.unit_id = l.unit_id AND "
                                      "a.cleared_at IS NULL) AND EXISTS (SELECT 1 FROM auto_steps s WHERE "
                                      "s.incident_id = r.incident_id AND s.unit_id = l.unit_id AND s.ref = ?)",
                                      (source, at - STILL_S, UNLISTED)):
                    if r["ref"] in refs:                 # only the list freed it, and the list goes on having it
                        data, u = json.loads(r["data"] or "{}"), self.store.unit(r["unit_id"])
                        code = next((n for n in data.get("units") or [] if self._ours_id(n) == u["id"]), u["name"])
                        self._back_on(r["incident_id"], r["label"] or "County feed", data, [(u, code)], [], at)
                for r in self.store.q("SELECT DISTINCT r.incident_id AS iid, r.ref FROM source_reports r JOIN incidents i ON i.id = "
                                      "r.incident_id AND i.status IN ('pending', 'active') WHERE r.source = ? AND r.merged_into = "
                                      "'' AND r.gone_at IS NULL", (source,)):
                    if r["ref"] in refs:
                        self._still(r["iid"])
        except Exception as e:  # noqa: BLE001 - the feed goes on whatever this does
            self.auto.log(f"CAD: automatic release: {type(e).__name__}")
        self.auto.sweep()

    def _unlisted(self, iid: int, r: dict, uid: int, gone: float) -> None:
        """The county took the unit off the list, and it is still off: decided now, once."""
        label = r["label"] or "County feed"
        if self.auto.tracked(iid) and not self.auto.county_never(iid) and self.store.incident(iid)["status"] in ("pending", "active") \
                and self.auto._best(iid)[2] == r["source"] and self._seen_open(iid):
            here = self._here(iid, uid)
            if here is not None and self.newer(iid, *here, gone) and not self._listed(iid, uid) and not self.store.one(
                    "SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND unit_id = ? AND ref = ?", (iid, uid, STAYS)):
                if self._free(iid, *here, gone, "county", f"{label} · auto", f"{label} no longer lists it ({_hm(gone)})",
                              "no longer listed", UNLISTED):
                    self._after(iid)
        with self.store.tx() as db:
            db.execute("UPDATE auto_listed SET sure_at = ? WHERE source = ? AND ref = ? AND unit_id = ?",
                       (self.clock(), r["source"], r["ref"], uid))

    def _seen_open(self, iid: int) -> bool:
        t = self.auto._tracking(iid)
        return bool(t) and str(t["open_srcs"] or "[]") != "[]"

    def _listed(self, iid: int, uid: int) -> bool:
        """A live report on the call lists the unit."""
        ours = self.auto._ours()
        for r in self.store.q("SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = '' "
                              "AND gone_at IS NULL", (iid, PAGING)):
            data = json.loads(r["data"] or "{}")
            if not self.auto._over(data) and any(ours.get(unit_key(n), {}).get("id") == uid for n in data.get("units") or []):
                return True
        return False

    # -- sent again ----------------------------------------------------------------------------------------------------

    def _ours_id(self, code: str) -> int | None:
        return self.auto._ours().get(unit_key(code), {}).get("id")

    def _freed(self, iid: int, uid: int, name: str) -> dict | None:
        """The unit's last release on this call: when (at), by what (kind: LIST, SAID, "" otherwise), and whether it is a
        person's from then on (held: its dispatch undone, or touched after it came off). None: on it, or never was."""
        a = self.store.one(f"SELECT * FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND NOT {app_left('a')} "
                           "ORDER BY a.id DESC LIMIT 1", (iid, uid))
        if a is None or a["cleared_at"] is None:
            return None
        out = {"at": a["cleared_at"], "kind": "", "held": False}
        if self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND unit_id = ? AND kind = 'assign' AND undone_at "
                          "IS NOT NULL", (iid, uid)):
            return {**out, "held": True}
        if self.store.full_dropped(iid, uid):            # only assumed: automode._assign's own rule
            return out
        s = self.store.one("SELECT * FROM auto_steps WHERE incident_id = ? AND unit_id = ? AND kind = 'status' ORDER BY id "
                           "DESC LIMIT 1", (iid, uid))
        marked = self.auto._marked_at(iid, f"unit:{name}")
        if s is not None and s["undone_at"] is None and s["made_at"] >= (a["assigned_at"] or 0.0) \
                and (self.after_person(iid, name, s["made_at"]) or a["cleared_at"] <= s["made_at"]) \
                and self.store.lists.role(s["status"]) in ("free", "quarters"):              # it freed it, no person did later
            if not self.after_person(iid, name, s["made_at"]):
                return {**out, "held": True}
            said = s["ref"].startswith(f"{RETURNED}:") or self._by_radio(s)
            return {**out, "kind": LIST if s["ref"] == UNLISTED else SAID if said else ""}
        if marked is not None and marked >= a["cleared_at"] - 5:
            return {**out, "kind": SAID, "at": max(marked, a["cleared_at"])}
        return out

    def _new_time(self, iid: int, u: dict, freed: dict) -> float | None:
        """The county's own dispatch time for the unit from after its release and the last mode switch, not acted on yet:
        neither the one it was on it with, nor one that put it back on or was said (_left_off)."""
        after = max(freed["at"], (self.auto._row() or {}).get("updated_at") or 0.0)
        new = [t for t in self._sent_at(iid, u["id"]) if t > after]
        if not new:
            return None
        t = max(new)
        if self.store.one("SELECT 1 AS x FROM assignments WHERE incident_id = ? AND unit_id = ? AND dispatched_at = ? UNION ALL "
                          "SELECT 1 FROM auto_steps WHERE incident_id = ? AND unit_id = ? AND ref = ? UNION ALL "
                          "SELECT 1 FROM events WHERE incident_id = ? AND kind = 'auto' AND text = ?",
                          (iid, u["id"], t, iid, u["id"], f"{TIME}{t}", iid, self._left_off(u["name"], t))):
            return None
        return t

    @staticmethod
    def _left_off(name: str, t: float) -> str:
        return f"County dispatched {name} again {_hm(t)}: left off"

    def sent_again(self, iid: int, u: dict, now: float | None = None) -> str:
        """The county lists it after its release, and that is a new assignment (the head's "on again"): automode._assign
        puts it back on, with this as its step's ref. "": no. now: the station's time of this news."""
        freed = self._freed(iid, u["id"], u["name"])
        if freed is None or freed["held"]:
            return ""
        t = self._new_time(iid, u, freed)
        if t is not None:                                # a dispatch, no flap (that carries the old time): no cap
            return f"{TIME}{t}"
        kind = freed["kind"]
        if kind not in AGAIN:
            return ""
        listed = self.store.q("SELECT l.*, r.gone_at AS over FROM auto_listed l JOIN source_reports r ON r.source = l.source AND "
                              "r.ref = l.ref AND r.merged_into = '' WHERE r.incident_id = ? AND l.unit_id = ?", (iid, u["id"]))
        if now is None:                                  # (the station's time, as gone_at)
            now = self.store.one("SELECT MAX(COALESCE(seen_at, updated_at)) AS t FROM source_reports WHERE incident_id = ? AND "
                                 "source != ? AND merged_into = ''", (iid, PAGING))["t"] or 0.0
        if kind == LIST and any(x["gone_at"] is None and x["over"] is None and x["back_at"] is not None
                                and now - x["back_at"] >= STILL_S for x in listed) and self._listed(iid, u["id"]):
            return STAYS
        ref = f"again:{kind}"
        if self.store.one("SELECT COUNT(*) AS n FROM auto_steps WHERE incident_id = ? AND unit_id = ? AND kind = 'assign' AND "
                          "ref = ?", (iid, u["id"], ref))["n"] >= AGAIN[kind]:
            return ""
        if not listed or any(x["sure_at"] is None for x in listed):
            return ""
        return ref if kind == LIST or now - max(x["gone_at"] or now for x in listed) >= AWAY_S else ""

    def _back_on(self, iid: int, label: str, data: dict, listed: list[tuple[dict, str]], anew: list[tuple[dict, str]],
                 now: float) -> None:
        """Units of ours a report lists that go back on (or, on a call the timer closed, newly listed ones too: _again).
        Those newly listed on an open call were put on already (automode._on_feed)."""
        if not self.auto.tracked(iid):
            return
        inc = self.store.incident(iid)
        off = [(u, code) for u, code in ((self.store.unit(u["id"]), code) for u, code in listed) if u["incident_id"] != iid]
        go = [(u, code, ref) for u, code in off if (ref := self.sent_again(iid, u, now))]
        if inc["status"] == "closed":
            have = {u["id"] for u, _, _ in go}
            self._again(iid, label, data, [*((u, code) for u, code, _ in go), *(x for x in anew if x[0]["id"] not in have)], now)
        elif inc["status"] in ("pending", "active"):
            for u, code, ref in go:
                self._put(iid, u, code, label, data, ref)

    def _put(self, iid: int, u: dict, code: str, label: str, data: dict, ref: str) -> None:
        t = ((data.get("unit_times") or {}).get(code) or {}).get("dispatched")
        self.auto._assign(iid, u, t, f"{label} · auto", f"dispatched (county {_hm(t)})" if t else "dispatched (county)", again=True,
                          sent=ref)

    def _not_again(self, iid: int, back: list[dict], listed: list[dict]) -> None:
        """Listed anew and left off: said once per rig, nothing else; a newer dispatch time left off: said for each time.
        Before the list is written."""
        inc = self.store.incident(iid)
        if not self.auto.tracked(iid) or self.auto._notif_held(iid) or inc["status"] not in ("pending", "active", "closed"):
            return
        timed = inc["status"] != "closed" or self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = "
                                                            "'close' AND source = ? AND undone_at IS NULL", (iid, TIMED))
        for u in listed:
            freed = self._freed(iid, u["id"], u["name"])
            if freed is None:
                continue
            t = self._new_time(iid, u, freed)
            if t is not None:
                text = self._left_off(u["name"], t)
            elif timed and any(x["id"] == u["id"] for x in back) and not freed["held"] and freed["kind"] in AGAIN \
                    and not self.sent_again(iid, u) and not self._said_again(iid, u["name"]) and self.store.one(
                        "SELECT 1 AS x FROM auto_listed l JOIN source_reports r ON r.source = l.source AND r.ref = l.ref WHERE "
                        "r.incident_id = ? AND l.unit_id = ?", (iid, u["id"])):              # (not the first time ever)
                text = f"County lists {u['name']} again"
            else:
                continue
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", text, OP, at=self.clock())

    def _said_again(self, iid: int, name: str) -> bool:
        return self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind = 'auto' AND text = ?",
                              (iid, f"County lists {name} again")) is not None

    def _by_radio(self, s: dict) -> bool:
        return s["source"] == "radio" and self.store.lists.role(s["status"]) in ("free", "quarters")

    def _still(self, iid: int) -> None:
        """One line per unit the radio freed and an open report goes on listing: nothing is done, a person sees it."""
        now, ours = self.clock(), None
        for s in self.store.q("SELECT s.* FROM auto_steps s JOIN incidents i ON i.id = s.incident_id AND i.status IN ('pending', "
                              "'active') WHERE s.incident_id = ? AND s.kind = 'status' AND s.source = 'radio' AND s.undone_at IS "
                              "NULL AND s.made_at <= ? AND s.id = (SELECT MAX(x.id) FROM auto_steps x WHERE x.incident_id = "
                              "s.incident_id AND x.unit_id = s.unit_id AND x.kind = 'status') ORDER BY s.id", (iid, now - STILL_S)):
            text = f"County still lists {s['unit']}"
            if not self._by_radio(s) or not self.auto.tracked(iid) or self._here(iid, s["unit_id"]) is not None \
                    or self.store.one("SELECT 1 AS x FROM events WHERE incident_id = ? AND kind = 'auto' AND text = ?", (iid, text)) \
                    or self._said_again(iid, s["unit"]):
                continue
            ours = self.auto._ours() if ours is None else ours
            if s["unit_id"] in self._no_time(iid, ours, sure=True):
                with self.store.tx() as db:
                    self.store._event(db, iid, "auto", text, OP, at=now)

    def _again(self, iid: int, label: str, data: dict, new: list[tuple[dict, str]], now: float) -> None:
        """The county's event still runs and lists a unit of ours anew, or sends it again, on a call its timer closed: open again, once, and
        only for one that goes on."""
        if self.store.incident(iid)["status"] != "closed" or self.auto._manual(iid, "close") or not self.auto.tracked(iid) \
                or self._reopened(iid) is not None:
            return
        new = [(u, code, self.sent_again(iid, u, now)) for u, code in new if self._goes(iid, u["id"], now)]
        if not new:
            return
        s = self.store.one("SELECT id FROM auto_steps WHERE incident_id = ? AND kind = 'close' AND source = ? AND undone_at IS "
                           "NULL", (iid, TIMED))
        if s is None:
            return
        op = f"{label} · auto"
        self.store.reopen(iid, op)
        self.cad.notices.reopened(iid)
        with self.store.tx() as db:                      # done with: the call may be closed by automation again
            db.execute("UPDATE auto_steps SET kind = 'close-past', undone_at = ?, undone_by = ? WHERE id = ?",
                       (self.clock(), op, s["id"]))
        for u, code, ref in new:
            self._put(iid, u, code, label, data, ref)

    def _goes(self, iid: int, uid: int, now: float) -> bool:
        """automode._assign would put it on this call: in service, free, no person's here, and never on it or sent again."""
        u = self.store.unit(uid)
        if self.store.lists.role(u["status"]) == "oos" or (u["incident_id"] and not u.get("assumed")):
            return False
        if self.store.one(f"SELECT 1 AS x FROM assignments a WHERE a.incident_id = ? AND a.unit_id = ? AND NOT "
                          f"{app_left('a')}", (iid, uid)):
            return bool(self.sent_again(iid, u, now))
        return not self.auto._manual(iid, f"unit:{u['name']}")

    def _reopened(self, iid: int) -> float | None:
        """When automation reopened the call."""
        return self.store.one("SELECT MAX(undone_at) AS t FROM auto_steps WHERE incident_id = ? AND kind = 'close-past'",
                              (iid,))["t"]

    # -- the radio -----------------------------------------------------------------------------------------------------

    def channel_units(self, t: dict) -> set[str]:
        """The units of ours whose tracked call is worked on this transmission's talkgroup. Never raises."""
        try:
            if self.auto.mode() != "60control":
                return set()
            out: set[str] = set()
            for w in self.cad.opchan.windows(t["start"], t["start"], int(t["talkgroup"])):
                iid = w["incident_id"]
                if w["until"] is None and self.auto.tracked(iid) and self.store.incident(iid)["status"] in ("pending", "active"):
                    out |= {r["name"] for r in self.store.q("SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id "
                                                            "WHERE a.incident_id = ? AND a.cleared_at IS NULL", (iid,))}
            return out
        except Exception as e:  # noqa: BLE001 - the transcript goes on
            self.auto.log(f"CAD: automatic release: {type(e).__name__}")
            return set()

    # -- the timed close -----------------------------------------------------------------------------------------------

    def _board(self) -> tuple[dict[int, dict], dict[str, dict]]:
        """The units by id, and automode._ours() of them: read once for a whole sweep (each reads every unit)."""
        units = self.store.units()
        return {u["id"]: u for u in units}, self.auto._ours(units)

    def judge(self, inc: dict, board: tuple | None = None) -> dict | None:
        """What the timer has to do with an open tracked call: {due, off, ma, ask, left}, None: nothing (see the head).
        left: rigs only assumed, or a placeholder, still on it. board: _board() when it was read already."""
        if self.auto.county_never(inc["id"]):
            return None
        iid = inc["id"]
        L = self.store.lists
        # (one only the app put on is not on the call for the close, nor one of ours that was ever on it)
        rows = self.store.q(f"SELECT a.*, {assumed('a')} AS maybe FROM assignments a WHERE a.incident_id = ? AND NOT "
                            f"{app_only('a')} ORDER BY a.id", (iid,))
        board = board or self._board()
        units = board[0]
        left = [r for r in rows if r["cleared_at"] is None]
        if any(not r["maybe"] and not L.placeholder(units[r["unit_id"]]["name"]) for r in left):
            return None
        if inc["until_at"] is not None or self.store.notice(iid) or self.auto._notif_held(iid) or self.auto._manual(iid, "close") \
                or self.auto._possibly_open(iid) is not None:
            return None
        if self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'close'", (iid,)):
            return None
        notif = getattr(self.cad, "notif", None)
        if notif is not None and notif.held(iid):
            return None
        steps = self.store.q("SELECT * FROM auto_steps WHERE incident_id = ? AND unit_id IS NOT NULL ORDER BY id", (iid,))
        never = {s["unit_id"] for s in steps if s["kind"] == "assign" and s["undone_at"] is not None}   # a dispatch undone
        off, last = 0.0, None
        for r in rows:
            u = units[r["unit_id"]]
            if r["maybe"] or u["response"] != "fire" or not u["board"] or L.placeholder(u["name"]) \
                    or (u["id"] in never and r["enroute_at"] is None and r["onscene_at"] is None):
                continue
            freed = next((s for s in reversed(steps) if s["unit_id"] == r["unit_id"] and s["kind"] == "status"
                          and s["undone_at"] is None and L.role(s["status"]) == "free"), None)
            auto = freed is not None and self.after_person(iid, u["name"], freed["made_at"])
            at = max(r["cleared_at"], freed["made_at"] if auto else 0.0)     # when it was known here
            if last is None or at >= off:
                off, last = at, auto
        if last is None:
            return None                                  # none of ours was ever on it
        ask = bool(left)
        page = self.store.one("SELECT MAX(first_seen) AS t FROM source_reports WHERE incident_id = ? AND source = ?", (iid, PAGING))
        heard = [json.loads(p["data"]).get("heard") or 0.0 for p in self.store.q(
            "SELECT data FROM auto_full_pages WHERE incident_id = ?", (iid,))]
        queued = self.store.one("SELECT MAX(i.created_at) AS t FROM auto_possibly p JOIN incidents i ON i.id = p.other_id "
                                "WHERE p.incident_id = ? AND i.status = 'queued'", (iid,))["t"]
        paged = max([page["t"] or 0.0, queued or 0.0, *heard])
        if paged > off or queued is not None:            # paged again since, or a queued page possibly this call's
            ask, off = True, max(off, paged)
        reopened, switched, start = self._reopened(iid), self.auto._row(), self._start()
        if reopened is not None or start is None or off <= start or (switched and off <= switched["updated_at"]):
            ask = True
        ask = ask or self._waits(iid, board[1])
        clear = max([r["cleared_at"] or 0.0 for r in rows] + [s["made_at"] for s in steps if s["kind"] == "status"
                                                              and s["undone_at"] is None and L.role(s["status"]) == "free"])
        base = max(off, clear, reopened or 0.0, (switched or {}).get("updated_at") or 0.0)
        if self.auto.ma.for_us(inc) and self.auto.ma.whole(inc):
            ask = ask or not self.auto.ma.surely(inc)    # (a list that flaps puts off a close, never the question)
            return {"due": max(base, 0.0 if ask else self._gone(iid)) + MA_CLOSE_S, "off": off, "ma": True,
                    "left": bool(left), "ask": ask}
        if self.store.one("SELECT 1 AS x FROM outside_assignments WHERE incident_id = ? AND cleared_at IS NULL AND "
                          "removed_at IS NULL", (iid,)):
            return None
        said = self.store.one("SELECT MAX(t.start) AS t FROM radio_links l JOIN radio_traffic t ON t.id = l.traffic_id WHERE "
                              "l.incident_id = ?", (iid,))
        ask = ask or not last
        return {"due": max(base, said["t"] or 0.0, 0.0 if ask else self._gone(iid)) + OWN_CLOSE_S, "off": off, "ma": False,
                "left": bool(left), "ask": ask}

    def _start(self) -> float | None:
        if self._started is None:                        # (written once, never changed: read once)
            r = self.store.one("SELECT at FROM auto_release_start WHERE one = 1")
            self._started = r["at"] if r else None
        return self._started

    def _gone(self, iid: int) -> float:
        """When the county's list was last sure to be without a unit of ours it had (0: never)."""
        return self.store.one("SELECT MAX(l.sure_at) AS t FROM auto_listed l JOIN source_reports r ON r.source = l.source AND "
                              "r.ref = l.ref WHERE r.incident_id = ?", (iid,))["t"] or 0.0

    def _waits(self, iid: int, ours: dict) -> bool:
        """Not sure it is over for us: no report was seen open, or an open one lists a unit of ours, or did a moment ago
        (auto_listed), with no in-service time for it."""
        return not self._seen_open(iid) or bool(self._no_time(iid, ours))

    def _no_time(self, iid: int, ours: dict, sure: bool = False) -> set[int]:
        """The units of ours an open county report lists, or did a moment ago (sure: lists now), with no in-service time."""
        out: set[int] = set()
        for r in self.store.q("SELECT source, ref, data FROM source_reports WHERE incident_id = ? AND source != ? AND "
                              "merged_into = '' AND gone_at IS NULL", (iid, PAGING)):
            data = json.loads(r["data"] or "{}")
            if self.auto._over(data):
                continue
            times = data.get("unit_times") or {}
            back = {ours[k]["id"] for n, t in times.items() if t.get("in_service") is not None and (k := unit_key(n)) in ours}
            on = {ours[k]["id"] for n in data.get("units") or [] if (k := unit_key(n)) in ours
                  and not is_placeholder(n) and not self.store.lists.placeholder(ours[k]["name"])}
            if not sure:
                on |= {x["unit_id"] for x in self.store.q("SELECT unit_id FROM auto_listed WHERE source = ? AND ref = ? AND "
                                                          "sure_at IS NULL", (r["source"], r["ref"]))}
            out |= on - back
        return out

    def closing(self, iid: int) -> bool:
        """A mutual aid call in its two minutes, or its timer about to close it: it stays active meanwhile
        (automode.holds_active). Never raises."""
        try:
            j = self.judge(self.store.incident(iid))
        except Exception as e:  # noqa: BLE001 - as before this module
            self.auto.log(f"CAD: automatic close: {type(e).__name__}")
            return False
        return j is not None and j["ma"] and not j["left"] and (not j["ask"] or self.clock() < j["due"])

    def still_asks(self, iid: int) -> bool:
        """The question of a "close?" of this module still stands: no unit on the call but rigs only assumed and
        placeholders. Never raises (the state push)."""
        try:
            return all(self.store.lists.placeholder(n) for n in self.auto._blocking(iid, skip_assumed=True))
        except Exception as e:  # noqa: BLE001 - the console is shown whatever this does
            self.auto.log(f"CAD: automatic close: {type(e).__name__}")
            return False

    def settled(self) -> bool:
        """SETTLE_S of sweeping since a start, a takeover or a stall."""
        return self._swept is not None and self._swept - self._since >= SETTLE_S

    def sweep(self) -> None:
        """Under AutoDispatch's lock, on the sources' ticker and after anything that may change a call."""
        now = self.clock()
        if self._swept is None or not 0 <= now - self._swept <= STALL_S:
            self._since = now
        self._swept = now
        if self._start() is None:
            with self.store.tx() as db:
                db.execute("INSERT OR IGNORE INTO auto_release_start (one, at) VALUES (1, ?)", (now,))
        if now - self._since < SETTLE_S or self.auto.mode() != "60control":
            return
        said, L, board = "", self.store.lists, None
        on: dict[int, list[str]] = {}
        for r in self.store.q("SELECT i.id, u.name FROM incidents i JOIN auto_incidents t ON t.incident_id = i.id LEFT JOIN "
                              "assignments a ON a.incident_id = i.id AND a.cleared_at IS NULL AND NOT "
                              f"{assumed('a')} AND NOT {app_only('a')} LEFT JOIN units u ON u.id = a.unit_id WHERE i.status IN ('pending', 'active') AND "
                              "t.tracked_at IS NOT NULL AND EXISTS (SELECT 1 FROM assignments x WHERE x.incident_id = i.id) "
                              "ORDER BY i.id"):
            on.setdefault(r["id"], []).append(r["name"])
        for iid, names in on.items():
            if any(n is not None and not L.placeholder(n) for n in names):
                continue
            try:
                board = board or self._board()
                self._timed(iid, now, board)
            except Exception as e:  # noqa: BLE001 - one call's fault never stops the others
                said = type(e).__name__
        if said and said != self._said:
            self.auto.log(f"CAD: automatic close: {said}")
        self._said = said

    def _timed(self, iid: int, now: float, board: tuple) -> None:
        j = self.judge(self.store.incident(iid), board)
        if j is None or now < j["due"]:
            return
        if j["ask"]:
            ref = f"{ASK}{j['off']}"
            if not self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'close?' AND ref = ?", (iid, ref)):
                self.auto._step(iid, "close?", TIMED, f"{HEARD if j['left'] else BACK} {_hm(j['off'])}: close?", now, ref=ref,
                                own_event=True, operator=OP)
            return
        if self.auto._blocking(iid):                     # any rig, assumed too: never under it
            raise CadError("a unit is still on it")
        self.auto._do_close(iid, now, OP, BACK, source=TIMED, text=f"Closed: all units back {_hm(j['off'])}")
