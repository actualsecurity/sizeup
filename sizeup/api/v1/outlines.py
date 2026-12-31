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
lon = origin[0] + x / scale, lat = origin[1] + y / scale. A ring's closing point is left out. `p` of an area is its rings,
the outside first and then any holes; `p` of a wall is its one line; a shape of several parts has the others in `more`,
each like `p`. A building's `n` is [label, x, y] (where its address point is, from the origin, not a step) or [label].
api/openapi/v1/vectors/outlines.json is a tile and what it decodes to, for both sides' tests."""
from __future__ import annotations

import gzip
import hashlib
import io
import json
import math
import threading
import time
from datetime import datetime, timezone

from sizeup.gis import ATTRIBUTION

from . import documents, paging
from .audio import Download
from .errors import error
from .rev import rev_of

ZOOM = 15                          # a tile is about 0.9 km here: a call's surroundings are 1 to 4, our area about 200
SCALE = 1_000_000                  # steps a degree (0.11 m): exact for what the hub holds, which is simplified to 0.3 m
FORMAT = "delta-1"
KINDS = ("buildings", "driveways", "parking", "walls")
LINES = ("walls",)
NUMBERS_MAX = 24                   # house numbers a building carries at most
TILE_BYTES_MAX = 768 * 1024        # a tile's JSON at most; over it whole kinds are left out, in this order, and named
DROP = ("walls", "parking", "driveways")
CACHE = "private, max-age=3600"
RETRY_S = 10
RETRY_FIRST_S, RETRY_MAX_S = 180.0, 3600.0   # a build that failed: again after this, doubling while it fails
PACE_WORK_S, PACE_REST_S = 0.02, 0.01   # the build: 20 ms of work, then 10 ms for the requests
JSON = "application/json"
GZIP = "application/gzip"


class _Pace:
    """Called often; rests when it has been working for PACE_WORK_S."""

    def __init__(self):
        self.since = time.monotonic()

    def __call__(self) -> None:
        if time.monotonic() - self.since >= PACE_WORK_S:
            time.sleep(PACE_REST_S)
            self.since = time.monotonic()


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


def _box(kind: str, part: list) -> tuple | None:
    pts = part if kind in LINES else (part[0] if part else [])
    if not pts:
        return None
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _id(kind: str, part: list) -> str:
    """The same shape has the same id whenever it is read (the county's features carry none that lasts)."""
    return hashlib.sha256(f"{kind}:{json.dumps(part, separators=(',', ':'))}".encode()).hexdigest()[:10]


def _numbers(have: dict, street, origin: tuple) -> list[list]:
    """A building's house numbers, by street, then number and letter; each once: [label, x, y] where its address point is
    this building's (x, y in the tile's steps from origin), else [label]."""
    out: dict[str, list] = {}
    for n, suf, sid in sorted(have, key=lambda t: (street(t[2]), t[0], t[1])):
        label, spot = f"{n}{suf.upper()}", have[(n, suf, sid)]
        if label not in out or (spot and len(out[label]) == 1):
            out[label] = [label, *([round((spot[0] - origin[0]) * SCALE), round((spot[1] - origin[1]) * SCALE)] if spot else [])]
    return list(out.values())[:NUMBERS_MAX]


def _body(obj: dict) -> bytes:
    return json.dumps(obj, separators=(",", ":")).encode()


def _gather(features: dict, ref_of, pace) -> dict:
    """{kind: {id: [its shapes]}}. A building's id is ref_of's: the parts of one building are one entry."""
    out: dict[str, dict] = {k: {} for k in KINDS}
    for kind in KINDS:
        for f in features.get(kind) or ():
            if pace is not None:
                pace()
            ref = ref_of(f) if kind == "buildings" else ""
            for part in _parts(kind, f.get("geometry") or {}):
                if _box(kind, part) is not None:
                    out[kind].setdefault(ref or _id(kind, part), []).append(part)
    return out


def _encoded(kind: str, part: list, origin: tuple):
    """A line, or a polygon's rings (the outside first, then the holes that are left at this scale); None: too small."""
    if kind in LINES:
        return encode(part, origin, False) or None
    outside = encode(part[0], origin, True)
    return [outside, *(h for h in (encode(r, origin, True) for r in part[1:]) if h)] if outside else None


