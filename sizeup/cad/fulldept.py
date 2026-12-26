"""Full department rigs (60 Control mode, a tracked incident): the county seldom says which rigs a full department call
gets, so automation puts them on, as dispatched.

    who     per department, the data file's "full_department": each of "always"; one of each of "pairs" [first, second]
            (the second when the first is out, unmanned or working another call); one of "spare_for_engines" while an
            engine of "always" is out of service (not merely unmanned). Never a unit out of service
    named   each department is judged by the first report of its own run (the first that lists a rig or a placeholder /
            entry of it): a rig of its own there means the county's rigs only, unless its page said "full department"
    when    the call's page is a full department with that department's own tones (not a role's alone); with no page for
            it, SILENT_S after its run's dispatch, a report listing only its placeholder. Within MAX_AGE_S of that
            dispatch, on a call opened while 60 Control mode and the switch were on, with no rig put on by hand before.
            Never on a non-emergency event, a drill, mutual aid or a call with no type; never once the county has it over
    pages   only the call's initial page (that page read again too) narrows: rigs named there take the set off. Any
            later page naming a rig adds it and takes nothing off; a later full department page adds the set
    once    the set goes on once (auto_full). After that only a pair and the spare are looked at again (at any age)
    assumed a rig on by this rule alone that nothing says went (sizeup/cad/store.py assumed()): another call takes it
            (the county lists it, a page names it, it is heard responding there, a person, a newer full department); a
            pair's other rig on the call or moving takes it off; the county's in service releases it; alerts, radio
            links, rig sharing and reports leave it out
    person  a rig a person took off, put on or changed (manual_edits) is never touched again on that call
    steps   one "full" step for the set, one "swap" line per swap. One undo takes off every rig the rule put there that
            has not moved; rigs it took from an older call whose set is still on go back to it
    merged  calls folded into one (sources.py): the state and steps go to the kept call (fold)
"""

from __future__ import annotations

import json

from sizeup.cad.lists import HOME_DEPARTMENT
from sizeup.cad.oos import cause as oos_cause
from sizeup.cad.pagematch import mutual_aid
from sizeup.cad.scope import FULL, UNITS, all_call, dept_key, latest_units, said_full
from sizeup.cad.sources import PAGING, is_placeholder
from sizeup.cad.store import CadError, OosLocked, assumed
from sizeup.radio.tones import base_name

SILENT_S = 90.0                  # no page this long after the run's dispatch: its placeholder alone is enough
MAX_AGE_S = 600.0                # the set goes on only this long after that dispatch
NOT_TYPES = ("MA", "DRILL")
UNMANNED = "UNMANNED"            # out of service, but no reason to send the spare engine
LINE = "Full department: "
AUTO_OP = "Full department · auto"

SCHEMA = """
CREATE TABLE IF NOT EXISTS auto_full (
  incident_id INTEGER PRIMARY KEY,
  state TEXT NOT NULL,                  -- on | narrowed (the initial page named rigs) | undone (a person: stays off)
  depts TEXT NOT NULL DEFAULT '[]',     -- the departments whose set is on (dept_key)
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auto_full_runs (   -- each report's FIRST version: who it named, who only held a place
  incident_id INTEGER NOT NULL, source TEXT NOT NULL, ref TEXT NOT NULL,
  at REAL,                              -- its dispatch time
  seen_at REAL NOT NULL,
  rigs TEXT NOT NULL, holders TEXT NOT NULL,    -- departments (dept_key)
  PRIMARY KEY (incident_id, source, ref)
);
CREATE TABLE IF NOT EXISTS auto_full_pages (incident_id INTEGER PRIMARY KEY, data TEXT NOT NULL);
"""


