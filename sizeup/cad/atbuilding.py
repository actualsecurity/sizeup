"""Everything at a building: the one rule for what a call, a look-up or a typed address shows of the pre-plan points,
site documents and address notes there. preplan.py, preplan_docs.py, premise.py and their ?where= lists read it.

A row is at the place when its building key is the place's (addrkey.building_rows, one of our own buildings' addresses,
or it stands in one that has this address), or when it belongs to the outline the place is in, whatever address it was
filed under. One outline may have several addresses, and one roof a row of separate shops: a row of another address is
shown with that address (`at_address`), after the place's own, and is never counted as critical for it.

The outline is one only (outlines()): the one the address's own number has a point in, or that one of ours lists; for a
place with no number, the one the map point is in. Never the nearest one. With no footprints loaded: by key, as before. In memory: the footprints'
grid, the gazetteer's points and two indexed reads; nothing on the network."""
from __future__ import annotations

import re

from sizeup.cad import addrkey
from sizeup.cad.footprints import LAYER, Loc, house_numbers
from sizeup.cad.preplan import NEAR_M, cells
from sizeup.gis import contains, geometry_bbox
from sizeup.logerr import kind as errkind

LABEL = {"premise_notes": "label", "preplan_points": "addr_label", "preplan_docs": "addr_label"}
UNNAMED = "another address"
_KEEP = 512


def _grid(cad) -> tuple[object, object]:
    """(the rev of the county footprints in use, their grid); (None, None) while none are loaded."""
    gis = getattr(cad, "gis", None)
    if gis is None or LAYER not in getattr(gis, "layers", {}) or gis.status[LAYER]["at"] is None:
        return None, None
    return cad.footprints._grid(LAYER)


def _fault(cad, e: Exception) -> None:
    """The outlines can't be read: said once; every answer is then by key, never missing the address's own."""
    if not getattr(cad, "_outline_fault", False):
        cad._outline_fault = True
        cad.log(f"CAD outlines: {errkind(e)}")


def mark(cad) -> tuple:
    """What an answer depends on besides the rows: for the callers' caches and ETags. Never raises."""
    try:
        return _grid(cad)[0], cad.own_buildings.stamp(), id(cad.footprints.gaz)
    except Exception as e:  # noqa: BLE001 - never the rows
        _fault(cad, e)
        return ("fault",)


def outlines(cad, bldg_key: str, lat, lon, alone: bool = True) -> dict[str, dict]:
    """{the building's ref, as a point or document names it: its geometry} of the one outline the place is in; {} when it
    can't be said which.

    An address with a house number: the outline an address point of that very number is in, or one of ours that lists
    it, never the map point alone. A range: every number of it that has a point is in that one. No number: the outline
    the map point is in, when `alone` (pin_alone()) allows it. More than one left, or two of ours listing the address (they join nothing): none."""
    rev, grid = _grid(cad)
    if grid is None:
        return {}
    at = (rev, cad.own_buildings.stamp(), id(cad.footprints.gaz), bldg_key, lat, lon, alone)
    kept = cad.__dict__.setdefault("_outlines", {})
    got = kept.get(at)
    if got is None:
        got = _outline(cad, grid, bldg_key, lat, lon, alone)
        if len(kept) >= _KEEP:
            kept.clear()
        kept[at] = got
    return got


def _outline(cad, grid, bldg_key: str, lat, lon, alone: bool) -> dict[str, dict]:
    over = cad.own_buildings.overlay(grid)

    def under(y: float, x: float) -> dict:
        inside = [f for f in over.query((x, y, x, y)) if contains(f.geometry, y, x)]
        ours = [f for f in inside if f.ref.startswith(f"{LAYER}/own-")]        # (ours over the county's)
        return {_ref(f.ref): f.geometry for f in ours or inside}

    pin = (lat, lon) if lat is not None and lon is not None else None
    number, street, town, _b = addrkey.bldg_parts("" if bldg_key.startswith("@") else bldg_key)
    if not number[:1].isdigit():
        got = under(*pin) if pin and alone else {}
        return got if len(got) == 1 else {}
    listing = [r for r in cad.own_buildings._records_at(bldg_key) if r["state"] in ("live", "provisional")]
    if len(listing) > 1:
        return {}
    got = {f"{LAYER}/own-{r['id']}": r["geometry"] for r in listing if r["state"] == "live" and r["geometry"]}
    numbers = []                                   # per number with an address point: what its points are in
    for num, suf in house_numbers(number):
        loc = Loc(number=f"{num}{suf}", street=street, town=town, pin=pin)
        points = [p for p in cad.footprints._points(loc, [(num, suf)]) if (p.num, p.suf) == (num, suf)]
        if points:
            numbers.append({ref: g for p in points for ref, g in under(p.lat, p.lon).items()})
    if got:                  # one of ours lists the address: a point of it that is in no outline says nothing (#1493)
        numbers = [found for found in numbers if found]
    for found in numbers:
        got.update(found)
    if len(got) != 1 or any(next(iter(got)) not in found for found in numbers):
        return {}
    return got


