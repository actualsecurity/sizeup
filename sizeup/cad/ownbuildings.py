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

"Under" a building of ours: a county feature mostly (>= COVER) inside its outline or its base, or holding mostly of
either. A county refresh that changes, adds or removes a feature there stays hidden and is a decision (decide()).

Rows kept at a building (points, documents, premise notes, earlier calls) keep their address keys; the addresses of one
building of ours count as one building when they are read (keys()). Only a split gives a row another key: one standing in
a part that does not have its address. Nothing is deleted.

Everything is read from an in-memory snapshot (one per write and county refresh), so a lookup costs a few grid cells.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import threading
from dataclasses import dataclass, field

from sizeup.cad import addrkey
from sizeup.cad.footprints import LAYER, Fp, Grid, _ref, area_m2, box_around, grow, index_layer
from sizeup.cad.preplan import cells, edge_m, samples, who
from sizeup.cad.settings import Editor
from sizeup.cad.store import CadError
from sizeup.geo.normalize import street_key
from sizeup.gis import contains, geometry_bbox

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
COVER = 0.5
NAME_MAX, NOTES_MAX, ADDRESS_MAX, ADDRESSES_MAX = 80, 1000, 120, 20
HEIGHT_FT, FLOORS = (3.0, 1500.0), (1, 120)
POLYGONS_MAX, RINGS_MAX, VERTICES_MAX = 16, 8, 500
AREA_M2, SPAN_M = (4.0, 200_000.0), 1000.0
SOURCES_MAX, PARTS_MAX = 16, 10
HISTORY_MAX = 200
ROW_GROW_M = 40.0                         # rows this near a source's box are looked at for being linked to it
JSON_COLS = ("addresses", "former", "base")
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
    props = dict(rec["base"][0]["properties"]) if len(rec["base"]) == 1 else {}
    if rec["height_ft"] is not None:
        props["ACTUAL_HEIGHT"] = rec["height_ft"]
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
    """Everything the readers need, built once per write and county refresh."""
    records: dict = field(default_factory=dict)            # id -> row (JSON columns read)
    hidden: set = field(default_factory=set)               # county refs not shown
    live: Grid = field(default_factory=Grid)               # the live ones' features
    fps: Grid = field(default_factory=Grid)                # ... and as the call highlight indexes them
    retired: list = field(default_factory=list)
    provisional: list = field(default_factory=list)
    keys: dict = field(default_factory=dict)               # "street|town" -> [(bldg_key, record id)]
    pending: dict = field(default_factory=dict)            # record id -> {"now": [features], "gone": [base]}


