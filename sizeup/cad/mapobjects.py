"""What is on the app's map with no call open (#1709): road closures, the notices up now, hydrants, firehouses and which
buildings have site information. The app's API shapes and sends it (sizeup/api/v1/mapobjects.py).

It reads only what the hub already has: nothing here fetches, or asks a provider to start reading (RoadProjects.ask), and
nothing is written. Each thing is read the way a call reads it (around.py, notices.py, hydrants.py, atbuilding.py and the
services' own `can_see`), so that it says the same on a call and on the map. What is not known is None, never an empty
list. Hydrants and the site rows are built once for each change of their data."""
from __future__ import annotations

import threading
from datetime import datetime, timezone

from sizeup import gis as gis_mod
from sizeup import roadprojects as rp
from sizeup.gis import contains
from sizeup.cad import atbuilding
from sizeup.cad.hydrants import LAYER as HYDRANTS
from sizeup.cad.footprints import Footprints
from sizeup.cad.lookup import in_area
from sizeup.cad.preplan import LAYER as BUILDINGS
from sizeup.cad.preplan import samples


class MapObjects:
    def __init__(self, cad):
        self._cad = cad
        self._lock = threading.Lock()
        self._hydrants: tuple | None = None        # (the merge it was built from, assume, the day, the answer)
        self._sites: tuple | None = None           # (what they were built from, the rows)

    # -- the roads --------------------------------------------------------------------------------------------------

    def closures(self, now: float) -> dict:
        """{records, sources, not_dated, local_checked} of the road items in effect now, as a call's `around.roads`
        picks them (around.py in_force; shoulder work left out, as there). records is None when no road source has been
        read lately (not known, never "none")."""
        around = self._cad.around
        fresh, records = around.in_force(now)
        sources = around.road_sources(fresh)
        if not fresh:
            return {"records": None, "sources": sources, "not_dated": None, "local_checked": False}
        out = []
        for r in records:
            g = r.get("geometry")
            if r.get("closure") == "shoulder" or g and not any(in_area(y, x) for line in rp._lines(g) for x, y in line):
                continue
            win = rp.in_effect(r, now, now) or [r.get("start"), r.get("end")]
            if win[1] is not None and win[1] <= now:
                continue
            out.append((r, win, rp.note_line(r, win, now)))
        return {"records": out, "sources": sources, "not_dated": around.not_dated(fresh),
                "local_checked": around.local_source() in fresh}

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
        its words. {ref}: the outline it belongs to, as a call works that out (atbuilding.py)."""
        cad = self._cad
        docs = cad.preplan_docs
        stored = docs.store is not None
        built = (cad.preplan.gen, cad.premise.gen, docs.gen, stored, atbuilding.mark(cad))
        with self._lock:
            if self._sites is not None and self._sites[0] == built:
                return self._sites[1]
        rows = []
        if stored:
            for r in docs.db.q("SELECT bldg_key, building_ref, lat, lon, admin_only, addr_label AS label FROM "
                               "preplan_docs WHERE active = 1"):
                rows.append(dict(r, of="document", rank=0))
        for r in cad.store.q("SELECT category, bldg_key, lat, lon, expires_at, label FROM premise_notes WHERE active = 1"):
            rows.append(dict(r, of="note", rank=1, building_ref=None))
        for r in cad.store.q("SELECT kind, bldg_key, building_ref, link, lat, lon, addr_label AS label FROM "
                             "preplan_points WHERE active = 1"):
            rows.append(dict(r, of="point", rank=2 if r["link"] == "inside" else 3))
        for r in rows:
            r["ref"] = self._place(r)
        with self._lock:
            self._sites = (built, rows)
        return rows

    def _footprints(self, lat: float, lon: float, m: float = 100.0) -> dict[str, dict]:
        """{ref: geometry} of the outlines within about m metres (the county's, and ours over them), each under the
        name the map's outlines give it (Footprints.ref_of)."""
        gis = self._cad.gis
        if gis is None or BUILDINGS not in getattr(gis, "layers", {}):
            return {}
        dlat, dlon = m / 110_574.0, m / 80_000.0
        return {Footprints.ref_of(f): f["geometry"]
                for f in gis.features_in(BUILDINGS, (lon - dlon, lat - dlat, lon + dlon, lat + dlat)) if f.get("geometry")}

    def _named(self, ref: str, g: dict | None, lat: float, lon: float) -> tuple[str | None, dict | None]:
        """A ref as a row or an index writes it, as the map's outlines name that building: a county building with no
        object id is stored by its first corner, and listed with its corner count after that."""
        if not ref.startswith(f"{BUILDINGS}/@"):
            return ref, g or self._footprints(lat, lon).get(ref)
        if g:
            return Footprints.ref_of({"geometry": g}), g
        same = [(full, x) for full, x in self._footprints(lat, lon).items() if atbuilding._ref(full) == atbuilding._ref(ref)]
        return next((x for x in same if contains(x[1], lat, lon)), same[0] if same else (None, None))

    def _outline(self, r: dict) -> tuple[str | None, dict | None]:
        """(ref, geometry) of the outline this row belongs to; (None, None) when it can't be said."""
        cad = self._cad
        lat, lon = r["lat"], r["lon"]
        if lat is None:
            return None, None
        if r["building_ref"] and (ref := cad.own_buildings.ref_of(r)):
            return self._named(ref, None, lat, lon)
        found = atbuilding.outlines(cad, r["bldg_key"], lat, lon, atbuilding.pin_alone(r["label"]))
        if found:
            return self._named(*next(iter(found.items())), lat, lon)
        if not r["bldg_key"][:1].isdigit():
            return None, None
        # no address point for its number: the nearby outline that is keyed as this address (its parcel)
        for ref, g in self._footprints(lat, lon).items():
            key = cad.preplan._parcel_key({"ref": ref, "geometry": g})
            if key is not None and cad.own_buildings.same(r["bldg_key"], key.bldg_key):
                return ref, g
        return None, None

    def _place(self, r: dict) -> str | None:
        """The row's outline; and moves its point into that outline when it stands outside, so that what is opened at
        the point is this building and not the one next door."""
        try:
            ref, g = self._outline(r)
            if g and not contains(g, r["lat"], r["lon"]):
                inside = samples(g)
                if inside:
                    cy, cx = (sum(p[i] for p in inside) / len(inside) for i in (0, 1))
                    r["lat"], r["lon"] = min(inside, key=lambda p: (p[0] - cy) ** 2 + (p[1] - cx) ** 2)
            return ref
        except Exception as e:  # noqa: BLE001 - which outline is extra: the site is still listed
            atbuilding._fault(self._cad, e)
            return None

    def sites(self, may: str, now: float) -> list[dict]:
        """The buildings this person has something to read at: [{key, building, lat, lon}]. What their role may not see
        is not counted, by the services' own rules, so a building with only that is not listed."""
        cad = self._cad
        seen = []
        for r in self._site_rows():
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
            ref = r["ref"] or refs.get(r["bldg_key"])
            if ref is None and not r["bldg_key"] and r["lat"] is None:
                continue
            key = ref or r["bldg_key"] or f"@{r['lat']:.4f},{r['lon']:.4f}"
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
