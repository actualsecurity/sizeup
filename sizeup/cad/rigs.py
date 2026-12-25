"""Where a rig's signed-in device says it is (GitHub #1285, temporary): the provider behind Cad.positions.

An admin ties one signed-in person to one unit (Settings > Users; the master switch there is off by default). That
person's app sends fixes; this module takes one only while the unit is on a call or on its way back, keeps the latest
per unit and source IN MEMORY (no track; no coordinates in the database, logs, audit or exports), and drops it the
moment any of that stops being true: every read checks the switch, the tie and sharing() again. A restart or a
handover forgets every fix, and the rigs are placed by status again (mapview.locate).

    unit_of(email)         the unit this sign-in is tied to, or None
    sharing(unit, now)     Sharing(on, reason, until): a pure read
    take(fix, by)          one fix from the device signed in as `by` -> the position kept, or FixRefused(code, message)
    put(unit, position)    another source's fix (a vendor feed; tests and dev: Cad._feed_position)
    positions()            {unit: position}: what Cad.positions returns
    forget(email)          drop this sign-in's fix now (its device was revoked)

It never writes anything, and a fix never moves a unit's status.
"""

from __future__ import annotations

import threading
from typing import NamedTuple

from sizeup.cad import eta, mapview

SECTION = "rig_location"          # Settings: {"on": true} (the master switch; absent: off)
SOURCE = mapview.RIG_LOGIN        # "rig-login"
RANK = {SOURCE: 0}                # the source order: any other source (a vendor's feed) is above the sign-in's
FEED_RANK = 1

ON_CALL_MAX_S = 6 * 3600.0        # an on-call share ends this long after the unit was put on the call, closed or not
RETURN_MAX_S = 3600.0             # ... a returning one this long after clearing at most (else the drive home + margin)
MIN_ARRIVAL_S = 2.0               # a unit's fixes are taken at most this often (by when they arrive here)
MAX_ACCURACY_M = 100.0            # a fix said to be less accurate than this is refused
JUMP_MS = 60.0                    # farther than this speed allows (plus JUMP_SLACK_M) since the last fix: a jump
JUMP_SLACK_M = 150.0
JUMP_HOLD_S = 30.0                # a jump replaces the fix kept only once nothing agreeing with that one has come for this long
MAX_HELD = 500                    # (units x sources: far more than a department has)


class Sharing(NamedTuple):
    on: bool
    reason: str                   # on_call | returning | in_quarters | not_on_call | not_tied | off
    until: float | None           # epoch s: when it ends by itself (None when off)


