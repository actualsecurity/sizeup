"""What is around a call and changes rarely (#1215, #797): the nearest hydrants with estimated hose lays, the building's
county records, and the department's earlier calls there. The phone app's size-up reads it
(`GET /api/v1/incidents/{id}/size-up`: sizeup/api/v1/reads.py; the shape: api/openapi/v1/schemas/SizeUp.yaml). It writes
nothing.

A responder acts on these, so what is not known is never worded as a fact. Each part answers one of three ways:

    found     what there is; an empty list: looked, and there is none
    None      not known: no point on the call, no layer here, or a place the county's data does not cover
    raises    could not be read this time (a fault; Loading: a county layer not in yet): the reader says so and asks again

Cost (#446): the hydrants and the building read the county layers and the road graph, and a tone-out opens one call on every
phone at once. Both are worked out by one request at a time and kept (KEEP answers) until the call's point or street, a
layer, the department's hydrant edits or the road graph changes. The history has a cache of its own (history.building)."""
from __future__ import annotations

import math
import threading
from collections import OrderedDict
from datetime import datetime, timezone

from sizeup import hoselay
from sizeup.cad import preplan
from sizeup.cad.hydrants import DOWN, metres
from sizeup.cad.hydrants import LAYER as HYDRANTS
from sizeup.cad.routes import street_of
from sizeup.logerr import kind as errkind

NEAR_N, NEAR_M = 5, 300.0        # the hydrants listed as near at most, and how far (straight) any is looked for
COVERED_M = 1500.0               # "none within NEAR_M" is a fact only where the layer has a hydrant this near at all ...
TOWNS = "municipalities"         # ... and, where this layer is here, only inside the county
KEEP = 64
YEARS = (1600, 2200)             # a year built outside these is a blank in the roll


class Loading(Exception):
    """A county layer this part reads has not been read yet (the hub just started): never "none"."""


def _loaded(gis, key: str) -> bool:
    """Is this layer here to be asked? False: there is no such layer. Loading: there is, and it is not in yet."""
    if gis is None or not getattr(gis, "configured", True) or key not in getattr(gis, "layers", {}):
        return False
    if gis.status[key]["at"] is None:
        raise Loading
    return True


