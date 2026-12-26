"""The building at a place, and its outline, as the app's site information reads them (#1327): the one place it reads
an outline from, so that buildings of our own (#1181) can be added here with no change to the API."""
from __future__ import annotations


def find(cad, lat: float, lon: float, row: dict | None = None) -> dict:
    """{match, outline, ref, bldg_key, addr_key, label} of the building at a spot, or of an address (row: a looked-up
    place as cad.lookup.subject gives it, with a building key). match: address (the address's outline, as
    footprints.py resolves it) | inside | nearest (the spot is in no outline; this is the closest one in reach) | none.
    outline: a GeoJSON geometry, else None; ref: the county's id of the (first) outline, else None."""
    if row is not None:
        got = cad.footprints.for_incident(row)
        fps = got["footprints"] if got else []
        return {"match": "address" if fps else "none", "outline": _one([f["geometry"] for f in fps]),
                "ref": fps[0]["ref"] if fps else None, "bldg_key": row["bldg_key"], "addr_key": row["addr_key"],
                "label": row["addr_label"]}
    a = cad.preplan.associate(lat, lon, None)
    ref = a["building_ref"]
    match = "none" if not ref else "inside" if a["dist_m"] == 0 else "nearest"
    got = {"match": match, "outline": a["geometry"], "ref": ref, "bldg_key": a["bldg_key"], "addr_key": a["addr_key"],
           "label": a["addr_label"]}
    # one of ours is called by its own address (what is filed and read there keeps the county's key: nothing is lost)
    if ours := cad.own_buildings.address_of(ref):
        got["label"] = ours["label"]
    # in no outline: one of ours that has none to show (retired: it stood here; provisional: not drawn yet) is still the
    # building, so what is kept there is read and added to, never the neighbour's
    r = cad.own_buildings.unmapped(lat, lon)
    if r is not None and (match == "none" or (r["state"] == "retired" and ref == f"buildings/own-{r['id']}")):
        at = r["addresses"][0] if r["addresses"] else {
            "bldg_key": a["bldg_key"], "addr_key": a["addr_key"], "label": a["addr_label"] or r["name"]}
        return {"match": "none", "outline": None, "ref": None, "bldg_key": at["bldg_key"], "addr_key": at["addr_key"],
                "label": at["label"]}
    return got


def _one(geometries: list[dict]) -> dict | None:
    """One geometry of them: itself, or a MultiPolygon of all their polygons."""
    if len(geometries) < 2:
        return geometries[0] if geometries else None
    polygons: list = []
    for g in geometries:
        polygons += g["coordinates"] if g["type"] == "MultiPolygon" else [g["coordinates"]]
    return {"type": "MultiPolygon", "coordinates": polygons}
