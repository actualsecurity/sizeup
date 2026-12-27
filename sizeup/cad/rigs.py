"""Where a rig's signed-in device says it is (GitHub #1285, temporary): the provider behind Cad.positions.

An admin ties one signed-in person to one unit (Settings > Users; the master switch there is off by default). That
person picks ONE of their devices to stand in for the rig, by a tap on it; only its fixes count, and nothing moves the
choice by being quiet. It stands for the rig only once it has ridden out from the firehouse with it (#1384): seen
there (FOLLOW_FIXES fixes in a row within FOLLOW_AT_M of the unit's station, any of ours for a unit with none, taken in
this share), then away (as many beyond FOLLOW_AWAY_M), having left within FOLLOW_WENT_OUT_S either side of the rig
going en route. One that got there after the rig left, or stays, never counts by itself; the person's
own tap, made after being seen and once the rig is out, counts once the phone is away. Until then its fixes are
answered and kept nowhere. That device sends fixes; this module takes one only while the unit is on a call or on its way back, keeps the latest
per unit and source IN MEMORY (no track; no coordinates in the database, logs, audit or exports), and drops it the
moment any of that stops being true: every read checks the switch, the tie and sharing() again. A restart or a
handover forgets every fix, and the rigs are placed by status again (mapview.locate).

    unit_of(email)         the unit this sign-in is tied to, or None
    phone_of(unit)         the chosen device's id, or None
    choose_phone(email, device)   this device stands in for the rig (on another one it takes over; undoes not_in_rig)
    free_phone(email, device)     that device signed out or was revoked: if it was the chosen one, none is, fix dropped
    remove_phone(email)           the person's own "stop using this phone" (#1392): free_phone of whichever is chosen
    not_in_rig(email, device)     the chosen device says it isn't in the rig: off until the unit is on ANOTHER call
    sharing(unit, now)     Sharing(on, reason, until): a pure read; from being put on a call until back in quarters
    take(fix, by, device)  one fix from that device signed in as `by` -> the position kept, or FixRefused(code, message)
    put(unit, position)    another source's fix (a vendor feed; tests and dev: Cad._feed_position)
    positions()            {unit: position}: what Cad.positions returns
    forget(email)          drop this sign-in's fix now (deactivated, or the tie changed)

The database keeps only: the device's id and the assignment "not in the rig" was said at (operators.rig_phone /
rig_out), which trips home a device ended (meta: unit id -> the clear's time) and when each person last tapped
and the switch was last turned on (TAP_KEY), and that a device was seen at its firehouse and whether it now counts
(AT_KEY: who, device, unit, call, since when, when it left, the tap, whether it counts; kept across a handover,
dropped with the share). Never where anything is.
A fix never moves a unit's status.
"""

from __future__ import annotations

import functools
import json
import math
import threading
from typing import NamedTuple

from sizeup import area_circles
from sizeup.cad import eta, mapview
from sizeup.cad.store import assumed

SECTION = "rig_location"          # Settings: {"on": true} (the master switch; absent: off)
SOURCE = mapview.RIG_LOGIN        # "rig-login"
RANK = {SOURCE: 0}                # the source order: any other source (a vendor's feed) is above the sign-in's
FEED_RANK = 1

ON_CALL_MAX_S = 6 * 3600.0        # an on-call share ends this long after the unit was put on the call, closed or not
TAKEN_BACK_S = 5 * 60.0           # put on a call and off it this soon, never responding: it had not left, no way back
RETURN_MAX_S = 3600.0             # ... a returning one this long after clearing at most (else the drive home + margin)
MIN_ARRIVAL_S = 2.0               # a unit's fixes are taken at most this often (by when they arrive here)
MAX_ACCURACY_M = 100.0            # a fix said to be less accurate than this is refused
JUMP_MS = 60.0                    # farther than this speed allows (plus JUMP_SLACK_M) since the last fix: a jump
JUMP_SLACK_M = 150.0
HOME_FIXES = 2                    # returning: this many fixes in a row at its own station (AT_HOME_KM) and it is in quarters
MAX_DEVICE_ID = 128
EARLY_SLACK_S = 5.0               # a fix counts only from this long after the share started or the last tap: its time is
                                  # worked out from an age, so time on the way here makes it look later than it was
TAP_KEY = "rigs.tap"              # the CAD's meta: operator id -> when their last tap was, and SWITCHED -> when the
SWITCHED = "switch"               # switch was last turned on (times, never a place), so that a hub taking over refuses
                                  # what was taken before them too
HOME_KEY = "rigs.home"            # the CAD's meta: the trips home devices have ended, kept across a restart
AT_KEY = "rigs.at"                # the CAD's meta: unit id -> {who, device, unit, call, at, counts, seen, left, tap},
                                  # never a place
# The firehouse rule (#1384, and #1380's): first guesses, to be set after real calls.
FOLLOW_AT_M = 150.0               # at the firehouse
FOLLOW_AWAY_M = 250.0             # away from it
FOLLOW_FIXES = 2                  # fixes in a row that settle either
FOLLOW_BETWEEN_S = 5.0            # ... their times at least this far apart
FOLLOW_WENT_OUT_S = 180.0         # it left this long before or after the rig went out, at most
FOLLOW_GAP_S = 120.0              # ... and was last seen near at most this long before the first fix away: else when
                                  # it left can't be told
FOLLOW_ON_WAY_S = 2700.0          # (the rest: the rig choice's, follow.py) on the way, from the pick
FOLLOW_PICK_S = 3600.0            # a pick that never reached "in the rig"
FOLLOW_ASK_S = 900.0              # an unanswered question after leaving
FOLLOW_APART_M = 300.0            # two phones in one rig too far apart
FOLLOW_SCENE_M = 500.0            # from the call with the rig on scene
FOLLOW_NEAR_M = 15_000.0             # already out (#1401): a yes counts this near the call or the district, no farther
FOLLOW_MOVED_M = 100.0               # ... on duty at the firehouse: it counts once this much farther from it
FOLLOW_DUTY_FROM_M = 1000.0          # ... moving off on duty is seen from this near the firehouse only
FOLLOW_DUTY_LEFT_S = 900.0           # ... a duty with less than this left doesn't count
OUT_CODES = ("OA", "ET")             # ... "out at", "enroute to": the unit was out before it was put on the call
FOLLOW_YES_M = 1000.0             # a yes given before the rig was out: from both its station and the call
MAX_HELD = 500                    # (units x sources: far more than a department has)


class Sharing(NamedTuple):
    on: bool
    reason: str                   # on_call | returning | in_quarters | not_on_call | not_tied | off | not_in_rig
    until: float | None           # epoch s: when it ends by itself (None when off)


