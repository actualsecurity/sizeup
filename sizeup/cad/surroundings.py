"""What is around a call and changes rarely (#1215, #797): the nearest hydrants with estimated hose lays, the building's
county records, and the department's earlier calls there. The phone app's size-up reads it
(`GET /api/v1/incidents/{id}/size-up`: sizeup/api/v1/reads.py; the shape: api/openapi/v1/schemas/SizeUp.yaml). It writes
nothing.

A responder acts on these, so what is not known is never worded as a fact. Each part answers one of three ways:

    found     what there is; an empty list: looked, and there is none
    None      not known: no point on the call, no layer here, or a place the county's data does not cover
    raises    could not be read this time (a fault; Loading: a county layer not in yet): the reader says so and asks again

Cost (#446): the hydrants and the building read the county layers and the road graph, and a tone-out opens one call on every
phone at once. Each is worked out by one request while the others asking for the same wait for it (WAIT_S at most, then Busy:
request threads never pile up behind a read that hangs), and kept (KEEP answers) until the call's point or street, a layer,
the department's hydrant edits or the road graph changes. The history has a cache of its own (history.building)."""
from __future__ import annotations

import math
import re
import threading
import time
from collections import OrderedDict
from datetime import datetime, timezone
from types import SimpleNamespace

from sizeup import hoselay
from sizeup.cad import preplan
from sizeup.cad.hydrants import DOWN, metres
from sizeup.cad.hydrants import LAYER as HYDRANTS
from sizeup.cad.ownbuildings import own_id
from sizeup.cad.routes import street_of
from sizeup.gis import contains
from sizeup.logerr import kind as errkind

NEAR_N, NEAR_M = 5, 300.0        # the hydrants listed as near at most, and how far (straight) any is looked for
COVERED_M = 1500.0               # "none within NEAR_M" is a fact only where the layer has one this near in the same town
COVERED_N = 200                  # (of the nearest; none of them in the call's town: not known, the safe side)
TOWNS = "municipalities"
KEEP = 64
WAIT_S = 3.0                     # a request waits this long at most for another's answer to the same question
ONE_UNIT = re.compile(r"#|\b(?:UNIT|APT)\b", re.I)          # a lot's address that is one unit's: "100 EXAMPLE AVE UNIT 3"
YEARS = (1600, 2200)             # a year built outside these is a blank in the roll


class Loading(Exception):
    """A county layer this part reads has not been read yet (the hub just started): never "none"."""


class Busy(Exception):
    """Another request has been working this answer out for WAIT_S, or failed at it: ask again."""


