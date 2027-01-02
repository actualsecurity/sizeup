"""Where rigs on location with no real position are drawn: parked on the street at the address.

A SPOT is its own small thing, apart from how it was found: {ll: [lon, lat], heading (degrees true), on: ON, estimated}.
The page draws a spot and doesn't care whether it was made up or measured (static/streetpark.js apply()).

The road geometry (nearest_stretch, offset_m, edge_offset_m: the nearest piece of road, its direction, how far to its
centre or edge) is for anything that has a point and wants the road by it. Nothing here moves a real position.

What the hub works out, once per call (cached: no road search on a refresh), is the LINES a call's rigs may park on
and the ORDER they took their places in (Parking.apply):

    state["map"]["parking"][incident id] = {lines: [{pts, at, step, dir, fixed, gaps}], slots: [icon, ...], on, estimated}
    a marker on one:  park (its slot), park_dir (+1 along pts, -1 against; only while its route's way is known)

pts: the road's centre line. at: metres along it at the address. step: which way the queue grows from there. dir: the
way a rig faces that came by no known route (the building on its right; a one-way street's way). gaps: the stretches
[from, to] (metres along) that are an intersection, left free. The page turns slots into spots, because a rig's drawn
length depends on the zoom.

The order comes from what is stored (places(): when each rig went on location and cleared), so a restarted hub draws a
call as it did before. Only the way each rig came is remembered in memory.

The street: the call's own (from its address) within NAMED_M, else the nearest road within NEAR_M; an intersection:
both streets, out from the corner. A line that reaches the end of its road goes on round the corner. No road near (or
no graph): no lines, and the page draws the call's rigs at its point. A call whose only rigs there are not on location
yet has its lines too, with no slots: the page puts those at the address on the street.
"""

from __future__ import annotations

import math
import re
import threading

from sizeup import roadgraph
from sizeup.cad.routes import street_of

ON = ("street_centre", "street_edge", "lot")
NAMED_M = 120.0         # the address's own street, this near the pin (a building set back from it)
NEAR_M = 60.0           # ... else the nearest road, this near
CORNER_M = 90.0         # an intersection's corner, this near the pin
REACH_M = 250.0         # the line each way from the address
JUNCTION_M = 45.0       # a junction this close behind the address: the queue grows the other way, off the corner
TURN_SAME = 100.0       # the line follows its street round a bend this sharp
TURN_OTHER = 35.0       # a road of another name this straight goes before any sharper turn
TURN_END = 135.0        # ... and at the end of the road, the line goes on round a corner this sharp
SAME_S = 2.0            # on location within this of one another: one update, placed by RANK
# who is nearest the address among rigs that arrive together: aerials, engines, rescues, others, chiefs' cars
RANK = {"tower": 0, "ladder": 0, "engine": 1, "rescue": 2, "arff": 3, "other": 3, "suv": 4}
# how long each class is (static/cadmap.js V): a place left by a rig is taken by one no longer
LENGTH_M = {"engine": 10.5, "ladder": 15.0, "tower": 14.2, "rescue": 11.5, "suv": 5.3, "arff": 12.2, "other": 5.5}
_CROSS = re.compile(r"\s*(?:&|/|@|\band\b|\bat\b)\s*", re.I)


def spot(ll, heading: float, on: str = "street_centre", estimated: bool = True) -> dict:
    if on not in ON:
        raise ValueError(f"on: one of {', '.join(ON)}")
    return {"ll": [round(ll[0], 6), round(ll[1], 6)], "heading": round(heading % 360, 1), "on": on, "estimated": estimated}


def bearing(a, b) -> float:
    """Degrees true from [lon, lat] a to b (short distances)."""
    return math.degrees(math.atan2((b[0] - a[0]) * math.cos(math.radians(a[1])), b[1] - a[1])) % 360


def turn(a: float, b: float) -> float:
    """Degrees between two bearings, 0-180."""
    return abs((b - a + 180) % 360 - 180)


def metres(a, b) -> float:
    return math.hypot((b[0] - a[0]) * 111_320.0 * math.cos(math.radians(a[1])), (b[1] - a[1]) * 110_574.0)


