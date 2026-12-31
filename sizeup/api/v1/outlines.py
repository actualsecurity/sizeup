"""/api/v1 map outlines (#1709, docs/mobile-api.md section 5.6): building outlines with their house numbers, driveways,
parking lots and walls, by fixed map tile, small enough for a phone to keep.

From what the hub already holds: the county GIS layers (sizeup/gis.py; the department's own buildings over the county's)
and the address points, matched to buildings as a call's address is (sizeup/cad/footprints.py). Nothing is fetched and no
request computes anything: every tile is made, encoded and gzipped on a thread of its own, once per version of the data;
until the first is ready the reads are 503, and a newer version is made while the old one serves.

A building's id is the hub's ref for it ("buildings/<id>", as the other map reads name buildings); the other shapes' ids
are made from their geometry. Only the geometry, an id and the house numbers leave: no property of a county feature is ever copied (the parcels carry
owners' names).

The encoding ("delta-1"): a ring or line is one flat list of integers [x0, y0, dx1, dy1, ...] in steps of 1/SCALE degree
from the tile's `origin` [lon, lat]: the first pair the point's offset, every later pair the step from the point before.
lon = origin[0] + x / scale, lat = origin[1] + y / scale. A ring's closing point is left out."""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import threading
import time
from datetime import datetime, timezone

from sizeup.gis import ATTRIBUTION

from . import paging
from .errors import error
from .rev import rev_of

ZOOM = 15                          # a tile is about 0.9 km here: a call's surroundings are 1 to 4, our area about 200
SCALE = 200_000                    # steps a degree (0.55 m north, 0.42 m east): the county's outlines are simplified to 0.3 m
FORMAT = "delta-1"
KINDS = ("buildings", "driveways", "parking", "walls")
LINES = ("walls",)
NUMBERS_MAX = 24                   # house numbers a building carries at most
TILE_BYTES_MAX = 768 * 1024        # a tile's JSON at most; over it whole kinds are left out, in this order, and named
DROP = ("walls", "parking", "driveways")
CACHE = "private, max-age=3600"
RETRY_S = 10
PACE_N = 512
JSON = "application/json"


def _rest() -> None:
    time.sleep(0.005)              # the build gives way to the requests (as the GIS cache read does)


def tile_of(lon: float, lat: float, z: int = ZOOM) -> tuple[int, int]:
    """The Web Mercator ("slippy map") tile of a point."""
    n = 2 ** z
    return int((lon + 180) / 360 * n), int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)


def tile_bounds(x: int, y: int, z: int = ZOOM) -> tuple[float, float, float, float]:
    """(west, south, east, north)."""
    n = 2 ** z

    def lat(row):
        return math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * row / n))))
    return x / n * 360 - 180, lat(y + 1), (x + 1) / n * 360 - 180, lat(y)


def encode(points: list, origin: tuple, ring: bool) -> list[int]:
    """A ring or line as delta-1; [] when too little is left of it at this scale."""
    out: list[int] = []
    first = last = None
    for p in points:
        at = (round((p[0] - origin[0]) * SCALE), round((p[1] - origin[1]) * SCALE))
        if at == last:
            continue
        out.extend(at if last is None else (at[0] - last[0], at[1] - last[1]))
        first, last = first or at, at
    if ring and len(out) > 2 and last == first:
        del out[-2:]
    return out if len(out) >= (6 if ring else 4) else []


def _parts(kind: str, g: dict) -> list:
    """A geometry's separate shapes: each polygon's rings, or each line."""
    t, c = (g or {}).get("type"), (g or {}).get("coordinates") or []
    if kind in LINES:
        return [c] if t == "LineString" else list(c) if t == "MultiLineString" else []
    return [c] if t == "Polygon" else list(c) if t == "MultiPolygon" else []


