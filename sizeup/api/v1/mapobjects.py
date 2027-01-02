"""/api/v1/map/* (#1709, docs/mobile-api.md section 5.5): what is on the app's map with no call open. The `map_objects`
feature; signed-in app users, the same rights as a call's (sizeup/cad/mapobjects.py reads, this shapes). Field names are
a call's: a road item's are `around.roads` items' (AroundRoad), a notice's are `place_notices`' (PlaceNotice), a
hydrant's are a size-up's (Hydrant).

Closures and notices are one short-lived answer with an ETag, not the change log: road items come from outside feeds,
which log nothing, and both end by the clock."""
from __future__ import annotations

import json
import math

from sizeup.gis import simplify_line

from . import paging
from .errors import error
from .reads import OPEN
from .rev import rev_of
from .serialize import hydrant_facts, scrub, sid

ROADS_CACHE = "private, max-age=30"
HYDRANTS_CACHE = "private, no-cache"          # asked again each time (a 304): never a good one that is out
FIREHOUSES_CACHE = "private, max-age=3600"
SITES_CACHE = "private, max-age=60"
CLOSURES_MAX, NOTICES_MAX = 200, 100
VERTICES_MAX = 500                            # a road item's shape; a longer one is thinned
HYDRANTS_MAX, FIREHOUSES_MAX, SITES_MAX = 10000, 100, 2000
CHECKED_STEP_S = 900.0                        # a last-read time is rounded down to this, so the answer's rev holds
SIMPLIFY_M = 3.0                              # a shape is simplified to this many metres
ORDER = {"full": 0, "ramp": 1, "detour": 2, "lanes": 3}     # what a cut keeps first; anything else after these
SITES_RETRY_S = 5


def _thin(line: list, keep: int) -> list:
    """At most `keep` of a line's or ring's points, its ends kept."""
    if len(line) <= keep:
        return line
    step = (len(line) - 1) / (keep - 1)
    return [line[round(i * step)] for i in range(keep)]


def _line(line: list, share: int, ring: bool = False) -> list:
    """Simplified, six decimals, at most `share` points; [] when it is no line. Thinned first: simplifying a very
    jagged one costs with the square of its points."""
    pts = [[float(c[0]), float(c[1])] for c in line]
    if len({(x, y) for x, y in pts}) < (3 if ring else 2):
        return []
    out = simplify_line(_thin(pts, share), SIMPLIFY_M, ring)
    return [[round(x, 6), round(y, 6)] for x, y in _thin(out, share)]


def _shape(g: dict | None) -> dict | None:
    """The record's GeoJSON simplified, with at most VERTICES_MAX points in all (each line or ring gets its share);
    None when it has none that can be read: that record alone is not drawn."""
    try:
        return _read(g)
    except (TypeError, ValueError, IndexError, KeyError, AttributeError):
        return None


