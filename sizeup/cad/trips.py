"""What each rig did on a call (#1643) and who was seen on it (#1669). Off until Settings turns it on.

Two records that don't mix, both in cad.sqlite:
    rig_trips, rig_points   the rig's code, the call, times and places. Nothing of a person or a phone.
    call_crew               a person, the rig and why. No places, and no time of a phone.

Fed from the places the live map already allows (cad/rigs.py, follow.py): no second rule for when a phone is a rig.
turn() runs on the responders' thread; the position path writes nothing for this. A place comes only from a phone
whose yes was to wording that says it is kept (may_keep). Seen by officers and admins (may_see)."""
from __future__ import annotations

import csv
import io
import re
import secrets

from sizeup import rbac
from sizeup.cad import eta, mapview
from sizeup.cad import rigs as rig
from sizeup.cad.export import _cell, ts
from sizeup.cad.store import CadError, assumed
from sizeup.fence import FencedWrite
from sizeup.logerr import kind as errkind

SECTION = "rig_trips"            # Settings: {"on": true, "keep_days": n}
KEEP_DAYS, MAX_DAYS = 365, 3650  # routes (times and places) are deleted this long after; the crew list stays
KEEP_WORDING = 1                 # the app's wording that says routes and crew lists are kept
ROLE_NEED = "trips"              # rbac.APP_MAY: the app's officers (admins of the website too)

SAMPLE_S = 2.0
FLUSH_S = 10.0                   # points are written in batches this often (a restart loses at most that)
PRUNE_S = 3600.0
MOVE_M, MOVE_S = 25.0, 4.0       # a point is kept this far and this long after the last
MAX_POINTS = 300                 # per leg: at the limit every other one goes
ARRIVE_M = 150.0                 # at the call
WALK_MS = 4.0                    # leaving the scene is at more than this: nobody on foot
RODE_M = 300.0                   # two phones that moved this far together; one alone this far from its firehouse
MAYBE_S = 7 * 86400.0            # a name seen going alone is dropped after this unless someone confirmed it
SAME_S = 10.0                    # ... places this close in time are compared
GAP_S = 60.0                     # ... and not compared for longer than this, they weren't watched the whole way
OWN_S = 60.0                     # "sure": left and arrived this near the rig's own signs of it

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS rig_trips (incident_id INTEGER NOT NULL, unit TEXT NOT NULL, at REAL NOT NULL, "
    "left_at REAL, arrived_at REAL, scene_left_at REAL, back_at REAL, PRIMARY KEY (incident_id, unit))",
    "CREATE TABLE IF NOT EXISTS rig_points (incident_id INTEGER NOT NULL, unit TEXT NOT NULL, leg TEXT NOT NULL, "
    "at REAL NOT NULL, lat REAL NOT NULL, lon REAL NOT NULL, PRIMARY KEY (incident_id, unit, leg, at))",
    "CREATE TABLE IF NOT EXISTS call_crew (id INTEGER PRIMARY KEY, incident_id INTEGER NOT NULL, unit TEXT NOT NULL, "
    "person INTEGER NOT NULL, assigned_at REAL NOT NULL, matched TEXT NOT NULL DEFAULT '', "
    "together INTEGER NOT NULL DEFAULT 0, apart INTEGER NOT NULL DEFAULT 0, sure INTEGER NOT NULL DEFAULT 0, "
    "removed_at REAL, removed_by TEXT NOT NULL DEFAULT '', maybe INTEGER NOT NULL DEFAULT 0, confirmed_at REAL, "
    "confirmed_by TEXT NOT NULL DEFAULT '', UNIQUE (incident_id, unit, person))",
    "CREATE TABLE IF NOT EXISTS trip_consent (person INTEGER NOT NULL, device TEXT NOT NULL, version INTEGER NOT NULL, "
    "at REAL NOT NULL, PRIMARY KEY (person, device))",
    *(f"CREATE TRIGGER IF NOT EXISTS {t}_gone AFTER DELETE ON incidents BEGIN "
      f"DELETE FROM {t} WHERE incident_id = old.id; END" for t in ("rig_trips", "rig_points", "call_crew")),
)

DRILL = re.compile(r"\b(drill|training|exercise|test)\b", re.I)
WHY = {"rode": "left and arrived with the rig", "stayed": "stayed with it", "own_car": "own car"}
# who writes a status that is nobody's own sign of the rig: automation, the app and its taps
MACHINE = re.compile(r"(· (auto|app|app answer)|^sizeup|^automation)$")
CSV_COLUMNS = ["Unit", "Name", "From", "To", "Why", "Confirmed by", "Confirmed at", "Taken off by", "Taken off at"]
LISTED = "(sure = 1 OR confirmed_at IS NOT NULL)"        # on the list: the app is sure, or a person said so