def _shape(kind: str, part: list) -> tuple[tuple, tuple] | None:
    """(the tile the shape belongs to: its box's middle; its box)."""
    pts = part if kind in LINES else (part[0] if part else [])
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    box = (min(xs), min(ys), max(xs), max(ys))
    return tile_of((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), box


def _id(kind: str, part: list) -> str:
    """The same shape has the same id whenever it is read (the county's features carry none that lasts)."""
    return hashlib.sha256(f"{kind}:{json.dumps(part, separators=(',', ':'))}".encode()).hexdigest()[:10]


def _numbers(have: set, street) -> list[str]:
    """A building's house numbers: by street, then number and letter; each once."""
    out = dict.fromkeys(f"{n}{suf.upper()}" for n, suf, sid in sorted(have, key=lambda t: (street(t[2]), t[0], t[1])))
    return list(out)[:NUMBERS_MAX]


def _body(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def build(features: dict, numbers: dict, street, date: str, ref_of, pace=None) -> tuple[dict, dict]:
    """(the index, {(x, y): (version, the gzipped tile)}). features: {kind: GeoJSON features}; numbers: {a building's
    ref: its (number, letter, street id)}; street(id): its name; ref_of(feature): a building's ref."""
    tiles: dict[tuple, dict] = {}
    done = 0
    for kind in KINDS:
        for f in features.get(kind) or ():
            done += 1
            if pace is not None and done % PACE_N == 0:
                pace()
            g = f.get("geometry") or {}
            nums, ref = [], ""
            if kind == "buildings":
                ref = ref_of(f)
                nums = _numbers(numbers.get(ref) or set(), street)
            for i, part in enumerate(_parts(kind, g)):
                got = _shape(kind, part)
                if got is None:
                    continue
                key, box = got
                origin = tuple(round(v, 6) for v in tile_bounds(*key)[:2])
                if kind in LINES:
                    path = encode(part, origin, False)
                else:
                    path = [encode(r, origin, True) for r in part]
                    path = [r for r in path if r] if path and path[0] else []
                if not path:
                    continue
                item = {"id": (f"{ref}.{i}" if i else ref) if ref else _id(kind, part), "p": path}
                if nums:
                    item["n"] = nums
                t = tiles.setdefault(key, {"origin": origin, "box": box, "items": {k: {} for k in KINDS}})
                b = t["box"]
                t["box"] = (min(b[0], box[0]), min(b[1], box[1]), max(b[2], box[2]), max(b[3], box[3]))
                have, n = t["items"][kind], 1
                while have.get(item["id"], item) != item:           # two shapes under one ref: both are drawn
                    n += 1
                    item["id"] = f"{item['id'].partition('~')[0]}~{n}"
                have[item["id"]] = item
    out, listed = {}, []
    for (x, y), t in sorted(tiles.items()):
        if pace is not None:
            pace()
        items = {k: [v for _id_, v in sorted(t["items"][k].items())] for k in KINDS}
        left = []
        for kind in DROP:
            if len(_body(items)) <= TILE_BYTES_MAX:
                break
            if items[kind]:
                items[kind], left = [], [*left, kind]
        if len(_body(items)) > TILE_BYTES_MAX:
            continue                                        # buildings alone over it: not listed, never a part
        obj = {"z": ZOOM, "x": x, "y": y, "format": FORMAT, "origin": list(t["origin"]), "scale": SCALE, **items}
        if left:
            obj["left_out"] = left
        version = rev_of(obj)                               # the content alone: a re-read of the same data keeps it
        gz = gzip.compress(_body({**obj, "version": version, "date": date, "credit": ATTRIBUTION}), 6, mtime=0)
        out[(x, y)] = (version, gz)
        listed.append({"x": x, "y": y, "version": version, "bytes": len(gz),
                       "bbox": [round(v, 5) for v in t["box"]]})
    index = {"z": ZOOM, "format": FORMAT, "date": date, "credit": ATTRIBUTION, "tiles": listed}
    return index, out


class Outlines:
    """One per hub. cad: the Cad (its gis, footprints and own buildings)."""

    def __init__(self, cad, log=None):
        self.cad, self.log = cad, log or (lambda msg: None)
        self._lock = threading.Lock()
        self._built: tuple | None = None          # (key, index, tiles): replaced whole, never edited
        self._building: threading.Thread | None = None
        self._failed = None

    def _gis(self):
        g = getattr(self.cad, "gis", None)
        return g if g is not None and "buildings" in getattr(g, "layers", {}) else None

    def _key(self) -> tuple | None:
        """What a build is made from; None while the buildings aren't there."""
        g = self._gis()
        if g is None or not g.cache_loaded or g.status["buildings"].get("at") is None:
            return None
        return (tuple(g.status[k]["rev"] for k in (*KINDS, "parcels") if k in g.layers),
                self.cad.own_buildings.stamp(), id(self.cad.footprints.gaz))

    def configured(self) -> bool:
        return self._gis() is not None

    def current(self) -> tuple | None:
        """(key, index, tiles) as last built, at once; a build is started when the data has moved on."""
        key = self._key()
        built = self._built
        if key is not None and (built is None or built[0] != key) and key != self._failed:
            with self._lock:
                if self._building is None or not self._building.is_alive():
                    self._building = threading.Thread(target=self._build, name="outlines", daemon=True)
                    self._building.start()
        return built

    def wait(self, timeout: float = 30.0) -> None:
        t = self._building
        if t is not None:
            t.join(timeout)

    def start(self, every_s: float = 10.0) -> None:
        """Built ahead and kept current without a phone asking."""
        def run():
            while True:
                try:
                    self.current()
                except Exception as e:  # noqa: BLE001
                    self.log(f"api v1: outlines: {type(e).__name__}")
                time.sleep(every_s)
        threading.Thread(target=run, name="outlines-watch", daemon=True).start()

    def _build(self) -> None:
        key = None
        try:
            own = self.cad.own_buildings
            own.settle()                                    # ours as they are now, over the county's
            key = self._key()
            gis, prints = self.cad.gis, self.cad.footprints
            if key is None:
                return
            features = {k: gis.features(k) for k in KINDS if k in gis.layers}
            numbers = prints.numbers_by_footprint(gis.layer_bbox(gis.layers["buildings"]), pace=_rest)
            streets = getattr(prints.gaz, "streets", {})
            at = min(gis.status[k]["at"] for k in features if gis.status[k]["at"] is not None)
            index, tiles = build(features, numbers, lambda sid: getattr(streets.get(sid), "name", ""),
                                 datetime.fromtimestamp(at, timezone.utc).date().isoformat(),
                                 prints.ref_of, pace=_rest)
            self._built = (key, index, tiles)
            self.log(f"api v1: outlines: {len(tiles)} tiles, {sum(len(t[1]) for t in tiles.values()) / 1e6:.2f} MB")
        except Exception as e:  # noqa: BLE001 - the last good one serves on; the class only, never an address
            self._failed = key
            self.log(f"api v1: outlines not built ({type(e).__name__})")


def _not_ready() -> tuple:
    return error(503, "unavailable", "the outlines are not ready: try again", RETRY_S)


def get_index(ctx) -> tuple:
    o = ctx.outlines
    built = o.current() if o is not None else None
    if built is None:
        if o is not None and o.configured():
            return _not_ready()                             # never an empty list while they are being made
        obj = {"z": ZOOM, "format": FORMAT, "date": "", "credit": ATTRIBUTION, "tiles": []}
    else:
        obj = built[1]
    status, body, extra = paging.answer(ctx.headers, obj, rev_of(obj))
    return status, body, {**extra, "Cache-Control": CACHE}


def get_tile(ctx) -> tuple:
    o = ctx.outlines
    built = o.current() if o is not None else None
    if built is None and o is not None and o.configured():
        return _not_ready()
    z, x, y = (ctx.params[k] for k in ("z", "x", "y"))
    found = None
    if built is not None and z == str(ZOOM) and all(v.isascii() and v.isdigit() and len(v) <= 6 for v in (x, y)):
        found = built[2].get((int(x), int(y)))
    if found is None:
        return error(404, "not_found", "no outlines in this area")
    version, gz = found
    head = {"ETag": paging.etag(version), "Cache-Control": CACHE, "Vary": "Accept-Encoding"}
    if paging.matches(ctx.headers, version):
        return 304, b"", JSON, head
    if "gzip" in str(ctx.headers.get("Accept-Encoding") or "").lower():
        return 200, gz, JSON, {**head, "Content-Encoding": "gzip"}
    return 200, gzip.decompress(gz), JSON, head
