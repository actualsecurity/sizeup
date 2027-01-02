"""/api/v1/map/layers (sizeup-ios#158, docs/mobile-api.md section 5.8): county layers of the web map for the app's, each
whole: no box is sent, so the hub learns nothing of where a phone looks and the app can keep its copy. The `map_layers`
feature, every signed-in person. From what sizeup/gis.py already holds: nothing is fetched, and the web's own layers
are not touched.

Only the fields named here are read, whatever else the county's record has or a config adds. No owner or operator."""
from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass

from sizeup import gis as gis_mod

from . import paging
from .errors import error
from .rev import rev_of

CACHE = "private, max-age=3600"
LOADING_RETRY_S = 30
MAX_ITEMS = 5000                       # the spec's: a larger layer is not listed (never a part of one)
OUTLINE_M = 10.0                       # a boundary is simplified to this many metres: a phone draws it as a line


@dataclass(frozen=True)
class Shown:
    """One layer the app gets: which of the county's fields is what. facts: (field, the label the web has)."""
    shape: str                         # "point" | "area"
    name: str
    address: str = ""
    city: str = ""
    phone: str = ""
    facts: tuple = ()
    organisations_only: bool = False   # the name is sent only where it clearly is an organisation's


SHOWN = {                              # in the list's order
    "nursing_homes": Shown("point", "FACILITY_NAME", "FACILITY_ADDRESS_2", "FACILITY_CITY", "PHONE",
                           (("AVERAGE_OCCUPIED_BEDS", "Occupied beds (avg)"),)),
    "adult_care": Shown("point", "FACILITY_NAME", "ADDRESS", "CITY", "PHONE",
                        (("NUMBER_OF_BEDS", "Beds"), ("TYPE_", "Type"))),
    "hospitals": Shown("point", "HOSPNAME", "ADDRESS", "CITY", "PHONE"),
    "schools": Shown("point", "NAME", "ADDRESS", "CITY", "PHONE", (("DISTNAME", "District"),)),
    "petroleum": Shown("point", "FACILITY_NAME", "STREET", "CITY", facts=(("PBSNUMBER", "PBS no."),),
                       organisations_only=True),
    "fire_districts": Shown("area", "FIRENAME", facts=(("FIREID", "District no."),)),
    "municipalities": Shown("area", "NAME", facts=(("SQMILES", "Square miles"),)),
    "train_stations": Shown("point", "STATNAME"),
}

# The state's fuel storage registry has private homes in it, some under a person's name (sizeup-ios#158). A name is sent
# only with a word that marks an organisation and none that marks a household: in doubt it is left out, and the place
# still says its street and number.
_ORGANISATION = re.compile(
    r"\b(inc|incorporated|llc|l\.l\.c|ltd|llp|corp|corporation|company|school|schools|college|university|hospital|"
    r"county|village of|town of|city of|state of|authority|department|dept|fire district|police|library|museum|"
    r"association|assoc|condominium|cooperative|apartments|apts|owners|foundation|society|center|centre|associates|"
    r"management|partners|realty|properties|service station|gas station|sunoco|citgo|exxon|mobil|club|synagogue|"
    r"parish|diocese|church of|(st|saint|lutheran|methodist|presbyterian|baptist|episcopal|catholic|community)\b.*\bchurch|"
    r"temple (beth|israel|emanu\S*))\b", re.I)
_HOUSEHOLD = re.compile(r"\b(residence|residential|resident|estate|family|household|mr|mrs|ms|dr|trust|trustee|private|"
                        r"home of)\b|c/o|\battn\b", re.I)
_CARE_OF = re.compile(r"\s*[,;(-]?\s*\b(c/o|attn)\b.*", re.I)       # never a part of an address the app shows


def organisation(name: str) -> bool:
    return bool(_ORGANISATION.search(name)) and not _HOUSEHOLD.search(name)


def _text(v) -> str | None:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, float):
        v = int(v) if v.is_integer() else round(v, 1)
    return str(v).strip()[:120] or None


