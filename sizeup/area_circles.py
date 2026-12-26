"""Circles that cover a district, for a phone to watch ("in the area", docs/mobile-api.md section 10.4): iOS watches
circles only, and at most 20. The district is the smallest polygon around a point (our first firehouse), so no place is
named here. Deterministic: the same shapes give the same circles."""
from __future__ import annotations

import heapq
import math

SAMPLES = 40                 # grid points across the district's longer side
SLACK_M = 80.0               # how far past the edge a circle may reach
MIN_M = 150.0                # iOS does not tell smaller circles apart well
ENOUGH = 0.98                # of the district's points covered
M_PER_DEG = 111_320.0


def rings(geometry: dict) -> list[list]:
    c = geometry.get("coordinates") or []
    if geometry.get("type") == "Polygon":
        return list(c)
    if geometry.get("type") == "MultiPolygon":
        return [r for p in c for r in p]
    return []


def contains(geometry: dict, lon: float, lat: float) -> bool:
    inside = False
    for ring in rings(geometry):
        for (x1, y1, *_), (x2, y2, *_) in zip(ring, ring[1:] + ring[:1]):
            if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
                inside = not inside
    return inside


def _extent(geometry: dict) -> float:
    pts = [p for r in rings(geometry) for p in r]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return (max(xs) - min(xs)) * (max(ys) - min(ys))


def around(geometries: list[dict], lon: float, lat: float) -> dict | None:
    """The smallest of these that has the point."""
    return min((g for g in geometries if contains(g, lon, lat)), key=_extent, default=None)


def cover(geometry: dict, limit: int) -> list[tuple[float, float, float]]:
    """[(lat, lon, radius_m)], at most `limit`, the biggest gain first."""
    pts = [p for r in rings(geometry) for p in r]
    if limit <= 0 or not pts:
        return []
    lon0, lat0 = min(p[0] for p in pts), min(p[1] for p in pts)
    kx = M_PER_DEG * math.cos(math.radians(lat0))

    def xy(p):
        return (p[0] - lon0) * kx, (p[1] - lat0) * M_PER_DEG

    edges = []
    for ring in rings(geometry):
        q = [xy(p) for p in ring]
        edges += list(zip(q, q[1:] + q[:1]))

    def to_edge(x, y):
        best = math.inf
        for (x1, y1), (x2, y2) in edges:
            dx, dy = x2 - x1, y2 - y1
            t = max(0.0, min(1.0, ((x - x1) * dx + (y - y1) * dy) / (dx * dx + dy * dy))) if dx or dy else 0.0
            best = min(best, math.hypot(x - x1 - t * dx, y - y1 - t * dy))
        return best

    wide, high = max(xy(p)[0] for p in pts), max(xy(p)[1] for p in pts)
    step = max(wide, high) / SAMPLES or 1.0
    inside = []
    for i in range(int(wide / step) + 1):
        for j in range(int(high / step) + 1):
            x, y = (i + 0.5) * step, (j + 0.5) * step
            if contains(geometry, lon0 + x / kx, lat0 + y / M_PER_DEG):
                inside.append((x, y, max(MIN_M, to_edge(x, y) + SLACK_M)))
    left, out = set(range(len(inside))), []

    def reached(c):
        x, y, r = c
        return {i for i in left if (inside[i][0] - x) ** 2 + (inside[i][1] - y) ** 2 <= r * r}

    # a circle's gain only shrinks as others are taken: only the ones at the top are counted again
    best = [(-len(reached(c)), n) for n, c in enumerate(inside)]
    heapq.heapify(best)
    while best and len(out) < limit and len(left) > (1 - ENOUGH) * len(inside):
        _, n = heapq.heappop(best)
        got = reached(inside[n])
        if best and len(got) < -best[0][0]:
            heapq.heappush(best, (-len(got), n))
            continue
        if not got:
            break
        left -= got
        x, y, r = inside[n]
        out.append((round(lat0 + y / M_PER_DEG, 5), round(lon0 + x / kx, 5), float(round(r))))
    return out
