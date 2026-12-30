"""Where a rig with a live position is DRAWN (#1661): on the street, not in the building its phone is in.

Only the drawing. A marker keeps the fix in lat / lon (all that decides anything reads that); "spot" is added beside it
when the maps should draw it elsewhere: {ll: [lon, lat], heading (degrees true), on: "street_centre" (moving, in its
lane) | "street_edge" (standing, on the fix's side of the street) | "stopped" (held where it stopped, off any street),
estimated: False, off_m (from the fix), held? (the phone has left it), ahead? (moving: the street on from ll, for the
page to draw it on between fixes)}. No spot: drawn as reported (a lot, a driveway, a service road, far from any street,
in its own firehouse).

draw() is pure: one fix and what was known after the last one (State) -> (spot, State). Spots keeps the States, in
memory only, one a fix that is still on the map: nothing here is stored or logged.

A rig that drove and stopped stays where it stopped while its phone goes on at walking pace, until the phone drives
again or is too far from it to have walked (ON_FOOT_M). Standing rigs on one spot line up behind one another.
"""

from __future__ import annotations

import math
import threading
from dataclasses import dataclass, replace

from sizeup import roadgraph
from sizeup.cad import eta, mapview
from sizeup.cad.streetspot import LENGTH_M, _walk, bearing, edge_offset_m, metres, offset_m, turn

# How far from a street's centre line a fix is still taken to be on it: a phone's GPS beside and inside buildings is out
# by 10-30 m, and it may be a setback and part of a building's depth from the rig at the kerb (~20 m).
REACH_M = 45.0
INSIDE_REACH_M = 90.0       # a fix in a building: a rig is never in one, so farther (a school, a plant)
SERVICE_M = 10.0            # this near a service road, and nearer it than any street: on it
SERVICE_LEAD_M = 3.0
MOVE_MS = 2.0               # slower: standing (cadmap.js MIN_MS)
DRIVE_MS = 4.0              # this fast (9 mph) is driving, not walking or running
JUMP_M = 60.0               # a fix with no speed: driving only from a move this long too (GPS indoors wanders)
GUESS_M = 30.0              # ... and moving at all only from one this long
ON_FOOT_M = 400.0           # farther than this from where the rig stopped, the phone did not walk: released
OWN_HOUSE_M = 40.0          # this near its firehouse's point, or in the building over it: its own house
LANE_M = 1.5                # a moving rig: right of the centre line
HALF_RIG_M = 1.3            # a standing one: its side this far in from the kerb
AHEAD_M = 250.0             # the street given ahead of a moving rig, at most
STICKY_M = 15.0             # a street not joined to the one it was on has to be this much nearer
NEAR_M = (0.0, 3.0, 6.0)    # ... the same street; one joined to it; two along
HEADING_M = 25.0            # a street across the way it is heading: as though this much farther
GAP_M = 1.0                 # between rigs standing behind one another
ACROSS_M = 2.6              # farther apart across the street than this: side by side, not on one another


@dataclass(frozen=True)
class State:
    """What the last fix left behind."""
    at: float
    ll: tuple                       # the fix
    edge: int | None = None         # the street drawn on
    forward: bool = True            # ... facing its b end
    drove: bool = False             # driven since it was last parked or released
    anchor: tuple | None = None     # parked: the fix it stopped at
    spot: dict | None = None        # parked: where it stays
    since: float = 0.0              # standing since (who is in front)


def _side(ll, p, heading: float) -> float:
    """Metres ll is to the right of the line through p along heading."""
    a = math.radians(heading)
    east = (ll[0] - p[0]) * 111_320.0 * math.cos(math.radians(p[1]))
    north = (ll[1] - p[1]) * 110_574.0
    return east * math.cos(a) - north * math.sin(a)


def _along(g, e: int, i: int, forward: bool, p: list) -> list:
    """p, then the rest of edge e from segment i on, facing forward."""
    pts = g.ll(e)
    return [p, *(pts[i + 1:] if forward else pts[i::-1])]


def _stickiness(g, was: int):
    """edge -> how much farther it counts, by how it is joined to edge `was` (NEAR_M, STICKY_M)."""
    near = {was: NEAR_M[0]}
    front = [was]
    for cost in NEAR_M[1:]:
        nxt = []
        for f in front:
            for node in (g.ea[f], g.eb[f]):
                for code in g.adj[node]:
                    if code >> 1 not in near:
                        near[code >> 1] = cost
                        nxt.append(code >> 1)
        front = nxt
    keys = g.street_keys(was)

    def penalty(e: int) -> float:
        got = near.get(e, STICKY_M)
        return min(got, NEAR_M[1]) if keys & g.street_keys(e) else got
    return penalty


