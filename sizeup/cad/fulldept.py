"""Full department rigs (60 Control mode, a tracked incident): the county seldom says which rigs a full department call
gets, so automation puts them on, as dispatched.

    who     per department paged, the data file's "full_department": each of "always"; one of each of "pairs" [first,
            second] (the second when the first is out, unmanned or working another call); one of "spare_for_engines"
            while an engine of "always" is out of service (not merely unmanned). Never a unit out of service
    when    the page's reading is a full department and the county's first report listed no rig of ours, or the page said
            "full department" outright; with no page reading SILENT_S after the county's dispatch, a report listing only
            a department placeholder. A page naming rigs means those only. Never on a non-emergency event (a notification
            among them), a mutual aid call (MA_TYPE) or one with no type; never once the county has it over
    once    the set goes on once (auto_full). After that only a pair is looked at again, and a later page: one naming
            rigs takes off the others that have not moved; a full one adds again
    assumed a rig on by this rule alone that nothing says went (sizeup/cad/store.py assumed()): another call takes it
            (the county lists it, a page names it, it is heard responding there, a person, a newer full department); a
            pair's other rig on the call or moving takes it off; the county's in service releases it; alerts, radio
            links, rig sharing and reports leave it out
    person  a rig a person took off, put on or changed (manual_edits) is never touched again on that call
    steps   one "full" step for the set (one undo), one "swap" line per swap
"""

from __future__ import annotations

import json

from sizeup.cad.lists import HOME_DEPARTMENT
from sizeup.cad.oos import cause as oos_cause
from sizeup.cad.scope import FULL, UNITS, dept_key
from sizeup.cad.sources import PAGING, is_placeholder
from sizeup.cad.store import OosLocked, assumed

SILENT_S = 90.0                  # no page this long after the county's dispatch: its placeholder alone is enough
MA_TYPE = "MA"
UNMANNED = "UNMANNED"            # out of service, but no reason to send the spare engine
LINE = "Full department: "

