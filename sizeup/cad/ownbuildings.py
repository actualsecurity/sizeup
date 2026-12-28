"""The department's own buildings (#1181): a layer over the county's footprints, added, edited, retired, merged and split
in the app. The API: docs/buildings-api.md.

    own_buildings          one per building of ours: state, outline (Polygon / MultiPolygon; NULL: provisional), a point,
                           height_ft, floors, name, notes, the addresses it covers (and `former`: addresses it no longer
                           lists that still lead here), base (the county features it stands over, as they were), version
    own_building_changes   one per change: who, when, what; the rows as they were and the points / documents it moved,
                           so it can be undone

states   live          shown; the county's features under it are hidden
         provisional   a spot and a name or address, no outline: not on the map, listed until drawn
         retired       gone: it and what is under it are hidden
         merged, split, released (the county's shown again), undone: history only

ONE merged read: Gis.features() / features_in() of the "buildings" layer go through merged() (sizeup/gis.py `merges`), so
every reader of the footprints sees ours over the county's. With no building of ours the county's list is returned as is.

Four rules. A: a county building is hidden only when its outline is the one an admin put under ours (the same shape,
SAME); a ref alone never hides (the county re-uses them), and in doubt both are shown and a decision is listed. B:
information stands with the building it physically lies in; an address two buildings share moves nothing between them.
C: an undo restores what the change did, then places by position what was added since. D, above the others: a hazard
hidden from a call is worse than one shown twice, so what a call shows without our buildings stays shown unless an admin
knowingly moved it.

So rows are joined, not re-keyed. A new point is keyed as without ours (preplan.associate, county_footprint()); a call
at an address of a live building of ours also reads what stands in it (standing()) and what is keyed to its other
addresses (keys()). Which building a row is shown with is worked out from where it is (ref_of()): rows keep the county's
building_ref, so the release before this one still finds them, and no change but an undo or "take theirs" of an added
address writes one. Nothing is deleted. A county building that touches ours and is new or changed there is a decision.

Readers take an in-memory snapshot and never wait for it to be built (built after each change, waited for by that
request alone, and in the background after a county refresh). A row that can't be read is logged and left out; a build
that fails leaves the last good snapshot, else the county alone.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import threading
import time
from dataclasses import dataclass, field
from types import SimpleNamespace

from sizeup.cad import addrkey
from sizeup.cad.footprints import LAYER, PARCELS, Fp, Grid, _ref, _rest, area_m2, box_around, grow, index_layer
from sizeup.cad.preplan import NEAR_M, cells, edge_m, footprint, samples, who
from sizeup.cad.settings import Editor
from sizeup.cad.store import CadError
from sizeup.geo.normalize import street_key
from sizeup.gis import contains, geometry_bbox
from sizeup.logerr import kind as errkind

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS own_buildings (
  id INTEGER PRIMARY KEY AUTOINCREMENT,   -- never reused: the outline's id is "buildings/own-<id>"
  state TEXT NOT NULL,                    -- live | provisional | retired | merged | split | released | undone
  geometry TEXT,                          -- JSON Polygon / MultiPolygon; NULL: provisional
  lat REAL NOT NULL, lon REAL NOT NULL,
  height_ft REAL,
  height_at REAL,                         -- when we set the height (NULL: the county's)
  floors INTEGER,
  name TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  addresses TEXT NOT NULL DEFAULT '[]',   -- [{bldg_key, addr_key, label}]: the first is the building's address
  former TEXT NOT NULL DEFAULT '[]',      -- the same: addresses that still lead here
  base TEXT NOT NULL DEFAULT '[]',        -- [{ref, geometry, properties, sig}]: the county's features it stands over
  near TEXT NOT NULL DEFAULT '[]',
  client_key TEXT,
  version INTEGER NOT NULL DEFAULT 1,
  created_by TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL,
  updated_by TEXT NOT NULL DEFAULT '', updated_at REAL NOT NULL
)""",
    """CREATE TABLE IF NOT EXISTS own_building_changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  at REAL NOT NULL,
  by_who TEXT NOT NULL DEFAULT '',
  op TEXT NOT NULL,
  buildings TEXT NOT NULL,                -- JSON [{id, before: row | null, version: after}]
  moves TEXT NOT NULL,                    -- JSON [{table, id, before: {column: value}, after: {column: value}}]
  undone_at REAL, undone_by TEXT
)""")

SECTION = "buildings"                     # the Settings audit log's section
PREFIX = "own-"
PLACES_MAX = 5                            # places a name answers with: a short list
COVER = 0.5
NAME_MAX, NOTES_MAX, ADDRESS_MAX = 80, 1000, 120
ADDRESSES_MAX = 200                    # beyond it a change is refused: none is dropped
SAME = 0.8                             # two outlines are one building's: each covers this much of the other
HEIGHT_FT, FLOORS = (3.0, 1500.0), (1, 120)
POLYGONS_MAX, RINGS_MAX, VERTICES_MAX = 16, 8, 500
AREA_M2, SPAN_M = (4.0, 200_000.0), 1000.0
SOURCES_MAX, PARTS_MAX = 16, 10
HISTORY_MAX = 200
ROW_GROW_M = 40.0                       # rows this near a building's box are looked at for being linked to it
HEIR_M = 100                            # how far from a spot an earlier building there is looked for
NEIGHBOUR_M, NEIGHBOURS_MAX = 60, 60   # how far round a building the county's others are remembered, and how many
BEYOND = 0.25                           # this share of a county outline outside ours: "keep ours" would hide ground
LOT_M = 150                             # how far round an outline other parcels of its lot's address are looked for
JSON_COLS = ("addresses", "former", "base", "near")   # near: county outlines beside it when it was drawn
FIELDS = ("geometry", "height_ft", "floors", "name", "notes", "addresses", "unlink", "lat", "lon")
STATES = ("live", "provisional", "retired")
ROW_TABLES = {"preplan_points": "points", "preplan_docs": "documents"}


class Conflict(CadError):
    """Someone else changed it, or the county did, since the editor read it: 409."""

    def __init__(self, message: str, building: int | None = None, version: int | None = None):
        super().__init__(message)
        self.building, self.version = building, version

    def body(self) -> dict:
        out = {"error": str(self), "conflict": True}
        if self.building is not None:
            out.update(id=self.building, version=self.version)
        return out


# ---- geometry -------------------------------------------------------------------------------------------------------

class Assign(CadError):
    """A split that can't tell which part an address belongs to: the admin has to say."""

    def __init__(self, labels: list[str]):
        super().__init__("addresses: say which part has each of these (or unlink it): " + "; ".join(labels))
        self.assign = labels

    def body(self) -> dict:
        return {"error": str(self), "assign": self.assign}


class Hides(CadError):
    """"Keep ours" would take what the county has beyond our outline off the map and the calls."""

    def __init__(self, labels: list[str]):
        super().__init__("Keeping ours would hide what the county has beyond it: merge them, or draw the outline out first"
                         + ("" if not labels else " (there: " + "; ".join(labels) + ")"))
        self.disappear = labels

    def body(self) -> dict:
        return {"error": str(self), "disappear": self.disappear}


def _text(value: str, what: str) -> str:
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise CadError(f"{what}: not readable text") from None
    return value


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and -1e12 < v < 1e12


def _shape(g) -> bool:
    """A stored outline every reader can walk."""
    if not isinstance(g, dict) or g.get("type") not in ("Polygon", "MultiPolygon"):
        return False
    polys = _polygons(g)
    return isinstance(polys, list) and bool(polys) and all(
        isinstance(poly, list) and poly and all(
            isinstance(ring, list) and len(ring) >= 4 and all(
                isinstance(pt, list) and len(pt) >= 2 and _number(pt[0]) and _number(pt[1]) for pt in ring)
            for ring in poly) for poly in polys)


def _read_row(r: dict) -> dict:
    """A row of own_buildings as the readers take it; ValueError for one they couldn't."""
    r["geometry"] = json.loads(r["geometry"]) if r["geometry"] else None
    for k in JSON_COLS:
        r[k] = json.loads(r[k])

    def texts(d, *names) -> bool:
        return isinstance(d, dict) and all(isinstance(d.get(n), str) for n in names)
    ok = (r["geometry"] is None or _shape(r["geometry"])) and _number(r["lat"]) and _number(r["lon"]) \
        and isinstance(r["version"], int) and _number(r["updated_at"]) and isinstance(r["name"], str) \
        and isinstance(r["notes"], str) and (r["height_ft"] is None or _number(r["height_ft"])) \
        and (r["height_at"] is None or _number(r["height_at"])) \
        and all(isinstance(r[k], list) and all(texts(a, "bldg_key", "addr_key", "label") for a in r[k])
                for k in ("addresses", "former")) \
        and isinstance(r["base"], list) and all(
            texts(b, "ref", "sig") and _shape(b.get("geometry")) and isinstance(b.get("properties"), dict)
            for b in r["base"]) \
        and isinstance(r["near"], list) and all(_shape(g) for g in r["near"])
    if not ok:
        raise ValueError("not a building")
    return r


def _beyond(geometry: dict, areas: list[dict]) -> float:
    """The share of an outline outside these."""
    pts = samples(geometry)
    return sum(not any(contains(a, y, x) for a in areas) for y, x in pts) / len(pts)


def same_shape(a: dict, b: dict) -> bool:
    return a == b or (cover(a, b) >= SAME and cover(b, a) >= SAME)


def _short(ref: str) -> str:
    """A county ref as sizeup/cad/preplan.py's footprint() writes it."""
    return ref.rsplit("/", 1)[0] if "@" in ref and ref.count("/") > 1 else ref


def _polygons(g: dict) -> list:
    return [g["coordinates"]] if g["type"] == "Polygon" else list(g["coordinates"])


def _crosses(a, b, c, d) -> bool:
    def side(p, q, r):
        v = (q[0] - p[0]) * (r[1] - p[1]) - (q[1] - p[1]) * (r[0] - p[0])
        return (v > 0) - (v < 0)
    return side(a, b, c) * side(a, b, d) < 0 and side(c, d, a) * side(c, d, b) < 0