def offset_m(ll, heading: float, right: float) -> list[float]:
    """ll moved `right` metres to the right of heading."""
    a = math.radians(heading + 90.0)
    return [ll[0] + right * math.sin(a) / (111_320.0 * math.cos(math.radians(ll[1]))), ll[1] + right * math.cos(a) / 110_574.0]


# the centre line to the kerb, by road class (the graph carries no widths)
_HALF_M = {"motorway": 7.0, "trunk": 6.5, "primary": 6.0, "secondary": 5.5, "tertiary": 5.0, "service": 3.0}


def edge_offset_m(g, e: int) -> float:
    """From edge e's centre line to its side: what a "street_edge" spot is offset by."""
    return _HALF_M.get(g.cls(e), 4.0)


def nearest_stretch(g, lon: float, lat: float, keys: set | None = None, max_m: float = NEAR_M, limited: bool = False,
                    service: bool = False) -> dict | None:
    """The nearest piece of road to a point: {edge, seg, t, d (metres away), ll (on the centre line), bearing (the
    road's, a -> b)}; None when none within max_m. keys: only a street of these roadgraph.street_key()s (a service road
    then counts). limited: motorways and parkways too. service: lots' aisles and side drives too."""
    x, y = g.to_xy(lon, lat)
    best = None
    for e in g.near_edges(x, y, max_m):
        if not limited and g.ekind[e]:
            continue
        if keys is not None:
            if not keys & g.street_keys(e):
                continue
        elif not service and g.ecls[e] == roadgraph.SERVICE:
            continue
        d, _, i, t = g._onto(g.xy(e), x, y)
        if d <= max_m and (best is None or (d, e) < (best[0], best[1])):
            best = (d, e, i, t)
    if best is None:
        return None
    d, e, i, t = best
    pts = g.ll(e)
    a, b = pts[i], pts[i + 1]
    return {"edge": e, "seg": i, "t": t, "d": d, "bearing": bearing(a, b),
            "ll": [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t]}


def _walk(g, e: int, forward: bool, pts: list, keys: set, reach: float, going: float, clear: bool = False) -> list:
    """The road on from pts (the rest of edge e, forward = towards its b end; going: the bearing that is, for pts of no
    length, at a junction): [lon, lat] points, at most reach metres. clear: only while there is no choosing to do (the
    same street straight on, or one way on at all): else it ends at the junction (a moving rig's way, livespot.py)."""
    out, seen, run = list(pts), {e}, sum(metres(a, b) for a, b in zip(pts, pts[1:]))
    while run < reach:
        node = g.eb[e] if forward else g.ea[e]
        came = next((bearing(a, b) for a, b in zip(out[-2::-1], out[::-1]) if metres(a, b) > 0.5), going)
        best, ways, straight = None, 0, []
        for code in g.adj[node]:
            n, fwd = code >> 1, not code & 1
            if n in seen or (g.ekind[n] and not g.ekind[e]):
                continue
            q = g.ll(n) if fwd else g.ll(n)[::-1]
            turned = turn(came, bearing(q[0], q[1]))
            same = bool(keys & g.street_keys(n))
            if turned > (TURN_SAME if same else TURN_END) or (not same and g.ecls[n] == roadgraph.SERVICE):
                continue
            ways += 1
            if same and turned <= TURN_OTHER:
                straight.append((n, fwd, q))
            rank = (not same, turned > TURN_OTHER, turned, n)
            if best is None or rank < best[0]:
                best = (rank, n, fwd, q)
        if clear and len(straight) == 1:
            best = (None, *straight[0])
        elif best is None or (clear and ways > 1):
            break
        _, e, forward, q = best
        seen.add(e)
        run += sum(metres(a, b) for a, b in zip(q, q[1:]))
        out += q[1:]
    cut, left = [out[0]], reach
    for a, b in zip(out, out[1:]):
        d = metres(a, b)
        if d >= left:
            k = left / d if d else 0.0
            cut.append((a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k))
            break
        left -= d
        cut.append(b)
    return cut


def _clean(pts: list) -> list[list[float]]:
    out: list[list[float]] = []
    for p in pts:
        q = [round(p[0], 6), round(p[1], 6)]
        if not out or q != out[-1]:
            out.append(q)
    return out


