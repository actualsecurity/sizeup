"""Location from the rig choice (#1380, docs/mobile-api.md section 6.2), behind the `response_location` feature.

A driver or an officer who picked a rig in their answer, and said yes to sharing, is seen on the way to the firehouse
and, once their phone has left it with the rig, stands for the rig as a tied phone does (cad/rigs.py, whose rules for
a fix, for the firehouse and for when a unit shares are used here, not copied).

    sharing_of(person, device)     "unasked" | "on" | "off" | None (not asked which rig, or tied to one)
    consent(person, device, on)    their tap; no takes back every phone of theirs
    my_rig(person, device)         what this phone is to do, or None
    take(person, device, fix)      one fix -> {share, unit, kept, reason, phase, ask}
    say(person, device, in_rig)    "I'm in the rig" or "Not in the rig"
    positions()                    {unit: position} of the phones in a rig: after a tie's and a feed's (Rigs.positions)
    people()                       who is on the way or at a firehouse, for the map
    elsewhere(email, unit_id)      does this tied person's answer name another rig

Places are IN MEMORY only, the newest of each phone, and are never logged. hub.sqlite (the responders' tables) keeps the
yes or no, "not in the rig", and a mark of a phone seen at a firehouse or in a rig: ids and times, never a place.
Reads write nothing; a standby's writes raise (Responders' fence).

With `rig_follow` (#1401) a person is in a rig until they aren't: "Responding with the rig" puts them in it from near
the call or the district, and a rig they are in that is put on another call takes them along, their answer with it.

A phone is served only as `on_way` away from every firehouse of ours, or as the rig once `in_rig`.

A person tied to a rig (not a chief's car) who answers "to the station" is listed on the way too, in their own car, with
their own yes on the rig's chosen phone (own_car, own_take). Their places are a dict of their own: never positions()."""
from __future__ import annotations

import json
import math
import threading
from typing import NamedTuple

from sizeup import area_circles
from sizeup.cad import eta, mapview, profiles, rigradio
from sizeup.cad import rigs as rig
from sizeup.cad.store import CadError, app_only, assumed


class Stand(NamedTuple):
    """One sharing phone, as things are now."""
    person: str
    unit: dict                 # the CAD's unit row
    incident: int              # the call it was picked for
    place: dict | None         # {id, name}: the firehouse
    house: list | None         # ... [lon, lat]
    mark: dict | None
    since_pick: float
    share: bool
    reason: str
    phase: str                 # on_way | at_firehouse | left | in_rig
    ask: bool
    direct: bool = False       # answered "with the rig" (#1401), and no place has settled it yet


class Own(NamedTuple):
    """A tied person's chosen phone on the way to the firehouse, shown (or to be) in their own car."""
    unit: dict
    incident: int
    place: dict
    house: list
    since: float               # their "to the station"
    mark: dict | None
    phase: str                 # on_way | at_firehouse | left


def _doc(text: str) -> dict | None:
    try:
        got = json.loads(text)
    except (ValueError, TypeError):
        return None
    return got if isinstance(got, dict) else None


def _to_edge(pos: dict, geometry: dict) -> float:
    """Metres from a fix to a boundary's nearest edge."""
    ky = area_circles.M_PER_DEG
    kx = ky * math.cos(math.radians(pos["lat"]))
    best = math.inf
    for ring in area_circles.rings(geometry):
        q = [((p[0] - pos["lon"]) * kx, (p[1] - pos["lat"]) * ky) for p in ring]
        for (x1, y1), (x2, y2) in zip(q, q[1:] + q[:1]):
            dx, dy = x2 - x1, y2 - y1
            t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / ((dx * dx + dy * dy) or 1.0)))
            best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return best


SIGHTING_KEEP_S = 7 * 86400.0    # ... and forgotten after this: longer than a tap waits on an open call
NEW_WORDING = 2                  # the sharing yes that says a place may be shown after the rig left, and kept (#1503)
BEHIND_S = 3600.0                 # a person their rig left is shown this long after their "to the station", at most
BEHIND_BESIDE_M = 150.0           # ... and never one never seen at its firehouse who is this close to it
AT_SCENE_M = 150.0                # ... nor once they are this close to the call: they are there
STILL_M = 100.0                   # on their way, not yet at a rig: a phone that stays within this ...
STILL_S = 300.0                   # ... this long, away from the call and every firehouse, has stopped: no place shown
MOVED_M = 300.0                   # left behind: stopping ends it only once this far from where the rig left them
SIGHTING_EVERY_S = 30.0   # a phone staying at a firehouse is noted this often
CAME_FAR_M = 500.0        # one fix this far off is "away" by itself; nearer, two in a row
RETRY_S = 180.0           # a status that failed to write is tried again this long
ASK_WAIT_S = 30.0      # after leaving, before "In <rig>?": a transmission reaches the log only once transcribed


def _into_rig(mark: dict, why: str, now: float) -> None:
    """The one place a phone of the rig choice starts to count, with why (Departures.counts)."""
    mark.update(in_rig=True, rode=True, why=why)
    mark.setdefault("since", now)
    mark.pop("asked", None)