class _Pending:
    """An answer being worked out by one request; `value` once `done` is set, none when that failed."""

    def __init__(self):
        self.done, self.since, self.ok, self.value = threading.Event(), time.monotonic(), False, None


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
        self._pending: dict[tuple, _Pending] = {}

    def _keep(self, key: tuple, build):
        """The kept answer for this key, else build()'s, (answer, keep it?), worked out by one request at a time per key. The
        lock is only ever held for a look: what is kept waits on nothing. A build that raises is not kept, and lets the
        ones waiting for it go (Busy)."""
        with self._lock:
            if key in self._kept:
                self._kept.move_to_end(key)
                return self._kept[key]
            p, mine = self._pending.get(key), False
            if p is None:
                p, mine = self._pending.setdefault(key, _Pending()), True
        if not mine:
            if not p.done.wait(max(0.0, p.since + WAIT_S - time.monotonic())) or not p.ok:
                raise Busy
            return p.value
        try:
            p.value, keep = build()
            p.ok = True
            if keep:
                with self._lock:
                    self._kept[key] = p.value
                    while len(self._kept) > KEEP:
                        self._kept.popitem(last=False)
            return p.value
        finally:
            with self._lock:
                self._pending.pop(key, None)
            p.done.set()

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

    def _water(self, lat: float, lon: float, street: str, graph) -> tuple[dict | None, bool]:
        """(the hydrants, worth keeping). In order of hose: by lay, then those no lay is known for, by straight line."""
        found = self._cad.hydrants.near(lat, lon, n=1000, within=NEAR_M)
        if not found and not self._covered(lat, lon):
            return None, True
        keep = True
        try:
            lays = hoselay.lays(graph, (lon, lat), [(h["key"], h["lon"], h["lat"]) for h in found], street)
        except Exception as e:  # noqa: BLE001 - where the hydrants are matters more than the lays: straight lines, this time
            self._cad.log(f"CAD: hose lays: {errkind(e)}")
            lays, keep = {}, False
        rows = []
        for h in found:
            straight, lay = metres(lat, lon, h["lat"], h["lon"]), lays.get(h["key"])
            rows.append((lay is None, lay.length_m if lay else straight, h["key"], {
                **h, "lay": {"length_ft": lay.length_ft, "path": lay.path} if lay else None,
                "straight_ft": math.ceil(straight * hoselay.FT_PER_M)}))
        rows = [r[3] for r in sorted(rows, key=lambda x: x[:3])]
        return {"near": rows[:NEAR_N], "out_of_service": [r for r in rows if r["status"] in DOWN]}, keep

    def _covered(self, lat: float, lon: float) -> bool:
        """Would a hydrant here be in our data? Only where the layer has one within COVERED_M in the call's own town: some
        towns are not in it at all, whatever stands across the line. Which town is not known, nor is this."""
        gis = self._cad.gis
        if not _loaded(gis, TOWNS):
            return False
        town = self._towns_at(lat, lon)
        return bool(town) and any(self._towns_at(h["lat"], h["lon"]) == town
                                  for h in self._cad.hydrants.near(lat, lon, n=COVERED_N, within=COVERED_M))

    def _towns_at(self, lat: float, lon: float) -> frozenset:
        """The municipalities a point is in: a village and the township around it are both here, and may share a name, so
        each is its own feature, not its name."""
        return frozenset((f.get("id"), (f.get("properties") or {}).get("NAME")) for f in
                         self._cad.gis.features_in(TOWNS, (lon, lat, lon, lat)) if contains(f.get("geometry") or {}, lat, lon))

    # -- the building -----------------------------------------------------------------------------------------------

    def building(self, inc: dict) -> dict | None:
        """The county's records of the building at the map point, with the department's own (OwnBuildings.facts: name,
        floors, notes, our height) over them. Ours stand alone where the county has nothing or is not loaded yet."""
        ours = self._ours(inc)
        try:
            county = self._county(inc)
        except Loading:
            if ours is None:
                raise
            county = None
        return county if ours is None else _with_ours(county, ours)

    def county_only(self, inc: dict) -> dict | None:
        """The county's record of the building, none of ours over it, for a page that shows ours apart (sitepage.py).
        None: it has none, or what is at the point is another building than ours. Never "nearest" for our own outline."""
        lat, lon, gis = inc.get("lat"), inc.get("lon"), self._cad.gis
        try:
            if lat is None or lon is None or not _loaded(gis, preplan.LAYER):
                return None
            roll = _loaded(gis, preplan.PARCELS)
        except Loading:
            return None
        theirs = SimpleNamespace(layers=gis.layers, features_in=getattr(gis, "county_in", gis.features_in))
        key = ("county", lat, lon, gis.status[preplan.LAYER]["rev"], gis.status[preplan.PARCELS]["rev"] if roll else None)
        county = self._keep(key, lambda: self._records(theirs, lat, lon, roll))
        if county is None:
            return None
        ours = self._ours(inc)
        if ours is None:                               # nothing recorded on ours: which outline the point is in
            at = preplan.footprint(gis, lat, lon)
            if at is None or at["how"] != "inside" or own_id(at["ref"]) is None:
                return county
            ours = {"ref": at["ref"], "outline": True, "inside": True}
        if county["ref"] in self._cad.own_buildings.bases(ours["ref"]):
            return dict(county, at_point=county["at_point"] or ours["inside"])
        return None if ours["outline"] or not county["at_point"] else county

    def _ours(self, inc: dict) -> dict | None:
        """Read on every ask, never kept with the county's part: an edit shows at once."""
        own, row = self._cad.own_buildings, inc
        # a call just made or moved: its key as it will be stored, as history() reads it; nothing is written
        if inc.get("id") is not None and self._cad.store.one("SELECT 1 FROM addr_queue WHERE id = ?", (inc["id"],)):
            row = {**inc, **self._cad.addrs._key_now(inc)}
        return own.facts({k: row.get(k) for k in ("bldg_key", "lat", "lon")})

    def _county(self, inc: dict) -> dict | None:
        lat, lon, gis = inc.get("lat"), inc.get("lon"), self._cad.gis
        if lat is None or lon is None or not _loaded(gis, preplan.LAYER):
            return None
        roll = _loaded(gis, preplan.PARCELS)
        key = ("building", lat, lon, gis.status[preplan.LAYER]["rev"], gis.status[preplan.PARCELS]["rev"] if roll else None,
               self._cad.own_buildings.stamp())
        return self._keep(key, lambda: self._records(gis, lat, lon, roll))

    @staticmethod
    def _records(gis, lat: float, lon: float, roll: bool) -> tuple[dict | None, bool]:
        """(the records, worth keeping). The roll's are those of the lot the call's point is in, when the building stands on
        it: one roof may cover a row of houses, each on its own lot, and a neighbour's record is worse than none."""
        fp = preplan.footprint(gis, lat, lon)
        if fp is None:
            return None, True
        inside, measured = fp["how"] == "inside", fp["properties"]
        height = _number(measured.get("ACTUAL_HEIGHT"))
        spots = [(lat, lon)] if inside else preplan.samples(fp["geometry"])
        lots = [f.get("properties") or {} for f in gis.features_in(preplan.PARCELS, (lon, lat, lon, lat))
                if contains(f.get("geometry") or {}, lat, lon)
                and any(contains(f["geometry"], y, x) for y, x in spots)] if roll else []

        def said(field: str, read):
            """What every lot under the point says (condos have several): where they differ, it is not known."""
            got = {read(pr.get(field)) for pr in lots}
            return got.pop() if len(got) == 1 else read(None)
        year, area = said("YR_BLT", _number), said("SQFT_LIVING", _number)
        one_unit = len(lots) > 1 or any(_text(pr.get("LOC_UNIT")) or ONE_UNIT.search(_text(pr.get("PARCEL_ADDR"))) for pr in lots)
        # named one by one: the roll's owner fields are never read here
        return {"ref": fp["ref"], "at_point": inside, "height_ft": height,
                "height_as_of": (_day(measured.get("PHOTO_DATE")) or gis.layers[preplan.LAYER].asof) if height else "",
                "year_built": int(year) if year and YEARS[0] <= year <= YEARS[1] else None,
                "living_area_sqft": round(area) if area and not one_unit else None,
                "style": said("BLDG_STYLE_DESC", _text), "use_code": said("PROP_CLASS", _text),
                "heat": said("HEAT_TYPE_DESC", _text), "fuel": said("FUEL_TYPE_DESC", _text),
                "record_as_of": gis.layers[preplan.PARCELS].asof if lots else ""}, True

    # -- earlier calls ----------------------------------------------------------------------------------------------

    def history(self, inc: dict) -> dict | None:
        """AddressHistory.past: {total, recent, year, false_alarms}. A row with no created_at is a place looked up with
        no call (sizeup/cad/lookup.py): every call there."""
        return self._cad.addrs.past(inc, before=inc.get("created_at") is not None)


# the county's part where it has nothing to say: every field not known
NO_COUNTY = {"at_point": False, "height_ft": None, "height_as_of": "", "year_built": None, "living_area_sqft": None,
             "style": "", "use_code": "", "heat": "", "fuel": "", "record_as_of": ""}


def _with_ours(county: dict | None, ours: dict) -> dict:
    """The county's part with our building's facts. The county's is left out when it is of another building than ours:
    one that is only the nearest, or one beside ours that the point landed in (our outline says which is ours)."""
    if county is not None and county["ref"] != ours["ref"] and (ours["outline"] or not county["at_point"]):
        county = None
    out = dict(county or NO_COUNTY, name=ours["name"], floors=ours["floors"], notes=ours["notes"])
    if county is None:
        out["at_point"] = ours["inside"]
    if ours["height_ft"] is not None:
        out.update(height_ft=ours["height_ft"], height_as_of=_day(ours["height_at"] * 1000))
    return out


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