def check_geometry(g) -> dict:
    """A Polygon / MultiPolygon as we keep it (rings closed, 7 decimals), within the size limits, or CadError."""
    bad = CadError("geometry: a Polygon or MultiPolygon of [lon, lat] rings")
    if not isinstance(g, dict) or g.get("type") not in ("Polygon", "MultiPolygon") or not isinstance(g.get("coordinates"), list):
        raise bad
    polys = _polygons(g)
    if not 1 <= len(polys) <= POLYGONS_MAX:
        raise CadError(f"geometry: at most {POLYGONS_MAX} polygons")
    out, total = [], 0
    for poly in polys:
        if not isinstance(poly, list) or not 1 <= len(poly) <= RINGS_MAX:
            raise CadError(f"geometry: 1 to {RINGS_MAX} rings a polygon")
        rings = []
        for ring in poly:
            if not isinstance(ring, list) or len(ring) > VERTICES_MAX + 1:
                raise CadError(f"geometry: at most {VERTICES_MAX} points")
            pts = []
            for p in ring:
                if not (isinstance(p, list) and len(p) >= 2 and all(
                        isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in p[:2])):
                    raise bad
                q = [round(float(p[0]), 7), round(float(p[1]), 7)]
                if not (-180 <= q[0] <= 180 and -90 <= q[1] <= 90):
                    raise bad
                if not pts or q != pts[-1]:
                    pts.append(q)
            if len(pts) > 1 and pts[0] == pts[-1]:
                pts.pop()
            total += len(pts)
            if total > VERTICES_MAX:
                raise CadError(f"geometry: at most {VERTICES_MAX} points")
            if len(pts) < 3:
                raise CadError("geometry: a ring has at least 3 different points")
            n = len(pts)
            for i in range(n):
                for j in range(i + 2, n):
                    if not (i == 0 and j == n - 1) and _crosses(pts[i], pts[i + 1], pts[j], pts[(j + 1) % n]):
                        raise CadError("geometry: the outline crosses itself")
            if rings and not all(contains({"type": "Polygon", "coordinates": [rings[0]]}, y, x) for x, y in pts):
                raise CadError("geometry: a hole lies inside its outline")
            rings.append(pts + [pts[0]])
        out.append(rings)
    geo = {"type": "Polygon", "coordinates": out[0]} if len(out) == 1 else {"type": "MultiPolygon", "coordinates": out}
    w, s, e, n = geometry_bbox(geo)
    if addrkey.meters(s, w, n, e) > SPAN_M or not AREA_M2[0] <= area_m2(geo) <= AREA_M2[1]:
        raise CadError(f"geometry: {AREA_M2[0]:.0f} to {AREA_M2[1]:.0f} square metres, within {SPAN_M:.0f} m")
    return geo


def cover(a: dict, b: dict, pts=None) -> float:
    """How much of a is inside b (0..1), by sample points."""
    pts = samples(a) if pts is None else pts
    return sum(1 for y, x in pts if contains(b, y, x)) / len(pts) if pts else 0.0


def union(geometries: list[dict]) -> dict:
    """All their polygons as one geometry (touching ones are not dissolved)."""
    polys = [p for g in geometries for p in _polygons(g)]
    return {"type": "Polygon", "coordinates": polys[0]} if len(polys) == 1 else {"type": "MultiPolygon", "coordinates": polys}


def _centre(g: dict) -> tuple[float, float]:
    w, s, e, n = geometry_bbox(g)
    return (s + n) / 2, (w + e) / 2


def sig(f: dict) -> str:
    """What makes a county feature the same one after a refresh: its outline and height."""
    what = [f.get("geometry"), (f.get("properties") or {}).get("ACTUAL_HEIGHT")]
    return hashlib.sha1(json.dumps(what, sort_keys=True).encode()).hexdigest()[:12]


def county_ref(f: dict) -> str:
    return _ref(LAYER, f, f.get("geometry") or {})


def own_ref(bid) -> str:
    return f"buildings/{PREFIX}{bid}"


def own_id(ref: str | None) -> int | None:
    m = re.fullmatch(rf"buildings/{PREFIX}(\d+)", ref or "")
    return int(m.group(1)) if m else None


def _base_of(f: dict) -> dict:
    return {"ref": county_ref(f), "geometry": f["geometry"], "properties": dict(f.get("properties") or {}), "sig": sig(f)}


def keys_of(rec: dict) -> list[str]:
    return list(dict.fromkeys(a["bldg_key"] for a in (*rec["addresses"], *rec["former"])))


def _rest_of(bldg_key: str) -> str:
    return bldg_key.partition("|")[2]


def feature(rec: dict) -> dict:
    """A building of ours as a feature of the buildings layer: the county's properties it stood over, ours on top."""
    tall = max(rec["base"], default=None, key=lambda b: h if _number(h := b["properties"].get("ACTUAL_HEIGHT")) else -1)
    props = dict(tall["properties"]) if tall else {}
    if (h := _height(rec)) is not None:
        props["ACTUAL_HEIGHT"] = h
    if rec["height_ft"] is not None:
        if rec["height_at"] is not None:                     # (ours: not the county's photo or roof elevation)
            props.pop("APPROX_ROOF_ELEVATION", None)
            props["PHOTO_DATE"] = int(rec["height_at"] * 1000)
    if rec["name"]:
        props["NAME"] = rec["name"]
    if rec["floors"] is not None:
        props["FLOORS"] = rec["floors"]
    return {"type": "Feature", "id": f"{PREFIX}{rec['id']}", "properties": props, "geometry": rec["geometry"]}


@dataclass
class Snap:
    """Everything the readers need, built once per write and county refresh and never changed once published."""
    records: dict = field(default_factory=dict)            # id -> row (JSON columns read)
    hidden: dict = field(default_factory=dict)             # county ref -> the outlines under that ref not shown
    base: dict = field(default_factory=dict)               # county ref (both forms) -> [(row, its outline then)]
    live: Grid = field(default_factory=Grid)               # the live ones' features
    fps: Grid = field(default_factory=Grid)                # ... and as the call highlight indexes them
    retired: list = field(default_factory=list)
    provisional: list = field(default_factory=list)
    keys: dict = field(default_factory=dict)               # "street|town" -> [(bldg_key, record id)]
    pending: dict = field(default_factory=dict)            # record id -> {"now": [features], "gone": [base], "beyond", "disappear"}
    exact: dict = field(default_factory=dict)              # bldg_key -> {record id}
    ranged: dict = field(default_factory=dict)             # "street|town" -> [(a range's bldg_key, record id)]
    joined: dict = field(default_factory=dict)             # bldg_key -> keys() of it, worked out once

    def hides(self, ref: str, geometry: dict) -> bool:
        """A ref alone never hides (the county re-uses them): the outline has to be the one that was put under ours."""
        got = self.hidden.get(ref)
        return got is not None and geometry in got