def _read(g: dict | None) -> dict | None:
    if not g or not g.get("coordinates"):
        return None
    t, c = g.get("type"), g["coordinates"]
    if t == "Point":
        return {"type": t, "coordinates": [round(float(c[0]), 6), round(float(c[1]), 6)]}
    if t not in ("LineString", "MultiLineString", "Polygon", "MultiPolygon"):
        return None
    parts = 1 if t == "LineString" else len(c) if t != "MultiPolygon" else sum(len(poly) for poly in c)
    share = max(4, VERTICES_MAX // max(1, parts))
    most = VERTICES_MAX // 4                                    # parts at most
    if t == "LineString":
        out = _line(c, share)
    elif t == "MultiLineString":
        out = [y for x in c[:most] if (y := _line(x, share))]
    elif t == "Polygon":
        out = [y for x in c[:most] if (y := _line(x, share, True))]
    else:
        out = [p for poly in c[:most] if (p := [y for x in poly if (y := _line(x, share, True))])]
    return {"type": t, "coordinates": out} if out else None


def _sign(g: dict) -> tuple[float, float]:
    """(lat, lon) where the sign goes: on the line itself, half-way along it (the longest line or ring)."""
    t, c = g["type"], g["coordinates"]
    if t == "Point":
        return c[1], c[0]
    lines = [c] if t == "LineString" else c if t != "MultiPolygon" else [r for poly in c for r in poly]

    def lengths(line):
        return [math.hypot((b[0] - a[0]) * math.cos(math.radians(a[1])), b[1] - a[1]) for a, b in zip(line, line[1:])]
    line = max(lines, key=lambda x: sum(lengths(x)))
    steps = lengths(line)
    left = sum(steps) / 2
    for (a, b), d in zip(zip(line, line[1:]), steps):
        if d >= left and d > 0:
            f = left / d
            return round(a[1] + (b[1] - a[1]) * f, 6), round(a[0] + (b[0] - a[0]) * f, 6)
        left -= d
    return line[0][1], line[0][0]


_SHAPES: dict[str, tuple] = {}                  # a record's id -> (its geometry object, the shape, the sign's point)


def _drawn(rid: str, g: dict | None) -> tuple:
    """(shape, sign) of a record's geometry, worked out once for each copy of it: not again on every phone's ask."""
    had = _SHAPES.get(rid)
    if had is None or had[0] is not g:
        shape = _shape(g)
        had = (g, shape, _sign(shape) if shape is not None else None)
        if len(_SHAPES) >= 4 * CLOSURES_MAX:
            _SHAPES.clear()
        _SHAPES[rid] = had
    return had[1], had[2]


def _closure(r: dict, win: list, text: str) -> dict:
    shape, at = _drawn(str(r["id"]), r.get("geometry"))
    return {"id": str(r["id"]), "kind": r.get("kind") or "", "closure": r.get("closure") or "", "text": text,
            "road": r.get("road") or "",
            **{k: r[k] for k in ("cross_from", "cross_to") if r.get(k)},
            "from": win[0], "until": win[1], "updated": r.get("updated"), "source": r.get("source") or "",
            "on_map": "none" if shape is None else "point" if shape["type"] == "Point" else "shape",
            "geometry": shape, "lat": at[0] if at else None, "lon": at[1] if at else None}


def _notice(n: dict) -> dict:
    placed = n["lat"] is not None and n["lon"] is not None and n.get("spot") is True
    return {"incident_id": sid(n["incident_id"]), "what": n["what"], "kind": n["code"], "title": n["title"],
            "from": n["from_at"], "until": n["until_at"], "open_ended": n["open_ended"],
            **({"place": n["place"]} if n.get("place") else {}), "address": scrub(n["address"]),
            "on_map": "point" if placed else "none",
            "lat": n["lat"] if placed else None, "lon": n["lon"] if placed else None}


def _step(at: float | None) -> float | None:
    return None if at is None else at // CHECKED_STEP_S * CHECKED_STEP_S


def _part(ctx, name: str, read, failed: list[str]):
    """One part of the answer: None and named in `failed` when it could not be read."""
    try:
        return read()
    except Exception as e:  # noqa: BLE001 - one part never costs the other; the class only
        ctx.reads.log(f"api v1: map {name}: {type(e).__name__}")
        failed.append(name)
        return None


def _ready(ctx, also: str = ""):
    """The reads, or the refusal: no CAD here; a feature this needs is off (as if the path were not there)."""
    on = ctx.features or {}
    if not on.get("reads") or (also and not on.get(also)):
        return None, error(404, "not_found", "no such path")
    if ctx.reads is None:
        return None, error(503, "unavailable", "the CAD is not available here", 5)
    return ctx.reads, None


def _answer(headers, obj: dict, rev: str, cache: str) -> tuple:
    status, body, extra = paging.answer(headers, obj, rev)
    return status, body, {**extra, "Cache-Control": cache}


def _coverage(sources: list[dict], local: bool) -> str:
    """One sentence an app may show with the list, an empty one too: which roads were checked."""
    def joined(current: bool) -> str:
        names = [s["name"] for s in sources if s["closures"] and s["current"] is current]
        return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
    out = f"Road closures checked with {joined(True)}"
    if joined(False):
        out += f", not with {joined(False)}"
    return out + (", local streets included." if local else "; local streets not checked.")


def get_roads(ctx) -> tuple:
    r, refused = _ready(ctx)
    if refused:
        return refused
    now, failed, cut = r.clock(), [], []
    got = _part(ctx, "closures", lambda: r.map.closures(now), failed)
    closures, sources, checked, local, not_dated = None, [], None, False, None
    if got is not None:
        sources = [{"id": i, "name": name, "checked_at": _step(at), "current": current, "closures": can}
                   for i, name, at, current, can in got["sources"]]
    if got is not None and got["records"] is not None:
        # what changes the way in first, so a cut loses the least
        items = sorted((_closure(*x) for x in got["records"]), key=lambda c: (ORDER.get(c["closure"], len(ORDER)), c["id"]))
        if len(items) > CLOSURES_MAX:
            cut.append("closures")
        closures, local, not_dated = items[:CLOSURES_MAX], got["local_checked"], got["not_dated"]
        checked = min((s["checked_at"] for s in sources if s["current"] and s["closures"] and s["checked_at"]), default=None)

    def said() -> list:
        # a notice is a call of the snapshot too: only those this person's snapshot and lists hold, by their own build
        theirs = {i["id"] for _, i in r.incidents_all() if i["status"] in OPEN}
        return [n for n in r.map.notices() if sid(n["incident_id"]) in theirs
                and (n["until_at"] is None or n["until_at"] > now)]
    up = _part(ctx, "notices", said, failed)
    notices = None
    if up is not None:
        if len(up) > NOTICES_MAX:
            cut.append("notices")
        notices = [_notice(n) for n in up[:NOTICES_MAX]]
    obj = {"closures": closures, "checked_at": checked, "local_checked": local, "not_dated": not_dated,
           "sources": sources,
           "coverage": None if closures is None else _coverage(sources, local), "notices": notices, "truncated": cut, "failed": failed}
    rev = rev_of(obj)
    return _answer(ctx.headers, {**obj, "rev": rev, "server_time": now}, rev, ROADS_CACHE)


def get_hydrants(ctx) -> tuple:
    r, refused = _ready(ctx)
    if refused:
        return refused
    got = r.map.hydrants()
    if got is not None and got.get("loading"):
        return error(503, "unavailable", "the hydrants are not loaded yet: try again", 30)
    if got is None:
        return error(404, "not_found", "this hub has no hydrant data")
    # serialized once for each copy of the data: thousands of rows are not worked over on every request
    kept = got.get("answer")
    if kept is None:
        if len(got["rows"]) > HYDRANTS_MAX:
            r.log(f"api v1: map hydrants: over {HYDRANTS_MAX}: not sent")
            return error(503, "unavailable", "too many hydrants to send", 3600)
        rows = sorted((hydrant_facts(h) for h in got["rows"]), key=lambda h: h["id"])
        obj = {"version": rev_of(rows), "date": got["date"], "credit": got["credit"], "hydrants": rows}
        rev = rev_of([obj["version"], obj["date"], obj["credit"]])
        kept = got["answer"] = (rev, json.dumps(obj, separators=(",", ":")).encode())
    rev, body = kept
    head = {"ETag": paging.etag(rev), "Cache-Control": HYDRANTS_CACHE}
    if paging.matches(ctx.headers, rev):
        return 304, b"", "application/json", head
    return 200, body, "application/json", head


def get_firehouses(ctx) -> tuple:
    r, refused = _ready(ctx)
    if refused:
        return refused
    homes = r.map.homes()
    rows = [{"id": str(f.get("id") or f["name"]), "name": f["name"], "short": f.get("short") or "",
             "address": f.get("address") or "", "lat": f["ll"][1], "lon": f["ll"][0],
             **({"out": f["out"]} if "out" in f else {}),
             **({"units": [sid(u) for u in homes[f["name"]]]} if f["name"] in homes else {})}
            for f in r.map.firehouses()]
    rows = rows[:FIREHOUSES_MAX]
    version = rev_of(rows)
    return _answer(ctx.headers, {"version": version, "firehouses": rows}, version, FIREHOUSES_CACHE)


def get_sites(ctx) -> tuple:
    r, refused = _ready(ctx, "site_info")          # (what an entry opens is GET /api/v1/site, that feature's)
    if refused:
        return refused
    now = r.clock()
    found = r.map.sites(r.may(ctx.principal), now)
    if found is None:
        return error(503, "unavailable", "the sites are not ready: try again", SITES_RETRY_S)
    rows = sorted(({"id": rev_of(s["key"]), "building": s["building"], "lat": s["lat"], "lon": s["lon"]} for s in found),
                  key=lambda s: s["id"])
    obj = {"sites": rows[:SITES_MAX], "truncated": len(rows) > SITES_MAX}
    rev = rev_of(obj)
    return _answer(ctx.headers, {**obj, "rev": rev, "server_time": now}, rev, SITES_CACHE)
