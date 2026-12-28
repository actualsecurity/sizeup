"""Everything at a building: the one rule for what a call, a look-up or a typed address shows of the pre-plan points,
site documents and address notes there. preplan.py, preplan_docs.py, premise.py and their ?where= lists read it.

A row is at the place when its building key is the place's (addrkey.building_rows, one of our own buildings' addresses,
or it stands in one that has this address), or when it belongs to the outline the place is in, whatever address it was
filed under. One outline may have several addresses, and one roof a row of separate shops: a row of another address is
shown with that address (`at_address`), after the place's own, and is never counted as critical for it.

The outline is the one the point is truly in, and the one the address resolves to (its own address points: footprints.py;
one of ours that lists it). Never the nearest one. With no footprints loaded: by key, as before. In memory: the footprints'
grid, the gazetteer's points and two indexed reads; nothing on the network."""
from __future__ import annotations

from sizeup.cad import addrkey
from sizeup.cad.footprints import LAYER, Loc, house_numbers
from sizeup.cad.preplan import NEAR_M, cells
from sizeup.gis import contains, geometry_bbox

LABEL = {"premise_notes": "label", "preplan_points": "addr_label", "preplan_docs": "addr_label"}
UNNAMED = "another address"
_KEEP = 512


def _grid(cad) -> tuple[object, object]:
    """(the rev of the county footprints in use, their grid); (None, None) while none are loaded."""
    gis = getattr(cad, "gis", None)
    if gis is None or LAYER not in getattr(gis, "layers", {}) or gis.status[LAYER]["at"] is None:
        return None, None
    return cad.footprints._grid(LAYER)


def mark(cad) -> tuple:
    """What an answer depends on besides the rows: for the callers' caches and ETags."""
    return _grid(cad)[0], cad.own_buildings.stamp(), id(cad.footprints.gaz)


def outlines(cad, bldg_key: str, lat, lon) -> dict[str, dict]:
    """{the building's ref, as a point or document names it: its geometry} of the outlines the place is in."""
    rev, grid = _grid(cad)
    if grid is None:
        return {}
    at = (rev, cad.own_buildings.stamp(), id(cad.footprints.gaz), bldg_key, lat, lon)
    kept = cad.__dict__.setdefault("_outlines", {})
    got = kept.get(at)
    if got is not None:
        return got
    pin = (lat, lon) if lat is not None and lon is not None else None
    spots = [pin] if pin else []
    if bldg_key and not bldg_key.startswith("@"):
        number, street, town, _b = addrkey.bldg_parts(bldg_key)
        nums = house_numbers(number)
        if nums:
            spots += [(p.lat, p.lon) for p in cad.footprints._points(Loc(number=number, street=street, town=town, pin=pin), nums)]
    over = cad.own_buildings.overlay(grid)
    got = {}
    for y, x in spots:
        inside = [f for f in over.query((x, y, x, y)) if contains(f.geometry, y, x)]
        for f in [f for f in inside if f.ref.startswith(f"{LAYER}/own-")] or inside:     # (ours over the county's)
            got[_ref(f.ref)] = f.geometry
    for r in cad.own_buildings._records_at(bldg_key):                            # one of ours that lists the address
        if r["state"] == "live" and r["geometry"]:
            got[f"{LAYER}/own-{r['id']}"] = r["geometry"]
    if len(kept) >= _KEEP:
        kept.clear()
    kept[at] = got
    return got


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


def at_building(cad, table: str, bldg_key: str, lat=None, lon=None, active: bool = True) -> list[dict]:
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
    for r in _within(cad, table, outlines(cad, bldg_key, lat, lon), active):
        if r["id"] in have:
            continue
        key = r["bldg_key"]
        if key and not key.startswith("@") and not cad.own_buildings.same(bldg_key, key):
            r.update(at_address=r[LABEL[table]] or UNNAMED, nearby=True)
        else:
            r.update(here=True, nearby=False)
        rows.append(r)
    return rows
