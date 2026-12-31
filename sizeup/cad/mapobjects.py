"""What is on the app's map with no call open (#1709): road closures, the notices up now, hydrants, firehouses and which
buildings have site information. The app's API shapes and sends it (sizeup/api/v1/mapobjects.py).

It reads only what the hub already has: nothing here fetches, or asks a provider to start reading (RoadProjects.ask), and
nothing is written. Each thing is read the way a call reads it (around.py, notices.py, hydrants.py, atbuilding.py and the
services' own `can_see`), so that it says the same on a call and on the map. What is not known is None, never an empty
list. Hydrants and the site rows are built once for each change of their data."""
from __future__ import annotations

import threading
import time
from datetime import datetime, timezone

from sizeup import gis as gis_mod
from sizeup import roadprojects as rp
from sizeup.gis import contains, geometry_bbox
from sizeup.cad import atbuilding
from sizeup.cad.hydrants import LAYER as HYDRANTS
from sizeup.cad.lookup import in_area
from sizeup.cad.preplan import LAYER as BUILDINGS
from sizeup.cad.preplan import PARCELS, samples


def _elsewhere(g: dict | None) -> bool:
    """The shape is wholly outside our area. One that can't be read is not said to be: the item is still listed."""
    try:
        points = [(x, y) for line in rp._lines(g) for x, y in line] if g else []
        return bool(points) and not any(in_area(y, x) for x, y in points)
    except Exception:  # noqa: BLE001 - a bad shape
        return False


RETRY_S = 60.0                  # a row whose outline could not be read is tried again after this


