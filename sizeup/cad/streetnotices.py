"""Which street a place is on, and where on it, for a notice about a street (a road closed: notices.py, GitHub #1437).
Pure, over the matching the CAD already has (sizeup/cad/sources.py): the same street in the same town, a crossing for
both its streets. A town that isn't known matches nothing: a wrong "road closed" is worse than a missing one."""
from __future__ import annotations

import re

from sizeup.cad import sources as src

BETWEEN = re.compile(r"^(.*?)\s+between\s+.+?\s+and\s+.+$", re.I)     # a block: its own street alone is closed
FIELDS = ("address", "address_raw", "place_address", "geo_label", "cross_street")


def _texts(row) -> list[str]:
    return [t for t in (src.match_address(row), row.get("address") or "", row.get("place_address") or "") if t]


def _part(text: str) -> str:
    part = src.street_part(text)
    m = BETWEEN.match(part)
    return m.group(1) if m else part


def streets(row) -> set:
    """{(direction, suffix, name words, direction after)} of the streets a place is on; none for a place only."""
    out: set = set()
    for text in _texts(row):
        k = src.place_key(_part(text))
        if k is None:
            continue
        if k[0] == "addr" and k[4]:
            out.add(k[2:])
        elif k[0] == "x":
            out |= set(k[1])
    return out


def town(row) -> str:
    """The town the place is in, as matching names it: the one its source's text says, else its map point's, else the
    one town whose street list has its street; '' when none of these says. Never a town the stored address only shows
    (a feed's jurisdiction guess: as lists.event_town)."""
    for text in (src.match_address(row), row.get("place_address") or ""):
        t = src._town(text)
        if t:
            return t
    for part in reversed((row.get("geo_label") or "").split(",")[1:]):
        t = src.TOWN_OF.get(tuple(re.findall(r"[a-z0-9]+", part.lower())))
        if t:
            return t
    got = {t for text in _texts(row) for p in src.INTERSECTION.split(_part(text)) for t in src._street_towns(p)}
    return got.pop() if len(got) == 1 else ""


def on(mine: tuple, theirs: tuple) -> bool:
    """(town, streets) twice: a street of one is a street of the other, in one town."""
    (town_a, a), (town_b, b) = mine, theirs
    return bool(town_a) and town_a == town_b and any(src._same_street(x, y, (town_a,)) for x in a for y in b)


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
    if BETWEEN.match(part):
        return part
    pieces = [p.strip() for p in src.INTERSECTION.split(part) if p.strip()]
    if len(pieces) > 1:
        return " at ".join(pieces)
    cross = [p.strip() for p in src.INTERSECTION.split(src.street_part(row.get("cross_street") or "")) if p.strip()]
    if len(cross) > 1:
        return f"{part} between {cross[0]} and {cross[1]}"
    return f"{part} at {cross[0]}" if cross else part