class Follow:
    Refused = rig.FixRefused

    def __init__(self, responders, cad):
        self.responders, self.cad, self.rigs = responders, cad, cad.rigs
        self.cars = None                               # chiefcars.ChiefCars, with `chief_cars`
        self._lock = threading.RLock()                 # the writes: a fix, a tap, a yes or no, one at a time
        self._mem = threading.Lock()                   # the places: never held over a database read
        self._here: dict[tuple[str, str], tuple[dict, float]] = {}      # (person, device) -> (fix, when it arrived)
        self._jump: dict[tuple, dict] = {}
        self._runs = rig.Departures()
        self._scene: dict = {}                         # key -> a run of fixes far from the call
        self._clash: dict[str, float] = {}             # unit -> since when two phones in it are too far apart
        self._picks: tuple | None = None               # (key, {person: pick}, {person: to the station})
        self._own_here: dict = {}                      # (person, device) -> (fix, when): a tied person's own car
        self._own_runs = rig.Departures()
        self._behind_here: dict = {}                   # (person, device) -> (fix, when): their rig left without them
        self._noticed: dict = {}                       # ((person, device), assignment) -> when its rig was first seen out
        self._still: dict = {}                         # (person, device) -> (call, the fix it has stayed near since)
        self._hidden: set = set()                      # (person, device) at the scene or stopped: no place for anybody
        self._left_from: dict = {}                     # (person, device) -> their place when the rig left without them
        self._rigs_at: tuple = (0.0, {})               # (when read, cad.positions()) for _left_behind
        self._stay: dict[tuple, tuple] = {}            # key -> (the en route, the first place after it)
        self.following = False                         # `rig_follow` (#1401)
        self.signs = False                             # `rig_signs` (#1482)
        self.radio = rigradio.KeyUps(cad)
        self._moving: dict = {}                        # key -> the first fix near a firehouse it never stood at
        self._strayed: dict = {}                       # (person, unit) whose last fix was away from the firehouse
        self._logged: set = set()                      # (key, departure) already said in the log
        self._retry: dict = {}                         # status steps that failed -> since: tried again for a while
        self._warned = False
        self.district = lambda: []                     # the district's boundaries
        # (person, unit id, call) -> why not: the app puts the rig on the call
        self.put_on = None
        cad.settings.on_tie_change = self.tie_changed

    # -- what is stored -------------------------------------------------------------------------------------------

    def _one(self, sql: str, args):
        rows = self.responders._rows(sql, args)
        return rows[0] if rows else None

    def _write(self, *statements) -> None:
        self.responders._leader()
        with self.responders._tx() as db:
            for sql, args in statements:
                db.execute(sql, args)

    def _consent(self, key):
        return self._one("SELECT sharing, acted_at FROM responder_rig_sharing WHERE person = ? AND device = ?", key)

    def _mark(self, key) -> dict | None:
        row = self._one("SELECT doc FROM responder_follow WHERE person = ? AND device = ?", key)
        return _doc(row[0]) if row else None

    def _save(self, key, mark: dict | None) -> None:
        if mark is None:
            self._write(("DELETE FROM responder_follow WHERE person = ? AND device = ?", key))
        else:
            self._write(("INSERT OR REPLACE INTO responder_follow (person, device, doc) VALUES (?, ?, ?)",
                         (*key, json.dumps(mark))))

    def _said_no(self, person: str, unit: int, incident: int) -> bool:
        """"Not in the rig" for this call, whichever of its cards it was said on."""
        cards = self._family(incident)
        marks = ",".join("?" * len(cards))
        return self._one(f"SELECT 1 FROM responder_follow_no WHERE person = ? AND unit = ? AND incident IN ({marks})",
                         (person, str(unit), *cards)) is not None

    # -- who and what ---------------------------------------------------------------------------------------------

    def _email(self, person: str) -> str:
        r = self.cad.store.one("SELECT email FROM operators WHERE id = ? AND active = 1", (person,))
        return (r["email"] or "").strip().lower() if r else ""

    def car_tie(self, person: str) -> bool:
        """Is this person tied to a chief's car, with `chief_cars` on: they are asked about location too."""
        return self.cars is not None and self.cars.car_of(self._email(person)) is not None

    def over_tie(self, person: str, device: str) -> bool:
        """A chief who picked a rig: while that pick shares, this phone goes by it, not by their car's tie."""
        return self.car_tie(person) and self._stand(person, device) is not None

    def _asked(self, person: str) -> bool:
        if self.car_tie(person):
            return True
        email = self._email(person)
        return bool(email) and self.rigs.unit_of(email) is None and self.responders.rigs is not None \
            and self.responders.rigs.may(person)

    def _drives(self, person: str, unit: str) -> bool:
        return self.responders.rigs is None or self.responders.rigs.drives(person, unit)

    def picks(self) -> dict[str, dict]:
        """person -> their latest standing pick of a rig on an open call, by hand: {incident, acted_at, device, rig,
        place, status}."""
        key = (self.cad.store.rev, self.responders.version())
        kept = self._picks
        if kept is None or kept[0] != key:
            best: dict[str, dict] = {}
            latest: dict[str, dict] = {}           # everybody's newest answer by hand that says they are coming
            declined: dict[str, float] = {}        # ... and when they last said by hand that they aren't
            if self.responders.answered():
                for r in self.cad.store.q("SELECT id FROM incidents WHERE status NOT IN ('closed', 'dismissed')"):
                    for person, row in self.responders.standing(r["id"]).items():
                        b = row["body"]
                        to = b.get("to")
                        if b["status"] == "not_coming" and not b.get("auto") and self._accepted(person, r["id"]):
                            declined[person] = max(row["acted_at"], declined.get(person, 0.0))
                        if (b["status"] in ("responding", "arrived") and not b.get("auto")
                                and (person not in latest or row["acted_at"] > latest[person]["acted_at"])):
                            latest[person] = {"incident": r["id"], "acted_at": row["acted_at"], "device": row["device"],
                                              "rig": str((b.get("rig") or {}).get("id") or ""), "place": b.get("place"),
                                              "status": b["status"], "to": to}
                        if (b["status"] not in ("responding", "arrived")
                                or not (to == "station" or self.following and to == "scene")
                                or not b.get("rig") or b.get("auto")):
                            continue
                        if person not in best or row["acted_at"] > best[person]["acted_at"]:
                            best[person] = {"incident": r["id"], "acted_at": row["acted_at"], "device": row["device"],
                                            "rig": str(b["rig"]["id"]), "place": b.get("place"), "status": b["status"],
                                            "to": to}
            if getattr(self.cad, "driver_lists", False):           # (#1503: rigs have no tie any more)
                bare = {p: a for p, a in latest.items() if a["to"] == "station" and not a["rig"]
                        and (p not in best or best[p]["acted_at"] < a["acted_at"])}
                for person, own in self._own_rigs(bare).items():
                    best[person] = {**bare[person], "rig": own, "bare": True}
            kept = self._picks = (key, best, latest, declined)
        return kept[1]

    def _own_rigs(self, bare: dict[str, dict]) -> dict[str, str]:
        """person -> what their "to station" naming no rig stands for, for the phone's place: their own unit (the one
        shown with their name), if they drive it and it is kept at the firehouse they are going to. Left out: only a pick
        says."""
        going = {p: a["place"] for p, a in bare.items() if a["place"]}
        if not going or self.responders.rigs is None:
            return {}
        rows = self.cad.store.q(f"SELECT id, {'company, ' if self.cad.profiles else ''}primary_unit, rig_unit FROM "
                                f"operators WHERE active = 1 AND id IN ({','.join('?' * len(going))})", tuple(going))
        have = self.cad.settings.profile_lists()["companies"] if self.cad.profiles else []
        shown = profiles.primary_units(self.cad.store, have, rows)
        ours = {u["name"]: u for u in self.responders.rigs.ours() if self.cad.lists.role(u["status"]) != "oos"}
        drive = self.responders.rigs.drivers(sorted(going)) or {}
        out = {}
        for row in rows:
            person, name = str(row["id"]), shown.get(row["id"])
            unit = ours.get(name)
            if unit is None and (name or row["primary_unit"]):     # off the boards or out of service: one they drive
                unit = next((u for u in ours.values() if u["name"] in drive.get(person, ())
                             and u["station"] == going[person].get("name")), None)
            if unit and unit["station"] == going[person].get("name") and unit["name"] in drive.get(person, ()):
                out[person] = str(unit["id"])
        return out

    def _accepted(self, person: str, incident: int) -> bool:
        """Did they say by hand they were coming to this call? Only then is their "not coming" a change of mind."""
        things = list(self.responders._call(incident).since)
        return self._one(f"SELECT 1 FROM responder_changes WHERE person = ? AND applied = 1 AND thing IN "
                         f"({','.join('?' * len(things))}) AND json_extract(body, '$.status') IN ('responding', 'arrived') "
                         "AND json_extract(body, '$.auto') IS NULL", (person, *things)) is not None

    def _stations(self) -> dict[str, dict]:
        """person -> their answer "to the station", where that is the newest word of them coming."""
        self.picks()
        return {p: a for p, a in self._picks[2].items() if a["to"] == "station"}

    def elsewhere(self, email: str, unit_id: int) -> bool:
        picks = self.picks()
        if not picks:
            return False
        r = self.cad.store.one("SELECT id FROM operators WHERE email = ? AND active = 1", (email,)) if email else None
        pick = picks.get(str(r["id"])) if r else None
        return pick is not None and pick["rig"] != str(unit_id)

    def _family(self, iid: int) -> set[int]:
        return {iid, *self.responders.calls.family(iid)[1]}

    def _same_call(self, mark: dict, incident: int) -> bool:
        """Is this call the mark's (picked for it, or moved to it by a yes), cards joined or parted since included."""
        cards = self._family(incident)
        return any(mark[k] in cards or incident in self._family(mark[k]) for k in ("pick", "call"))

    def _assignment(self, unit_id: int) -> dict | None:
        return self.rigs._assignment(unit_id)

    def _house(self, place: dict | None, unit: dict) -> tuple[dict | None, list | None]:
        """The pick's firehouse, else the rig's home station."""
        for f in self.cad.firehouses:
            if place and f.get("id") == place["id"]:
                return {"id": f["id"], "name": f["name"]}, f["ll"]
        for f in self.cad.firehouses:
            if unit.get("station") and f["name"] == unit["station"]:
                return {"id": f.get("id") or f["name"], "name": f["name"]}, f["ll"]
        return None, None

    def _unit(self, unit_id: str) -> dict | None:
        units = self.rigs._board(self.cad.clock())[0]
        u = next((u for u in units.values() if str(u["id"]) == unit_id), None)
        return None if u is None or self.cad.lists.role(u["status"]) == "oos" else u

    def _unit_share(self, unit: dict):
        """6.1's rules for when this unit shares, whoever's phone it is."""
        return self.rigs._sharing(unit["name"], self.cad.clock(), True, {unit["name"]: ("", "", "")})

    def _far(self, key, ll: list | None) -> bool:
        with self._mem:
            got = self._here.get(key)
        return bool(got and ll and rig._metres(got[0], [ll]) > rig.FOLLOW_AWAY_M)

    def _end(self, key) -> None:
        """This phone's share is over: its mark says neither "seen" nor "in the rig" any more, only that it ended."""
        mark = self._mark(key)
        if mark and "ended" not in mark:
            now = self.cad.clock()
            if self.following and mark.get("followed") and "asked" in mark:     # asked, and no yes: not with it
                self.responders.hub_leave(key[0], mark["call"], str(mark["unit"]), arrived=False, only_hub=True)
            self._save(key, {**{k: mark[k] for k in ("pick", "call", "unit")}, "at": now, "ended": now})

    # -- the end of the way there (#1503) --------------------------------------------------------------------------

    def _shut(self, key, unit_id: int, incident: int, acted_at: float, bare: bool) -> bool:
        """Is this answer's share over? Only a newer answer of theirs, or "I'm in the rig", starts one again. bare: it
        named no rig, so whichever one it stands for now is the same answer."""
        family = None
        for unit, card, at in self.responders._rows(
                "SELECT unit, incident, at FROM responder_share_over WHERE person = ? AND device = ?", key):
            family = self._family(incident) if family is None else family
            if card in family and acted_at <= at and (bare or unit == str(unit_id)):
                return True
        return False

    def _shut_for(self, key, unit_id: int, incident: int) -> None:
        self._write(("INSERT OR REPLACE INTO responder_share_over (person, device, unit, incident, at) VALUES "
                     "(?, ?, ?, ?, ?)", (*key, str(unit_id), incident, self.cad.clock())))

    def _shut_closed(self) -> None:
        """A closed call's answers stand for nothing any more."""
        for (card,) in self.responders._rows("SELECT DISTINCT incident FROM responder_share_over"):
            states = (self.responders.calls.state(c) for c in self._family(card))     # (merged cards: all of them)
            if not any(s is not None and s.open for s in states):
                self._write(("DELETE FROM responder_share_over WHERE incident = ?", (card,)))

    def _reopen(self, key, incident: int) -> None:
        cards = self._family(incident)
        over = [c for (c,) in self.responders._rows(
            "SELECT incident FROM responder_share_over WHERE person = ? AND device = ?", key) if c in cards]
        if not over:
            return
        self._still.pop(key, None)
        mark = self._mark(key)
        self._write(*(("DELETE FROM responder_share_over WHERE person = ? AND device = ? AND incident = ?", (*key, c))
                      for c in over),
                    *([("DELETE FROM responder_follow WHERE person = ? AND device = ?", key)]
                      if mark and "ended" in mark else []))

    def _whereabouts(self, key, incident: int, pos: dict) -> tuple[bool, bool]:
        """(at the scene, stayed in one place a while), each away from every firehouse of ours. At a firehouse: neither
        (nobody there is shown a place). Either way no place of theirs is shown while it lasts."""
        ours = [f["ll"] for f in self.cad.firehouses]
        there = stopped = False
        if ours and rig._metres(pos, ours) <= rig.FOLLOW_AT_M:
            self._still.pop(key, None)
        else:
            call = self.cad.store.one("SELECT lat, lon FROM incidents WHERE id = ?", (incident,))
            there = bool(call and call["lat"] is not None and call["lon"] is not None
                         and rig._metres(pos, [[call["lon"], call["lat"]]]) <= AT_SCENE_M)
            held = self._still.get(key)
            if held is None or held[0] != incident or rig._metres(pos, [[held[1]["lon"], held[1]["lat"]]]) > STILL_M:
                self._still[key] = (incident, pos)
            else:
                stopped = pos["at"] - held[1]["at"] >= STILL_S
        (self._hidden.add if there or stopped else self._hidden.discard)(key)
        return there, stopped

    @staticmethod
    def _before_rig(st: Stand) -> bool:
        """On their way, with nothing saying they may be in a rig."""
        return not st.direct and st.share and not st.ask and st.phase in ("on_way", "at_firehouse") and not any(
            k in (st.mark or {}) for k in ("gone", "unseen", "waits", "tap", "in_rig", "rode", "left", "away_at"))

    # -- the rig left without them (#1503) -------------------------------------------------------------------------

    def _behind(self, key) -> dict | None:
        """{unit, incident, place, since, seen, was} while this phone's person is shown in their own car because their
        rig left without them; None otherwise, and once it is over (then forgotten)."""
        row = self._one("SELECT unit, incident, place, since, heard, state, seen, was FROM responder_behind WHERE "
                        "person = ? AND device = ?", key)
        if row is None or row[5] != "behind":
            return None
        unit, incident, since, heard = self._unit(row[0]), row[1], row[3], row[4]
        consent, body = self._consent(key), self._coming(key[0], incident)
        self.picks()
        newest = self._picks[2].get(key[0])
        if (unit is None or not self.rigs.enabled() or self.cad.clock() - since > BEHIND_S
                or consent is None or consent[0] != "on" or not body or body["status"] in ("not_coming", "arrived")
                or self._said_no(key[0], unit["id"], incident)
                # (a newer answer of their own takes over, whatever rig it names; a bare "to scene" on this call is
                # what they are doing)
                or newest is not None and newest["acted_at"] > heard
                and (newest["rig"] or newest["to"] != "scene" or newest["incident"] not in self._family(incident))):
            self._behind_end(key)
            return None
        return {"unit": unit, "incident": incident, "place": _doc(row[2]), "since": since,
                "seen": _doc(row[6]) or {}, "was": _doc(row[7])}

    def _coming(self, person: str, incident: int) -> dict:
        """Their standing answer on this call while it is open; {} for none."""
        state = self.responders.calls.state(incident)
        row = self.responders.standing(incident).get(person) if state is not None and state.open else None
        return row["body"] if row else {}

    def _behind_end(self, key) -> None:
        self._left_from.pop(key, None)
        self._hidden.discard(key)
        with self._mem:
            self._behind_here.pop(key, None)
        if self.responders.mdb.may_write():
            self._write(("DELETE FROM responder_behind WHERE person = ? AND device = ?", key))

    def _left_behind(self, key, st: Stand, pos: dict, now: float) -> bool:
        """Has their rig gone without them? Only when nothing says this phone may be in it: the rig has been out for the
        time a question is given, counted from when the hub first saw it out (an en route time entered late included),
        nothing is being asked, and this fix is at its firehouse, or the phone was never seen there and is well away
        from where the rig is."""
        mark = st.mark or {}
        if not self._before_rig(st):
            return False
        a = self._assignment(st.unit["id"])
        if a is None or a["out"] is None or a["incident_id"] not in self._family(st.incident):
            return False
        said = self._one("SELECT unit, incident FROM responder_behind WHERE person = ? AND device = ? AND state = "
                         "'in_rig'", key)
        if said and said[0] == str(st.unit["id"]) and said[1] in self._family(st.incident):
            return False                                        # (their word: they are in it)
        noticed = self._noticed.setdefault((key, st.unit["id"], a["assigned_at"]), now)
        if pos["at"] < noticed + rig.FOLLOW_ASK_S:
            return False
        if st.house is not None and rig._metres(pos, [st.house]) <= rig.FOLLOW_AT_M:
            return True
        if mark:
            return False
        if now - self._rigs_at[0] >= 10.0:                      # (not worked out for every fix of every phone)
            self._rigs_at = (now, self.cad.positions())
        at = self._rigs_at[1].get(st.unit["name"])
        return at is not None and rig._metres(pos, [[at["lon"], at["lat"]]]) > BEHIND_BESIDE_M

    def _go_behind(self, key, st: Stand, pos: dict, now: float) -> None:
        self.picks()
        heard = (self._picks[2].get(key[0]) or {}).get("acted_at", st.since_pick)
        ours = [f["ll"] for f in self.cad.firehouses]
        seen = {"been": bool(ours) and rig._metres(pos, ours) <= rig.FOLLOW_AT_M}
        self._write(("DELETE FROM responder_behind WHERE since < ?", (now - BEHIND_S,)),
                    ("INSERT OR REPLACE INTO responder_behind (person, device, unit, incident, place, since, heard, "
                     "state, seen, was) VALUES (?, ?, ?, ?, ?, ?, ?, 'behind', ?, ?)",
                     (*key, str(st.unit["id"]), st.incident, json.dumps(st.place), st.since_pick, heard,
                      json.dumps(seen), json.dumps(self._mark(key)))))
        self._drop(lambda who: who == key)              # (their place is the rig's to no one from here)
        self._end(key)
        self._shut_for(key, st.unit["id"], st.incident)      # (however this ends, that pick starts nothing again)
        self._left_from[key] = pos                            # (memory only; after a handover, the next place)
        if self._behind_shares(key):
            with self._mem:
                self._behind_here[key] = (pos, now)

    def _behind_undo(self, key, b: dict) -> None:
        """"I'm in the rig" after all: how they stood comes back, and this rig is not found gone again on this call."""
        self._write(("UPDATE responder_behind SET state = 'in_rig' WHERE person = ? AND device = ?", key))
        with self._mem:
            self._behind_here.pop(key, None)
        if b["was"]:
            self._save(key, b["was"])
        else:
            self._write(("DELETE FROM responder_follow WHERE person = ? AND device = ?", key))

    def _behind_shares(self, key) -> bool:
        """Away from the firehouse only for a yes to the wording that says so."""
        return self.wording(*key) >= NEW_WORDING

    def _behind_in(self, key, b: dict) -> None:
        """"I'm in the rig", said while left behind: as said at any other time."""
        person, unit, now = key[0], b["unit"], self.cad.clock()
        self._reopen(key, b["incident"])
        self._behind_undo(key, b)
        mark = {**(b["was"] or {"pick": b["incident"], "call": b["incident"], "unit": unit["id"], "picked": b["since"]}),
                "at": now, "tap": True, "yes": now}
        for stale in ("gone", "unseen", "waits", "disputed", "asked"):
            mark.pop(stale, None)
        _into_rig(mark, "their_word", now)
        a = self._assignment(unit["id"])
        mark["fed"] = a is not None and a["out"] is not None and self._unit_share(unit).on
        self._save(key, mark)
        self._write(*(("DELETE FROM responder_follow_no WHERE person = ? AND unit = ? AND incident = ?",
                       (person, str(unit["id"]), card)) for card in self._family(b["incident"])))
        if kept := getattr(self.cad, "manning", None): kept.in_rig(person, unit["name"])  # noqa: E701
        self.responders.moved()

    def _gone_home(self, b: dict, pos: dict) -> tuple[bool, dict]:
        """(have they reached a firehouse after leaving one, what is now known)"""
        seen = dict(b["seen"])
        ours = [f["ll"] for f in self.cad.firehouses]
        if not ours:
            return False, seen
        if rig._metres(pos, ours) <= rig.FOLLOW_AT_M:
            over = bool(seen.get("away"))
            seen["been"] = True
            return over, seen
        if seen.get("been"):
            seen["away"] = True
        return False, seen

    def _behind_take(self, key, b: dict, fix: dict) -> dict:
        name, now = b["unit"]["name"], self.cad.clock()
        out = {"share": self._behind_shares(key), "unit": name, "kept": False, "reason": "on_call"}
        if not out["share"]:
            return out
        pos = self.rigs._clean(fix, name, now)
        self._hold(self._behind_here, ("behind", *key), key, pos, now)
        over, seen = self._gone_home(b, pos)
        start = self._left_from.setdefault(key, pos)
        if rig._metres(pos, [[start["lon"], start["lat"]]]) >= MOVED_M:
            seen["moved"] = True
        there, stopped = self._whereabouts(key, b["incident"], pos)
        if over or there or stopped and seen.get("moved"):
            self._behind_end(key)
            return {**out, "share": False, "reason": "not_on_call"}
        if seen != b["seen"]:
            self._write(("UPDATE responder_behind SET seen = ? WHERE person = ? AND device = ?", (json.dumps(seen), *key)))
        return {**out, "kept": True}

    def _behind_people(self, now: float, known: dict, ours: list) -> list[dict]:
        with self._mem:
            held = list(self._behind_here.items())
        out = []
        for key, (pos, _) in held:
            b = self._behind(key)
            if b is None or key[0] not in known or now - pos["at"] > mapview.POSITION_MAX_AGE_S:
                continue
            away = rig._metres(pos, ours) > rig.FOLLOW_AT_M
            if away and not self._behind_shares(key):
                continue
            placed = away and key not in self._hidden
            out.append({"person": known[key[0]], "rig": {"id": str(b["unit"]["id"]), "name": b["unit"]["name"]},
                        "incident_id": str(b["incident"]), "place": b["place"], "left_behind": True,
                        "state": "on_way" if away else "at_firehouse",
                        "lat": pos["lat"] if placed else None, "lon": pos["lon"] if placed else None,
                        "at": pos["at"] if placed else None, "stale": placed and mapview.stale_position(pos, now)})
        return out

    # -- how one phone stands --------------------------------------------------------------------------------------

    def _over(self, person: str, mark: dict) -> bool:
        """Has an answer since this mark was made ended what it stands for (not coming, to the scene, another rig)?
        Read from the history, so that one taken back and given again between two looks is still an end. "arrived" never
        is: the one in the rig says it on scene."""
        unit, ours = str(mark["unit"]), self._family(mark["call"]) | self._family(mark["pick"])
        for thing, text in self.responders._rows(
                "SELECT thing, body FROM responder_changes WHERE person = ? AND applied = 1 AND received_at > ? "
                "AND thing LIKE 'call:%'", (person, mark.get("moved_at", mark["at"]))):
            body = _doc(text) or {}
            status, picked = body.get("status"), str((body.get("rig") or {}).get("id") or "")
            here = int(thing[5:]) in ours
            if status == "responding" and picked and picked != unit:
                return True
            if here and (status == "not_coming" or status == "responding"
                         and (body.get("to") != "station" and not (self.following and body.get("to") == "scene")
                              or picked != unit)):
                return True
        return False

    def _stand(self, person: str, device: str) -> Stand | None:
        """None: nothing of this phone's is shared and nothing is asked of it."""
        key, now = (person, device), self.cad.clock()
        if not self.rigs.enabled() or self._behind(key):         # (left behind: nothing of theirs stands for that rig)
            return None
        consent = self._consent(key)
        if consent is None or consent[0] != "on" or not self._asked(person) \
                or not (self.wording(*key) >= NEW_WORDING or self._located(person)):
            return None                                     # (a yes their wording doesn't cover is used for nothing)
        mark = self._mark(key)
        if mark and (mark["at"] < self.rigs._taps().get(rig.SWITCHED, 0.0) or self._over(person, mark)):
            mark = None
        pick = self.picks().get(person)
        if pick and pick["device"] != device:
            pick = None
        if mark and "ended" in mark:        # over: only an answer given since, or one about another call, starts again
            if pick is None or (pick["rig"] == str(mark["unit"]) and pick["acted_at"] <= mark["ended"]
                                and self._same_call(mark, pick["incident"])):
                return None
            mark = None
        if mark and mark.get("rode"):
            # (a no was for its own call: the same rig picked for another one starts over)
            other = pick and pick["acted_at"] > mark["picked"] and (
                pick["rig"] != str(mark["unit"]) or not self._same_call(mark, pick["incident"])
                and self._said_no(person, mark["unit"], mark["call"]))
            if not other:
                return self._ridden(key, mark, now)
        if pick is None:
            return None
        unit = self._unit(pick["rig"])
        if unit is None or self._shut(key, unit["id"], pick["incident"], pick["acted_at"], pick.get("bare", False)):
            return None
        if pick["to"] == "scene":
            return self._direct(key, unit, pick, mark, now)
        if mark and (mark.get("rode") or mark["unit"] != unit["id"] or not self._same_call(mark, pick["incident"])):
            mark = None
        place, house = self._house(pick["place"], unit)
        picked = mark["picked"] if mark else pick["acted_at"]
        age = now - picked
        phase = ("left" if mark.get("gone") else "at_firehouse") if mark else \
            ("at_firehouse" if pick["status"] == "arrived" else "on_way")
        ask = False
        if phase == "left":
            a = self._assignment(unit["id"])
            waiting = ("left" in mark and now - mark["left"] <= rig.FOLLOW_WENT_OUT_S and a is not None
                       and a["out"] is None)
            ask = not waiting and not self.following     # (#1401: only when phone and rig are apart)
            if self.signs:
                ask = self.asking(mark)
        share, reason = True, "on_call"
        if self._said_no(person, unit["id"], pick["incident"]):
            share, reason, ask = False, "not_in_rig", False
        elif house is None:
            return None
        elif age > rig.FOLLOW_PICK_S or (phase == "on_way" and age > rig.FOLLOW_ON_WAY_S) \
                or (ask and "asked" in mark and now - mark["asked"] > rig.FOLLOW_ASK_S):
            return None
        return Stand(person, unit, pick["incident"], place, house, mark, picked, share, reason, phase, ask)

    def _direct(self, key, unit: dict, pick: dict, mark: dict | None, now: float) -> Stand:
        """"Responding with the rig", not yet settled: by the first place, then by the rig's radio (#1656). No phase:
        there is nothing to say of this phone yet."""
        incident, share, reason = pick["incident"], True, "on_call"
        if mark and not (mark.get("refused") and mark["picked"] == pick["acted_at"]):
            mark = None
        if self._said_no(key[0], unit["id"], incident):
            share, reason = False, "not_in_rig"
        elif mark:
            share, reason = False, mark["refused"]
        elif self.apart(key, unit["id"], pick["acted_at"]):     # moved by the pair, but this phone isn't its (#1482)
            share, reason = False, "not_at_station"
        elif self.waiting(key, unit["id"], pick["acted_at"]) and self.moved_on(incident, unit["id"], pick["acted_at"]):
            share, reason = False, "not_on_call"
        elif self.waiting(key, unit["id"], pick["acted_at"]):
            if now - pick["acted_at"] > rig.FOLLOW_PICK_S:     # the radio still counts; the places are no longer asked
                share, reason = False, "not_on_call"
        elif now - pick["acted_at"] > rig.FOLLOW_ANSWER_S:
            share, reason = False, "no_place"
        return Stand(key[0], unit, incident, None, None, mark, pick["acted_at"], share, reason, "", False, True)

    # -- the tap and the radio (#1656) -----------------------------------------------------------------------------

    def waiting(self, key, unit_id: int, tapped: float) -> bool:
        """Was this phone's first place after that tap near enough, with the rig's radio still waited for?"""
        return self._one("SELECT 1 FROM responder_follow_pair WHERE person = ? AND device = ? AND unit = ? AND tap = ? "
                         "AND done = 0",
                         (*key, str(unit_id), tapped)) is not None

    def wait(self, key, unit_id: int, tapped: float) -> None:
        if self._pair_of(key, unit_id, tapped) is None:           # one already settled for this tap stays so
            self._write(("INSERT OR REPLACE INTO responder_follow_pair (person, device, unit, tap) VALUES (?, ?, ?, ?)",
                         (*key, str(unit_id), tapped)))

    def _pair_of(self, key, unit_id: int, tapped: float):
        """(done, apart) of this tap's pair; None: none."""
        return self._one("SELECT done, apart FROM responder_follow_pair WHERE person = ? AND device = ? AND unit = ? "
                         "AND tap = ?", (*key, str(unit_id), tapped))

    def apart(self, key, unit_id: int, tapped: float) -> bool:
        """Did the pair move the rig without this phone being its?"""
        row = self._pair_of(key, unit_id, tapped)
        return bool(row and row[1])

    def set_apart(self, key, tapped: float) -> None:
        self._write(("UPDATE responder_follow_pair SET apart = 1 WHERE person = ? AND device = ? AND tap = ?",
                     (*key, tapped)))

    # -- was the phone at the rig's firehouse for this call --------------------------------------------------------

    def _houses(self, unit: dict) -> list:
        return [f["ll"] for f in self.cad.firehouses if not unit.get("station") or f["name"] == unit["station"]]

    def sighted(self, key, unit: dict, pos: dict) -> None:
        """Keeps when this phone was last at that rig's own firehouse, by #1482's proofs: one good place there (the
        last known one too), or automatic duty having them there."""
        try:
            houses, at = self._houses(unit), pos["at"]
            if not self.following or not houses:
                return
            if not (rig._metres(pos, houses) <= rig.FOLLOW_AT_M and pos.get("accuracy", 0.0) <= rig.GOOD_M) \
                    and not self.duty_at(key[0], houses, pos):
                return
            row = self._one("SELECT at FROM responder_follow_there WHERE person = ? AND device = ? AND unit = ?",
                            (*key, str(unit["id"])))
            if row is not None and 0 <= at - row[0] < SIGHTING_EVERY_S or row is not None and at < row[0] \
                    or not self.responders.mdb.may_write():
                return
            self._write(("DELETE FROM responder_follow_there WHERE at < ?", (self.cad.clock() - SIGHTING_KEEP_S,)),
                        ("INSERT OR REPLACE INTO responder_follow_there (person, device, unit, at) VALUES (?, ?, ?, ?)",
                         (*key, str(unit["id"]), at)))
        except Exception as e:  # noqa: BLE001 - never costs the phone its answer
            self.cad.log(f"rig sighting: {type(e).__name__}")

    def was_there(self, key, unit_id: int, incident: int) -> bool:
        """Seen at that rig's firehouse since the call came in, or shortly before it."""
        row = self._one("SELECT at FROM responder_follow_there WHERE person = ? AND device = ? AND unit = ?",
                        (*key, str(unit_id)))
        return row is not None and row[0] >= self._came_in(incident) - rig.FOLLOW_BEFORE_S

    def _came_in(self, incident: int) -> float:
        return min(self.cad.store.incident(c)["created_at"] for c in self._family(incident))

    def waits(self, key, unit_id: int, incident: int, tapped: float) -> bool:
        """Is the rig's radio all that is missing for this tap to move the rig (`my_rig.waits`)?"""
        row = self._pair_of(key, unit_id, tapped)
        if row is None or row[0] or self.moved_on(incident, unit_id, tapped) \
                or self.heard(incident, self._unit(str(unit_id))["name"], tapped) is not None:
            return False
        unit, cards = self._unit(str(unit_id)), self._family(incident)
        elsewhere = self.cad.store.one(
            f"SELECT 1 AS x FROM assignments a WHERE a.unit_id = ? AND a.cleared_at IS NULL AND NOT {assumed('a')} "
            f"AND a.incident_id NOT IN ({','.join('?' * len(cards))})", (unit_id, *cards))
        return self.cad.lists.role(unit["status"]) != "oos" and elsewhere is None \
            and not self._said_no(key[0], unit_id, incident)

    def paired(self, key, tapped: float) -> None:
        """The radio was heard and the phone is in: not looked at again, so that what ends it afterwards stands."""
        self._write(("UPDATE responder_follow_pair SET done = 1 WHERE person = ? AND device = ? AND tap = ?",
                     (*key, tapped)))

    def heard(self, incident: int, unit: str, tapped: float) -> float | None:
        """The rig's transmission that makes a tap count (KeyUps.for_tap). The call came in with its earliest card."""
        try:
            return self.radio.for_tap(self._came_in(incident), unit, tapped)
        except Exception as e:  # noqa: BLE001
            self._warn(e)
            return None

    def moved_on(self, incident: int, unit_id: int, tapped: float) -> bool:
        """Has the rig been on another call since the tap (put on it since, or cleared from it since; one only assumed or
        only the app's doesn't count)? A tap still waiting for the radio is dead then: a later key-up is not about its
        call."""
        cards = self._family(incident)
        return self.cad.store.one(
            f"SELECT 1 AS x FROM assignments a WHERE a.unit_id = ? AND a.incident_id NOT IN "
            f"({','.join('?' * len(cards))}) AND (a.assigned_at >= ? OR a.cleared_at > ?) AND NOT {assumed('a')} "
            f"AND NOT {app_only('a')} LIMIT 1", (unit_id, *cards, tapped, tapped)) is not None

    def radio_for(self, incident: int, unit_id: int, unit: str, tapped: float) -> float | None:
        """heard(), for a tap still waiting: None once the rig has moved on."""
        return None if self.moved_on(incident, unit_id, tapped) else self.heard(incident, unit, tapped)

    def tied_waiting(self, unit: str) -> dict | None:
        """A tied person's near "with the rig" still waiting for the radio: their phone goes on sharing."""
        pick = self.tied_pick(unit)
        if not pick or self.cad.clock() - pick["acted_at"] > rig.FOLLOW_PICK_S:
            return None
        key = (pick["person"], pick["device"])
        if self.moved_on(pick["incident"], pick["unit_id"], pick["acted_at"]):
            return None
        return pick if self.waiting(key, pick["unit_id"], pick["acted_at"]) else None

    def tied_waits(self, person: str, device: str, unit: str) -> bool:
        pick = self.tied_pick(unit)
        return bool(pick and pick["person"] == person and pick["device"] == device
                    and self.waits((person, device), pick["unit_id"], pick["incident"], pick["acted_at"]))

    def _paired(self, only: tuple | None = None) -> None:
        """The radio has been heard since a phone began to wait: in the rig now, with or without another place."""
        picks = self.picks()
        for person, device, unit, tapped in self.responders._rows(
                "SELECT person, device, unit, tap FROM responder_follow_pair WHERE done = 0"):
            key = (person, device)
            if only and key != only:
                continue
            pick = picks.get(person)
            if pick is None or pick["acted_at"] != tapped:               # that answer no longer stands
                self._write(("DELETE FROM responder_follow_pair WHERE person = ? AND device = ?", key))
                continue
            tie, u = self._tie(person), self._unit(unit)
            if u is None:
                continue
            if tie and tie[0] == u["name"]:
                row = self.rigs._row(self._email(person))
                mine = self.tied_pick(u["name"])
                if row and mine and mine["person"] == person and tie[1] == device and not tie[2] \
                        and not self.rigs._counting(u["name"], self._email(person), device):
                    self.rigs.rig_in(row, device, mine)
                continue
            st = self._stand(person, device)
            if st and st.direct and st.mark is None and st.since_pick == tapped and st.reason != "not_in_rig":
                self._get_in(key, st, None, self.cad.clock())

    def near(self, pos: dict, incident: int) -> bool:
        """Within FOLLOW_NEAR_M of the call, or of our district (our firehouses where none is drawn)."""
        houses = [f["ll"] for f in self.cad.firehouses]
        r = self.cad.store.one("SELECT lat, lon FROM incidents WHERE id = ?", (incident,))
        if r and r["lat"] is not None and r["lon"] is not None \
                and rig._metres(pos, [[r["lon"], r["lat"]]]) <= rig.FOLLOW_NEAR_M:
            return True
        shapes = self.district()
        home = area_circles.around(shapes, *houses[0]) if shapes and houses else None
        if home is None:
            return bool(houses) and rig._metres(pos, houses) <= rig.FOLLOW_NEAR_M
        return area_circles.contains(home, pos["lon"], pos["lat"]) or _to_edge(pos, home) <= rig.FOLLOW_NEAR_M

    def _ridden(self, key, mark: dict, now: float) -> Stand | None:
        """A phone that has been the rig: the rig's own ends, a changed answer and "not in the rig" end it."""
        person = key[0]
        if self.responders.calls.state(mark["pick"]) is None:
            return None
        row = self.responders.standing(mark["pick"]).get(person)
        body = row["body"] if row else {}
        status = body.get("status")
        if not mark.get("followed") and status != "arrived" and (       # (one taken along may have their own answer)
                status != "responding" or str((body.get("rig") or {}).get("id")) != str(mark["unit"])):
            return None
        unit = self._unit(str(mark["unit"]))
        if unit is None:
            return None
        place, house = self._house(body.get("place"), unit)
        in_rig = mark.get("in_rig") is True
        ask = not in_rig
        phase = "in_rig" if in_rig else "left"
        share = self._unit_share(unit)
        ok = mark.get("ok", [])
        if not share.on:
            back = f"quarters:{unit.get('status_at')}"
            if mark.get("fed"):
                if unit["status"] != self.cad.eta.quarters_status or back in ok or not self._far(key, house):
                    return None
                phase, ask = "left", True              # it says it is in quarters, and the phone isn't
            # ("with the rig": from when the radio let it count, which may be long after the tap, #1656)
            elif now - (mark.get("since", mark["picked"]) if mark.get("direct") else mark["picked"]) > rig.FOLLOW_PICK_S:
                return None
        a = self._assignment(unit["id"])
        if (not self.following and in_rig and share.on and a and self._open(unit["id"]) and a["incident_id"] not in self._family(mark["call"])
                and f"call:{a['incident_id']}" not in ok):
            phase, ask = "left", True
        if phase == "left" and "asked" in mark and now - mark["asked"] > rig.FOLLOW_ASK_S:
            return None
        share_on, reason = True, "returning" if share.reason == "returning" else "on_call"
        if self._said_no(person, unit["id"], mark["call"]):
            share_on, reason, ask = False, "not_in_rig", False
        return Stand(person, unit, mark["call"], place, house, mark, mark["picked"], share_on, reason, phase, ask)

    def _open(self, unit_id: int) -> bool:
        return self.cad.store.one(
            f"SELECT 1 AS x FROM assignments a WHERE a.unit_id = ? AND a.cleared_at IS NULL AND NOT {assumed('a')}",
            (unit_id,)) is not None

    # -- a tied person on their way, in their own car -------------------------------------------------------------

    def _own_unit(self, person: str) -> dict | None:
        """The rig this person is tied to; None for a chief's car (chiefcars.py's) and for anybody tied to none."""
        email = self._email(person)
        name = self.rigs.unit_of(email) if email else None
        u = self.rigs._board(self.cad.clock())[0].get(name) if name else None
        return None if u is None or u["kind"] == "chief" else u

    def _own_mark(self, key) -> dict | None:
        row = self._one("SELECT doc FROM responder_follow_own WHERE person = ? AND device = ?", key)
        return _doc(row[0]) if row else None

    def _own_save(self, key, mark: dict) -> None:
        self._write(("INSERT OR REPLACE INTO responder_follow_own (person, device, doc) VALUES (?, ?, ?)",
                     (*key, json.dumps(mark))))

    def _own_consent(self, key, unit: dict) -> tuple | None:
        """(sharing, acted_at) of a tied person's own yes or no, said for this tie; None: not asked since."""
        row = self._one("SELECT sharing, acted_at FROM responder_own_sharing WHERE person = ? AND device = ? AND unit = ?",
                        (*key, unit["name"]))
        return None if row is None else (row[0], row[1])

    def _own_since(self, person: str, answer: dict) -> float:
        """When they said "to the station": 45 minutes are from that, not from arriving."""
        row = None
        if answer["status"] == "arrived":
            row = self._one("SELECT acted_at FROM responder_changes WHERE person = ? AND thing = ? AND applied = 1 AND "
                            "json_extract(body, '$.status') = 'responding' ORDER BY id DESC LIMIT 1",
                            (person, f"call:{answer['incident']}"))
        return row[0] if row else answer["acted_at"]

    def _own(self, person: str, device: str) -> Own | None:
        """Is this phone's person to be shown in their own car, and where are they up to? Reads only."""
        key, now = (person, device), self.cad.clock()
        answer = self._stations().get(person)
        if answer is not None and self._picks[3].get(person, 0.0) > answer["acted_at"]:
            return None                             # (a newer "not coming" brings no older answer back)
        if answer is None or answer["device"] != device or now - answer["acted_at"] > 2 * rig.FOLLOW_PICK_S \
                or not self.rigs.enabled():
            return None
        unit = self._own_unit(person)
        if (unit is None or self.rigs.phone_of(unit["name"]) != device or answer["rig"] not in ("", str(unit["id"]))
                or self.cad.lists.role(unit["status"]) == "oos"):
            return None
        consent = self._own_consent(key, unit)
        if consent is None or consent[0] != "on":
            return None
        if self._shut(key, unit["id"], answer["incident"], answer["acted_at"], not answer["rig"]):
            return None
        since = self._own_since(person, answer)
        if now - since > rig.FOLLOW_ON_WAY_S or self.not_in(person, unit["id"], answer["incident"]):
            return None
        place, house = self._house(answer["place"], unit)
        if house is None:
            return None
        mark = self._own_mark(key)
        if mark and mark.get("since") != since:
            mark = None
        if mark and (mark.get("over") or self.rigs._taps().get(person, 0.0) > mark["at"]):
            return None                            # in the rig: "I'm in the rig" said after the firehouse
        if self.rigs._counting(unit["name"], self._email(person), device):
            return None
        phase = ("left" if mark.get("gone") else "at_firehouse") if mark else \
            ("at_firehouse" if answer["status"] == "arrived" else "on_way")
        return Own(unit, answer["incident"], place, house, since, mark, phase)

    def own_car(self, person: str, device: str) -> dict | None:
        """For `my_rig`: the person is shown (`own_car` on_way or at_firehouse) or has left the firehouse (neither said,
        and the phone goes on sending: 6.1's rules may yet make it the rig). None: as 6.1 alone."""
        st = self._own(person, device)
        if st is None:
            return None
        return {"incident_id": str(st.incident), **({} if st.phase == "left" else
                                                    {"own_car": st.phase, "place": st.place})}

    def own_take(self, person: str, device: str, fix: dict) -> dict | None:
        """One fix of a tied phone, after 6.1 has had it. Returns own_car()."""
        key = (person, device)
        with self._lock:
            st = self._own(person, device)
            if st is None:
                self._own_end(key)
                return None
            now = self.cad.clock()
            try:
                pos = self.rigs._clean(fix, st.unit["name"], now)
                not_before = max(st.since, self._own_consent(key, st.unit)[1],
                                 self.rigs._taps().get(rig.SWITCHED, 0.0)) + rig.EARLY_SLACK_S
                if pos["at"] < not_before:
                    raise rig.FixRefused("too_old", "taken before this sharing began")
                self._hold(self._own_here, ("own", *key), key, pos, now)
            except rig.FixRefused:
                return self.own_car(person, device)
            if st.phase != "left":
                self._whereabouts(key, st.incident, pos)
            else:
                self._hidden.discard(key)
            mark = st.mark
            if mark is None:
                if self._own_runs.seen(key, key, pos, not_before, [st.house]) is not None:
                    self._own_save(key, {"since": st.since, "at": now})
            else:
                new, away = self._own_runs.step(key, key, pos, not_before, [st.house], mark)
                if away:
                    new = {**new, "gone": True}
                elif rig._metres(pos, [st.house]) <= rig.FOLLOW_AT_M:
                    new = {k: v for k, v in new.items() if k != "gone"}
                if new != mark:
                    self._own_save(key, new)
            return self.own_car(person, device)

    def _own_end(self, key) -> None:
        """Not shown now. One who got into the rig stays off the list for that answer, also once the rig's share ends."""
        self._own_drop(lambda who: who == key)
        answer, mark = self._stations().get(key[0]), self._own_mark(key)
        unit = self._own_unit(key[0]) if answer and answer["device"] == key[1] else None
        if unit is None or self._own_consent(key, unit) is None:
            return
        since = self._own_since(key[0], answer)
        if mark and mark.get("since") != since:
            mark = None
        if mark and mark.get("over"):
            return
        if (self.rigs._counting(unit["name"], self._email(key[0]), key[1])
                or mark and self.rigs._taps().get(key[0], 0.0) > mark["at"]):
            self._own_save(key, {"since": since, "at": self.cad.clock(), "over": True})

    def _own_drop(self, whose) -> None:
        with self._mem:
            for key in [k for k in self._own_here if whose(k)]:
                del self._own_here[key]
                self._jump.pop(("own", *key), None)
        self._own_runs.drop(whose)

    def _own_current(self):
        """[(key, fix, Own)] of the tied phones whose place is still held."""
        now = self.cad.clock()
        with self._mem:
            held = list(self._own_here.items())
        out = []
        for key, value in held:
            st = self._own(*key) if now - value[0]["at"] <= mapview.POSITION_MAX_AGE_S else None
            if st is None:
                with self._mem:
                    if self._own_here.get(key) is value:
                        del self._own_here[key]
                continue
            out.append((key, value[0], st))
        return out

    # -- what the app asks ----------------------------------------------------------------------------------------

    def _own_asked(self, person: str, device: str) -> bool:
        """A person tied to a rig is asked on its chosen phone alone."""
        unit = self._own_unit(person)
        return unit is not None and self.rigs.phone_of(unit["name"]) == device

    def sharing_is_own_car(self, person: str, device: str) -> bool:
        """Is this phone's `rig_sharing` about their own car alone (a tied person's chosen phone): the app must not
        take their no for the rig."""
        return self._own_asked(person, device)

    def sharing_of(self, person: str, device: str) -> str | None:
        unit = self._own_unit(person)
        if unit is not None:                        # tied to a rig: their yes about their own car, on its phone
            if self.rigs.phone_of(unit["name"]) != device:
                return None
            consent = self._own_consent((person, device), unit)
        elif not self._asked(person):
            return None
        else:
            consent = self._consent((person, device))
        return "unasked" if consent is None else consent[0]

    def _located(self, person: str) -> bool:
        """Was this person asked for their location before everybody was (CadRigs.located)? An older app may ask them,
        and their yes to the first wording counts."""
        if self.car_tie(person) or self._own_unit(person) is not None:
            return True
        return self.responders.rigs is not None and self.responders.rigs.located(person)

    def _answered(self, person: str, device: str) -> tuple | None:
        """(sharing, acted_at) of this phone's standing yes or no: a tied person's own, on its chosen phone."""
        unit = self._own_unit(person)
        if unit is not None and self.rigs.phone_of(unit["name"]) == device:
            return self._own_consent((person, device), unit)
        return self._consent((person, device))

    def sharing_fields(self, person: str, device: str) -> dict:
        """The snapshot's `rig_sharing`, which every app reads, and `sharing_wording`, which only one that knows the new
        wording does. An older app is never given a question to put to somebody who wasn't asked before."""
        said = self.sharing_of(person, device)
        if said is None:
            return {}
        row = self._one("SELECT version, acted_at FROM responder_share_wording WHERE person = ? AND device = ?",
                        (person, device))
        answer = None if said == "unasked" else self._answered(person, device)
        has = 0 if answer is None else (row[0] if row and row[1] == answer[1] else 1)
        located = self._located(person)
        out = {}
        if located or (said == "on" and has >= NEW_WORDING):
            out["rig_sharing"] = said
        if said == "off":
            has = NEW_WORDING                   # (a no, to whichever wording, is not asked again)
        if not located or said == "unasked" or (said == "on" and has < NEW_WORDING):
            out["sharing_wording"] = {"asks": NEW_WORDING, "has": has}
        return out

    def wording(self, person: str, device: str) -> int:
        """The wording this phone's standing yes was to: 1, the first; NEW_WORDING also shows them after their rig has
        left."""
        row = self._one("SELECT version, acted_at FROM responder_share_wording WHERE person = ? AND device = ?",
                        (person, device))
        yes = self._answered(person, device)
        return row[0] if row and yes and yes[0] == "on" and yes[1] == row[1] else 1

    def _said_to(self, person: str, device: str, on: bool, version: int) -> None:
        """After a yes or no is written: keeps the wording it was said to, and tells whoever keeps routes and crew lists
        (cad.trips, where there is one): they keep nothing until the yes is to the new wording."""
        said = self._answered(person, device)
        put = ("INSERT OR REPLACE INTO responder_share_wording (person, device, version, acted_at) VALUES (?, ?, ?, ?)",
               (person, device, version, said[1] if said else 0.0))
        kept = [put] if said and said[0] == ("on" if on else "off") else []
        if not on:                                          # (a no takes every phone's yes back)
            self._write(("DELETE FROM responder_share_wording WHERE person = ?", (person,)), *kept)
        elif kept:
            self._write(*kept)
        trips = getattr(self.cad, "trips", None)
        if trips is None:
            return
        try:                        # (their own constant: 1 is the wording that lets main's trips keep)
            trips.consent(person, device, 1 if on and version >= NEW_WORDING else 0)
        except Exception as e:  # noqa: BLE001 - never costs the person their yes or no
            self._warn(e)

    def consent(self, person: str, device: str, on: bool, version: int = 1) -> None:
        with self._lock:
            self._consent_write(person, device, on)
            self._said_to(person, device, on, version)

    def _consent_write(self, person: str, device: str, on: bool) -> None:
        now = self.cad.clock()
        put = ("INSERT OR REPLACE INTO responder_rig_sharing (person, device, sharing, acted_at) "
               "VALUES (?, ?, ?, ?)")
        unit = self._own_unit(person)
        own = unit is not None and self.rigs.phone_of(unit["name"]) == device
        put_own = ("INSERT OR REPLACE INTO responder_own_sharing (person, device, unit, sharing, acted_at) "
                   "VALUES (?, ?, ?, ?, ?)")
        if on:
            if own:
                if (self._own_consent((person, device), unit) or ("off",))[0] != "on":
                    self._write((put_own, (person, device, unit["name"], "on", now)))
            elif unit is None and self._asked(person) and (self._consent((person, device)) or ("off",))[0] != "on":
                self._write((put, (person, device, "on", now)))
                self._cars_changed()
            return
        self._write(("UPDATE responder_own_sharing SET sharing = 'off', acted_at = ? WHERE person = ?", (now, person)),
                    *([(put_own, (person, device, unit["name"], "off", now))] if own else []),
                    (put, (person, device, "off", now)),
                    ("UPDATE responder_rig_sharing SET sharing = 'off', acted_at = ? WHERE person = ?", (now, person)),
                    ("DELETE FROM responder_follow WHERE person = ?", (person,)),
                    ("DELETE FROM responder_behind WHERE person = ? AND state = 'behind'", (person,)))   # (over for good)
        self._own_drop(lambda who: who[0] == person)
        if self._own_unit(person) is None:     # (a tied person's no is about their own car, never the rig)
            self._drop(lambda who: who[0] == person)
        self._cars_changed()

    def _cars_changed(self) -> None:
        if self.cars is not None:
            self.cars.refresh()

    def my_rig(self, person: str, device: str) -> dict | None:
        if b := self._behind((person, device)):
            return {"unit_id": str(b["unit"]["id"]), "name": b["unit"]["name"], "this_phone": True, "by": "choice",
                    "share": self._behind_shares((person, device)), "reason": "on_call", "left_behind": True,
                    **({"place": b["place"]} if b["place"] else {}), "incident_id": str(b["incident"])}
        st = self._stand(person, device)
        if st is None:
            return None
        waits = st.direct and self.waits((person, device), st.unit["id"], st.incident, st.since_pick)
        return {**({"waits": "radio"} if waits else {}),
                "unit_id": str(st.unit["id"]), "name": st.unit["name"], "share": st.share, "this_phone": True,
                "reason": self._reason(st, (person, device)), "by": "choice", **({"phase": st.phase} if st.phase else {}),
                **({"ask": True} if st.ask or st.phase == "in_rig" and self._clashing(st.unit["name"]) else {}),
                **({"place": st.place} if st.place else {}), "incident_id": str(st.incident),
                **({"yes_kept": True} if self._yes_waits(st) else {})}

    def _yes_stands(self, unit_id: int, went: float) -> bool:
        """Is a "yes" given at `went` still waiting for the rig to respond (`rig_signs`)?"""
        a = self._assignment(unit_id)
        return a is not None and a["out"] is None and self.cad.clock() - went <= rig.FOLLOW_ASK_S

    def _yes_waits(self, st: Stand) -> bool:
        mark = st.mark
        return bool(self.signs and st.share and mark and mark.get("waits") and self._yes_stands(st.unit["id"], mark["went"]))

    def tied_state(self, unit: str, email: str, device: str) -> dict:
        """{phase?, yes_kept?} of a tied person's chosen phone while its unit shares (`rig_signs`), as a picked rig's:
        read from the marks the rule keeps (cad/rigs.py). {}: not known, so nothing is said."""
        rigs = self.rigs
        if not self.signs or not rigs.enabled() or rigs._is_car(unit) or rigs.phone_of(unit) != device \
                or not rigs.sharing(unit).on:
            return {}
        u = next((x for x in self.cad.store.units() if x["name"] == unit), None)
        row = rigs._row(email)
        if u is None or row is None:
            return {}
        mark, a = rigs._mark(unit, row["id"], device), self._assignment(u["id"])
        if mark and not mark.get("counts") and a and mark.get("call") != a["assigned_at"]:
            mark = None                                  # another call before it ever counted
        pick = self.tied_station(unit)
        if mark is None:
            if pick is None:
                return {}
            early = rigs._early.get(unit)                # at the firehouse before the rig was on the call
            there = early and early[:2] == (row["email"], device) and early[3] == pick["acted_at"]
            row_ = self.responders.standing(pick["incident"]).get(pick["person"])
            arrived = bool(row_) and row_["body"]["status"] == "arrived"
            return {"phase": "at_firehouse" if there or arrived else "on_way"}
        if mark.get("counts"):
            return {"phase": "in_rig"}
        kept = {"yes_kept": True} if mark.get("kept") and self._yes_stands(u["id"], mark["went"]) else {}
        if mark.get("disputed") or mark.get("gone") or "left" in mark or "away_at" in mark:
            return {"phase": "left", **kept}
        return {"phase": "at_firehouse", **kept} if "seen" in mark else {}

    def _reason(self, st: Stand, key) -> str:
        if st.share and st.phase == "in_rig":
            holder = self._holders().get(st.unit["name"])
            if holder is not None and holder != key:
                return "standby"
        return st.reason

    # -- fixes in -------------------------------------------------------------------------------------------------

    def take(self, person: str, device: str, fix: dict) -> dict:
        """One fix {lat, lon, at, heading?, speed?, accuracy?}. kept False with share True: not taken, go on."""
        key = (person, device)
        with self._lock:
            self.responders._leader()
            self.follow_rigs(key)
            if b := self._behind(key):
                try:
                    return self._behind_take(key, b, fix)
                except rig.FixRefused:
                    return {"share": True, "unit": b["unit"]["name"], "kept": False, "reason": "on_call"}
            st = self._stand(person, device)
            if st is None or not st.share:
                self._drop(lambda who: who == key)
                if st is None:
                    self._end(key)
                return {"share": False, "unit": st.unit["name"] if st else None, "kept": False,
                        "reason": st.reason if st else "not_tied"}
            try:
                return self._take(key, st, fix)
            except rig.FixRefused:
                return {"share": True, "unit": st.unit["name"], "kept": False, "reason": st.reason,
                        **({"yes_kept": True} if self._yes_waits(st) else {}), **({"phase": st.phase} if st.phase else {}),
                        "ask": st.ask}

    def _take(self, key, st: Stand, fix: dict) -> dict:
        person, device = key
        now, name = self.cad.clock(), st.unit["name"]
        pos = self.rigs._clean(fix, name, now)
        if pos["at"] >= self._consent(key)[1]:
            self.sighted(key, st.unit, pos)
        not_before = max(st.since_pick, self._consent(key)[1],
                         self.rigs._taps().get(rig.SWITCHED, 0.0)) + rig.EARLY_SLACK_S
        if pos["at"] < not_before:
            self.proof(key, st, pos)
            raise rig.FixRefused("too_old", "taken before this sharing began")
        self._hold(self._here, key, key, pos, now)
        self._advance(key, st, pos, not_before)
        st = self._stand(person, device)
        if st is not None and self._before_rig(st):
            self._whereabouts(key, st.incident, pos)        # (hides their place; it ends nothing)
        else:
            self._hidden.discard(key)
        if st is not None and self._left_behind(key, st, pos, now):
            self._go_behind(key, st, pos, now)
            return {"share": self._behind_shares(key), "unit": name, "kept": False, "reason": "on_call"}
        if st is None:
            self._drop(lambda who: who == key)
            self._end(key)
            return {"share": False, "unit": name, "kept": True, "reason": "not_on_call"}
        if st.ask and st.mark is not None and "asked" not in st.mark:
            self._save(key, {**st.mark, "asked": now})
        return {"share": st.share, "unit": st.unit["name"], "kept": True, "reason": self._reason(st, key),
                **({"yes_kept": True} if self._yes_waits(st) else {}), **({"phase": st.phase} if st.phase else {}),
                "ask": st.ask or (st.phase == "in_rig" and self._clashing(st.unit["name"]))}

    def _hold(self, places: dict, jump, key, pos: dict, now: float) -> None:
        """6.1's rules for a phone's next fix; FixRefused, or it is the newest held."""
        with self._mem:
            held = places.get(key)
            if held and 0 <= now - held[1] < rig.MIN_ARRIVAL_S:
                raise rig.FixRefused("too_often", f"at most one fix every {rig.MIN_ARRIVAL_S:g} s")
            prior = held[0] if held and now - held[0]["at"] <= mapview.POSITION_MAX_AGE_S else None
            if prior and pos["at"] <= prior["at"]:
                raise rig.FixRefused("too_old", "older than the fix already here")
            if prior and rig._jumped(prior, pos):
                seen = self._jump.get(jump)
                if seen is None or pos["at"] <= seen["at"] or rig._jumped(seen, pos):
                    self._jump[jump] = pos
                    raise rig.FixRefused("bad_fix", "too far from the last fix for the time between them")
            self._jump.pop(jump, None)
            places[key] = (pos, now)

    # -- the signs (#1482) ----------------------------------------------------------------------------------------

    def tied_station(self, unit: str) -> dict | None:
        """A tied person's standing "to the station", for their own rig or none named, from its chosen phone
        (`rig_signs`). Automatic answers are not among them (picks). An answer from a lock screen can't be told from one
        in the app: nothing is read until the app is open."""
        if not self.signs or not self.rigs.enabled():
            return None
        now = self.cad.clock()
        self.picks()
        for person, pick in self._picks[2].items():
            # no rig named (the first tap, "Close", a tile): a tied person's is their own (6.2). Never a chief's car
            rig_id = pick["rig"] or str((self._own_unit(person) or {}).get("id") or "")
            u = self._unit(rig_id)
            if u is None or u["name"] != unit:
                continue
            on = self.rigs.on_call(unit)
            if on and int(on) not in self._family(pick["incident"]):
                # their answer for the call the rig is on comes before a newer one to another call
                mine = self._station_for(person, int(on), rig_id)
                if mine and (pick["to"] == "station" or mine["rig"]):    # (a later "to the scene": only a rig they named)
                    pick = mine
                elif not pick["rig"]:
                    continue
            if pick["to"] != "station" or not pick["rig"] and now - pick["acted_at"] > rig.FOLLOW_PICK_S:
                continue
            if self.rigs.unit_of(self._email(person)) == unit and self.rigs.phone_of(unit) == pick["device"] \
                    and not self._said_no(person, u["id"], pick["incident"]) and self._drives(person, unit):
                return {**pick, "rig": rig_id, "person": person, "unit_id": u["id"]}
        return None

    def _station_for(self, person: str, incident: int, rig_id: str) -> dict | None:
        """Their standing "to the station" on this call, for that rig or none named, as picks() keeps one."""
        row = self.responders.standing(incident).get(person)
        b = row["body"] if row else {}
        rig_said = str((b.get("rig") or {}).get("id") or "")
        if (b.get("status") not in ("responding", "arrived") or b.get("to") != "station" or b.get("auto")
                or rig_said not in ("", rig_id)):
            return None
        return {"incident": incident, "acted_at": row["acted_at"], "device": row["device"], "rig": rig_said,
                "place": b.get("place"), "status": b["status"], "to": "station"}

    def duty_at(self, person: str, houses: list, pos: dict) -> bool:
        """The phone's own automatic report has them at this firehouse, and this fix is not far from it."""
        house = self.responders.house_of(person)
        ll = next((f["ll"] for f in self.cad.firehouses if (f.get("id") or f["name"]) == house), None)
        return ll is not None and ll in houses and rig._metres(pos, houses) <= rig.FOLLOW_YES_M

    def departed(self, key, mark: dict, who: tuple, runs, pos: dict, houses: list) -> dict:
        """A departure the runs can't time (nothing near for a while): the first fix away, for the radio alone. Only
        one that began near the firehouse and goes on outward: a phone found far off may be coming in."""
        away = runs.away.get(key)
        if "left" in mark or "away_at" in mark or away is None or away[:2] != who:
            return mark
        metres = rig._metres(pos, houses)
        first = runs.first_metres.get(key)
        if first is None or first[0] != away[2]:
            return mark
        if first[1] > rig.FOLLOW_YES_M or metres <= first[1]:
            return mark
        return {**mark, "away_at": away[2]}

    def by_radio(self, unit: str, mark: dict, a: dict, came: float | None) -> tuple[float | None, str]:
        """(seconds between the departure and the rig's transmission at about that moment, None: it doesn't count;
        which sign is missing)."""
        left = mark.get("left", mark.get("away_at"))
        if left is None or "seen" not in mark:
            return None, "no timed departure from the firehouse"
        if a["onscene_at"] is not None and left >= a["onscene_at"]:
            return None, "left after the rig was on scene"
        if a["enroute_at"] is not None and left - a["enroute_at"] > rig.FOLLOW_WENT_OUT_S:
            return None, "left long after the rig"
        got, near = self.radio.at_departure(a["incident_id"], a["assigned_at"], unit, left, mark.get("near"))
        # (came to the firehouse from away, after the rig had gone or keyed up: they missed it)
        if got is not None and came is not None and (came > left + got or a["enroute_at"] is not None
                                                     and came > a["enroute_at"]):
            return None, "got to the firehouse after the rig"
        return got, "no transmission at that moment" + ("" if near is None else f" (nearest {near:+.0f} s)")

    def tied_came(self, unit: str, pos: dict) -> None:
        """came() for a tied phone with its standing "to the station"."""
        try:
            pick = self.tied_station(unit)
            u = self._unit(pick["rig"]) if pick else None
            houses = [f["ll"] for f in self.cad.firehouses if u and (not u.get("station") or f["name"] == u["station"])]
            if houses:
                self.came(pick["person"], pick["unit_id"], pick["incident"], pos, houses)
        except Exception as e:  # noqa: BLE001 - never costs the phone its answer
            self.cad.log(f"rig signs: {type(e).__name__}")

    def came(self, person: str, unit: int, incident: int, pos: dict, houses: list) -> None:
        """Has this person come to the rig's firehouse from away on this call, and when (`rig_signs`)? Times alone are
        kept, saved so that a new answer or a restart loses nothing. "From away": two fixes away in a row, or one far."""
        key, metres = (person, str(unit)), rig._metres(pos, houses)
        cards, gone, at = self._came_row(person, unit, incident)
        if metres - pos.get("accuracy", 0.0) > rig.FOLLOW_AWAY_M:
            again, self._strayed[key] = key in self._strayed, True
            if gone or not (again or metres > CAME_FAR_M):
                return
            gone = 1
        else:
            self._strayed.pop(key, None)
            if not gone or metres > rig.FOLLOW_AT_M:
                return
            gone, at = 0, pos["at"]
        if not self.responders.mdb.may_write():
            return
        now = self.cad.clock()
        self._write(("DELETE FROM responder_follow_came WHERE noted < ?", (now - rig.FOLLOW_PICK_S,)),
                    ("INSERT OR REPLACE INTO responder_follow_came (person, unit, incident, gone, at, noted) "
                     "VALUES (?, ?, ?, ?, ?, ?)", (*key, min(cards), gone, at, now)))

    def _came_row(self, person: str, unit: int, incident: int) -> tuple:
        """(the call's cards, away since the last arrival, when they last came): arriving is about the firehouse, so
        what was noted for another rig kept there counts too."""
        cards = self._family(incident)
        marks = ",".join("?" * len(cards))
        rows = self.responders._rows(f"SELECT unit, gone, at FROM responder_follow_came WHERE person = ? AND incident "
                                     f"IN ({marks}) AND noted >= ? ORDER BY noted DESC",
                                     (person, *cards, self.cad.clock() - rig.FOLLOW_PICK_S))
        house = lambda u: ((self._unit(u) or {}).get("station") or None)  # noqa: E731
        mine = house(str(unit))
        here = [r for r in rows if r[0] == str(unit) or mine is None or house(r[0]) in (None, mine)]
        return (cards, here[0][1] if here else 0,
                max((r[2] for r in here if r[2] is not None), default=None))

    def signs_of(self, key, mark: dict, who: tuple, runs, pos: dict, houses: list, unit: str, a: dict,
                 whose: tuple) -> tuple:
        """(the mark, the radio's seconds) of a phone that is away. A radio log that can't be read costs this sign
        alone, never the county's rule beside it. One line in the log for a departure, hit or miss: no person, no
        place."""
        try:
            mark = self.departed(key, mark, who, runs, pos, houses)
            radio, missing = self.by_radio(unit, mark, a, self._came_row(*whose, a["incident_id"])[2])
        except Exception as e:  # noqa: BLE001
            self._warn(e)
            return mark, None
        left = mark.get("left", mark.get("away_at"))
        if left is not None and "seen" in mark and (key, left) not in self._logged:
            if radio is not None:
                self._logged.add((key, left))
                self.cad.log(f"rig signs: departure with a transmission {radio:+.0f} s")
            elif self.cad.clock() - left >= ASK_WAIT_S:
                self._logged.add((key, left))
                self.cad.log(f"rig signs: departure without the rig: {missing}")
        return mark, radio

    def _warn(self, e: Exception) -> None:
        if not self._warned:
            self._warned = True
            self.cad.log(f"rig signs: the radio log can't be read ({type(e).__name__})")

    def step_status(self, iid: int, uid: int, t: float, person: str) -> None:
        u = self._unit(str(uid))
        if u is not None and not self._drives(person, u["name"]):
            self._retry.pop((iid, uid, t, person), None)    # crew (#1678): their phone gives a place, never a status
            return
        if not self.cad.auto.rig_step(iid, uid, t, person):
            self._retry.setdefault((iid, uid, t, person), self.cad.clock())
        else:
            self._retry.pop((iid, uid, t, person), None)

    def done_with(self, unit: str, incident: int) -> bool:
        """The rig has been on this call and is off it."""
        cards = self._family(incident)
        r = self.cad.store.one(
            "SELECT COUNT(*) AS n, SUM(a.cleared_at IS NULL) AS open FROM assignments a JOIN units u ON u.id = "
            f"a.unit_id WHERE u.name = ? AND a.incident_id IN ({','.join('?' * len(cards))}) AND NOT {assumed('a')}",
            (unit, *cards))
        return bool(r["n"]) and not r["open"]

    def unseen(self, unit: str, a: dict, who: tuple, pos: dict, houses: list) -> bool:
        """Never seen at the firehouse, but moving away from near it after the rig keyed up: to be asked."""
        metres = rig._metres(pos, houses)
        first = self._moving.get(who)
        if not rig.FOLLOW_AT_M < metres or (first is None and metres > rig.FOLLOW_YES_M):
            self._moving.pop(who, None)
            return False
        if first is None or first[0] != unit or pos["at"] - first[1] > mapview.POSITION_MAX_AGE_S:
            self._moving[who] = (unit, pos["at"], metres)
            return False
        if metres < first[2]:                                   # coming this way
            self._moving.pop(who, None)
            return False
        if metres - first[2] < rig.FOLLOW_MOVED_M or pos["at"] - first[1] < rig.FOLLOW_BETWEEN_S:
            return False
        try:
            return self.radio.any(a["incident_id"], a["assigned_at"], unit)
        except Exception as e:  # noqa: BLE001
            self._warn(e)
            return False

    def asking(self, mark: dict) -> bool:
        """"In <rig>?" (`rig_signs`): away, not the rig, and the radio has had its time to show."""
        if mark.get("tap") or mark.get("rode"):
            return False
        left = mark.get("left", mark.get("away_at"))
        return bool(mark.get("unseen")) or left is not None and self.cad.clock() - left >= ASK_WAIT_S

    def proof(self, key, st: Stand, pos: dict) -> None:
        """A place taken before this sharing began (the phone's last known one): proof that it was at the firehouse,
        and nothing else."""
        if (self.signs and st.mark is None and st.house is not None and not st.direct
                and pos["at"] >= self._consent(key)[1] and rig._metres(pos, [st.house]) <= rig.FOLLOW_AT_M
                and pos.get("accuracy", 0.0) <= rig.GOOD_M):
            self._seen(key, st, pos["at"])

    def _seen(self, key, st: Stand, at: float, near: bool = True) -> dict:
        mark = {"pick": st.incident, "call": st.incident, "unit": st.unit["id"], "picked": st.since_pick,
                "at": self.cad.clock(), "seen": at}
        if near:
            self._runs.seen_now(key, key, at)
        self._save(key, mark)
        return mark

    def not_in_step(self, person: str, unit: int, incident: int) -> None:
        """"Not in the rig" takes back the responding the signs gave: their own phone's, or with the last rider's "no"
        another's who has said no too. Never while another phone is in the rig, never once the county or the radio has
        it responding, and never over a status a person has set since. Nothing is marked a person's."""
        for found in [f for f in list(self._retry) if f[1] == unit and f[3] == person]:
            self._retry.pop(found, None)
        u = self._unit(str(unit))
        if u is None or self._another_in(person, unit):
            return
        cards = self._family(incident)
        marks = ",".join("?" * len(cards))
        for s in self.cad.store.q(f"SELECT id, incident_id, ref FROM auto_steps WHERE source = 'rig' AND "
                                  f"kind = 'status' AND unit_id = ? AND undone_at IS NULL AND incident_id IN ({marks})",
                                  (unit, *cards)):
            owner = s["ref"].partition(":")[2]
            if owner != person and not self.not_in(owner, unit, s["incident_id"]):
                continue
            if self.cad.auto.heard_responding(cards, u["name"], unit):
                continue
            last = self.cad.store.one("SELECT operator FROM unit_history WHERE unit_id = ? ORDER BY id DESC LIMIT 1", (unit,))
            if not last or last["operator"] != "App and radio · auto":
                continue                                        # given a status since, the same one even
            try:
                self.cad.auto.undo(s["incident_id"], s["id"], f"{self.cars_name(person)} · app", mark=False)
            except CadError:
                pass                                            # changed by hand, or moved on

    def _another_in(self, person: str, unit: int) -> bool:
        """Is another driver's phone in that rig now (crew's holds nothing, #1678)? A mark of an earlier share or call
        doesn't count."""
        for who, device in self.responders._rows("SELECT person, device FROM responder_follow WHERE person != ?",
                                                 (person,)):
            st = self._stand(who, device)
            if st and st.mark and st.mark.get("in_rig") and st.unit["id"] == unit \
                    and self._drives(who, st.unit["name"]):
                return True
        m = self.rigs._marks().get(str(unit)) or {}
        u = self._unit(str(unit))
        return bool(u and m.get("counts") is True and str(m.get("who")) != person
                    and self._drives(str(m.get("who")), u["name"])
                    and m.get("device") == self.rigs.phone_of(u["name"])
                    and self.rigs._counting(u["name"], self._email(str(m.get("who"))), m.get("device")))

    def cars_name(self, person: str) -> str:
        r = self.cad.store.one("SELECT name FROM operators WHERE id = ?", (person,))
        return r["name"] if r else "app"

    def my_tied_rig(self, person: str, device: str) -> dict | None:
        """For the answer's response: a tied person's rig, so the app shares at once (`rig_signs`, or their own car on
        the way)."""
        tie = self._tie(person)
        pick = self.tied_station(tie[0]) if tie else None
        if not pick or pick["person"] != person or pick["device"] != device:
            pick = None
        own = self.own_car(person, device) if tie else None
        if pick is None and own is None:
            return None
        unit = self._own_unit(person) if own else None
        return {"unit_id": str(unit["id"] if unit else pick["unit_id"]), "name": tie[0], "share": True,
                "this_phone": True, "reason": "on_call",
                **({"sharing_own_car": True} if self._own_asked(person, device) else {}),
                **(self.tied_state(tie[0], self._email(person), device) if pick else {}),
                **(own or {"incident_id": str(pick["incident"])})}

    def _advance(self, key, st: Stand, pos: dict, not_before: float) -> None:
        """What this fix settles."""
        mark, unit, now = st.mark, st.unit, self.cad.clock()
        if st.direct:
            self._get_in(key, st, pos, now)
            return
        if self.signs and st.house is not None:
            self.came(key[0], st.unit["id"], st.incident, pos, [st.house])
        if (self.signs and mark and mark.get("unseen") and not mark.get("tap") and st.house is not None
                and rig._metres(pos, [st.house]) <= rig.FOLLOW_AT_M and pos.get("accuracy", 0.0) <= rig.GOOD_M):
            mark = st.mark = None                        # seen there after all
        if mark is None and self.signs and st.house is not None:
            if rig._metres(pos, [st.house]) <= rig.FOLLOW_AT_M and pos.get("accuracy", 0.0) <= rig.GOOD_M:
                self._seen(key, st, pos["at"])
                return
            if self.duty_at(key[0], [st.house], pos):
                mark = st.mark = self._seen(key, st, pos["at"], near=False)
            elif self._unit_share(unit).on and (a := self._assignment(unit["id"])) is not None \
                    and self.unseen(unit["name"], a, key, pos, [st.house]):
                self._save(key, {"pick": st.incident, "call": st.incident, "unit": unit["id"], "picked": st.since_pick,
                                 "at": now, "gone": True, "unseen": True})
                return
        if mark is None:
            first = self._runs.seen(key, key, pos, not_before, [st.house])
            if first is not None:
                self._save(key, {"pick": st.incident, "call": st.incident, "unit": unit["id"], "picked": st.since_pick,
                                 "at": now, "seen": first})
            return
        new = dict(mark)
        share = self._unit_share(unit)
        if new.get("in_rig"):
            if st.phase == "left":                       # the rig says otherwise: not used until they answer
                a = self._assignment(unit["id"])
                if not share.on:
                    why = f"quarters:{unit.get('status_at')}"
                else:
                    why = f"call:{a['incident_id']}"
                new.update(in_rig=False, disputed=why, asked=now)
                new.pop("tap", None)
            elif new.get("waits") and self._too_late(new, unit):
                a = self._assignment(unit["id"])
                new.update(in_rig=False, disputed=f"late:{a['assigned_at']}", asked=now)
                for stale in ("tap", "waits", "went"):
                    new.pop(stale, None)
            elif self._stayed(key, new, unit, pos) or self._scene_far(key, new, unit, pos, not_before):
                new.update(in_rig=False, asked=now)
                new.pop("tap", None)
            elif (share.on and not new.get("fed") and not new.get("followed") and not new.get("waits")
                  and not new.get("put")       # ("with the rig" from near, and the rig went on: their word holds)
                  and self._astray(unit, pos, st.house)):
                a = self._assignment(unit["id"])
                new.update(in_rig=False, disputed=f"far:{a['assigned_at'] if a else 0}", asked=now)
                new.pop("tap", None)
            elif share.on:
                if not new.get("waits") or (self._assignment(unit["id"]) or {}).get("out") is not None:
                    new.pop("waits", None)
                    new["fed"] = True
                if share.reason == "returning":
                    try:
                        self.rigs._at_home(unit["name"], f"{key[0]} {key[1]}", pos, now)
                    except rig.FixRefused:               # two fixes at its station: the trip is over
                        pass
        elif st.house is not None:
            new, away = self._runs.step(key, key, pos, not_before, [st.house], new)
            if away:
                new["gone"] = True
            elif rig._metres(pos, [st.house]) <= rig.FOLLOW_AT_M:
                new.pop("gone", None)
                new.pop("asked", None)
                new.pop("away_at", None)
            if away and not new.get("rode"):
                a = self._assignment(unit["id"])
                on_it = a is not None and a["incident_id"] in self._family(st.incident)
                radio = None
                if self.signs and on_it:
                    new, radio = self.signs_of(key, new, key, self._runs, pos, [st.house], unit["name"], a,
                                               (key[0], unit["id"]))
                if why := self._runs.counts(new, a["enroute_at"] if on_it else None, radio):
                    _into_rig(new, why, now)
                    if share.on:
                        new["fed"] = True
                    if why == "rig_radio":
                        self._save(key, new)
                        self.step_status(a["incident_id"], unit["id"], new.get("left", new.get("away_at")), key[0])
                        return
        if new != mark:
            self._save(key, new)

    def _too_late(self, mark: dict, unit: dict) -> bool:
        """The rig went out more than FOLLOW_ASK_S after the phone left: the yes was for another going."""
        a = self._assignment(unit["id"])
        return bool(a and a["out"] is not None and "went" in mark and a["out"] - mark["went"] > rig.FOLLOW_ASK_S)

    def _get_in(self, key, st: Stand, pos: dict | None, now: float) -> None:
        """"Responding with the rig": the first place after it is near, and the rig's radio has been heard (#1656,
        heard()): they are in it. Far: the rig is not moved. pos None: a look without a new place."""
        mark = {"pick": st.incident, "call": st.incident, "unit": st.unit["id"], "picked": st.since_pick, "at": now}
        if not self.waiting(key, st.unit["id"], st.since_pick):
            if pos is None:
                return
            if not self.near(pos, st.incident):
                self._save(key, {**mark, "refused": "too_far"})
                return
            self.wait(key, st.unit["id"], st.since_pick)
        if self.radio_for(st.incident, st.unit["id"], st.unit["name"], st.since_pick) is None:
            return
        if not self.was_there(key, st.unit["id"], st.incident):      # their word and the radio: the rig, not the phone
            self.set_apart(key, st.since_pick)
            self._save(key, None)
            why = self.put_on(key[0], st.unit["id"], st.incident) if self.put_on is not None else ""
            self.paired(key, st.since_pick)
            if why in rig.PUT_REFUSED:
                self._end(key)
            return
        _into_rig(mark, "their_word", now)
        mark["direct"] = True
        if self._unit_share(st.unit).on:
            mark["fed"] = True
        self._save(key, mark)
        if self.put_on is None:
            self.paired(key, st.since_pick)
            return
        why = self.put_on(key[0], st.unit["id"], st.incident)
        self.paired(key, st.since_pick)
        if why in rig.PUT_REFUSED:
            self._end(key)
        elif why == "busy":                    # out on another call: not served, the mark kept, and they are asked
            a = self._assignment(st.unit["id"])
            mark.pop("fed", None)
            mark.update(in_rig=False, disputed=f"busy:{a['assigned_at'] if a else 0}", asked=now)
            self._save(key, mark)
        elif why == "" and self._drives(key[0], st.unit["name"]):       # (crew's "" is "nothing to put on")
            self._save(key, {**mark, "put": True})

    def _stayed(self, key, new: dict, unit: dict, pos: dict) -> bool:
        """Taken along to another call, the rig is en route and the phone hasn't moved: another crew took it. Notes
        the dispute in `new`."""
        a = self._assignment(unit["id"]) if new.get("followed") else None
        if not a or a["enroute_at"] is None or a["onscene_at"] is not None or pos["at"] < a["enroute_at"]:
            return False
        why = f"stayed:{a['enroute_at']}"
        if why in new.get("ok", []):
            return False
        first = self._stay.get(key)
        if first is None or first[0] != why:
            self._stay[key] = (why, pos)
        elif rig._metres(pos, [[first[1]["lon"], first[1]["lat"]]]) >= rig.FOLLOW_MOVED_M:
            new["ok"] = [*new.get("ok", []), why]
            del self._stay[key]
        elif pos["at"] - first[1]["at"] >= rig.FOLLOW_STAYED_S:
            new["disputed"] = why
            return True
        return False

    # -- tied phones (#1401) --------------------------------------------------------------------------------------

    def tied_tap(self, unit: str) -> dict | None:
        """A tied person's "with the rig" (tied_pick), tapped just now. Until that phone's first place it shares for
        this alone."""
        pick = self.tied_pick(unit)
        return pick if pick and self.cad.clock() - pick["acted_at"] <= rig.FOLLOW_ANSWER_S else None

    def tied_pick(self, unit: str) -> dict | None:
        """A tied person's standing "Responding with the rig" for their own rig, from its chosen phone:
        {person, unit_id, incident, acted_at}."""
        if not self.following or not self.rigs.enabled():
            return None
        for person, pick in self.picks().items():
            if pick["to"] != "scene":
                continue
            u = self._unit(pick["rig"])
            if u is None or u["name"] != unit or self.rigs.unit_of(self._email(person)) != unit \
                    or self.rigs.phone_of(unit) != pick["device"] or self._said_no(person, u["id"], pick["incident"]) \
                    or not self._drives(person, unit):
                continue
            return {**pick, "person": person, "unit_id": u["id"]}
        return None

    def _tie(self, person: str) -> tuple[str, str, str] | None:
        """(unit name, chosen phone, "not in the rig" said on) of a tied person."""
        email = self._email(person)
        unit = self.rigs.unit_of(email) if email else None
        t = self.rigs._tied().get(unit) if unit else None
        return (unit, t[1], t[2]) if t and t[0] == email else None

    def not_in(self, person: str, unit: int, incident: int, since: float | None = None) -> bool:
        """Has this person said they aren't in that rig (on this call, or for a tie since it last moved on)? since: when
        an answer of theirs put it on; a tie's "not in" older than that was for what came before."""
        tie = self._tie(person)
        u = self._unit(str(unit))
        if self._said_no(person, unit, incident):
            return True
        if not (tie and u and tie[0] == u["name"] and tie[2] and not self.rigs._moved_on(unit, int(tie[2]))):
            return False
        return since is None or self.rigs._taps().get(person, since) >= since

    def in_rig(self, person: str, device: str, unit: int) -> str:
        """For "with the rig": "in" this phone is in that rig, "wait" it may yet be, "no" it can't be (location not
        allowed, too far, no place in time, not in the rig, or another rig's phone). "apart": the radio moved the rig
        with their word, and this phone isn't its (never seen at its firehouse for the call)."""
        tie = self._tie(person)
        u = self._unit(str(unit))
        if tie and u and tie[0] == u["name"]:
            r = self.rigs._row(self._email(person))
            if tie[1] != device or r is None or tie[2]:
                return "no"
            pick = self.picks().get(person)
            if pick and self.apart((person, device), unit, pick["acted_at"]):
                return "apart"
            # (a mark made just now counts before the put: a unit on no call has no share for it to have held in)
            mark = self.rigs._marks().get(str(u["id"])) or {}
            fresh = (mark.get("counts") is True and (mark.get("who"), mark.get("device")) == (r["id"], device)
                     and self.cad.clock() - mark.get("at", 0.0) <= rig.FOLLOW_ANSWER_S)
            return "in" if fresh or self.rigs._counting(u["name"], self._email(person), device) else "wait"
        st = self._stand(person, device)
        if st is None or st.unit["id"] != unit:
            return "no"
        if st.direct and st.reason != "not_in_rig" and self.apart((person, device), unit, st.since_pick):
            return "apart"
        if st.direct and st.reason != "not_in_rig" and self.waiting((person, device), unit, st.since_pick):
            return "wait"
        if not st.share:
            return "no"
        return "in" if st.phase == "in_rig" else "wait"

    def tied_refused(self, unit: str) -> str | None:
        """"too_far": their "with the rig" tap still stands and the phone's first place after it was too far off."""
        pick = self.tied_pick(unit)
        mark = self.rigs._marks().get(str(pick["unit_id"])) if pick else None
        return mark.get("refused") if mark and mark.get("tap") == pick["acted_at"] else None

    def tied_apart(self, row: dict, unit: dict, mark: dict, pos: dict, not_before: float) -> dict:
        """A tied phone that counts as its rig: the mark as this fix leaves it, `disputed` when the two are clearly
        apart (the rules of a picked phone: _stayed, _scene_far)."""
        key, new = (str(row["id"]), mark["device"]), dict(mark)
        if self._stayed(key, new, unit, pos) or self._scene_far(key, new, unit, pos, not_before):
            new.update(counts=False, asked=self.cad.clock())
        return new

    def tied_asks(self, unit: str) -> bool:
        """"Still in <rig>?": the tied phone and its rig are apart, and it was found so less than 15 minutes ago."""
        u = next((x for x in self.cad.store.units() if x["name"] == unit), None)
        tie = self.rigs._tied().get(unit)
        row = self.rigs._row(tie[0]) if tie and tie[1] else None
        if not self.following or u is None or row is None:
            return False
        mark = self.rigs._mark(unit, row["id"], tie[1])
        if mark and self.tied_station(unit) and not mark.get("counts") and self.asking(mark):
            since = mark.get("reask", mark.get("left", mark.get("away_at", mark["at"])))
            return self.cad.clock() - since <= ASK_WAIT_S + rig.FOLLOW_ASK_S
        return bool(mark and mark.get("disputed") and self.cad.clock() - mark["asked"] <= rig.FOLLOW_ASK_S)

    def tied_out(self, email: str, unit: str) -> None:
        """A tied person's "Not in the rig": the answer the hub made goes, and what the app put on."""
        if not self.following or not self.responders.mdb.may_write():
            return
        row = self.rigs._row(email)
        u = next((x for x in self.cad.store.units() if x["name"] == unit), None)
        if row is None or u is None:
            return
        person = str(row["id"])
        with self._lock:
            calls = {p["incident"] for who, p in self.picks().items() if who == person}
            a = self._latest(u["id"])
            for iid in calls | ({a["incident_id"]} if a else set()):
                self.not_in_step(person, u["id"], iid)
                if self.cars is not None:
                    self.cars.take_off(person, iid)
                self.responders.hub_leave(person, iid, str(u["id"]), arrived=False, only_hub=True)

    def _latest(self, unit_id: int) -> dict | None:
        """The call a unit was last put on and is still on; one only assumed doesn't count."""
        return self.cad.store.one(
            f"SELECT a.id, a.incident_id, a.assigned_at FROM assignments a WHERE a.unit_id = ? AND a.cleared_at IS NULL AND "
            f"NOT {assumed('a')} ORDER BY a.assigned_at DESC, a.id DESC LIMIT 1", (unit_id,))

    def _along_tied(self) -> None:
        """A tied phone that counts as its rig, and the rig put on another call: their answer goes with it."""
        for name, (email, phone, out) in self.rigs._tied().items():
            row = self.rigs._row(email) if phone and not out else None
            u = next((x for x in self.cad.store.units() if x["name"] == name), None) if row else None
            if u is None or self.rigs._is_car(name):
                continue
            mark = self.rigs._mark(name, row["id"], phone)
            if mark and mark.get("disputed") and not mark.get("unanswered") \
                    and self.cad.clock() - mark["asked"] > rig.FOLLOW_ASK_S:
                pick = self.picks().get(str(row["id"]))           # no answer: out, and the hub's answer with it
                if pick:
                    self.responders.hub_leave(str(row["id"]), pick["incident"], str(u["id"]), arrived=False,
                                              only_hub=True)
                self.rigs._mark_put(u["id"], {**mark, "unanswered": True})
            if not mark or mark.get("counts") is not True:
                continue
            was = mark.get("on") or mark.get("call") or mark.get("at")   # (at: on no call when it began to count)
            a = self._latest(u["id"])
            if a is None or was is None:
                continue
            row_id = mark.get("row")                       # (the open assignment last seen: an old one reopened counts)
            if row_id is None and a["assigned_at"] == was:
                self.rigs._mark_put(u["id"], {**mark, "row": a["id"]})
                continue
            if a["id"] == row_id or a["assigned_at"] <= was and row_id is None:
                continue
            old = self.cad.store.one("SELECT incident_id, onscene_at FROM assignments WHERE unit_id = ? AND "
                                     "assigned_at = ?", (u["id"], was))
            person = str(row["id"])
            moved = old is None or a["incident_id"] not in self._family(old["incident_id"])
            if moved:
                if old is not None:
                    self.responders.hub_leave(person, old["incident_id"], str(u["id"]),
                                              arrived=old["onscene_at"] is not None)
                self.responders.hub_answer(person, a["incident_id"], {"id": str(u["id"]), "name": name})
            self.rigs._mark_put(u["id"], {**mark, "on": a["assigned_at"], "row": a["id"],
                                          **({"followed": True} if moved else {})})

    # -- taken along (#1401) --------------------------------------------------------------------------------------

    def follow_rigs(self, only: tuple | None = None) -> None:
        """A rig somebody is in was put on another call: they go with it."""
        if not self.following or not self.responders.mdb.may_write():
            return
        with self._lock:
            self._paired(only)
            for person, device, doc in self.responders._rows("SELECT person, device, doc FROM responder_follow"):
                mark = _doc(doc)
                if (only and (person, device) != only) or not mark or "ended" in mark or not mark.get("in_rig"):
                    continue
                st = self._stand(person, device)
                if st is not None and st.share and st.phase == "in_rig":
                    self._along((person, device), st)
            if only is None and self.cad.may_write():       # (what was followed is noted in the CAD)
                self._along_tied()

    def _along(self, key, st: Stand) -> None:
        person, unit, mark = key[0], st.unit, st.mark
        since = mark.get("moved_at", mark["at"])
        a = self._latest(unit["id"])
        ours = self._family(mark["call"])
        to = None
        if a and a["incident_id"] in ours:
            if mark.get("row") != a["id"]:             # (the open assignment last seen: an old one reopened counts)
                mark = {**mark, "row": a["id"]}
                self._save(key, mark)
        elif a and (a["assigned_at"] > since or mark.get("row") not in (None, a["id"])):
            to = (a["incident_id"], a["assigned_at"] if a["assigned_at"] > since else self.cad.clock())
        pick = self.picks().get(person)          # or their own "with the rig" on another call, while in it
        # (crew's own tap for another call moves neither the rig nor their place in it, #1678)
        tapped = bool(pick and pick["to"] == "scene" and pick["device"] == key[1] and pick["rig"] == str(unit["id"])
                      and self._drives(person, unit["name"])
                      and pick["acted_at"] > max(since, mark["picked"]) and pick["incident"] not in ours
                      and (to is None or pick["acted_at"] > to[1])
                      and self.heard(pick["incident"], unit["name"], pick["acted_at"]) is not None)   # (#1656)
        if tapped:
            to = (pick["incident"], pick["acted_at"])
        if to is None:
            return
        old = mark["call"]
        there = self.cad.store.one("SELECT 1 AS x FROM assignments WHERE unit_id = ? AND incident_id = ? AND "
                                   "onscene_at IS NOT NULL", (unit["id"], old))
        # their tap moves the rig first, in one step; if the new call doesn't take it, nothing here changes
        if tapped and self.put_on is not None and self.put_on(person, unit["id"], to[0]):
            return
        self.responders.hub_leave(person, old, str(unit["id"]), arrived=there is not None)
        self.responders.hub_answer(person, to[0], {"id": str(unit["id"]), "name": unit["name"]})
        new = {k: v for k, v in mark.items() if k not in ("ok", "disputed", "asked", "row")}
        if not tapped:
            new["row"] = a["id"]
        self._save(key, {**new, "pick": to[0], "call": to[0], "moved_at": to[1], "followed": True})
        self._stay.pop(key, None)

    def _astray(self, unit: dict, pos: dict, house: list | None) -> bool:
        """A yes given before the rig was out, looked at once the unit shares: is this phone far from its station and
        from the call both? Then it isn't the rig's place (#1384), and they are asked again."""
        r = self.cad.store.one(
            "SELECT i.lat, i.lon FROM assignments a JOIN incidents i ON i.id = a.incident_id WHERE a.unit_id = ? AND "
            f"a.cleared_at IS NULL AND NOT {assumed('a')} ORDER BY a.assigned_at DESC", (unit["id"],))
        near = [ll for ll in (house, [r["lon"], r["lat"]] if r and r["lat"] is not None and r["lon"] is not None else None)
                if ll is not None]
        return bool(near) and rig._metres(pos, near) > rig.FOLLOW_YES_M

    def _scene_far(self, key, new: dict, unit: dict, pos: dict, not_before: float) -> bool:
        """The rig is on scene and two fixes in a row are far from the call. Notes the dispute in `new`."""
        r = self.cad.store.one(
            "SELECT a.onscene_at, i.lat, i.lon FROM assignments a JOIN incidents i ON i.id = a.incident_id WHERE "
            f"a.unit_id = ? AND a.cleared_at IS NULL AND NOT {assumed('a')} ORDER BY a.assigned_at DESC", (unit["id"],))
        why = f"scene:{r['onscene_at']}" if r else None
        if (not r or r["onscene_at"] is None or r["lat"] is None or r["lon"] is None or why in new.get("ok", [])
                or rig._metres(pos, [[r["lon"], r["lat"]]]) <= rig.FOLLOW_SCENE_M):
            self._scene.pop(key, None)
            return False
        if self._runs.run(self._scene, key, key, pos["at"], max(not_before, r["onscene_at"])) is None:
            return False
        new["disputed"] = why
        return True

    # -- the person's taps ----------------------------------------------------------------------------------------

    def say(self, person: str, device: str, in_rig: bool) -> None:
        key = (person, device)
        with self._lock:
            if b := self._behind(key):              # their word ends it either way
                if in_rig:
                    self._behind_in(key, b)
                    return
                else:                               # ... and takes back what any other "no" does
                    unit = b["unit"]
                    self._write(("INSERT OR IGNORE INTO responder_follow_no (person, unit, incident) VALUES (?, ?, ?)",
                                 (person, str(unit["id"]), b["incident"])))
                    self._behind_end(key)
                    if kept := getattr(self.cad, "manning", None): kept.not_in(person, unit["name"])  # noqa: E701
                    self.not_in_step(person, unit["id"], b["incident"])
                    if self.following:
                        if self.cars is not None:
                            self.cars.take_off(person, b["incident"])
                        self.responders.hub_leave(person, b["incident"], str(unit["id"]), arrived=False, only_hub=True)
                    self.responders.moved()
                    return
            if in_rig and (pick := self.picks().get(person)):
                self._reopen(key, pick["incident"])   # (their word starts an ended way there again)
            st = self._stand(person, device)
            if st is None:
                return
            said = (person, str(st.unit["id"]), st.incident)
            mark, now = st.mark, self.cad.clock()
            if not in_rig:
                writes = [("INSERT OR IGNORE INTO responder_follow_no (person, unit, incident) VALUES (?, ?, ?)", said)]
                for device_id, doc in self.responders._rows("SELECT device, doc FROM responder_follow WHERE person = ?",
                                                            (person,)):
                    m = _doc(doc)
                    if m and m["unit"] == st.unit["id"]:
                        m = {k: v for k, v in m.items() if k not in ("in_rig", "tap", "asked")}
                        writes.append(("UPDATE responder_follow SET doc = ? WHERE person = ? AND device = ?",
                                       (json.dumps(m), person, device_id)))
                self._write(*writes)
                if kept := getattr(self.cad, "manning", None): kept.not_in(person, st.unit["name"])  # noqa: E701
                self._drop(lambda who: who[0] == person)
                self.not_in_step(person, st.unit["id"], st.incident)   # (first: then what it stood on can come off)
                if self.following:
                    if self.cars is not None:              # what the app put on for them comes off
                        self.cars.take_off(person, st.incident)
                    self.responders.hub_leave(person, st.incident, str(st.unit["id"]), arrived=False, only_hub=True)
                self.responders.moved()                # (their answers are crew's now)
                return
            self._write(*(("DELETE FROM responder_follow_no WHERE person = ? AND unit = ? AND incident = ?",
                           (*said[:2], card)) for card in self._family(st.incident)))
            self.responders.moved()
            if kept := getattr(self.cad, "manning", None): kept.in_rig(person, st.unit["name"])  # noqa: E701
            if mark is None:                               # never seen at the firehouse: it says nothing (a second way
                                                           # in, for a crew already out, would start a mark here)
                return
            new = dict(mark)
            a = self._assignment(st.unit["id"])
            if new.get("in_rig") and st.phase == "in_rig":
                new["yes"] = now
            elif new.get("gone") or new.get("rode"):       # away from the firehouse: the answer to the question
                why = new.pop("disputed", None) or (f"call:{a['incident_id']}" if new.get("in_rig") and a else None)
                if why:
                    new["ok"] = [*new.get("ok", []), why]
                    if why.startswith("call:"):
                        new["call"] = int(why[5:])
                    elif why.startswith("quarters:"):
                        new["fed"] = False
                new.update(tap=True, yes=now)
                _into_rig(new, "their_word", now)
                if self.signs and (a is None or a["out"] is None):
                    new.update(fed=False, waits=True,  # kept until the rig is responding, if that is soon
                               went=mark.get("left", mark.get("away_at", now)))
                elif a is not None and a["out"] is not None and self._unit_share(st.unit).on:
                    new["fed"] = True                  # said with the rig out: their word is enough
                elif self._open(st.unit["id"]) or not self._unit_share(st.unit).on:
                    new["fed"] = False                 # said before it: looked at again when it is (_advance)
            elif a is not None and a["out"] is not None:
                new["tap"] = True
            if new != mark:
                self._save(key, new)

    # -- places out -----------------------------------------------------------------------------------------------

    def _current(self):
        """[(key, fix, Stand)] of the phones whose place is still held: the rest are forgotten here."""
        if not self._here:
            return []
        now = self.cad.clock()
        with self._mem:
            held = list(self._here.items())
        out = []
        for key, value in held:
            pos = value[0]
            st = self._stand(*key) if now - pos["at"] <= mapview.POSITION_MAX_AGE_S else None
            if st is None or not st.share:
                with self._mem:
                    if self._here.get(key) is value:
                        del self._here[key]
                continue
            out.append((key, pos, st))
        return out

    def _feeding(self) -> dict[str, list]:
        """unit -> [(since, yes, key, fix)] of the phones that may give its place."""
        units: dict[str, list] = {}
        for key, pos, st in self._current():
            if st.phase == "in_rig" and st.mark.get("fed") and self._unit_share(st.unit).on:
                units.setdefault(st.unit["name"], []).append((st.mark.get("since", 0.0), st.mark.get("yes", 0.0), key, pos))
        return units

    def _choose(self) -> dict[str, tuple]:
        """unit -> (key, fix) of the phone that gives its place: the first in the rig, or the next while that one is
        quiet. Two fresh ones too far apart: neither, until one says no or says yes."""
        now, out, feeding = self.cad.clock(), {}, self._feeding()
        for unit in list(self._clash):                  # (a copy, and no error if gone: several requests come here at once)
            if unit not in feeding:
                self._clash.pop(unit, None)             # its phones have gone: a later difference is a new one
        for unit, got in feeding.items():
            driving = self._driving(unit, got)
            got.sort(key=lambda x: (x[2][0] not in driving, x[0], x[2]))
            fresh = [x for x in got if not mapview.stale_position(x[3], now)]
            fresh = [x for x in fresh if x[2][0] in driving] or fresh     # (crew's only while no driver's is fresh)
            apart = any(eta.haversine_km([a[3]["lon"], a[3]["lat"]], [b[3]["lon"], b[3]["lat"]]) * 1000.0
                        > rig.FOLLOW_APART_M + (a[3].get("accuracy") or 0.0) + (b[3].get("accuracy") or 0.0)
                        for i, a in enumerate(fresh) for b in fresh[i + 1:])
            if apart:
                since = self._clash.setdefault(unit, now)
                said = [x for x in fresh if x[1] > since]
                if said:
                    best = max(said, key=lambda x: x[1])
                    out[unit] = (best[2], best[3])
                continue
            self._clash.pop(unit, None)
            best = (fresh or got)[0]
            out[unit] = (best[2], best[3])
        return out

    def _driving(self, unit: str, got: list) -> set[str]:
        """Who of these phones' people drives the unit (#1678); everybody where nobody can be told from crew."""
        people = {x[2][0] for x in got}
        drive = None
        if len(people) > 1 and self.responders.rigs is not None:
            drive = self.responders.rigs.drivers(sorted(people))
        return people if drive is None else {p for p in people if unit in drive.get(p, ())}

    def _holders(self) -> dict[str, tuple]:
        return {unit: key for unit, (key, _) in self._choose().items()}

    def _clashing(self, unit: str) -> bool:
        if unit not in self._clash:
            return False
        self._choose()
        return unit in self._clash

    def positions(self) -> dict[str, dict]:
        if not self._here:
            self._clash.clear()
        if not self._here or not self.cad.may_write():
            return {}
        return {unit: {k: v for k, v in pos.items() if k != "accuracy"} for unit, (_, pos) in self._choose().items()}

    def crew_only(self, unit: str, pos: dict) -> bool:
        """Is this place of the unit's a crew member's phone (#1678)? It draws the rig; it says nothing about its
        status."""
        got = self._choose().get(unit) if self._here else None
        return bool(got) and got[1]["at"] == pos["at"] and not self._drives(got[0][0], unit)

    def people(self) -> list[dict]:
        """Who is on the way (with where, away from every firehouse of ours) or at one (never where)."""
        if not (self._here or self._own_here or self._behind_here) or not self.cad.may_write():     # (no place held: nothing read; a console's map asks often)
            return []
        now, known, out = self.cad.clock(), self.responders.people.active(), []
        ours = [f["ll"] for f in self.cad.firehouses]
        for key, pos, st in [*self._current(), *self._own_current()]:
            if st.phase not in ("on_way", "at_firehouse") or key[0] not in known:
                continue
            shown = st.phase == "on_way" and rig._metres(pos, ours) > rig.FOLLOW_AT_M and key not in self._hidden
            out.append({"person": known[key[0]], "rig": {"id": str(st.unit["id"]), "name": st.unit["name"]},
                        "incident_id": str(st.incident), "place": st.place, "state": st.phase,
                        "lat": pos["lat"] if shown else None, "lon": pos["lon"] if shown else None,
                        "at": pos["at"] if shown else None, "stale": shown and mapview.stale_position(pos, now)})
        out += self._behind_people(now, known, ours)
        return sorted(out, key=lambda x: (x["rig"]["name"], x["person"]["id"]))

    # -- ends -----------------------------------------------------------------------------------------------------

    def _drop(self, whose) -> None:
        with self._mem:
            for key in [k for k in self._here if whose(k)]:
                del self._here[key]
                self._jump.pop(key, None)
            for held in (self._scene, self._stay, self._behind_here, self._still):     # (a tied phone's too, with no place above)
                for key in [k for k in list(held) if whose(k)]:
                    held.pop(key, None)
        for key in [k for k in list(self._moving) if whose(k)]:
            self._moving.pop(key, None)
        self._runs.drop(whose)
        self._own_drop(whose)

    def _sharing_still(self, key) -> bool:
        """Does this phone still share, picked or tied?"""
        tie = self._tie(key[0])
        if tie and tie[1] == key[1]:
            row = self.rigs._row(self._email(key[0]))
            mark = self.rigs._mark(tie[0], row["id"], tie[1]) if row else None
            return bool(mark and (mark.get("counts") is True or mark.get("disputed")))
        st = self._stand(*key)
        return st is not None and st.share

    def tie_changed(self, person) -> None:
        """A yes to being shown was for that tie alone: tying the same rig again asks again."""
        with self._lock:
            self._write(("DELETE FROM responder_own_sharing WHERE person = ?", (str(person),)),
                        ("DELETE FROM responder_follow_own WHERE person = ?", (str(person),)))
            self._own_drop(lambda who: who[0] == str(person))

    def device_revoked(self, device: str) -> None:
        with self._lock:
            self._drop(lambda who: who[1] == device)
            # (each table by itself: one that doesn't exist yet must not hide the other's rows)
            if self._one("SELECT 1 FROM responder_rig_sharing WHERE device = ?", (device,)) \
                    or self._one("SELECT 1 FROM responder_own_sharing WHERE device = ?", (device,)):
                self._write(("DELETE FROM responder_share_wording WHERE device = ?", (device,)),
                            ("DELETE FROM responder_behind WHERE device = ?", (device,)),
                            ("DELETE FROM responder_share_over WHERE device = ?", (device,)))
                self._write(("DELETE FROM responder_rig_sharing WHERE device = ?", (device,)),
                            ("DELETE FROM responder_own_sharing WHERE device = ?", (device,)),
                            ("DELETE FROM responder_follow_own WHERE device = ?", (device,)),
                            ("DELETE FROM responder_follow WHERE device = ?", (device,)),
                            ("DELETE FROM responder_follow_pair WHERE device = ?", (device,)),
                            ("DELETE FROM responder_follow_there WHERE device = ?", (device,)))
                self._cars_changed()

    def turn(self) -> None:
        """Now and then: places and marks whose share has ended go, whether or not anyone looks."""
        if self._retry and self.cad.may_write():
            for found, since in list(self._retry.items()):
                if self.cad.clock() - since > RETRY_S:
                    self._retry.pop(found, None)
                else:
                    self.step_status(*found)
        self.follow_rigs()
        self._current()
        self._own_current()
        with self._lock:                               # no coordinates are kept past the share they came from
            for key in list(self._stay):
                if not self._sharing_still(key):
                    self._stay.pop(key, None)
        if not self.responders.mdb.may_write():
            return
        with self._lock:
            self._shut_closed()
            for person, device, doc in self.responders._rows("SELECT person, device, doc FROM responder_follow_own"):
                mark = _doc(doc)
                if not mark or self.cad.clock() - mark["since"] > 2 * rig.FOLLOW_PICK_S:
                    self._write(("DELETE FROM responder_follow_own WHERE person = ? AND device = ?", (person, device)))
                elif self._own(person, device) is None:
                    self._own_end((person, device))
            for person, device in self.responders._rows("SELECT person, device FROM responder_follow"):
                if self._stand(person, device) is None:
                    self._end((person, device))