class MapObjects:
    def __init__(self, cad):
        self._cad = cad
        self._lock = threading.Lock()
        self._hydrants: tuple | None = None        # (the merge it was built from, assume, the day, the answer)
        self._sites: tuple | None = None           # (what they were built from, the rows)
        self._placed: dict[tuple, tuple] = {}      # (of, row id) -> (what from, ref, lat, lon, try again at or None)
        self._builder: threading.Thread | None = None
        self._ready = False                        # one pass over every row has ended
        self._asked = False                        # a phone has asked: from then an edit is placed at once
        self._again = False                        # an edit came while a pass ran
        self._keys: dict[tuple, object] = {}       # (a parcel's address, town) -> its address key, for one pass

    # -- the roads --------------------------------------------------------------------------------------------------

    def closures(self, now: float) -> dict:
        """{records, sources, not_dated, local_checked} of the road items in effect now, as a call's `around.roads`
        picks them (around.py in_force; shoulder work left out, as there). records is None when no source that can list
        a closure has been read lately (not known, never "none")."""
        around = self._cad.around
        fresh, records = around.in_force(now)
        sources = around.road_sources(fresh)
        if not any(current and can for _i, _n, _at, current, can in sources):
            return {"records": None, "sources": sources, "not_dated": None, "local_checked": False}
        out = []
        for r in records:
            g = r.get("geometry")
            if r.get("closure") == "shoulder" or _elsewhere(g):
                continue
            win = rp.in_effect(r, now, now) or [r.get("start"), r.get("end")]
            if win[1] is not None and win[1] <= now:
                continue
            out.append((r, win, rp.note_line(r, win, now)))
        return {"records": out, "sources": sources, "not_dated": around.not_dated(fresh),
                "local_checked": around.local_current(fresh)}

    def notices(self) -> list[dict]:
        """The notices up now (notices.py): the line a call on its street or building is told, and where it is."""
        return self._cad.notices.in_force()

    # -- water and firehouses ----------------------------------------------------------------------------------------

    def hydrants(self) -> dict | None:
        """{rows, date, credit}: every hydrant on the maps. None: this hub has no hydrant data. {loading: True}: the
        county's layer is not in yet. The same object until the hydrants change."""
        gis, hyd = self._cad.gis, self._cad.hydrants
        county = gis is not None and getattr(gis, "configured", True) and HYDRANTS in getattr(gis, "layers", {})
        if county and gis.status[HYDRANTS]["at"] is None:
            return {"loading": True}
        idx, assume = hyd.index(), hyd.assume()
        if not county and not idx["items"]:
            return None
        day = datetime.fromtimestamp(gis.status[HYDRANTS]["at"], timezone.utc).date().isoformat() if county else None
        with self._lock:
            had = self._hydrants
            if had is not None and had[0] is idx and had[1:3] == (assume, day):
                return had[3]
        rows = [hyd.shown(it, full=False) for it in idx["items"] if not it["removed"]]
        got = {"rows": rows, "date": day, "credit": gis_mod.ATTRIBUTION}
        with self._lock:
            self._hydrants = (idx, assume, day, got)
        return got

    def firehouses(self) -> list[dict]:
        return list(self._cad.firehouses or ())

    def homes(self) -> dict[str, list[int]]:
        """{firehouse name: the ids of the units whose home it is} (Settings > Units' station)."""
        out: dict[str, list[int]] = {}
        for u in self._cad.store.units():
            if u.get("station"):
                out.setdefault(u["station"], []).append(u["id"])
        return {name: sorted(ids) for name, ids in out.items()}

    # -- site information --------------------------------------------------------------------------------------------

    def _site_rows(self) -> list[dict]:
        """One small row for each active note, point and document: what decides who may see it, and where it is. Never
        its words. As current as the last write: what may be seen is judged from these at each ask."""
        cad = self._cad
        docs = cad.preplan_docs
        stored = docs.store is not None
        built = (cad.preplan.gen, cad.premise.gen, docs.gen, stored)
        with self._lock:
            if self._sites is not None and self._sites[0] == built:
                return self._sites[1]
        rows = []
        if stored:
            for r in docs.db.q("SELECT id, bldg_key, building_ref, lat, lon, admin_only, addr_label AS label FROM "
                               "preplan_docs WHERE active = 1"):
                rows.append(dict(r, of="document", rank=0))
        for r in cad.store.q("SELECT id, category, bldg_key, lat, lon, expires_at, label FROM premise_notes "
                             "WHERE active = 1"):
            rows.append(dict(r, of="note", rank=1, building_ref=None))
        for r in cad.store.q("SELECT id, kind, bldg_key, building_ref, link, lat, lon, addr_label AS label FROM "
                             "preplan_points WHERE active = 1"):
            rows.append(dict(r, of="point", rank=2 if r["link"] == "inside" else 3))
        with self._lock:
            self._sites = (built, rows)
        return rows

    # -- which outline, off the request threads ----------------------------------------------------------------------

    def _footprints(self, lat: float, lon: float, m: float = 100.0) -> dict[str, dict]:
        """{ref: geometry} of the outlines within about m metres (the county's, and ours over them), each under the
        name the map's outlines give it (Footprints.ref_of)."""
        gis = self._cad.gis
        if gis is None or BUILDINGS not in getattr(gis, "layers", {}):
            return {}
        dlat, dlon = m / 110_574.0, m / 80_000.0
        return {self._cad.footprints.ref_of(f): f["geometry"]
                for f in gis.features_in(BUILDINGS, (lon - dlon, lat - dlat, lon + dlon, lat + dlat)) if f.get("geometry")}

    def _named(self, ref: str, g: dict | None, lat: float, lon: float) -> tuple[str | None, dict | None]:
        """A ref as a row or an index writes it, as the map's outlines name that building. A county building with no
        object id is stored by its first corner, which two buildings may share: then the one the point is in, else
        none."""
        if not ref.startswith(f"{BUILDINGS}/@"):
            return ref, g or self._footprints(lat, lon).get(ref)
        if g:
            return self._cad.footprints.ref_of({"geometry": g}), g
        base = atbuilding._ref(ref)
        same = [(i, x) for i, x in self._footprints(lat, lon).items() if atbuilding._ref(i.partition("~")[0]) == base]
        if len(same) > 1:
            same = [(i, x) for i, x in same if contains(x, lat, lon)]
        return same[0] if len(same) == 1 else (None, None)

    def _outline(self, r: dict) -> tuple[str | None, dict | None]:
        """(ref, geometry) of the outline this row belongs to, as a call works it out (atbuilding.py); (None, None)
        when it can't be said."""
        cad = self._cad
        lat, lon = r["lat"], r["lon"]
        if lat is None:
            return None, None
        if r["building_ref"] and (ref := cad.own_buildings.ref_of(r)):
            return self._named(ref, None, lat, lon)
        grid = atbuilding._grid(cad)[1]
        if grid is not None:                        # not through outlines(): its cache is the calls'
            found = atbuilding._outline(cad, grid, r["bldg_key"], lat, lon, atbuilding.pin_alone(r["label"]))
            if found:
                return self._named(*next(iter(found.items())), lat, lon)
        return self._by_parcel(r["bldg_key"], lat, lon)

    def _by_parcel(self, bldg_key: str, lat: float, lon: float) -> tuple[str | None, dict | None]:
        """No address point for its number: the nearby outline on a parcel of this address. The parcels are asked
        first, so that only the buildings on such a lot are looked at."""
        cad, gis = self._cad, self._cad.gis
        if not bldg_key[:1].isdigit() or gis is None or not {BUILDINGS, PARCELS} <= set(getattr(gis, "layers", {})):
            return None, None
        dlat, dlon = 100.0 / 110_574.0, 100.0 / 80_000.0
        for lot in gis.features_in(PARCELS, (lon - dlon, lat - dlat, lon + dlon, lat + dlat)):
            props = lot.get("properties") or {}
            said = (str(props.get("PARCEL_ADDR") or "").strip(), str(props.get("MUNI_NAME") or "").strip())
            box = geometry_bbox(lot.get("geometry") or {})
            if not said[0] or box is None:
                continue
            if said not in self._keys:
                self._keys[said] = cad.premise._key_text(", ".join(x for x in said if x))
            key = self._keys[said]
            if not key.bldg_key or not cad.own_buildings.same(bldg_key, key.bldg_key):
                continue
            for f in gis.features_in(BUILDINGS, box):
                if not f.get("geometry"):
                    continue
                ref = cad.footprints.ref_of(f)
                on = cad.preplan._parcel_key({"ref": ref, "geometry": f["geometry"]})
                if on is not None and cad.own_buildings.same(bldg_key, on.bldg_key):
                    return ref, f["geometry"]
        return None, None

    def _place(self, r: dict) -> str | None:
        """The row's outline; and moves its point into that outline when it stands outside, so that what is opened at
        the point is this building and not the one next door. Raises when the outlines can't be read."""
        ref, g = self._outline(r)
        if g and not contains(g, r["lat"], r["lon"]):
            inside = samples(g)
            if inside:
                cy, cx = (sum(p[i] for p in inside) / len(inside) for i in (0, 1))
                r["lat"], r["lon"] = min(inside, key=lambda p: (p[0] - cy) ** 2 + (p[1] - cx) ** 2)
        return ref

    def _mark(self) -> tuple:
        """What the outlines are read from, cheaply: a change of it works every row out again, behind the last."""
        status = getattr(self._cad.gis, "status", None) or {}
        try:
            return (*(status.get(k, {}).get("rev") for k in (BUILDINGS, PARCELS)), self._cad.own_buildings.stamp(),
                    id(self._cad.footprints.gaz))
        except Exception as e:  # noqa: BLE001 - never the list
            atbuilding._fault(self._cad, e)
            return ("fault",)

    @staticmethod
    def _from(r: dict) -> tuple:
        """What of a row says where it is: a change of any of it makes the outline worked out before not its own."""
        return r["bldg_key"], r["building_ref"], r["lat"], r["lon"], r["label"]

    def _todo(self) -> tuple[list[dict], list[tuple], set]:
        """(the rows, those to work out now as (key, from, mark, row), every row's key)."""
        rows = self._site_rows()
        mark, todo, keys, now = self._mark(), [], set(), time.monotonic()
        for r in rows:
            key = (r["of"], r["id"])
            keys.add(key)
            had = self._placed.get(key)
            if had is None or had[0] != (self._from(r), mark) or had[4] is not None and now >= had[4]:
                todo.append((key, self._from(r), mark, r))
        return rows, todo, keys

    def edited(self) -> None:
        """A note, point or document was written (the services' _bump): place it now, so that the next ask has its
        building. Never costs the write."""
        if not self._asked:
            return
        try:
            with self._lock:
                self._start()
        except Exception as e:  # noqa: BLE001 - placed at the next ask instead
            atbuilding._fault(self._cad, e)

    def _start(self) -> None:
        """A pass on a thread that ends with it (self._lock held); one at a time."""
        if self._builder is not None:
            self._again = True
            return
        t = threading.Thread(target=self._build, name="map-sites", daemon=True)
        t.start()
        self._builder = t

    def _build(self) -> None:
        """One at a time, resting between rows so that the calls' reads of the store and the index go first."""
        try:
            while True:
                with self._lock:
                    self._again = False
                _rows, todo, keys = self._todo()
                for n, (key, said, mark, row) in enumerate(todo):
                    self._placed[key] = self._placing(key, said, mark, row)
                    if n % 5 == 4:
                        time.sleep(0.005)
                for key in [k for k in self._placed if k not in keys]:
                    del self._placed[key]
                self._ready = True
                with self._lock:
                    if not self._again:
                        self._builder = None
                        return
        except Exception as e:  # noqa: BLE001 - the next ask starts another
            atbuilding._fault(self._cad, e)
            with self._lock:
                self._builder = None
        finally:
            self._keys.clear()

    def _placing(self, key: tuple, said: tuple, mark: tuple, row: dict) -> tuple:
        at = dict(row)
        try:
            ref = self._place(at)
            return (said, mark), ref, at["lat"], at["lon"], None
        except Exception as e:  # noqa: BLE001 - which outline is extra: the site is still listed, and tried again
            atbuilding._fault(self._cad, e)
            had = self._placed.get(key)
            kept = had[1:4] if had is not None and had[0][0] == said else (None, row["lat"], row["lon"])
            return (said, mark), *kept, time.monotonic() + RETRY_S

    def wait(self, timeout: float = 30.0) -> None:
        t = self._builder
        if t is not None:
            t.join(timeout)

    def _known(self) -> list[dict] | None:
        """The current rows with the outline and point worked out for each. A row whose address, point or ref changed
        since has no building until its turn, at its own new point; a new one is left out until then. None: the first
        pass over the rows is not over."""
        self._asked = True
        rows, todo, _keys = self._todo()
        with self._lock:
            if todo:
                self._start()
            else:
                self._ready = True
            if not self._ready:
                return None
        out = []
        for r in rows:
            had = self._placed.get((r["of"], r["id"]))
            if had is None:
                continue
            if had[0][0] == self._from(r):
                out.append(dict(r, ref=had[1], lat=had[2], lon=had[3]))
            else:
                out.append(dict(r, ref=None, moved=True))
        return out

    def sites(self, may: str, now: float) -> list[dict] | None:
        """The buildings this person has something to read at: [{key, building, lat, lon}]. What their role may not see
        is not counted, by the services' own rules, so a building with only that is not listed. None: not worked out
        yet (never a part as if it were all)."""
        cad = self._cad
        known = self._known()
        if known is None:
            return None
        seen = []
        for r in known:
            if r["of"] == "document" and not cad.preplan_docs.may_see(r, may):
                continue
            if r["of"] == "note" and not (cad.premise.can_see(r, may)
                                          and (r["expires_at"] is None or r["expires_at"] > now)):
                continue
            if r["of"] == "point" and not cad.preplan.can_see(r, may):
                continue
            seen.append(r)
        refs = {r["bldg_key"]: r["ref"] for r in seen if r["ref"] and r["bldg_key"]}
        groups: dict[str, list] = {}
        for r in seen:
            ref = r["ref"] or (None if r.get("moved") else refs.get(r["bldg_key"]))
            if ref is None and not r["bldg_key"] and r["lat"] is None:
                continue
            key = ref or r["bldg_key"] or f"@{r['lat']:.4f},{r['lon']:.4f}"
            if r.get("moved"):                              # on its own: never under another row's building
                key = f"moved:{r['of']}:{r['id']}"
            groups.setdefault(key, []).append(dict(r, ref=ref, own=r["ref"]))
        out = []
        for key, rows in groups.items():
            placed = [r for r in rows if r["lat"] is not None and r["lon"] is not None]
            if not placed:                                  # nowhere to mark it
                continue
            # a row whose own outline is known comes first: its point is inside it
            at = min(placed, key=lambda r: (r["own"] is None, r["rank"], r["lat"], r["lon"]))
            out.append({"key": key, "building": at["ref"], "lat": at["lat"], "lon": at["lon"]})
        return out