def pin_alone(*addresses) -> bool:
    """May the map point alone say which building, for a place with no building key? Not when its address has a house
    number: that number has to say it, and here it didn't (not keyed yet, or the map has no point for it)."""
    return not any(re.match(r"\s*\d", a or "") for a in addresses)


def _ref(ref: str) -> str:
    """The index's name for a footprint with no id ends in its corner count, which rows don't carry."""
    return ref.rsplit("/", 1)[0] if ref.count("/") > 1 else ref


def _within(cad, table: str, found: dict[str, dict], active: bool) -> list[dict]:
    """The rows belonging to these outlines: standing in one, or filed to it from just outside (an FDC on the sidewalk)."""
    out = {}
    for ref, g in found.items():
        w, s, e, n = geometry_bbox(g)
        dlat = NEAR_M / 110_574.0
        dlon = dlat * 1.5
        w, s, e, n = w - dlon, s - dlat, e + dlon, n + dlat
        live = "active = 1 AND " if active else ""
        if table == "premise_notes":
            rows = cad.store.q(f"SELECT * FROM premise_notes WHERE {live}lat IS NOT NULL AND lat BETWEEN ? AND ? "
                               "AND lon BETWEEN ? AND ?", (s, n, w, e))
        else:
            cs = sorted(set(cells(w, s, e, n)))
            rows = []
            for k in range(0, len(cs), 500):
                part = cs[k:k + 500]
                rows += cad.store.q(f"SELECT * FROM {table} WHERE {live}cell IN ({','.join('?' * len(part))})", part)
        for r in rows:
            if r["lat"] is None:
                continue
            if contains(g, r["lat"], r["lon"]) or (table != "premise_notes" and r["link"] in ("inside", "nearest")
                                                   and cad.own_buildings.ref_of(r) == ref):
                out[r["id"]] = dict(r)
    return list(out.values())


def at_building(cad, table: str, bldg_key: str, lat=None, lon=None, active: bool = True,
                alone: bool = True) -> list[dict]:
    """The rows of `table` (premise_notes | preplan_points | preplan_docs) at the place with this building key and point.
    Every row has `nearby`; one of another address has `at_address` (its own, as filed) and nearby True; one here only by
    standing in the building has `here`. active: False reads deleted and expired rows too (?all=1)."""
    rows = addrkey.building_rows(cad.store.q, table, bldg_key, active, cad.own_buildings.keys(bldg_key))
    rows = [dict(r) for r in rows]
    have = {r["id"] for r in rows}
    if table != "premise_notes":
        for r in cad.own_buildings.standing(table, bldg_key):
            if r["id"] not in have:
                have.add(r["id"])
                rows.append(dict(r, here=True))
    for r in rows:
        r["nearby"] = False
    try:                                         # a fault in the outlines never costs the address's own rows
        there = _within(cad, table, outlines(cad, bldg_key, lat, lon, alone), active)
    except Exception as e:  # noqa: BLE001
        _fault(cad, e)
        there = []
    for r in there:
        if r["id"] in have:
            continue
        if not bldg_key and lat is not None and r["lat"] is not None \
                and addrkey.meters(lat, lon, r["lat"], r["lon"]) <= addrkey.GROUP_M:
            continue                             # (a place with no key: the caller's 20 m match, as before)
        key = r["bldg_key"]
        if key and not key.startswith("@") and not cad.own_buildings.same(bldg_key, key):
            r.update(at_address=r[LABEL[table]] or UNNAMED, nearby=True)
        else:
            r.update(here=True, nearby=False)
        rows.append(r)
    return rows
