"""Place search for the CAD: what an "@" in a note and the location box suggest (GitHub #67).

One ranked list across every kind of place the gazetteer knows, for typed (not spoken) text:

    kind          from                                            "@..." typed               label
    address       addresses (NYS / CT 9-1-1 points)               189 North Main             189 N Main St
    intersection  intersections (TIGER)                           king & arbor               King St & Arbor Dr
    street        streets                                         westchester av             Westchester Ave
    place         landmarks + places kind "place" (county, OSM)   lyon park, high school     Lyon Park
    milemarker    places (NYSDOT panels and milepoints, Thruway)  287 eastbound mile marker 10   I-287 EB MM 10.0
                  ... or by the name 60 Control gives the spot    rye brook town line        I-287 EB MM 9.1
    exit          places (OSM motorway junctions)                 hutch sb exit 30           Hutch SB exit 30
    place         the department's own names (Settings, cad.sqlite: Cad.search_places passes them in), the county's
                  common place names among them (sizeup/cad/commonplaces.py: a name whose address was not found has
                  no point and is not offered); typed by its address too ("at": the address)

Ranking: how well the text matches (every typed word must start a word of the name, in any order;
whole words and the start of the name count more), then our area (Port Chester, Rye Brook, then the
neighbours: gazetteer.TOWN_PRIORITY), then how close it is to the event (``near``). A highway query
("I-95 NB exit 21", "287 eb mm 10") puts that highway's markers first.

An address typed ("12 example ave") that has the department's names at it (the county's common places, a hand-made
name pinned at that address): each is a suggestion of its own right before the address ("12 Example Ave @ Sample
Fitness", then "12 Example Ave"), alphabetical (``places_at``). Matched on the address (house number with its letter
and fraction, the street's words), any of a site's addresses, and only near the address's own point (the same number
on that street in another town is not it).

A house-number range typed ("14-16 example", "149-51 example ave": sizeup/geo/houserange.py) that finds no place as it
is finds its building (``_ranged``): the named places and our own buildings there, then the range as an address (the
point between its ends, gazetteer.locate_range), else its first number. Those hits say ``range``.

``PlaceIndex(gazetteer)`` builds everything in memory once (a fraction of a second); ``search`` is pure.
"""

from __future__ import annotations

import bisect
import math
import re
import sqlite3
from dataclasses import dataclass

from . import houserange, spelling
from .localaddr import split_address
from .normalize import DIRECTION_WORDS, STREET_TYPES

# ----------------------------------------------------------------------------------- text

# One spelling per word on both sides (the names and what is typed): street types abbreviated as
# in the address data ("avenue" -> "ave"), directions as letters ("north" -> "n").
WORD_MAP = {**STREET_TYPES, **DIRECTION_WORDS, "saint": "st", "mount": "mt", "fort": "ft",
            "theatre": "theater", "centre": "center", "intl": "international"}
BOUND = {"northbound": "nb", "southbound": "sb", "eastbound": "eb", "westbound": "wb",
         "nb": "nb", "sb": "sb", "eb": "eb", "wb": "wb", "n": "nb", "s": "sb", "e": "eb", "w": "wb"}
MARKER_WORDS = {"mm", "mile", "miles", "marker", "markers", "milemarker", "milepost", "mp", "mi", "rm",
                "ref", "reference", "post", "pole"}
EXIT_WORDS = {"exit", "exits", "ex", "interchange", "int", "x"}
FILLER = {"at", "near", "by", "on", "the", "of", "and", "approaching", "past", "before", "after", "bound"}
STOP = {"the", "of", "a"}
SEPARATORS = {"and", "at"}

_TYPED_RANGE = re.compile(r"\s*(\d{1,5})\s*-\s*(\d{1,5})([a-z])?(?=,?\s+\S)", re.I)   # a street after it, begun


def typed_range(text: str) -> tuple[houserange.HouseRange, str] | None:
    """A typed address that starts with a building's range: (the range, what follows it); else None."""
    m = _TYPED_RANGE.match(text or "")
    rng = houserange.make(m.group(1), m.group(2), m.group(3) or "") if m else None
    return (rng, text[m.end():]) if rng else None


_TOKEN = re.compile(r"\d+\.\d+|\d+(?:st|nd|rd|th)\b|\d+[a-z](?![a-z])|\d+|[a-z]+")
NUMBER = re.compile(r"\d+[a-z]?$")


def norm_tokens(text: str) -> list[str]:
    """'189 North Main Street' -> ['189', 'n', 'main', 'st']; 'I287 EB MM 10.0' -> ['i', '287', 'eb', 'mm', '10.0']."""
    t = (text or "").lower().replace("'", "").replace("’", "")
    t = t.replace("&", " and ").replace("/", " and ").replace("@", " ").replace("+", " and ")
    return [WORD_MAP.get(w, w) for w in _TOKEN.findall(t)]


def norm_phrase(text: str) -> str:
    return " ".join(norm_tokens(text))


# ----------------------------------------------------------------------------------- highways

