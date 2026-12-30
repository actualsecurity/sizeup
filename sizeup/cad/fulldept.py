"""Full department rigs (60 Control mode, a tracked incident): the county seldom says which rigs a full department call
gets, so automation puts them on, as dispatched.

    who     per department, the data file's "full_department": each of "always"; one of each of "pairs" [first, second]
            (the second when the first is out, unmanned or working another call); one of "spare_for_engines" while an
            engine of "always" is out of service (not merely unmanned). Never a unit out of service
    named   each department is judged by the first version of its run's report (within CREATION_S) that lists a rig or
            a placeholder / entry, the ruling feed's before a lesser one's: a rig of its own there means the county's
            rigs only, unless its page said "full department"
    when    the call's page is a full department with that department's own tones (not a role's alone); with no page for
            it, SILENT_S after its run's dispatch, a report listing only its placeholder. Within MAX_AGE_S of that
            dispatch, on a call opened while 60 Control mode and the switch were on, with no rig put on by hand before.
            Never on a non-emergency event, a drill, mutual aid (the county's type or words, even under a person's
            type, or a page's) or a call with no type;
            never once the county has it over
    pages   within REPEAT_S of the call's first page (that page, read again by the other speech engine, or repeated)
            the latest reading of a department decides, both ways: rigs named take its set off, a full department puts
            it on, back too. After that a page naming a rig adds it and takes nothing off, and only a later page that
            says "full department" puts back a department narrowed away (any full department page adds one that wasn't)
    upgrade "upgrade of your last alarm" (#1650) only adds, whenever it airs: the set's 10 minutes count from that page,
            and rigs a person put on by hand don't keep it off
    once    the set goes on once (auto_full). After that only a pair and the spare are looked at again (at any age)
    assumed a rig on by this rule alone that nothing says went (sizeup/cad/store.py assumed()): another call takes it
            (the county lists it, a page names it, it is heard responding there, a person, a newer full department); a
            pair's other rig on the call or moving takes it off; the county's in service releases it; alerts, radio
            links, rig sharing and reports leave it out
    engines a page asking one of ours for its engine(s) ("your engine", "one engine"): every engine of its "always"
            (none there: the engines it lists at all), the spare by its own rule, no ladder or rescue. Put on once,
            assumed like the set, and on mutual aid and out of town too: which one goes is the chiefs' call. A reading
            in the initial window naming rigs instead, or a county report naming an engine at creation, narrows it
    person  a rig a person took off, put on or changed (manual_edits) is never touched again on that call
    steps   one "full" step for the set, one "swap" line per swap. One undo takes off every rig the rule put there that
            has not moved
    merged  calls folded into one (sources.py): the state and steps go to the kept call (fold); a set undone stays
            undone on the call the county event carries on as
    safety  nothing here may stop or roll back a feed's, a page's or a person's action: every hook is after theirs and
            in its own try
    cost    one snapshot of the open calls per sweep (again after a write); nothing at all while nothing changed
"""

from __future__ import annotations

import json
import re

from sizeup.cad.pagematch import mutual_aid
from sizeup.cad.scope import FULL_WORDS, FILLER, FULL, UNITS, all_call, dept_key, kind_asked, latest_units, said_full
from sizeup.cad.sources import PAGING, is_placeholder
from sizeup.cad.store import CadError, app_left, assumed
from sizeup.cad.upgrade import UPGRADE, read_upgrade
from sizeup.dispatch import WHOLE, YOUR_RIG, _norm, parse
from sizeup.radio.tones import base_name