def build(features: dict, numbers: dict, street, date: str, ref_of, pace=None) -> tuple[dict, dict, tuple]:
    """(the index, {(x, y): (version, the gzipped tile)}, (the ETag, every tile in one gzipped file)). features: {kind:
    GeoJSON features}; numbers: {a building's ref: {(number, letter, street id): (lon, lat) or None}}; street(id): its
    name; ref_of(feature): a building's ref."""
    tiles: dict[tuple, list] = {}                          # (x, y) -> [(kind, id, its shapes, their box)]
    for kind, shapes in _gather(features, ref_of, pace).items():
        for ident, parts in shapes.items():
            if pace is not None:
                pace()
            boxes = [_box(kind, p) for p in parts]
            box = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
            tiles.setdefault(tile_of((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), []).append((kind, ident, parts, box))
    head = {"z": ZOOM, "format": FORMAT, "date": date, "credit": ATTRIBUTION}
    out, listed = {}, []
    whole = io.BytesIO()                                   # one tile at a time into both: little is held at once
    with gzip.GzipFile(fileobj=whole, mode="wb", compresslevel=6, mtime=0) as every:
        every.write(_body(head)[:-1] + b',"tiles":[')
        for (x, y), shapes in sorted(tiles.items()):
            made = _tile(x, y, shapes, numbers, street, pace)
            if made is None:
                continue
            obj, box = made
            version = rev_of(obj)                          # the content alone: a re-read of the same data keeps it
            raw = _body({**obj, "version": version, "date": date, "credit": ATTRIBUTION})
            every.write(b"," + raw if out else raw)
            gz = gzip.compress(raw, 6, mtime=0)
            out[(x, y)] = (version, gz)
            listed.append({"x": x, "y": y, "version": version, "bytes": len(gz), "bbox": [round(v, 5) for v in box]})
        every.write(b"]}")
    data = whole.getvalue()
    return {**head, "tiles": listed}, out, (f'"{hashlib.sha256(data).hexdigest()[:32]}"', data)


def _tile(x: int, y: int, shapes: list, numbers: dict, street, pace) -> tuple[dict, tuple] | None:
    """(one tile without its version, the box of what it holds); None: nothing to draw, or too much even without what
    may be left out."""
    origin = tuple(round(v, 6) for v in tile_bounds(x, y)[:2])
    found: dict[str, dict] = {k: {} for k in KINDS}
    boxes = []
    for kind, ident, parts, box in shapes:
        if pace is not None:
            pace()
        paths = [e for p in parts if (e := _encoded(kind, p, origin)) is not None]
        if not paths:
            continue
        if len(paths) > 1:                                 # the same order whatever order the county gave them in
            paths = list({json.dumps(e): e for e in sorted(paths, key=json.dumps)}.values())
        item = {"id": ident, "p": paths[0]}
        if len(paths) > 1:
            item["more"] = paths[1:]
        if kind == "buildings" and (nums := _numbers(numbers.get(ident) or {}, street, origin)):
            item["n"] = nums
        found[kind][ident] = item
        boxes.append(box)
    if not boxes:
        return None
    items = {k: [v for _id_, v in sorted(found[k].items())] for k in KINDS}
    left = []
    for kind in DROP:
        if len(_body(items)) <= TILE_BYTES_MAX:
            break
        if items[kind]:
            items[kind], left = [], [*left, kind]
    if len(_body(items)) > TILE_BYTES_MAX:
        return None                                        # buildings alone over it: not listed, never a part
    obj = {"z": ZOOM, "x": x, "y": y, "format": FORMAT, "origin": list(origin), "scale": SCALE, **items}
    if left:
        obj["left_out"] = left
    return obj, (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))


class Outlines:
    """One per hub. cad: the Cad (its gis, footprints and own buildings)."""

    def __init__(self, cad, log=None):
        self.cad, self.log = cad, log or (lambda msg: None)
        self._lock = threading.Lock()
        self._built: tuple | None = None          # (key, index, tiles, whole): replaced whole, never edited
        self._building: threading.Thread | None = None
        self._failed: tuple | None = None         # (key, failures in a row, not again before)
        self.clock = time.monotonic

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
        """(key, index, tiles, whole) as last built, at once; a build is started when the data has moved on."""
        key = self._key()
        built = self._built
        failed = self._failed
        waiting = failed is not None and failed[0] == key and self.clock() < failed[2]
        if key is not None and (built is None or built[0] != key) and not waiting:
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
            key = self._key()                               # (what a failure before the next line is filed under)
            own = self.cad.own_buildings
            own.settle()                                    # ours as they are now, over the county's
            key = self._key()
            gis, prints = self.cad.gis, self.cad.footprints
            if key is None:
                return
            pace = _Pace()
            features = {k: gis.features(k) for k in KINDS if k in gis.layers}
            numbers = prints.numbers_by_footprint(gis.layer_bbox(gis.layers["buildings"]), pace=pace)
            streets = getattr(prints.gaz, "streets", {})
            at = min(gis.status[k]["at"] for k in features if gis.status[k]["at"] is not None)
            index, tiles, whole = build(features, numbers, lambda sid: getattr(streets.get(sid), "name", ""),
                                 datetime.fromtimestamp(at, timezone.utc).date().isoformat(),
                                 prints.ref_of, pace=pace)
            self._built = (key, index, tiles, whole)
            self._failed = None
            self.log(f"api v1: outlines: {len(tiles)} tiles, {sum(len(t[1]) for t in tiles.values()) / 1e6:.2f} MB")
        except Exception as e:  # noqa: BLE001 - the last good one serves on; the class only, never an address
            n = self._failed[1] + 1 if self._failed is not None else 1
            wait = min(RETRY_MAX_S, RETRY_FIRST_S * 2 ** min(n - 1, 10))
            self._failed = (key, n, self.clock() + wait)
            self.log(f"api v1: outlines not built ({type(e).__name__}); next try in {wait / 60:.0f} min")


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


def get_all(ctx) -> tuple:
    """Every tile in one gzip file, made with the tiles: sent in pieces with Range, as a document is, holding no request
    slot while its bytes go."""
    o = ctx.outlines
    built = o.current() if o is not None else None
    if built is None and o is not None and o.configured():
        return _not_ready()
    etag, data = built[3] if built is not None else build({}, {}, None, "", None)[2]      # no data: no tiles
    head = {"ETag": etag, "Cache-Control": CACHE, "Accept-Ranges": "bytes", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": 'attachment; filename="outlines.json.gz"'}
    if paging.matches(ctx.headers, etag.strip('"')):
        return 304, b"", GZIP, head
    part = documents._part(ctx.headers, etag, len(data), head)
    if part is None:
        return 416, b"", GZIP, head
    status, first, last = part
    device = ctx.principal.device
    if not ctx.limits.open_outlines(device):
        return error(503, "busy", "too many downloads at once: try again", 2)
    body = Download(io.BytesIO(data), b"", 0, False, b"", len(data), first, last,
                    lambda: ctx.limits.close_outlines(device), ctx.alive)
    return status, body, GZIP, head
