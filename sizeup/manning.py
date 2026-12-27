"""Which rigs are manned (#1441, docs/mobile-api.md section 10.6), behind the `manning` feature. It only informs:
nothing that recommends, dispatches, alarms, automates or writes a status reads it.

    manning(units, people, duty, area, answers, now)   the whole decision, for every rig at once; pure
    Manning                                             gathers what that reads, keeps the result, says when it changed

The unit a person counts for is handed in (`counted`): profiles.primary_units() (#1457), and until that is in, only the
tie (operators.rig_unit)."""
from __future__ import annotations

import json
import math
import threading

from sizeup import responders as R
from sizeup.cad import driverlists, profiles
from sizeup.cad import rigs as rig
from sizeup.cad.fulldept import UNMANNED
from sizeup.fence import FencedWrite

WORK_EVERY_S = 1.0           # worked out at once on a change, then at most this often
SEND_EVERY_S = 10.0          # a change is told at once; what follows within this of a sent one goes as one, at its end
FAIL_S = 30.0                # looks failing this long: nothing is served any more, rather than what was true once
AREA_RETRY_S = 10.0          # the area couldn't be read: the rest is worked out without it, and it is tried again


def manning(units: list[dict], people: dict, duty: dict, area: set, answers: dict, now: float) -> dict[str, dict]:
    """unit code -> {state, by?, coming?, area?, crew?, crew_coming?}, people by their ids; a unit nothing is known of
    is left out.

    units    [{name, car, house, left, oos}]: the department's apparatus and tied chiefs' cars. house: its own
             firehouse's id or None. left: it is out, or returning. oos: out of service (an unmanned one is not: the
             people on duty for it are who would man it).
    people   id -> {counts: unit code | None, drives: set of codes, qualified: a driving qualification and no driver
             list, home: their company's home firehouse id | None, tie: the unit their phone is tied to | None}
    duty     id -> the firehouse they are on duty at (None: none), on duty only
    area     ids in the area
    answers  id -> their latest unexpired answer other than "not coming" on an open call: {status, to, place, rig: unit code | None, at, eta_at,
             seen: their phone was seen at the firehouse}; a rig they are in: {in_rig: unit code} (with or without one)
    now      unused by the rules themselves (nothing turns by time); kept so that the caller's clock is the one"""
    by_name = {u["name"]: u for u in units}
    ridden = {a["in_rig"] for a in answers.values() if a.get("in_rig")}
    manned: dict[str, set] = {}
    coming: dict[str, dict] = {}
    could: dict[str, set] = {}
    near: dict[str, set] = {}
    crew_coming: dict[str, set] = {}
    gone: set = set()                                    # on a call, or left: they man nothing and are nobody's crew
    on_way: set = set()                                  # counted in coming or crew_coming: not as crew too
    at: dict = {}                                        # id -> the firehouse they are at, for crew

    for pid, p in people.items():
        ans = answers.get(pid) or {}
        live = ans if ans.get("status") in ("responding", "arrived") else {}
        # (arrived, and not where: they may be at the scene, so they count for nothing until they say more)
        if ans.get("in_rig") or live.get("to") == "scene" or (live.get("status") == "arrived" and not live.get("place")):
            gone.add(pid)
            continue
        counts = by_name.get(p["counts"])
        pick = by_name.get(live.get("rig")) if live.get("to") == "station" else None
        on = pid in duty
        place = live.get("place")

        def there(u: dict) -> bool:
            home = p["home"] if u["name"] == p["counts"] else None    # their company's home: for their own unit only
            houses = {place} if place else {u["house"], home} - {None}
            return live.get("status") == "arrived" or bool(live.get("seen")) or (on and duty[pid] in houses)

        if pick is not None:                             # a pick wins, and they count for nothing else
            if pick["left"]:
                gone.add(pid)
                continue
            code = pick["name"]
            if code in p["drives"] or p["qualified"]:
                if there(pick):
                    manned.setdefault(code, set()).add(pid)
                    at[pid] = place or duty.get(pid) or pick["house"]          # where they said, before where on duty
                else:
                    coming.setdefault(code, {})[pid] = {"person": pid, "at": live["at"],
                                                        **({"eta_at": live["eta_at"]} if live.get("eta_at") else {})}
                    on_way.add(pid)
            elif not there(pick):
                crew_coming.setdefault(code, set()).add(pid)
                on_way.add(pid)
            continue

        tie = by_name.get(p.get("tie"))
        if any(u is not None and u["left"] for u in (counts, tie)):   # their rig has left: taken to be with it
            gone.add(pid)
            continue
        drives = set(p["drives"]) | ({p["counts"]} if p["qualified"] and p["counts"] else set())
        in_area = not on and pid in area

        # an answer to a firehouse with no rig picked: the unit they count for, if it is kept there, and only that
        if live.get("to") == "station" and place and counts is not None and counts["name"] in drives \
                and place in (counts["house"], p["home"]):
            code = counts["name"]
            if there(counts):
                manned.setdefault(code, set()).add(pid)
                at[pid] = place
            else:
                coming.setdefault(code, {})[pid] = {"person": pid, "at": live["at"],
                                                    **({"eta_at": live["eta_at"]} if live.get("eta_at") else {})}
                on_way.add(pid)

        if pid in on_way or not (on or in_area):          # coming: nothing else is said of them
            continue
        only = None
        if counts is None and on and duty[pid] is not None:      # no unit to count for: the only rig listed there
            here = [c for c in drives if c in by_name and by_name[c]["house"] == duty[pid] and not by_name[c]["oos"]]
            if here and all(by_name[c]["left"] for c in here):   # it has left: they are not one for elsewhere, nor crew
                gone.add(pid)
                continue
            only = here[0] if len(here) == 1 else None
        for code in drives:
            u = by_name.get(code)
            if u is None:
                continue
            if in_area:
                near.setdefault(code, set()).add(pid)
            elif code == only or (counts is not None and code == counts["name"] and
                                  (counts["car"] or (duty[pid] is not None and duty[pid] in (u["house"], p["home"])))):
                manned.setdefault(code, set()).add(pid)
                at.setdefault(pid, duty[pid])
            else:
                could.setdefault(code, set()).add(pid)

    out: dict[str, dict] = {}
    for u in units:
        code = u["name"]
        if u["left"] or u["oos"] or code in ridden:
            continue
        m, c = manned.get(code, set()), coming.get(code, {})
        cb, ar, cc = could.get(code, set()), near.get(code, set()), len(crew_coming.get(code, ()))
        if m:
            got, by = {"state": "manned", "by": sorted(m)}, m
        elif c:
            got, by = {"state": "coming", "coming": sorted(
                c.values(), key=lambda x: (x.get("eta_at", math.inf), x["at"], x["person"]))}, set()
        elif cb or ar:
            got, by = {"state": "could_be", **({"by": sorted(cb)} if cb else {})}, cb
        elif cc:
            got, by = {"state": "crew_coming"}, set()
        else:
            continue
        if ar:
            got["area"] = len(ar)
        if cc:
            got["crew_coming"] = cc
        if not u["car"]:
            houses = ({at.get(x, duty.get(x)) for x in by} or {u["house"]}) - {None}
            crew = sum(1 for x, h in duty.items()
                       if at.get(x, h) in houses and x not in by and x not in gone and x not in on_way)
            if crew:
                got["crew"] = crew
        out[code] = got
    return out