class FullDept:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock
        with self.store.lock:
            self.store.db.executescript(SCHEMA)

    # -- reading ------------------------------------------------------------------------------------------------

    def first_rigs(self, units) -> list[str]:
        """The rigs of ours in a county report's unit list: fire apparatus, never a chief, a placeholder or a
        department's entry."""
        ours, depts = self.auto._ours(), self.auto._depts()
        out = []
        for n in units or []:
            u = ours.get(self._key(n))
            if u is not None and self._key(n) not in depts and u["kind"] not in ("chief", "other") \
                    and not self.store.lists.placeholder(u["name"]):
                out.append(u["name"])
        return out

    @staticmethod
    def _key(s) -> str:
        from sizeup.cad.automode import _key
        return _key(s)

    def _sets(self) -> dict[str, dict]:
        return {dept_key(d): x for d, x in self.store.lists.full_department.items()}

    def _dept(self, code: str) -> str:
        """A rig's department: the block that lists it, else the unit's own."""
        for d, x in self._sets().items():
            if code in x["always"] or code in x["spare_for_engines"] or any(code in p for p in x["pairs"]):
                return d
        return dept_key(self.store.lists.department_of(code) or HOME_DEPARTMENT)

    def _holders(self, units) -> list[tuple[str, str]]:
        """(department, the code) of each department entry or placeholder in a unit list."""
        L, entries, out = self.store.lists, self.auto._depts(), []
        for n in units or []:
            if self._key(n) in entries:
                out.append((dept_key(entries[self._key(n)]), n))
            elif is_placeholder(n) or L.placeholder(str(n)):
                out.append((dept_key(L.department_of(str(n)) or HOME_DEPARTMENT), n))
        return out

    def _reports(self, iid: int) -> list[dict]:
        return [json.loads(r["data"] or "{}") for r in self.store.q(
            "SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = '' "
            "ORDER BY rank, first_seen", (iid, PAGING))]

    @staticmethod
    def _dispatched(data: dict, codes=()) -> float | None:
        times, uts = data.get("times") or {}, data.get("unit_times") or {}
        return times.get("dispatched") or next((v for c in codes if (v := (uts.get(c) or {}).get("dispatched"))), None)

    def note_reports(self, iid: int) -> None:
        """Each live report's first version, kept: whom it named (on_feed, and every sweep)."""
        for r in self.store.q("SELECT source, ref, data FROM source_reports WHERE incident_id = ? AND source != ? AND "
                              "merged_into = '' ORDER BY first_seen, rank, ref", (iid, PAGING)):
            if self.store.one("SELECT 1 AS x FROM auto_full_runs WHERE incident_id = ? AND source = ? AND ref = ?",
                              (iid, r["source"], r["ref"])):
                continue
            data = json.loads(r["data"] or "{}")
            units = data.get("units") or []
            rigs = sorted({self._dept(c) for c in self.first_rigs(units)})
            held = self._holders(units)
            with self.store.tx() as db:
                db.execute("INSERT OR IGNORE INTO auto_full_runs (incident_id, source, ref, at, seen_at, rigs, holders) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (iid, r["source"], r["ref"], self._dispatched(data, [c for _, c in held]), self.clock(),
                            json.dumps(rigs), json.dumps(sorted({d for d, _ in held}))))

    def _runs(self, iid: int) -> list[dict]:
        return [dict(r, rigs=json.loads(r["rigs"]), holders=json.loads(r["holders"])) for r in self.store.q(
            "SELECT * FROM auto_full_runs WHERE incident_id = ? ORDER BY rowid", (iid,))]

    @staticmethod
    def _mention(runs: list, d: str) -> dict | None:
        return next((r for r in runs if d in r["rigs"] or d in r["holders"]), None)

    # -- the pages ----------------------------------------------------------------------------------------------

    def _pages(self, iid: int) -> dict | None:
        r = self.store.one("SELECT data FROM auto_full_pages WHERE incident_id = ?", (iid,))
        return json.loads(r["data"]) if r else None

    def _put_pages(self, db, iid: int, data: dict) -> None:
        db.execute("INSERT OR REPLACE INTO auto_full_pages (incident_id, data) VALUES (?, ?)", (iid, json.dumps(data)))

    def page_read(self, iid: int, inc, got) -> None:
        """A page reached the call (Scope.on_page; got: its reading (kind, departments) or None). The call's first
        page, and that page read again, make the initial reading; every other page only adds."""
        page = (list(getattr(inc, "pages", None) or []) or [""])[-1]
        tones = [t for t in getattr(inc, "tone_departments", None) or () if t]
        kind, depts = (got[0], got[1]) if got else ("", [])
        own = {dept_key(base_name(d)) for d in all_call(tones)}              # a role's tones alone: not the department
        full = [dept_key(d) for d in depts if dept_key(d) in own] if kind == FULL else []
        text = (list(getattr(inc, "page_text", None) or []) or [""])[-1]
        said = kind == FULL and said_full(text, [*depts, *tones])
        ours, named = self.auto._ours(), []
        if kind == UNITS:
            for n in latest_units(inc, self.cad.scope.roster()):
                if (u := ours.get(self._key(n))) is not None:
                    named.append(u["name"])
        covered = {dept_key(d) for d in depts} | {dept_key(base_name(t)) for t in tones}
        data = self._pages(iid)
        if data is None:
            data = {"first": page, "at": self.clock(), "kind": kind, "full": full, "said": said, "named": named,
                    "later": {}, "later_named": [], "covered": []}
        elif page == data["first"]:
            if kind:
                data.update(kind=kind, full=full, said=said, named=named or (data["named"] if kind == UNITS else []))
        else:
            for d in full:
                data["later"][d] = bool(data["later"].get(d) or said)
            data["later_named"] = sorted({*data["later_named"], *named})
        data["covered"] = sorted({*data["covered"], *covered})
        with self.store.tx() as db:
            self._put_pages(db, iid, data)

    # -- the call -----------------------------------------------------------------------------------------------

    def sweep(self) -> None:
        """Every open tracked call, the newest first (a newer full department takes rigs only assumed on an older
        one, whose pairs are then looked at again). Under AutoDispatch's lock."""
        if self.auto.mode() != "60control" or not getattr(self.cad, "full_dept_rigs", True):
            return
        for r in self.store.q("SELECT a.incident_id AS id FROM auto_incidents a JOIN incidents i ON "
                              "i.id = a.incident_id WHERE i.status IN ('pending', 'active') AND a.tracked_at IS NOT NULL "
                              "AND a.full_ok = 1 ORDER BY i.created_at DESC, i.id DESC"):
            try:
                self._call(r["id"])
            except Exception as e:  # noqa: BLE001 - one call's fault never stops the others
                self.auto.log(f"CAD: full department: {type(e).__name__}")

    def _state(self, iid: int) -> tuple[str, list]:
        row = self.store.one("SELECT * FROM auto_full WHERE incident_id = ?", (iid,))
        return (row["state"], json.loads(row["depts"])) if row else ("", [])

    def _assumed_here(self, iid: int) -> list[dict]:
        return self.store.q("SELECT a.id AS aid, a.unit_id AS id, u.name, f.from_iid, f.stands_for FROM assignments a "
                            "JOIN units u ON u.id = a.unit_id JOIN full_rigs f ON f.assignment_id = a.id WHERE "
                            f"a.incident_id = ? AND a.cleared_at IS NULL AND {assumed('a')} ORDER BY a.id", (iid,))

    def _repair(self, iid: int) -> None:
        """Rigs the rule put on whose step was never written (a fault or a failover between): their line and undo now."""
        have: set[int] = set()
        for s in self.store.q("SELECT ref FROM auto_steps WHERE incident_id = ? AND kind IN ('full', 'assign')", (iid,)):
            try:
                got = json.loads(s["ref"] or "[]")
            except ValueError:
                continue
            have.update(got if isinstance(got, list) else [got])
        lost = [r for r in self._assumed_here(iid) if r["aid"] not in have]
        if not lost:
            return
        state, done = self._state(iid)
        self.auto._step(iid, "full", "county", f"{LINE}{', '.join(r['name'] for r in lost)} dispatched", self.clock(),
                        ref=json.dumps([r["aid"] for r in lost]), own_event=True, operator=AUTO_OP)
        if state != "undone":
            self._save(iid, "on", sorted({*done, *(self._dept(r["name"]) for r in lost)}))

    def _drop_undone(self, iid: int) -> None:
        """An assumed rig on a call whose set a person took off (only a merge of calls brings one): off."""
        for r in self._assumed_here(iid):
            if self.store.full_off(iid, r["id"], AUTO_OP, "the set was taken off by a person", ""):
                with self.store.tx() as db:
                    self.store._event(db, iid, "auto", f"{r['name']} taken off (a person took the set off before)", AUTO_OP)

    def _call(self, iid: int) -> None:
        self._repair(iid)
        state, done = self._state(iid)
        if state == "undone":
            self._drop_undone(iid)
            return
        inc = self.store.incident(iid)
        words = " ".join(str(inc.get(k) or "") for k in ("subtype", "type_note", "remarks", "address"))
        if not inc["type"] or inc["type"] in NOT_TYPES or mutual_aid(words, inc["type"]) or not inc["emergency"] \
                or self.auto._notif_held(iid):
            return                               # (a non-emergency event, a notification among them: no dispatch)
        if self.auto._manual(iid, "close") or self.auto.close_pending(iid) is not None \
                or self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'close'", (iid,)):
            return
        reports = self._reports(iid)
        if not reports or all(self.auto._over(d) for d in reports):
            return
        self.note_reports(iid)
        runs, pages = self._runs(iid), self._pages(iid)

        def named(d):
            r = self._mention(runs, d)
            return r is not None and d in r["rigs"]

        def said(d):
            return bool(pages and ((pages["said"] and d in pages["full"]) or pages["later"].get(d)))

        def by_units(d):                         # the initial page named rigs, and this department's run was there
            if not pages or pages["kind"] != UNITS:
                return False
            r = self._mention(runs, d)
            return d in pages["covered"] or r is None or r["seen_at"] <= max(pages["at"], runs[0]["seen_at"])

        off = [d for d in done if (named(d) and not said(d)) or (by_units(d) and d not in pages["later"])]
        if off:
            self._narrow(iid, off, pages)
            done = [d for d in done if d not in off]
            state = "on" if done else "narrowed"
            self._save(iid, state, done)
        if done:
            self._pairs(iid, done)
            self._spare(iid, done)
        want: dict[str, str] = {}
        if pages:
            want.update({d: "radio" for d in pages["full"] if pages["kind"] == FULL and (not named(d) or said(d))})
            want.update({d: "radio" for d in pages["later"] if not named(d) or said(d)})
        for d in self._silent(reports):
            if not named(d) and not by_units(d) and not (pages and pages["kind"] and d in pages["covered"]):
                want.setdefault(d, "county")
        sets = self._sets()
        first = min((r["at"] for r in runs if r["at"]), default=inc["created_at"])
        times = {}
        for d in want:
            r = self._mention(runs, d)
            t = (r and r["at"]) or first
            if d in sets and d not in done and self.clock() - t <= MAX_AGE_S:
                times[d] = t
        if not times or (not done and self._by_hand(iid)):
            return
        r = self.auto._tracking(iid)
        try:
            opened = json.loads(r["open_srcs"] or "[]")
        except ValueError:
            opened = []
        if opened:                               # (a report never seen open: a person's)
            src = "radio" if any(want[d] == "radio" for d in times) else "county"
            self._add(iid, times, src, reports[0])
            self._save(iid, "on", [*done, *times])

    def _silent(self, reports: list[dict]) -> list[str]:
        """The departments a live report lists only a placeholder (or entry) for, no report listing a rig of theirs,
        SILENT_S after that report's dispatch."""
        live = [d for d in reports if not self.auto._over(d)]
        rigs = {self._dept(c) for d in live for c in self.first_rigs(d.get("units"))}
        out = []
        for data in live:
            for d, code in self._holders(data.get("units")):
                t = self._dispatched(data, [code])
                if d not in rigs and d not in out and t is not None and self.clock() - t >= SILENT_S:
                    out.append(d)
        return out

    def _by_hand(self, iid: int) -> bool:
        """A person put a rig of ours on the call."""
        ours = {u["id"] for u in self._units().values() if u["kind"] not in ("chief", "other")
                and not self.store.lists.placeholder(u["name"])}
        return any(r["unit_id"] in ours for r in self.store.q(
            "SELECT a.unit_id FROM assignments a JOIN hand_rigs h ON h.assignment_id = a.id WHERE a.incident_id = ?", (iid,)))

    def _save(self, iid: int, state: str, depts: list) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO auto_full (incident_id, state, depts, at) VALUES (?, ?, ?, ?)",
                       (iid, state, json.dumps(list(dict.fromkeys(depts))), self.clock()))

    # -- one unit -----------------------------------------------------------------------------------------------

    def _units(self) -> dict[str, dict]:
        return {u["name"]: u for u in self.store.units() if u["response"] == "fire" and u["board"]}

    def _rows(self, iid: int, uid: int) -> list[dict]:
        return self.store.q(f"SELECT a.*, f.off, f.assignment_id AS by_rule, {assumed('a')} AS assumed FROM assignments a "
                            "LEFT JOIN full_rigs f ON f.assignment_id = a.id WHERE a.incident_id = ? AND a.unit_id = ? "
                            "ORDER BY a.id", (iid, uid))

    def _holds(self, iid: int, u: dict) -> bool:
        """On this call now, or went to it."""
        return any(a["cleared_at"] is None or a["enroute_at"] is not None or a["onscene_at"] is not None
                   for a in self._rows(iid, u["id"]))

    def _closed(self, iid: int, u: dict) -> bool:
        """Not to be put on by the rule: a person's here, or it was on this call and came off other than by the rule
        (one now out of service came off for that, and may stay the reason)."""
        rows = self._rows(iid, u["id"])
        manual = self.auto._manual(iid, f"unit:{u['name']}")
        if rows and rows[-1]["off"]:                     # the rule's own, or another call took it
            return rows[-1]["off"] != "moved" and manual
        if self.store.lists.role(u["status"]) == "oos":  # going out of service took it off (one write): not a choice
            return bool(rows) and rows[-1]["cleared_at"] != u["status_at"]
        return bool(rows) or manual

    def _available(self, iid: int, u: dict) -> bool:
        """In service and free, or only assumed on an older call."""
        L = self.store.lists
        if (L.units.get(u["name"]) or {}).get("retired") or L.role(u["status"]) == "oos":
            return False
        if u["incident_id"] is None:
            return L.role(u["status"]) == "free"
        if u["incident_id"] == iid or not u["assumed"]:
            return False
        mine, other = self.store.incident(iid), self.store.incident(u["incident_id"])
        return (other["created_at"], other["id"]) < (mine["created_at"], mine["id"])

    def _may(self, iid: int, u: dict | None) -> bool:
        return u is not None and not self._holds(iid, u) and not self._closed(iid, u) and self._available(iid, u)

    def _put(self, iid: int, units: list[dict], t: dict, op: str, src: str, stands_for: int | None = None) -> list[int]:
        """Those units on, as dispatched at t[id], assumed, with no line each, in one write. -> their assignments."""
        if not units:
            return []
        by = "page" if src == "radio" else "county"
        rule = {"at": t, "stands_for": stands_for}
        cause = oos_cause(by, "full department", "dispatched", incident_id=iid)
        ids = [u["id"] for u in units]
        try:
            self.store.assign(iid, ids, op, by=by, rule=rule, cause=cause)
        except OosLocked:                        # one went out of service meanwhile: the others
            for uid in ids:
                try:
                    self.store.assign(iid, [uid], op, by=by, rule=rule, cause=cause)
                except OosLocked:
                    continue
        got = {r["id"]: r["aid"] for r in self._assumed_here(iid)}
        return [got[i] for i in ids if i in got]

    # -- the set ------------------------------------------------------------------------------------------------

    def _out(self, u: dict | None) -> bool:
        return u is not None and self.store.lists.role(u["status"]) == "oos" and u["status"] != UNMANNED

    def _add(self, iid: int, depts: dict, src: str, data: dict) -> None:
        """depts: department -> its dispatch time."""
        units, sets = self._units(), self._sets()
        pick: list[dict] = []
        at: dict[int, float] = {}
        for d, t in depts.items():
            x = sets[d]
            got = [units[c] for c in x["always"] if self._may(iid, units.get(c))]
            if any(self._out(units.get(c)) for c in x["always"]):
                spare = next((units[c] for c in x["spare_for_engines"] if self._may(iid, units.get(c))), None)
                got += [spare] if spare else []
            for pair in x["pairs"]:
                got += self._choose(iid, [units.get(c) for c in pair])
            pick += got
            at.update({u["id"]: t for u in got})
        op = f"{'Paging' if src == 'radio' else data.get('label') or 'County feed'} · auto"
        ids = self._put(iid, pick, at, op, src)
        if not ids:
            return
        names = [r["name"] for r in self._assumed_here(iid) if r["aid"] in ids]
        self.auto._step(iid, "full", src, f"{LINE}{', '.join(names)} dispatched", min(at.values()), ref=json.dumps(ids),
                        own_event=True, operator=op)

    def _choose(self, iid: int, pair: list) -> list[dict]:
        """The one of a pair to put on: none while either is on the call (or went), or a person took one off."""
        have = [u for u in pair if u is not None]
        if any(self._holds(iid, u) or self._closed(iid, u) for u in have):
            return []
        got = next((u for u in have if self._available(iid, u)), None)
        return [got] if got else []

    def _pairs(self, iid: int, done: list) -> None:
        """A pair's other rig on the call or moving: the one assumed here comes off. The one put on gone out of service,
        or taken by another call, before moving: the other in its place."""
        sets = self._sets()
        for d in done:
            for codes in (sets.get(d) or {}).get("pairs", ()):
                units = self._units()
                pair = [units[c] for c in codes if c in units]
                here = [u for u in pair if self._holds(iid, u)]
                if len(here) > 1:
                    later = [u for u in here if self._only_paged_later(iid, u)]
                    if later:                        # a later page's naming takes nothing off: until it moves
                        here = [u for u in here if u not in later]
                        if len(here) < 2:
                            continue
                    sure = [u for u in here if not self.store.is_assumed(iid, u["id"])] or here[:1]
                    for u in here:
                        if u not in sure and not self.auto._manual(iid, f"unit:{u['name']}"):
                            self._swap(iid, u, sure[0])
                elif not here and any(a["by_rule"] for u in pair for a in self._rows(iid, u["id"])):
                    got = self._choose(iid, pair)
                    lost = next((u for u in pair if got and u["id"] != got[0]["id"] and self._rows(iid, u["id"])), None)
                    if lost is None:
                        continue
                    why = self.store.lists.status_phrase(lost["status"], lost["name"], lost["board"]) \
                        if self.store.lists.role(lost["status"]) == "oos" else "on another call"
                    self._instead(iid, got[0], f"{lost['name']} {why}", lost)

    def _only_paged_later(self, iid: int, u: dict) -> bool:
        """On here because a later page named it: it has not moved, and no county report lists it."""
        pages = self._pages(iid)
        if not pages or u["name"] not in pages["later_named"]:
            return False
        if any(a["enroute_at"] is not None or a["onscene_at"] is not None for a in self._rows(iid, u["id"])) \
                or self.store.lists.role(u["status"]) in ("enroute", "onscene"):
            return False
        return not any(u["name"] in self.first_rigs(d.get("units")) for d in self._reports(iid))

    def _spare(self, iid: int, done: list) -> None:
        """An engine put on here gone out of service before moving: the spare."""
        sets = self._sets()
        for d in done:
            x = sets.get(d) or {}
            units = self._units()
            lost = next((units[c] for c in x.get("always", ()) if self._out(units.get(c))
                         and any(a["by_rule"] and a["assumed"] for a in self._rows(iid, units[c]["id"]))), None)
            if lost is None:
                continue
            if any(c in units and self._rows(iid, units[c]["id"]) for c in x["spare_for_engines"]):
                continue
            spare = next((units[c] for c in x["spare_for_engines"] if self._may(iid, units.get(c))), None)
            if spare:
                self._instead(iid, spare, f"{lost['name']} out of service", lost)

    def _instead(self, iid: int, u: dict, why: str, lost: dict) -> None:
        ids = self._put(iid, [u], {u["id"]: self.clock()}, AUTO_OP, "county", stands_for=lost["id"])
        if not ids:
            return
        self.auto._step(iid, "assign", "county", f"{why}: {u['name']} dispatched", self.clock(), unit=self.store.unit(u["id"]),
                        prev=u["status"], status=self.store.lists.status_for("dispatched"), col="dispatched_at",
                        ref=str(ids[0]), own_event=True, operator=AUTO_OP)

    def _swap(self, iid: int, off: dict, other: dict) -> None:
        L = self.store.lists
        a = self.auto._on_here(iid, other["id"])
        moved = next((x for x in reversed(self._rows(iid, other["id"]))
                      if x["enroute_at"] is not None or x["onscene_at"] is not None), None)
        if a is not None and L.role(other["status"]) in ("enroute", "onscene"):
            said = L.status_phrase(other["status"], other["name"], other["board"])
        elif moved is not None:
            said = L.status_phrase(L.status_for("onscene" if moved["onscene_at"] else "enroute"), other["name"], other["board"])
        else:
            said = "on this call"
        text = f"{other['name']} {said}: {off['name']} taken off"
        if self.store.full_off(iid, off["id"], "Full department · auto", text, "swap"):
            self.auto._step(iid, "swap", "county", text, self.clock(), unit=off, ref=str(other["id"]), own_event=True,
                            operator="Full department · auto")

    def _narrow(self, iid: int, depts: list, pages: dict | None) -> None:
        """The rigs still assumed here of those departments come off, never one a page named (on_page may not have
        put it there yet: it is really on it)."""
        keep = {*(pages or {}).get("named", ()), *(pages or {}).get("later_named", ())}
        off = []
        for r in self._assumed_here(iid):
            if r["name"] in keep:
                self.store.full_firm(iid, r["id"])
            elif self._dept(r["name"]) in depts and not self.auto._manual(iid, f"unit:{r['name']}") \
                    and self.store.full_off(iid, r["id"], "Paging · auto", "specific units", "scope"):
                off.append(r["name"])
        if off:
            why = "Page: specific units" if pages and pages["kind"] == UNITS else "Specific units"
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"{why}: {', '.join(off)} taken off", "Paging · auto")

    # -- the end, and a person ----------------------------------------------------------------------------------

    def release(self, iid: int, t: float, op: str, label: str) -> list[int]:
        """The county has the call in service: the rigs still assumed come off (undoing the close puts them back).
        -> their steps."""
        steps, names = [], []
        for r in self.store.q(f"SELECT u.id, u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                              f"a.incident_id = ? AND a.cleared_at IS NULL AND {assumed('a')} ORDER BY a.id", (iid,)):
            if self.auto._manual(iid, f"unit:{r['name']}"):
                continue
            prev = self.store.unit(r["id"])["status"]
            if self.store.full_off(iid, r["id"], op, f"{label} in service", ""):
                u = self.store.unit(r["id"])
                steps.append(self.auto._step(iid, "status", "county", f"{r['name']} released", t, unit=u, prev=prev,
                                             status=u["status"], ref="in_service"))
                names.append(r["name"])
        if names:
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"{label} in service: {', '.join(names)} released", op, at=t)
        return steps

    def undo(self, iid: int, s: dict, operator: str) -> None:
        """The set taken back: every rig the rule put on this call that has not moved comes off (substitutes and the
        spare too), each a person's from now on, and none goes on again. Rigs it took from an older call whose set is
        still on go back there."""
        rows = [r for r in self._assumed_here(iid)
                if self.store.full_off(iid, r["id"], operator, "automatic dispatch undone", "")]
        if not rows:
            raise CadError("those units have moved on: set their status")
        off = [r["name"] for r in rows]
        self.auto.mark_units(iid, off, operator)
        self._save(iid, "undone", [])
        aids = {r["aid"] for r in rows}
        with self.store.tx() as db:
            for x in db.execute("SELECT id, kind, ref FROM auto_steps WHERE incident_id = ? AND kind IN ('full', 'assign') "
                                "AND undone_at IS NULL AND id != ?", (iid, s["id"])).fetchall():
                if x["kind"] == "full" or x["ref"] in {str(a) for a in aids}:
                    db.execute("UPDATE auto_steps SET undone_at = ? WHERE id = ?", (self.clock(), x["id"]))
            self.store._event(db, iid, "status", f"{', '.join(off)} off this call (automatic dispatch undone)", operator)
        older: dict[int, list] = {}
        for r in rows:
            if r["from_iid"] and r["from_iid"] != iid:
                older.setdefault(r["from_iid"], []).append(r["id"])
        for f, uids in older.items():
            self._give_back(f, uids, iid)

    def _give_back(self, iid: int, uids: list, newer: int) -> None:
        if self.store.incident(iid)["status"] not in ("pending", "active") or self._state(iid)[0] != "on":
            return
        units, at, gone = [], {}, []
        for uid in uids:
            u = self.store.unit(uid)
            if u["incident_id"] is not None or self.store.lists.role(u["status"]) != "free" \
                    or self.auto._manual(iid, f"unit:{u['name']}"):
                continue
            for r in self._assumed_here(iid):
                if r["stands_for"] == uid and self.store.full_off(iid, r["id"], AUTO_OP, f"{u['name']} back", "swap"):
                    gone.append(r["name"])
            before = self._rows(iid, uid)
            at[uid] = (before and before[-1]["dispatched_at"]) or self.clock()
            units.append(u)
        ids = self._put(iid, units, at, AUTO_OP, "county")
        if not ids:
            return
        names = [r["name"] for r in self._assumed_here(iid) if r["aid"] in ids]
        text = f"{LINE}{', '.join(names)} back from {self.store.incident(newer)['number']}" \
               + (f", {', '.join(gone)} taken off" if gone else "")
        self.auto._step(iid, "full", "county", text, self.clock(), ref=json.dumps(ids), own_event=True, operator=AUTO_OP)

    # -- calls folded into one ------------------------------------------------------------------------------------

    def fold(self, db, old: int, iid: int, now: float) -> None:
        """In the caller's transaction (Sources._merge, after its units moved): the state and the set's steps to the
        kept call. "undone" wins; the kept call's own named rigs come next (_call narrows); then "on"."""
        rows = {r["incident_id"]: r for r in db.execute("SELECT * FROM auto_full WHERE incident_id IN (?, ?)", (old, iid))}
        a, b = rows.get(old), rows.get(iid)
        if a is not None:
            states = [x["state"] for x in (a, b) if x is not None]
            state = next((v for v in ("undone", "on") if v in states), states[0])
            depts = list(dict.fromkeys(d for x in (b, a) if x is not None and x["state"] == "on" for d in json.loads(x["depts"])))
            db.execute("INSERT OR REPLACE INTO auto_full (incident_id, state, depts, at) VALUES (?, ?, ?, ?)",
                       (iid, state, json.dumps(depts if state == "on" else []), now))
            db.execute("UPDATE auto_incidents SET full_ok = 1 WHERE incident_id = ?", (iid,))
        db.execute("UPDATE auto_steps SET incident_id = ? WHERE incident_id = ? AND kind IN ('full', 'swap', 'assign')",
                   (iid, old))
        # a unit on both calls: really on the old one, it is really on the kept one
        db.execute("UPDATE full_rigs SET firm_at = ? WHERE firm_at IS NULL AND assignment_id IN (SELECT k.id FROM "
                   "assignments k JOIN assignments o ON o.unit_id = k.unit_id AND o.incident_id = ? AND o.cleared_at = ? "
                   f"WHERE k.incident_id = ? AND k.cleared_at IS NULL AND NOT {assumed('o')})", (now, old, now, iid))
        # one a person took off the kept call: never back by a merge
        for r in db.execute("SELECT a.id AS aid, a.unit_id, u.name, u.status, f.prev FROM assignments a JOIN units u ON "
                            "u.id = a.unit_id JOIN full_rigs f ON f.assignment_id = a.id JOIN manual_edits m ON "
                            "m.incident_id = a.incident_id AND m.field = 'unit:' || u.name WHERE a.incident_id = ? AND "
                            f"a.cleared_at IS NULL AND {assumed('a')}", (iid,)).fetchall():
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, r["aid"]))
            if self.store.lists.role(r["status"]) != "oos":
                db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (r["prev"], now, r["unit_id"]))
                self.store._history(db, r["unit_id"], r["status"], r["prev"], iid, AUTO_OP, now, "taken off by a person before")
            self.store._event(db, iid, "auto", f"{r['name']} taken off (a person took it off before)", AUTO_OP, at=now)
        self.move_pages(db, old, iid)

    def move_pages(self, db, old: int, iid: int) -> None:
        """A call's pages went to another (a card swept up, a fold): the earlier first page is the initial one."""
        got = {r["incident_id"]: json.loads(r["data"]) for r in db.execute(
            "SELECT * FROM auto_full_pages WHERE incident_id IN (?, ?)", (old, iid))}
        a, b = got.get(old), got.get(iid)
        if a is None:
            return
        if b is not None:
            first, other = sorted((a, b), key=lambda x: x["at"])
            for d in other["full"]:
                first["later"][d] = bool(first["later"].get(d) or other["said"])
            first["later"].update({k: v or first["later"].get(k, False) for k, v in other["later"].items()})
            first["later_named"] = sorted({*first["later_named"], *other["named"], *other["later_named"]})
            first["covered"] = sorted({*first["covered"], *other["covered"]})
            a = first
        self._put_pages(db, iid, a)
