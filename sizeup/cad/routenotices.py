"""A notice about a street (a road closed) on a rig's likely route to a call (GitHub #1437, docs/mobile-api.md "A
street notice"): route_notices, beside place_notices (notices.py). It informs only: nothing here touches a route, the
recommendation, a status or an alert.

    look()        after the routes are worked out (Cad.map_slice, or notices.sweep with no console open): which routes
                  or notices changed, and those matched again off the caller (routes.spawn); which spots a rig has
                  passed. When what is shown changes, store.rev moves.
    shown         {incident_id: {notice_id: [units]}}, what notices.py puts on the calls

A notice's spot is only one the road graph and its own map point both give: a crossing, a block between two streets, or
a house number. A street with neither is not put on any route (a wrong "road closed" is worse than none), nor is one
with no map point, or whose map point is in another town."""
from __future__ import annotations

import heapq
import math
import re
import threading

from sizeup import roadgraph
from sizeup.cad import sources as src, streetnotices
from sizeup.logerr import kind as errkind

NEAR_M = 800.0       # a crossing or a block is looked for this near the notice's map point
NUMBER_M = 60.0      # a house number's map point this near its street
ON_M = 12.0          # a route this near a spot goes by it
PARALLEL_DEG = 35.0  # ... along the street, for a block or a house number (not across it)
STEP_M = 15.0        # a block's samples, none this near its ends: a route that crosses or turns off there is ON_M from
END_M = ON_M + 3.0   # ... them and has not gone along it. A block too short for that needs both its ends
NODE_M = 4.0         # a route is at a junction, not beside it or over it
PROBE_M = 10.0       # ... and on a street there: at this far along it too
BLOCK_M = 1500.0     # a longer "block" is taken for a mistake
CORNER_M = 30.0      # the corners of one crossing (a divided road has two)
PASSED_M = 25.0      # this far beyond the spot: passed
FIELDS = ("address", "address_raw", "place_address", "cross_street", "lat", "lon", "geo_label", "geo_alts")


# -- where a notice is ------------------------------------------------------------------------------------------------

def parts(row) -> tuple[str, str, list[str]] | None:
    """(how, its street, the other streets): "block" (two others), "crossing" (one), "number"; None: no spot."""
    part = src.street_part(row.get("address") or "") or src.street_part(row.get("place_address") or "")
    if not part:
        return None
    if m := streetnotices.BETWEEN.match(part):
        return "block", m.group(1), [m.group(2), m.group(3)]
    pieces = [p.strip() for p in src.INTERSECTION.split(part) if p.strip()]
    if len(pieces) > 1:
        return "crossing", pieces[0], pieces[1:2]
    cross = [p.strip() for p in src.INTERSECTION.split(src.street_part(row.get("cross_street") or "")) if p.strip()]
    street = re.sub(r"^\d+[a-z]?(-\d+[a-z]?)?\s+", "", part, flags=re.I)
    if street != part:
        return "number", street, []      # at the house, never the county's nearest corner
    if len(cross) > 1:
        return "block", street, cross[:2]
    if cross:
        return "crossing", street, cross
    return None


def streets_of(g) -> dict[str, list[int]]:
    """{street_key: its edges} of a road graph."""
    out: dict[str, list[int]] = {}
    for e in range(g.m):
        for k in g.street_keys(e):
            out.setdefault(k, []).append(e)
    return out