# The highways: display name, (positive direction, negative), the positive direction as (dlat, dlon):
# a marker or exit is on the positive side when its carriageway heads that way.
ROUTES = {
    "I-95": ("NB", "SB", (1.0, 1.0)),          # New England Thruway: north is toward Connecticut
    "I-287": ("EB", "WB", (-0.3, 1.0)),         # Cross Westchester: east is toward Rye / I-95
    "I-684": ("NB", "SB", (1.0, 0.0)),
    "Hutch": ("NB", "SB", (1.0, 0.3)),
    "Merritt Pkwy": ("NB", "SB", (0.3, 1.0)),   # CT 15
    "US-1": ("NB", "SB", (1.0, 1.0)),           # Boston Post Rd
    "NY-120": ("NB", "SB", (1.0, 0.0)),
    "NY-120A": ("NB", "SB", (1.0, 0.0)),
}
# Typed names of each highway (normalised). A bare number ("287") counts only when the rest of the
# text is about a highway (a direction, "exit", "mile marker", a number): "287 King St" is an address.
ROUTE_ALIASES = {
    "I-95": ["i 95", "interstate 95", "new england thruway", "new england twy", "ne thruway", "thruway", "95"],
    "I-287": ["i 287", "interstate 287", "cross westchester", "cross westchester expy", "cwe", "287"],
    "I-684": ["i 684", "interstate 684", "684"],
    "Hutch": ["hutch", "hutchinson", "hutchinson river", "hutchinson river pkwy", "hutchinson pkwy", "hrp"],
    "Merritt Pkwy": ["merritt", "merritt pkwy", "ct 15", "rte 15", "ct rte 15"],
    "US-1": ["us 1", "us rte 1", "rte 1", "boston post rd", "post rd"],
    "NY-120": ["ny 120", "rte 120", "ny rte 120", "sr 120", "120"],
    "NY-120A": ["ny 120a", "rte 120a", "ny rte 120a", "sr 120a", "120a"],
}
_ALIAS_LIST = sorted(((tuple(norm_tokens(a)), r) for r, al in ROUTE_ALIASES.items() for a in al),
                     key=lambda x: -len(x[0]))
DIR_NAMES = {"nb": "NB", "sb": "SB", "eb": "EB", "wb": "WB"}


@dataclass
class Highway:
    route: str
    dir: str            # "NB" ... or ""
    kind: str           # "mm" | "exit" | ""
    value: str          # "10.0", "21a", ""
    bare: bool          # only a bare number named the route


def parse_highway(q: list[str]) -> Highway | None:
    """'287 eb mm 10' -> Highway('I-287', 'EB', 'mm', '10'); None when it isn't about a highway."""
    for i in range(len(q)):
        for alias, route in _ALIAS_LIST:
            n = len(alias)
            seg = tuple(q[i:i + n])
            whole = seg == alias
            # the highway's name still being typed at the end: "hutc", "merri"
            partial = (not whole and i + n == len(q) and seg[:-1] == alias[:-1] and len(seg[-1]) >= 3
                       and alias[-1].startswith(seg[-1]) and not seg[-1].isdigit())
            if not (whole or partial):
                continue
            rest = q[:i] + q[i + n:]
            h = Highway(route, "", "", "", n == 1 and alias[0][0].isdigit())
            ok = True
            for t in rest:
                if t in BOUND and not (t in ("n", "s", "e", "w") and h.dir):
                    h.dir = DIR_NAMES[BOUND[t]]
                elif t in MARKER_WORDS:
                    h.kind = h.kind or "mm"
                elif t in EXIT_WORDS:
                    h.kind = "exit"
                elif t in FILLER:
                    continue
                elif re.fullmatch(r"\d+(?:\.\d+)?[a-z]?", t) and not h.value:
                    h.value = t
                else:
                    ok = False
                    break
            if not ok:
                continue
            if h.bare and not (rest and (h.dir or h.kind or h.value)) and len(q) > 1:
                continue
            return h
    return None


# ----------------------------------------------------------------------------------- name matching

class NameIndex:
    """Word-prefix matching over names: every typed word starts a different word of one alias."""

    def __init__(self, aliases: list[tuple[tuple[str, ...], int]]):
        self.aliases = aliases                       # (tokens, owner) per alias
        post: dict[str, list[int]] = {}
        for k, (toks, _o) in enumerate(aliases):
            for t in set(toks):
                post.setdefault(t, []).append(k)
        self.vocab = sorted(post)
        self.post = post

    def _prefixed(self, q: str) -> set[int]:
        out: set[int] = set()
        lo = bisect.bisect_left(self.vocab, q)
        hi = bisect.bisect_left(self.vocab, q + "\x7f")
        for t in self.vocab[lo:hi]:
            out.update(self.post[t])
        return out

    def match(self, q: list[str], limit: int = 40) -> list[tuple[int, float]]:
        """-> [(owner, quality 0.55..1)] best first, one per owner."""
        q = [t for t in q if t not in STOP] or q
        if not q:
            return []
        cand: set[int] | None = None
        for t in sorted(set(q), key=len, reverse=True):
            s = self._prefixed(t) if (len(t) >= 2 or t == q[-1] or t.isdigit()) else set(self.post.get(t, ()))
            cand = s if cand is None else cand & s
            if not cand:
                return []
        best: dict[int, float] = {}
        for k in cand or ():
            toks, owner = self.aliases[k]
            quality = score_alias(q, toks)
            if quality and quality > best.get(owner, 0.0):
                best[owner] = quality
        return sorted(best.items(), key=lambda kv: -kv[1])[:limit]


def score_alias(q: list[str], toks: tuple[str, ...]) -> float:
    used = [False] * len(toks)
    exact_all, first, order, last = True, False, True, -1
    for n, t in enumerate(q):
        hit = next((k for k, a in enumerate(toks) if not used[k] and a == t), None)
        if hit is None:
            hit = next((k for k, a in enumerate(toks) if not used[k] and a.startswith(t)), None)
            exact_all = False
        if hit is None:
            return 0.0
        used[hit] = True
        first = first or (n == 0 and hit == 0)
        order = order and hit > last
        last = hit
    total = sum(len(a) for a in toks) or 1
    cover = min(1.0, sum(len(t) for t in q) / total)
    return round(0.55 + 0.25 * cover + 0.08 * first + 0.04 * order + 0.08 * (exact_all and all(used)), 4)