def junctions(g, pts: list, limited: bool = False) -> list[list[float]]:
    """The stretches of a line that are an intersection: [from, to] metres along, the crossing road's width."""
    out, run, seen = [], 0.0, set()
    for i, p in enumerate(pts):
        if i:
            run += metres(pts[i - 1], p)
        x, y = g.to_xy(*p)
        for n in sorted({n for e in g.near_edges(x, y, 1.0) for n in (g.ea[e], g.eb[e])}):
            if n in seen or math.hypot(g.x[n] - x, g.y[n] - y) > 1.0:
                continue
            seen.add(n)
            roads = [(c >> 1, c & 1) for c in g.adj[n]
                     if g.ecls[c >> 1] != roadgraph.SERVICE and (limited or not g.ekind[c >> 1])]
            if len(roads) < 3:
                continue
            along = bearing(p, pts[i + 1]) if i + 1 < len(pts) else bearing(pts[i - 1], p)
            half = 4.0
            for e, back in roads:
                q = g.ll(e)[::-1] if back else g.ll(e)
                if 25.0 < turn(along, bearing(q[0], q[1])) < 155.0:
                    half = max(half, edge_offset_m(g, e))
            out.append([round(run - half - 1.0, 1), round(run + half + 1.0, 1)])
    return out


def line_at(g, s: dict, pin, keys: set) -> dict:
    """The line through a stretch of road: along its street both ways, pointing the way a rig faces there (a one-way
    street's way, else with the pin on its right)."""
    e, i = s["edge"], s["seg"]
    shape, here = g.ll(e), tuple(s["ll"])
    keys = keys & g.street_keys(e) or g.street_keys(e)
    ahead = _walk(g, e, True, [here, *shape[i + 1:]], keys, REACH_M, s["bearing"])
    behind = _walk(g, e, False, [here, *shape[i::-1]], keys, REACH_M, (s["bearing"] + 180) % 360)
    oneway = 1 if g.eow[e] else 0                        # (a one-way edge always runs a -> b in the graph)
    side = turn(s["bearing"] + 90.0, bearing(s["ll"], pin)) if metres(s["ll"], pin) > 1.0 else 0.0
    way = oneway or (1 if side <= 90.0 else -1)
    if way < 0:
        ahead, behind = behind, ahead
    back, front = _clean(behind[::-1]), _clean(ahead)
    at = sum(metres(a, b) for a, b in zip(back, back[1:]))
    x, y = g.to_xy(*s["ll"])
    near = {-1: math.inf, 1: math.inf}                   # to the nearest junction on the line, behind and ahead
    for n in {n for c in g.near_edges(x, y, JUNCTION_M) for n in (g.ea[c], g.eb[c])}:
        if sum(1 for c in g.adj[n] if g.ecls[c >> 1] != roadgraph.SERVICE) < 3:
            continue
        ll = (g.lon[n], g.lat[n])
        d = metres(s["ll"], ll)
        which = 1 if turn(bearing(s["ll"], ll), (s["bearing"] + (0 if way > 0 else 180)) % 360) < 90 else -1
        if d <= JUNCTION_M and min(metres(ll, q) for q in (back if which < 0 else front)) < 5.0:
            near[which] = min(near[which], d)
    step = 1 if near[-1] < near[1] else -1
    pts = back + front[1:]
    return {"pts": pts, "at": round(at, 1), "step": step, "dir": 1, "fixed": bool(oneway),
            "gaps": junctions(g, pts, bool(g.ekind[e]))}


def _streets(address: str) -> list[str]:
    """The street (or the two of an intersection) an address names; [] for a place name."""
    a = re.split(r"[,(]", address or "")[0].strip().lstrip("@").strip()
    parts = [a] if re.match(r"\d+[a-z]?(?:\s*[-/]\s*\d+[a-z]?)?\s", a, re.I) else _CROSS.split(a)
    return [s for s in (street_of(p) for p in parts) if s][:2]


def _corner(g, pin, a: set, b: set) -> int | None:
    """The junction of the two streets nearest the pin, within CORNER_M."""
    x, y = g.to_xy(*pin)
    best = None
    for e in g.near_edges(x, y, CORNER_M):
        if not a & g.street_keys(e):
            continue
        for n in (g.ea[e], g.eb[e]):
            d = math.hypot(g.x[n] - x, g.y[n] - y)
            if d <= CORNER_M and (best is None or d < best[0]) and any(b & g.street_keys(c >> 1) for c in g.adj[n]):
                best = (d, n)
    return best[1] if best else None