class Surroundings:
    """One per Cad (sizeup/cad/service.py). Each part takes an incident's row."""

    def __init__(self, cad):
        self._cad = cad
        self._lock = threading.Lock()
        self._kept: OrderedDict = OrderedDict()

    def _keep(self, key: tuple, build):
        """build()'s answer for this key, worked out by one request at a time; a fault is never kept."""
        with self._lock:
            if key in self._kept:
                self._kept.move_to_end(key)
                return self._kept[key]
            value = self._kept[key] = build()
            while len(self._kept) > KEEP:
                self._kept.popitem(last=False)
            return value

    # -- water ------------------------------------------------------------------------------------------------------

    def hydrants(self, inc: dict) -> dict | None:
        lat, lon, gis, hyd = inc.get("lat"), inc.get("lon"), self._cad.gis, self._cad.hydrants
        if lat is None or lon is None or not _loaded(gis, HYDRANTS):
            return None
        routes = self._cad.routes
        graph = routes.graph() if routes is not None else None
        street = street_of((inc.get("place_address") or inc.get("address") or "").split("@")[0])
        towns = gis.status[TOWNS]["rev"] if TOWNS in gis.layers else None
        key = ("water", lat, lon, street, gis.status[HYDRANTS]["rev"], hyd.gen, hyd.assume(), towns,
               None if graph is None else (graph.m, graph.meta.get("at")))
        return self._keep(key, lambda: self._water(lat, lon, street, graph))

    def _water(self, lat: float, lon: float, street: str, graph) -> dict | None:
        found = self._cad.hydrants.near(lat, lon, n=1000, within=NEAR_M)
        if not found and not self._covered(lat, lon):
            return None
        try:
            lays = hoselay.lays(graph, (lon, lat), [(h["key"], h["lon"], h["lat"]) for h in found], street)
        except Exception as e:  # noqa: BLE001 - where the hydrants are matters more than the lays: straight lines then
            self._cad.log(f"CAD: hose lays: {errkind(e)}")
            lays = {}
        rows = []
        for h in found:
            straight, lay = metres(lat, lon, h["lat"], h["lon"]), lays.get(h["key"])
            rows.append((lay.length_m if lay else straight, h["key"], {
                **h, "lay": {"length_ft": lay.length_ft, "path": lay.path} if lay else None,
                "straight_ft": math.ceil(straight * hoselay.FT_PER_M)}))
        rows = [r for _, _, r in sorted(rows, key=lambda x: x[:2])]
        return {"near": rows[:NEAR_N], "out_of_service": [r for r in rows if r["status"] in DOWN]}

    def _covered(self, lat: float, lon: float) -> bool:
        """Would a hydrant here be in our data? Not over the state line, nor in a town the county has none for."""
        gis = self._cad.gis
        if TOWNS in gis.layers and (not _loaded(gis, TOWNS) or gis.feature_at(TOWNS, lat, lon) is None):
            return False
        return bool(self._cad.hydrants.near(lat, lon, n=1, within=COVERED_M))

    # -- the building -----------------------------------------------------------------------------------------------

    def building(self, inc: dict) -> dict | None:
        lat, lon, gis = inc.get("lat"), inc.get("lon"), self._cad.gis
        if lat is None or lon is None or not _loaded(gis, preplan.LAYER):
            return None
        roll = _loaded(gis, preplan.PARCELS)
        key = ("building", lat, lon, gis.status[preplan.LAYER]["rev"], gis.status[preplan.PARCELS]["rev"] if roll else None)
        return self._keep(key, lambda: self._records(gis, lat, lon, roll))

    @staticmethod
    def _records(gis, lat: float, lon: float, roll: bool) -> dict | None:
        fp = preplan.footprint(gis, lat, lon)
        if fp is None:
            return None
        measured = fp["properties"]
        height = _number(measured.get("ACTUAL_HEIGHT"))
        lots = preplan.parcels_of(gis, fp["geometry"]) if roll else []
        lot = lots[0] if lots else {}
        year, area = _number(lot.get("YR_BLT")), _number(lot.get("SQFT_LIVING"))
        # named one by one: the roll's owner fields are never read here
        return {"at_point": fp["how"] == "inside", "height_ft": height,
                "height_as_of": (_day(measured.get("PHOTO_DATE")) or gis.layers[preplan.LAYER].asof) if height else "",
                "year_built": int(year) if year and YEARS[0] <= year <= YEARS[1] else None,
                "living_area_sqft": round(area) if area and len(lots) == 1 else None,     # (condos: one unit's, not the building's)
                "style": _text(lot.get("BLDG_STYLE_DESC")), "use_code": _text(lot.get("PROP_CLASS")),
                "heat": _text(lot.get("HEAT_TYPE_DESC")), "fuel": _text(lot.get("FUEL_TYPE_DESC")),
                "record_as_of": gis.layers[preplan.PARCELS].asof if lot else ""}

    # -- earlier calls ----------------------------------------------------------------------------------------------

    def history(self, inc: dict) -> dict | None:
        """AddressHistory.past: {total, recent, year, false_alarms}."""
        return self._cad.addrs.past(inc)


def _number(v) -> float | None:
    """A county number, or None for its blanks (0, "", null, text)."""
    try:
        n = float(v)
    except (TypeError, ValueError):
        return None
    return n if math.isfinite(n) and n > 0 else None


def _text(v) -> str:
    s = " ".join(str(v if v is not None else "").split())
    return "" if s in ("0", "None") else s


def _day(ms) -> str:
    """An ArcGIS date (ms since 1970, UTC) as its day; "" when it is none."""
    n = _number(ms)
    try:
        return datetime.fromtimestamp(n / 1000, timezone.utc).strftime("%Y-%m-%d") if n else ""
    except (OverflowError, OSError, ValueError):
        return ""