class FixRefused(Exception):
    """A fix (or a device's say) not taken. code: not_tied | no_phone | other_phone | wrong_unit | not_sharing |
    bad_fix | too_old | from_the_future | inaccurate | too_often | not_at_station. The message never carries a
    coordinate."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _jumped(a: dict, b: dict) -> bool:
    """b is farther from a than a rig could have gone between their times (with both fixes' accuracy as slack)."""
    metres = eta.haversine_km([a["lon"], a["lat"]], [b["lon"], b["lat"]]) * 1000.0
    slack = JUMP_SLACK_M + (a.get("accuracy") or 0.0) + (b.get("accuracy") or 0.0)
    return metres > slack + JUMP_MS * max(0.0, b["at"] - a["at"])


def _alone(method):
    """One at a time with the others that hold _home: a tap or a revoke waits for a fix being looked at, so the fix
    can't write back what they drop."""
    @functools.wraps(method)
    def held(self, *a):
        with self._home:
            return method(self, *a)
    return held


def _metres(pos: dict, houses: list) -> float:
    """From the nearest of these [lon, lat]."""
    return min(eta.haversine_km([pos["lon"], pos["lat"]], ll) for ll in houses) * 1000.0


def _to_edge(pos: dict, geometry: dict) -> float:
    """Metres from a fix to a boundary's nearest edge."""
    ky = area_circles.M_PER_DEG
    kx = ky * math.cos(math.radians(pos["lat"]))
    best = math.inf
    for ring in area_circles.rings(geometry):
        q = [((p[0] - pos["lon"]) * kx, (p[1] - pos["lat"]) * ky) for p in ring]
        for (x1, y1), (x2, y2) in zip(q, q[1:] + q[:1]):
            dx, dy = x2 - x1, y2 - y1
            t = max(0.0, min(1.0, -(x1 * dx + y1 * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
            best = min(best, math.hypot(x1 + t * dx, y1 + t * dy))
    return best


class Departures:
    """A phone at a firehouse, and leaving it (#1384; the rig choice's too, follow.py). The runs of fixes are in memory
    only: a departure this hub didn't see is none. key: whose run this is; who: the (person, device) it must stay."""

    def __init__(self):
        self.first: dict = {}          # key -> (*who, time): the first of a run of fixes at the firehouse
        self.last_near: dict = {}      # ... the latest one near it
        self.away: dict = {}           # ... the first of a run away from it

    def forget(self, key) -> None:
        for runs in (self.first, self.last_near, self.away):
            runs.pop(key, None)

    def drop(self, whose) -> None:
        for runs in (self.first, self.last_near, self.away):
            for key in [k for k, v in runs.items() if whose(v[:2])]:
                del runs[key]

    @staticmethod
    def run(runs: dict, key, who: tuple, at: float, not_before: float) -> float | None:
        """One more fix of a run: the run's first time once there are FOLLOW_FIXES (2) of them, else None."""
        first = runs.get(key)
        if (first is None or first[:2] != who or first[2] < not_before
                or at - first[2] > mapview.POSITION_MAX_AGE_S):
            runs[key] = (*who, at)
            return None
        # (the same fix sent again, its age worked out anew, is not a second one)
        return first[2] if at - first[2] >= FOLLOW_BETWEEN_S else None

    def seen(self, key, who: tuple, pos: dict, not_before: float, houses: list) -> float | None:
        """Not seen at the firehouse yet: the time of the first of the fixes there, once that settles it."""
        if _metres(pos, houses) > FOLLOW_AT_M:
            self.first.pop(key, None)
            return None
        first = self.run(self.first, key, who, pos["at"], not_before)
        if first is not None:
            self.first.pop(key, None)
            self.last_near[key] = (*who, pos["at"])
        return first

    def step(self, key, who: tuple, pos: dict, not_before: float, houses: list, mark: dict) -> tuple[dict, bool]:
        """A phone already seen there: (its mark with `seen` and `left` as they now are, is it away)."""
        at, metres = pos["at"], _metres(pos, houses)
        if metres <= FOLLOW_AWAY_M:
            gone = "left" in mark or key in self.away
            self.last_near[key] = (*who, at)
            self.away.pop(key, None)
            if metres <= FOLLOW_AT_M and gone:                  # back: it has not left
                mark = {**{k: v for k, v in mark.items() if k != "left"}, "seen": at}
            return mark, False
        left = self.run(self.away, key, who, at, not_before)
        if left is None:
            return mark, False
        near = self.last_near.get(key)
        if "left" not in mark and near and near[:2] == who and 0 <= left - near[2] <= FOLLOW_GAP_S:
            mark = {**mark, "left": left}
        return mark, True

    @staticmethod
    def counts(mark: dict, went: float | None) -> str | None:
        """THE rule for whether a phone that is away from the firehouse counts as the rig's, and why; None: it doesn't.
        went: when the rig went en route (None: not yet, or not the call to go by). Both ways here start with a phone
        seen at the firehouse (`mark`); another way in belongs here.

        "left_with_it"   the hub's own finding. Only an en route time says (on scene alone doesn't say when it left),
                         read afresh each time: one entered later, and earlier than the phone got there, is late
        "their_word"     their "I'm in the rig" (`tap`); already out (#1401), that alone, without `seen`
        "on_duty_moved"  on duty at its firehouse (#1401), and moving away from it (`moved`) as the rig went out"""
        if (went is not None and "left" in mark and mark.get("seen", went + 1) <= went
                and abs(mark["left"] - went) <= FOLLOW_WENT_OUT_S):
            return "left_with_it"
        if went is not None and "moved" in mark and 0 <= mark["moved"] - went <= FOLLOW_WENT_OUT_S:
            return "on_duty_moved"
        return "their_word" if mark.get("tap") else None


class Rigs:
    Refused = FixRefused          # for sizeup/api/v1, which imports nothing of the CAD

    def __init__(self, cad):
        self.cad = cad
        self._home = threading.RLock()                      # the trips ended at home: read, changed, written as one
        self._lock = threading.Lock()                       # the three dicts below; never held over a database read
        # (unit, source) -> (position, the sign-in's email, its device)
        self._held: dict[tuple[str, str], tuple[dict, str, str]] = {}
        self._arrived: dict[str, float] = {}                # unit -> when its last fix arrived (our clock)
        self._jump: dict[str, dict] = {}                    # unit -> a refused jump, waiting for a second to agree
        self._forgot: dict[str, int] = {}                   # email -> how often dropped (a take() under way sees it)
        self._near: dict[tuple, tuple] = {}                 # (unit, email) -> (the clear's time, fixes in a row at its station)
        self._runs = Departures()                           # by unit, who: (email, device)
        self.choice = None                                  # follow.Follow, with `response_location`
        # already out (#1401), set by the API's wiring; off and empty, nothing below is ever looked at
        self.already_out = lambda: False                    # the `rig_already_out` feature
        self.duty = lambda person: None                     # their duty {on, until, place}
        self.district = lambda: []                          # the boundaries around us, GeoJSON geometries
        self.family = lambda incident: {incident}           # every card of that call
        self._unseen: dict[str, tuple] = {}                 # unit -> (fix, email, device) of a phone not counted: served
        self._asking: dict[tuple, float] = {}               # (email or person, device, unit) -> first "ask"
        self._moving: dict[tuple, tuple] = {}               # key -> (*who, at, metres, start metres, slack)
        self._done: tuple | None = None                     # (state_rev, {unit id: the clear's time}) as read from meta
        self._epoch = 0                                     # moves with every Settings change (prune): see keep()
        self._rows: tuple | None = None                     # (key, units by name, open incidents, clears, quarters)

    # -- who and when -------------------------------------------------------------------------------------------

    def enabled(self) -> bool:
        return self.cad.settings.section(SECTION).get("on") is True

    def ties(self) -> dict[str, str]:
        """unit -> the sign-in email tied to it: active people with a sign-in only."""
        return {r["rig_unit"]: r["email"] for r in self.cad.store.q(
            "SELECT rig_unit, email FROM operators WHERE rig_unit != '' AND active = 1 AND email != ''")}

    def unit_of(self, email: str) -> str | None:
        email = (email or "").strip().lower()
        if not email:
            return None
        r = self.cad.store.one("SELECT rig_unit FROM operators WHERE email = ? AND active = 1 AND rig_unit != ''", (email,))
        return r["rig_unit"] if r else None

    def _tied(self) -> dict[str, tuple[str, str, str]]:
        """unit -> (email, the chosen device or '', the call "not in the rig" was said on or '')."""
        return {r["rig_unit"]: (r["email"], r["rig_phone"], r["rig_out"]) for r in self.cad.store.q(
            "SELECT rig_unit, email, rig_phone, rig_out FROM operators WHERE rig_unit != '' AND active = 1 AND email != ''")}

    def phone_of(self, unit: str) -> str | None:
        t = self._tied().get(unit)
        return (t[1] or None) if t else None

    def keep(self, unit: str, at: float | None = None) -> str | None:
        """For what is worked out from a fix (routes.py): whose it is while it may be kept, else None. The answer
        changes with another device, a drop, a Settings change and a new assignment, so nothing outlives any of them.
        at: only if the fix of that time is still the one held (a choice changed since it was read: None)."""
        epoch, dropped = self._epoch, dict(self._forgot)          # read first: a change after this shows next time
        t = self._tied().get(unit)
        if (t is None or not t[1] or not self.cad.may_write() or not self.sharing(unit).on
                or not self._counting(unit, t[0], t[1])):
            return None
        if at is not None:
            with self._lock:
                held = self._held.get((unit, SOURCE))
            if held is None or held[0]["at"] != at or held[1:] != t[:2]:
                return None
        r = self.cad.store.one("SELECT MAX(a.id) AS id FROM assignments a JOIN units u ON u.id = a.unit_id "
                               "WHERE u.name = ?", (unit,))
        return f"{epoch} {dropped.get(t[0], 0)} {r['id']} {t[0]} {t[1]}"

    # -- the chosen device --------------------------------------------------------------------------------------

    def _row(self, email: str) -> dict | None:
        email = (email or "").strip().lower()
        return self.cad.store.one("SELECT id, name, email, rig_unit, rig_phone, rig_out FROM operators WHERE email = ? "
                                  "AND active = 1 AND rig_unit != ''", (email,)) if email else None

    def _write(self, row: dict, column: str, value: str, what: str, old: str, new: str, was: str | None = None) -> None:
        """One choice saved and audited (never the device's id). A standby hub: FencedWrite, nothing written."""
        settings, now = self.cad.settings, self.cad.store.clock()
        with self.cad.store.tx() as db:
            done = db.execute(f"UPDATE operators SET {column} = ?, updated_at = ? WHERE id = ?"
                              + (f" AND {column} = ?" if was is not None else ""),
                              (value, now, row["id"], *(() if was is None else (was,)))).rowcount
            if not done:
                return
            settings._audit(db, now, settings.recorded(row["name"], row["email"]), "users",
                            f"{row['name']} ({what})", old, new)

    def _chosen(self, email: str, device: str) -> dict:
        """The tie, when `device` is its chosen one; else FixRefused."""
        row = self._row(email)
        if row is None:
            raise FixRefused("not_tied", "this sign-in is not tied to a unit")
        if not row["rig_phone"]:
            raise FixRefused("no_phone", f"no phone chosen for {row['rig_unit']}")
        if device != row["rig_phone"]:
            raise FixRefused("other_phone", f"another phone stands in for {row['rig_unit']}")
        return row

    @_alone
    def choose_phone(self, email: str, device: str) -> None:
        if not isinstance(device, str) or not 0 < len(device) <= MAX_DEVICE_ID:
            raise ValueError("device: the device's id")
        row = self._row(email)
        if row is None:
            raise FixRefused("not_tied", "this sign-in is not tied to a unit")
        self._tapped(row["id"])                                 # first: no fix gets in between the tap and its time
        if row["rig_phone"] != device:
            self._drop(row["email"])                            # the other phone's place goes first
            self._unmark(row["id"])                             # ... and it must be seen at the firehouse itself
            self._write(row, "rig_phone", device, "rig phone", "chosen" if row["rig_phone"] else "",
                        "another phone" if row["rig_phone"] else "chosen")
        if row["rig_out"]:
            self._write(row, "rig_out", "", "rig sharing", "not in the rig", "on")
        self._said({**row, "rig_phone": device})

    @_alone
    def free_phone(self, email: str, device: str) -> None:
        row = self._row(email)
        if row is None or not device or row["rig_phone"] != device:
            return                                              # another of their devices: the rig's stays
        self._drop(row["email"])
        self._unmark(row["id"])
        self._write(row, "rig_phone", "", "rig phone", "chosen", "", was=device)

    @_alone
    def remove_phone(self, email: str) -> None:
        row = self._row(email)
        if row and row["rig_phone"]:
            self.free_phone(row["email"], row["rig_phone"])

    @_alone
    def not_in_rig(self, email: str, device: str) -> None:
        row = self._chosen(email, device)
        self._drop(row["email"])
        self._unmark(row["id"])
        r = self.cad.store.one("SELECT MAX(a.id) AS id FROM assignments a JOIN units u ON u.id = a.unit_id "
                               f"WHERE u.name = ? AND NOT {assumed('a')}", (row["rig_unit"],))
        mark = str(r["id"] or 0)
        if row["rig_out"] != mark:
            self._write(row, "rig_out", mark, "rig sharing", "on", "not in the rig")
        self._tapped(row["id"])

    def _taps(self) -> dict[str, float]:
        try:
            return {str(k): float(v) for k, v in json.loads(self.cad.store.meta_get(TAP_KEY) or "{}").items()}
        except (ValueError, TypeError, AttributeError):
            return {}

    def switched_on(self) -> None:
        """Settings is about to turn the switch on: a share of a call already open starts now."""
        self._tapped(SWITCHED)

    def _tapped(self, operator_id: int | str) -> None:
        with self._home:                                    # two taps at once: neither's time is lost
            self.cad.store.meta_put(TAP_KEY, json.dumps({**self._taps(), str(operator_id): self.cad.clock()}))

    def _not_before(self, operator_id: int, unit: str, reason: str, now: float) -> float:
        """The earliest a fix may have been taken: when this share started (the unit was put on the call, or on the one
        it is returning from), the person's last tap or the switch going on, whichever is latest, plus EARLY_SLACK_S."""
        units, _, clears, _ = self._board(now)
        u = units[unit]
        if reason == "on_call":
            # (one the full department rule added: from when something first said it was really on it)
            start = max(u.get("assigned_at") or u.get("status_at") or 0.0, u.get("firm_at") or 0.0)
        else:
            start = clears[u["id"]].get("assigned_at") or clears[u["id"]]["cleared_at"]
        taps = self._taps()
        return max(start or 0.0, taps.get(str(operator_id), 0.0), taps.get(SWITCHED, 0.0)) + EARLY_SLACK_S

    def _moved_on(self, unit_id: int, mark: int) -> bool:
        """Put on another call since that assignment: a newer one, on an incident none of the older ones are on."""
        return self.cad.store.one(
            "SELECT 1 AS x FROM assignments n WHERE n.unit_id = ? AND n.id > ? AND n.incident_id NOT IN "
            f"(SELECT incident_id FROM assignments o WHERE o.unit_id = ? AND o.id <= ?) AND NOT {assumed('n')} LIMIT 1",
            (unit_id, mark, unit_id, mark)) is not None

    def _board(self, now: float) -> tuple[dict, set, dict, dict]:
        """(units by name, the open incidents' ids, each unit's latest clear, when each last reported in quarters):
        read again only when the CAD changed."""
        store = self.cad.store
        q = self.cad.eta.quarters_status
        key = (store.state_rev, int(now // 60), q)
        got = self._rows
        if got is None or got[0] != key:
            since = self.cad.clock() - mapview.RECENT_S
            back = {r["unit_id"]: r["at"] for r in store.q(
                "SELECT unit_id, MAX(at) AS at FROM unit_history h WHERE new_status = ? AND at >= ? AND NOT EXISTS "
                # (not the full department rule taking an unmoved rig off: nobody reported it in quarters)
                "(SELECT 1 FROM full_rigs f JOIN assignments a ON a.id = f.assignment_id WHERE f.taken_at = h.at AND "
                "a.unit_id = h.unit_id) GROUP BY unit_id",
                (q, since))} if q else {}
            got = (key, {u["name"]: u for u in store.units()},
                   {r["id"] for r in store.q("SELECT id FROM incidents WHERE status IN ('queued', 'pending', 'active')")},
                   store.last_clears(since), back)
            self._rows = got
        return got[1:]

    def sharing(self, unit: str, now: float | None = None) -> Sharing:
        """May this unit's device location be used now? On while it is on an open call (ON_CALL_MAX_S at most) and on
        its way back from one, reached or not, until it is in quarters (the status, or its device at its station), the
        drive home plus the return margin, or RETURN_MAX_S after clearing (_way_home_s)."""
        return self._sharing(unit, self.cad.clock() if now is None else now, self.enabled(), self._tied())

    def arrived(self, unit_id: int, cleared_at: float) -> bool:
        """Its device brought it back to its station from that clear: no trip home is left to estimate (Cad.clears)."""
        return self._trips_ended().get(unit_id) == cleared_at

    def _trips_ended(self) -> dict[int, float]:
        store = self.cad.store
        with self._home:
            got, rev = self._done, store.state_rev
            if got is None or got[0] != rev:
                try:
                    doc = {int(k): float(v) for k, v in json.loads(store.meta_get(HOME_KEY) or "{}").items()}
                except (ValueError, TypeError, AttributeError):
                    doc = {}
                got = self._done = (rev, doc)
            return got[1]

    def _sharing(self, unit: str, now: float, on: bool, ties: dict) -> Sharing:
        if not on:
            return Sharing(False, "off", None)
        units, open_ids, clears, back = self._board(now)
        u = units.get(unit)
        if unit not in ties or u is None or mapview.is_placeholder(u, self.cad.lists):
            return Sharing(False, "not_tied", None)
        if self.choice is not None and self.choice.elsewhere(ties[unit][0], u["id"]):
            return Sharing(False, "getting_other", None)
        role = self.cad.lists.role(u["status"])
        out = ties[unit][2]                                 # "not in the rig": off until another call
        if out and not self._moved_on(u["id"], int(out)):
            return Sharing(False, "not_in_rig", None)
        if role == "oos":
            return Sharing(False, "not_on_call", None)
        if u.get("incident_id") in open_ids and role != "free" and not u.get("assumed"):
            since = u.get("assigned_at") or u.get("status_at")
            if since and now < since + ON_CALL_MAX_S:
                return Sharing(True, "on_call", since + ON_CALL_MAX_S)
            return Sharing(False, "not_on_call", None)
        q = self.cad.eta.quarters_status
        in_quarters = role == "free" and bool(q) and u["status"] == q
        clear = clears.get(u["id"])
        if clear is None or role == "onscene":
            return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)
        # back in quarters: its device said so, or the status has been since it cleared (not the release itself, #453),
        # whatever it says later
        if self.arrived(u["id"], clear["cleared_at"]) or (in_quarters and not mapview._released_with(u, clear)):
            return Sharing(False, "in_quarters", None)
        if back.get(u["id"], 0) > clear["cleared_at"] + mapview.QUARTERS_GRACE_S:
            return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)
        on_it = clear["cleared_at"] - (clear.get("assigned_at") or clear["cleared_at"])
        if on_it >= ON_CALL_MAX_S or (clear.get("enroute_at") is None and clear.get("onscene_at") is None
                                      and on_it <= TAKEN_BACK_S):
            # a call nobody closed until long after (its share ended then), or a unit put on it by mistake
            return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)
        until = clear["cleared_at"] + self._way_home_s(u, clear)
        if now < until:
            return Sharing(True, "returning", until)
        return Sharing(False, "in_quarters" if in_quarters else "not_on_call", None)

    def _way_home_s(self, unit: dict, clear: dict) -> float:
        """How long after clearing it may still be on its way back: the drive home plus the return margin (mapview's),
        RETURN_MAX_S at most; RETURN_MAX_S where there is no drive to estimate (it never reached the call, the call has
        no map point, or it has no home station)."""
        home = next((f["ll"] for f in self.cad.firehouses if f["name"] == unit.get("station")), None)
        if clear.get("onscene_at") is None or clear.get("lat") is None or clear.get("lon") is None or home is None:
            return RETURN_MAX_S
        return min(eta.return_window_s([clear["lon"], clear["lat"]], home, self.cad.eta), RETURN_MAX_S)

    # -- seen at the firehouse (#1384) --------------------------------------------------------------------------

    def _marks(self) -> dict:
        try:
            doc = json.loads(self.cad.store.meta_get(AT_KEY) or "{}")
            return doc if isinstance(doc, dict) else {}
        except (ValueError, TypeError):
            return {}

    def _mark_put(self, unit_id: int, mark: dict | None) -> None:
        if not self.cad.may_write():
            return
        with self._home:
            doc = self._marks()
            if mark is None and str(unit_id) not in doc:
                return
            doc.pop(str(unit_id), None)
            if mark is not None:
                doc[str(unit_id)] = mark
            self.cad.store.meta_put(AT_KEY, json.dumps(doc))

    def _unmark(self, operator_id: int) -> None:
        for unit_id, mark in self._marks().items():
            if isinstance(mark, dict) and mark.get("who") == operator_id:
                self._mark_put(int(unit_id), None)

    def _mark(self, unit: str, operator_id: int, device: str) -> dict | None:
        """This device's mark for the unit, while the share it was made in goes on; else None (anything that can't be
        told: None)."""
        u = self._board(self.cad.clock())[0].get(unit)
        mark = self._marks().get(str(u["id"])) if u else None
        try:
            if (mark["who"], mark["device"], mark["unit"]) != (operator_id, device, unit):
                return None
            if mark["at"] < self._taps().get(SWITCHED, 0.0) or not self._unbroken(u, float(mark["at"])):
                return None
        except (KeyError, TypeError, ValueError):
            return None
        return mark

    def _unbroken(self, u: dict, since: float) -> bool:
        """Has the unit's share gone on without a break since then? Read from the CAD, so that an end nobody was
        looking at (no fix in between, a handover) is still one. Whether it is on now is sharing()'s."""
        rows = self.cad.store.q(
            "SELECT a.assigned_at, a.enroute_at, a.onscene_at, a.cleared_at, i.lat, i.lon FROM assignments a "
            "JOIN incidents i ON i.id = a.incident_id WHERE a.unit_id = ? AND (a.cleared_at IS NULL OR a.cleared_at >= ?) "
            f"AND NOT {assumed('a')} ORDER BY a.assigned_at, a.id", (u["id"], since - RETURN_MAX_S))
        if not rows or rows[0]["assigned_at"] > since:
            return False
        clears = [r["cleared_at"] for r in rows if r["cleared_at"] is not None]
        for a, b in zip(rows, rows[1:] + [None]):
            end = a["cleared_at"]
            if (end if end is not None else self.cad.clock()) - a["assigned_at"] >= ON_CALL_MAX_S:
                return False
            if b is None or b["assigned_at"] <= since or end is None or b["assigned_at"] <= end:
                continue
            unmoved = (a["enroute_at"] is None and a["onscene_at"] is None and end - a["assigned_at"] <= TAKEN_BACK_S)
            if unmoved or b["assigned_at"] - end >= self._way_home_s(u, a):
                return False                                    # it was home (or never left) before the next call
        q = self.cad.eta.quarters_status
        for r in self.cad.store.q(
                "SELECT new_status, at FROM unit_history h WHERE unit_id = ? AND at > ? AND NOT EXISTS (SELECT 1 FROM "
                "full_rigs f JOIN assignments a ON a.id = f.assignment_id WHERE f.taken_at = h.at AND "
                "a.unit_id = h.unit_id)", (u["id"], since)):
            if self.cad.lists.role(r["new_status"]) == "oos":
                return False
            if q and r["new_status"] == q and not any(abs(r["at"] - c) <= mapview.QUARTERS_GRACE_S for c in clears):
                return False                                    # reported back in quarters
        return True

    def _counting(self, unit: str, email: str, device: str) -> bool:
        row = self._row(email)
        mark = self._mark(unit, row["id"], device) if row else None
        return bool(mark and mark.get("counts") is True)

    def _assignment(self, unit_id: int) -> dict | None:
        """The one it is on, else the one it is coming back from; `out`: when it went en route, else on scene."""
        r = self.cad.store.one(
            "SELECT a.incident_id, a.assigned_at, a.enroute_at, a.onscene_at FROM assignments a WHERE a.unit_id = ? "
            f"AND NOT {assumed('a')} ORDER BY a.cleared_at IS NULL DESC, a.assigned_at DESC, a.id DESC LIMIT 1",
            (unit_id,))
        if r is None:
            return None
        return {**r, "out": r["enroute_at"] if r["enroute_at"] is not None else r["onscene_at"]}

    def _arrive(self, unit: str, row: dict, pos: dict, not_before: float, now: float) -> bool:
        """Does the chosen device stand for the unit with this fix? Follows it from the firehouse until it does."""
        u = self._board(now)[0][unit]
        mark = self._mark(unit, row["id"], row["rig_phone"])
        if mark and mark.get("counts") is True:
            return True
        a = self._assignment(u["id"])
        if a is None:
            return False
        if mark and mark.get("call") != a["assigned_at"]:       # another call before it ever counted
            mark = None
        who = (row["email"], row["rig_phone"])
        houses = [f["ll"] for f in self.cad.firehouses if not u.get("station") or f["name"] == u["station"]]
        if not houses:
            return False
        if mark is None:
            self._mark_put(u["id"], None)                       # (an ended share's, or an earlier call's)
            self._runs.last_near.pop(unit, None)
            self._runs.away.pop(unit, None)
            first = self._runs.seen(unit, who, pos, not_before, houses)
            made = {"who": row["id"], "device": row["rig_phone"], "unit": unit, "call": a["assigned_at"], "at": now}
            if first is not None:
                self._mark_put(u["id"], {**made, "counts": False, "seen": first})
            elif (self.already_out() and a["enroute_at"] is not None and self.duty_at(str(row["id"]), u) == "here"
                  and self.near(pos, None)):
                if at := self.moved((row["email"], row["rig_phone"]), who, pos, a["enroute_at"], houses[0]):
                    why = self._runs.counts({"moved": at}, a["enroute_at"])
                    self._mark_put(u["id"], {**made, "counts": True, "why": why})
                    return True
            return False
        now_mark, away = self._runs.step(unit, who, pos, not_before, houses, mark)
        if now_mark != mark:
            self._mark_put(u["id"], now_mark)
        why = self._runs.counts(now_mark, a["enroute_at"]) if away and a["out"] is not None else None
        if why is None:
            return False
        self._mark_put(u["id"], {**now_mark, "counts": True, "why": why})
        return True

    def _said(self, row: dict) -> None:
        """The person's tap on their chosen phone: their word, when the phone was seen at the firehouse and the rig is
        out. (At any other time it says nothing.)"""
        unit = row["rig_unit"]
        u = self._board(self.cad.clock())[0].get(unit)
        mark = self._mark(unit, row["id"], row["rig_phone"]) if u else None
        a = self._assignment(u["id"]) if mark else None
        if a and a["out"] is not None and mark.get("call") == a["assigned_at"]:
            self._mark_put(u["id"], {**mark, "tap": True})

    # -- already out in the rig (#1401) --------------------------------------------------------------------------

    def near(self, pos: dict, call_ll: list | None) -> bool:
        """Within FOLLOW_NEAR_M of the call, or of our district (our firehouses where none is drawn)."""
        houses = [f["ll"] for f in self.cad.firehouses]
        if call_ll is not None and _metres(pos, [call_ll]) <= FOLLOW_NEAR_M:
            return True
        shapes = self.district()
        home = area_circles.around(shapes, *houses[0]) if shapes and houses else None
        if home is None:
            return bool(houses) and _metres(pos, houses) <= FOLLOW_NEAR_M
        return area_circles.contains(home, pos["lon"], pos["lat"]) or _to_edge(pos, home) <= FOLLOW_NEAR_M

    def duty_at(self, person: str, u: dict) -> str | None:
        """"here": on duty at this rig's firehouse (any of ours for a rig without one), "elsewhere": on duty, not
        there; None: not on duty, not for long enough to count, or automatic and they have left."""
        try:
            d = self.duty(person)
        except Exception as e:  # noqa: BLE001 - duty never costs a fix or a snapshot
            self.cad.log(f"rigs: duty: {type(e).__name__}")
            return None
        if not d or not d["on"] or d.get("left") or (d["until"] is not None and d["until"] - self.cad.clock() < FOLLOW_DUTY_LEFT_S):
            return None
        ours = [f for f in self.cad.firehouses if not u.get("station") or f["name"] == u["station"]]
        place = d.get("place")
        here = bool(place) and any(place["id"] == f.get("id") or place["name"] == f["name"] for f in ours)
        return "here" if here else "elsewhere"

    def rolling(self, u: dict, cards: set[int]) -> bool:
        """En route or on scene on this call (`cards`) now; moved from one of its cards to another, it still is."""
        marks = ",".join("?" * len(cards))
        return bool(self.cad.store.one(
            f"SELECT 1 AS x FROM assignments a JOIN assignments b ON b.unit_id = a.unit_id AND b.incident_id IN ({marks}) "
            "AND (b.cleared_at IS NULL OR b.cleared_at >= a.assigned_at - 1.0) "
            "AND (b.enroute_at IS NOT NULL OR b.onscene_at IS NOT NULL) "
            f"WHERE a.unit_id = ? AND a.cleared_at IS NULL AND a.incident_id IN ({marks}) "
            f"AND NOT {assumed('a')} AND NOT {assumed('b')}", (*cards, u["id"], *cards)))

    def out_before(self, u: dict, cards: set[int]) -> bool:
        """Was the unit already out when it was put on this call (`cards`), or, not put on it, is it out now: "out at"
        or "enroute to", or gone to another call (en route or on scene there, not only dispatched) and not home yet."""
        store, marks = self.cad.store, ",".join("?" * len(cards))
        a = store.one(f"SELECT a.assigned_at FROM assignments a WHERE a.unit_id = ? AND a.incident_id IN ({marks}) "
                      f"AND NOT {assumed('a')} ORDER BY a.assigned_at", (u["id"], *cards))    # the first time
        at, status = (a["assigned_at"] if a else self.cad.clock()), u["status"]
        if a is not None:
            h = store.one("SELECT old_status FROM unit_history WHERE unit_id = ? AND at >= ? ORDER BY at, id LIMIT 1",
                          (u["id"], at - 1.0))
            status = h["old_status"] if h else status
        if status in OUT_CODES:
            return True
        p = store.one(
            "SELECT a.assigned_at, a.enroute_at, a.onscene_at, a.cleared_at, i.lat, i.lon FROM assignments a JOIN "
            f"incidents i ON i.id = a.incident_id WHERE a.unit_id = ? AND a.assigned_at < ? AND a.incident_id NOT IN "
            f"({marks}) AND (a.enroute_at IS NOT NULL OR a.onscene_at IS NOT NULL) AND NOT {assumed('a')} "
            "ORDER BY a.assigned_at DESC", (u["id"], at, *cards))
        if p is None:
            return False
        end = p["cleared_at"]
        if end is None or end >= at:
            return True
        if at - end >= self._way_home_s(u, p):
            return False
        q = self.cad.eta.quarters_status
        return not (q and store.one("SELECT 1 AS x FROM unit_history WHERE unit_id = ? AND new_status = ? AND at > ? "
                                    "AND at < ?", (u["id"], q, end + mapview.QUARTERS_GRACE_S, at)))

    def offer(self, key: tuple, person: str, u: dict, pos: dict, call_ll: list | None, cards: set[int]) -> str | None:
        """What to offer a phone never seen at the firehouse, from its newest place: "ask", "open", "too_far"; None:
        nothing (no fresh place, the rig not out, or another phone gives its place from elsewhere). A rig only dispatched
        is still in the bay: nobody is out in it, and a crew that is there is seen by the firehouse rule."""
        now = self.cad.clock()
        if mapview.stale_position(pos, now):
            return None
        before = self.out_before(u, cards)
        if not (before or self.rolling(u, cards)):
            return None
        if any(_metres(pos, [[o["lon"], o["lat"]]]) > FOLLOW_APART_M for o in self._given(u["name"], key)):
            return None
        if not self.near(pos, call_ll):
            return "too_far"
        if self.duty_at(person, u) != "elsewhere" and not before:
            return "open"
        with self._lock:
            since = self._asking.setdefault((*key, u["name"], min(cards)), now)
        return "ask" if now - since <= FOLLOW_ASK_S else "open"

    def _given(self, unit: str, key: tuple) -> list[dict]:
        """The places that unit has from elsewhere than `key`. Only its own are looked at, however many phones share."""
        now = self.cad.clock()
        with self._lock:
            held = [(k, v) for k, v in self._held.items() if k[0] == unit]
        out = [pos for (_, source), (pos, email, device) in held if now - pos["at"] <= mapview.POSITION_MAX_AGE_S
               and (source != SOURCE or (email, device) != key and self._counting(unit, email, device))]
        return out + (self.choice.in_rig(unit, key) if self.choice is not None else [])

    def moved(self, key, who: tuple, pos: dict, went: float, house: list) -> float | None:
        """Moving away from the firehouse as the rig goes out: fixes each farther from it than the one before, from
        after `went` and at most FOLLOW_WENT_OUT_S after. The time of the one that is FOLLOW_MOVED_M farther than the
        first (their accuracies allowed for), else None. The first is within FOLLOW_DUTY_FROM_M of the firehouse."""
        at, metres, acc = pos["at"], _metres(pos, [house]), pos.get("accuracy") or 0.0
        if not went <= at <= went + FOLLOW_WENT_OUT_S:
            return None
        with self._lock:
            run = self._moving.get(key)
            if (run is None or run[:2] != who or metres <= run[3] or at - run[2] > FOLLOW_GAP_S):
                if metres > FOLLOW_DUTY_FROM_M:
                    self._moving.pop(key, None)
                    return None
                self._moving[key] = (*who, at, metres, at, metres, acc)
                return None
            _, _, _, _, start, base, slack = run
            self._moving[key] = (*who, at, metres, start, base, slack)
        return at if at - start >= FOLLOW_BETWEEN_S and metres - base >= FOLLOW_MOVED_M + slack + acc else None

    def _age_unseen(self) -> None:
        """A place held to measure an offer is of no use once stale: gone. Memory only."""
        now = self.cad.clock()
        with self._lock:
            for unit in [k for k, v in self._unseen.items() if mapview.stale_position(v[0], now)]:
                del self._unseen[unit]

    def _forget_out(self, whose) -> None:
        """What is held in memory for #1401, of those `whose` (email or person, device) names: gone."""
        with self._lock:
            for unit in [k for k, v in self._unseen.items() if whose(v[1:])]:
                del self._unseen[unit]
            for runs in (self._moving,):
                for key in [k for k, v in runs.items() if whose(v[:2])]:
                    del runs[key]
            for key in [k for k in self._asking if whose(k[:2])]:
                del self._asking[key]

    def offer_tied(self, email: str, device: str) -> str | None:
        """offer() for the tie's chosen phone, while its unit is on an open call and it was not seen there on it."""
        if not self.already_out() or not self.enabled():
            return None
        self._age_unseen()
        row = self._row(email)
        if row is None or not device or row["rig_phone"] != device:
            return None
        unit = row["rig_unit"]
        share = self.sharing(unit)
        u = self._board(self.cad.clock())[0].get(unit)
        if u is None or not share.on or share.reason != "on_call":
            with self._lock:
                self._unseen.pop(unit, None)                    # no share to offer anything in
            return None
        a = self._assignment(u["id"])
        mark = self._mark(unit, row["id"], device)
        if a is None or (mark and (mark.get("counts") is True or mark.get("call") == a["assigned_at"])):
            return None
        with self._lock:
            held = self._unseen.get(unit)
        if held is None or held[1:] != (row["email"], device):
            return None
        i = self.cad.store.one("SELECT lat, lon FROM incidents WHERE id = ?", (a["incident_id"],))
        call_ll = [i["lon"], i["lat"]] if i and i["lat"] is not None and i["lon"] is not None else None
        person = str(row["id"])
        return self.offer((row["email"], device), person, u, held[0], call_ll, self.family(a["incident_id"]))

    @_alone
    def say_already_out(self, email: str, device: str) -> None:
        """The yes to "Are you in <rig> now?": taken only if it would be offered now; else nothing changes."""
        if self.offer_tied(email, device) not in ("ask", "open"):
            return
        row = self._row(email)
        unit = row["rig_unit"]
        u = self._board(self.cad.clock())[0][unit]
        a = self._assignment(u["id"])
        mark = {"who": row["id"], "device": device, "unit": unit, "call": a["assigned_at"], "at": self.cad.clock(),
                "tap": True}
        self._mark_put(u["id"], {**mark, "counts": True, "why": self._runs.counts(mark, None)})
        with self._lock:
            held = self._unseen.pop(unit, None)
            if held is not None:
                self._held[(unit, SOURCE)] = held

    # -- fixes in -----------------------------------------------------------------------------------------------

    def take(self, fix: dict, by: str, device: str) -> dict:
        """One fix {unit?, lat, lon, at (epoch s), heading?, speed?, accuracy? (metres)} from the device signed in as
        `by` (a verified email), `device` its id (the chosen one) -> the position kept {lat, lon, at, source, heading?, speed?, accuracy?}."""
        now = self.cad.clock()
        email = (by or "").strip().lower()
        forgot = self._forgot.get(email, 0)
        row = self._chosen(email, device)
        unit = row["rig_unit"]
        if not isinstance(fix, dict):
            raise FixRefused("bad_fix", "a fix is an object")
        if fix.get("unit") not in (None, unit):
            raise FixRefused("wrong_unit", f"this sign-in is tied to {unit}")
        share = self.sharing(unit, now)
        if not share.on or not self.cad.may_write():        # a fenced (standby) task takes nothing
            with self._lock:
                self._unseen.pop(unit, None)
            raise FixRefused("not_sharing", f"{unit} is not sharing its location ({share.reason})")
        pos = self._clean(fix, unit, now)
        not_before = self._not_before(row["id"], unit, share.reason, now)
        if pos["at"] < not_before:
            raise FixRefused("too_old", "taken before this sharing began")
        with self._home:                                        # (_alone: from the look to the mark's write)
            if self._forgot.get(email, 0) != forgot:
                raise FixRefused("not_sharing", f"{unit} is not sharing its location")
            row = self._chosen(email, device)                   # as they are now: a tap may have just gone by
            if not self.sharing(unit, now).on:
                raise FixRefused("not_sharing", f"{unit} is not sharing its location")
            counts = self._arrive(unit, row, pos, not_before, now)
        if not counts:                                          # nothing but the mark changes: it ends no trip either
            if self.already_out():                              # held to measure the distance, served to no one
                with self._lock:
                    if self._forgot.get(email, 0) == forgot:
                        self._unseen[unit] = (pos, email, device)
            raise FixRefused("not_at_station", f"{unit}: this phone has not been at the firehouse on this call yet")
        with self._lock:
            if self._forgot.get(email, 0) != forgot:        # its device was revoked while this was being checked
                raise FixRefused("not_sharing", f"{unit} is not sharing its location")
            last = self._arrived.get(unit)
            if last is not None and 0 <= now - last < MIN_ARRIVAL_S:
                raise FixRefused("too_often", f"at most one fix every {MIN_ARRIVAL_S:g} s")
            held = self._held.get((unit, SOURCE))
            prior = held[0] if held and held[1:] == (email, device) and now - held[0]["at"] <= mapview.POSITION_MAX_AGE_S else None
            if prior and pos["at"] <= prior["at"]:
                raise FixRefused("too_old", "older than the fix already here")
            self._arrived[unit] = now
            if prior and _jumped(prior, pos):
                # one wild fix is refused; a second that agrees with it means the one kept was the wrong one
                seen = self._jump.get(unit)
                if seen is None or pos["at"] <= seen["at"] or _jumped(seen, pos):
                    self._jump[unit] = pos
                    raise FixRefused("bad_fix", "too far from the last fix for the time between them")
            self._jump.pop(unit, None)
            self._held[(unit, SOURCE)] = (pos, email, device)
        if share.reason == "returning":
            self._at_home(unit, email, pos, now)
        else:
            self._left_station(unit)
        return dict(pos)

    def _left_station(self, unit: str) -> None:
        for key in [k for k in self._near if k[0] == unit]:
            del self._near[key]

    def _at_home(self, unit: str, email: str, pos: dict, now: float) -> None:
        """A device at its own station is in quarters, whatever the status says: on the way back, HOME_FIXES in a row
        there end that trip (one wild fix doesn't). Never on an open call. No home station: the time cap stands."""
        units, _, clears, _ = self._board(now)
        u = units[unit]
        clear = clears.get(u["id"])
        home = next((f["ll"] for f in self.cad.firehouses if f["name"] == u.get("station")), None)
        if not clear or home is None or eta.haversine_km([pos["lon"], pos["lat"]], home) > mapview.AT_HOME_KM:
            self._near.pop((unit, email), None)
            return
        was = self._near.get((unit, email))                 # per phone: two in one rig may take turns
        n = was[1] + 1 if was and was[0] == clear["cleared_at"] else 1
        self._near[unit, email] = (clear["cleared_at"], n)
        if n < HOME_FIXES:
            return
        with self._home:                                    # two rigs home at once: neither's mark is lost
            self._done = None
            ended = dict(self._trips_ended())
            ended[u["id"]] = clear["cleared_at"]
            self.cad.store.meta_put(HOME_KEY, json.dumps(ended))
            self._done = None
        with self._lock:
            self._held.pop((unit, SOURCE), None)
            self._left_station(unit)
        self._mark_put(u["id"], None)
        raise FixRefused("not_sharing", f"{unit} is not sharing its location (in_quarters)")

    def _clean(self, fix: dict, unit: str, now: float) -> dict:
        raw = {k: fix.get(k) for k in ("lat", "lon", "at")}
        try:
            _, pos = mapview.ingest(dict(raw, unit=unit, source=SOURCE))
        except ValueError as e:
            raise FixRefused("bad_fix", str(e)) from None
        if pos["at"] - now > mapview.POSITION_FUTURE_S:
            raise FixRefused("from_the_future", "the fix's time is ahead of the hub's: check the device's clock")
        if now - pos["at"] > mapview.POSITION_MAX_AGE_S:
            raise FixRefused("too_old", "the fix is too old (or the device's clock is behind)")
        acc = fix.get("accuracy")
        if acc is not None:
            if not mapview._num(acc) or acc < 0:            # iOS: a negative accuracy is no location at all
                raise FixRefused("bad_fix", "accuracy: metres, 0 or more")
            if acc > MAX_ACCURACY_M:
                raise FixRefused("inaccurate", f"accuracy worse than {MAX_ACCURACY_M:g} m")
            pos["accuracy"] = float(acc)
        pos["at"] = min(pos["at"], now)                     # a clock a little ahead: never fresher than now
        # an iPhone says -1 for an unknown course or speed: dropped, not the fix
        for k, hi in (("heading", 360), ("speed", mapview.MAX_SPEED_MS)):
            v = fix.get(k)
            if mapview._num(v) and 0 <= v <= hi:
                pos[k] = float(v)
        return pos

    def put(self, unit: str, position: dict) -> None:
        """Another source's latest fix for a unit (mapview.ingest's position). The sign-in's own go through take()."""
        source = position.get("source") or ""
        if source == SOURCE:
            raise ValueError("rig-login fixes come through take()")
        with self._lock:
            if (unit, source) in self._held or len(self._held) < MAX_HELD:
                self._held[(unit, source)] = (dict(position), "", "")

    # -- fixes out ----------------------------------------------------------------------------------------------

    def positions(self) -> dict[str, dict]:
        """unit -> its position: a fresh fix over a stale one, then the source order, then the newest. A fix that has
        aged out, or a sign-in's whose switch, tie or sharing is gone, is forgotten here."""
        if self._unseen:
            self._age_unseen()
        chosen = self.choice.positions() if self.choice is not None else {}
        if not self._held:
            return chosen
        now = self.cad.clock()
        with self._lock:
            held = list(self._held.items())
        if any(source == SOURCE for (_, source), _ in held):
            on, ties, leader = self.enabled(), self._tied(), self.cad.may_write()
        best: dict[str, tuple] = {}
        gone = []
        for key, value in held:
            (unit, source), (pos, email, device) = key, value
            if now - pos["at"] > mapview.POSITION_MAX_AGE_S or (source == SOURCE and not (
                    leader and ties.get(unit, ("", ""))[:2] == (email, device) and self._sharing(unit, now, on, ties).on
                    and self._counting(unit, email, device))):
                gone.append((key, value))
                continue
            order = (not mapview.stale_position(pos, now), RANK.get(source, FEED_RANK), pos["at"])
            if unit not in best or order > best[unit][0]:
                best[unit] = (order, {k: v for k, v in pos.items() if k != "accuracy"})
        if gone:
            with self._lock:
                for key, value in gone:
                    if self._held.get(key) is value:        # (not one taken since)
                        del self._held[key]
                        if key[1] == SOURCE:
                            self._jump.pop(key[0], None)
        return {**chosen, **{unit: pos for unit, (_, pos) in best.items()}}

    def prune(self) -> None:
        """A Settings change (the switch, a tie, a person): what may no longer be shared goes now."""
        if not self.enabled():
            self._forget_out(lambda who: True)
        self._rows, self._done = None, None
        self._epoch += 1
        self.positions()

    @_alone
    def forget(self, email: str) -> None:
        email = (email or "").strip().lower()
        self._drop(email)
        r = self.cad.store.one("SELECT id FROM operators WHERE email = ?", (email,)) if email else None
        if r:
            self._unmark(r["id"])

    def _drop(self, email: str) -> None:
        if not email:
            return
        self._forget_out(lambda who: who[0] == email)
        with self._lock:
            self._forgot[email] = self._forgot.get(email, 0) + 1
            for key in [k for k, v in self._held.items() if v[1] == email]:
                del self._held[key]
                self._jump.pop(key[0], None)
                self._near.pop((key[0], email), None)
            self._runs.drop(lambda who: who[0] == email)