def _street(g, ll, prev: State | None, heading: float | None, moving: bool, inside: bool,
            driving: bool) -> tuple | None:
    """(edge, segment, the point on its centre line) a fix is drawn on; None: none (far, or on a service road)."""
    reach = INSIDE_REACH_M if inside else REACH_M
    x, y = g.to_xy(ll[0], ll[1])
    was = prev.edge if prev is not None and prev.edge is not None and prev.edge < g.m else None
    sticky = _stickiness(g, was) if was is not None else None
    best, service = None, math.inf
    for e in g.near_edges(x, y, reach):
        d, _, i, t = g._onto(g.xy(e), x, y)
        if d > reach:
            continue
        if g.ecls[e] == roadgraph.SERVICE:
            service = min(service, d)
            continue
        score = d
        if g.ecls[e] in roadgraph.HIGHWAY and (was is None or g.ecls[was] not in roadgraph.HIGHWAY):
            score += roadgraph.MOTORWAY_SNAP_M
        if sticky is not None:
            score += sticky(e)
        if moving and heading is not None:
            a = turn(heading, g.bearing(e, i))
            score += HEADING_M * min(a, 180.0 - a) / 90.0
        if best is None or (score, e) < (best[0], best[1]):
            best = (score, e, i, t, d)
    if not inside and not driving and service <= SERVICE_M and (best is None or service + SERVICE_LEAD_M < best[4]):
        return None
    if best is None:
        return None
    _, e, i, t, _ = best
    pts = g.ll(e)
    a, b = pts[i], pts[i + 1]
    return e, i, [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]


def _spot(ll, at_ll, heading: float, on: str, **more) -> dict:
    return {"ll": [round(at_ll[0], 6), round(at_ll[1], 6)], "heading": round(heading % 360, 1), "on": on,
            "estimated": False, "off_m": round(metres(ll, at_ll)), **more}


def draw(fix: dict, prev: State | None, g=None, buildings=lambda lat, lon: (), lot=lambda lat, lon: False,
         station=None, park: bool = True) -> tuple[dict | None, State]:
    """One fix {lat, lon, at, speed?, heading?} -> (where to draw it, or None: as reported; what to hand back with the
    next one). g: the road graph (None: no street to draw on); buildings(lat, lon): the footprints there (GeoJSON
    geometries); lot(lat, lon): in a parking lot or a driveway; station: its own firehouse [lon, lat]; park: a rig
    (False: a person's own car, which stays nowhere when its phone walks off)."""
    ll, at = (fix["lon"], fix["lat"]), fix["at"]
    if prev is not None and not 0 <= at - prev.at <= mapview.POSITION_MAX_AGE_S:
        prev = None
    moved = metres(prev.ll, ll) if prev is not None else 0.0
    dt = at - prev.at if prev is not None else 0.0
    speed = fix.get("speed")
    if speed is None:
        speed = moved / dt if dt > 0 and moved > GUESS_M else 0.0
        driving = speed >= DRIVE_MS and moved > JUMP_M
    else:
        driving = speed >= DRIVE_MS
    if park and prev is not None and prev.anchor is not None:
        if not driving and metres(prev.anchor, ll) <= ON_FOOT_M:
            spot = dict(prev.spot, off_m=round(metres(ll, prev.spot["ll"])), held=True)
            return spot, replace(prev, at=at, ll=ll)
        prev = replace(prev, anchor=None, spot=None, drove=False)
    moving = speed >= MOVE_MS
    heading = fix.get("heading")
    if heading is None and moving and moved > 8.0:
        heading = bearing(prev.ll, ll)
    drove = driving or (prev is not None and prev.drove)
    since = prev.since if prev is not None and not moving and prev.since else at
    state = State(at, ll, forward=prev.forward if prev else True, drove=drove, since=since,
                  edge=prev.edge if prev else None)

    there = list(buildings(ll[1], ll[0]))
    home = False
    if station is not None and not driving and eta.haversine_km(ll, station) <= mapview.AT_HOME_KM:
        from sizeup.gis import contains
        home = not there or metres(ll, station) <= OWN_HOUSE_M or any(contains(b, station[1], station[0]) for b in there)
    found = None
    if g is not None and not home and (there or driving or not lot(ll[1], ll[0])):
        found = _street(g, ll, prev, heading, moving, bool(there), driving)
    spot = None
    if found is None:
        state = replace(state, edge=None)
    else:
        e, i, p = found
        b = g.bearing(e, i)
        if moving and heading is not None:
            forward = turn(heading, b) <= 90
        elif prev is not None and prev.edge == e:
            forward = prev.forward
        elif prev is not None and prev.edge is not None and prev.edge < g.m and g.street_keys(e) & g.street_keys(prev.edge):
            was = (g.bearing(prev.edge, 0) + (0.0 if prev.forward else 180.0)) % 360      # facing as it was
            forward = turn(was, b) <= 90
        elif heading is not None:
            forward = turn(heading, b) <= 90
        elif g.eow[e]:
            forward = True
        else:
            forward = _side(ll, p, b) >= 0                      # the fix on its right
        facing = b if forward else (b + 180.0) % 360
        if moving:
            right, on = LANE_M, "street_centre"
        else:
            sign = -1.0 if _side(ll, p, facing) < -1.0 else 1.0
            right, on = sign * max(LANE_M, edge_offset_m(g, e) - HALF_RIG_M), "street_edge"
        more = {}
        if moving:
            reach = min(AHEAD_M, speed * mapview.POSITION_HORIZON_S * 1.5 + 30.0)
            line = _walk(g, e, forward, _along(g, e, i, forward, p), g.street_keys(e), reach, facing, clear=True)
            ahead, h = [], facing
            for k, q in enumerate(line):
                if k + 1 < len(line) and metres(q, line[k + 1]) > 0.5:
                    h = bearing(q, line[k + 1])
                v = offset_m(q, h, LANE_M)
                ahead.append([round(v[0], 6), round(v[1], 6)])
            more["ahead"] = ahead
        spot = _spot(ll, offset_m(p, facing, right), facing, on, **more)
        state = replace(state, edge=e, forward=forward)
    if park and drove and not moving:                           # it drove and stopped: it stays here
        kept = spot or _spot(ll, ll, heading if heading is not None else 0.0, "stopped")
        state = replace(state, anchor=ll, spot=kept, drove=False)
    return spot, state