# ----------------------------------------------------------------------------------- the index

M_PER_DEG_LAT = 110_574.0
M_PER_DEG_LON = 111_320.0 * math.cos(math.radians(41.02))
KIND_ORDER = {"milemarker": 0, "exit": 0, "address": 1, "place": 2, "intersection": 3, "street": 4}
KIND_BONUS = {"address": 0.06, "place": 0.04, "intersection": 0.03, "street": 0.0}
HIGHWAY_BONUS = 0.3
LOCAL_BONUS = 0.08                     # the department's own names (Settings > Places)


def dist_km(lat1, lon1, lat2, lon2) -> float:
    return math.hypot((lat1 - lat2) * M_PER_DEG_LAT, (lon1 - lon2) * M_PER_DEG_LON) / 1000.0


def area_bonus(muni: str, priority: tuple[str, ...]) -> float:
    """Port Chester and Rye Brook first (0.12), the neighbours after them, anywhere else nothing."""
    if muni not in priority:
        return 0.0
    i = priority.index(muni)
    return 0.12 if i < 2 else max(0.02, 0.07 - 0.01 * (i - 2))


def near_bonus(lat: float, lon: float, near: tuple[float, float] | None) -> float:
    if not near:
        return 0.0
    return 0.1 * max(0.0, 1.0 - dist_km(lat, lon, near[0], near[1]) / 8.0)


# ----------------------------------------------------------------------------------- places at an address

SAME_ADDRESS_KM = 0.5           # a name at "12 Example Ave" is the typed one only this close to its point: the same
                                # number on a same-named street in another town is farther off
SAME_POINT_KM = 0.05            # a name this close to the address's point is at it whatever the town it is filed under
                                # (the import takes a neighbour's point for the row's own town: commonplaces.NEAR_TOWN_KM)
_RANGE = re.compile(r"\s*(\d{1,6})\s*-\s*(\d{1,6})(?=\s+[a-z])", re.I)    # "149-151 EXAMPLE AVE" (not "189-1/2")


RANGE_SPAN = 20                 # a range ("149-151", "151-149", "149-51") is keyed under each of its numbers on its side
                                # of the street when its ends are at most this far apart; a longer one under its two ends


def _range_numbers(lo: int, hi: int, hi_text: str = "") -> list[int]:
    """'149-151' -> [149, 151]; '151-149' the same; '149-51' (the end's last digits) -> 149..151, '199-01' (past a
    hundred) -> 199..201; '120-126' -> 120, 122, 124, 126; ends of another parity ('120-125'): each number between; a
    range over RANGE_SPAN: its two ends. hi_text: the end as written (its leading zeros: "01")."""
    end = hi_text or str(hi)
    if hi < lo and len(end) < len(str(lo)):               # "149-51", "199-01": the end's last digits
        step = 10 ** len(end)
        full = lo - lo % step + hi
        if full < lo:
            full += step                                  # "199-01": into the next hundred
        if full - lo <= RANGE_SPAN:
            hi = full
    lo, hi = min(lo, hi), max(lo, hi)
    if hi - lo > RANGE_SPAN:
        return [lo, hi]
    return list(range(lo, hi + 1, 2 if (hi - lo) % 2 == 0 else 1))


def address_keys(text: str) -> list[tuple]:
    """An address as the keys it is found by: '12 Example Avenue, Sample Town' -> [(12, '', '', ('example', 'ave'))];
    '189-1/2 Example St' -> [(189, '', '1/2', ...)]; a range '149-151 EXAMPLE AVE' -> 149 and 151 (_range_numbers:
    each number of a short range on its side of the street, RANGE_SPAN). Nothing without a house number and a
    street."""
    t = " ".join((text or "").split(",")[0].split())
    m = _RANGE.match(t)
    if m:
        lo, hi = int(m.group(1)), int(m.group(2))
        street = tuple(norm_tokens(t[m.end():]))
        if not lo or not hi or not street:
            return []
        return [(n, "", "", street) for n in _range_numbers(lo, hi, m.group(2))]
    sp = split_address(t)
    if not sp:
        return []
    hn, rest, _written = sp
    street = tuple(norm_tokens(rest))
    return [(hn.num, hn.letter, hn.frac, street)] if street and not street[0].isdigit() else []