SILENT_S = 90.0                  # no page this long after the run's dispatch: its placeholder alone is enough
CREATION_S = 60.0                # a report's versions this long after its first are still the call's creation
REPEAT_S = 120.0                 # the initial window: the first page, its re-readings, a repeat: the latest decides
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
  away TEXT NOT NULL DEFAULT '[]',      -- departments a page naming rigs narrowed away: only a later page asks again
  at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS auto_engines (      -- departments whose engines a page asked for and were put on
  incident_id INTEGER PRIMARY KEY, depts TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS auto_full_runs (   -- each report's FIRST version: who it named, who only held a place
  incident_id INTEGER NOT NULL, source TEXT NOT NULL, ref TEXT NOT NULL,
  at REAL,                              -- its dispatch time
  seen_at REAL NOT NULL,
  rank INTEGER NOT NULL DEFAULT 0,      -- the feed's (lower rules)
  rigs TEXT NOT NULL, holders TEXT NOT NULL,    -- departments (dept_key)
  PRIMARY KEY (incident_id, source, ref)
);
CREATE TABLE IF NOT EXISTS auto_full_pages (  -- each page that reached the call, as last read
  incident_id INTEGER NOT NULL, page TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY (incident_id, page)
);
"""


_BETWEEN = r"[\s,:-]+(?:(?:respond|send|with|requesting|we need)\b[\s,]*(?:with )?)?"
_STREET = (r"(?!\s+(?:road|rd|street|st|avenue|ave|av|lane|ln|drive|dr|place|pl|boulevard|blvd|turnpike|parkway|pkwy|"
           r"ridge|court|way|hill|terrace|circle|park)\b)")


# Our two departments' names as speech-to-text writes them on real pages: for this rule's reading of the words only.
# "4 chester" only right before "full" / "fire" / "department" (else a house number).
_MISHEARD = (
    ("port chester", r"portchester|porchester|por chester|fort chester|fortchester|forchester|"
                     r"4 chester(?=[\s,]+(?:full|fire|department)\b)"),
    ("rye brook", r"ryebrook|rybrook|ry brook"),
)
_FOR_A = r"(?:(?:for )?(?:just )?a )?"       # "Rye a full response", "for just a full department"


_READ = 2000                     # characters of a page's words read by name
# what may stand before the name that opens a page or a sentence: "0 Rye ...", "60 Control, Rye ..."
_OPENING = r"\s*(?:(?:\d+|60[\s-]*control|control|attention|all|uh|um|okay|ok)\b[\s,:.-]*)*"


def said_of(text: str, ours, others, toned: bool = True) -> tuple[set, bool]:
    """What a page's words say by name: (ours paged in full: "Port Chester, full department response", whatever the
    tones; another town's fire). Another town's: its name STARTS the page or a sentence with the full wording right
    after ("0 Rye a full response. ..."), and neither of ours is said in full or named at the page's start. In doubt
    it is ours (the set goes on): without another department's own tones (toned) one of ours must be named too, as
    "Rye, full response" alone may be Rye Brook's page with "Brook" lost. ours / others: department keys ("port chester")."""
    from sizeup.dispatch import _norm
    t = _norm(str(text or "")[:_READ])
    for name, heard in _MISHEARD:
        t = re.sub(rf"\b(?:{heard})\b", name, t)
    mine = "|".join(map(re.escape, sorted(ours, key=len, reverse=True)))
    theirs = "|".join(map(re.escape, sorted(others, key=len, reverse=True)))
    outright = bool(FULL_WORDS.search(t))
    full = set()
    for m in re.finditer(rf"\b({mine})\b{_STREET}", t):
        name, rest = m.group(1), t[m.end():]
        lead = re.match(FILLER + _BETWEEN, rest)
        if lead is None:
            continue
        rest = rest[lead.end():]
        rest = rest[re.match(_FOR_A + r"(?=full\b)|", rest).end():]
        if FULL_WORDS.match(rest) or (not outright and rest.startswith("full") and said_full(t[m.start():], [name])):
            full.add(name)
    if full or re.match(rf"{_OPENING}(?:{mine})\b", t):
        return full, False
    if not toned and not re.search(rf"\b(?:{mine})\b{_STREET}", t):
        return full, False
    opens = rf"(?:^|[.;!?]){_OPENING}(?:{theirs})\b{_STREET}{FILLER}[\s,:-]+{_FOR_A}"
    return full, any(FULL_WORDS.match(t, m.end()) for m in re.finditer(opens, t))


class _Snap:
    """The open calls and all the sweep asks about them, read once (again after a write: FullDept.snap)."""

    def __init__(self, full: "FullDept"):
        store = full.store
        self.rev = store.rev
        self.calls = {r["id"]: r for r in store.q(
            "SELECT i.*, a.open_srcs FROM auto_incidents a JOIN incidents i ON i.id = a.incident_id WHERE "
            "i.status IN ('queued', 'pending', 'active') AND a.tracked_at IS NOT NULL AND a.full_ok = 1 "
            "ORDER BY i.created_at DESC, i.id DESC")}
        everyone = store.units()
        self.units = {u["name"]: u for u in everyone if u["response"] == "fire" and u["board"]}
        self.by_id = {u["id"]: u for u in everyone}
        self.ours = full.auto._ours(everyone)
        ids = tuple(self.calls)
        marks = ",".join("?" * len(ids)) or "NULL"

        def per(sql: str) -> dict:
            out: dict[int, list] = {}
            for r in store.q(sql.format(marks), ids):
                out.setdefault(r["incident_id"], []).append(r)
            return out

        self.rows = per(f"SELECT a.*, f.off, f.assignment_id AS by_rule, {assumed('a')} AS assumed, "
                        "h.assignment_id AS hand FROM assignments a "
                        "LEFT JOIN full_rigs f ON f.assignment_id = a.id LEFT JOIN hand_rigs h ON h.assignment_id = a.id "
                        f"WHERE NOT {app_left('a')} AND a.incident_id IN ({{}}) ORDER BY a.id")
        self.engines = {k: json.loads(v[0]["depts"])
                        for k, v in per("SELECT * FROM auto_engines WHERE incident_id IN ({})").items()}
        self.state = {k: (v[0]["state"], json.loads(v[0]["depts"]), json.loads(v[0]["away"]))
                      for k, v in per("SELECT * FROM auto_full WHERE incident_id IN ({})").items()}
        self.runs = {k: [dict(r, rigs=json.loads(r["rigs"]), holders=json.loads(r["holders"])) for r in v]
                     for k, v in per("SELECT * FROM auto_full_runs WHERE incident_id IN ({}) ORDER BY rowid").items()}
        self.pages = {k: [json.loads(r["data"]) for r in v]
                      for k, v in per("SELECT * FROM auto_full_pages WHERE incident_id IN ({}) ORDER BY rowid").items()}
        self.reports = {k: [dict(r, data=json.loads(r["data"] or "{}")) for r in v] for k, v in per(
            f"SELECT incident_id, source, ref, rank, data FROM source_reports WHERE source != '{PAGING}' AND "
            "merged_into = '' AND incident_id IN ({}) ORDER BY rank, first_seen, ref").items()}
        self.steps = per("SELECT incident_id, kind, ref FROM auto_steps WHERE incident_id IN ({})")
        self.manual = {(r["incident_id"], r["field"]) for v in per(
            "SELECT incident_id, field FROM manual_edits WHERE incident_id IN ({})").values() for r in v}
        # a call the county event of a set taken off carries on as (its report retired into this one's)
        self.carried = {r["iid"] for r in store.q(
            "SELECT n.incident_id AS iid FROM auto_full f JOIN source_reports r ON r.incident_id = f.incident_id JOIN "
            "source_reports n ON n.source = r.source AND n.ref = r.merged_into WHERE f.state = 'undone' AND "
            "r.merged_into != '' AND n.incident_id != f.incident_id")}


class FullDept:
    def __init__(self, auto):
        self.auto, self.cad, self.store, self.clock = auto, auto.cad, auto.store, auto.clock
        self._snap: _Snap | None = None
        self._seen, self._due = None, 0.0        # what the last full sweep saw; the next time gate
        with self.store.lock:
            self.store.db.executescript(SCHEMA)

    def snap(self) -> _Snap:
        if self._snap is None or self._snap.rev != self.store.rev:
            self._snap = _Snap(self)
        return self._snap

    # -- reading ------------------------------------------------------------------------------------------------

    def first_rigs(self, units, ours: dict | None = None) -> list[str]:
        """The rigs of ours in a county report's unit list: fire apparatus, never a chief, a placeholder or a
        department's entry."""
        ours, depts = ours if ours is not None else self.snap().ours, self.auto._depts()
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
        """A rig's department: the block that lists it, else the unit's own; "" for a code the lists don't know."""
        for d, x in self._sets().items():
            if code in x["always"] or code in x["spare_for_engines"] or any(code in p for p in x["pairs"]):
                return d
        return dept_key(self.store.lists.department_of(code))

    def _holders(self, units) -> list[tuple[str, str]]:
        """(department, the code) of each department entry, or placeholder of a department the lists know."""
        L, entries, out = self.store.lists, self.auto._depts(), []
        for n in units or []:
            if self._key(n) in entries:
                out.append((dept_key(entries[self._key(n)]), n))
            elif (is_placeholder(n) or L.placeholder(str(n))) and (d := L.department_of(str(n))):
                out.append((dept_key(d), n))
        return out

    @staticmethod
    def _dispatched(data: dict, codes=()) -> float | None:
        times, uts = data.get("times") or {}, data.get("unit_times") or {}
        return times.get("dispatched") or next((v for c in codes if (v := (uts.get(c) or {}).get("dispatched"))), None)

    def note_reports(self, iid: int) -> None:
        """Each live report as the call's creation had it: the first of its versions within CREATION_S of the first
        that lists a rig or a placeholder (on_feed, and every sweep)."""
        s, now = self.snap(), self.clock()
        had = {(r["source"], r["ref"]): r for r in s.runs.get(iid, [])}
        for r in s.reports.get(iid, []):
            old = had.get((r["source"], r["ref"]))
            if old and (old["rigs"] or old["holders"] or now - old["seen_at"] > CREATION_S):
                continue
            units = r["data"].get("units") or []
            rigs = sorted({self._dept(c) for c in self.first_rigs(units, s.ours)})
            held = self._holders(units)
            if old and not rigs and not held:
                continue
            with self.store.tx() as db:
                db.execute("INSERT OR IGNORE INTO auto_full_runs (incident_id, source, ref, seen_at, rank, rigs, holders) "
                           "VALUES (?, ?, ?, ?, ?, '[]', '[]')", (iid, r["source"], r["ref"], now, r["rank"]))
                db.execute("UPDATE auto_full_runs SET at = ?, rigs = ?, holders = ? WHERE incident_id = ? AND source = ? "
                           "AND ref = ?", (self._dispatched(r["data"], [c for _, c in held]), json.dumps(rigs),
                                           json.dumps(sorted({d for d, _ in held})), iid, r["source"], r["ref"]))

    @staticmethod
    def _mention(runs: list, d: str) -> dict | None:
        """The version that judges a department: the ruling feed's, where it has one."""
        best = min((r["rank"] for r in runs if r["rigs"] or r["holders"]), default=0)
        return next((r for r in sorted(runs, key=lambda r: r["rank"] != best)
                     if d in r["rigs"] or d in r["holders"]), None)

    # -- the pages ----------------------------------------------------------------------------------------------

    def page_read(self, iid: int, inc, got) -> None:
        """A page reached the call (Scope.on_page; got: its reading (kind, departments) or None)."""
        page = (list(getattr(inc, "pages", None) or []) or [""])[-1]
        heard = (list(getattr(inc, "page_starts", None) or []) or [self.clock()])[-1]
        tones = [t for t in getattr(inc, "tone_departments", None) or () if t]
        kind, depts = (got[0], got[1]) if got else ("", [])
        own = {dept_key(base_name(d)) for d in all_call(tones)}              # a role's tones alone: not the department
        full = [dept_key(d) for d in depts if dept_key(d) in own] if kind == FULL else []
        text = (list(getattr(inc, "page_text", None) or []) or [""])[-1]
        sets = self._sets()
        by_name, other = said_of(text, set(sets), self._other_towns(), toned=bool(own - set(sets)))
        said = kind == FULL and said_full(text, [*depts, *tones])
        whole = bool(WHOLE.search(_norm(text)))          # the whole department in words
        roster = self.cad.scope.roster()
        parsed = parse(text, roster)
        asked = kind_asked(parsed, tones, self.cad.scope.kind_rig) if kind == UNITS else []
        by_kind = bool(asked)                                      # "your Rescue"
        engines = sorted({dept_key(d) for d, k in asked if k == "engine"})
        if by_name and kind != UNITS:            # named in the words with "full department": whatever the tones
            kind, said = FULL, True
            full = sorted({*full, *by_name})
        ours, named = self.auto._ours(), []
        if kind == UNITS or read_upgrade(text) == UPGRADE:         # (an upgrade's rigs are named beside "full")
            for n in latest_units(inc, self.cad.scope.roster()):
                if (u := ours.get(self._key(n))) is not None:
                    named.append(u["name"])
        toned = {dept_key(base_name(t)) for t in tones}
        new = {"heard": heard, "kind": kind, "full": full, "said": said, "named": named, "other": other,
               "covered": sorted({dept_key(d) for d in depts} | toned | by_name),
               "role": sorted(toned - own - by_name),
               "mutual": mutual_aid(" ".join(getattr(inc, "page_text", None) or [])), "read": self.clock(),
               "by_kind": by_kind, "engines": engines,
               "upgrade": read_upgrade(text) == UPGRADE,         # (#1650) adds, never narrows; its own time counts
               "your": bool(YOUR_RIG.search(_norm(text))), "town": bool(by_kind and parsed.town),
               "lent": []}                                        # the rigs asked for by kind alone (lent())
        for n in self.cad.scope.kind_rigs(inc):
            if (u := ours.get(self._key(n))) is not None:
                new["lent"].append(u["name"])
        r = self.store.one("SELECT data FROM auto_full_pages WHERE incident_id = ? AND page = ?", (iid, page))
        if r is not None:                        # read again: the new reading, where it has one
            old = json.loads(r["data"])
            lost = old.get("by_kind") and kind == FULL and not whole   # silence about the rig widens nothing
            if lost or (not kind and not other):
                new.update({k: old[k] for k in ("kind", "full", "said", "named")}, by_kind=old.get("by_kind", False),
                           engines=old.get("engines", []))
                new.update(other=old.get("other", False), read=old.get("read", old["heard"]), lent=old.get("lent", []))
            elif kind == UNITS and not named:
                new["named"] = old["named"]
            new.update(heard=old["heard"], town=old.get("town", False) or new["town"],
                       covered=sorted({*old["covered"], *new["covered"]}),
                       mutual=old["mutual"] or new["mutual"])
        elif kind == FULL and not whole and not new["upgrade"] and self._repeat_of_kind(iid, page):
            new.update(kind="", full=[], said=False)
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO auto_full_pages (incident_id, page, data) VALUES (?, ?, ?)",
                       (iid, page, json.dumps(new)))

    def lent(self, iid: int, name: str) -> bool:
        """A rig a page asked for by its kind, for another town or on a mutual aid call: it comes from no open call."""
        pages = [json.loads(r["data"]) for r in self.store.q("SELECT data FROM auto_full_pages WHERE incident_id = ?", (iid,))]
        if not any(name in p.get("lent", []) for p in pages):
            return False
        inc = self.store.incident(iid)
        words = " ".join(str(inc.get(k) or "") for k in ("subtype", "type_note", "remarks", "address"))
        return any(p.get("town") or p.get("other") or p.get("mutual") for p in pages) or self._out_of_town(inc) \
            or inc["type"] in NOT_TYPES or mutual_aid(words, inc["type"])

    def _repeat_of_kind(self, iid: int, page: str) -> bool:
        """A repeat heard without tones of its own on a call a page asked for rigs by kind (the tones going out again
        are a new page: read as any)."""
        row = self.store.one("SELECT tones FROM radio_traffic WHERE id = ?", (page,))
        return row is not None and not row["tones"] and any(
            json.loads(r["data"]).get("by_kind")
            for r in self.store.q("SELECT data FROM auto_full_pages WHERE incident_id = ?", (iid,)))

    def _other_towns(self) -> set[str]:
        """Departments and towns that are not ours, as a page may name them."""
        L, ours = self.store.lists, set(self._sets())
        names = {*L.geo_town_aliases, *(dept_key(L.department_of(c)) for c in L.units)}
        return {n for n in names if n and n not in ours and not re.search(r"\b(?:ems|airport)\b", n)}

    def _out_of_town(self, inc: dict) -> bool:
        """The call's town is known and neither of ours: its map point's, else one the location ends with (a street
        named for a town is no town, nor is a cross street or place after "@", "&", "/", ":", "-", "and", "at", "near", "x" or in brackets; the
        "Town of Rye" holds our villages)."""
        L = self.store.lists
        if inc.get("lat") is not None and "," in (inc.get("geo_label") or ""):
            town = L.town_of(inc["geo_label"].rsplit(",", 1)[1])
        else:
            raw = str(inc.get("address_raw") or inc.get("address") or "").lower().strip()
            where = " " + re.sub(r"[^a-z0-9]+", " ", raw).strip()
            alias = next((a for a in sorted(L.geo_town_aliases, key=len, reverse=True) if where.endswith(f" {a}")), None)
            town = "" if alias is None or where.endswith(" town of rye") else L.geo_town_aliases[alias]
            if town and (raw.endswith((")", "]")) or re.search(
                    rf"(?:[@&/(\[:-]|\b(?:and|near|at|x)\b)\s*(?:the\s+)?{alias.replace(' ', r'[^a-z0-9]+')}[^a-z0-9]*$", raw)):
                town = ""
        return town in L.geo_town_aliases.values() and dept_key(town) not in self._sets()

    def _agg(self, pages: list) -> dict | None:
        """What the call's pages say together. In the initial window (within REPEAT_S of the first page) each
        department goes by the latest reading that reached it: "units" (narrowed), or "full" ({department: said
        outright}); "lift": those read full within the window, which may undo an earlier narrowing. "later" and
        "later_named": what pages after the window add."""
        if not pages:
            return None
        start = min(x["heard"] for x in pages)
        decides: dict[str, dict] = {}
        later: dict[str, bool] = {}
        later_named: set = set()
        upgraded: dict[str, float] = {}
        window, other = None, False
        for x in sorted(pages, key=lambda x: x.get("read", x["heard"])):    # (stable: a tie goes by the order written)
            if x["heard"] - start <= REPEAT_S and not x.get("upgrade"):
                if x["kind"] or x.get("other"):
                    window = x
                    for d in {*x["covered"], *(self._dept(c) for c in x["named"])}:
                        had = decides.get(d)
                        if (x.get("by_kind") or x.get("your")) and had and had["kind"] == FULL and d in had["full"]:
                            continue                   # our tones asked for all of it: "your <rig>" takes nothing off
                        decides[d] = x
            else:
                other = other or x.get("other", False)
                for d in x["full"]:
                    later[d] = bool(later.get(d) or x["said"])
                    if x.get("upgrade"):
                        upgraded[d] = max(upgraded.get(d, 0.0), x["heard"])
                later_named |= set(x["named"])
        units = {d for d, x in decides.items() if x["kind"] == UNITS}
        full = {d: x["said"] for d, x in decides.items() if x["kind"] == FULL and d in x["full"]}
        own = {d for x in pages for d in x["covered"] if d not in x["role"]}
        covered = {d for x in pages for d in x["covered"]}
        engines = {d for d, x in decides.items() if d in x.get("engines", [])}
        engines |= {d for x in pages if x["heard"] - start > REPEAT_S for d in x.get("engines", [])}
        return {"at": start, "upgraded": upgraded, "engines": engines, "units": units, "full": full, "later": later, "later_named": later_named,
                "kind": UNITS if units else FULL if full else "",
                "other": other or bool(window and window.get("other")),
                "lift": {d for d in full if decides[d].get("read", start) - start <= REPEAT_S} | {d for d, v in later.items() if v},
                "named": {c for d, x in decides.items() if d in units for c in x["named"]},
                "covered": covered, "role": covered - own, "mutual": any(x["mutual"] for x in pages)}

    # -- the call -----------------------------------------------------------------------------------------------

    def sweep(self) -> None:
        """Every open tracked call, the newest first (a newer full department takes rigs only assumed on an older
        one, whose pairs are then looked at again). Under AutoDispatch's lock. Nothing while nothing changed and no
        time gate is due."""
        switch = getattr(self.cad, "full_dept_rigs", True)
        now = self.clock()
        if self._seen == (self.store.rev, switch) and now < self._due:
            return
        seen, self._due = (self.store.rev, switch), float("inf")
        if switch and self.auto.mode() == "60control":
            for iid in list(self.snap().calls):
                try:
                    inc = self.snap().calls.get(iid)
                    if inc is not None and inc["status"] != "queued":
                        self._call(iid)
                except Exception as e:  # noqa: BLE001 - one call's fault never stops the others
                    self.auto.log(f"CAD: full department: {type(e).__name__}")
                    seen = None
        self._seen = seen

    def _state(self, iid: int) -> tuple[str, list, list]:
        row = self.store.one("SELECT * FROM auto_full WHERE incident_id = ?", (iid,))
        return (row["state"], json.loads(row["depts"]), json.loads(row["away"])) if row else ("", [], [])

    def _assumed_q(self, iid: int) -> list[dict]:
        return self.store.q("SELECT a.id AS aid, a.unit_id AS id, u.name FROM assignments a JOIN units u ON u.id = "
                            f"a.unit_id WHERE a.incident_id = ? AND a.cleared_at IS NULL AND {assumed('a')} ORDER BY a.id",
                            (iid,))

    def _assumed_here(self, iid: int) -> list[dict]:
        s = self.snap()
        return [{"aid": a["id"], "id": a["unit_id"], "name": s.by_id[a["unit_id"]]["name"]}
                for a in s.rows.get(iid, []) if a["assumed"] and a["cleared_at"] is None]

    def _manual(self, iid: int, name: str) -> bool:
        return (iid, f"unit:{name}") in self.snap().manual

    def _repair(self, iid: int) -> None:
        """Rigs the rule put on whose step was never written (a fault or a failover between): their line and undo now."""
        def refs(steps):
            have: set[int] = set()
            for x in steps:
                if x["kind"] in ("full", "assign"):
                    try:
                        got = json.loads(x["ref"] or "[]")
                    except ValueError:
                        continue
                    have.update(got if isinstance(got, list) else [got])
            return have

        here = self._assumed_here(iid)
        have = refs(self.snap().steps.get(iid, []))
        lost = [r for r in here if r["aid"] not in have]
        if not lost:
            return
        have = refs(self.store.q("SELECT kind, ref FROM auto_steps WHERE kind IN ('full', 'assign')"))   # (a fold's)
        lost = [r for r in lost if r["aid"] not in have]
        if not lost:
            return
        state, done, _ = self.snap().state.get(iid, ("", [], []))
        self.auto._step(iid, "full", "county", f"{LINE}{', '.join(r['name'] for r in lost)} dispatched", self.clock(),
                        ref=json.dumps([r["aid"] for r in lost]), own_event=True, operator=AUTO_OP)
        if state != "undone":
            asked = (self._agg(self.snap().pages.get(iid, [])) or {}).get("engines", set())
            whole = {self._dept(r["name"]) for r in lost} - (asked - set(done))
            self._save(iid, "on" if done or whole else "narrowed", sorted({*done, *whole}))

    def _drop_undone(self, iid: int) -> None:
        """An assumed rig on a call whose set a person took off (only a merge of calls brings one): off."""
        for r in self._assumed_here(iid):
            if self.store.full_off(iid, r["id"], AUTO_OP, "the set was taken off by a person", ""):
                with self.store.tx() as db:
                    self.store._event(db, iid, "auto", f"{r['name']} taken off (a person took the set off before)", AUTO_OP)

    def _call(self, iid: int) -> None:
        self._repair(iid)
        state, done, away = self.snap().state.get(iid, ("", [], []))
        if state != "undone" and iid in self.snap().carried:
            self._save(iid, "undone", [])
            state = "undone"
        if state == "undone":
            self._drop_undone(iid)
            return
        s = self.snap()
        inc = s.calls[iid]
        words = " ".join(str(inc.get(k) or "") for k in ("subtype", "type_note", "remarks", "address"))
        if not inc["type"] or inc["type"] == "DRILL" or not inc["emergency"]:
            return                               # (a non-emergency event, a call or a notice: no engine set, no full department)
        mutual = inc["type"] in NOT_TYPES or mutual_aid(words, inc["type"])
        if mutual and not (iid in s.engines or any(x.get("engines") for x in s.pages.get(iid, []))):
            return                               # mutual aid: only an engine asked for goes on
        kinds = {x["kind"] for x in s.steps.get(iid, [])}
        if (iid, "close") in s.manual or kinds & {"close", "close?"}:
            return
        reports = [r["data"] for r in s.reports.get(iid, [])]
        if not reports or all(self.auto._over(d) for d in reports):
            return
        self.note_reports(iid)
        s = self.snap()
        runs, pages = s.runs.get(iid, []), self._agg(s.pages.get(iid, []))
        now = self.clock()
        self._engines(iid, inc, pages, runs, reports)                  # apart from the full set: mutual aid too
        if mutual:
            return
        s = self.snap()
        done = s.state.get(iid, ("", [], []))[1]

        def named(d):
            r = self._mention(runs, d)
            return r is not None and d in r["rigs"]

        def said(d):
            return bool(pages and (pages["full"].get(d) or pages["later"].get(d)))

        # narrowed away: the initial window's reading names rigs, or did; only "lift" puts one back
        aid = set(self._sets()) if pages and pages["other"] else set()      # another town's fire: we are mutual aid
        gone = sorted({*away, *(pages["units"] if pages else ())} - (pages["lift"] if pages else set()) | aid)
        away_from = self._out_of_town(inc)
        off = [d for d in done if away_from or d in gone or (named(d) and not said(d))]
        if off:
            why = "Out of town" if away_from else "Mutual aid" if set(off) & aid else ""
            self._narrow(iid, off, pages, why)
            done = [d for d in done if d not in off]
        if off or gone != away:
            self._save(iid, "on" if done else "narrowed", done, gone)
        county_ma = self._county_ma(iid, runs)   # (the full set only: whatever type a person picked, #1385)
        ours = [d for d in done if not county_ma(d)]
        if ours and not self.auto.rel.sent_back(iid):
            self._pairs(iid, ours)
            self._spare(iid, ours)
        if away_from or (pages and pages["mutual"]):
            return                               # mutual aid said on a page: we go with what is asked for
        want: dict[str, str] = {}
        if pages:
            want.update({d: "radio" for d in [*pages["full"], *pages["later"]] if not named(d) or said(d)})
        for d, t in self._silent(reports):
            if named(d) or d in gone or (pages and (d in pages["role"] or (pages["kind"] and d in pages["covered"]))):
                continue
            if now - t >= SILENT_S:
                want.setdefault(d, "county")
            else:
                self._due = min(self._due, t + SILENT_S)
        want = {d: src for d, src in want.items() if not county_ma(d)}
        sets = self._sets()
        first = min((r["at"] for r in runs if r["at"]), default=inc["created_at"])
        times = {}
        for d in want:
            r = self._mention(runs, d)
            t = (pages or {}).get("upgraded", {}).get(d) or (r and r["at"]) or first
            if d in sets and d not in done and d not in gone and now - t <= MAX_AGE_S:
                times[d] = t
        grown = bool(times) and set(times) <= set((pages or {}).get("upgraded", {}))  # rigs put on by hand stay: the rest come
        if not times or (not done and not grown and self._by_hand(iid)):
            return
        try:
            opened = json.loads(inc["open_srcs"] or "[]")
        except ValueError:
            opened = []
        if opened:                               # (a report never seen open: a person's)
            src = "radio" if any(want[d] == "radio" for d in times) else "county"
            self._add(iid, times, src, reports[0], back=any(d in away for d in times))
            self._save(iid, "on", [*done, *times])

    def _county_ma(self, iid: int, runs: list):
        """department -> does the ruling feed type its run mutual aid: the run that lists it, else every run. Another
        feed's type never counts, nor another town's run."""
        rows = self.auto.ma.ruling(iid)
        says = {(r["source"], r["ref"]): r["says"] == "MA" for r in rows}

        def ma(d: str) -> bool:
            r = self._mention(runs, d)
            return says.get((r["source"], r["ref"]) if r else None, bool(says) and all(says.values()))
        return ma

    def _engines(self, iid: int, inc: dict, pages: dict | None, runs: list, reports: list[dict]) -> None:
        """Every engine of a department a page asked for its engine(s): put on once, assumed as the full set is. Nothing
        once all mutual aid was sent back (autorelease.py): a late reading of the page sends nobody."""
        if self.auto.rel.sent_back(iid):
            return
        had = self.snap().engines.get(iid, [])
        asked = (pages or {}).get("engines", set())
        if not had and not asked:
            return
        units = self._units()
        theirs = {self._dept(c) for d in reports for c in self.first_rigs(d.get("units"))
                  if (units.get(c) or {}).get("kind") == "engine"}
        county = {d for d in theirs if (r := self._mention(runs, d)) is not None and d in r["rigs"]}
        off = [d for d in had if d in county or (d in pages["units"] and d not in asked)] if pages else []
        if off:                                  # one engine named: that one
            self._narrow(iid, off, pages, "County units" if set(off) & county else "")
            had = [d for d in had if d not in off]
            self._save_engines(iid, had)
        if had:
            self._spare(iid, had, free=True)
        sets, times = self._sets(), {}
        first = min((r["at"] for r in runs if r["at"]), default=inc["created_at"])
        for d in sorted(asked - county - set(had)):
            r = self._mention(runs, d)
            t = (r and r["at"]) or first
            if d in sets and self.clock() - t <= MAX_AGE_S:
                times[d] = t
        if not times or (not had and self._by_hand(iid)):
            return
        try:
            opened = json.loads(inc["open_srcs"] or "[]")
        except ValueError:
            opened = []
        if opened:
            self._add(iid, times, "radio", reports[0], engines=True)
            self._save_engines(iid, [*had, *times])

    def _save_engines(self, iid: int, depts: list) -> None:
        with self.store.tx() as db:
            db.execute("INSERT OR REPLACE INTO auto_engines (incident_id, depts) VALUES (?, ?)", (iid, json.dumps(depts)))

    def _silent(self, reports: list[dict]) -> list[tuple[str, float]]:
        """(department, that report's dispatch) for each a live report lists only a placeholder (or entry) for, no
        report listing a rig of theirs."""
        live = [d for d in reports if not self.auto._over(d)]
        rigs = {self._dept(c) for d in live for c in self.first_rigs(d.get("units"))}
        out: dict[str, float] = {}
        for data in live:
            for d, code in self._holders(data.get("units")):
                t = self._dispatched(data, [code])
                if d not in rigs and t is not None:
                    out.setdefault(d, t)
        return list(out.items())

    def _by_hand(self, iid: int) -> bool:
        """A person put a rig of ours on the call."""
        s = self.snap()
        ours = {u["id"] for u in s.units.values() if u["kind"] not in ("chief", "other")
                and not self.store.lists.placeholder(u["name"])}
        return any(a["hand"] and a["unit_id"] in ours for a in s.rows.get(iid, []))

    def _save(self, iid: int, state: str, depts: list, away: list | None = None) -> None:
        with self.store.tx() as db:
            db.execute("INSERT INTO auto_full (incident_id, state, depts, at) VALUES (?, ?, ?, ?) ON CONFLICT "
                       "(incident_id) DO UPDATE SET state = excluded.state, depts = excluded.depts, at = excluded.at",
                       (iid, state, json.dumps(list(dict.fromkeys(depts))), self.clock()))
            if away is not None:
                db.execute("UPDATE auto_full SET away = ? WHERE incident_id = ?", (json.dumps(away), iid))

    # -- one unit -----------------------------------------------------------------------------------------------

    def _units(self) -> dict[str, dict]:
        return self.snap().units

    def _rows(self, iid: int, uid: int) -> list[dict]:
        return [a for a in self.snap().rows.get(iid, []) if a["unit_id"] == uid]

    def _holds(self, iid: int, u: dict) -> bool:
        """On this call now, or went to it."""
        return any(a["cleared_at"] is None or a["enroute_at"] is not None or a["onscene_at"] is not None
                   for a in self._rows(iid, u["id"]))

    def _closed(self, iid: int, u: dict) -> bool:
        """Not to be put on by the rule: a person's here, or it was on this call and came off other than by the rule
        (one now out of service came off for that, and may stay the reason)."""
        rows = self._rows(iid, u["id"])
        manual = self._manual(iid, u["name"])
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
        mine, other = self.snap().calls.get(iid), self.snap().calls.get(u["incident_id"])
        return bool(mine and other) and (other["created_at"], other["id"]) < (mine["created_at"], mine["id"])

    def _may(self, iid: int, u: dict | None, free: bool = False) -> bool:
        """free: only a rig on no open call (an engine asked for never takes one, assumed or not)."""
        if free and u is not None and u["incident_id"] not in (None, iid):
            return False
        return u is not None and not self._holds(iid, u) and not self._closed(iid, u) and self._available(iid, u)

    def _put(self, iid: int, units: list[dict], t: dict, op: str, src: str, free: bool = False) -> list[int]:
        """Those units on, as dispatched at t[id], assumed, with no line each, in one write (one it may no longer take
        is skipped: Store._full_may_take). -> their assignments."""
        if not units:
            return []
        ids = [u["id"] for u in units]
        self.store.assign(iid, ids, op, by="page" if src == "radio" else "county", rule={"at": t, "free": free})
        got = {r["id"]: r["aid"] for r in self._assumed_q(iid)}
        return [got[i] for i in ids if i in got]

    # -- the set ------------------------------------------------------------------------------------------------

    def _out(self, u: dict | None) -> bool:
        return u is not None and self.store.lists.role(u["status"]) == "oos" and u["status"] != UNMANNED

    def _add(self, iid: int, depts: dict, src: str, data: dict, back: bool = False, engines: bool = False) -> None:
        """depts: department -> its dispatch time. back: put on again after being narrowed away (its line is now's).
        engines: their engines only."""
        sets = self._sets()
        op = f"{'Paging' if src == 'radio' else data.get('label') or 'County feed'} · auto"
        ids: list[int] = []
        at: dict[int, float] = {}
        for _ in range(3):                       # one a person took meanwhile is skipped: its pair's other, the spare
            units = self._units()
            pick: list[dict] = []
            for d, t in depts.items():
                x = sets[d]
                if engines:
                    x = dict(x, always=self._engine_codes(x), pairs=[])
                got = [units[c] for c in x["always"] if self._may(iid, units.get(c), engines)]
                if any(self._out(units.get(c)) for c in x["always"]) and \
                        not any(c in units and self._holds(iid, units[c]) for c in x["spare_for_engines"]):
                    spare = next((units[c] for c in x["spare_for_engines"] if self._may(iid, units.get(c), engines)), None)
                    got += [spare] if spare else []
                for pair in x["pairs"]:
                    got += self._choose(iid, [units.get(c) for c in pair])
                pick += got
                at.update({u["id"]: t for u in got})
            for d, t in depts.items():       # a rig of the set the app already put on is dispatched with it
                x = sets[d]
                codes = self._engine_codes(x) if engines else [*x["always"], *(c for p in x["pairs"] for c in p)]
                for c in codes:
                    if c in units and units[c]["incident_id"] == iid:
                        self.store.app_adopt(iid, units[c]["id"], t)
            put = self._put(iid, pick, at, op, src, engines)
            ids += put
            if len(put) == len(pick):
                break
        if not ids:
            return
        names = [r["name"] for r in self._assumed_q(iid) if r["aid"] in ids]
        line = f"Engines (chiefs pick): {', '.join(names)} dispatched" if engines else f"{LINE}{', '.join(names)} dispatched"
        self.auto._step(iid, "full", src, line,
                        self.clock() if back else min(at.values()), ref=json.dumps(ids),
                        own_event=True, operator=op)

    def _engine_codes(self, x: dict) -> list[str]:
        """A department's engines: those of "always", else every engine it lists (a pair's, a spare)."""
        L = self.store.lists
        listed = [*x["always"], *x["spare_for_engines"], *(c for p in x["pairs"] for c in p)]
        return [c for c in x["always"] if L.unit(c)["kind"] == "engine"] or \
            list(dict.fromkeys(c for c in listed if L.unit(c)["kind"] == "engine"))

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
                    mine = {r["id"] for r in self._assumed_here(iid)}
                    sure = [u for u in here if u["id"] not in mine] or here[:1]
                    for u in here:
                        if u not in sure and not self._manual(iid, u["name"]):
                            self._swap(iid, u, sure[0])
                elif not here and any(a["by_rule"] for u in pair for a in self._rows(iid, u["id"])):
                    got = self._choose(iid, pair)
                    lost = next((u for u in pair if got and u["id"] != got[0]["id"] and self._rows(iid, u["id"])), None)
                    if lost is None:
                        continue
                    why = self.store.lists.status_phrase(lost["status"], lost["name"], lost["board"]) \
                        if self.store.lists.role(lost["status"]) == "oos" else "on another call"
                    self._instead(iid, got[0], f"{lost['name']} {why}")

    def _only_paged_later(self, iid: int, u: dict) -> bool:
        """On here because a later page named it: it has not moved, and no county report lists it."""
        pages = self._agg(self.snap().pages.get(iid, []))
        if not pages or u["name"] not in pages["later_named"]:
            return False
        if any(a["enroute_at"] is not None or a["onscene_at"] is not None for a in self._rows(iid, u["id"])) \
                or self.store.lists.role(u["status"]) in ("enroute", "onscene"):
            return False
        return not any(u["name"] in self.first_rigs(r["data"].get("units")) for r in self.snap().reports.get(iid, []))

    def _spare(self, iid: int, done: list, free: bool = False) -> None:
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
            spare = next((units[c] for c in x["spare_for_engines"] if self._may(iid, units.get(c), free)), None)
            if spare:
                self._instead(iid, spare, f"{lost['name']} out of service")

    def _instead(self, iid: int, u: dict, why: str) -> None:
        ids = self._put(iid, [u], {u["id"]: self.clock()}, AUTO_OP, "county")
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

    def _narrow(self, iid: int, depts: list, pages: dict | None, reason: str = "") -> None:
        """The rigs still assumed here of those departments come off, never one a page named (on_page may not have
        put it there yet: it is really on it)."""
        keep = {*(pages or {}).get("named", ()), *(pages or {}).get("later_named", ())}
        off = []
        engines = (pages or {}).get("engines", set())
        for r in self._assumed_here(iid):
            if r["name"] in keep:
                self.store.full_firm(iid, r["id"])
            elif self._dept(r["name"]) in engines and (self._units().get(r["name"]) or {}).get("kind") == "engine" \
                    and reason != "County units":
                continue
            elif self._dept(r["name"]) in depts and not self._manual(iid, r["name"]) \
                    and self.store.full_off(iid, r["id"], "Paging · auto", "specific units", "scope"):
                off.append(r["name"])
        if off:
            why = reason or ("Page: specific units" if pages and pages["kind"] == UNITS else "Specific units")
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"{why}: {', '.join(off)} taken off", "Paging · auto")

    # -- the end, and a person ----------------------------------------------------------------------------------

    def release(self, iid: int, t: float, op: str, label: str, said: str = "") -> list[int]:
        """The county has the call in service (or said: what else ends it, autorelease.py): the rigs still assumed come
        off (undoing the close puts them back). -> their steps."""
        said = said or f"{label} in service"
        steps, names = [], []
        for r in self.store.q(f"SELECT u.id, u.name FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                              f"a.incident_id = ? AND a.cleared_at IS NULL AND {assumed('a')} ORDER BY a.id", (iid,)):
            if self.auto._manual(iid, f"unit:{r['name']}"):
                continue
            prev = self.store.unit(r["id"])["status"]
            if self.store.full_off(iid, r["id"], op, said, ""):
                u = self.store.unit(r["id"])
                steps.append(self.auto._step(iid, "status", "county", f"{r['name']} released", t, unit=u, prev=prev,
                                             status=u["status"], ref="in_service"))
                names.append(r["name"])
        if names:
            with self.store.tx() as db:
                self.store._event(db, iid, "auto", f"{said}: {', '.join(names)} released", op, at=t)
        return steps

    def undo(self, iid: int, s: dict, operator: str) -> None:
        """The set taken back: every rig the rule put on this call that has not moved comes off (substitutes and the
        spare too), each a person's from now on, and none goes on again."""
        rows = [r for r in self._assumed_q(iid)
                if self.store.full_off(iid, r["id"], operator, "automatic dispatch undone", "")]
        if not rows:
            raise CadError("those units have moved on: set their status")
        off = [r["name"] for r in rows]
        self.auto.mark_units(iid, off, operator)
        self._save(iid, "undone", [])
        aids = {str(r["aid"]) for r in rows}
        with self.store.tx() as db:
            for x in db.execute("SELECT id, kind, ref FROM auto_steps WHERE incident_id = ? AND kind IN ('full', 'assign') "
                                "AND undone_at IS NULL AND id != ?", (iid, s["id"])).fetchall():
                if x["kind"] == "full" or x["ref"] in aids:
                    db.execute("UPDATE auto_steps SET undone_at = ? WHERE id = ?", (self.clock(), x["id"]))
            self.store._event(db, iid, "status", f"{', '.join(off)} off this call (automatic dispatch undone)", operator)

    # -- calls folded into one ------------------------------------------------------------------------------------

    def fold(self, old: int, iid: int, now: float) -> None:
        """After Sources._merge moved the units (its own write, committed): the state and the set's steps to the kept
        call. "undone" wins; the kept call's own named rigs come next (_call narrows); then "on"."""
        with self.store.tx() as db:
            self._fold(db, old, iid, now)

    def _fold(self, db, old: int, iid: int, now: float) -> None:
        rows = {r["incident_id"]: r for r in db.execute("SELECT * FROM auto_full WHERE incident_id IN (?, ?)", (old, iid))}
        a, b = rows.get(old), rows.get(iid)
        if a is not None:
            states = [x["state"] for x in (a, b) if x is not None]
            state = next((v for v in ("undone", "on") if v in states), states[0])
            depts = list(dict.fromkeys(d for x in (b, a) if x is not None and x["state"] == "on" for d in json.loads(x["depts"])))
            away = sorted({d for x in (a, b) if x is not None for d in json.loads(x["away"])})
            db.execute("INSERT OR REPLACE INTO auto_full (incident_id, state, depts, away, at) VALUES (?, ?, ?, ?, ?)",
                       (iid, state, json.dumps(depts if state == "on" else []), json.dumps(away), now))
            db.execute("UPDATE auto_incidents SET full_ok = 1 WHERE incident_id = ?", (iid,))
        e = {r["incident_id"]: json.loads(r["depts"]) for r in
             db.execute("SELECT * FROM auto_engines WHERE incident_id IN (?, ?)", (old, iid))}
        if old in e:
            db.execute("INSERT OR REPLACE INTO auto_engines (incident_id, depts) VALUES (?, ?)",
                       (iid, json.dumps(list(dict.fromkeys([*e.get(iid, []), *e[old]])))))
            db.execute("UPDATE auto_incidents SET full_ok = 1 WHERE incident_id = ?", (iid,))
        db.execute("UPDATE auto_steps SET incident_id = ? WHERE incident_id = ? AND kind IN ('full', 'swap', 'assign', 'release?')",
                   (iid, old))
        # a unit on both calls: really on the old one, it is really on the kept one
        db.execute("UPDATE full_rigs SET firm_at = ? WHERE firm_at IS NULL AND assignment_id IN (SELECT k.id FROM "
                   "assignments k JOIN assignments o ON o.unit_id = k.unit_id AND o.incident_id = ? AND o.cleared_at = ? "
                   f"WHERE k.incident_id = ? AND k.cleared_at IS NULL AND NOT {assumed('o')})", (now, old, now, iid))
        # one a person took off the kept call: never back by a merge
        for r in db.execute("SELECT a.id AS aid, a.unit_id, u.name, u.status, f.prev, f.prev_at FROM assignments a JOIN units u "
                            "ON u.id = a.unit_id JOIN full_rigs f ON f.assignment_id = a.id JOIN manual_edits m ON "
                            "m.incident_id = a.incident_id AND m.field = 'unit:' || u.name WHERE a.incident_id = ? AND "
                            f"a.cleared_at IS NULL AND {assumed('a')}", (iid,)).fetchall():
            db.execute("UPDATE assignments SET cleared_at = ? WHERE id = ?", (now, r["aid"]))
            db.execute("UPDATE full_rigs SET taken_at = ? WHERE assignment_id = ?", (now, r["aid"]))
            if self.store.lists.role(r["status"]) != "oos":
                db.execute("UPDATE units SET status = ?, status_at = ? WHERE id = ?", (r["prev"], r["prev_at"] or now, r["unit_id"]))
                self.store._history(db, r["unit_id"], r["status"], r["prev"], iid, AUTO_OP, now, "taken off by a person before")
            self.store._event(db, iid, "auto", f"{r['name']} taken off (a person took it off before)", AUTO_OP, at=now)
        db.execute("UPDATE OR REPLACE auto_full_pages SET incident_id = ? WHERE incident_id = ?", (iid, old))

    def move_pages(self, old: int, iid: int) -> None:
        """A call's pages went to another (a card swept up or merged)."""
        with self.store.tx() as db:
            db.execute("UPDATE OR REPLACE auto_full_pages SET incident_id = ? WHERE incident_id = ?", (iid, old))

    def unmerged(self, card: int, into: int, pages: list) -> None:
        """A page card's merge undone: its pages' readings go back with it, and the call is judged again from what is
        left: a department nothing else asks for loses the rigs still assumed; one narrowed by it may be asked again."""
        with self.store.tx() as db:
            for page in pages:
                db.execute("UPDATE OR REPLACE auto_full_pages SET incident_id = ? WHERE incident_id = ? AND page = ?",
                           (card, into, str(page)))
        state, done, _ = self._state(into)
        with self.store.tx() as db:                  # judged again from what is left
            db.execute("UPDATE auto_full SET away = '[]' WHERE incident_id = ?", (into,))
        if state == "narrowed":
            with self.store.tx() as db:
                db.execute("DELETE FROM auto_full WHERE incident_id = ?", (into,))
        elif state == "on":
            s = self.snap()
            left = self._agg(s.pages.get(into, []))
            runs = s.runs.get(into, [])
            keep = {*(left["full"] if left else ()), *(left["later"] if left else ())}
            for d in done:
                r = self._mention(runs, d)
                if r is not None and d in r["holders"] and d not in r["rigs"] and not (left and d in left["covered"]):
                    keep.add(d)
            off = [d for d in done if d not in keep]
            if off:
                self._narrow(into, off, left)
                self._save(into, "on" if len(off) < len(done) else "narrowed", [d for d in done if d not in off])
