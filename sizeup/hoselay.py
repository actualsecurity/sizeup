"""Estimated hose lays from hydrants to a call, along the streets (#797, #1215).

The admin's rule (#797): a lay follows the drivable roads (sizeup/roadgraph.py) whatever their one-way, measured down the
middle of the street, plus the stretch in to the building. Here:

    hydrant -> the nearest street -> along the streets, the shortest way -> the call's street -> the call's point

    lays(graph, call, hydrants, street)   {key: Lay} for the hydrants a way was found for

- One search outward from the call reaches every hydrant (Dijkstra by length, both ways on every street).
- Each end joins the nearest street or service road. The call joins the street its address names when that is within
  reach, so a corner house is measured from its own street, not a nearer one behind it.
- No hose is laid along or across a motorway, a parkway or their ramps (Graph.limited), the straight stretch at either end
  included: a hydrant on the other side is measured by the bridge or the underpass, however near it looks. An ordinary
  trunk road (Route 1) is a street like any other.
- Two places on streets that don't join have no lay, never a guess across the gap.
- A long lay is said as it is, never dropped: a hydrant 60 m away across the tracks may be half a mile of hose. Only one
  farther than MAX_M, or with no street within reach, has none.

An estimate, and shown as one: no fence, grade, median, parked car, rail line at either end or cut through a yard is known."""

from __future__ import annotations

import heapq
import math
from typing import Hashable, Iterable, NamedTuple

from sizeup.roadgraph import SERVICE, Graph, _dedupe, _metres, street_key

REACH_M = 75.0            # a hydrant or a call farther than this from every street: no lay
MAX_M = 3000.0            # the longest lay looked for
FT_PER_M = 3.280839895


class Lay(NamedTuple):
    length_m: float
    path: list[list[float]]       # [lon, lat] each, the hydrant first

    @property
    def length_ft(self) -> int:
        """To the next 10 ft up: no better is known, and short is the wrong way to be wrong."""
        return math.ceil(round(self.length_m * FT_PER_M, 3) / 10) * 10


def lays(graph: Graph | None, call: tuple[float, float], hydrants: Iterable[tuple[Hashable, float, float]],
         street: str = "") -> dict[Hashable, Lay]:
    """The shortest lay from each hydrant (key, lon, lat) to the call (lon, lat). street: the one the call's address names
    ("" unknown). A hydrant with no way has no entry."""
    if graph is None:
        return {}
    goal = _join(graph, *call, street)
    if goal is None:
        return {}
    from_hydrant = {key: ((lon, lat), s) for key, lon, lat in hydrants if (s := _join(graph, lon, lat)) is not None}
    dist, prev = _spread(graph, goal, {s["edge"] for _, s in from_hydrant.values()})
    out = {}
    for key, (at, s) in from_hydrant.items():
        way = _way(graph, s, goal, dist, prev)
        if way is not None:
            path = [[round(x, 6), round(y, 6)] for x, y in [list(at), *way, list(call)]]
            path = _dedupe(path)
            length = _metres(path)
            if length <= MAX_M:
                out[key] = Lay(length, path)
    return out