class AddressPlaces:
    """The department's names with a point, by the address they are at: a county entry's address, the gazetteer's
    spelling of it (``at``: its street's words, only for the very number the entry's address has: the gazetteer's
    label of "189-1/2 Example St" may be 189's) and, for a site's primary, each of its addresses (``site_addresses``);
    a hand-made name's location when that is an address (its label: "12 Example Ave")."""

    def __init__(self, rows: list[dict]):
        self.rows = rows
        self.by_key: dict[tuple, list[int]] = {}
        self.own: list[set] = []
        for i, r in enumerate(rows):
            own = self.own_keys(r)
            self.own.append(own)
            for k in own | {k for t in (r.get("site_addresses") or []) if t for k in address_keys(t)}:
                self.by_key.setdefault(k, []).append(i)

    @staticmethod
    def own_keys(r: dict) -> set:
        """The keys of an entry's own address: its address's; the gazetteer's spelling (at) when its number, letter
        and fraction are the address's own (or the address has none we read); a hand-made name's location."""
        mine = set(address_keys(r.get("address") or ""))
        nums = {k[:3] for k in mine}
        mine |= {k for k in address_keys(r.get("at") or "") if not nums or k[:3] in nums}
        if not (r.get("address") or r.get("at")):
            mine |= set(address_keys(r.get("label") or ""))  # made by hand: picked at an address
        return mine

    def at(self, address: str, lat: float, lon: float, town: str = "", town_of=None) -> list[tuple[dict, str]]:
        """The names at an address (its point: lat, lon; its town, as the gazetteer or the CAD names it), one per place
        (a site once: the entry at that very address, else its primary), alphabetical -> [(row, its name as shown)].
        A name counts only near the point (SAME_ADDRESS_KM) and, when both towns are known, in the address's town
        (town_of: the gazetteer's town as the CAD names it): the same street across a town line is not it; one at the
        very point (SAME_POINT_KM) is, whatever its town (the import located it at a neighbour's point)."""
        want = ((town_of(town) if town_of else town) or town or "").lower()
        found: dict[str, tuple[int, dict]] = {}        # the place (its site, else the entry) -> (rank, row)
        for k in address_keys(address):
            for i in self.by_key.get(k, ()):
                r = self.rows[i]
                if dist_km(lat, lon, r["lat"], r["lon"]) > SAME_ADDRESS_KM:
                    continue
                muni = (r.get("muni") or "").lower()
                if want and muni and muni != want and dist_km(lat, lon, r["lat"], r["lon"]) > SAME_POINT_KM:
                    continue                           # another town's, across the line (not the very point)
                place = r.get("site") or r.get("key") or f"{r['name']}|{i}"
                rank = 0 if k in self.own[i] else 1
                if place not in found or rank < found[place][0]:
                    found[place] = (rank, r)
        out, seen = [], set()
        for _rank, r in found.values():
            name = self.name_of(r)
            if name.lower() not in seen:               # one name twice at one address (made by hand and the county's)
                seen.add(name.lower())
                out.append((r, name))
        return sorted(out, key=lambda x: x[1].lower())

    @staticmethod
    def name_of(r: dict) -> str:
        """A county entry's name as shown (its label); a hand-made name pinned at an address: the name itself."""
        if not (r.get("address") or r.get("at")) and address_keys(r.get("label") or ""):
            return r["name"]
        return r.get("label") or r["name"]


def _dedupe(ranked: list[dict]) -> list[dict]:
    """One of each: the same label at the same spot, or two names for one place (a county landmark
    and its OSM twin: "Capitol Theater" / "The Capitol Theatre", one name inside the other) within 400 m;
    one name twice within 1 km (a big park's two points). Best first stays."""
    out: list[dict] = []
    for r in ranked:
        words = set(norm_tokens(r["label"])) - STOP
        dup = False
        for o in out:
            d = dist_km(r["lat"], r["lon"], o["lat"], o["lon"])
            if d > 1.0:
                continue
            if r["label"].lower() == o["label"].lower():
                dup = d <= (1.0 if r["kind"] == o["kind"] == "place" else 0.15)    # a big park: two points
            elif r["kind"] == o["kind"] == "place" and d <= 0.4:
                ow = set(norm_tokens(o["label"])) - STOP
                dup = bool(words) and bool(ow) and (words <= ow or ow <= words)
            if dup:
                break
        if not dup:
            out.append(r)
    return out


@dataclass
class _Ctx:
    near: tuple[float, float] | None
    priority: tuple[str, ...]