class OwnBuildings:
    """One per Cad (sizeup/cad/service.py)."""

    def __init__(self, cad):
        self.cad, self.store = cad, cad.store
        self.gen = 0                        # up on every change
        # part of the layer's rev: starts at this process's start in ms, so a new task never repeats an earlier one's
        self.serial = int(time.time() * 1000)
        # Readers take no lock and never wait: they get the published snapshot, stale while a newer one is built (here,
        # by one builder at a time, the store's lock held only to read the rows). A change waits for its own.
        self._building = threading.Lock()
        self._writing = threading.Lock()    # one change at a time
        self._snap: tuple | None = None     # ((gen, county rev), snapshot)
        self._failed: tuple | None = None   # the key whose build failed (not tried again until it changes)
        self._county: tuple = (None, None, {})  # (county rev, grid of its features, ref -> feature)
        self._under: dict = {}              # (record id, version, county rev) -> the county features under it
        self._bad: set = set()              # rows already logged as unreadable
        with self.store.lock:               # there is (ever was) a building of ours
            self._any = self.store.db.execute("SELECT 1 FROM own_buildings LIMIT 1").fetchone() is not None

    def _log(self, text: str) -> None:
        getattr(self.cad, "log", print)(f"CAD own buildings: {text}")

    # -- the county's layer ---------------------------------------------------------------------------------------------

    def _gis(self):
        g = getattr(self.cad, "gis", None)
        return g if g is not None and LAYER in getattr(g, "layers", {}) else None

    def _county_rev(self):
        """The county layer's rev, None while there is none to compare with."""
        g = self._gis()
        return None if g is None or g.status[LAYER].get("at") is None else g.status[LAYER]["rev"]

    def _grid(self, rev) -> tuple:
        """(rev, the county's features on a grid, ref -> feature): the grid is the call highlight's own."""
        if rev is None:
            return None, None, {}
        got = self._county
        if got[0] != rev:
            fp = self.cad.footprints
            fp._build(LAYER, pace=_rest)
            index = fp._grids.get(LAYER)
            county = self._gis().county(LAYER)
            grid = index[1] if index and index[0] == rev else index_layer(LAYER, county)
            byref = {_short(county_ref(f)): f for f in county}
            got = self._county = (rev, grid, byref | {county_ref(f): f for f in county})
            self._under = {}
        return got

    def _county_under(self, grid: Grid, areas: list[dict]) -> list[Fp]:
        """The county's footprints that touch these: either covers COVER of the other."""
        out: dict = {}
        for area in areas:
            mine = samples(area)
            for f in grid.query(geometry_bbox(area)):
                if f.ref not in out and (cover(area, f.geometry, mine) >= COVER or cover(f.geometry, area) >= COVER):
                    out[f.ref] = f
        return list(out.values())

    @staticmethod
    def _features(county: tuple, fps: list[Fp]) -> list[dict]:
        """The county's features (with their properties) of indexed footprints."""
        return [county[2][fp.ref] for fp in fps if fp.ref in county[2]]

    # -- the snapshot ---------------------------------------------------------------------------------------------------

    def _rows(self, q=None) -> dict:
        """Every readable row; one that isn't is logged and left out (it costs no call, page or map)."""
        out = {}
        for r in (q or self.store.q)("SELECT * FROM own_buildings"):
            r = dict(r)
            try:
                out[r["id"]] = _read_row(r)
            except Exception as e:  # noqa: BLE001
                if r["id"] not in self._bad:
                    self._bad.add(r["id"])
                    self._log(f"building {r['id']} not read ({type(e).__name__})")
        return out

    def snap(self) -> Snap:
        """The published snapshot, at once; a newer one is built in the background when something has changed."""
        if not self._any:
            return Snap()
        got = self._snap
        if got is None:                      # (the first: ours alone, without what needs the county's)
            try:
                first = self._build(self._rows(), (None, None, {}))
            except Exception as e:  # noqa: BLE001 - the county alone
                self._log(f"not built ({errkind(e)})")
                first = Snap()
            if self._snap is None:
                self._snap = ((self.gen, "first"), first)
            got = self._snap
        key = (self.gen, self._county_rev())
        if got[0] != key and key != self._failed:
            self._kick()
        return got[1]

    def _kick(self) -> None:
        if not self._building.locked():
            threading.Thread(target=self._rebuild, name="own-buildings", daemon=True).start()

    def county_changed(self) -> None:
        """The county's layer was read again (the gis calls this with its lock held: nothing is done here)."""
        if self._any:
            self._kick()

    def settle(self) -> Snap:
        """The snapshot of what is there now, waited for: a change's own request (and the tests)."""
        if self._any:
            self.snap()
            self._rebuild()
        return self.snap()

    def _rebuild(self) -> None:
        with self._building:
            while True:
                key = (self.gen, self._county_rev())
                if (self._snap is not None and self._snap[0] == key) or key == self._failed:
                    return
                try:
                    built = self._build(self._rows(), self._grid(key[1]))
                except Exception as e:  # noqa: BLE001 - the last good one serves on
                    self._failed = key
                    self._log(f"not built ({errkind(e)})")
                    self._read_again()
                    return
                self._snap = (key, built)
                self._read_again()

    def _read_again(self) -> None:
        """Everything read through the merged layer is read again."""
        self.serial += 1
        cad = self.cad
        for name in ("preplan", "preplan_docs", "premise"):
            if (got := getattr(cad, name, None)) is not None:
                got._bump()
        if (g := self._gis()) is not None:
            g.overlay_changed(LAYER)

    def _build(self, records: dict, county: tuple, links: bool = False) -> Snap:
        """links: only what says which building a row is in (no features to show)."""
        s = Snap(records=records)
        shown = [r for r in records.values() if r["state"] in STATES]
        rev, grid, _ = county
        all_base = {b["sig"] for r in shown for b in r["base"]}
        for r in shown:
            for b in r["base"]:
                s.hidden.setdefault(b["ref"], []).append(b["geometry"])
                for ref in {b["ref"], _short(b["ref"])}:
                    s.base.setdefault(ref, []).append((r, b["geometry"]))
            for k in keys_of(r):
                s.keys.setdefault(_rest_of(k), []).append((k, r["id"]))
                s.exact.setdefault(k, {})[r["id"]] = None
                if "-" in k.partition("|")[0]:
                    s.ranged.setdefault(_rest_of(k), []).append((k, r["id"]))
            if r["state"] == "live" and r["geometry"]:
                box = geometry_bbox(r["geometry"])
                if not links:
                    s.live.add(box, feature(r))
                s.fps.add(box, Fp(own_ref(r["id"]), r["geometry"], box, area_m2(r["geometry"])))
            elif r["state"] == "retired":
                s.retired.append(r)
            elif r["state"] == "provisional":
                s.provisional.append(r)
            if grid is None or r["geometry"] is None:
                continue
            ck = (r["id"], r["version"], rev)
            under = self._under.get(ck)
            if under is None:
                under = self._under[ck] = self._county_under(grid, [r["geometry"], *(b["geometry"] for b in r["base"])])
            mine = [r["geometry"], *(b["geometry"] for b in r["base"])]
            for fp in under:               # (the same building drawn or numbered anew; anything else stays shown:
                if any(same_shape(fp.geometry, b["geometry"]) for b in r["base"]) \
                        and not self._left_out(r, fp.geometry, mine)[0]:        # ... a neighbour taken in above all)
                    s.hidden.setdefault(fp.ref, []).append(fp.geometry)
            now = self._features(county, under)
            sigs = {sig(f) for f in now}
            new = [f for f in now if sig(f) not in all_base]
            gone = [b for b in r["base"] if b["sig"] not in sigs and not any(
                sig(f) == b["sig"] for f in self._features(county, grid.query(geometry_bbox(b["geometry"]))))]
            if new or gone:
                left = [self._left_out(r, f["geometry"], mine) for f in now]
                s.pending[r["id"]] = {"now": now, "gone": gone, "beyond": any(hides for hides, _ in left),
                                      "disappear": [label for _, label in sorted(dict(
                                          x for _, got in left for x in got.items()).items())]}
        return s

    def _left_out(self, rec: dict, geometry: dict, mine: list[dict]) -> tuple[bool, dict]:
        """Whether a county outline put under ours would hide something outside `mine` (much of its ground, an address
        point, a county building that stood beside ours), and the addresses there (bldg_key -> label; ours apart)."""
        found: dict = {}
        wide = _beyond(geometry, mine) > BEYOND
        swallowed = [n for n in rec["near"] if cover(n, geometry) >= COVER and _beyond(n, mine) > 0.5]
        points = False
        own = set(keys_of(rec))
        try:
            g, fp = self._gis(), self.cad.footprints
            box = geometry_bbox(geometry)
            for p in fp._inside(Fp("", geometry, box, 0.0)):
                if not any(contains(a, p.lat, p.lon) for a in mine):
                    name, town = fp._street_name(p.sid), fp._town(p.muni)
                    k = f"{p.num}{p.suf}|{street_key(name)}|{town}"
                    if k not in own:
                        points = True
                        found[k] = f"{p.num}{p.suf.upper()} {name}, {town.title()}"
            spots = [_centre(n) for n in swallowed]
            if wide:
                spots += [(y, x) for y, x in samples(geometry) if not any(contains(a, y, x) for a in mine)]
            if PARCELS in g.layers and spots:
                lots = g.features_in(PARCELS, box)
                for y, x in spots:
                    for lot in (lot for lot in lots if contains(lot.get("geometry") or {}, y, x)):
                        pr = lot.get("properties") or {}
                        text = ", ".join(t for k in ("PARCEL_ADDR", "MUNI_NAME") if (t := str(pr.get(k) or "").strip()))
                        k = self.cad.premise._key_text(text) if text else None
                        if k is not None and k.bldg_key and k.bldg_key not in own:
                            found.setdefault(k.bldg_key, k.label or text)
        except Exception as e:  # noqa: BLE001 - the refusal stands without the list
            self._log(f"addresses beyond not listed ({type(e).__name__})")
        return wide or points or bool(swallowed), found

    def _neighbours(self, geometry: dict, base: list[dict], had: list[dict]) -> list[dict]:
        """The county's other buildings beside an outline, with those remembered before: should the county draw one into
        ours, "keep ours" knows it was a building."""
        _rev, grid, _ = self._grid(self._county_rev())
        if grid is None:
            return had
        out = list(had)
        for fp in grid.query(grow(geometry_bbox(geometry), NEIGHBOUR_M)):
            if fp.geometry not in out and not any(same_shape(fp.geometry, b["geometry"]) for b in base):
                out.append(fp.geometry)
        return out[:NEIGHBOURS_MAX]

    def stamp(self) -> int:
        """For caches of what was read through the merged layer."""
        return self.serial if self._any else 0

    # -- which building a row is in -------------------------------------------------------------------------------------

    def ref_of(self, row, s: Snap | None = None) -> str | None:
        """The building a point or document is read with: the one of ours it physically lies in; else the county's it
        names (ours that stands over that one, when it is near it; none when that one is retired). The row keeps the
        county's ref: the release before this one reads it, and nothing needs re-writing to undo or restore."""
        stored = row["building_ref"]
        if s is None:
            if not self._any:
                return stored
            s = self.snap()
        lat, lon = row["lat"], row["lon"]
        if lat is not None:
            for fp in s.fps.query((lon, lat, lon, lat)):
                if contains(fp.geometry, lat, lon):
                    return fp.ref
        now = self._county[2].get(stored) if stored else None
        if now is not None and not s.hides(county_ref(now), now["geometry"]):
            return stored                    # the county has a building under that ref, and it is not one of ours
        near = [r for r, g in s.base.get(stored, ()) if lat is None or contains(g, lat, lon)
                or edge_m(g, lat, lon) <= NEAR_M] if stored else []
        if not near:
            return stored
        live = [r for r in near if r["state"] == "live" and r["geometry"]]
        if not live:
            return None
        return own_ref(min(live, key=lambda r: 0.0 if lat is None else edge_m(r["geometry"], lat, lon))["id"])

    def as_found(self, r: dict, found: dict) -> dict | None:
        """A building of ours as buildings.find() answers it, for a spot in or near it; else None."""
        if found["ref"] == own_ref(r["id"]):
            return found
        lat, lon = found["lat"], found["lon"]
        if r["geometry"]:
            if not (contains(r["geometry"], lat, lon) or edge_m(r["geometry"], lat, lon) <= NEAR_M):
                return None
        elif addrkey.meters(lat, lon, r["lat"], r["lon"]) > addrkey.GROUP_M:
            return None
        a = r["addresses"][0] if r["addresses"] else {"bldg_key": "", "addr_key": None, "label": r["name"]}
        return {**found, "ref": own_ref(r["id"]) if r["geometry"] else None, "bldg_key": a["bldg_key"],
                "addr_key": a["addr_key"], "label": a["label"]}

    @staticmethod
    def stood_over(r: dict, ref: str) -> bool:
        """r stood over one county building, the one with this ref."""
        return bool(ref) and len(r["base"]) == 1 and _short(r["base"][0]["ref"]) == _short(ref)

    def county_footprint(self, lat: float, lon: float, near_m: float = 0.0) -> dict | None:
        """The county's footprint a spot is in (or the nearest within near_m), ours apart (sizeup/cad/preplan.py
        footprint()); None while there is nothing of ours (the merged read is the county's then)."""
        g = self._gis()
        if not self._any or g is None:
            return None
        return footprint(SimpleNamespace(layers=g.layers, features_in=g.county_in), lat, lon, near_m)

    def bases(self, ref: str | None) -> set[str]:
        """The county's footprints a building of ours was made from, as stored() writes them; empty: drawn by us."""
        rec = self.snap().records.get(own_id(ref)) if own_id(ref) is not None else None
        return {_short(b["ref"]) for b in rec["base"]} if rec else set()

    def stored(self, ref: str | None, lat, lon) -> str | None:
        """What a row is written with: never a ref of ours (see ref_of)."""
        bid = own_id(ref)
        if bid is None:
            return ref
        rec = self.snap().records.get(bid)
        if not rec or not rec["base"]:
            return None
        base = rec["base"]
        if lat is not None:
            base = sorted(base, key=lambda b: 0.0 if contains(b["geometry"], lat, lon) else edge_m(b["geometry"], lat, lon))
        return _short(base[0]["ref"])

    # -- the merged read ------------------------------------------------------------------------------------------------

    def merged(self, county: list[dict], bbox=None) -> list[dict]:
        """The county's features (all, or those in bbox) with ours over them."""
        s = self.snap()
        if not s.hidden and not len(s.live):
            return county
        ours = s.live.query(bbox) if bbox is not None else [f for _box, f in s.live.items]
        return [f for f in county if not s.hidden or not s.hides(county_ref(f), f["geometry"])] + ours

    def layer_gen(self) -> str:
        """For the layer's rev as the pages see it: "" while nothing of ours changes it. Takes no lock (the gis asks with
        its own held)."""
        return f"b{self.serial}" if self._any else ""

    def overlay(self, grid: Grid) -> Grid:
        """The call highlight's county index with ours over it (sizeup/cad/footprints.py), with no re-index."""
        s = self.snap()
        return grid if not s.hidden and not len(s.live) else _Over(grid, s)

    # -- addresses ------------------------------------------------------------------------------------------------------

    def _records_at(self, bldg_key: str, s: Snap | None = None) -> list[dict]:
        if not bldg_key:
            return []
        s = s or self.snap()
        if not s.keys:
            return []
        rest = _rest_of(bldg_key)
        entries = s.keys.get(rest, ()) if "-" in bldg_key.partition("|")[0] else (
            *((bldg_key, rid) for rid in s.exact.get(bldg_key, ())), *s.ranged.get(rest, ()))
        ids = dict.fromkeys(rid for k, rid in entries if addrkey.same_building(k, bldg_key))
        return [s.records[i] for i in ids]

    def _joined(self, bldg_key: str) -> tuple[tuple[str, ...], frozenset, tuple[str, ...]]:
        """(keys(), the same as a set, those of them that are ranges), worked out once a snapshot."""
        s = self.snap()
        got = s.joined.get(bldg_key)
        if got is None:
            def live(k: str) -> list[dict]:
                return [r for r in self._records_at(k, s) if r["state"] == "live"]
            recs = live(bldg_key)
            keys = () if len(recs) != 1 else tuple(k for k in keys_of(recs[0]) if k != bldg_key and len(live(k)) == 1)
            got = s.joined[bldg_key] = (keys, frozenset(keys), tuple(k for k in keys if "-" in k.partition("|")[0]))
        return got

    def keys(self, bldg_key: str) -> tuple[str, ...]:
        """The other building keys that are this building because one live building of ours covers both. An address two
        of them list joins nothing: it never carries one building's notes or points to the other."""
        return self._joined(bldg_key)[0]

    def same(self, a: str, b: str) -> bool:
        if addrkey.same_building(a, b):
            return True
        if not a or not b:
            return False
        keys, known, ranges = self._joined(a)
        if b in known:
            return True
        return any(addrkey.same_building(k, b) for k in (keys if "-" in b.partition("|")[0] else ranges))

    def lists(self, ref: str | None, bldg_key: str) -> bool:
        """The building of ours with this ref has this address."""
        bid = own_id(ref)
        return bid is not None and any(r["id"] == bid for r in self._records_at(bldg_key))

    def standing(self, table: str, bldg_key: str) -> list[dict]:
        """The active rows of a table standing in a building of ours that has this address (live, or retired and its
        site asked for): read with it whatever their own address says, so nothing has to be re-keyed."""
        areas = [r["geometry"] for r in self._records_at(bldg_key) if r["state"] in ("live", "retired") and r["geometry"]]
        if not areas:
            return []
        cs = sorted({c for g in areas for c in cells(*geometry_bbox(g))})
        out = []
        for k in range(0, len(cs), 500):
            part = cs[k:k + 500]
            out += [dict(r) for r in self.store.q(
                f"SELECT * FROM {table} WHERE active = 1 AND cell IN ({','.join('?' * len(part))})", part)
                if r["lat"] is not None and any(contains(g, r["lat"], r["lon"]) for g in areas)]
        return out

    def address_of(self, ref: str | None) -> dict | None:
        """A building of ours' own address, for its outline's ref."""
        bid = own_id(ref)
        rec = self.snap().records.get(bid) if bid is not None else None
        return rec["addresses"][0] if rec and rec["addresses"] else None

    def at_address(self, number: str, street: str, town: str) -> tuple[list[dict], bool]:
        """(the live buildings of ours with this address, whether only a retired one has it)."""
        s = self.snap()
        if not s.keys or not number:
            return [], False
        rests = [f"{street}|{town}"] if town else [r for r in s.keys if r.split("|")[0] == street]
        if not town and len({r.split("|")[1] for r in rests}) > 1:
            return [], False
        ids = dict.fromkeys(rid for rest in rests for k, rid in s.keys.get(rest, ())
                            if addrkey.same_building(k, f"{number}|{rest}"))
        recs = [s.records[i] for i in ids]
        return [r for r in recs if r["state"] == "live"], bool(recs) and all(r["state"] == "retired" for r in recs)

    def unmapped(self, lat: float, lon: float) -> dict | None:
        """For a spot in no outline: the retired building that stood there, else a provisional one within GROUP_M."""
        s = self.snap()
        for r in s.retired:
            if r["geometry"] and contains(r["geometry"], lat, lon):
                return r
        near = [(addrkey.meters(lat, lon, r["lat"], r["lon"]), r["id"], r) for r in s.provisional]
        best = min(near, default=None)
        return best[2] if best and best[0] <= addrkey.GROUP_M else None

    def heirs(self, lat: float, lon: float) -> list[tuple[dict, set, set]]:
        """Each building of ours there ever was at this spot, with the refs and addresses it has been known by (its own,
        the county's it stood over, and those of what was merged into it): what a choice made earlier may name."""
        def near(r: dict) -> bool:
            areas = [g for g in (r["geometry"], *(b["geometry"] for b in r["base"])) if g]
            if not areas:
                return addrkey.meters(lat, lon, r["lat"], r["lon"]) <= HEIR_M
            return any(contains(g, lat, lon) or edge_m(g, lat, lon) <= HEIR_M for g in areas)
        rows = self._rows()
        here = [r for r in rows.values() if near(r)]
        if not here:
            return []
        merged, split = {}, set()
        for c in self.store.q("SELECT op, buildings, moves FROM own_building_changes WHERE op IN ('merge', 'split') "
                              "AND undone_at IS NULL"):
            if got := self._record(c):
                made = [t["id"] for t in got[0] if t["before"] is None]
                if c["op"] == "split":
                    split.update(made)
                else:
                    merged.update({i: [t["id"] for t in got[0] if t["before"] is not None] for i in made})
        out = []
        for r in here:
            line, more = [], [r["id"]]
            while more:
                i = more.pop()
                if i in rows:
                    line.append(rows[i])
                    more += merged.get(i, [])
            refs, keys = set(), {""}
            for a in line:
                refs.add(own_ref(a["id"]))
                keys.update(keys_of(a))
                for b in a["base"]:
                    refs |= {b["ref"], _short(b["ref"])}
                    keys.update(k["bldg_key"] for k in self._county_keys(b["geometry"]))
                if not a["base"] and a["id"] not in split:
                    refs.add(None)          # (drawn on empty ground, or not drawn yet: it had no outline to name)
            out.append((r, refs, keys))
        return out

    # -- what we say about the building at a place ----------------------------------------------------------------------

    def facts(self, row) -> dict | None:
        """What the department recorded about the building at a call or a looked-up place, for every screen that shows a
        building (the app's two size-ups through sizeup/cad/surroundings.py; a console page may call it the same way).

        row: a mapping with `bldg_key` (the address key, as stored or as sizeup/cad/lookup.py subject() makes it; "" or
        None: none), `lat` and `lon` (None: none). Answers None, else
            name, notes    str, "" when not set (as typed: scrub what goes to a person's screen as other free text is)
            floors         int or None
            height_ft      ours, None when we set none (the county's is then the one to show)
            height_at      when we set it (epoch seconds), None with no height of ours
            ref            "buildings/own-<id>"
            outline        ours has an outline (False: provisional)
            inside         the row's point is in it
        None: no building of ours is this one, two could be, or nothing is recorded on it (no name, floors, notes or
        height of ours).

        Which building, as calls, notes and documents have it: the live or provisional one that lists the address (two
        that do: the one the point is in); with none listing it, the one whose outline the point is in. Never the
        nearest. Retired, merged, split and released ones never.

        In memory: a look-up by address and one in the spatial grid. No network, no database read (but the snapshot's
        very first build after a start)."""
        if not self._any:
            return None
        s = self.snap()
        lat, lon = row["lat"], row["lon"]
        inside = set()
        if lat is not None and lon is not None:
            inside = {own_id(fp.ref) for fp in s.fps.query((lon, lat, lon, lat)) if contains(fp.geometry, lat, lon)}
        got = [r for r in self._records_at(row["bldg_key"] or "", s) if r["state"] in ("live", "provisional")]
        if len(got) > 1:
            got = [r for r in got if r["id"] in inside]
        elif not got:
            got = [s.records[i] for i in inside]
        if len(got) != 1:
            return None
        r = got[0]
        ours = r["height_at"] is not None and r["height_ft"] is not None
        if not (r["name"] or r["notes"] or r["floors"] is not None or ours):
            return None
        return {"name": r["name"], "notes": r["notes"], "floors": r["floors"],
                "height_ft": r["height_ft"] if ours else None, "height_at": r["height_at"] if ours else None,
                "ref": own_ref(r["id"]), "outline": r["geometry"] is not None, "inside": r["id"] in inside}

    # -- reading (the API) ----------------------------------------------------------------------------------------------

    def shown(self, r: dict, s: Snap) -> dict:
        p = s.pending.get(r["id"])
        h = _height(r)
        return {"id": r["id"], "ref": own_ref(r["id"]), "state": r["state"], "version": r["version"],
                "geometry": r["geometry"], "lat": r["lat"], "lon": r["lon"], "height_ft": h, "floors": r["floors"],
                "name": r["name"], "notes": r["notes"], "addresses": [a["label"] for a in r["addresses"]],
                "former": [a["label"] for a in r["former"]], "county": [b["ref"] for b in r["base"]],
                "created_by": who(r["created_by"]), "created_at": r["created_at"], "updated_by": who(r["updated_by"]),
                "updated_at": r["updated_at"],
                "decision": None if p is None else {
                    "disappear": p["disappear"], "was": [_outline(b) for b in p["gone"]],
                    "now": [_outline(_base_of(f)) for f in p["now"]]}}

    def listing(self, state: str = "", may: str = "viewer") -> dict:
        if state not in ("", "live", "provisional", "retired", "decision", "all"):
            raise CadError("state: live | provisional | retired | decision | all")
        s = self.snap()
        rows = [r for r in s.records.values()
                if state == "all" or (r["id"] in s.pending if state == "decision" else
                                      r["state"] == state if state else r["state"] in STATES)]
        out = {"buildings": [self.shown(r, s) for r in sorted(rows, key=lambda r: -r["updated_at"])],
               "decisions": len(s.pending), "gen": self.gen, "county_loaded": self._county_rev() is not None}
        if state == "provisional":
            out["spots"] = self._spots(may)
        return out

    def _spots(self, may: str) -> list[dict]:
        """What was added in the app "not on the map", by spot: buildings an admin may want to draw."""
        found: dict = {}
        s = self.snap()
        for table, what, sees in (("preplan_points", "points", self.cad.preplan.can_see),
                                  ("preplan_docs", "documents", self.cad.preplan_docs.may_see)):
            for r in self.store.q(f"SELECT * FROM {table} WHERE active = 1 AND bldg_key = '' AND building_ref IS NULL "
                                  "AND author IS NOT NULL AND lat IS NOT NULL ORDER BY id LIMIT 2000"):
                if sees(r, may) and not any(contains(fp.geometry, r["lat"], r["lon"])
                                            for fp in s.fps.query((r["lon"], r["lat"], r["lon"], r["lat"]))):
                    at = found.setdefault((round(r["lat"], 4), round(r["lon"], 4)),
                                          {"lat": r["lat"], "lon": r["lon"], "points": 0, "documents": 0})
                    at[what] += 1
        return list(found.values())

    def one(self, bid: int) -> dict:
        s = self.snap()
        r = s.records.get(bid)
        if r is None:
            raise CadError(f"no building {bid}")
        return {"building": self.shown(r, s), "gen": self.gen}

    def at(self, q: dict) -> dict:
        """?lat=&lon= | ?ref=: what a map click is: a building of ours, a county one, or neither. ?where=: find()."""
        def one(k: str) -> str:
            return ((q.get(k) or [""])[0] or "").strip()[:80]
        if where := " ".join(((q.get("where") or [""])[0] or "").split())[:120]:
            return self.find(where)
        s = self.snap()
        ref = one("ref")
        if not ref:
            lat, lon = self.cad.preplan._point({"lat": one("lat"), "lon": one("lon")})
            f = next((f for f in self._merged_at(lat, lon) if contains(f["geometry"], lat, lon)), None)
            if f is None:
                r = self.unmapped(lat, lon)
                return {"building": self.shown(r, s) if r else None, "county": None, "gen": self.gen}
            ref = county_ref(f)
        if (bid := own_id(ref)) is not None:
            return {**self.one(bid), "county": None}
        f = self._county_by_ref(ref)
        return {"building": None, "gen": self.gen,
                "county": {**_outline(_base_of(f)), "addresses": [a["label"] for a in self._derived(f["geometry"])]}}

    def names_street(self, text: str) -> bool:
        """The words are a street's name, with or without a town: they are about the street, never one place on it."""
        ix = self.cad.place_index()
        if ix is None:
            return False
        words = " ".join(re.findall(r"[a-z0-9/]+", (text or "").lower()))
        towns = self.cad.lists.geo_town_aliases
        return ix.names_street(words) or any(words.endswith(" " + t) and ix.names_street(words[:-len(t) - 1]) for t in towns)

    def find(self, where: str, names: bool = True) -> dict:
        """?where=<address>: the buildings a call there would light ({buildings: ours, county: [...], how, point:
        [lon, lat], label}; label "" for an address the map doesn't know, and then places: what the words name, with street when
        they are a street's name. names False: the address only (places() asks so: it never comes back here)."""
        out: dict = {"buildings": [], "county": [], "how": "", "label": "", "point": None, "gen": self.gen}
        try:
            w = self.cad.premise._where({"where": where})
        except CadError:
            if names:
                out |= {"places": self.places(where), "street": self.names_street(where)}
            return out
        out["label"], out["key"] = w["label"], w["bldg_key"]       # (key: two ways of writing one building)
        out["point"] = None if w["lat"] is None else [w["lon"], w["lat"]]
        self._standing({"address": where, "bldg_key": w["bldg_key"], "addr_key": w["addr_key"],
                        "lat": w["lat"], "lon": w["lon"]}, out)
        return out

    def _standing(self, row: dict, out: dict) -> None:
        """Into out: the buildings a call with this location would light."""
        got = self.cad.footprints.for_incident(row)
        s = self.snap()
        for f in (got or {}).get("footprints") or []:
            out["how"] = got["how"]
            if (bid := own_id(f["ref"])) is not None:
                if bid in s.records:
                    out["buildings"].append(self.shown(s.records[bid], s))
                continue
            if not f["ref"].startswith("buildings/"):
                continue                                       # (a named place's outline: no building)
            try:
                c = self._county_by_ref(f["ref"])
            except CadError:
                continue
            out["county"].append({**_outline(_base_of(c)), "addresses": [a["label"] for a in self._derived(c["geometry"])]})

    def places(self, text: str) -> list[dict]:
        """The places the words name, by the phone app's search (sizeup/cad/lookup.py: every name the location box knows),
        that have a building or an address: {label, town, address ("" without one the map knows), point, buildings,
        county}. One place found twice is one."""
        from sizeup.cad import lookup                 # (it reads the surroundings, which read the buildings)
        try:
            hits, _ = lookup.search(self.cad, text, limit=lookup.LIMIT)
        except lookup.NoSearch:
            return []
        out, seen = [], set()
        names = {(r.get("label") or r["name"], r.get("lat"), r.get("lon")): r["name"] for r in self.cad.local_places()}
        for h in (h for h in hits if h["kind"] == "place"):
            # (the department's own are labelled where they are: listed by name)
            e = {"label": names.get((h["label"], h["lat"], h["lon"]), h["label"]), "town": h["town"], "address": "",
                 "point": [h["lon"], h["lat"]], "buildings": [], "county": []}
            if at := next((t for t in (h["detail"], h["label"]) if re.match(r"\d", t)), ""):
                street = ", ".join(p for p in (at, h["town"]) if p)
                found = self.find(street, names=False)     # (a street address: never a name again)
                if found["label"]:
                    e.update(address=street, buildings=found["buildings"], county=found["county"])
            if not (e["buildings"] or e["county"]):
                here = self.at({"lat": [str(h["lat"])], "lon": [str(h["lon"])]})
                e.update(buildings=[here["building"]] if here["building"] else [],
                         county=[here["county"]] if here["county"] else [])
            # one of ours: by its own address (a range, or several), which a note at any of its numbers answers to
            if len(e["buildings"]) == 1 and not e["county"] and e["buildings"][0]["addresses"]:
                e["address"] = e["buildings"][0]["addresses"][0]
            if not e["address"]:
                for a in (a for b in e["buildings"] + e["county"] for a in b["addresses"]):
                    if self.cad.premise._key_text(a).bldg_key:
                        e["address"] = a
                        break
            same = tuple(b["ref"] for b in e["buildings"] + e["county"]) or (e["address"],)
            if same != ("",) and same not in seen:
                seen.add(same)
                out.append(e)
        return out[:PLACES_MAX]

    def site_address(self, text: str) -> str:
        """text, or for a place's name (one place only; never a street's name) its address: what a read by ?where= is about."""
        if self.cad.premise._key_text(text).bldg_key or self.names_street(text):
            return text
        found = self.places(text)
        return found[0]["address"] or text if len(found) == 1 else text

    def _merged_at(self, lat: float, lon: float) -> list[dict]:
        g = self._gis()
        return g.features_in(LAYER, (lon, lat, lon, lat)) if g else []

    @staticmethod
    def _record(c) -> tuple[list, list] | None:
        """A change's (buildings, moved rows), None for a record that can't be read (left out everywhere)."""
        try:
            touched, moves = json.loads(c["buildings"]), json.loads(c["moves"])
            ok = isinstance(touched, list) and touched and isinstance(moves, list) \
                and all(isinstance(t["id"], int) and (t["before"] is None or isinstance(t["before"], dict)) for t in touched) \
                and all(m["table"] in ROW_TABLES and isinstance(m["before"], dict) and isinstance(m["after"], dict)
                        for m in moves)
        except Exception:  # noqa: BLE001
            return None
        return (touched, moves) if ok else None

    def history(self, q: dict) -> dict:
        bid = ((q.get("id") or [""])[0] or "").strip()
        if bid and not (bid.isdigit() and len(bid) <= 12):
            raise CadError("id: a number")
        rows = self.store.q("SELECT * FROM own_building_changes ORDER BY id DESC")
        later: set = set()                  # (newest first: what a change still in force has touched since)
        out = []
        for c in rows:
            got = self._record(c)
            if got is None:
                continue
            touched, moved = got
            ids = {b["id"] for b in touched}
            free = c["op"] != "undo" and c["undone_at"] is None and not ids & later
            if c["op"] != "undo" and c["undone_at"] is None:
                later |= ids
            if bid and int(bid) not in ids:
                continue
            out.append({"id": c["id"], "at": c["at"], "by": who(c["by_who"]), "op": c["op"],
                        "buildings": [b["id"] for b in touched],
                        "moved": {n: sum(m["table"] == t for m in moved) for t, n in ROW_TABLES.items()},
                        "undone_at": c["undone_at"], "undone_by": who(c["undone_by"] or "") or None,
                        "can_undo": free})
            if len(out) >= HISTORY_MAX:
                break
        return {"changes": out}

    # -- what a change is made of ---------------------------------------------------------------------------------------

    def _county_by_ref(self, ref: str) -> dict:
        """The county feature an outline's ref names (either form: sizeup/cad/preplan.py's has no vertex count)."""
        g = self._gis()
        if g is None or self._county_rev() is None:
            raise CadError("The county's buildings are not loaded")
        m = re.fullmatch(r"buildings/@(-?\d{1,3}(?:\.\d{1,12})?),(-?\d{1,3}(?:\.\d{1,12})?)(?:/\d{1,9})?", str(ref))
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            feats = g.county_in(LAYER, box_around(lat, lon, 1.0))
        else:
            feats = g.county(LAYER)
        got = [f for f in feats if county_ref(f) == str(ref)] or [f for f in feats if _short(county_ref(f)) == str(ref)]
        if len(got) != 1:
            raise Conflict("That county building is not as it was: look again")
        return got[0]

    def _address(self, text) -> dict:
        t = " ".join(str(text or "").split())
        if not t or len(t) > ADDRESS_MAX:
            raise CadError(f"addresses: each at most {ADDRESS_MAX} characters")
        k = self.cad.premise._key_text(_text(t, "addresses"))
        if not k.bldg_key:
            raise CadError(f"addresses: a house number and street: {t}")
        return {"bldg_key": k.bldg_key, "addr_key": k.addr_key, "label": k.label or t}

    def _lot_shared(self, geometry: dict, areas: list[dict]) -> bool:
        """Another county building, outside `areas`, stands on the lot(s) with the address of this outline's lot."""
        _rev, grid, _ = self._grid(self._county_rev())
        g = self._gis()
        if grid is None or PARCELS not in g.layers:
            return False

        def address(lot: dict) -> tuple:
            pr = lot.get("properties") or {}
            return str(pr.get("PARCEL_ADDR") or "").strip(), str(pr.get("MUNI_NAME") or "").strip()
        lots = g.features_in(PARCELS, grow(geometry_bbox(geometry), LOT_M))
        mine = {address(lot) for y, x in samples(geometry) for lot in lots if contains(lot.get("geometry") or {}, y, x)}
        return any(cover(fp.geometry, lot["geometry"]) >= COVER and not any(cover(fp.geometry, a) >= COVER for a in areas)
                   for lot in lots if address(lot) in mine
                   for fp in grid.query(geometry_bbox(lot["geometry"])))

    def _derived(self, geometry: dict, together=()) -> list[dict]:
        """The addresses that are this outline's alone: each address point in it, and its parcel's when no other county
        building (outside `together`) is on that lot."""
        out = []
        k = self.cad.preplan._parcel_key({"ref": None, "geometry": geometry})
        if k is not None and not self._lot_shared(geometry, [geometry, *together]):
            out.append({"bldg_key": k.bldg_key, "addr_key": k.addr_key, "label": k.label})
        fp = self.cad.footprints
        b = geometry_bbox(geometry)
        for p in sorted(fp._inside(Fp("", geometry, b, 0.0)), key=lambda p: (p.sid, p.num, p.suf)):
            town = fp._town(p.muni)
            name = fp._street_name(p.sid)
            key = f"{p.num}{p.suf}|{street_key(name)}|{town}"
            out.append({"bldg_key": key, "addr_key": key, "label": f"{p.num}{p.suf.upper()} {name}, {town.title()}"})
        return list({a["bldg_key"]: a for a in out}.values())

    def _outline_ok(self, geometry) -> dict:
        """The limits every outline that is made here has, however it is made."""
        from sizeup.cad.lookup import in_area
        try:
            g = check_geometry(geometry)
        except OverflowError:
            raise CadError("geometry: numbers out of range") from None
        if not all(in_area(y, x) for poly in _polygons(g) for ring in poly for x, y in ring):
            raise CadError("geometry: in our area")
        return g

    def _county_keys(self, geometry: dict) -> list[dict]:
        """A county building's addresses, its lot's first (what sizeup/cad/preplan.py keys a point in it by)."""
        k = self.cad.preplan._parcel_key({"ref": None, "geometry": geometry})
        lot = [] if k is None else [{"bldg_key": k.bldg_key, "addr_key": k.addr_key, "label": k.label}]
        return list({a["bldg_key"]: a for a in (*lot, *self._derived(geometry))}.values())

    def _fields(self, body: dict) -> dict:
        """The editor's fields that the body has, checked."""
        f: dict = {}
        if body.get("geometry") is not None:
            f["geometry"] = self._outline_ok(body["geometry"])
        for k, (lo, hi), whole in (("height_ft", HEIGHT_FT, False), ("floors", FLOORS, True)):
            if k in body:
                v = body[k]
                if v is not None and (isinstance(v, bool) or not isinstance(v, int if whole else (int, float))
                                      or not lo <= v <= hi):
                    raise CadError(f"{k}: {lo:g} to {hi:g}, or null")
                f[k] = v
        for k, n in (("name", NAME_MAX), ("notes", NOTES_MAX)):
            if k in body:
                if not isinstance(body[k], str) or len(body[k]) > n:
                    raise CadError(f"{k}: at most {n} characters")
                f[k] = _text(body[k], k).strip()
        for k in ("addresses", "unlink"):
            if k in body:
                if not isinstance(body[k], list) or len(body[k]) > ADDRESSES_MAX:
                    raise CadError(f"{k}: a list of at most {ADDRESSES_MAX}")
                f[k] = list({a["bldg_key"]: a for a in map(self._address, body[k])}.values())
        if "lat" in body or "lon" in body:
            try:
                f["lat"], f["lon"] = self.cad.preplan._point(body)
            except OverflowError:
                raise CadError("lat, lon: numbers") from None
        return f

    def _target(self, t, rows: dict, states=("live", "provisional")) -> tuple[dict | None, dict | None]:
        """{id, version} | {ref} -> (our row, None) or (None, the county feature)."""
        if not isinstance(t, dict):
            raise CadError("a building: {id, version} or {ref}")
        bid = t.get("id") if t.get("id") is not None else own_id(str(t.get("ref") or ""))
        if bid is None:
            if not t.get("ref"):
                raise CadError("a building: {id, version} or {ref}")
            f = self._county_by_ref(t["ref"])
            s = self.snap()
            if s.hides(county_ref(f), f["geometry"]):
                r = next((r for r in s.records.values() if r["state"] in STATES
                          and any(same_shape(f["geometry"], b["geometry"]) for b in r["base"])), None)
                raise Conflict("Someone else changed this building: look again",
                               *((r["id"], r["version"]) if r else ()))
            return None, f
        if isinstance(bid, bool) or not isinstance(bid, int) or bid not in rows:
            raise CadError(f"no building {bid}")
        r = rows[bid]
        v = t.get("version")
        if isinstance(v, bool) or not isinstance(v, int):
            raise CadError("version: the building's version")
        if v != r["version"]:
            raise Conflict("Someone else changed this building: look again", r["id"], r["version"])
        if r["state"] not in states:
            raise CadError(f"building {bid} is {r['state']}")
        return r, None

    def _new(self, **kw) -> dict:
        return {"id": None, "state": "live", "geometry": None, "lat": 0.0, "lon": 0.0, "height_ft": None, "height_at": None,
                "floors": None, "name": "", "notes": "", "addresses": [], "former": [], "base": [], "near": [], "version": 0, **kw}

    def _over_county(self, f: dict) -> dict:
        """A new record standing where a county building does, as the county has it."""
        g = f["geometry"]
        lat, lon = _centre(g)
        county = self._grid(self._county_rev())
        within = [x for x in county[1].query(geometry_bbox(g)) if cover(x.geometry, g) >= SAME]
        base = [_base_of(x) for x in self._features(county, within)]
        if county_ref(f) not in {b["ref"] for b in base}:
            base.insert(0, _base_of(f))
        base.sort(key=lambda b: b["ref"] != county_ref(f))
        return self._new(geometry=g, lat=lat, lon=lon, base=base, near=self._neighbours(g, base, []))

    def _apply_fields(self, r: dict, f: dict, derive: bool) -> dict:
        """r with the editor's fields. Addresses it stops listing stay in `former` (they still lead here) unless unlinked."""
        r = {**r, **{k: v for k, v in f.items() if k not in ("addresses", "unlink")}}
        if "height_ft" in f:
            r["height_at"] = self.cad.clock() if f["height_ft"] is not None else None
        if "geometry" in f and "lat" not in f:
            r["lat"], r["lon"] = _centre(f["geometry"])
        had = {a["bldg_key"]: a for a in (*r["addresses"], *r["former"])}
        if derive and r["geometry"] and r["state"] == "live":
            had.update({a["bldg_key"]: a for a in self._derived(r["geometry"])})
        if "addresses" in f:
            r["addresses"] = f["addresses"]
        elif derive and not r["addresses"]:
            r["addresses"] = list(had.values())
            if len(r["addresses"]) > ADDRESSES_MAX:
                raise CadError(f"addresses: more than {ADDRESSES_MAX} stand in this outline")
        gone = {a["bldg_key"] for a in f.get("unlink", ())}
        r["addresses"] = [a for a in r["addresses"] if a["bldg_key"] not in gone]
        listed = {a["bldg_key"] for a in r["addresses"]} | gone
        r["former"] = [a for k, a in had.items() if k not in listed]
        return r

    def _check_room(self, after: list[dict], rows: dict, replaced: set) -> None:
        """A new outline may not cover a county building it does not stand over, or another building of ours."""
        _rev, grid, _ = self._grid(self._county_rev())
        if grid is None and self._gis() is not None:
            raise CadError("The county's buildings are not loaded")
        s = self.snap()
        allowed = [b["geometry"] for r in after for b in r["base"]] \
            + [b["geometry"] for i in replaced for b in rows[i]["base"]] \
            + [f["geometry"] for i in replaced if i in s.pending for f in s.pending[i]["now"]]   # (drawing it out)
        for n, r in enumerate(after):
            if r["state"] != "live":
                continue
            g = r["geometry"]
            if grid is not None and any(not s.hides(f.ref, f.geometry)
                                        and not any(same_shape(f.geometry, a) for a in allowed)
                                        for f in self._county_under(grid, [g])):
                raise CadError("The outline covers a county building: edit or merge that one")
            others = [o["geometry"] for o in rows.values()
                      if o["state"] == "live" and o["id"] not in replaced and o["id"] != r["id"]]
            others += [o["geometry"] for o in after[:n] if o["state"] == "live"]
            box = geometry_bbox(g)
            for o in others:
                b = geometry_bbox(o)
                if b[0] <= box[2] and b[2] >= box[0] and b[1] <= box[3] and b[3] >= box[1] \
                        and (cover(g, o) >= COVER or cover(o, g) >= COVER):
                    raise CadError("The outline covers another building of ours: merge them")

    def _plan(self, op: str, body: dict) -> tuple[list[tuple[dict | None, dict]], list[dict]]:
        """(the rows as [(before | None, after)], the sources whose points and documents follow). Nothing is written."""
        rows = self._rows()
        f = self._fields(body)
        if op == "add":
            r = self._new(state="live" if "geometry" in f else "provisional")
            if "geometry" not in f and ("lat" not in f or not (f.get("name") or f.get("addresses"))):
                raise CadError("geometry, or lat, lon and a name or address")
            r = self._apply_fields(r, f, derive="geometry" in f)
            self._check_room([r], rows, set())
            if r["geometry"]:
                r["near"] = self._neighbours(r["geometry"], [], [])
            return [(None, r)], []
        if op == "merge":
            targets = body.get("sources")
            if not isinstance(targets, list) or not 2 <= len(targets) <= SOURCES_MAX:
                raise CadError(f"sources: 2 to {SOURCES_MAX} buildings")
            got = [self._source(t, rows) for t in targets]
            if len({own_ref(s["id"]) if s["id"] else s["base"][0]["ref"] for s, _ in got}) != len(got):
                raise CadError("sources: each building once")
            olds = [s for s, _ in got]
            geometry = f.get("geometry") or self._outline_ok(union([s["geometry"] for s in olds if s["geometry"]]))
            lat, lon = _centre(geometry)
            both = lambda k: list({a["bldg_key"]: a for s in olds for a in s[k]}.values())   # noqa: E731
            lot = self._derived(geometry, [s["geometry"] for s in olds])      # (the lot's, if only these stand on it)
            addresses = list({a["bldg_key"]: a for a in (*both("addresses"), *lot)}.values())
            notes = "\n".join(s["notes"] for s in olds if s["notes"])
            if "addresses" not in f and len(addresses) > ADDRESSES_MAX:
                raise CadError(f"addresses: together more than {ADDRESSES_MAX}")
            if "notes" not in f and len(notes) > NOTES_MAX:
                raise CadError(f"notes: together more than {NOTES_MAX} characters; give the merged ones")
            pending = self.snap().pending
            gone = {b["sig"] for s in olds if s["id"] in pending for b in pending[s["id"]]["gone"]}
            every = [g for s in olds for g in s["near"]]
            near = [g for i, g in enumerate(every) if g not in every[:i]]
            r = self._new(geometry=geometry, lat=lat, lon=lon, addresses=addresses, near=near[:NEIGHBOURS_MAX],
                          former=both("former"), base=list({b["sig"]: b for s in olds for b in s["base"] if b["sig"] not in gone}.values()),
                          height_ft=max((h for s in olds if (h := _height(s)) is not None), default=None),
                          floors=max((s["floors"] for s in olds if s["floors"] is not None), default=None),
                          name=next((s["name"] for s in olds if s["name"]), ""),
                          notes=notes)
            r = self._apply_fields(r, f, derive=False)
            self._check_room([r], rows, {s["id"] for s in olds if s["id"]})
            changes = [(before, {**s, "state": "merged"}) for s, before in got if before is not None]
            return [*changes, (None, r)], []
        if op == "split":
            parts = body.get("parts")
            if not isinstance(parts, list) or not 2 <= len(parts) <= PARTS_MAX:
                raise CadError(f"parts: 2 to {PARTS_MAX}")
            old, before = self._source(body.get("source"), rows)
            made, auto = [], []
            unlink = {a["bldg_key"] for a in f.get("unlink", ())}
            for p in parts:
                if not isinstance(p, dict) or p.get("geometry") is None:
                    raise CadError("parts: each with its geometry")
                pf = self._fields(p)
                r = self._new(base=old["base"], **{k: old[k] for k in ("height_ft", "height_at", "floors", "name", "notes",
                                                                      "near")})
                r = self._apply_fields(r, pf, derive=False)
                auto.append("addresses" not in pf)
                if auto[-1]:
                    r["addresses"] = self._derived(r["geometry"])
                made.append(r)
            # an address is a part's when the admin says so, or its address point (not the lot) puts it in one part alone
            listed = [a["bldg_key"] for r in made for a in r["addresses"]]
            for r, derived in zip(made, auto):
                if derived:
                    r["addresses"] = [a for a in r["addresses"] if listed.count(a["bldg_key"]) == 1]
                    if len(r["addresses"]) > ADDRESSES_MAX:
                        raise CadError(f"addresses: more than {ADDRESSES_MAX} stand in one part")
            listed = {a["bldg_key"] for r in made for a in r["addresses"]} | unlink
            had = {a["bldg_key"]: a["label"] for a in (*old["addresses"], *old["former"])}
            if missing := [label for k, label in had.items() if k not in listed]:
                raise Assign(missing)
            self._check_room(made, rows, {old["id"]} if old["id"] else set())
            changes = [(before, {**old, "state": "split"})] if before is not None else []
            return [*changes, *((None, r) for r in made)], [old]
        states = {"edit": ("live", "provisional"), "retire": ("live", "provisional"), "restore": ("retired",),
                  "decide": STATES}[op]
        if op in ("restore", "decide") and body.get("id") is None:
            raise CadError("a building: {id, version}")
        row, county = self._target(body, rows, states)
        before = dict(row) if row is not None else None
        old = row if row is not None else self._apply_fields(self._over_county(county), {}, derive=True)
        if op == "edit":
            r = self._apply_fields(old, f, derive=row is None or (old["state"] == "provisional" and "geometry" in f))
            if r["state"] == "provisional" and r["geometry"]:
                r["state"] = "live"
                r = self._apply_fields(r, f, derive=True)
            if "geometry" in f:
                self._check_room([r], rows, {old["id"]} if old["id"] else set())
                pending = self.snap().pending.get(old["id"])
                if pending is None:
                    r["near"] = self._neighbours(r["geometry"], r["base"], r["near"])
                else:
                    self._drawn_out(r, pending)
            return [(before, r)], []
        if op == "retire":
            return [(before, {**old, "state": "retired"})], []
        if op == "restore":
            r = {**old, "state": "live" if old["geometry"] else "provisional"}
            self._check_room([r], rows, {old["id"]})
            return [(before, r)], []
        pending = self.snap().pending.get(old["id"])
        if pending is None:
            raise CadError("Nothing to decide: the county has not changed under it")
        take = body.get("take")
        if take == "theirs":
            return [(before, {**old, "state": "released"})], []
        if take != "ours":
            raise CadError('take: "ours" or "theirs"')
        if pending["beyond"]:
            raise Hides(pending["disappear"])
        base = [_base_of(x) for x in pending["now"]]
        gone = {b["sig"] for b in pending["gone"]}
        changes = [(before, {**old, "base": base})]
        for o in rows.values():                      # (the parts of a split stand over the same county building)
            if o["id"] != old["id"] and o["state"] in STATES and gone & {b["sig"] for b in o["base"]}:
                changes.append((dict(o), {**o, "base": [b for b in o["base"] if b["sig"] not in gone]}))
        return changes, []

    def _drawn_out(self, r: dict, pending: dict) -> None:
        """An outline drawn during a decision: what the county now has that it takes in, leaving nothing out, stands
        under ours from here, in place of what the county no longer has."""
        take = [f for f in pending["now"] if cover(f["geometry"], r["geometry"]) >= COVER
                and not self._left_out(r, f["geometry"], [r["geometry"]])[0]]
        if take:
            gone = {b["sig"] for b in pending["gone"]}
            kept = [b for b in r["base"] if b["sig"] not in gone]
            r["base"] = kept + [_base_of(f) for f in take if sig(f) not in {b["sig"] for b in kept}]

    def _source(self, t, rows: dict) -> tuple[dict, dict | None]:
        """A merge's or split's source: (as it stands, its row before | None for a county building)."""
        row, county = self._target(t, rows)
        if row is not None:
            if row["geometry"] is None:
                raise CadError(f"building {row['id']} has no outline")
            return dict(row), dict(row)
        return self._apply_fields(self._over_county(county), {}, derive=True), None

    # -- what follows ---------------------------------------------------------------------------------------------------

    def _near_rows(self, records: list[dict]) -> list[tuple[str, dict]]:
        """The points and documents (not deleted ones) in or near these buildings, or naming them."""
        out = []
        cs, refs = set(), set()
        for r in records:
            if r["id"] and r["id"] > 0:
                refs.add(own_ref(r["id"]))
            refs |= {x for b in r["base"] for x in (b["ref"], _short(b["ref"]))}
            for g in (r["geometry"], *(b["geometry"] for b in r["base"])):
                if g:
                    cs |= set(cells(*grow(geometry_bbox(g), ROW_GROW_M)))
        for table in ROW_TABLES:
            found: dict = {}
            for column, values in (("cell", sorted(cs)), ("building_ref", sorted(refs))):
                for k in range(0, len(values), 500):
                    part = values[k:k + 500]
                    for row in self.store.q(f"SELECT * FROM {table} WHERE active != 0 AND {column} IN "
                                            f"({','.join('?' * len(part))})", part):
                        found[row["id"]] = dict(row)
            out += [(table, found[i]) for i in sorted(found)]
        return out

    def _moves(self, rows: dict, changes: list, rekey: dict) -> list[dict]:
        """What a change does to points and documents: the building each is read with (worked out, never written), and
        the address ones are written with (rekey: (table, id) -> columns)."""
        after = dict(rows)
        for _before, r in changes:
            after[r["id"]] = {**r, "version": r.get("version", 0)}
        then, now = self._build(after, (None, None, {}), links=True), self._build(rows, (None, None, {}), links=True)
        out = []
        touched = [r for pair in changes for r in pair if r is not None]
        for table, row in self._near_rows(touched):
            a, b = self.ref_of(row, now), self.ref_of(row, then)
            new = {k: v for k, v in rekey.get((table, row["id"]), {}).items() if row[k] != v}
            if a != b or new:
                out.append({"table": table, "id": row["id"], "ref": [a, b],
                            "before": {k: row[k] for k in new}, "after": new})
        return out

    @staticmethod
    def _keyed(address: dict | None) -> dict:
        """The columns of a row at this address; None: by its spot alone."""
        if address is None:
            return {"bldg_key": "", "addr_key": None, "addr_label": "", "link": "point"}
        return {"bldg_key": address["bldg_key"], "addr_key": address["addr_key"], "addr_label": address["label"][:200]}

    def _rehome(self, gone: list[tuple[dict, dict | None]], standing: list[dict], since: float) -> dict:
        """What was added since a change at one of the changed building's addresses, standing in a building that does
        not have it (the county's, or ours that stays): keyed by where it lies.
        gone: (a building being taken away or put back, what it is put back to); standing: what will be there."""
        out = {}
        for record, _back in gone:
            geometry = record["geometry"]
            if geometry is None:
                continue
            _rev, grid, byref = self._grid(self._county_rev())
            under = [] if grid is None else self._features(
                (None, grid, byref), self._county_under(grid, [geometry, *(b["geometry"] for b in record["base"])]))
            county = [(f, self._county_keys(f["geometry"])) for f in under]     # (as a new point there is keyed)
            mine = keys_of(record)
            for table, row in self._near_rows([record]):
                if row["link"] == "call" or row["lat"] is None or row["created_at"] < since \
                        or not contains(geometry, row["lat"], row["lon"]) \
                        or not any(addrkey.same_building(k, row["bldg_key"]) for k in mine):
                    continue
                at = next((r for r in standing if r["geometry"] and contains(r["geometry"], row["lat"], row["lon"])), None)
                got = [*next((got for f, got in county if contains(f["geometry"], row["lat"], row["lon"])), []),
                       *(at["addresses"] if at else [])]        # (the county's first: as main would key it)
                right = [a["bldg_key"] for a in got] + self._lots_at(row["lat"], row["lon"])
                if got and not any(addrkey.same_building(k, row["bldg_key"]) for k in right):
                    out[(table, row["id"])] = self._keyed(got[0])
        return out

    def _lots_at(self, lat: float, lon: float) -> list[str]:
        """The building keys of the lot(s) a spot itself is on: a row keyed so is never keyed anew."""
        g, out = self._gis(), []
        if g is None or PARCELS not in g.layers:
            return out
        for lot in g.features_in(PARCELS, (lon, lat, lon, lat)):
            if contains(lot.get("geometry") or {}, lat, lon):
                pr = lot.get("properties") or {}
                text = ", ".join(t for k in ("PARCEL_ADDR", "MUNI_NAME") if (t := str(pr.get(k) or "").strip()))
                if text and (k := self.cad.premise._key_text(text)).bldg_key:
                    out.append(k.bldg_key)
        return out

    def _follows(self, records: list[dict]) -> dict:
        """What is kept at their addresses and is read with them."""
        keys = list(dict.fromkeys(k for r in records for k in keys_of(r)))
        if not keys:
            return {"points": 0, "documents": 0, "notes": 0, "calls": 0}
        marks = ",".join("?" * len(keys))

        def n(sql: str) -> int:
            return self.store.one(sql.format(marks), keys)["n"]
        return {"points": n("SELECT COUNT(*) AS n FROM preplan_points WHERE active = 1 AND bldg_key IN ({})"),
                "documents": n("SELECT COUNT(*) AS n FROM preplan_docs WHERE active = 1 AND bldg_key IN ({})"),
                "notes": n("SELECT COUNT(*) AS n FROM premise_notes WHERE active = 1 AND bldg_key IN ({})"),
                "calls": n("SELECT COUNT(*) AS n FROM incidents WHERE bldg_key IN ({}) AND number IS NOT NULL")}

    # -- writing --------------------------------------------------------------------------------------------------------

    OPS = ("add", "edit", "retire", "restore", "merge", "split", "decide", "undo")

    def act(self, op: str, body: dict) -> dict:
        """POST /api/cad/buildings/<op>; "preview": {op, ...that op's body}, nothing written."""
        preview = op == "preview"
        if preview:
            op = str(body.get("op") or "")
        if op not in self.OPS or (preview and op == "undo"):
            raise CadError(f"op: one of {', '.join(o for o in self.OPS if o != 'undo')}")
        key = body.get("key")
        if key is not None and not (isinstance(key, str) and 0 < len(key) <= 64 and key.isprintable()):
            raise CadError("key: at most 64 characters")
        by = _text(str(body.get("operator") or "")[:320], "operator")
        body = {**body, "operator": by}
        with self._writing:
            self.settle()                       # (decided on what is there now, not on a snapshot being rebuilt)
            if op == "undo":
                return self._undo(body)
            if op == "add" and key and not preview and (done := self._repeat(by, key)):
                return done
            rows = self._rows()
            changes, _sources = self._plan(op, body)
            made = [after for _, after in changes]
            temp = 0
            for r in made:
                if r["id"] is None:
                    temp -= 1
                    r["id"] = temp
            rekey = {}
            if op == "decide" and body.get("take") == "theirs":
                rekey = self._rehome([(before, None) for before, _ in changes], [], changes[0][0]["created_at"])
            moves = self._moves(rows, changes, rekey)
            if preview:
                s = Snap()
                return {"preview": True, "op": op,
                        "buildings": [self.shown({**r, "created_by": r.get("created_by", ""),
                                                  "created_at": r.get("created_at"), "updated_by": "",
                                                  "updated_at": r.get("updated_at"), "id": max(r["id"], 0) or None}, s)
                                      | ({"ref": own_ref(r["id"])} if r["id"] < 0 else {}) for r in made],
                        "moves": [{"kind": ROW_TABLES[m["table"]], "id": m["id"],
                                   "from": {"building_ref": m["ref"][0], **m["before"]},
                                   "to": {"building_ref": m["ref"][1], **m["after"]}} for m in moves],
                        "follows": self._follows(made)}
            return self._commit(op, by, changes, moves, key if op == "add" else None)

    def _repeat(self, by: str, key: str) -> dict | None:
        """The first answer to an add that was sent again."""
        row = self.store.one("SELECT id FROM own_buildings WHERE created_by = ? AND client_key = ?", (by, key))
        if row is None:
            return None
        c = self.store.one("SELECT id FROM own_building_changes WHERE op = 'add' AND buildings LIKE ? ORDER BY id",
                           (f'[{{"id": {row["id"]},%',))
        return {"ok": True, "repeat": True, "change": c["id"] if c else None,
                "buildings": self._answer([row["id"]]),
                "moved": {n: 0 for n in ROW_TABLES.values()}}

    def _commit(self, op: str, by: str, changes: list, moves: list, key: str | None = None) -> dict:
        now = self.cad.clock()
        cols = ("state", "geometry", "lat", "lon", "height_ft", "height_at", "floors", "name", "notes", *JSON_COLS)
        with self.store.tx() as db:
            ids, touched = {}, []
            for before, r in changes:
                vals = [json.dumps(r[k]) if (k in JSON_COLS or (k == "geometry" and r[k])) else r[k] for k in cols]
                if before is None:
                    cur = db.execute(
                        f"INSERT INTO own_buildings ({', '.join(cols)}, client_key, version, created_by, created_at, "
                        f"updated_by, updated_at) VALUES ({', '.join('?' * len(cols))}, ?, 1, ?, ?, ?, ?)",
                        (*vals, key, by, now, by, now))
                    ids[r["id"]] = bid = cur.lastrowid
                    touched.append({"id": bid, "before": None, "version": 1})
                else:
                    cur = db.execute(
                        f"UPDATE own_buildings SET {', '.join(f'{k} = ?' for k in cols)}, version = version + 1, "
                        "updated_by = ?, updated_at = ? WHERE id = ? AND version = ?",
                        (*vals, by, now, before["id"], before["version"]))
                    if cur.rowcount != 1:
                        raise Conflict("Someone else changed this building: look again", before["id"])
                    bid = before["id"]
                    touched.append({"id": bid, "before": before, "version": before["version"] + 1})
                said = r["name"] or (r["addresses"][0]["label"] if r["addresses"] else "")
                Editor._audit(db, now, by, SECTION, f"{bid} {said}".strip(),
                              None if before is None else {"state": before["state"], "version": before["version"]},
                              {"op": op, "state": r["state"]})
            for m in moves:
                m.pop("ref", None)
                if m["after"]:
                    self._set(db, m["table"], m["id"], m["after"], by, now)
            cur = db.execute("INSERT INTO own_building_changes (at, by_who, op, buildings, moves) VALUES (?, ?, ?, ?, ?)",
                             (now, by, op, json.dumps(touched), json.dumps(moves)))
            change = cur.lastrowid
        self._changed()
        return {"ok": True, "change": change, "buildings": self._answer([t["id"] for t in touched]),
                "moved": {n: sum(m["table"] == t for m in moves) for t, n in ROW_TABLES.items()}}

    def _answer(self, ids: list[int]) -> list[dict]:
        """These buildings as committed (a rebuild that failed leaves the snapshot behind)."""
        rows, s = self._rows(), self.snap()
        return [self.shown(rows[i], s if s.records.get(i, {}).get("version") == rows[i]["version"] else Snap())
                for i in ids if i in rows]

    @staticmethod
    def _set(db, table: str, rid: int, values: dict, by: str, now: float) -> None:
        assert table in ROW_TABLES
        db.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in values)}, updated_at = ?, updated_by = ?, "
                   "version = version + 1 WHERE id = ?", (*values.values(), now, by, rid))

    def _later(self, cid: int, ids: set) -> int | None:
        """A building of these that a change after this one, still in force, touched."""
        for c in self.store.q("SELECT buildings, moves FROM own_building_changes WHERE id > ? AND op != 'undo' "
                              "AND undone_at IS NULL", (cid,)):
            for t in (self._record(c) or ([], []))[0]:
                if t["id"] in ids:
                    return t["id"]
        return None

    def _undo(self, body: dict) -> dict:
        """{change}: the buildings as they were (one made by it: "undone"); each moved row back, unless changed since."""
        cid = body.get("change")
        c = self.store.one("SELECT * FROM own_building_changes WHERE id = ?",
                           (cid if isinstance(cid, int) and 0 < cid < 2 ** 62 else -1,))
        if c is None:
            raise CadError("change: a change from the history")
        if c["op"] == "undo" or c["undone_at"] is not None:
            raise CadError("That change can't be undone again")
        got = self._record(c)
        if got is None:
            raise CadError("That change's record can't be read")
        rows, (touched, moved) = self._rows(), got
        if any(t["id"] not in rows for t in touched):
            raise CadError("A building of that change can't be read")
        if later := self._later(c["id"], {t["id"] for t in touched}):
            raise Conflict("Changed again since: undo the later change first", later, rows[later]["version"])
        changes = [(rows[t["id"]], {**rows[t["id"]], **t["before"]} if t["before"] else {**rows[t["id"]], "state": "undone"})
                   for t in touched]
        self._check_undo(changes, rows)
        back, skipped = {}, 0
        for m in moved:
            if not m["after"]:
                continue
            r = self.store.one(f"SELECT * FROM {m['table']} WHERE id = ?", (m["id"],)) if m["table"] in ROW_TABLES else None
            if r is None or r["active"] == 0 or any(r[k] != v for k, v in m["after"].items()):
                skipped += 1
                continue
            back[(m["table"], m["id"])] = m["before"]
        standing = [r for _, r in changes if r["state"] == "live"]
        added = self._rehome([(cur, r if r["state"] in STATES else None) for cur, r in changes], standing, c["at"])
        moves = self._moves(rows, changes, {**added, **back})
        by = body["operator"]
        out = self._commit("undo", by, changes, moves)
        with self.store.tx() as db:
            db.execute("UPDATE own_building_changes SET undone_at = ?, undone_by = ? WHERE id = ?",
                       (self.cad.clock(), by, c["id"]))
        return out | {"left": skipped}

    def _check_undo(self, changes: list, rows: dict) -> None:
        """An undo that would put a building where a newer one of ours stands is refused."""
        ids = {before["id"] for before, _ in changes}
        for _before, r in changes:
            if r["state"] != "live" or not r["geometry"]:
                continue
            for o in rows.values():
                if o["id"] not in ids and o["state"] == "live" and o["geometry"] \
                        and (cover(r["geometry"], o["geometry"]) >= COVER or cover(o["geometry"], r["geometry"]) >= COVER):
                    raise CadError(f"Building {o['id']}, made since, stands there: retire it or undo that first")

    def _changed(self) -> None:
        """After a write's commit: the writer waits for the snapshot with it in."""
        self._any = True
        self.gen += 1
        self.snap()
        self._rebuild()


class _Over:
    """The county's footprint index with ours over it: what Footprints reads (query, len)."""

    def __init__(self, grid: Grid, snap: Snap):
        self.grid, self.snap = grid, snap

    def query(self, box) -> list[Fp]:
        return [f for f in self.grid.query(box) if not self.snap.hides(f.ref, f.geometry)] + self.snap.fps.query(box)

    def __len__(self) -> int:
        return len(self.grid) + len(self.snap.live)


def _height(r: dict) -> float | None:
    if r["height_ft"] is not None:
        return r["height_ft"]
    got = [b["properties"].get("ACTUAL_HEIGHT") for b in r["base"]]
    return max((h for h in got if isinstance(h, (int, float))), default=None)


def _outline(b: dict) -> dict:
    return {"ref": b["ref"], "geometry": b["geometry"], "height_ft": b["properties"].get("ACTUAL_HEIGHT")}