class FixRefused(Exception):
    """A fix not taken. code: not_tied | wrong_unit | not_sharing | bad_fix | too_old | from_the_future |
    inaccurate | too_often. The message never carries a coordinate."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code, self.message = code, message


def _jumped(a: dict, b: dict) -> bool:
    """b is farther from a than a rig could have gone between their times (with both fixes' accuracy as slack)."""
    metres = eta.haversine_km([a["lon"], a["lat"]], [b["lon"], b["lat"]]) * 1000.0
    slack = JUMP_SLACK_M + (a.get("accuracy") or 0.0) + (b.get("accuracy") or 0.0)
    return metres > slack + JUMP_MS * max(0.0, b["at"] - a["at"])


class Rigs:
    def __init__(self, cad):
        self.cad = cad
        self._lock = threading.Lock()                       # the three dicts below; never held over a database read
        self._held: dict[tuple[str, str], tuple[dict, str]] = {}   # (unit, source) -> (position, the sign-in's email)
        self._arrived: dict[str, float] = {}                # unit -> when its last fix arrived (our clock)
        self._kept_at: dict[str, float] = {}                # unit -> when the fix kept for it arrived
        self._jump: dict[str, dict] = {}                    # unit -> a refused jump, waiting for a second to agree
        self._forgot: dict[str, int] = {}                   # email -> how often forget() (a take() under way sees it)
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
                "SELECT unit_id, MAX(at) AS at FROM unit_history WHERE new_status = ? AND at >= ? GROUP BY unit_id",
                (q, since))} if q else {}
            got = (key, {u["name"]: u for u in store.units()},
                   {r["id"] for r in store.q("SELECT id FROM incidents WHERE status IN ('queued', 'pending', 'active')")},
                   store.recent_clears(since), back)
            self._rows = got
        return got[1:]

    def sharing(self, unit: str, now: float | None = None) -> Sharing:
        """May this unit's device location be used now? On while it is on an open call (ON_CALL_MAX_S at most) and on
        its way back from one (mapview.locate's "returning": until the in-quarters status, or the drive home plus the
        return margin, RETURN_MAX_S at most)."""
        return self._sharing(unit, self.cad.clock() if now is None else now, self.enabled(), self.ties())

    def _sharing(self, unit: str, now: float, on: bool, ties: dict) -> Sharing:
        if not on:
            return Sharing(False, "off", None)
        units, open_ids, clears, back = self._board(now)
        u = units.get(unit)
        if unit not in ties or u is None or mapview.is_placeholder(u, self.cad.lists):
            return Sharing(False, "not_tied", None)
        role = self.cad.lists.role(u["status"])
        if role == "oos":
            return Sharing(False, "not_on_call", None)
        if u.get("incident_id") in open_ids and role != "free":
            since = u.get("assigned_at") or u.get("status_at")
            if since and now < since + ON_CALL_MAX_S:
                return Sharing(True, "on_call", since + ON_CALL_MAX_S)
            return Sharing(False, "not_on_call", None)
        station = next((f for f in self.cad.firehouses if f["name"] == u.get("station")), None)
        clear = clears.get(u["id"])
        # reported in quarters since it cleared: that trip home is over, whatever its status says later
        if clear and back.get(u["id"], 0) > clear["cleared_at"] + mapview.QUARTERS_GRACE_S:
            return Sharing(False, "in_quarters" if u["status"] == self.cad.eta.quarters_status else "not_on_call", None)
        loc = mapview.locate(u, role, station, None, None, now, clear, self.cad.eta, self.cad.lists)
        if loc and loc["where"] in ("returning", "near"):
            until = min(loc["until"], loc["cleared_at"] + RETURN_MAX_S)
            if now < until:
                return Sharing(True, "returning", until)
        q = self.cad.eta.quarters_status
        return Sharing(False, "in_quarters" if role == "free" and q and u["status"] == q else "not_on_call", None)

    # -- fixes in -----------------------------------------------------------------------------------------------

    def take(self, fix: dict, by: str) -> dict:
        """One fix {unit?, lat, lon, at (epoch s), heading?, speed?, accuracy? (metres)} from the device signed in as
        `by` (a verified email) -> the position kept {lat, lon, at, source, heading?, speed?, accuracy?}."""
        now = self.cad.clock()
        email = (by or "").strip().lower()
        forgot = self._forgot.get(email, 0)
        unit = self.unit_of(email)
        if unit is None:
            raise FixRefused("not_tied", "this sign-in is not tied to a unit")
        if not isinstance(fix, dict):
            raise FixRefused("bad_fix", "a fix is an object")
        if fix.get("unit") not in (None, unit):
            raise FixRefused("wrong_unit", f"this sign-in is tied to {unit}")
        share = self.sharing(unit, now)
        if not share.on or not self.cad.may_write():        # a fenced (standby) task takes nothing
            raise FixRefused("not_sharing", f"{unit} is not sharing its location ({share.reason})")
        pos = self._clean(fix, unit, now)
        with self._lock:
            if self._forgot.get(email, 0) != forgot:        # its device was revoked while this was being checked
                raise FixRefused("not_sharing", f"{unit} is not sharing its location")
            last = self._arrived.get(unit)
            if last is not None and 0 <= now - last < MIN_ARRIVAL_S:
                raise FixRefused("too_often", f"at most one fix every {MIN_ARRIVAL_S:g} s")
            held = self._held.get((unit, SOURCE))
            prior = held[0] if held and held[1] == email and now - held[0]["at"] <= mapview.POSITION_MAX_AGE_S else None
            if prior and pos["at"] <= prior["at"]:
                raise FixRefused("too_old", "older than the fix already here")
            self._arrived[unit] = now
            if prior and _jumped(prior, pos):
                # one wild fix is refused. Later ones that agree with it take over only once the place kept has gone
                # quiet (JUMP_HOLD_S): then the one kept was the wrong one. So a second device on the same sign-in,
                # somewhere else, can't take the rig from one that keeps reporting.
                seen = self._jump.get(unit)
                agrees = seen is not None and pos["at"] > seen["at"] and not _jumped(seen, pos)
                if not agrees or now - self._kept_at.get(unit, now) < JUMP_HOLD_S:
                    self._jump[unit] = pos
                    raise FixRefused("bad_fix", "too far from the last fix for the time between them")
            self._jump.pop(unit, None)
            self._held[(unit, SOURCE)] = (pos, email)
            self._kept_at[unit] = now
        return dict(pos)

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
                self._held[(unit, source)] = (dict(position), "")

    # -- fixes out ----------------------------------------------------------------------------------------------

    def positions(self) -> dict[str, dict]:
        """unit -> its position: a fresh fix over a stale one, then the source order, then the newest. A fix that has
        aged out, or a sign-in's whose switch, tie or sharing is gone, is forgotten here."""
        if not self._held:
            return {}
        now = self.cad.clock()
        with self._lock:
            held = list(self._held.items())
        if any(source == SOURCE for (_, source), _ in held):
            on, ties, leader = self.enabled(), self.ties(), self.cad.may_write()
        best: dict[str, tuple] = {}
        gone = []
        for key, value in held:
            (unit, source), (pos, email) = key, value
            if now - pos["at"] > mapview.POSITION_MAX_AGE_S or (source == SOURCE and not (
                    leader and ties.get(unit) == email and self._sharing(unit, now, on, ties).on)):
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
        return {unit: pos for unit, (_, pos) in best.items()}

    def prune(self) -> None:
        """A Settings change (the switch, a tie, a person): what may no longer be shared goes now."""
        self._rows = None
        self.positions()

    def forget(self, email: str) -> None:
        email = (email or "").strip().lower()
        with self._lock:
            self._forgot[email] = self._forgot.get(email, 0) + 1
            for key in [k for k, (_, by) in self._held.items() if email and by == email]:
                del self._held[key]
                self._jump.pop(key[0], None)