class PlaceIndex:
    def __init__(self, gaz, priority: tuple[str, ...] | None = None, crossings=None):
        from .gazetteer import TOWN_PRIORITY
        self.gaz = gaz
        # two streets typed ("n main / west"): the intersection search's answer (#213, intersections.py), when set
        self.crossings = crossings
        self.priority = tuple(priority or TOWN_PRIORITY)
        self.places: list[dict] = []           # landmarks first, then the places table's "place" rows
        for lm in gaz.landmarks:
            self.places.append({"name": lm["name"], "category": lm["category"], "address": lm["address"],
                                "muni": lm["muni"], "lat": lm["lat"], "lon": lm["lon"], "source": lm["source"],
                                "aliases": [a for a in lm["aliases"] if a]})
        self.markers: dict[str, list[dict]] = {r: [] for r in ROUTES}
        # mile markers with a name 60 Control gives the spot ("Rye Brook town line", "bridge Bowman Ave":
        # GitHub #83): found by that name too, like a place
        self.named_markers: list[dict] = []
        named: list[tuple[tuple[str, ...], int]] = []
        for row in self._rows():
            if row["kind"] == "place":
                self.places.append(row)
            elif row["route"] in self.markers:
                self.markers[row["route"]].append(row)
                if row["kind"] == "milemarker":
                    words = [tuple(norm_tokens(a)) for a in row["aliases"]]
                    words = [w for w in words if any(t.isalpha() and len(t) >= 3 for t in w)]
                    if words:
                        named += [(w, len(self.named_markers)) for w in words]
                        self.named_markers.append(row)
        self.named_ix = NameIndex(named)
        aliases: list[tuple[tuple[str, ...], int]] = []
        for i, p in enumerate(self.places):
            names = {tuple(norm_tokens(p["name"]))}
            names |= {tuple(norm_tokens(a)) for a in p["aliases"]}
            if p["name"].lower().startswith("the "):
                names.add(tuple(norm_tokens(p["name"][4:])))
            aliases += [(n, i) for n in names if n]
        self.place_ix = NameIndex(aliases)
        self.street_ids = list(gaz.streets)
        self.street_ix = NameIndex([(tuple(norm_tokens(gaz.streets[sid].name)), k)
                                    for k, sid in enumerate(self.street_ids)])
        self._cross: dict[int, list] = {}                 # street id -> its intersections
        for pair, pts in gaz._inters.items():
            for sid in pair:
                self._cross.setdefault(sid, []).append((pair, pts))
        self._names = {toks for toks, _o in aliases}
        self.counts = {"places": len(self.places), "markers": sum(len(v) for v in self.markers.values()),
                       "streets": len(self.street_ids)}

    def _rows(self) -> list[dict]:
        try:
            db = sqlite3.connect(f"file:{self.gaz.path}?mode=ro", uri=True)
        except sqlite3.Error:
            return []
        try:
            cur = db.execute("SELECT kind, name, category, address, muni, lat, lon, route, dir, value, source, ref, "
                             "aliases FROM places")
            cols = [d[0] for d in cur.description]
            rows = [dict(zip(cols, r)) for r in cur]
        except sqlite3.Error:                # a gazetteer built before the places table
            rows = []
        finally:
            db.close()
        for r in rows:
            r["aliases"] = [a for a in (r["aliases"] or "").split("|") if a]
        return rows

    def names_street(self, text: str) -> bool:
        """text is a street's whole name ("King St") or its name without the type ("King"): never a place's alias."""
        q = tuple(norm_tokens(text))
        if not q:
            return False
        got = getattr(self, "_street_names", None)
        if got is None:
            from .normalize import TYPE_ABBRS
            got = set()
            for sid in self.street_ids:
                toks = tuple(norm_tokens(self.gaz.streets[sid].name))
                got.add(toks)
                if len(toks) > 1 and toks[-1] in TYPE_ABBRS:
                    got.add(toks[:-1])
            self._street_names = got
        return q in got

    def names_place(self, text: str, extra: list[dict] = ()) -> bool:
        """text is a named place's whole name or alias ("Sample Market"), or one of the department's own."""
        q = tuple(norm_tokens(text))
        if not q:
            return False
        if q in self._names:
            return True
        return any(q == tuple(norm_tokens(n)) for r in (extra or ()) for n in [r.get("name") or "", *(r.get("aliases") or [])])

    def readings(self, text: str, extra: list[dict] = ()) -> list[str]:
        """text with its misspelt words put right against every word a search can find (spelling.readings): for a
        search that found nothing. The console's search does not use it."""
        typed = typed_range(text)
        if typed:                                # the range stays as it is (its tokens are two numbers)
            return [f"{typed[0].written} {r}" for r in self.readings(typed[1], extra)]
        vocab = getattr(self, "_vocab", None)
        if vocab is None:
            vocab = self._vocab = sorted({*self.street_ix.vocab, *self.place_ix.vocab, *self.named_ix.vocab})
        local = self._local_index(extra)[1].vocab
        return spelling.readings(norm_tokens(text), sorted({*vocab, *local}) if local else vocab)

    # -------------------------------------------------------------------------- search

    def search(self, text: str, near: tuple[float, float] | None = None, limit: int = 8,
               extra: list[dict] = (), priority: tuple[str, ...] | None = None, at_address: bool = False,
               town_of=None, buildings=None) -> list[dict]:
        """Ranked suggestions for typed text. extra: the department's own names
        [{name, aliases?, lat, lon, muni?, label?}] (Settings), matched like the places. priority: the
        towns in order (the CAD's geo_town_order), else gazetteer.TOWN_PRIORITY. Each hit: kind, label,
        sub (its town), lat, lon, source, quality (how well the text matched, 0..1), score (the rank). at_address: an
        address typed with the department's names at it gets them right before it (_with_places_at; town_of: the
        gazetteer's town as the CAD names it, for their town); only the place search's own answer asks for them.
        buildings(range, street, town): our own buildings at a typed range (_ranged)."""
        typed = typed_range(text)
        near = _Ctx(near, tuple(priority) if priority else self.priority)
        frac = ""
        sp = split_address(text)
        if sp and sp[0].frac:                   # "189-1/2 example": the tokens would read 189 1 and 2
            frac, text = sp[0].frac, f"{sp[0].num}{sp[0].letter} {sp[1]}"
        q = norm_tokens(text)
        if not q or (len(q) == 1 and len(q[0]) < 2 and not q[0].isdigit()):
            return []
        if self.crossings is not None:          # "n main / west": where they meet, the location box's order
            found = self.crossings.search(text, limit=limit, is_place=lambda t: self.names_place(t, extra))
            if found and found["results"]:
                n = len(found["results"])
                return [dict(self._item("intersection", r["name"], r["town"], r["lat"], r["lon"], "tiger",
                                        r["confidence"], near), score=round(float(n - k), 3))
                        for k, r in enumerate(found["results"])]
        out: list[dict] = []
        hw = parse_highway(q)
        if hw is not None:
            out += self._highway(hw, near)
        if NUMBER.match(q[0]) and len(q) > 1:
            out += self._addresses(q[0], q[1:], near, frac)
        cut = next((i for i, t in enumerate(q) if t in SEPARATORS and 0 < i), None)
        if cut is not None:
            out += self._intersections(q[:cut], q[cut + 1:], near)   # "king & arb", "westchester ave &"
        open_cross = len(q) > 1 and q[-1] in SEPARATORS          # "king st &": the cross street comes next
        while len(q) > 1 and q[-1] in SEPARATORS:
            q = q[:-1]
        out += self._places(q, near)
        out += self._named_markers(q, near)
        out += self._local(q, near, extra)
        if not (hw and hw.value) and not open_cross:
            out += self._streets(q, near)
        ranked = _dedupe(sorted(out, key=lambda r: (-r["score"], KIND_ORDER.get(r["kind"], 9), r["label"])))
        for r in ranked:
            r["score"] = round(r["score"], 3)
        found = []
        if typed and all(r["kind"] == "street" for r in ranked):     # only then: what found something is as it was
            found = self._ranged(*typed, near, buildings, town_of)
            if not found:                                             # no point for it: its first number's results
                return self.search(f"{typed[0].lo} {typed[1]}", near.near, limit, extra, near.priority, at_address,
                                   town_of)
            ranked = found + ranked
        if not at_address:
            return ranked[:limit]
        listed = self._with_places_at(ranked, extra, near, limit, town_of)
        return _dedupe(listed) if found else listed       # a range's: a landmark may be one of the department's names too

    @staticmethod
    def _item(kind: str, label: str, muni: str, lat: float, lon: float, source: str, quality: float,
              ctx: _Ctx, bonus: float = 0.0, **more) -> dict:
        score = (quality + bonus + KIND_BONUS.get(kind, 0.0) + area_bonus(muni, ctx.priority)
                 + near_bonus(lat, lon, ctx.near))
        return dict({"kind": kind, "label": label, "sub": muni, "lat": round(float(lat), 6),
                     "lon": round(float(lon), 6), "source": source, "quality": round(min(1.0, quality), 3),
                     "score": score}, **more)

    def _highway(self, h: Highway, near, any_side: bool = False) -> list[dict]:
        rows = [r for r in self.markers.get(h.route, ()) if any_side or not h.dir or r["dir"] in (h.dir, "")]
        out = []
        for r in rows:
            is_exit = r["kind"] == "exit"
            if (h.kind == "exit" and not is_exit) or (h.kind == "mm" and is_exit):
                continue
            quality = 0.0
            if not h.value:
                quality = 0.62 if (is_exit or h.kind == "mm") else 0.0
            elif is_exit:
                quality, old = self._exit_quality(h.value, r)
            else:
                quality = self._mile_quality(h.value, r)
            if not quality:
                continue
            d = h.dir if (h.dir and not r["dir"]) else r["dir"]
            label = f"{r['route']}{' ' + d if d else ''} " + (f"exit {r['value']}" if is_exit else f"MM {r['value']}")
            if is_exit and h.value and old:
                label += f" (old {old})"
            detail = r["address"] or (f"Ref marker {r['ref']}" if r["source"] == "nysdot-rm" else "")
            out.append(self._item("exit" if is_exit else "milemarker", label, r["muni"], r["lat"], r["lon"],
                                  r["source"], quality * (0.9 if any_side else 1.0), near, HIGHWAY_BONUS,
                                  route=r["route"], dir=d, value=r["value"], detail=detail))
        if not out and h.dir and h.value and not any_side:
            return self._highway(h, near, any_side=True)     # not on that side (or not mapped): the other side's
        return out

    @staticmethod
    def _exit_quality(v: str, r: dict) -> tuple[float, str]:
        """How well an exit number matches: its number, else its number before a renumbering (the Hutch's
        "exit 30" is 19A now: OSM old_ref, kept as an "old 30s" alias). -> (quality, the old number or "")."""
        def q(have: str) -> float:
            return 1.0 if have == v else 0.86 if have.startswith(v) and len(have) - len(v) <= 1 else 0.0
        v = v.upper()
        best, old = q(r["value"].upper()), ""
        for a in r["aliases"]:
            if a.startswith("old ") and q(a[4:].upper()) * 0.97 > best:
                best, old = q(a[4:].upper()) * 0.97, a[4:].upper()
        return best, old

    @staticmethod
    def _mile_quality(v: str, r: dict) -> float:
        if re.fullmatch(r"\d{4}", v) and r["ref"].replace(" ", "").endswith(v):
            return 0.97                                  # the marker's own number: "5041"
        try:
            want, have = float(v), float(r["value"])
        except ValueError:
            return 0.0
        if abs(want - have) < 0.05:
            return 1.0
        if "." not in v and r["value"].split(".")[0] == v:
            return 0.8                                   # "10": 10.1 ... 10.9 after 10.0
        if abs(want - have) <= 0.15:
            return 0.85
        return 0.0

    def _addresses(self, num: str, rest: list[str], near, frac: str = "") -> list[dict]:
        """A house number on the streets the words match: the department's own point first (sizeup/geo/localaddr.py:
        that number, letter and fraction), else the address points (exact or interpolated); the local points with
        that integer part ("189 1/2" for "189") after it."""
        digits = int(re.sub(r"\D", "", num) or 0)
        suffix = re.sub(r"\d", "", num)
        if not digits:
            return []
        local = self.gaz.local_addresses()
        out = []
        for k, sq in self.street_ix.match(rest, limit=6):
            sid = self.street_ids[k]
            st = self.gaz.streets[sid]
            for muni in self.gaz.address_towns(sid, local):
                res = self.gaz.locate_at(sid, muni, digits, suffix, frac, local)
                if res is not None:
                    lat, lon, _q, precision, label_num, source = res
                    f = {"exact": 1.0, "interpolated": 0.9}.get(precision, 0.82)
                    out.append(self._item("address", f"{label_num} {st.name}", muni, lat, lon, source, sq * f, near,
                                          precision=precision))
                    if source == "local":
                        continue
                for p in (local.like(sid, muni, digits) if local else ()):
                    if p.number.label != (res[4] if res else None):
                        out.append(self._item("address", f"{p.number.label} {st.name}", muni, p.lat, p.lon, "local",
                                              sq * 0.97, near, precision="exact"))
        return out

    def _ranged(self, rng: houserange.HouseRange, rest: str, near, buildings=None, town_of=None) -> list[dict]:
        """A building's range on the streets the words match, best first: each address (at locate_range's point; its
        label the range as written), with the landmarks and our own named buildings at it right before it. A building
        of ours with no address point of the range is found all the same."""
        words = norm_tokens(rest)
        while words and words[-1] in SEPARATORS:
            words = words[:-1]
        if not words:
            return []
        local = self.gaz.local_addresses()
        groups = []
        for k, sq in self.street_ix.match(words, limit=6):
            sid = self.street_ids[k]
            st = self.gaz.streets[sid]
            for muni in self.gaz.address_towns(sid, local):
                res = self.gaz.locate_range(sid, muni, rng, local)
                ours = buildings(rng.text, st.name, muni) if buildings else []
                if res is None and not ours:
                    continue
                lat, lon, precision, source = ((res[0], res[1], res[3], res[5]) if res is not None
                                               else (ours[0]["lat"], ours[0]["lon"], "exact", "own"))
                label = f"{rng.written} {st.name}"
                at = self._item("address", label, muni, lat, lon, source,
                                sq * {"exact": 1.0, "interpolated": 0.9}.get(precision, 0.82), near,
                                precision=precision, house_number=rng.written, street=st.name, range=True)
                named = [self._item("place", b["name"], muni, b["lat"], b["lon"], "own", sq, near, detail=label,
                                    range=True) for b in ours if b["name"]]
                named += [self._item("place", p["name"], p["muni"], p["lat"], p["lon"], p["source"], sq, near,
                                     detail=p["address"], range=True)
                          for p, _name in self._landmarks_at().at(label, lat, lon, muni, town_of)]
                groups.append((named, at))
        groups.sort(key=lambda g: (-g[1]["score"], g[1]["label"]))
        out = _dedupe([h for named, at in groups for h in (*named, at)])
        for h in out:
            h["score"] = round(h["score"], 3)
        return out

    def _landmarks_at(self) -> AddressPlaces:
        """The gazetteer's places by their addresses, built on first use."""
        got = getattr(self, "_landmark_addresses", None)
        if got is None:
            got = self._landmark_addresses = AddressPlaces([p for p in self.places if p.get("address")])
        return got

    def local_address(self, address: str, town: str = "", town_of=lambda m: m, near=None) -> dict | None:
        """An address that is one of the department's own points (sizeup/geo/localaddr.py): that number (its letter
        and fraction) on a street whose every word was given. The town given first; another town's point only when
        it is the one town with that point and, with a town given, near(lat, lon) says it is by the town given (the
        common places import: sizeup/cad/commonplaces.py _km_to_town). -> {label, lat, lon, muni (the town given,
        else the point's, town_of's), precision "exact", source "local"} | None. Ahead of the address points for
        the common places import (commonplaces.locate_address)."""
        sp = split_address(address)
        local = self.gaz.local_addresses()
        if not sp or not local:
            return None
        hn, rest, _written = sp
        hits = [h for h in self._addresses(f"{hn.num}{hn.letter}", norm_tokens(rest), _Ctx(None, self.priority), hn.frac)
                if h["source"] == "local" and h["label"].startswith(hn.label + " ") and h["quality"] >= 0.99]
        for h in hits:
            h["town"] = town_of(h["sub"]) or h["sub"]
        same = [h for h in hits if town and h["town"].lower() == town.lower()]
        if not same:
            if town:                            # only the town's own place, filed under a neighbour
                hits = [h for h in hits if near is not None and near(h["lat"], h["lon"])]
            if not hits or len({h["town"] for h in hits}) != 1:
                return None
            same = hits
        h = same[0]
        return {"label": h["label"], "lat": h["lat"], "lon": h["lon"], "muni": town or h["town"], "precision": "exact",
                "source": "local"}

    def _intersections(self, a: list[str], b: list[str], near) -> list[dict]:
        """'king & arbor': where the two meet; 'king &' (nothing after it yet): its cross streets."""
        sa = self.street_ix.match(a, limit=8)
        out = []
        if not b:
            for ka, qa in sa[:2]:
                ia = self.street_ids[ka]
                for (x, y), pts in self._cross.get(ia, ()):
                    other = y if x == ia else x
                    for lat, lon, muni in pts:
                        label = f"{self.gaz.streets[ia].name} & {self.gaz.streets[other].name}"
                        out.append(self._item("intersection", label, muni, lat, lon, "tiger", qa * 0.85, near))
            return out
        sb = self.street_ix.match(b, limit=8)
        for ka, qa in sa:
            for kb, qb in sb:
                ia, ib = self.street_ids[ka], self.street_ids[kb]
                if ia == ib:
                    continue
                for lat, lon, muni in self.gaz._inters.get((min(ia, ib), max(ia, ib)), ()):
                    label = f"{self.gaz.streets[ia].name} & {self.gaz.streets[ib].name}"
                    out.append(self._item("intersection", label, muni, lat, lon, "tiger", (qa + qb) / 2, near))
        return out

    def _places(self, q: list[str], near) -> list[dict]:
        out = []
        for i, quality in self.place_ix.match(q, limit=30):
            p = self.places[i]
            cat = p["category"].split("=")[-1].replace("_", " ")          # an OSM landmark's "leisure=park": park
            out.append(self._item("place", p["name"], p["muni"], p["lat"], p["lon"], p["source"], quality, near,
                                  category=cat, detail=p["address"]))
        return out

    def _named_markers(self, q: list[str], near) -> list[dict]:
        """'rye brook town line', 'purchase st bridge': the mile marker 60 Control calls that."""
        out = []
        for i, quality in self.named_ix.match(q, limit=10):
            r = self.named_markers[i]
            label = f"{r['route']}{' ' + r['dir'] if r['dir'] else ''} MM {r['value']}"
            out.append(self._item("milemarker", label, r["muni"], r["lat"], r["lon"], r["source"], quality, near,
                                  route=r["route"], dir=r["dir"], value=r["value"], detail=r["address"]))
        return out

    def _local_index(self, extra) -> tuple[list[dict], NameIndex, set, AddressPlaces]:
        """The department's names with a point, their word index, their whole names and their addresses: built again
        only when they change (the county's list is ~1,000 names, searched at every keystroke)."""
        rows = [r for r in (extra or ()) if r.get("lat") is not None and r.get("lon") is not None]
        sig = tuple((r["name"], tuple(r.get("aliases") or ()), r["lat"], r["lon"], r.get("label"), r.get("muni"),
                     r.get("address"), r.get("at"), r.get("site"), tuple(r.get("site_addresses") or ()), r.get("key"))
                    for r in rows)
        got = getattr(self, "_local_cache", None)
        if got is None or got[0] != sig:
            towns = sorted((tuple(norm_tokens(t)) for t in self.priority), key=len, reverse=True)
            aliases = []
            for i, r in enumerate(rows):
                for n in [r["name"], *(r.get("aliases") or [])]:
                    toks = tuple(norm_tokens(n))
                    if not toks:
                        continue
                    aliases.append((toks, i))
                    for t in towns:      # "Sample Town Train Station" is "train station" too: then the area ranks it
                        k = next((j for j in range(len(toks) - len(t) + 1) if t and toks[j:j + len(t)] == t), None)
                        if k is not None and len(toks) > len(t):
                            aliases.append((toks[:k] + toks[k + len(t):], i))
                            break
            got = (sig, rows, NameIndex(aliases), {a for a, _i in aliases}, AddressPlaces(rows))
            self._local_cache = got
        return got[1], got[2], got[3], got[4]

    def places_at(self, address: str, lat: float, lon: float, extra=(), near=None, score: float = 0.0,
                  town: str = "", town_of=None) -> list[dict]:
        """The department's names at an address ("12 Example Ave" at its point, in town: AddressPlaces.at): each a place
        suggestion (kind "place", source "local", its name, its point; at: the address it was found at), alphabetical.
        Picked, it is that place as by its name, at the address typed."""
        _rows, _ix, _names, by_address = self._local_index(extra)
        ctx = near if isinstance(near, _Ctx) else _Ctx(near, self.priority)
        out = []
        for r, name in by_address.at(address, lat, lon, town, town_of):
            h = self._item("place", name, r.get("muni") or "", r["lat"], r["lon"], "local", 1.0, ctx,
                           category="local name", detail=address, address=address, at=address,
                           place_key=r.get("key") or "")
            h["score"] = score
            out.append(h)
        return out

    def _with_places_at(self, ranked: list[dict], extra, near, limit: int, town_of=None) -> list[dict]:
        """Each address with names at it: those names first, right before it; the rest in their order, limit in all
        (an address keeps its place in the list: at most limit - 1 names before it)."""
        out: list[dict] = []
        for r in ranked:
            if r["kind"] == "address" and len(out) < limit - 1:
                have = {(o["label"].lower(), o["lat"], o["lon"]) for o in out}
                at = [h for h in self.places_at(r["label"], r["lat"], r["lon"], extra, near, r["score"], r["sub"] or "",
                                                town_of)
                      if (h["label"].lower(), h["lat"], h["lon"]) not in have]
                for h in at[:limit - 1 - len(out)]:
                    h["sub"] = h["sub"] or r["sub"]
                    out.append(h)
            out.append(r)
        mine = {(o["label"].lower(), o["lat"], o["lon"]) for o in out if o.get("at")}
        out = [o for o in out if o.get("at") or (o["label"].lower(), o["lat"], o["lon"]) not in mine]
        return out[:limit]

    def _local(self, q: list[str], near, extra) -> list[dict]:
        rows, ix, _names, _addr = self._local_index(extra)
        if not rows:
            return []
        out = []
        for i, quality in ix.match(q):
            r = rows[i]
            out.append(self._item("place", r.get("label") or r["name"], r.get("muni") or "", r["lat"], r["lon"],
                                  "local", quality, near, LOCAL_BONUS, category="local name",
                                  detail=r.get("note") or r.get("address") or "", address=r.get("address") or "",
                                  place_key=r.get("key") or ""))
        return out

    def _streets(self, q: list[str], near) -> list[dict]:
        out = []
        for k, quality in self.street_ix.match(q, limit=6):
            sid = self.street_ids[k]
            st = self.gaz.streets[sid]
            for muni in list(st.addrs) or [None]:
                p = self.gaz._street_point(sid, muni)
                if p is None:
                    continue
                out.append(self._item("street", st.name, muni or p[2], p[0], p[1], "tiger", quality, near, -0.08))
        return out