def _join(graph: Graph, lon: float, lat: float, street: str = "") -> dict | None:
    """Where hose from (lon, lat) meets the streets: the nearest point of `street` within REACH_M, else of any street or
    service road. Never by a stretch that crosses a highway. As Graph.snap: {edge, off (m from a), len, lon, lat}."""
    here = graph.to_xy(lon, lat)
    near = [(e, graph.xy(e)) for e in graph.near_edges(*here, REACH_M)]
    shut = [pts for e, pts in near if graph.limited(e)]
    want = street_key(street) if street else ""
    found = []
    for e, pts in near:
        # a lot's aisle joined to no street is not where the hose goes; a street apart from the rest is
        if graph.limited(e) or (graph.ecls[e] == SERVICE and not graph.main[graph.ea[e]]):
            continue
        d, off, i, t = graph._onto(pts, *here)
        if d <= REACH_M:
            found.append((not (want and want in graph.street_keys(e)), d, e, off, i, t))
    for _, d, e, off, i, t in sorted(found):
        (x1, y1), (x2, y2) = graph.xy(e)[i:i + 2]
        # up to just short of the street: a ramp's end on the street, at that very corner, is not in the way
        short = max(0.0, 1 - 0.5 / d) if d else 0.0
        end = tuple(h + (s - h) * short for h, s in zip(here, (x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)))
        if d and any(_crosses(here, end, pts) for pts in shut):
            continue
        (lon1, lat1), (lon2, lat2) = graph.ll(e)[i:i + 2]
        return {"edge": e, "off": min(off, graph.elen[e]), "len": graph.elen[e],
                "lon": lon1 + (lon2 - lon1) * t, "lat": lat1 + (lat2 - lat1) * t}
    return None


def _crosses(p, q, line) -> bool:
    """Does the stretch p -> q meet the line (points)? Touching counts."""
    def side(a, b, c):
        v = (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])
        return (v > 1e-6) - (v < -1e-6)
    return any(side(p, q, a) != side(p, q, b) and side(a, b, p) != side(a, b, q) for a, b in zip(line, line[1:]))


def _spread(graph: Graph, goal: dict, edges: set[int]) -> tuple[dict[int, float], dict[int, tuple[int, int]]]:
    """Metres from the call's street point to each junction, and the (edge, junction before) it was reached by: until
    both ends of every one of `edges` are settled, or MAX_M."""
    e = goal["edge"]
    dist = {graph.ea[e]: goal["off"]}
    dist[graph.eb[e]] = min(dist.get(graph.eb[e], math.inf), goal["len"] - goal["off"])
    prev: dict[int, tuple[int, int]] = {}
    heap = [(d, n) for n, d in dist.items()]
    heapq.heapify(heap)
    left = {n for x in edges for n in (graph.ea[x], graph.eb[x])}
    done: set[int] = set()
    while heap and left:
        d, n = heapq.heappop(heap)
        if n in done or d > MAX_M:
            continue
        done.add(n)
        left.discard(n)
        for half in graph.adj[n]:
            x = half >> 1
            if graph.limited(x):
                continue
            to = graph.ea[x] if half & 1 else graph.eb[x]
            if d + graph.elen[x] < dist.get(to, math.inf):
                dist[to] = d + graph.elen[x]
                prev[to] = (x, n)
                heapq.heappush(heap, (dist[to], to))
    return {n: dist[n] for n in done}, prev


def _way(graph: Graph, s: dict, goal: dict, dist: dict, prev: dict) -> list[list[float]] | None:
    """The street part of a lay, from the hydrant's street point s to the call's."""
    e, off = s["edge"], s["off"]
    best, node, end = min((off + dist.get(graph.ea[e], math.inf), graph.ea[e], 0.0),
                          (s["len"] - off + dist.get(graph.eb[e], math.inf), graph.eb[e], s["len"]))
    if e == goal["edge"] and abs(off - goal["off"]) <= best:              # the same block: straight along it
        return _stretch(graph, e, off, goal["off"])
    if best == math.inf:
        return None
    way = _stretch(graph, e, off, end)
    while node in prev:
        x, before = prev[node]
        way += _stretch(graph, x, *((0.0, graph.elen[x]) if node == graph.ea[x] else (graph.elen[x], 0.0)))
        node = before
    g, a_side = goal["edge"], node == graph.ea[goal["edge"]]
    if graph.ea[g] == graph.eb[g]:                                         # a loop off one junction: its nearer side
        a_side = goal["off"] <= goal["len"] - goal["off"]
    return way + _stretch(graph, g, 0.0 if a_side else goal["len"], goal["off"])


def _stretch(graph: Graph, e: int, start: float, end: float) -> list[list[float]]:
    pts = graph._part(e, min(start, end), max(start, end))
    return pts if start <= end else pts[::-1]
