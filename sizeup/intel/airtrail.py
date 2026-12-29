"""An airport intel event's aircraft trail (the admin, after #1070: "maybe even a trail of start to end if they land
safely to show on history map ... track the plane live when we know which plane it was").

Each airport pack event with an aircraft on ADS-B (heard and matched, probable, or picked by a person) keeps that
aircraft's path, stored WITH the event (events.py intel_air_trails), so a past event shows the whole path after a
restart and after the Aircraft layer has let the aircraft go:

    start      from when the hub first saw it inside the radius (Settings > App > Console > General > Aircraft area): the layer's long
               history (sizeup/aircraft.py Track.hist, one point every HIST_SPACING_S) back-fills it when the event
               gets its aircraft; none in memory any more (a pick on an older event): from its fix at the event's time
    live       while the event is open it grows on every picture (engine.air_tick), written every TRAIL_SAVE_S
    frozen     at the event's end: "landed" (on the ground after flying, slowed to taxi speed), "left" (out of the
               radius, or not tracked for MISSING_S), "ended" (the event ended, expired or was dismissed), "lost" (its
               aircraft never seen in LOST_S): the trail as it is, never written again unless its aircraft changes
    bounded    TRAIL_POINTS at most: past that, the older half is thinned (every other point), so the start stays

Points are [t, lon, lat, alt] (alt in feet, "ground"). Pure arithmetic on the layer's reads and the event store's
trail calls; the engine holds the lock it is called under.
"""

from __future__ import annotations

TRAIL_POINTS = 720               # (sizeup/aircraft.py HIST_POINTS: 1 h at one point each 5 s)
TRAIL_SAVE_S = 15.0              # a live trail written at most this often (and at once when it freezes)
MISSING_S = 60.0                 # not tracked this long: it left (the layer drops a track after its DROP_S)
LOST_S = 300.0                   # an aircraft never seen since the event's start this long: lost
LANDED_KT = 40.0                 # on the ground at or under this: landed (the roll-out is kept)
STATES = ("live", "landed", "left", "ended", "lost")


def point(p) -> list:
    """A history point (feed time, lat, lon, alt, track, gs) as a trail's [t, lon, lat, alt]."""
    return [round(float(p[0]), 1), round(float(p[2]), 5), round(float(p[1]), 5), p[3] if len(p) > 3 else None]


def fix_point(fx: dict | None) -> list | None:
    if not isinstance(fx, dict) or not isinstance(fx.get("lat"), (int, float)) or not isinstance(fx.get("lon"), (int, float)):
        return None
    return [round(float(fx.get("at") or 0.0), 1), round(float(fx["lon"]), 5), round(float(fx["lat"]), 5), fx.get("alt")]


def bound(pts: list, cap: int = TRAIL_POINTS) -> list:
    """At most cap points: the older half thinned (every other one) until it fits; the first and the newest kept."""
    half = cap // 2
    while len(pts) > cap:
        pts = pts[:-half][::2] + pts[-half:]
    return pts


def grow(pts: list, hist: list) -> bool:
    """The history's points newer than the trail's last, added (in place); True when any was."""
    last = pts[-1][0] if pts else float("-inf")
    new = [point(p) for p in hist if round(float(p[0]), 1) > last]     # (as stored: never its last point again)
    pts.extend(new)
    return bool(new)


def seed(fx: dict | None, hist: list) -> list:
    """A new trail: the layer's history (back-filled from when it was first seen in the radius), with the event's fix
    first when the history starts after it (or there is none: a pick on an event whose aircraft is long gone)."""
    pts = [point(p) for p in hist]
    fp = fix_point(fx)
    if fp is not None and (not pts or pts[0][0] > fp[0] + 5.0):
        pts.insert(0, fp)
    return bound(pts)


def airborne(pts: list) -> bool:
    return any(p[3] not in (None, "ground") for p in pts)


def landed(now_ac: dict | None, pts: list) -> bool:
    if not now_ac or now_ac.get("alt") != "ground" or not airborne(pts):
        return False
    gs = now_ac.get("gs")
    return gs is None or float(gs) <= LANDED_KT


