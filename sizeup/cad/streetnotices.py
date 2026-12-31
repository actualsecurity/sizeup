"""Which street a place is on, and where on it, for a notice about a street (a road closed: notices.py, GitHub #1437).
Pure, over the matching the CAD already has (sizeup/cad/sources.py): the same street in the same town, a crossing for
both its streets. A town that isn't known matches nothing: a wrong "road closed" is worse than a missing one."""
from __future__ import annotations

import json
import re

from sizeup.cad import sources as src

# a block, "A between B and C" ("&", "/"): its own street alone is closed
BETWEEN = re.compile(r"^(.*?)\s+between\s+(.+?)(?:\s+and\s+|\s*[&/]\s*)(.+)$", re.I)
# one numbered road by any of its names ("US 1", "Route 1", "Rt 1"); not "CT", a court
ROUTE_WORDS = {"us": "us", "ny": "ny", "nys": "ny", "sr": "ny", "rt": "rt", "rte": "rt"}
FIELDS = ("address", "address_raw", "place_address", "geo_label", "cross_street", "geo_alts")


def _texts(row) -> list[str]:
    return [t for t in (src.match_address(row), row.get("address") or "", row.get("place_address") or "") if t]


def _part(text: str) -> str:
    part = src.street_part(text)
    m = BETWEEN.match(part)
    return m.group(1) if m else part


def _road(st: tuple) -> tuple:
    """A street (pre, suffix, name, post) with a numbered road's name said one way: "us", "ny" (a state road) or "rt"
    (either: "Route 9")."""
    number = [w for w in st[2] if w[0].isdigit()]
    if len(number) == 1 and len(st[2]) > 1 and st[2] - set(number) <= set(ROUTE_WORDS):
        kinds = {ROUTE_WORDS[w] for w in st[2] - set(number)}
        kind = "us" if "us" in kinds else "ny" if "ny" in kinds else "rt"
        return st[0], st[1], frozenset((kind, number[0])), st[3]
    return st


def _same(a: tuple, b: tuple, town_: str) -> bool:
    """Two of _road()'s streets are one, in one town: "Route 9" is US 9 or NY 9, which are not each other."""
    if a[2] != b[2] and "rt" in a[2] | b[2]:
        rest = (a[2] - {"rt", "us", "ny"}) == (b[2] - {"rt", "us", "ny"})
        if rest and a[2] & {"rt", "us", "ny"} and b[2] & {"rt", "us", "ny"}:
            a = (a[0], a[1], b[2], a[3])
    return src._same_street(a, b, (town_,))


def streets(row) -> set:
    """{(direction, suffix, name words, direction after)} of the streets a place is on; none for a place only."""
    out: set = set()
    for text in _texts(row):
        k = src.place_key(_part(text))
        if k is None:
            continue
        if k[0] == "addr" and k[4]:
            out.add(_road(k[2:]))
        elif k[0] == "x":
            out |= {_road(x) for x in k[1]}
    return out


def doubted(geo_alts) -> bool:
    """A card's readings (its geo_alts column) put its place in doubt: any but the other addresses its joined pages
    said (Cad._page_also: "kept"), which leave a place the map confirmed as sure as it was."""
    if geo_alts in (None, "", "[]", []):
        return False
    try:
        got = json.loads(geo_alts) if isinstance(geo_alts, str) else geo_alts
        return any(not a.get("kept") for a in got)
    except (ValueError, TypeError, AttributeError):
        return True


def town(row) -> str:
    """The town the place is in, as matching names it: the one its source's text says, else its map point's, else the
    one town whose street list has its street; '' when none of these says. Never a town the stored address only shows
    (a feed's jurisdiction guess: as lists.event_town)."""
    for text in (src.match_address(row), row.get("place_address") or ""):
        t = src._town(text)
        if t:
            return t
    label = "" if doubted(row.get("geo_alts")) else row.get("geo_label") or ""   # unsure: no town
    for part in reversed(label.split(",")[1:]):
        t = src.TOWN_OF.get(tuple(re.findall(r"[a-z0-9]+", part.lower())))
        if t:
            return t
    got = {t for text in _texts(row) for p in src.INTERSECTION.split(_part(text)) for t in src._street_towns(p)}
    return got.pop() if len(got) == 1 else ""


def on(mine: tuple, theirs: tuple) -> bool:
    """(town, streets) twice: a street of one is a street of the other, in one town."""
    (town_a, a), (town_b, b) = mine, theirs
    return bool(town_a) and town_a == town_b and any(_same(x, y, town_a) for x in a for y in b)


def _stretch(row) -> tuple[str, frozenset, frozenset]:
    """(house number, its streets, a block's ends): how much of a street a place is, by its address and the county's
    cross streets. A crossing is both its streets, however it is written."""
    part = src.street_part(src.match_address(row))
    named = lambda text: frozenset().union(*(streets({"address": p}) for p in src.INTERSECTION.split(text) if p.strip()))
    if m := BETWEEN.match(part):
        return "", named(m.group(1)), named(m.group(2)) | named(m.group(3))
    mine = named(part)
    number = (src.place_key(part) or ("", ""))
    number = number[1] if number[0] == "addr" else ""
    cross = src.street_part(row.get("cross_street") or "")
    others = named(cross) if cross and not number else frozenset()
    if len(mine) == 1 and len(others) == 1:
        return "", mine | others, frozenset()
    return number, mine, others


def whole_street(row) -> bool:
    """The text names a street (or a block of it) and no spot on it: no house number and no crossing."""
    number, mine, _others = _stretch(row)
    return not number and len(mine) == 1


def opens(said, closed) -> bool:
    """Words that the road is open, said at `said`, are about the closure at `closed`: the same town and street, said of
    the whole street (no block, crossing, cross street or house number) or of the very same stretch."""
    mine, theirs = of(said), of(closed)
    if not on(mine, theirs):
        return False
    a, b = _stretch(said), _stretch(closed)
    if not a[0] and len(a[1]) == 1 and not a[2]:
        return True
    alike = lambda x, y: len(x) == len(y) and all(any(_same(p, q, mine[0]) for q in y) for p in x)
    return a[0] == b[0] and alike(a[1], b[1]) and alike(a[2], b[2])


def of(row) -> tuple[str, set]:
    s = streets(row)
    return (town(row) if s else ""), s


def where(row) -> str:
    """Where on the street, as the notice gives it: "Sample Rd at Example Ave", "Sample Rd between A St and B St", a
    house number, else the street alone; '' for no street."""
    text = next((t for t in (row.get("address") or "", row.get("place_address") or "") if src.street_part(t)), "")
    part = src.street_part(text)
    if not part:
        return ""
    if m := BETWEEN.match(part):
        return f"{m.group(1)} between {m.group(2)} and {m.group(3)}"
    pieces = [p.strip() for p in src.INTERSECTION.split(part) if p.strip()]
    if len(pieces) > 1:
        return " at ".join(pieces)
    if re.match(r"\d+[a-z]?(-\d+[a-z]?)?\s", part, re.I):                  # a house: the nearest corner is not closed
        return part
    cross = [p.strip() for p in src.INTERSECTION.split(src.street_part(row.get("cross_street") or "")) if p.strip()]
    if len(cross) > 1:
        return f"{part} between {cross[0]} and {cross[1]}"
    return f"{part} at {cross[0]}" if cross else part