def spot(g, streets: dict, row) -> list[tuple] | None:
    """Where the notice is on the graph, as marks (x, y, bearing or None, within m, others): a route goes by one when it
    passes that near the point, along the bearing, and, with others, is at one of those points too. None when that isn't
    sure."""
    got = parts(row)
    if got is None or row.get("lat") is None or row.get("lon") is None or row.get("geo_alts") not in (None, "", "[]"):
        return None                      # no map point, or one the geocoder wasn't sure of
    label = [p.strip() for p in (row.get("geo_label") or "").split(",")]
    there = src.TOWN_OF.get(tuple(re.findall(r"[a-z0-9]+", label[-1].lower()))) if len(label) > 1 else None
    if there and there != streetnotices.town(row):
        return None
    how, street, others = got
    mine = streets.get(roadgraph.street_key(street))
    if not mine:
        return None
    px, py = g.to_xy(row["lon"], row["lat"])
    if how == "number":
        number = (src.street_part(row.get("address") or "").split() or [""])[0]
        if number.lower() not in (label[0].lower().split() if label else []):
            return None                  # the map point is the street's, not the house's
        best = min((g._onto(g.xy(e), px, py) + (e,) for e in mine), key=lambda b: b[0])
        d, _, i, t, e = best
        if d > NUMBER_M:
            return None
        (x1, y1), (x2, y2) = g.xy(e)[i], g.xy(e)[i + 1]
        return [(x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, _bearing(x1, y1, x2, y2), ON_M, ())]
    nodes = {n for e in mine for n in (g.ea[e], g.eb[e])}

    def corner(other: str) -> int | None:
        theirs = streets.get(roadgraph.street_key(other)) or ()
        both = nodes & {n for e in theirs for n in (g.ea[e], g.eb[e])}
        far = lambda n: math.dist(g.to_xy(g.lon[n], g.lat[n]), (px, py))
        best = min(both, key=far, default=None)
        return best if best is not None and far(best) <= NEAR_M else None

    a = corner(others[0])
    if a is None:
        return None
    if how == "crossing":
        theirs = streets.get(roadgraph.street_key(others[0])) or ()
        x, y = g.to_xy(g.lon[a], g.lat[a])
        both = nodes & {n for e in theirs for n in (g.ea[e], g.eb[e])}         # each carriageway's corner
        marks = []
        for n in both:
            here = g.to_xy(g.lon[n], g.lat[n])
            if math.dist(here, (x, y)) > CORNER_M:
                continue
            on = tuple(_probe(g, e, n) for e in (*mine, *theirs) if n in (g.ea[e], g.eb[e]))
            marks.append((*here, None, NODE_M, on))
        return marks
    b = corner(others[1])
    path = _path(g, mine, a, b) if b is not None and b != a else None
    if not path:
        return None
    return _samples(path)


def _probe(g, e: int, node: int) -> tuple[float, float]:
    """The point PROBE_M along edge e from its end at node (the far end of a shorter one)."""
    pts = g.xy(e) if g.ea[e] == node else g.xy(e)[::-1]
    left = PROBE_M
    for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
        ln = math.dist((x1, y1), (x2, y2))
        if ln >= left:
            return x1 + (x2 - x1) * left / ln, y1 + (y2 - y1) * left / ln
        left -= ln
    return pts[-1]


def _path(g, edges: list[int], a: int, b: int) -> list | None:
    """The points (x, y) along the street's edges from node a to node b."""
    next_: dict = {}
    for e in edges:
        next_.setdefault(g.ea[e], []).append((g.eb[e], e, False))
        next_.setdefault(g.eb[e], []).append((g.ea[e], e, True))
    queue, seen = [(0.0, a, [])], set()
    while queue:
        d, n, way = heapq.heappop(queue)
        if n == b:
            pts: list = []
            for e, back in way:
                xy = g.xy(e)
                pts += xy[::-1] if back else xy
            return pts
        if n in seen or d > BLOCK_M:
            continue
        seen.add(n)
        for m, e, back in next_.get(n, ()):
            if m not in seen:
                heapq.heappush(queue, (d + g.elen[e], m, way + [(e, back)]))
    return None


def _samples(pts: list) -> list:
    runs = [(p, q, math.dist(p, q)) for p, q in zip(pts, pts[1:]) if p != q]
    total = sum(n for _, _, n in runs)
    if total <= 2 * END_M:                       # nothing in it is out of a passing route's reach: end to end
        return [(*pts[0], None, NODE_M, (pts[-1],))]
    n = max(1, math.ceil((total - 2 * END_M) / STEP_M))
    marks = [END_M + (total - 2 * END_M) * i / n for i in range(n + 1)]
    out, done = [], 0.0
    for (x1, y1), (x2, y2), ln in runs:
        while marks and marks[0] <= done + ln:
            t = (marks.pop(0) - done) / ln
            out.append((x1 + (x2 - x1) * t, y1 + (y2 - y1) * t, _bearing(x1, y1, x2, y2), ON_M, ()))
        done += ln
    return out


def _bearing(x1, y1, x2, y2) -> float:
    return math.degrees(math.atan2(x2 - x1, y2 - y1))


def passes(g, line: list, spot_: list) -> float | None:
    """Metres along the route (line: its points as x, y) to the far end of the spot; None when it doesn't go by it."""
    far = None
    for x, y, brg, near, others in spot_:
        d, along, i, _ = g._onto(line, x, y)
        if d > near:
            continue
        if brg is not None and abs((_bearing(*line[i], *line[i + 1]) - brg + 90) % 180 - 90) > PARALLEL_DEG:
            continue
        if others:
            at = [a for d2, a, _, _ in (g._onto(line, *p) for p in others) if d2 <= NODE_M]
            if len(others) == 1:            # a short block: along it, not around it from the one end to the other
                at = [a for a in at if abs(a - along) <= 2 * (END_M + NODE_M)]
            if not at:
                continue
            along = max(along, *at) if len(others) == 1 else along       # (a short block: its far end)
        far = along if far is None else max(far, along)
    return far