SCHEMA = """
CREATE TABLE IF NOT EXISTS auto_full (
  incident_id INTEGER PRIMARY KEY,
  state TEXT NOT NULL,                  -- on | narrowed (a later page named rigs) | undone (a person: stays off)
  depts TEXT NOT NULL DEFAULT '[]',     -- the departments whose set went on (dept_key)
  at REAL NOT NULL
);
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

    def _reports(self, iid: int) -> list[dict]:
        return [json.loads(r["data"] or "{}") for r in self.store.q(
            "SELECT data FROM source_reports WHERE incident_id = ? AND source != ? AND merged_into = '' "
            "ORDER BY rank, first_seen", (iid, PAGING))]

    def _silent(self, reports: list[dict]) -> list[str]:
        """The departments of a county report listing only a department placeholder (or entry) and no rig of ours,
        SILENT_S after its dispatch; else none."""
        data = reports[0]
        units = data.get("units") or []
        if self.first_rigs(units):
            return []
        L, entries = self.store.lists, self.auto._depts()
        found, codes = [], []
        for n in units:
            if self._key(n) in entries:
                found.append(entries[self._key(n)])
                codes.append(n)
            elif is_placeholder(n) or L.placeholder(str(n)):
                found.append(L.department_of(str(n)) or HOME_DEPARTMENT)
                codes.append(n)
        if not found:
            return []
        times, uts = data.get("times") or {}, data.get("unit_times") or {}
        t = times.get("dispatched") or next((v for c in codes if (v := (uts.get(c) or {}).get("dispatched"))), None)
        if t is None or self.clock() - t < SILENT_S:
            return []
        return found

    def _want(self, iid: int, first: list, reports: list[dict]) -> tuple[str, list[str], str]:
        """(FULL | UNITS | "", the departments' keys, the step's source)."""
        page = self.cad.scope.page_reading(iid)
        if page is not None:
            kind, depts, said = page
            if kind == UNITS:
                return UNITS, [], "radio"
            if first and not said:
                return "", [], ""            # the county named rigs at the call's creation: those only
            depts, src = self.cad.scope.paged(iid) or depts, "radio"
        else:
            if first:
                return "", [], ""
            depts, src = self._silent(reports), "county"
        sets = self._sets()
        keys = list(dict.fromkeys(dept_key(d) for d in depts if dept_key(d) in sets))
        return (FULL, keys, src) if keys else ("", [], "")

    # -- the call -----------------------------------------------------------------------------------------------

    def sweep(self) -> None:
        """Every open tracked call, the newest first (a newer full department takes rigs only assumed on an older
        one, whose pairs are then looked at again). Under AutoDispatch's lock."""
        if self.auto.mode() != "60control" or not getattr(self.cad, "full_dept_rigs", True):
            return
        for r in self.store.q("SELECT a.incident_id AS id, a.first_rigs FROM auto_incidents a JOIN incidents i ON "
                              "i.id = a.incident_id WHERE i.status IN ('pending', 'active') AND a.tracked_at IS NOT NULL "
                              "AND a.first_rigs IS NOT NULL ORDER BY i.created_at DESC, i.id DESC"):
            try:
                self._call(r["id"], json.loads(r["first_rigs"]))
            except Exception as e:  # noqa: BLE001 - one call's fault never stops the others
                self.auto.log(f"CAD: full department: {type(e).__name__}")

    def _call(self, iid: int, first: list) -> None:
        inc = self.store.incident(iid)
        if not inc["type"] or inc["type"] == MA_TYPE or not inc["emergency"] or self.auto._notif_held(iid):
            return                               # (a non-emergency event, a notification among them: no dispatch)
        if self.auto._manual(iid, "close") or self.auto.close_pending(iid) is not None \
                or self.store.one("SELECT 1 AS x FROM auto_steps WHERE incident_id = ? AND kind = 'close'", (iid,)):
            return
        reports = self._reports(iid)
        if not reports or all(self.auto._over(d) for d in reports):
            return
        row = self.store.one("SELECT * FROM auto_full WHERE incident_id = ?", (iid,))
        state, done = (row["state"], json.loads(row["depts"])) if row else ("", [])
        if state == "undone":
            return
        kind, depts, src = self._want(iid, first, reports)
        if kind == UNITS:
            self._narrow(iid)
            return
        if state == "on":
            self._pairs(iid, done)
            self._spare(iid, done)
        if kind == FULL:
            new = [d for d in depts if state != "on" or d not in done]
            r = self.auto._tracking(iid)
            try:
                opened = json.loads(r["open_srcs"] or "[]")
            except ValueError:
                opened = []
            if new and opened:                   # (a report never seen open: a person's)
                self._add(iid, new, src, reports[0])
                self._save(iid, "on", list(dict.fromkeys([*(done if state == "on" else []), *new])))

    def _save(self, iid: int, state: str, depts: list) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO auto_full (incident_id, state, depts, at) VALUES (?, ?, ?, ?)",
                       (iid, state, json.dumps(depts), self.clock()))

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

    def _put(self, iid: int, units: list[dict], t: float, op: str, src: str) -> list[int]:
        """Those units on, as dispatched, assumed, with no line each. -> their assignments."""
        out = []
        for u in units:
            u = self.store.unit(u["id"])
            prev = u["status"]
            if u["assumed"]:                     # from an older call: back to what it was free as there
                r = self.store.one("SELECT f.prev FROM full_rigs f JOIN assignments a ON a.id = f.assignment_id WHERE "
                                   "a.unit_id = ? AND a.cleared_at IS NULL", (u["id"],))
                prev = r["prev"] if r else self.store.lists.free_for(u["name"], u["board"])
            try:
                self.store.assign(iid, [u["id"]], op, by="page" if src == "radio" else "county", silent=True,
                                  cause=oos_cause("page" if src == "radio" else "county", "full department",
                                                  "dispatched", incident_id=iid))
            except OosLocked:
                continue
            a = self.auto._on_here(iid, u["id"])
            if a is None:
                continue
            with self.store.tx() as db:
                db.execute("INSERT OR REPLACE INTO full_rigs (assignment_id, prev, added_at) VALUES (?, ?, ?)",
                           (a["id"], prev, self.clock()))
                db.execute("UPDATE assignments SET dispatched_at = ? WHERE id = ?", (t, a["id"]))
                self.store.dispatch_not_after_status(db, a["id"])
            out.append(a["id"])
        return out

    # -- the set ------------------------------------------------------------------------------------------------

    def _out(self, u: dict | None) -> bool:
        return u is not None and self.store.lists.role(u["status"]) == "oos" and u["status"] != UNMANNED

    def _add(self, iid: int, depts: list, src: str, data: dict) -> None:
        units, sets = self._units(), self._sets()
        pick: list[dict] = []
        for d in depts:
            x = sets[d]
            pick += [units[c] for c in x["always"] if self._may(iid, units.get(c))]
            if any(self._out(units.get(c)) for c in x["always"]):
                spare = next((units[c] for c in x["spare_for_engines"] if self._may(iid, units.get(c))), None)
                pick += [spare] if spare else []
            for pair in x["pairs"]:
                pick += self._choose(iid, [units.get(c) for c in pair])
        if not pick:
            return
        times = data.get("times") or {}
        t = times.get("dispatched") or self.clock()
        op = f"{'Paging' if src == 'radio' else data.get('label') or 'County feed'} · auto"
        ids = self._put(iid, pick, t, op, src)
        if not ids:
            return
        names = [r["name"] for r in self.store.q(
            f"SELECT u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE a.id IN ({','.join('?' * len(ids))}) "
            "ORDER BY a.id", ids)]
        self.auto._step(iid, "full", src, f"{LINE}{', '.join(names)} dispatched", t, ref=json.dumps(ids), own_event=True,
                        operator=op)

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
                    self._instead(iid, got[0], f"{lost['name']} {why}")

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
                self._instead(iid, spare, f"{lost['name']} out of service")

    def _instead(self, iid: int, u: dict, why: str) -> None:
        if not self._put(iid, [u], self.clock(), "Full department · auto", "county"):
            return
        self.auto._step(iid, "assign", "county", f"{why}: {u['name']} dispatched", self.clock(), unit=self.store.unit(u["id"]),
                        prev=u["status"], status=self.store.lists.status_for("dispatched"), col="dispatched_at",
                        own_event=True, operator="Full department · auto")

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

    def _narrow(self, iid: int) -> None:
        """A page naming rigs: every rig still assumed here comes off (those it named were kept: full_firm)."""
        off = [u["name"] for u in self._units().values()
               if u["assumed"] and not self.auto._manual(iid, f"unit:{u['name']}")
               and self.store.full_off(iid, u["id"], "Paging · auto", "page: specific units", "scope")]
        row = self.store.one("SELECT state FROM auto_full WHERE incident_id = ?", (iid,))
        if off:
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"Page: specific units: {', '.join(off)} taken off", "Paging · auto")
        if off or (row and row["state"] == "on"):
            self._save(iid, "narrowed", [])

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
        """The set taken back: every rig of it not moved comes off, each a person's from now on, and none goes on again."""
        ids = json.loads(s["ref"] or "[]")
        rows = self.store.q(f"SELECT u.id, u.name, a.id AS aid FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                            f"a.id IN ({','.join('?' * len(ids)) or 'NULL'})", ids)
        off = [r["name"] for r in rows if self.store.full_off(iid, r["id"], operator, "automatic dispatch undone", "")]
        if not off:
            from sizeup.cad.store import CadError
            raise CadError("those units have moved on: set their status")
        self.auto.mark_units(iid, [r["name"] for r in rows], operator)
        self._save(iid, "undone", [])
        with self.store.tx() as db:
            self.store._event(db, iid, "status", f"{', '.join(off)} off this call (automatic dispatch undone)", operator)