class AirTrails:
    """The live trails (event id -> {hex, pts, state, saved, missing}), on the event store's trail calls."""

    def __init__(self, events, log=print, missing_s: float = MISSING_S):
        self.events, self.log, self.missing_s = events, log, missing_s
        self._live: dict[int, dict] | None = None
        self._frozen: dict[int, str] = {}               # event id -> hex of a trail frozen for good (never read again)

    def live(self) -> dict[int, dict]:
        if self._live is None:                          # (a restart: the trails still growing, read back once)
            try:
                got = self.events.live_trails() if hasattr(self.events, "live_trails") else {}
            except Exception as e:  # noqa: BLE001 - none read back: they start again from the layer
                self.log(f"intel: air trails: {type(e).__name__}")
                got = {}
            self._live = {int(k): {**v, "saved": v.get("updated_at") or 0.0, "missing": None} for k, v in got.items()}
        return self._live

    def idle(self) -> bool:
        """No trail is growing: with no open airport event either, a picture has nothing to do."""
        return not self.live()

    def get(self, eid: int) -> dict | None:
        """The event's trail: the live one in memory, else the stored one."""
        t = self.live().get(int(eid))
        if t is not None:
            return {"hex": t["hex"], "pts": list(t["pts"]), "state": t["state"]}
        return self.events.trail(eid) if hasattr(self.events, "trail") else None

    def _save(self, eid: int, t: dict, now: float) -> None:
        try:
            self.events.trail_put(eid, t["hex"], t["pts"], t["state"], now)
            t["saved"] = now
        except Exception as e:  # noqa: BLE001 - written next time
            self.log(f"intel: air trail {eid}: {type(e).__name__}")

    def restart(self, eid: int, hex_: str, fx: dict | None, layer, now: float, open_: bool, end_at: float | None = None):
        """The event's aircraft is (now) this one: its trail from the start (a pick, a probable one). An event no longer
        open is frozen at once ("ended"), its history up to its end."""
        hist = _history(layer, hex_)
        if end_at is not None:
            hist = [p for p in hist if float(p[0]) <= end_at]
        t = {"hex": hex_, "pts": seed(fx, hist), "state": "live" if open_ else "ended", "saved": 0.0, "missing": None}
        self._frozen.pop(int(eid), None)
        if open_:
            self.live()[int(eid)] = t
        else:
            self.live().pop(int(eid), None)
        self._save(int(eid), t, now)

    def tick(self, evs, layer, now: float) -> list[int]:
        """Every open airport event with an aircraft on ADS-B: its trail grown, frozen at its end; an event no longer
        open: frozen "ended". One with .since (an airport alert's, sizeup/alert_aircraft.py): no history from before it.
        -> the ids whose trail froze."""
        live, froze = self.live(), []
        want = {}
        for ev in evs:
            hx = str((ev.aircraft or {}).get("hex") or "")
            if hx and ev.id is not None:
                want[int(ev.id)] = (ev, hx)
        for k in [k for k in self._frozen if k not in {int(e.id) for e in evs if e.id is not None}]:
            del self._frozen[k]                         # (no longer open: forgotten)
        for eid, (ev, hx) in want.items():
            if self._frozen.get(eid) == hx:
                continue                                # frozen for good: not read again
            t = live.get(eid)
            if t is None or t["hex"] != hx:
                stored = self.events.trail(eid) if hasattr(self.events, "trail") else None
                if stored is not None and stored["hex"] == hx and stored["state"] not in ("live", "ended"):
                    self._frozen[eid] = hx
                    continue                            # frozen already: the history trail, as it was
                # ("ended" while the event is open: its aircraft was taken back and is attributed again: the same
                # stored trail goes on, live)
                t = live[eid] = (stored and stored["hex"] == hx and {**stored, "state": "live", "saved": 0.0 if stored["state"] == "ended" else now,
                                                                       "missing": None}) or {
                    "hex": hx, "pts": seed((ev.aircraft or {}).get("fix"), _history(layer, hx, getattr(ev, "since", None))), "state": "live",
                    "saved": 0.0, "missing": None}
            changed = grow(t["pts"], _history(layer, hx, getattr(ev, "since", None)))
            if changed:
                t["pts"] = bound(t["pts"])
            now_ac = _now(layer, hx)
            state = "live"
            if now_ac is None:
                t["missing"] = t["missing"] or now
                if now - t["missing"] >= self.missing_s:
                    state = "left" if t["pts"] else ("lost" if now - ev.first_at >= LOST_S else "live")
            else:
                t["missing"] = None
                if now_ac.get("tracked") and not now_ac.get("in_radius") and t["pts"]:
                    state = "left"
                elif landed(now_ac, t["pts"]):
                    state = "landed"
            if state != "live":
                t["state"] = state
                live.pop(eid, None)
                self._frozen[eid] = hx
                froze.append(eid)
                self._save(eid, t, now)
            elif t["saved"] == 0.0 or (changed and now - t["saved"] >= TRAIL_SAVE_S):
                self._save(eid, t, now)
        for eid in [k for k in live if k not in want]:
            t = live.pop(eid)
            t["state"] = "ended"
            froze.append(eid)
            self._save(eid, t, now)
        return froze


def _history(layer, hex_: str, since: float | None = None) -> list:
    if layer is None or not hex_:
        return []
    try:
        return [p for p in layer.history(hex_) or [] if since is None or float(p[0]) >= since]
    except Exception:  # noqa: BLE001 - none: the trail as it is
        return []


def _now(layer, hex_: str) -> dict | None:
    if layer is None:
        return None
    try:
        return layer.aircraft_now(hex_)
    except Exception:  # noqa: BLE001
        return None


def shown(t: dict | None, cs: str = "", live: bool = False, sos: bool = False) -> list[dict]:
    """A trail as the maps draw it (intel-map.js trail, prealert-info.js): [{hex, cs, on, sos, pts: [[lon, lat]]}];
    sos: a confirmed emergency squawk's (#1081's red), else the plain one."""
    if not t or not t.get("pts"):
        return []
    return [{"hex": t["hex"], "cs": cs or t["hex"], "on": live, "sos": sos, "pts": [[p[1], p[2]] for p in t["pts"]]}]