# -- kept ---------------------------------------------------------------------------------------------------------------

class RouteNotices:
    """One per Cad. Memory only: a restart works it out again."""

    def __init__(self, cad):
        self.cad = cad
        self.shown: dict[int, dict[int, list[str]]] = {}
        self._lock = threading.Lock()
        self._busy = False
        self._hits: dict[tuple, tuple] = {}      # (unit, incident) -> (what it was matched from, {notice: along})
        self._passed: dict[tuple, set] = {}      # ... the notices it has gone by on this trip
        self._spots: dict[tuple, list | None] = {}
        self._streets: tuple = (None, {})
        self._ways: tuple = (None, {})           # ((state_rev, minute), {notice: its row})

    def ways(self) -> dict[int, dict]:
        """The notices up that are about a street, read again only when something changed."""
        key = (self.cad.store.state_rev, int(self.cad.clock() // 60))
        if self._ways[0] != key:
            self._ways = (key, {n: r for n, r in self.cad.notices.up().items() if r["street"]})
        return self._ways[1]

    def look(self) -> None:
        """Never raises (the maps, the sweep)."""
        try:
            self._look()
        except Exception as e:  # noqa: BLE001 - never the console
            self.cad.log(f"CAD: route notices: {errkind(e)}")

    def _look(self) -> None:
        routes = self.cad.routes
        g = routes.graph() if routes is not None else None
        ways = self.ways() if g is not None else {}
        paths = routes.paths() if ways else {}
        chiefs = ({u["name"] for u in self.cad.store.units() if u["kind"] == "chief"}
                  if any(p["place"] == "station" for p in paths.values()) else set())
        paths = {k: p for k, p in paths.items() if not (p["place"] == "station" and k[0] in chiefs)}  # a car's start unknown
        said = tuple((n, *(r[f] for f in FIELDS)) for n, r in sorted(ways.items()))
        want = {k: (id(g), id(p["coords"]), said) for k, p in paths.items()}
        with self._lock:
            start = not self._busy and any(self._hits.get(k, (None,))[0] != v for k, v in want.items())
            if start:
                self._busy = True
        if start:
            todo = [(k, want[k], paths[k]["coords"]) for k in want if self._hits.get(k, (None,))[0] != want[k]]

            def work():
                try:
                    self._match(g, ways, said, todo)
                except Exception as e:  # noqa: BLE001
                    self.cad.log(f"CAD: route notices: {errkind(e)}")
                finally:
                    self._busy = False
            routes.spawn(work)
        self._publish(paths, want, ways)

    def _match(self, g, ways: dict, said: tuple, todo: list) -> None:
        if self._streets[0] is not g:
            self._streets, self._spots = (g, streets_of(g)), {}
        spots = {}
        for row in said:
            if row not in self._spots:
                self._spots[row] = spot(g, self._streets[1], ways[row[0]])
            if self._spots[row]:
                spots[row[0]] = self._spots[row]
        self._spots = {row: self._spots[row] for row in said}
        for key, sig, coords in todo:
            line = [g.to_xy(lon, lat) for lon, lat in coords]
            xs, ys = [p[0] for p in line], [p[1] for p in line]
            box = (min(xs) - ON_M, max(xs) + ON_M, min(ys) - ON_M, max(ys) + ON_M)
            got = {}
            for n, s in spots.items():
                if not any(box[0] <= m[0] <= box[1] and box[2] <= m[1] <= box[3] for m in s):
                    continue
                far = passes(g, line, s)
                if far is not None:
                    got[n] = far
            with self._lock:
                self._hits[key] = (sig, got)

    def _publish(self, paths: dict, want: dict, ways: dict) -> None:
        """What is shown now. A route being matched again keeps what it had until it is done."""
        with self._lock:
            for store in (self._hits, self._passed):
                for k in [k for k in store if k not in paths]:
                    del store[k]                 # on location, off the call: the next trip starts afresh
            shown: dict = {}
            for key, p in sorted(paths.items()):
                if key not in self._hits:
                    continue
                sig, hits = self._hits[key]
                passed = self._passed.setdefault(key, set())
                if sig == want[key]:
                    passed |= {n for n, at in hits.items() if p["along"] > at + PASSED_M}
                for n in hits:
                    if n in ways and n not in passed:
                        shown.setdefault(key[1], {}).setdefault(n, []).append(key[0])
            moved, self.shown = shown != self.shown, shown
        if moved:
            with self.cad.store.lock:
                self.cad.store.rev += 1