def _tie_only(store, companies: list[dict], rows: list[dict] | None = None) -> dict:
    """profiles.primary_units()'s shape, {operator id: unit code}, with the tie alone: for a hub from before it."""
    if rows is None:
        rows = store.q("SELECT id, rig_unit FROM operators WHERE active = 1")
    return {r["id"]: r["rig_unit"] for r in rows if r["rig_unit"]}


class Manning:
    """One per hub. turn() on the responders' thread; current() and get() answer from memory."""

    def __init__(self, responders, cad, follow=None, counted=None, area: bool = True, log=print):
        """counted(store, companies, rows) -> {operator id: the unit code they count for}: profiles.primary_units
        (#1457) where the CAD has it. area: the feature is on."""
        self.responders, self.cad, self.store, self.follow = responders, cad, cad.store, follow
        self.counted = counted or getattr(profiles, "primary_units", _tie_only)
        self.area, self.log = area, log
        self.on_change = None                            # () -> None: tell the apps' open streams
        self.mono = responders.clock
        self._result: tuple[dict, dict] = ({}, {})       # (unit id -> Manning with Persons, the same by names)
        self.version = 0                                 # moves when the result does
        self._cleared: list[float] = []                  # when a returning rig's hour ends
        self._key = None
        self._next = math.inf                            # when something runs out by itself
        self._worked = -math.inf
        self._failing: float | None = None               # since when no look has worked
        self._area_down = False                          # (said once an outage)
        self._sent = (-math.inf, ({}, {}))               # (when, the result told)
        self._lock = threading.Lock()

    # -- what is served --------------------------------------------------------------------------------------------

    def current(self) -> dict[str, dict]:
        """unit id -> Manning (schemas/Manning.yaml); {} on a task that isn't the leader."""
        return self._result[0] if self.responders.mdb.may_write() else {}

    def console(self) -> dict[str, dict]:
        """The same, with the people as the console's duty list shows them."""
        return self._result[1] if self.responders.mdb.may_write() else {}

    # -- one look --------------------------------------------------------------------------------------------------

    def turn(self) -> None:
        with self._lock:
            now = self.responders.clock()
            try:
                self._look(now)
            except FencedWrite:
                raise
            except Exception:
                if self._failing is None:
                    self._failing = now
                self._key, self._worked = None, now          # tried again, and at most as often
                if now - self._failing >= FAIL_S and self._result != ({}, {}):
                    self._result = ({}, {})
                    self.version += 1
                self._tell(now)
                raise
            self._tell(now)

    def _look(self, now: float) -> None:
        key = self._stamp()
        if (key != self._key or now >= self._next) and now - self._worked >= WORK_EVERY_S:
            result = self._work(now)
            self._key, self._worked, self._failing = key, now, None
            if result != self._result:
                self._result = result
                self.version += 1

    def _tell(self, now: float) -> None:
        when, told = self._sent
        if told != self._result and now - when >= SEND_EVERY_S:
            self._sent = (now, self._result)
            if self.on_change is not None:
                try:
                    self.on_change()
                except FencedWrite:
                    raise
                except Exception:  # noqa: BLE001 - never fails the work
                    pass

    def _stamp(self) -> tuple:
        """What moves when anything read below does (the CAD's rev has units, people and Settings)."""
        r = self.responders
        marks = () if self.follow is None else (
            *r._rows("SELECT person, device, doc FROM responder_follow"),
            *r._rows("SELECT person, unit, incident FROM responder_follow_no"))       # ("Not in the rig" alone)
        sharing = tuple(r._rows("SELECT person, sharing, device, gen FROM responder_sharing"))
        area = r._cache[0]["n"] if r._cache is not None else None      # (the area object's count of writes)
        return (self.store.rev, r.version(), area, hash(sharing), hash(marks))

    def _units(self, house_of: dict, people: list[dict], counted: set, now: float) -> list[dict]:
        lists = self.store.lists
        all_ = self.store.units()
        tied = {r["rig_unit"] for r in people if r["rig_unit"]} | counted   # (a chief's car may be set, not tied)
        ours = driverlists.ours(all_, lists.unit_kinds)
        cars = [u for u in all_ if u["kind"] == "chief" and u["board"] != "" and u["response"] == "fire"
                and not u["placeholder"] and u["name"] in tied]
        back = self.store.last_clears(now - rig.RETURN_MAX_S)
        quarters = self.cad.eta.quarters_status
        out = []
        self._cleared = []
        for u in [*ours, *cars]:
            role = lists.role(u["status"])
            oos = role == "oos" and u["status"] != UNMANNED
            returning = (role == "free" and u["status"] != quarters and not u["incident_ids"]
                         and u["id"] in back and back[u["id"]]["enroute_at"] is not None)   # (it did set out)
            if returning:
                self._cleared.append(back[u["id"]]["cleared_at"] + rig.RETURN_MAX_S)
            left = returning or not (role in ("free", "dispatched", "oos") or u["status"] in R.WAITING)
            out.append({"id": u["id"], "name": u["name"], "car": u["kind"] == "chief",
                        "house": house_of.get(u["station"]), "left": left, "oos": oos})
        return out

    def _answers(self, codes: dict[str, str], now: float, ends: list) -> dict:
        r = self.responders
        out: dict = {}
        with r.calls.once():
            # (the open calls, each read as its list shows it: an answer given on a card since merged into one of them
            # is that call's. Nobody has answered for a day: not read at all.)
            answered = r._rows("SELECT 1 FROM responder_changes WHERE applied = 1 AND thing >= 'call:' AND "
                               "thing < 'call;' AND received_at > ? LIMIT 1", (now - R.DUTY_S,))
            open_ = self.store.q("SELECT id FROM incidents WHERE status NOT IN ('closed', 'dismissed') ORDER BY id") \
                if answered else []
            for call in open_:
                for person, row in r.standing(call["id"]).items():
                    b = row["body"]
                    if b["status"] == "not_coming":      # it never takes the place of an answer to another call
                        continue
                    if b["status"] == "responding":
                        end = max(row["acted_at"], b.get("eta_at") or 0) + R.RESPONDING_S
                        if now >= end:
                            continue
                        ends.append(end)
                    if person in out and out[person]["at"] >= row["acted_at"]:
                        continue
                    chosen = (b.get("rig") or {}).get("id")
                    out[person] = {"status": b["status"], "to": b.get("to"), "place": b.get("place") and
                                   b["place"]["id"], "rig": codes.get(str(chosen)), "at": row["acted_at"],
                                   "eta_at": b.get("eta_at"), "device": row["device"], "card": call["id"]}
            if self.follow is None:
                return out
            for person, device, doc in r._rows("SELECT person, device, doc FROM responder_follow"):
                mark = json.loads(doc)
                if "ended" in mark or mark.get("gone") and not mark.get("in_rig"):
                    continue
                code = codes.get(str(mark.get("unit")))
                if mark.get("in_rig") is True:
                    out.setdefault(person, {"at": 0.0})["in_rig"] = code
                    continue
                a = out.get(person)
                if "seen" in mark and a and code and a.get("device") == device and a.get("rig") == code \
                        and self.follow._same_call(mark, a["card"]):       # seen for this call, not for another
                    a["seen"] = True
            ids = {v: k for k, v in codes.items()}
            for person, a in out.items():                # "Not in the rig" cancels the pick, for its own call
                if a.get("rig") and self.follow._said_no(person, int(ids[a["rig"]]), a["card"]):
                    a["rig"] = None
        return out

    def _work(self, now: float) -> tuple[dict, dict]:
        r = self.responders
        profiles_on, lists_on = self.cad.profiles, getattr(self.cad, "driver_lists", False)
        cols = ["id", "rig_unit", *(("company", "quals") if profiles_on else ()), *(("rigs",) if lists_on else ())]
        rows = self.store.q(f"SELECT {', '.join(cols)} FROM operators WHERE active = 1")
        have = self.cad.settings.profile_lists() if profiles_on else {"companies": [], "quals": []}
        sites = {f["name"]: f["id"] for f in self.cad.firehouses if f.get("id")}
        homes = {c["id"]: c.get("firehouse") or None for c in have["companies"]}
        drivers = {q["id"] for q in have["quals"] if q.get("driver") is True}
        # (with profiles off no company or set unit counts: only the tie, from the rows read here)
        counted = self.counted(self.store, have["companies"], None if profiles_on else rows)
        units = self._units(sites, rows, set(counted.values()), now)
        cars = {u["name"] for u in units if u["car"]}
        people = {}
        for row in rows:
            listed = set(driverlists.codes(row.get("rigs")))
            counts = counted.get(row["id"])
            tied = {row["rig_unit"]} if row["rig_unit"] else set()
            qualified = not listed and bool(drivers & set((row.get("quals") or "").split(",")))
            drives = listed | tied
            if counts in cars:                           # a chief: their own car is theirs to man
                drives.add(counts)
            people[str(row["id"])] = {"counts": counts, "drives": drives, "qualified": qualified,
                                      "home": homes.get(row.get("company")), "tie": row["rig_unit"] or None}

        ends: list[float] = []
        duty = {}
        for item in r.on_duty()[0]:
            duty[item["person"]["id"]] = item["place"]["id"] if item["place"] else None
            if item["until"] is not None:
                ends.append(item["until"])
        area = set()
        if r.blob is not None:
            if self.area:
                try:
                    state = r._state()
                    consents = {p: {"sharing": sh, "device": d, "gen": g} for p, sh, d, g in
                                r._rows("SELECT person, sharing, device, gen FROM responder_sharing")}
                    for person, entry in state["people"].items():
                        value = r._value(consents.get(person), entry)
                        if value and value["inside"]:
                            area.add(person)
                            ends.append(value["at"] + R.AREA_S)
                    self._area_down = False
                except FencedWrite:
                    raise
                except Exception as e:  # noqa: BLE001 - the rest is still true without it
                    if not self._area_down:
                        self.log(f"manning: the area: {type(e).__name__}")
                    self._area_down, area = True, set()
                    ends.append(now + AREA_RETRY_S)
            ends += [rec["until"] for rec in (r._cache[0]["auto"].values() if r._cache else ())]
        codes = {str(u["id"]): u["name"] for u in units}
        answers = self._answers(codes, now, ends)
        got = manning(units, people, duty, area, answers, now)
        self._next = min((t for t in [*ends, *self._cleared] if t > now), default=math.inf)

        persons = r.people.active()
        unit_ids = {u["name"]: str(u["id"]) for u in units}

        def shown(item: dict, person) -> dict:
            out = {k: v for k, v in item.items() if k not in ("by", "coming")}
            if item.get("by"):
                out["by"] = [person(persons[p]) for p in item["by"] if p in persons]
            if item.get("coming"):
                out["coming"] = [{**c, "person": person(persons[c["person"]])} for c in item["coming"]
                                 if c["person"] in persons]
            return out

        def named(p: dict) -> dict:
            return {k: v for k, v in p.items() if k != "id"}

        return ({unit_ids[c]: shown(m, lambda p: p) for c, m in got.items()},
                {unit_ids[c]: shown(m, named) for c, m in got.items()})
