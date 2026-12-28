"""Look up an address or a named place with no call (#1257): the phone app's search and what its size-up is asked about.
Reads only, and nothing outside the hub: the place search behind the console's "@" (sizeup/geo/places.py, the gazetteer
in memory) and the address keys behind History here. The app's side of it: sizeup/api/v1.

A search costs one pass of the in-memory index (a few ms of one core with about a thousand place names); one that finds
nothing may cost a few more and a look through the index's words for the misspelt one."""
from __future__ import annotations

import base64
import binascii
import json
import math
import re
import threading
import time

from sizeup.cad.sources import proper_case
from sizeup.cad.surroundings import Surroundings
from sizeup.geo.normalize import street_key
from sizeup.geo.places import typed_range

KINDS = ("address", "place", "intersection", "milemarker", "exit")     # a street alone is no place to size up
Q_MIN, Q_MAX = 3, 80
LIMIT, LIMIT_MAX = 8, 10
YIELD_S = 30.0               # a look-up's background job waits this long at most for a live call's
WIDE = 30                    # hits ranked before our district is put first, so one of ours further down is not lost
OUR_TOWNS = 2                # the first of the lists' town order: the district
AREA = (40.0, 42.0, -75.0, -72.0)                                     # lat, lat, lon, lon: as the console's "near"
TEXT_MAX, TOWN_MAX, ID_MAX = 100, 60, 600
PURPOSE = "place"                # what a place id's signature is for
ID_RE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]{1,16}\.[A-Za-z0-9_-]+")          # the place . key id . signature


class NoSearch(Exception):
    """The hub has no gazetteer to search (yet)."""


def in_area(lat: float, lon: float) -> bool:
    return AREA[0] <= lat <= AREA[1] and AREA[2] <= lon <= AREA[3]


# -- searching ----------------------------------------------------------------------------------------------------------

def our_buildings(cad):
    """PlaceIndex.search's buildings: our own live buildings (#1181) at a house number on a street in a town."""
    def at(number: str, street: str, town: str) -> list[dict]:
        return cad.own_buildings.at_address(number.lower(), street_key(street), cad.lists.town_of(town).lower())[0]
    return at

def search(cad, text: str, near=None, limit: int = LIMIT) -> tuple[list[dict], bool]:
    """(the places, our district first, at most limit; True when there is none because only a street was named).
    Each place: {kind, label, detail, town, lat, lon, approximate}."""
    ix = cad.place_index()
    if ix is None:
        raise NoSearch
    L, extra = cad.lists, cad.local_places()

    def hits(q: str) -> list[dict]:
        return ix.search(q, near=near, limit=WIDE, extra=extra, priority=tuple(L.geo_town_order), at_address=True,
                         town_of=L.town_of, buildings=our_buildings(cad))

    def in_town(q: str) -> list[dict]:
        """As typed; with nothing found and a town named at the end, without it: that town's results, else (the town
        may be the thing that is wrong) every town's, each labelled with its own."""
        found = hits(q)
        if any(h["kind"] in KINDS for h in found):
            return found
        typed = typed_range(q)                                   # a range keeps its dash
        words = " ".join(([typed[0].written] if typed else [])
                         + re.findall(r"[a-z0-9/]+", (typed[1] if typed else q).lower()))
        for alias, town in sorted(L.geo_town_aliases.items(), key=lambda kv: -len(kv[0])):
            if words.endswith(" " + alias):
                rest = hits(words[:-len(alias) - 1])
                return [h for h in rest if h["kind"] in KINDS and L.town_of(h["sub"]) == town] or rest
        return found

    found = in_town(text)
    if not any(h["kind"] in KINDS for h in found):
        for reading in ix.readings(text, extra):
            again = in_town(reading)
            if any(h["kind"] in KINDS for h in again):
                found = again
                break
    ours = set(L.geo_town_order[:OUR_TOWNS])
    places = [_place(h, L) for h in found if h["kind"] in KINDS]
    places.sort(key=lambda p: p["town"] not in ours)                    # (stable: each part in the search's order)
    only_street = not places and not re.search(r"\d", text) and any(h["kind"] == "street" for h in found)
    return places[:limit], only_street


def _place(h: dict, lists) -> dict:
    detail = ""
    if h["kind"] == "place":       # its street address; a department name's note is the console's, not sent
        detail = proper_case(h.get("address") or "") if h.get("source") == "local" else (h.get("detail") or "")
    return {"kind": h["kind"], "label": h["label"][:TEXT_MAX], "detail": detail[:TEXT_MAX],
            "town": lists.town_of(h["sub"] or "")[:TOWN_MAX], "lat": h["lat"], "lon": h["lon"],
            "approximate": h["kind"] == "address" and h.get("precision") != "exact"}