class OwnBuildings:
    """One per Cad (sizeup/cad/service.py)."""

    def __init__(self, cad):
        self.cad, self.store = cad, cad.store
        self.gen = 0                        # up on every change
        # Locks: the snapshot is built under the store's (it reads the store, and readers may hold it already: one lock,
        # no ordering to get wrong). Nothing here is called with the gis' lock held but layer_gen(), which takes none.
        self._lock = self.store.lock
        self._writing = threading.Lock()    # one change at a time
        self._snap: tuple = (None, Snap())  # ((gen, county rev), snapshot)
        self._county: tuple = (None, None, {})  # (county rev, grid of its features, ref -> feature)
        self._under: dict = {}              # (record id, version, county rev) -> the county features under it
        with self.store.lock:               # there is (ever was) a building of ours
            self._any = self.store.db.execute("SELECT 1 FROM own_buildings LIMIT 1").fetchone() is not None

    # -- the county's layer ---------------------------------------------------------------------------------------------

    def _gis(self):
        g = getattr(self.cad, "gis", None)
        return g if g is not None and LAYER in getattr(g, "layers", {}) else None

    def _county_rev(self):
        """The county layer's rev, None while there is none to compare with."""
        g = self._gis()
        return None if g is None or g.status[LAYER].get("at") is None else g.status[LAYER]["rev"]

    def _grid(self, rev) -> Grid | None:
        """The county's features on a grid (the call highlight's own index when it is of this rev)."""
        if rev is None:
            return None
        if self._county[0] != rev:
            county = self._gis().county(LAYER)
            got = self.cad.footprints._grids.get(LAYER)
            grid = got[1] if got and got[0] == rev else index_layer(LAYER, county)
            self._county = (rev, grid, {county_ref(f): f for f in county})
            self._under = {}
        return self._county[1]

    def _county_under(self, grid: Grid, areas: list[dict]) -> list[dict]:
        out: dict = {}
        for area in areas:
            mine = samples(area)
            for f in grid.query(geometry_bbox(area)):
                if f.ref in out:
                    continue
                if cover(area, f.geometry, mine) >= COVER or cover(f.geometry, area) >= COVER:
                    out[f.ref] = f
        return list(out.values())

    def _features(self, fps: list[Fp]) -> list[dict]:
        """The county's features (with their properties) of indexed footprints."""
        by_ref = self._county[2]
        return [by_ref[fp.ref] for fp in fps if fp.ref in by_ref]

    # -- the snapshot ---------------------------------------------------------------------------------------------------

    def _rows(self, q=None) -> dict:
        rows = (q or self.store.q)("SELECT * FROM own_buildings")
        out = {}
        for r in rows:
            r = dict(r)
            r["geometry"] = json.loads(r["geometry"]) if r["geometry"] else None
            for k in JSON_COLS:
                r[k] = json.loads(r[k])
            out[r["id"]] = r
        return out

    def snap(self) -> Snap:
        key = (self.gen, self._county_rev())
        got = self._snap
        if got[0] == key:
            return got[1]
        with self._lock:
            key = (self.gen, self._county_rev())
            if self._snap[0] != key:
                self._snap = (key, self._build(key[1]))
            return self._snap[1]

    def _build(self, rev) -> Snap:
        s = Snap(records=self._rows())
        shown = [r for r in s.records.values() if r["state"] in STATES]
        if not shown:
            return s
        all_base = {b["sig"] for r in shown for b in r["base"]}
        all_refs = {b["ref"] for r in shown for b in r["base"]}
        s.hidden |= all_refs                          # (what we stand over, also while an older index still has it)
        grid = self._grid(rev)
        for r in shown:
            for k in keys_of(r):
                s.keys.setdefault(_rest_of(k), []).append((k, r["id"]))
            if r["state"] == "live":
                f, box = feature(r), geometry_bbox(r["geometry"])
                s.live.add(box, f)
                s.fps.add(box, Fp(county_ref(f), r["geometry"], box, area_m2(r["geometry"])))
            elif r["state"] == "retired":
                s.retired.append(r)
            else:
                s.provisional.append(r)
            if grid is None or r["geometry"] is None:
                continue
            ck = (r["id"], r["version"], rev)
            under = self._under.get(ck)
            if under is None:
                under = self._under[ck] = self._county_under(grid, [r["geometry"], *(b["geometry"] for b in r["base"])])
            s.hidden |= {f.ref for f in under}
            now = self._features(under)
            sigs = {sig(f) for f in now}
            new = [f for f in now if sig(f) not in all_base]
            gone = []
            for b in r["base"]:
                if b["sig"] not in sigs and not any(
                        sig(f) == b["sig"] for f in self._features(grid.query(geometry_bbox(b["geometry"])))):
                    gone.append(b)
            if new or gone:
                s.pending[r["id"]] = {"now": now, "gone": gone}
        return s

    def stamp(self) -> int:
        """For caches of what was read through the merged layer."""
        return self.gen

    # -- the merged read ------------------------------------------------------------------------------------------------

    def merged(self, county: list[dict], bbox=None) -> list[dict]:
        """The county's features (all, or those in bbox) with ours over them."""
        s = self.snap()
        if not s.hidden and not len(s.live):
            return county
        ours = s.live.query(bbox) if bbox is not None else [f for _box, f in s.live.items]
        return [f for f in county if county_ref(f) not in s.hidden] + ours

    def layer_gen(self) -> str:
        """For the layer's rev as the pages see it: "" while nothing of ours changes it. Takes no lock of the CAD's once
        known (the gis asks with its own held)."""
        return f"b{self.gen}" if self._any else ""

    def overlay(self, grid: Grid) -> Grid:
        """The call highlight's county index with ours over it (sizeup/cad/footprints.py), with no re-index."""
        s = self.snap()
        return grid if not s.hidden and not len(s.live) else _Over(grid, s)

    # -- addresses ------------------------------------------------------------------------------------------------------

    def _records_at(self, bldg_key: str) -> list[dict]:
        if not bldg_key:
            return []
        s = self.snap()
        if not s.keys:
            return []
        ids = dict.fromkeys(rid for k, rid in s.keys.get(_rest_of(bldg_key), ()) if addrkey.same_building(k, bldg_key))
        return [s.records[i] for i in ids]

    def keys(self, bldg_key: str) -> tuple[str, ...]:
        """The other building keys that are this building because one of ours covers both."""
        return tuple(dict.fromkeys(k for r in self._records_at(bldg_key) for k in keys_of(r) if k != bldg_key))

    def same(self, a: str, b: str) -> bool:
        return addrkey.same_building(a, b) or (bool(b) and any(addrkey.same_building(k, b) for k in self.keys(a)))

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

    # -- reading (the API) ----------------------------------------------------------------------------------------------

    def shown(self, r: dict, s: Snap) -> dict:
        p = s.pending.get(r["id"])
        h = r["height_ft"]
        if h is None and len(r["base"]) == 1:
            h = r["base"][0]["properties"].get("ACTUAL_HEIGHT")
        return {"id": r["id"], "ref": own_ref(r["id"]), "state": r["state"], "version": r["version"],
                "geometry": r["geometry"], "lat": r["lat"], "lon": r["lon"], "height_ft": h, "floors": r["floors"],
                "name": r["name"], "notes": r["notes"], "addresses": [a["label"] for a in r["addresses"]],
                "former": [a["label"] for a in r["former"]], "county": [b["ref"] for b in r["base"]],
                "created_by": who(r["created_by"]), "created_at": r["created_at"], "updated_by": who(r["updated_by"]),
                "updated_at": r["updated_at"],
                "decision": None if p is None else {
                    "was": [_outline(b) for b in p["gone"]],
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
        for table, what, sees in (("preplan_points", "points", self.cad.preplan.can_see),
                                  ("preplan_docs", "documents", self.cad.preplan_docs.may_see)):
            for r in self.store.q(f"SELECT * FROM {table} WHERE active = 1 AND bldg_key = '' AND building_ref IS NULL "
                                  "AND author IS NOT NULL AND lat IS NOT NULL ORDER BY id LIMIT 2000"):
                if sees(r, may) and not any(g["geometry"] and contains(g["geometry"], r["lat"], r["lon"])
                                            for g in self.snap().records.values() if g["state"] == "live"):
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
        """?lat=&lon= | ?ref=: what a map click is: a building of ours, a county one, or neither."""
        def one(k: str) -> str:
            return ((q.get(k) or [""])[0] or "").strip()[:80]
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

    def _merged_at(self, lat: float, lon: float) -> list[dict]:
        g = self._gis()
        return g.features_in(LAYER, (lon, lat, lon, lat)) if g else []

    def history(self, q: dict) -> dict:
        bid = ((q.get("id") or [""])[0] or "").strip()
        if bid and not bid.isdigit():
            raise CadError("id: a number")
        rows = self.store.q("SELECT * FROM own_building_changes ORDER BY id DESC")
        later: set = set()                  # (newest first: what a change still in force has touched since)
        out = []
        for c in rows:
            touched = json.loads(c["buildings"])
            ids = {b["id"] for b in touched}
            free = c["op"] != "undo" and c["undone_at"] is None and not ids & later
            if c["op"] != "undo" and c["undone_at"] is None:
                later |= ids
            if bid and int(bid) not in ids:
                continue
            moved = json.loads(c["moves"])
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
        m = re.fullmatch(r"buildings/@(-?[\d.]+),(-?[\d.]+)(?:/\d+)?", str(ref))
        if m:
            lat, lon = float(m.group(1)), float(m.group(2))
            feats = g.county_in(LAYER, box_around(lat, lon, 1.0))
        else:
            feats = g.county(LAYER)
        for f in feats:
            full = county_ref(f)
            if str(ref) in (full, full.rsplit("/", 1)[0] if "@" in full else full):
                return f
        raise Conflict("That county building is not as it was: look again")

    def _address(self, text) -> dict:
        t = " ".join(str(text or "").split())
        if not t or len(t) > ADDRESS_MAX:
            raise CadError(f"addresses: each at most {ADDRESS_MAX} characters")
        k = self.cad.premise._key_text(t)
        if not k.bldg_key:
            raise CadError(f"addresses: a house number and street: {t}")
        return {"bldg_key": k.bldg_key, "addr_key": k.addr_key, "label": k.label or t}

    def _derived(self, geometry: dict) -> list[dict]:
        """The addresses a county outline has: its parcel's (as pre-plan points are keyed), and each address point in it."""
        out = []
        k = self.cad.preplan._parcel_key({"ref": None, "geometry": geometry})
        if k is not None:
            out.append({"bldg_key": k.bldg_key, "addr_key": k.addr_key, "label": k.label})
        fp = self.cad.footprints
        b = geometry_bbox(geometry)
        for p in sorted(fp._inside(Fp("", geometry, b, 0.0)), key=lambda p: (p.sid, p.num, p.suf)):
            town = fp._town(p.muni)
            name = fp._street_name(p.sid)
            key = f"{p.num}{p.suf}|{street_key(name)}|{town}"
            out.append({"bldg_key": key, "addr_key": key, "label": f"{p.num}{p.suf.upper()} {name}, {town.title()}"})
        return list({a["bldg_key"]: a for a in out}.values())[:ADDRESSES_MAX]

    def _fields(self, body: dict) -> dict:
        """The editor's fields that the body has, checked."""
        f: dict = {}
        if body.get("geometry") is not None:
            f["geometry"] = check_geometry(body["geometry"])
            from sizeup.cad.lookup import in_area
            if not all(in_area(y, x) for poly in _polygons(f["geometry"]) for ring in poly for x, y in ring):
                raise CadError("geometry: in our area")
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
                f[k] = body[k].strip()
        for k in ("addresses", "unlink"):
            if k in body:
                if not isinstance(body[k], list) or len(body[k]) > ADDRESSES_MAX:
                    raise CadError(f"{k}: a list of at most {ADDRESSES_MAX}")
                f[k] = list({a["bldg_key"]: a for a in map(self._address, body[k])}.values())
        if "lat" in body or "lon" in body:
            f["lat"], f["lon"] = self.cad.preplan._point(body)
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
            if county_ref(f) in s.hidden:
                r = next((r for r in s.records.values() if r["state"] in STATES and r["geometry"]
                          and (cover(f["geometry"], r["geometry"]) >= COVER
                               or any(b["ref"] == county_ref(f) for b in r["base"]))), None)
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
                "floors": None, "name": "", "notes": "", "addresses": [], "former": [], "base": [], "version": 0, **kw}

    def _over_county(self, f: dict) -> dict:
        """A new record standing where a county building does, as the county has it."""
        g = f["geometry"]
        lat, lon = _centre(g)
        grid = self._grid(self._county_rev())
        base = [_base_of(x) for x in self._features(self._county_under(grid, [g]))]
        if county_ref(f) not in {b["ref"] for b in base}:
            base.insert(0, _base_of(f))
        base.sort(key=lambda b: b["ref"] != county_ref(f))
        return self._new(geometry=g, lat=lat, lon=lon, base=base)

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
            r["addresses"] = list(had.values())[:ADDRESSES_MAX]
        gone = {a["bldg_key"] for a in f.get("unlink", ())}
        r["addresses"] = [a for a in r["addresses"] if a["bldg_key"] not in gone]
        listed = {a["bldg_key"] for a in r["addresses"]} | gone
        r["former"] = [a for k, a in had.items() if k not in listed]
        return r

    def _check_room(self, after: list[dict], rows: dict, replaced: set) -> None:
        """A new outline may not cover a county building it does not stand over, or another building of ours."""
        grid = self._grid(self._county_rev())
        if grid is None and self._gis() is not None:
            raise CadError("The county's buildings are not loaded")
        s = self.snap()
        allowed = {b["ref"] for r in after for b in r["base"]} | {b["ref"] for i in replaced for b in rows[i]["base"]}
        for n, r in enumerate(after):
            if r["state"] != "live":
                continue
            g = r["geometry"]
            if grid is not None and any(f.ref not in allowed and f.ref not in s.hidden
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
            return [(None, r)], _drawn(r)
        if op == "merge":
            targets = body.get("sources")
            if not isinstance(targets, list) or not 2 <= len(targets) <= SOURCES_MAX:
                raise CadError(f"sources: 2 to {SOURCES_MAX} buildings")
            got = [self._source(t, rows) for t in targets]
            if len({own_ref(s["id"]) if s["id"] else s["base"][0]["ref"] for s, _ in got}) != len(got):
                raise CadError("sources: each building once")
            olds = [s for s, _ in got]
            geometry = f.get("geometry") or union([s["geometry"] for s in olds if s["geometry"]])
            lat, lon = _centre(geometry)
            both = lambda k: list({a["bldg_key"]: a for s in olds for a in s[k]}.values())   # noqa: E731
            r = self._new(geometry=geometry, lat=lat, lon=lon, addresses=both("addresses")[:ADDRESSES_MAX],
                          former=both("former"), base=list({b["sig"]: b for s in olds for b in s["base"]}.values()),
                          height_ft=max((h for s in olds if (h := _height(s)) is not None), default=None),
                          floors=max((s["floors"] for s in olds if s["floors"] is not None), default=None),
                          name=next((s["name"] for s in olds if s["name"]), ""),
                          notes="\n".join(s["notes"] for s in olds if s["notes"])[:NOTES_MAX])
            r = self._apply_fields(r, f, derive=False)
            self._check_room([r], rows, {s["id"] for s in olds if s["id"]})
            changes = [(before, {**s, "state": "merged"}) for s, before in got if before is not None]
            return [*changes, (None, r)], [_linked(s) for s in olds]
        if op == "split":
            parts = body.get("parts")
            if not isinstance(parts, list) or not 2 <= len(parts) <= PARTS_MAX:
                raise CadError(f"parts: 2 to {PARTS_MAX}")
            old, before = self._source(body.get("source"), rows)
            made = []
            for p in parts:
                if not isinstance(p, dict) or p.get("geometry") is None:
                    raise CadError("parts: each with its geometry")
                pf = self._fields(p)
                r = self._new(base=old["base"])
                r = self._apply_fields(r, pf, derive=False)
                if "addresses" not in pf:
                    r["addresses"] = self._derived(r["geometry"])
                made.append(r)
            listed = {a["bldg_key"] for r in made for a in r["addresses"]}
            made[0]["former"] = [a for a in (*old["addresses"], *old["former"]) if a["bldg_key"] not in listed]
            self._check_room(made, rows, {old["id"]} if old["id"] else set())
            changes = [(before, {**old, "state": "split"})] if before is not None else []
            return [*changes, *((None, r) for r in made)], [_linked(old)]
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
            return [(before, r)], [_linked(old)] if old["geometry"] else _drawn(r)
        if op == "retire":
            return [(before, {**old, "state": "retired"})], [_linked(old)] if old["geometry"] else []
        if op == "restore":
            r = {**old, "state": "live" if old["geometry"] else "provisional"}
            self._check_room([r], rows, {old["id"]})
            return [(before, r)], []
        pending = self.snap().pending.get(old["id"])
        if pending is None:
            raise CadError("Nothing to decide: the county has not changed under it")
        take = body.get("take")
        if take == "theirs":
            return [(before, {**old, "state": "released"})], [_linked(old)]
        if take != "ours":
            raise CadError('take: "ours" or "theirs"')
        base = [_base_of(x) for x in pending["now"]]
        gone = {b["sig"] for b in pending["gone"]}
        changes = [(before, {**old, "base": base})]
        for o in rows.values():                      # (the parts of a split stand over the same county building)
            if o["id"] != old["id"] and o["state"] in STATES and gone & {b["sig"] for b in o["base"]}:
                changes.append((dict(o), {**o, "base": [b for b in o["base"] if b["sig"] not in gone]}))
        return changes, []

    def _source(self, t, rows: dict) -> tuple[dict, dict | None]:
        """A merge's or split's source: (as it stands, its row before | None for a county building)."""
        row, county = self._target(t, rows)
        if row is not None:
            if row["geometry"] is None:
                raise CadError(f"building {row['id']} has no outline")
            return dict(row), dict(row)
        return self._apply_fields(self._over_county(county), {}, derive=True), None

    # -- what follows ---------------------------------------------------------------------------------------------------

    def _moves(self, sources: list[dict], made: list[dict]) -> list[dict]:
        """The pre-plan points and documents linked to the sources, with what they become. made: the buildings they can
        go to (their temporary or real ids); none live: unlinked (their address keys stay)."""
        live = [r for r in made if r["state"] == "live"]
        refs, out = set(), {}
        for s in sources:
            refs |= s["refs"]
        for table in ROW_TABLES:
            for s in sources:
                cs = cells(*grow(geometry_bbox(s["geometry"]), ROW_GROW_M))
                rows = self.store.q(
                    f"SELECT * FROM {table} WHERE building_ref IN ({','.join('?' * len(s['refs']))}) "
                    f"OR cell IN ({','.join('?' * len(cs))})", (*s["refs"], *cs))
                for r in rows:
                    at = (r["lat"], r["lon"])
                    ref = r["building_ref"]
                    if ref:
                        linked = ref in s["refs"] and (ref.startswith(f"buildings/{PREFIX}") or at[0] is None
                                                       or edge_m(s["geometry"], *at) < 200 or contains(s["geometry"], *at))
                    else:
                        linked = at[0] is not None and contains(s["geometry"], *at)
                    if linked and (table, r["id"]) not in out:
                        out[(table, r["id"])] = self._moved(table, r, live)
        return [m for m in out.values() if m]

    @staticmethod
    def _moved(table: str, r: dict, live: list[dict]) -> dict | None:
        at = (r["lat"], r["lon"])
        to = None
        if live:
            to = live[0] if at[0] is None else min(live, key=lambda b: (
                0.0 if contains(b["geometry"], *at) else edge_m(b["geometry"], *at)))
        after: dict = {"building_ref": own_ref(to["id"]) if to else None}
        if to is None:
            after["link"] = "call" if r["bldg_key"] else "point"
        elif len(live) > 1 and r["bldg_key"] and to["addresses"] \
                and not any(addrkey.same_building(r["bldg_key"], k) for k in keys_of(to)):
            a = to["addresses"][0]                  # a split: it stands in a part that does not have its address
            after.update(bldg_key=a["bldg_key"], addr_key=a["addr_key"], addr_label=a["label"][:200])
        after = {k: v for k, v in after.items() if r[k] != v}
        if not after:
            return None
        return {"table": table, "id": r["id"], "before": {k: r[k] for k in after}, "after": after}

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
        with self._writing:
            if op == "undo":
                return self._undo(body)
            changes, sources = self._plan(op, body)
            made = [after for _, after in changes]
            temp = 0
            for r in made:
                if r["id"] is None:
                    temp -= 1
                    r["id"] = temp
            targets = [r for r in made if r["state"] == "live"] if op not in ("retire", "decide") else []
            moves = self._moves(sources, targets) if sources else []
            if preview:
                s = Snap()
                return {"preview": True, "op": op,
                        "buildings": [self.shown({**r, "created_by": r.get("created_by", ""),
                                                  "created_at": r.get("created_at"), "updated_by": "",
                                                  "updated_at": r.get("updated_at"), "id": max(r["id"], 0) or None}, s)
                                      | ({"ref": own_ref(r["id"])} if r["id"] < 0 else {}) for r in made],
                        "moves": [{"kind": ROW_TABLES[m["table"]], "id": m["id"], "from": m["before"],
                                   "to": m["after"]} for m in moves],
                        "follows": self._follows(made)}
            return self._commit(op, str(body.get("operator") or "")[:320], changes, moves)

    def _commit(self, op: str, by: str, changes: list, moves: list) -> dict:
        now = self.cad.clock()
        cols = ("state", "geometry", "lat", "lon", "height_ft", "height_at", "floors", "name", "notes", *JSON_COLS)
        with self.store.tx() as db:
            ids, touched = {}, []
            for before, r in changes:
                vals = [json.dumps(r[k]) if (k in JSON_COLS or (k == "geometry" and r[k])) else r[k] for k in cols]
                if before is None:
                    cur = db.execute(
                        f"INSERT INTO own_buildings ({', '.join(cols)}, version, created_by, created_at, updated_by, updated_at) "
                        f"VALUES ({', '.join('?' * len(cols))}, 1, ?, ?, ?, ?)", (*vals, by, now, by, now))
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
                ref = m["after"].get("building_ref")
                if (t := own_id_temp(ref)) is not None:
                    m["after"]["building_ref"] = own_ref(ids[t])
                self._set(db, m["table"], m["id"], m["after"], by, now)
            cur = db.execute("INSERT INTO own_building_changes (at, by_who, op, buildings, moves) VALUES (?, ?, ?, ?, ?)",
                             (now, by, op, json.dumps(touched), json.dumps(moves)))
            change = cur.lastrowid
        self._changed()
        s = self.snap()
        return {"ok": True, "change": change, "buildings": [self.shown(s.records[t["id"]], s) for t in touched],
                "moved": {n: sum(m["table"] == t for m in moves) for t, n in ROW_TABLES.items()}}

    @staticmethod
    def _set(db, table: str, rid: int, values: dict, by: str, now: float) -> None:
        assert table in ROW_TABLES
        db.execute(f"UPDATE {table} SET {', '.join(f'{k} = ?' for k in values)}, updated_at = ?, updated_by = ?, "
                   "version = version + 1 WHERE id = ?", (*values.values(), now, by, rid))

    def _later(self, cid: int, ids: set) -> int | None:
        """A building of these that a change after this one, still in force, touched."""
        for c in self.store.q("SELECT buildings FROM own_building_changes WHERE id > ? AND op != 'undo' "
                              "AND undone_at IS NULL", (cid,)):
            for t in json.loads(c["buildings"]):
                if t["id"] in ids:
                    return t["id"]
        return None

    def _undo(self, body: dict) -> dict:
        """{change}: the buildings as they were (one made by it: "undone"); each moved row back, unless changed since."""
        cid = body.get("change")
        c = self.store.one("SELECT * FROM own_building_changes WHERE id = ?", (cid if isinstance(cid, int) else -1,))
        if c is None:
            raise CadError("change: a change from the history")
        if c["op"] == "undo" or c["undone_at"] is not None:
            raise CadError("That change can't be undone again")
        rows, touched = self._rows(), json.loads(c["buildings"])
        if later := self._later(c["id"], {t["id"] for t in touched}):
            raise Conflict("Changed again since: undo the later change first", later, rows[later]["version"])
        changes = [(rows[t["id"]], {**rows[t["id"]], **t["before"]} if t["before"] else {**rows[t["id"]], "state": "undone"})
                   for t in touched]
        back, skipped = [], 0
        for m in json.loads(c["moves"]):
            r = self.store.one(f"SELECT * FROM {m['table']} WHERE id = ?", (m["id"],)) if m["table"] in ROW_TABLES else None
            if r is None or any(r[k] != v for k, v in m["after"].items()):
                skipped += 1
                continue
            back.append({"table": m["table"], "id": m["id"], "before": m["after"], "after": m["before"]})
        by = str(body.get("operator") or "")[:320]
        out = self._commit("undo", by, changes, back)
        with self.store.tx() as db:
            db.execute("UPDATE own_building_changes SET undone_at = ?, undone_by = ? WHERE id = ?",
                       (self.cad.clock(), by, c["id"]))
        return out | {"left": skipped}

    def _changed(self) -> None:
        """After a write's commit: everything read through the merged layer is read again."""
        with self._lock:
            self.gen += 1
        self._any = True
        cad = self.cad
        cad.preplan._bump()
        cad.preplan_docs._bump()
        cad.premise._bump()
        g = self._gis()
        if g is not None:
            g.overlay_changed(LAYER)


class _Over:
    """The county's footprint index with ours over it: what Footprints reads (query, len)."""

    def __init__(self, grid: Grid, snap: Snap):
        self.grid, self.snap = grid, snap

    def query(self, box) -> list[Fp]:
        return [f for f in self.grid.query(box) if f.ref not in self.snap.hidden] + self.snap.fps.query(box)

    def __len__(self) -> int:
        return len(self.grid) + len(self.snap.live)


def own_id_temp(ref: str | None) -> int | None:
    m = re.fullmatch(rf"buildings/{PREFIX}(-\d+)", ref or "")
    return int(m.group(1)) if m else None


def _height(r: dict) -> float | None:
    if r["height_ft"] is not None:
        return r["height_ft"]
    got = [b["properties"].get("ACTUAL_HEIGHT") for b in r["base"]]
    return max((h for h in got if isinstance(h, (int, float))), default=None)


def _linked(r: dict) -> dict:
    """A source as rows name it: its outline and the refs they may hold (both forms of a county ref)."""
    if r["id"]:
        refs = {own_ref(r["id"])}
    else:
        refs = {b["ref"] for b in r["base"]}
        refs |= {x.rsplit("/", 1)[0] for x in refs if "@" in x}
    return {"refs": refs, "geometry": r["geometry"]}


def _drawn(r: dict) -> list[dict]:
    """A newly drawn outline: what was put inside it with no building yet is linked to it."""
    return [{"refs": set(), "geometry": r["geometry"]}] if r["geometry"] else []


def _outline(b: dict) -> dict:
    return {"ref": b["ref"], "geometry": b["geometry"], "height_ft": b["properties"].get("ACTUAL_HEIGHT")}
