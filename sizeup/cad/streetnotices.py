"""Which street a place is on, and where on it, for a notice about a street (a road closed: notices.py, GitHub #1437).
Pure, over the matching the CAD already has (sizeup/cad/sources.py): the same street in the same town, a crossing for
both its streets. A town that isn't known matches nothing: a wrong "road closed" is worse than a missing one."""
from __future__ import annotations

import re

from sizeup.cad import sources as src

# a block, "A between B and C" ("&", "/"): its own street alone is closed
BETWEEN = re.compile(r"^(.*?)\s+between\s+(.+?)(?:\s+and\s+|\s*[&/]\s*)(.+)$", re.I)
# one numbered road by any of its names ("US 1", "Route 1", "Rt 1"); not "CT", a court
ROUTE_WORDS = frozenset(("us", "rt", "rte", "ny", "nys", "sr"))
FIELDS = ("address", "address_raw", "place_address", "geo_label", "cross_street", "geo_alts")


def _texts(row) -> list[str]:
    return [t for t in (src.match_address(row), row.get("address") or "", row.get("place_address") or "") if t]


def _part(text: str) -> str:
    part = src.street_part(text)
    m = BETWEEN.match(part)
    return m.group(1) if m else part


def _road(st: tuple) -> tuple:
    """A street (pre, suffix, name, post) with a numbered road's name said one way."""
    number = [w for w in st[2] if w[0].isdigit()]
    if len(number) == 1 and len(st[2]) > 1 and st[2] - set(number) <= ROUTE_WORDS:
        return st[0], st[1], frozenset(("rt", number[0])), st[3]
    return st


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


def town(row) -> str:
    """The town the place is in, as matching names it: the one its source's text says, else its map point's, else the
    one town whose street list has its street; '' when none of these says. Never a town the stored address only shows
    (a feed's jurisdiction guess: as lists.event_town)."""
    for text in (src.match_address(row), row.get("place_address") or ""):
        t = src._town(text)
        if t:
            return t
    label = "" if row.get("geo_alts") not in (None, "", "[]") else row.get("geo_label") or ""   # unsure: no town
    for part in reversed(label.split(",")[1:]):
        t = src.TOWN_OF.get(tuple(re.findall(r"[a-z0-9]+", part.lower())))
        if t:
            return t
    got = {t for text in _texts(row) for p in src.INTERSECTION.split(_part(text)) for t in src._street_towns(p)}
    return got.pop() if len(got) == 1 else ""


def on(mine: tuple, theirs: tuple) -> bool:
    """(town, streets) twice: a street of one is a street of the other, in one town."""
    (town_a, a), (town_b, b) = mine, theirs
    return bool(town_a) and town_a == town_b and any(src._same_street(x, y, (town_a,)) for x in a for y in b)


def opens(said, closed) -> bool:
    """Words that the road is open, said at `said`, are about the closure at `closed`: the same town and street, said of
    the whole street or of the very same spot (the same streets and house number)."""
    mine, theirs = of(said), of(closed)
    if not on(mine, theirs):
        return False
    parts = [src.street_part(src.match_address(r)) for r in (said, closed)]
    bare = not BETWEEN.match(parts[0]) and (src.place_key(parts[0]) or ("", "x"))[:2] == ("addr", "")
    number = [(src.place_key(_part(p)) or ("", ""))[:2] for p in parts]
    return bare or (mine[1] == theirs[1] and number[0] == number[1])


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