def _leg(g, node: int, keys: set, pin) -> dict | None:
    """One street's line out from a corner: its longest way from there (a tie: the one the pin is nearer)."""
    best = None
    for code in sorted(g.adj[node]):
        e, fwd = code >> 1, not code & 1
        if not keys & g.street_keys(e):
            continue
        shape = g.ll(e) if fwd else g.ll(e)[::-1]
        pts = _walk(g, e, fwd, shape, keys, REACH_M, bearing(shape[0], shape[1]))
        run = sum(metres(a, b) for a, b in zip(pts, pts[1:]))
        rank = (-round(run / 25.0), turn(bearing(pts[0], pin), bearing(pts[0], pts[1])), e)
        if best is None or rank < best[0]:
            oneway = (1 if fwd else -1) if g.eow[e] else 0
            pts = _clean(pts)
            best = (rank, {"pts": pts, "at": 0.0, "step": 1, "dir": oneway or -1, "fixed": bool(oneway),
                           "gaps": junctions(g, pts)})
    return best[1] if best else None


def find_lines(g, inc: dict, call: roadgraph.Call | None = None) -> list[dict]:
    """The lines a call's rigs may park on; [] with no road near."""
    if inc.get("lat") is None or inc.get("lon") is None:
        return []
    pin = [float(inc["lon"]), float(inc["lat"])]
    if call is not None and call.keys:                     # on a highway: its carriageway, or nothing
        s = g.snap_highway(pin[0], pin[1], call.keys, call.dir)
        if s is not None:
            st = nearest_stretch(g, s["lon"], s["lat"], max_m=2.0, limited=True)
            return [line_at(g, st, pin, set())] if st else []
    streets = [{roadgraph.street_key(x)} for x in _streets(str(inc.get("address") or ""))]
    if len(streets) == 2:
        node = _corner(g, pin, streets[0], streets[1])
        if node is not None:
            legs = [x for x in (_leg(g, node, k, pin) for k in streets) if x]
            if legs:
                return legs
    s, keys = None, set()
    for k in streets:
        s = nearest_stretch(g, pin[0], pin[1], k, NAMED_M)
        if s is not None:
            keys = k
            break
    s = s or nearest_stretch(g, pin[0], pin[1])
    return [line_at(g, s, pin, keys)] if s else []


def heading_on(line: dict, path: list | None) -> int:
    """+1 (along the line's pts) or -1: the way a rig faces that drove `path` to the call: its last stretch running
    along this line; none (or a one-way line): the line's own."""
    if line["fixed"] or not path:
        return line["dir"]
    pts = line["pts"]
    kx = math.cos(math.radians(pts[0][1]))
    for a, b in zip(path[-2::-1], path[::-1]):
        if metres(a, b) < 3.0:
            continue
        mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
        best = None
        for p, q in zip(pts, pts[1:]):
            dx, dy = (q[0] - p[0]) * kx, q[1] - p[1]
            ll = dx * dx + dy * dy
            t = 0.0 if not ll else max(0.0, min(1.0, (((mid[0] - p[0]) * kx) * dx + (mid[1] - p[1]) * dy) / ll))
            d = metres(mid, (p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t))
            if best is None or d < best[0]:
                best = (d, bearing(p, q))
        if best and best[0] <= 8.0:                       # (on this road, not a cross street's end of it)
            t = turn(best[1], bearing(a, b))
            if t <= 45.0:
                return 1
            if t >= 135.0:
                return -1
    return line["dir"]