def _item(shown: Shown, feature: dict, ours: bool) -> dict | None:
    props, g = feature.get("properties") or {}, feature.get("geometry") or {}
    name = _text(props.get(shown.name))
    if shown.organisations_only and name and not organisation(name):
        name = None
    facts = [{"label": label, "value": v} for field, label in shown.facts if (v := _text(props.get(field))) is not None]
    if shown.shape == "area":
        if g.get("type") not in ("Polygon", "MultiPolygon"):
            return None
        outline = gis_mod.tidy_geometry(g, OUTLINE_M)
        return None if outline is None else {"name": name, "ours": ours, "facts": facts, "geometry": outline}
    if g.get("type") != "Point":
        return None
    address = _text(props.get(shown.address))
    address = _CARE_OF.sub("", address).strip() or None if address else None
    return {"lat": round(float(g["coordinates"][1]), 6), "lon": round(float(g["coordinates"][0]), 6), "name": name,
            "address": address, "city": _text(props.get(shown.city)), "phone": _text(props.get(shown.phone)),
            "facts": facts}


def _year(asof: str) -> int | None:
    years = re.findall(r"\b(?:19|20)\d\d\b", asof)
    return int(years[-1]) if years else None


class MapLayers:
    """The layers as the app gets them, built once for each copy of the county's data."""

    def __init__(self):
        self._lock = threading.Lock()
        self._built: dict[str, tuple] = {}          # key -> (what it was built from, (said, rev, body) or None)

    def _build(self, gis, key: str, log) -> tuple | None:
        layer, shown, status = gis.layers[key], SHOWN[key], gis.status[key]
        items = []
        for f in gis.county(key):
            try:
                item = _item(shown, f, shown.shape == "area" and gis.is_ours(layer, f.get("properties") or {}))
            except (TypeError, ValueError, KeyError, IndexError, AttributeError):
                item = None                          # that record alone is left out
            if item is not None:
                items.append(item)
        if not items or len(items) > MAX_ITEMS:
            if items:
                log(f"api v1: map layer {key}: {len(items)} items, over {MAX_ITEMS}: not listed")
            return None
        items.sort(key=lambda i: json.dumps(i, sort_keys=True))
        head = {"key": key, "version": rev_of(items), "data_date": layer.asof or None, "data_year": _year(layer.asof),
                "fetched_at": int(status["at"]), "credit": gis_mod.ATTRIBUTION}
        said = {**head, "name": layer.label, "group": layer.group, "shape": shown.shape, "icon": layer.icon,
                "color": str(layer.style.get("color") or "").removeprefix("--"), "count": len(items)}
        obj = {**head, "note": layer.note, "points" if shown.shape == "point" else "areas": items}
        return said, rev_of(obj), json.dumps(obj, separators=(",", ":")).encode()

    def get(self, gis, key: str, log) -> tuple | None:
        """(what the list says, the ETag's rev, the body) of one layer; None: not a layer, or no data for it."""
        if key not in SHOWN or key not in gis.layers or gis.status[key]["at"] is None:
            return None
        made_from = (id(gis), gis.status[key]["rev"], gis.status[key]["at"])
        with self._lock:
            have = self._built.get(key)
            if have is None or have[0] != made_from:
                have = self._built[key] = (made_from, self._build(gis, key, log))
        return have[1]


_LAYERS = MapLayers()


def _gis(ctx):
    """(reads, gis, None), or (None, None, the refusal)."""
    if not (ctx.features or {}).get("reads"):
        return None, None, error(404, "not_found", "no such path")
    if ctx.reads is None:
        return None, None, error(503, "unavailable", "the CAD is not available here", 5)
    gis = ctx.reads._cad.gis
    if gis is not None and gis.configured and not gis.cache_loaded:      # (an app must not take this for "none")
        return None, None, error(503, "unavailable", "the layers are not loaded yet: try again", LOADING_RETRY_S)
    return ctx.reads, gis if gis is not None and gis.configured else None, None


def get_layers(ctx) -> tuple:
    r, gis, refused = _gis(ctx)
    if refused:
        return refused
    got = [] if gis is None else [x for k in SHOWN if (x := _LAYERS.get(gis, k, r.log)) is not None]
    obj = {"layers": [said for said, _, _ in got]}
    status, body, head = paging.answer(ctx.headers, obj, rev_of(obj))
    return status, body, {**head, "Cache-Control": CACHE}


def get_layer(ctx) -> tuple:
    r, gis, refused = _gis(ctx)
    if refused:
        return refused
    got = None if gis is None else _LAYERS.get(gis, ctx.params["key"], r.log)
    if got is None:
        return error(404, "not_found", "no such layer")
    _, rev, body = got
    head = {"ETag": paging.etag(rev), "Cache-Control": CACHE}
    if paging.matches(ctx.headers, rev):
        return 304, b"", "application/json", head
    return 200, body, "application/json", head