# -- a result's id ------------------------------------------------------------------------------------------------------

_FIELDS = ("kind", "label", "detail", "town", "lat", "lon", "approximate")


def place_id(place: dict, keys) -> str:
    """The place itself, signed: the hub keeps nothing, and an id still reads after a restart or a hand-over (keys: the
    app sign-in's, sizeup/api/v1/tokens.py Keys)."""
    raw = json.dumps([1, *(place[k] for k in _FIELDS)], separators=(",", ":"), ensure_ascii=False).encode()
    body = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    return f"{body}.{keys.tag(body, purpose=PURPOSE)}"


def place_of(token: str, keys) -> dict | None:
    """The place of an id, None unless this hub gave that very id out. The one check of an id, for whatever takes one."""
    if keys is None or not token or len(token) > ID_MAX or not ID_RE.fullmatch(token):
        return None
    body, _, tag = token.partition(".")
    if not keys.tagged(body, tag, purpose=PURPOSE):
        return None
    token = body
    try:
        v = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
    except (binascii.Error, ValueError, UnicodeDecodeError, RecursionError):
        return None
    if not isinstance(v, list) or len(v) != len(_FIELDS) + 1 or v[0] != 1:
        return None
    p = dict(zip(_FIELDS, v[1:]))
    texts = all(isinstance(p[k], str) and len(p[k]) <= n
                for k, n in (("kind", 20), ("label", TEXT_MAX), ("detail", TEXT_MAX), ("town", TOWN_MAX)))
    point = all(isinstance(p[k], float) and math.isfinite(p[k]) for k in ("lat", "lon"))
    if not (texts and point and p["kind"] in KINDS and p["label"] and isinstance(p["approximate"], bool)):
        return None
    return p if in_area(p["lat"], p["lon"]) else None


# -- what a size-up is asked about --------------------------------------------------------------------------------------

def subject(cad, place: dict) -> dict:
    """The place as the row the size-up's readers take (surroundings, premise, preplan): an incident's location with no
    call. It has no created_at: its history is every call there. Keyed as a call keyed at this address would be."""
    street = place["label"] if place["kind"] == "address" else place["detail"]
    address = f"{street}, {place['town']}" if street and place["town"] else street
    row = {"id": None, "type": "", "lat": place["lat"], "lon": place["lon"], "geo_label": "",
           "address": address if place["kind"] == "address" else place["label"],
           "place_address": "" if place["kind"] == "address" else address}
    return {**row, **cad.addrs.key_of(row, fed=False).as_dict()}


class Lookup:
    """One per Cad (sizeup/cad/service.py): what the app's API asks of it."""

    def __init__(self, cad):
        self._cad = cad
        # its own answers, so browsing never pushes out what a tone-out's phones are reading
        self.surroundings = Surroundings(cad)
        self._around = None
        self._lock = threading.Lock()
        self.keys = None                  # signs the ids (the sign-in sets them, sizeup/api/v1/wire.py); none: no search

    def around(self, inc: dict) -> dict:
        """What is around a looked-up place (#1262): a second reader of the calls' own kind (cad.around), over the same
        providers, so the drive in is worked out on a worker of the look-up's own. A live call's never finds it taken."""
        live = self._cad.around
        with self._lock:
            if self._around is None:
                self._around = type(live)(self._cad, clock=live.clock, spawn=self._spawn)
            self._around.connect(weather=live.weather, roads=live.roads, roadwork=live.roadwork)
        return self._around.read(inc)

    def _spawn(self, work) -> None:
        """A look-up's background job, started once no live call's is running: they share the processor."""
        def after_the_calls():
            until = time.monotonic() + YIELD_S
            while self._cad.around._working and time.monotonic() < until:
                time.sleep(0.05)
            work()
        threading.Thread(target=after_the_calls, name="lookup-way-in", daemon=True).start()

    def search(self, text: str, near=None, limit: int = LIMIT) -> tuple[list[dict], bool] | None:
        """search() below; None with no gazetteer, or no key to sign its results' ids with."""
        if self.keys is None:
            return None
        try:
            return search(self._cad, text, near, limit)
        except NoSearch:
            return None

    def subject(self, place: dict) -> dict:
        return subject(self._cad, place)

    def place_id(self, place: dict) -> str:
        return place_id(place, self.keys)

    def place_of(self, token: str) -> dict | None:
        return place_of(token, self.keys)

    in_area = staticmethod(in_area)
