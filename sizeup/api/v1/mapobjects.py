"""/api/v1/map/* (#1709, docs/mobile-api.md section 5.5): what is on the app's map with no call open. The `map_objects`
feature; signed-in app users, the same rights as a call's (sizeup/cad/mapobjects.py reads, this shapes). Field names are
a call's: a road item's are `around.roads` items' (AroundRoad), a notice's are `place_notices`' (PlaceNotice), a
hydrant's are a size-up's (Hydrant).

Closures and notices are one short-lived answer with an ETag, not the change log: road items come from outside feeds,
which log nothing, and both end by the clock."""
from __future__ import annotations

import json

from sizeup.roadprojects import representative

from . import paging
from .errors import error
from .rev import rev_of
from .serialize import hydrant_facts, scrub, sid

ROADS_CACHE = "private, max-age=30"
HYDRANTS_CACHE = "private, max-age=60"        # one out of service shows within a minute
FIREHOUSES_CACHE = "private, max-age=3600"
SITES_CACHE = "private, max-age=60"
CLOSURES_MAX, NOTICES_MAX = 200, 100
VERTICES_MAX = 500                            # a road item's shape; a longer one is thinned
HYDRANTS_MAX, FIREHOUSES_MAX, SITES_MAX = 10000, 100, 2000
CHECKED_STEP_S = 900.0                        # a last-read time is rounded down to this, so the answer's rev holds


def _thin(line: list, keep: int) -> list:
    """At most `keep` of a line's or ring's points, its ends kept."""
    if len(line) <= keep:
        return line
    step = (len(line) - 1) / (keep - 1)
    return [line[round(i * step)] for i in range(keep)]


def _shape(g: dict | None) -> dict | None:
    """The record's GeoJSON with at most VERTICES_MAX points in all (each line or ring gets its share, 4 at least)."""
    if not g or not g.get("coordinates"):
        return None
    t, c = g.get("type"), g["coordinates"]
    if t == "Point":
        return {"type": t, "coordinates": list(c[:2])}
    parts = [c] if t == "LineString" else c if t in ("MultiLineString", "Polygon") else \
        [ring for poly in c for ring in poly] if t == "MultiPolygon" else None
    if parts is None:
        return None
    share = max(4, VERTICES_MAX // max(1, len(parts)))
    if t == "LineString":
        return {"type": t, "coordinates": _thin(c, share)}
    if t == "MultiPolygon":
        return {"type": t, "coordinates": [[_thin(r, share) for r in poly] for poly in c[:VERTICES_MAX // 4]]}
    return {"type": t, "coordinates": [_thin(r, share) for r in c[:VERTICES_MAX // 4]]}


def _closure(r: dict, win: list, text: str) -> dict:
    shape = _shape(r.get("geometry"))
    at = None
    if shape is not None:
        at = representative(shape)
    return {"id": str(r["id"]), "kind": r.get("kind") or "", "closure": r.get("closure") or "", "text": text,
            "road": r.get("road") or "", "cross_from": r.get("cross_from") or "", "cross_to": r.get("cross_to") or "",
            "from": win[0], "until": win[1], "updated": r.get("updated"), "source": r.get("source") or "",
            "on_map": "none" if shape is None else "point" if shape["type"] == "Point" else "shape",
            "geometry": shape, "lat": at[0] if at else None, "lon": at[1] if at else None}


def _notice(n: dict) -> dict:
    placed = n["lat"] is not None and n["lon"] is not None and not n.get("doubted")
    return {"incident_id": sid(n["incident_id"]), "what": n["what"], "kind": n["code"], "title": n["title"],
            "from_at": n["from_at"], "until_at": n["until_at"], "open_ended": n["open_ended"],
            **({"place": n["place"]} if n.get("place") else {}), "address": scrub(n["address"]),
            "on_map": "point" if placed else "none",
            "lat": n["lat"] if placed else None, "lon": n["lon"] if placed else None}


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


def get_roads(ctx) -> tuple:
    r, refused = _ready(ctx)
    if refused:
        return refused
    now, failed = r.clock(), []
    got = _part(ctx, "closures", lambda: r.map.closures(now), failed)
    closures, checked, local = None, None, False
    cut = []
    if got is not None:
        # full closures first, so a cut never loses one
        items = sorted((_closure(*x) for x in got["records"]), key=lambda c: (c["closure"] != "full", c["id"]))
        if len(items) > CLOSURES_MAX:
            cut.append("closures")
        closures = items[:CLOSURES_MAX]
        local = got["local_checked"]
        checked = min(got["read"].values()) // CHECKED_STEP_S * CHECKED_STEP_S
    said = _part(ctx, "notices", r.map.notices, failed)
    notices = None
    if said is not None:
        said = [n for n in said if n["until_at"] is None or n["until_at"] > now]
        if len(said) > NOTICES_MAX:
            cut.append("notices")
        notices = [_notice(n) for n in said[:NOTICES_MAX]]
    obj = {"closures": closures, "checked_at": checked, "local_checked": local,
           "notices": notices, "truncated": cut, "failed": failed}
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
    rows = [{"id": str(f.get("id") or f["name"]), "name": f["name"], "short": f.get("short") or "",
             "address": f.get("address") or "", "lat": f["ll"][1], "lon": f["ll"][0]} for f in r.map.firehouses()]
    rows = rows[:FIREHOUSES_MAX]
    version = rev_of(rows)
    return _answer(ctx.headers, {"version": version, "firehouses": rows}, version, FIREHOUSES_CACHE)


def get_sites(ctx) -> tuple:
    r, refused = _ready(ctx, "site_info")          # (what an entry opens is GET /api/v1/site, that feature's)
    if refused:
        return refused
    now = r.clock()
    found = r.map.sites(r.may(ctx.principal), now)
    rows = sorted(({"id": rev_of(s["key"]), "building": s["building"], "lat": s["lat"], "lon": s["lon"]} for s in found),
                  key=lambda s: s["id"])
    obj = {"sites": rows[:SITES_MAX], "truncated": len(rows) > SITES_MAX}
    rev = rev_of(obj)
    return _answer(ctx.headers, {**obj, "rev": rev, "server_time": now}, rev, SITES_CACHE)