def queue(g, rigs: list[tuple]) -> dict:
    """Standing rigs on one spot, one behind another. rigs: [(key, spot | None, edge | None, forward, length m, ll)],
    the first in front -> {key: spot} of those moved back along their street."""
    placed, out = [], {}

    def on_one(c, heading, length):
        for o, olen in placed:
            a = math.radians(heading)
            east = (o[0] - c[0]) * 111_320.0 * math.cos(math.radians(c[1]))
            north = (o[1] - c[1]) * 110_574.0
            along, across = east * math.sin(a) + north * math.cos(a), east * math.cos(a) - north * math.sin(a)
            need = (length + olen) / 2 + GAP_M
            if abs(along) < need - 0.05 and abs(across) < ACROSS_M:
                return need + along                             # how far back to clear it
        return 0.0

    for key, spot, e, forward, length, ll in rigs:
        c, heading = (spot["ll"], spot["heading"]) if spot else (ll, 0.0)
        if spot is not None and e is not None and g is not None and e < g.m and spot["on"] == "street_edge":
            x, y = g.to_xy(c[0], c[1])
            _, _, i, t = g._onto(g.xy(e), x, y)
            pts = g.ll(e)
            p = [pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t, pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t]
            right = _side(c, p, heading)
            back, line = 0.0, None
            for _ in range(len(placed) + 1):
                more = on_one(c, heading, length)
                if not more:
                    break
                back += max(more, 0.5)
                line = _walk(g, e, not forward, _along(g, e, i, not forward, p), g.street_keys(e), back,
                             (heading + 180.0) % 360)
                end, before = line[-1], next((q for q in reversed(line[:-1]) if metres(q, line[-1]) > 0.5), None)
                heading = bearing(end, before) if before is not None else heading
                c = offset_m(end, heading, right)
            if line is not None:
                out[key] = dict(spot, ll=[round(c[0], 6), round(c[1], 6)], heading=round(heading % 360, 1),
                                off_m=round(metres(ll, c)))
        placed.append((c, length))
    return out


class Spots:
    """The States between fixes, in memory only: worked out once a new fix, forgotten with it."""

    def __init__(self, park: bool = True):
        self.park = park
        self._lock = threading.Lock()
        self._held: dict = {}           # key -> (what it was worked out from, spot, State)

    def forget(self, key) -> None:
        with self._lock:
            self._held.pop(key, None)

    def keys(self) -> set:
        with self._lock:
            return set(self._held)

    def apply(self, items: list[tuple], g=None, buildings=lambda lat, lon: (), lot=lambda lat, lon: False) -> dict:
        """items: [(key, fix, station ll | None, icon)], every one on the map now -> {key: spot} of those drawn
        elsewhere than reported. A key not among them is forgotten."""
        out, standing = {}, []
        with self._lock:
            for k in set(self._held) - {i[0] for i in items}:
                del self._held[k]
            held = dict(self._held)
        for key, fix, station, icon in items:       # (not under the lock: the footprints and ours take their own)
            seen = (fix["at"], fix["lat"], fix["lon"], id(g))
            got = held.get(key)
            if got is None or got[0] != seen:
                prev = got[2] if got else None
                if prev is not None and got[0][3] != id(g):
                    prev = replace(prev, edge=None)          # another graph: its edges are other streets
                spot, state = draw(fix, prev, g, buildings, lot, station, self.park)
                got = (seen, spot, state)
                with self._lock:
                    self._held[key] = got
            _, spot, state = got
            if spot is not None:
                out[key] = spot
            if (fix.get("speed") or 0.0) < MOVE_MS or (spot or {}).get("held"):
                standing.append((state.since, str(key), key, spot, state, icon, fix))
        if self.park:
            out.update(queue(g, [(key, spot, st.edge, st.forward, LENGTH_M.get(icon, LENGTH_M["other"]),
                                  [fix["lon"], fix["lat"]])
                                 for _, _, key, spot, st, icon, fix in sorted(standing, key=lambda r: r[:2])]))
        return out