def may_see(cad, email: str) -> bool:
    """Officers (the app role) and admins (app and platform), active accounts only. Nobody unverified."""
    if not email:
        return False
    try:
        st = cad.settings.standing(email)
    except CadError:
        return False
    if not st["active"]:
        return False
    # (with no admin yet anyone may change settings, but that shows nobody these: their own role counts)
    if rbac.reaches(st["role"], "app"):
        return True
    row = cad.store.one("SELECT app_role FROM operators WHERE email = ?", (st["email"],))
    return rbac.app_allows({"active": True, "app_role": row["app_role"] if row else ""}, ROLE_NEED)


class Trips:
    def __init__(self, cad):
        self.cad, self.store = cad, cad.store
        self._sampled = self._flushed = self._pruned = 0.0
        self._points: list = []                  # not written yet
        self._kept: dict = {}                    # (call, unit, leg) -> [at, lat, lon, how many, spacing m]
        self._last: dict = {}                    # unit -> the served phone's place at the last look
        # the phones' own times, to compare with the rig's: in memory only, never written (#1643 keeps no person, and
        # the crew list no time of a phone: the two can't be matched)
        self._rides: dict = {}                   # (call, unit, person) -> {anchor, home, left, arrived, pairs}
        self._far: dict = {}                     # (call, car, person) -> first seen away from the call
        self._fed: dict = {}                     # unit -> {who fed the points not written yet}

    # -- settings and consent --------------------------------------------------------------------------------------

    def enabled(self) -> bool:
        return self.cad.settings.section(SECTION).get("on") is True

    def keep_days(self) -> int:
        v = self.cad.settings.section(SECTION).get("keep_days")
        return v if isinstance(v, int) and 1 <= v <= MAX_DAYS else KEEP_DAYS

    def consent(self, person, device: str, version: int) -> None:
        """This phone's yes to the wording of that version (0: withdrawn). For /api/v1: nothing calls it yet."""
        if version < KEEP_WORDING:
            self.drop(person)
        with self.store.tx() as db:
            self.store.quiet_for_state()
            db.execute("INSERT OR REPLACE INTO trip_consent (person, device, version, at) VALUES (?, ?, ?, ?)",
                       (int(person), device, int(version), self.cad.clock()))

    def withdraw(self, person) -> None:
        """Their no to sharing: no phone of theirs may be kept until it says yes to the wording again."""
        self.drop(person)
        if not self.store.one("SELECT 1 AS x FROM trip_consent WHERE person = ? AND version > 0", (int(person),)):
            return
        with self.store.tx() as db:
            self.store.quiet_for_state()
            db.execute("UPDATE trip_consent SET version = 0, at = ? WHERE person = ?", (self.cad.clock(), int(person)))

    def drop(self, person) -> None:
        """A no from anybody feeding a rig: its points waiting to be written are dropped, not written."""
        units = {unit for unit, who in self._fed.items() if str(person) in who}
        if units:
            self._points = [p for p in self._points if p[1] not in units]
            for key in [k for k in self._kept if k[1] in units]:
                del self._kept[key]

    def _one(self, sql: str, args=()) -> dict | None:
        """Off the store's lock (Store.look): the position path never waits for these."""
        rows = self.store.look(sql, args)
        return rows[0] if rows else None

    def may_keep(self, person, device: str) -> bool:
        """May this phone's fixes be kept? No, unless its yes was to wording that says so."""
        r = self._one("SELECT version FROM trip_consent WHERE person = ? AND device = ?", (int(person), device))
        return r is not None and r["version"] >= KEEP_WORDING

    # -- one look --------------------------------------------------------------------------------------------------

    def turn(self, follow=None) -> None:
        """Never raises: nothing here is worth a fix or an answer. What it logs is a class name."""
        try:
            self._turn(follow)
        except FencedWrite:
            self._forget()                       # the next leader goes on from what is written
        except Exception as e:  # noqa: BLE001
            self.cad.log(f"rig trips: {errkind(e)}")

    def _forget(self) -> None:
        for held in (self._points, self._kept, self._last, self._rides, self._far, self._fed):
            held.clear()

    def _turn(self, follow) -> None:
        now = self.cad.clock()
        if not self.cad.may_write():
            return self._forget()
        if now - self._pruned >= PRUNE_S:
            self._pruned = now
            self.prune()
        if not self.enabled() or not self.cad.rigs.enabled():
            return self._forget()
        if now - self._sampled < SAMPLE_S:
            return
        self._sampled = now
        if not self._one("SELECT 1 AS x FROM trip_consent WHERE version > 0 LIMIT 1"):
            return                               # nobody's app has said the wording yet: nothing is even looked at
        phones = self._phones(follow, now)
        calls = {unit: self._call(unit) for unit in {p["unit"]["name"] for p in phones}}
        signs: dict = {}                         # (call, unit) -> the rig's own signs, read once a look
        for p in phones:
            self._fed.setdefault(p["unit"]["name"], set()).add(p["person"])
            a = calls[p["unit"]["name"]]
            if a is None or self._drill(a):
                continue
            if p["served"]:
                self._route(p, a)
            if follow is not None and a["cleared_at"] is None:
                self._crew(follow, p, a, phones, signs)
        if now - self._flushed >= FLUSH_S:
            self.flush()

    def _phones(self, follow, now: float) -> list[dict]:
        """Every phone that is in a rig as the live rules have it, and may be kept."""
        rigs = self.cad.rigs
        served = rigs.positions()
        units = rigs._board(now)[0]
        found = []                               # (person, device, unit name, place, mark, tied)
        with rigs._lock:
            held = list(rigs._held.items())
        for (name, source), (pos, email, device) in held:
            row = rigs._row(email) if source == rig.SOURCE else None
            if row is not None:
                found.append((str(row["id"]), device, name, pos, rigs._mark(name, row["id"], device) or {}, True))
        if follow is not None:
            chosen = follow._choose()
            for (person, device), pos, st in follow._current():
                # (a disputed one too: it ends that person's time, and vouches for nothing)
                if st.share and (st.phase == "in_rig" or st.mark and st.mark.get("disputed")):
                    found.append((person, device, st.unit["name"], pos, st.mark or {}, False))
        out = []
        for person, device, name, pos, mark, tied in found:
            u = units.get(name)
            if u is None or mapview.is_placeholder(u, self.cad.lists) or not self.may_keep(person, device):
                continue
            pair = self._pair(follow, person, device, u)
            if pair < 0:
                continue                         # left behind (#1678): not on the list, not in the route
            shown = served.get(name)
            out.append({"person": person, "device": device, "unit": u, "pos": pos, "mark": mark, "tied": tied,
                        "paired": pair > 0,
                        "served": bool(shown and shown.get("source") == rig.SOURCE and shown["at"] == pos["at"]
                                       and (tied or chosen.get(name, (None,))[0] == (person, device)))})
        return out

    def _pair(self, follow, person: str, device: str, unit: dict) -> int:
        """#1666's finding for the pick that stands: 1 picked, the rig's radio heard and the phone seen with it; -1 the
        rig moved without this phone; 0 none."""
        pick = follow.picks().get(person) if follow is not None else None
        if not pick or pick["rig"] != str(unit["id"]):
            return 0
        row = follow._one("SELECT done, apart FROM responder_follow_pair WHERE person = ? AND device = ? AND unit = ? "
                          "AND tap = ?", (person, device, str(unit["id"]), pick["acted_at"]))
        return 0 if row is None else -1 if row[1] else int(row[0] == 1)

    def _call(self, unit: str) -> dict | None:
        """The assignment the rig is on, else the one it is coming back from; its call's place and type."""
        a = self._one(
            "SELECT a.incident_id, a.assigned_at, a.enroute_at, a.onscene_at, a.cleared_at, i.lat, i.lon, i.type, "
            "i.subtype FROM assignments a JOIN incidents i ON i.id = a.incident_id JOIN units u ON u.id = a.unit_id "
            f"WHERE u.name = ? AND NOT {assumed('a')} ORDER BY a.cleared_at IS NULL DESC, a.assigned_at DESC, a.id DESC "
            "LIMIT 1", (unit,))
        return a

    def _drill(self, call: dict) -> bool:
        lists = self.store.lists
        return bool(DRILL.search(" ".join((call["type"], call["subtype"], lists.name("event_types", call["type"]) or "",
                                           lists.name("event_subtypes", call["subtype"]) or ""))))

    def _houses(self, unit: dict) -> list:
        return [f["ll"] for f in self.cad.firehouses if not unit.get("station") or f["name"] == unit["station"]]

    def _family(self, iid: int) -> list[int]:
        """The call and the cards merged into it."""
        return [r["id"] for r in self.store.look(
            "WITH RECURSIVE f(id) AS (SELECT ? UNION SELECT m.incident_id FROM incident_merges m JOIN f ON "
            "m.into_id = f.id) SELECT id FROM f", (iid,))]

    def _rows(self, table: str, iid: int, more: str = "", args: tuple = ()) -> list[dict]:
        ids = self._family(iid)
        return self.store.look(f"SELECT * FROM {table} WHERE incident_id IN ({','.join('?' * len(ids))}){more}",
                               (*ids, *args))

    # -- the rig's route: nothing of who --------------------------------------------------------------------------

    def _route(self, p: dict, a: dict) -> None:
        unit, pos, mark = p["unit"], p["pos"], p["mark"]
        name, at = unit["name"], pos["at"]
        houses = self._houses(unit)
        # a rig, never a car; and a phone seen at its firehouse that left it (a tap alone isn't)
        if self.cad.rigs._is_car(name) or unit["kind"] == "chief" or not houses \
                or not (p["paired"] or "seen" in mark and ("left" in mark or "away_at" in mark)):
            return
        before = self._last.get(name)
        if before and at <= before["at"]:
            return
        self._last[name] = pos
        moving = pos.get("speed", 0.0) >= WALK_MS or bool(
            before and 0 < at - before["at"] <= 60 and rig._metres(pos, [[before["lon"], before["lat"]]])
            >= WALK_MS * (at - before["at"]))
        home = rig._metres(pos, houses)
        away_from_call = (None if a["lat"] is None or a["lon"] is None
                          else rig._metres(pos, [[a["lon"], a["lat"]]]))
        got = self._rows("rig_trips", a["incident_id"], " AND unit = ?", (name,))
        t = got[0] if got else None
        if a["cleared_at"] is None:
            if t is None:
                if home <= rig.FOLLOW_AWAY_M or at < a["assigned_at"]:
                    return
                left = mark.get("left")
                if left is None or left < a["assigned_at"] - rig.FOLLOW_WENT_OUT_S:
                    left = (before["at"] if before and at - before["at"] <= 60
                            and rig._metres(before, houses) <= rig.FOLLOW_AWAY_M else None)
                t = self._trip(a["incident_id"], name, at=at, left_at=left)
            iid = t["incident_id"]
            if t["arrived_at"] is None and a["onscene_at"] is not None and at >= a["onscene_at"]:
                t = self._trip(iid, name, arrived_at=a["onscene_at"])
            if t["arrived_at"] is None:
                if home > rig.FOLLOW_AWAY_M:
                    # (at walking pace near the call it may be someone on foot, the rig staged short of it)
                    if moving or away_from_call is None or away_from_call > rig.FOLLOW_SCENE_M:
                        self._point(iid, name, "out", pos)
                    if away_from_call is not None and away_from_call <= ARRIVE_M:
                        self._trip(iid, name, arrived_at=at)
            elif t["scene_left_at"] is not None:
                self._point(iid, name, "back", pos)
            elif away_from_call is not None and away_from_call > rig.FOLLOW_SCENE_M and moving:
                self._trip(iid, name, scene_left_at=at)
                self._point(iid, name, "back", pos)
            return
        if t is None or t["back_at"] is not None:
            return
        iid = t["incident_id"]
        if t["arrived_at"] is not None and t["scene_left_at"] is None:
            if not moving or away_from_call is not None and away_from_call <= rig.FOLLOW_AWAY_M:
                return                           # still there, or someone on foot
            t = self._trip(iid, name, scene_left_at=at)
        if home <= mapview.AT_HOME_KM * 1000.0:
            self._trip(iid, name, back_at=at)
        else:
            self._point(iid, name, "back", pos)

    def _trip(self, iid: int, unit: str, at: float | None = None, **times) -> dict:
        with self.store.tx() as db:
            self.store.quiet_for_state()
            if at is not None:
                db.execute("INSERT OR IGNORE INTO rig_trips (incident_id, unit, at) VALUES (?, ?, ?)", (iid, unit, at))
            for column, value in times.items():
                db.execute(f"UPDATE rig_trips SET {column} = ? WHERE incident_id = ? AND unit = ?", (value, iid, unit))
            return dict(db.execute("SELECT * FROM rig_trips WHERE incident_id = ? AND unit = ?", (iid, unit)).fetchone())

    def _point(self, iid: int, unit: str, leg: str, pos: dict) -> None:
        key = (iid, unit, leg)
        k = self._kept.get(key)
        if k is None:                            # after a restart or a handover: from what is written
            got = self.store.look("SELECT COUNT(*) AS n, MAX(at) AS at FROM rig_points WHERE incident_id = ? AND "
                                  "unit = ? AND leg = ?", key)[0]
            k = self._kept[key] = [got["at"] or 0.0, None, None, got["n"], MOVE_M]
        if pos["at"] - k[0] < MOVE_S or k[1] is not None and rig._metres(pos, [[k[2], k[1]]]) < k[4]:
            return
        self._points.append((*key, pos["at"], round(pos["lat"], 6), round(pos["lon"], 6)))
        k[0], k[1], k[2], k[3] = pos["at"], pos["lat"], pos["lon"], k[3] + 1
        if k[3] >= MAX_POINTS:
            self.flush()
            with self.store.tx() as db:
                self.store.quiet_for_state()
                db.execute("DELETE FROM rig_points WHERE incident_id = ? AND unit = ? AND leg = ? AND at IN (SELECT at "
                           "FROM (SELECT at, ROW_NUMBER() OVER (ORDER BY at) AS n FROM rig_points WHERE incident_id = ? "
                           "AND unit = ? AND leg = ?) WHERE n % 2 = 0)", (*key, *key))
                k[3] = db.execute("SELECT COUNT(*) FROM rig_points WHERE incident_id = ? AND unit = ? AND leg = ?",
                                  key).fetchone()[0]
            k[4] *= 2

    def flush(self) -> None:
        self._flushed = self.cad.clock()
        if not self._points:
            return
        points, self._points, self._fed = self._points, [], {}
        with self.store.tx() as db:
            self.store.quiet_for_state()
            db.executemany("INSERT OR IGNORE INTO rig_points (incident_id, unit, leg, at, lat, lon) "
                           "VALUES (?, ?, ?, ?, ?, ?)", points)

    # -- who was on it: no places ---------------------------------------------------------------------------------

    def _said_so(self, follow, person: str, call: int, unit: dict, car: bool) -> bool:
        """Their standing answer on this call says they are coming with this rig (or to it; a tie names it for them)."""
        follow.picks()
        a = follow._picks[2].get(person)
        if a is None or a["incident"] not in follow._family(call):
            return False
        return a["to"] in ("station", "scene") and (a["rig"] == str(unit["id"]) or not a["rig"] and (car or a["to"]
                                                                                                    == "station"))

    def _crew(self, follow, p: dict, a: dict, phones: list, signs: dict) -> None:
        """Who is on it (#1669). Sure: answered for this rig; with another consented phone the whole way out, never
        apart; and both left and arrived within OWN_S of the rig's own signs. Seen going but any of that missing: a
        "maybe", for a person. When in doubt, nothing."""
        person, unit, pos, mark = int(p["person"]), p["unit"], p["pos"], p["mark"]
        name, call = unit["name"], a["incident_id"]
        car = self.cad.rigs._is_car(name)
        got = self._rows("call_crew", call, " AND person = ? AND unit = ?", (person, name))
        row = got[0] if got else None
        if mark.get("disputed") or mark.get("refused") or p["tied"] and not car and mark.get("counts") is not True:
            self._rides.pop((call, name, person), None)
            return
        if follow.not_in(p["person"], unit["id"], call):
            return
        left = mark.get("left", mark.get("away_at"))
        # sent on in the rig they were listed on: the answer they gave there still speaks for them
        stayed = bool(mark.get("followed")) and left is not None and self._listed_before(person, name, call, left)
        if not stayed and not self._said_so(follow, p["person"], call, unit, car):
            return
        if car:
            self._own_car(p, a, row)
            return
        houses = self._houses(unit)
        if not houses:
            return
        now_at, ll = pos["at"], [pos["lon"], pos["lat"]]
        ride = self._rides.get((call, name, person))
        if ride is None or ride["assigned"] != a["assigned_at"]:
            ride = self._rides[(call, name, person)] = {"assigned": a["assigned_at"], "anchor": ll, "home": None,
                                                        "left": None, "arrived": None, "pairs": {}}
        home = rig._metres(pos, houses)
        if stayed:                               # from a leg to the next: it leaves when it moves from where it was
            if ride["left"] is None and rig._metres(pos, [ride["anchor"]]) > rig.FOLLOW_MOVED_M:
                ride["left"] = now_at
        else:
            if left is not None and left < a["assigned_at"] - rig.FOLLOW_WENT_OUT_S:
                return                           # that leaving was for something else
            if home <= rig.FOLLOW_AWAY_M:
                ride["home"] = now_at
            elif ride["left"] is None:           # (#1666's pair may have no leaving of its own timed)
                ride["left"] = left if left is not None else (
                    now_at if ride["home"] is not None and now_at - ride["home"] <= GAP_S else None)
        going = stayed or home > rig.FOLLOW_AWAY_M    # (seen going needs no time of leaving; "sure" does)
        away_from_call = (None if a["lat"] is None or a["lon"] is None
                          else rig._metres(pos, [[a["lon"], a["lat"]]]))
        got_there = self._signs(signs, call, unit, a)[1]
        way = going and ride["arrived"] is None and not (got_there is not None and now_at > got_there + OWN_S)
        if way and away_from_call is not None and away_from_call <= ARRIVE_M:
            ride["arrived"] = now_at
        apart = way and self._compare(ride, p, phones, houses, stayed)
        went = going and (ride["arrived"] is not None
                          or rig._metres(pos, [ride["anchor"]] if stayed else houses) >= RODE_M)
        if row is None:
            if not went:
                return
            row = self._add(call, name, person, a)
        together = any(q["moved"] and not q["broke"] for q in ride["pairs"].values())
        new = {"apart": int(row["apart"] or apart), "together": int(row["together"] or together),
               "maybe": int(not row["sure"] and (row["maybe"] or went))}
        if not row["sure"] and not new["apart"] and self._sure(call, name, person, ride, self._signs(signs, call, unit, a)):
            new.update(sure=1, maybe=0, together=1, matched="stayed" if stayed else "rode")
        changed = {k: v for k, v in new.items() if row[k] != v}
        if changed:
            self._set(row, **changed)
        if new.get("sure"):                      # changed rigs: what was only maybe on another goes
            where = ("incident_id = ? AND person = ? AND unit != ? AND sure = 0 AND confirmed_at IS NULL AND removed_at "
                     "IS NULL")
            args = (row["incident_id"], person, name)
            if self._one(f"SELECT 1 AS x FROM call_crew WHERE {where}", args):
                with self.store.tx() as db:
                    self.store.quiet_for_state()
                    db.execute(f"DELETE FROM call_crew WHERE {where}", args)

    def _compare(self, ride: dict, p: dict, phones: list, houses: list, stayed: bool) -> bool:
        """This phone on the way out, against the others of the rig now. True: apart from one."""
        pos, apart = p["pos"], False
        for o in phones:
            if o["unit"]["name"] != p["unit"]["name"] or o["person"] == p["person"] or o["mark"].get("disputed") \
                    or abs(o["pos"]["at"] - pos["at"]) > SAME_S:
                continue
            gap = rig._metres(pos, [[o["pos"]["lon"], o["pos"]["lat"]]])
            q = ride["pairs"].get(int(o["person"]))
            if gap > rig.FOLLOW_APART_M + pos.get("accuracy", 0.0) + o["pos"].get("accuracy", 0.0):
                apart = True
                if q:
                    q["broke"] = True
            elif stayed or rig._metres(o["pos"], houses) > rig.FOLLOW_AWAY_M:
                if q is None:
                    q = ride["pairs"][int(o["person"])] = {"from": [pos["lon"], pos["lat"]], "first": pos["at"],
                                                           "last": pos["at"], "moved": False, "broke": False}
                q["broke"] = q["broke"] or pos["at"] - q["last"] > GAP_S
                q["last"] = pos["at"]
                q["moved"] = q["moved"] or rig._metres(pos, [q["from"]]) >= RODE_M
        return apart

    def _sure(self, call: int, name: str, person: int, ride: dict, signs: tuple) -> bool:
        went_out, got_there = signs
        if went_out is None or got_there is None:
            return False

        def timed(r):
            return r["left"] is not None and r["arrived"] is not None and abs(r["left"] - went_out) <= OWN_S \
                and abs(r["arrived"] - got_there) <= OWN_S
        if not timed(ride):
            return False
        for other, q in ride["pairs"].items():
            o = self._rides.get((call, name, other))
            if q["moved"] and not q["broke"] and o and timed(o) and q["first"] <= max(ride["left"], o["left"]) + GAP_S \
                    and q["last"] >= min(ride["arrived"], o["arrived"]) - GAP_S:
                return True
        return False

    def _signs(self, seen: dict, call: int, unit: dict, a: dict) -> tuple:
        """(when the rig left, when it got there) by its own signs, the earliest of each; None: none. Its radio or 60
        Control (a status heard), the county's time for this rig (not the call's), a dispatcher. Never a phone, an
        app's tap, or a time only guessed (#1672's are written by automation: MACHINE)."""
        key = (call, unit["name"])
        if key in seen:
            return seen[key]
        ids, L = self._family(call), self.store.lists
        marks = ",".join("?" * len(ids))
        found: dict = {"enroute": [], "onscene": []}
        for r in self.store.look(
                f"SELECT intent, heard_at FROM status_hints WHERE unit_id = ? AND incident_id IN ({marks}) AND outcome = "
                "'accepted' AND traffic_id NOT IN (SELECT ref FROM auto_steps WHERE source = 'radio' AND undone_at IS "
                "NOT NULL)", (unit["id"], *ids)):
            found.get(r["intent"], []).append(r["heard_at"])
        for r in self.store.look(f"SELECT at, new_status, operator FROM unit_history WHERE unit_id = ? AND incident_id "
                                 f"IN ({marks})", (unit["id"], *ids)):
            if r["operator"] and not MACHINE.search(r["operator"]):
                found.get(L.role(r["new_status"]), []).append(r["at"])
        for i in ids:
            data = self.cad.auto._feed(i)[0] or {}
            own = (data.get("unit_times") or {}).get(unit["name"]) or {}
            for role, word in (("enroute", "responding"), ("onscene", "on_location")):
                if own.get(word) is not None:
                    found[role].append(own[word])
        since = a["assigned_at"] - rig.FOLLOW_WENT_OUT_S
        seen[key] = tuple(min((t for t in found[r] if t >= since), default=None) for r in ("enroute", "onscene"))
        return seen[key]

    def _listed_before(self, person: int, name: str, call: int, left: float) -> bool:
        """Was this person listed on the rig's call before this one, having left with it then?"""
        got = self.store.look(f"SELECT incident_id FROM call_crew WHERE person = ? AND unit = ? AND {LISTED} AND "
                              "removed_at IS NULL AND assigned_at >= ?", (person, name, left - rig.FOLLOW_WENT_OUT_S))
        ids = self._family(call)
        return any(r["incident_id"] not in ids for r in got)

    def _own_car(self, p: dict, a: dict, row: dict | None) -> None:
        """A chief in their own car: seen away from the call, then there."""
        person, pos, name, call = int(p["person"]), p["pos"], p["unit"]["name"], a["incident_id"]
        if a["lat"] is None or a["lon"] is None or row and row["sure"]:
            return
        away = rig._metres(pos, [[a["lon"], a["lat"]]])
        if away > rig.FOLLOW_SCENE_M:
            self._far.setdefault((call, name, person), pos["at"])
        since = self._far.get((call, name, person))
        if since is None or since < a["assigned_at"] or away > ARRIVE_M:
            return
        row = row or self._add(call, name, person, a)
        self._set(row, sure=1, matched="own_car")

    def _add(self, call: int, name: str, person: int, a: dict) -> dict:
        """A new line, with the rig's time and an id that says nothing of when it was made."""
        with self.store.tx() as db:
            self.store.quiet_for_state()
            db.execute("INSERT OR IGNORE INTO call_crew (id, incident_id, unit, person, assigned_at) VALUES "
                       "(?, ?, ?, ?, ?)", (secrets.randbits(48), call, name, person, a["assigned_at"]))
        return self._rows("call_crew", call, " AND person = ? AND unit = ?", (person, name))[0]

    def _set(self, row: dict, **values) -> None:
        with self.store.tx() as db:
            self.store.quiet_for_state()
            db.execute(f"UPDATE call_crew SET {', '.join(f'{k} = ?' for k in values)} WHERE id = ?",
                       (*values.values(), row["id"]))

    def not_in(self, person, unit: str) -> None:
        """"Not in the rig": their word takes them off this call's list. Never fails the tap."""
        try:
            self.drop(person)
            for key in [k for k in self._rides if k[1] == unit and str(k[2]) == str(person)]:
                del self._rides[key]
            where = ("person = ? AND unit = ? AND removed_at IS NULL AND incident_id IN (SELECT a.incident_id FROM "
                     "assignments a JOIN units u ON u.id = a.unit_id WHERE u.name = ? AND (a.cleared_at IS NULL OR "
                     "a.cleared_at >= ?))")
            args = (int(person), unit, unit, self.cad.clock() - rig.RETURN_MAX_S)
            if self.store.one(f"SELECT 1 AS x FROM call_crew WHERE {where}", args):
                with self.store.tx() as db:
                    self.store.quiet_for_state()
                    db.execute(f"DELETE FROM call_crew WHERE {where}", args)
        except Exception as e:  # noqa: BLE001
            self.cad.log(f"rig trips: not in the rig: {errkind(e)}")

    # -- ends ------------------------------------------------------------------------------------------------------

    def prune(self) -> None:
        """Old routes, what a drill left (retyped after), and the names never confirmed once the rig cleared."""
        if not self.cad.may_write():
            return
        old = self.cad.clock() - self.keep_days() * 86400.0
        drills = [r["id"] for r in self.store.look(
            "SELECT id, type, subtype FROM incidents WHERE id IN (SELECT incident_id FROM rig_trips UNION SELECT "
            "incident_id FROM call_crew)") if self._drill(r)]
        with self.store.tx() as db:
            self.store.quiet_for_state()
            db.execute("DELETE FROM rig_points WHERE (incident_id, unit) IN (SELECT incident_id, unit FROM rig_trips "
                       "WHERE at < ?) OR at < ?", (old, old))
            db.execute("DELETE FROM rig_trips WHERE at < ?", (old,))
            for t in ("rig_trips", "rig_points", "call_crew"):
                db.executemany(f"DELETE FROM {t} WHERE incident_id = ?", [(i,) for i in drills])
            unsure = "DELETE FROM call_crew WHERE sure = 0 AND confirmed_at IS NULL AND assigned_at < ?"
            db.execute(unsure, (self.cad.clock() - MAYBE_S,))
            db.execute(f"{unsure} AND maybe = 0 AND NOT EXISTS (SELECT 1 FROM assignments a JOIN units u ON u.id = "
                       "a.unit_id WHERE a.incident_id = call_crew.incident_id AND u.name = call_crew.unit AND "
                       "a.cleared_at IS NULL)", (self.cad.clock() - PRUNE_S,))

    # -- read out (the caller has checked may_see) ----------------------------------------------------------------

    def _call_row(self, iid: int) -> dict:
        got = self.store.look("SELECT id, number, type, subtype, lat, lon, address FROM incidents WHERE id = ?", (iid,))
        if not got:
            raise CadError("no such event")
        return got[0]

    def crew(self, iid: int) -> list[dict]:
        """By name. "since" and "until" are the rig's own (its Responding or assignment, and its clear): the same for
        everybody on it, never a phone's."""
        rows = self._rows("call_crew", iid, f" AND ({LISTED} OR maybe = 1 AND removed_at IS NULL AND assigned_at >= ?)",
                          (self.cad.clock() - MAYBE_S,))
        ids = self._family(iid)
        out: dict = {}
        for r in rows:
            who = self.store.look("SELECT name FROM operators WHERE id = ?", (r["person"],))
            if not who:
                continue
            times = self.store.look(
                "SELECT MIN(COALESCE(a.enroute_at, a.assigned_at)) AS since, MAX(a.cleared_at) AS until, "
                "SUM(a.cleared_at IS NULL) AS open FROM assignments a JOIN units u ON u.id = a.unit_id WHERE "
                f"a.incident_id IN ({','.join('?' * len(ids))}) AND u.name = ?", (*ids, r["unit"]))[0]
            unsure = not r["sure"] and r["confirmed_at"] is None
            if not unsure:
                why = WHY.get(r["matched"], "") or "confirmed"
            elif r["apart"]:
                why = "apart from another phone on the way"
            elif not r["together"]:
                why = "no other phone with them"
            else:
                why = "not timed with the rig's own signs"
            line = {"id": r["id"], "unit": r["unit"], "name": who[0]["name"],
                    "since": times["since"] if times["since"] is not None else r["assigned_at"],
                    "until": None if times["open"] else times["until"], "why": why, "maybe": unsure,
                    "confirmed_at": r["confirmed_at"], "confirmed_by": r["confirmed_by"],
                    "removed_at": r["removed_at"], "removed_by": r["removed_by"]}
            key = (r["unit"], r["person"])       # one line each on merged cards: a listed one over a maybe
            if key not in out or out[key]["maybe"] and not unsure:
                out[key] = line
        return sorted(out.values(), key=lambda c: (c["unit"], c["name"], c["id"]))

    def _estimate(self, unit: str, call: dict) -> float | None:
        """The road estimate, firehouse gate to the call, no turnout."""
        station = next((u.get("station") for u in self.store.units() if u["name"] == unit), None)
        house = next((f["ll"] for f in self.cad.firehouses if f["name"] == station), None)
        if house is None or call["lat"] is None or call["lon"] is None:
            return None
        to = [call["lon"], call["lat"]]
        routes = self.cad.routes
        got = routes.to_one({unit: house}, to, call, {unit: station}).get(unit) if routes is not None else None
        return round(got[0] if got else eta.drive_s(house, to, self.cad.eta))

    def read(self, iid: int) -> dict:
        call = self._call_row(iid)
        if self._drill(call):
            return {"trips": [], "crew": []}
        old = self.cad.clock() - self.keep_days() * 86400.0
        units: dict = {}                         # merged cards: one line a rig, its earliest times and its last return
        for t in self._rows("rig_trips", iid, " AND at >= ? ORDER BY at", (old,)):
            got = units.setdefault(t["unit"], {"unit": t["unit"], "route": False})
            for k, pick in (("left_at", min), ("arrived_at", min), ("scene_left_at", min), ("back_at", max)):
                both = [v for v in (got.get(k), t[k]) if v is not None]
                got[k] = pick(both) if both else None
            got["route"] = got["route"] or bool(self._rows("rig_points", t["incident_id"], " AND unit = ? LIMIT 1",
                                                           (t["unit"],)))
        trips = []
        for unit, t in units.items():
            left, arrived = t["left_at"], t["arrived_at"]
            trips.append(dict(t, drive_s=round(arrived - left) if left is not None and arrived is not None
                              and arrived >= left else None, estimate_s=self._estimate(unit, call)))
        return {"trips": trips, "crew": self.crew(iid)}

    def path(self, iid: int, unit: str) -> dict:
        old = self.cad.clock() - self.keep_days() * 86400.0
        rows = self._rows("rig_points", iid, " AND unit = ? AND at >= ? ORDER BY at", (unit, old))
        return {leg: [[r["lon"], r["lat"], r["at"]] for r in rows if r["leg"] == leg] for leg in ("out", "back")}

    def confirm(self, iid: int, row_id, operator: str) -> dict:
        """An officer or admin says a "maybe" was on the rig: on the list from then, with who said so."""
        return self._mark_name(iid, row_id, "confirmed_at = ?, confirmed_by = ?", "maybe = 1 AND sure = 0 AND "
                               "confirmed_at IS NULL", operator)

    def take_off(self, iid: int, row_id, operator: str) -> dict:
        """An officer or admin takes a wrong name off: kept, struck through, with who did (a "maybe" isn't shown
        again)."""
        return self._mark_name(iid, row_id, "removed_at = ?, removed_by = ?", f"({LISTED} OR maybe = 1)", operator)

    def _mark_name(self, iid: int, row_id, values: str, only: str, operator: str) -> dict:
        ids = self._family(iid)
        if not isinstance(row_id, int) or isinstance(row_id, bool):
            raise CadError("id: the crew line's")
        with self.store.tx() as db:
            self.store.quiet_for_state()
            done = db.execute(f"UPDATE call_crew SET {values} WHERE id = ? AND {only} AND removed_at IS NULL AND "
                              f"incident_id IN ({','.join('?' * len(ids))})",
                              (self.cad.clock(), operator, row_id, *ids)).rowcount
        if not done:
            raise CadError("no such name on this call")
        return {"ok": True}

    def csv(self, iid: int) -> tuple[bytes, str]:
        number = self._call_row(iid)["number"] or str(iid)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(CSV_COLUMNS)
        for c in self.read(iid)["crew"]:
            if c["maybe"]:
                continue                     # an export never reads as them having been on the rig
            w.writerow([_cell(v) for v in (c["unit"], c["name"], ts(c["since"]), ts(c["until"]), c["why"],
                                           c["confirmed_by"], ts(c["confirmed_at"]), c["removed_by"],
                                           ts(c["removed_at"]))])
        return out.getvalue().encode(), f"crew-{number}.csv"