def places(rows: list[dict], here: list[dict] = ()) -> tuple[dict[str, int], list[str]]:
    """Who has which place: {unit: slot}, [each slot's icon], from the call's stored times alone (rows: {unit, icon,
    onscene_at, cleared_at}, one a time on location). Rigs arriving together take places by RANK; a rig keeps its place
    while it is there; one clearing leaves it empty for the next no longer than it: nobody else moves. here: markers on
    location with no stored time, placed last."""
    slots: list[list] = []                                  # [icon, unit or None]
    leaving: list[tuple[float, str]] = []
    rows = sorted(rows, key=lambda r: r["onscene_at"])       # (stable: a tie keeps the order stored)

    def leave(t: float) -> None:
        for gone in [x for x in leaving if x[0] < t]:
            leaving.remove(gone)
            for s in slots:
                if s[1] == gone[1]:
                    s[1] = None
        while slots and slots[-1][1] is None:
            slots.pop()

    def arrive(rigs: list[dict]) -> None:
        for r in sorted(rigs, key=lambda r: RANK.get(r["icon"], 3)):
            unit, icon = r["unit"], r["icon"] if r["icon"] in LENGTH_M else "other"
            if any(s[1] == unit for s in slots):
                continue
            free = next((s for s in slots if s[1] is None and LENGTH_M[s[0]] >= LENGTH_M[icon]), None)
            if free is None:
                slots.append([icon, unit])
            else:
                free[1] = unit

    i = 0
    while i < len(rows):
        t = rows[i]["onscene_at"]
        group = [r for r in rows[i:] if r["onscene_at"] - t <= SAME_S]
        i += len(group)
        leave(t)
        arrive(group)
        leaving += [(r["cleared_at"], r["unit"]) for r in group if r.get("cleared_at") is not None]
    leave(math.inf)
    known = {s[1] for s in slots}
    arrive([{"unit": m["unit"], "icon": m.get("icon")} for m in here if m["unit"] not in known])
    return {s[1]: i for i, s in enumerate(slots) if s[1] is not None}, [s[0] for s in slots]


class Parking:
    """Each call's lines (cached: a road search only when the call moves or is reworded) and the way each rig came."""

    def __init__(self):
        self._lock = threading.Lock()
        self.calls: dict[int, dict] = {}              # incident id -> {key, lines}
        self.came: dict[tuple[int, str], int] = {}    # (incident id, unit) -> heading_on its route

    @staticmethod
    def _lines(g, inc: dict, call) -> list[dict]:
        """find_lines; none for a call it cannot read: that one's rigs stay at its point, the others still park."""
        try:
            return find_lines(g, inc, call)
        except Exception:  # noqa: BLE001 - kept as none, so not searched for again on every refresh
            return []

    def apply(self, out: dict, incidents: list[dict], g, call_of=lambda inc: None, path_of=lambda unit, iid: None,
              history=lambda ids: []) -> None:
        """state["map"] (mapview.map_slice's): adds "parking", and park / park_dir to the markers on a line.
        history(incident ids): the stored times on location (Store.on_location's rows, with their icon)."""
        there: dict[int, list[dict]] = {}              # incident id -> its rigs on location (none: lines only)
        for m in out.get("markers") or ():
            if m.get("place") == "incident" and m.get("incident_id") is not None:
                rigs = there.setdefault(m["incident_id"], [])
                if not m.get("ring"):
                    rigs.append(m)
        incs = {i.get("id"): i for i in incidents}
        parking = {}
        with self._lock:
            for iid in [k for k in self.calls if k not in incs]:
                del self.calls[iid]
            for k in [k for k in self.came if k[0] not in incs]:
                del self.came[k]
            stored: dict[int, list] = {}
            for r in history(sorted(there)) if there and g is not None else ():
                stored.setdefault(r["incident_id"], []).append(r)
            for iid, rigs in there.items():
                inc = incs.get(iid)
                if inc is None or g is None:
                    continue
                key = (id(g), inc.get("lat"), inc.get("lon"), inc.get("address"), call_of(inc))
                c = self.calls.get(iid)
                if c is None or c["key"] != key:
                    c = self.calls[iid] = {"key": key, "lines": self._lines(g, inc, key[4])}
                if not c["lines"]:
                    continue
                at, slots = places(stored.get(iid, []), rigs)
                for m in rigs:
                    i, k = at.get(m["unit"]), (iid, m["unit"])
                    if i is None:                       # (cleared by the stored times, still shown there: the call's spot)
                        continue
                    m["park"] = i
                    line = c["lines"][i % len(c["lines"])]
                    path = None if k in self.came else path_of(m["unit"], iid)
                    if path:
                        self.came[k] = heading_on(line, path)
                    if k in self.came:
                        m["park_dir"] = self.came[k]
                parking[str(iid)] = {"lines": c["lines"], "slots": slots, "on": "street_centre", "estimated": True}
        out["parking"] = parking
