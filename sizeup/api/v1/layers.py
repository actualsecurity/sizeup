"""/api/v1 map layers (#565, docs/mobile-api.md section 5.3): the slow-changing points the web map shows that the app
does not ship with, from what the hub already holds: the rail assets copy (sizeup/railassets.py) and the gazetteer's
highway mile markers (sizeup/roads.py). Nothing is fetched and the CAD is not asked. A layer is built once for each
copy of its data, and its version is made from its points alone."""
from __future__ import annotations

import math
from datetime import datetime, timezone

from sizeup import railassets, roads as roads_mod

from . import paging
from .errors import error
from .rev import rev_of

CACHE = "private, max-age=3600"
_NO_TICKS: dict = {}                   # no line model yet (one object: "not changed" while there is none)
MAX_POINTS = 5000                      # the spec's: a layer larger than this is not listed (never a part of one)


def _point(lat, lon, kind: str, label, route="", direction="") -> dict | None:
    try:
        lat, lon = round(float(lat), 6), round(float(lon), 6)
    except (TypeError, ValueError):
        return None
    label = str(label or "").strip()[:24]
    if not label or not math.isfinite(lat) or not math.isfinite(lon) or abs(lat) > 90 or abs(lon) > 180:
        return None
    out = {"lat": lat, "lon": lon, "kind": kind, "label": label}
    if route:
        out["route"] = str(route)[:24]
    if direction:
        out["dir"] = str(direction)[:4]
    return out


def _number(label: str) -> float:
    """The number a label starts with ("243A" -> 243), for the order; none: last."""
    digits = ""
    for c in label:
        if not (c in "0123456789" or (c == "." and "." not in digits)):
            break
        digits += c
    try:
        return float(digits)
    except ValueError:
        return math.inf


def _order(p: dict) -> tuple:
    return (p.get("route", ""), p.get("dir", ""), _number(p["label"]), p["label"], p["kind"], p["lat"], p["lon"])


def _tick(ends) -> list | None:
    """A structure's line across the tracks ([[lon, lat] x2], railassets.RailRef.ticks) as two points; None: no line."""
    try:
        (ax, ay), (bx, by) = ends
        out = [{"lat": round(float(y), 6), "lon": round(float(x), 6)} for x, y in ((ax, ay), (bx, by))]
    except (TypeError, ValueError):
        return None
    ok = all(math.isfinite(p["lat"]) and math.isfinite(p["lon"]) and abs(p["lat"]) <= 90 and abs(p["lon"]) <= 180 for p in out)
    return out if ok else None


def _poles(doc: dict, ticks: dict) -> list:
    out = []
    for p in doc.get("poles") or []:
        point = _point(p.get("lat"), p.get("lon"), "pole", p.get("id"))
        if point is not None and (tick := _tick(ticks.get(p.get("id")))) is not None:
            point["tick"] = tick
        out.append(point)
    return out


def _rail_mileposts(doc: dict) -> list:
    out = []
    for m in doc.get("mileposts") or []:
        mp = float(m["mp"])
        whole = mp.is_integer()
        out.append(_point(m.get("lat"), m.get("lon"), "milepost" if whole else "tenth", int(mp) if whole else mp))
    return out


def _highway(places: dict) -> list:
    out = []
    for m in places.get("mileposts") or []:
        value = str(m.get("value") or "").strip()
        try:
            whole = not value or float(value).is_integer()      # the web map's own rule
        except ValueError:
            whole = False
        out.append(_point(m.get("lat"), m.get("lon"), "milepost" if whole else "tenth", value or m.get("label"),
                          m.get("route"), m.get("dir")))
    return out


class Layers:
    """trains: sizeup/trains.py Trains (its rail assets, and its line model's ticks); roads: sizeup/roads.py Roads (its
    mile markers). Either may be None. Every source replaces its data whole, never edits it, so "the same object" means
    "not changed"."""

    def __init__(self, trains=None, roads=None, log=None):
        self.trains, self.roads, self.log = trains, roads, log or (lambda msg: None)
        self._built: dict[str, tuple] = {}                  # key -> (the data it was built from, layer or None)

    def _sources(self):
        """(key, data, build, source, date, credit) for each layer the hub has data for; data: what build() is given."""
        doc = getattr(getattr(self.trains, "assets", None), "doc", None)
        if doc:
            day = datetime.fromtimestamp(doc["at"], timezone.utc).date().isoformat()
            # the web map's line across the tracks at each structure: there once the trains' line is loaded
            ticks = getattr(getattr(getattr(self.trains, "model", None), "ref", None), "ticks", None)
            for key, data, build in (("rail-poles", (doc, ticks if ticks is not None else _NO_TICKS), _poles),
                                     ("rail-mileposts", (doc,), _rail_mileposts)):
                yield key, data, build, railassets.SOURCE, day, railassets.ATTRIBUTION
        places = getattr(self.roads, "places", None)
        if places:
            yield ("highway-mileposts", (places,), _highway, roads_mod.MARKER_SOURCE, self.roads.places_built,
                   roads_mod.MARKER_CREDIT)

    def _layer(self, key: str, data: tuple, build) -> dict | None:
        have = self._built.get(key)
        if have is not None and all(a is b for a, b in zip(have[0], data)):
            return have[1]
        layer = None
        try:
            points = sorted((p for p in build(*data) if p is not None), key=_order)
            if len(points) > MAX_POINTS:
                self.log(f"api v1: layer {key}: {len(points)} points, over {MAX_POINTS}: not listed")
            elif points:
                layer = {"key": key, "version": rev_of(points), "points": points}
        except Exception as e:  # noqa: BLE001 - one layer's bad data costs that layer only
            self.log(f"api v1: layer {key} not built: {type(e).__name__}")
        self._built[key] = (data, layer)
        return layer

    def all(self) -> list[tuple[dict, dict]]:
        """[(what the list says, the layer)]."""
        out = []
        for key, data, build, source, day, credit in self._sources():
            layer = self._layer(key, data, build)
            if layer is not None:
                out.append(({"key": key, "version": layer["version"], "source": source, "date": day, "credit": credit,
                             "count": len(layer["points"])}, layer))
        return out


def _answer(headers, obj: dict, rev: str) -> tuple:
    status, body, extra = paging.answer(headers, obj, rev)
    return status, body, {**extra, "Cache-Control": CACHE}


def get_layers(ctx) -> tuple:
    obj = {"layers": [said for said, _ in ctx.layers.all()] if ctx.layers is not None else []}
    return _answer(ctx.headers, obj, rev_of(obj))


def get_layer(ctx) -> tuple:
    for said, layer in ctx.layers.all() if ctx.layers is not None else []:
        if said["key"] == ctx.params["key"]:
            return _answer(ctx.headers, layer, layer["version"])
    return error(404, "not_found", "no such layer")
