"""60 Control dispatching (#1665): a page at the place of a call the county has open is that call's, whatever its type
and however long it has run; the call sounds again. Never a notice's. Should the county then show an event of its own for the page, the
page moves there (own_event). Pure functions: what joins, and what moves. sizeup/cad/sources.py does it.

    page_call   "same" place: the address (a house number doubled, or a digit short or over), the named place or
                complex (only when the page's own address is no other street), or the street with no number and one
                call there, begun in the last hour. With another number than the call's: the same family of call, or
                with no type on either side, rigs the page names that are on it
                "near": the same street a few numbers away, or a cross street of the call; only the same family of
                call, and when the page names rigs already on it or nothing else of ours is open
    says        the page's address when its number or street is not the call's: the call and its alert show it
    own_event   the county's later event of the page's kind at its place, dispatched around the page"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

AROUND_S = 10 * 60.0        # a county event dispatched this close to a page, either side, may be the page's own
STREET_ONLY_S = 60 * 60.0   # a street with no number: only a call begun this recently
FEW_NUMBERS = 10            # house numbers this far apart on one street are close by

# the page says it is another call ("transmit a second alarm" is the same one growing), or is no call to join
_SEPARATE = re.compile(r"\b(?:(?:a )?(?:second|2nd|another|new|separate|different) (?:call|incident|run|job)\b|"
                       r"additional alarm at\b)", re.I)
_NEVER = re.compile(r"\b(?:cancel(?:l?ed|ling)?|disregard|stand(?:ing)? ?by|relocat\w+)\b", re.I)


@dataclass(frozen=True)
class Page:
    said: str                             # its address as heard
    at: float
    text: str = ""                        # its words
    units: frozenset = frozenset()        # the rigs it names
    towns: tuple[str, ...] = ()           # where it may be: named, else its tones' towns
    family: frozenset = frozenset()       # of the kind of call it says (pagematch.families)


@dataclass(frozen=True)
class Open:
    """A call that is open now."""
    id: int
    addresses: tuple[str, ...]            # every way its place is written
    dispatched: float
    county: bool                          # a CAD feed has it (else only we know it: asked, never joined)
    units: frozenset = frozenset()        # rigs on it
    crosses: str = ""                     # its cross streets as written
    names: tuple[str, ...] = ()           # its named place or complex
    family: frozenset = frozenset()       # of its type


@dataclass(frozen=True)
class Join:
    id: int
    tier: str                             # "same" | "near"


def _plain(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split())


def _key(address: str):
    from sizeup.cad.sources import place_key
    return place_key(address)


def _two_streets(a: frozenset, b: frozenset) -> bool:
    """A town's street list has both names, each as it is said: two streets, however alike."""
    from sizeup.cad.sources import STREETS
    return a != b and any({a, b} <= {st[2] for _, st, _ in rows} for rows in STREETS.values())


def _one_street(mine: tuple, theirs: tuple) -> bool:
    """Two numbered addresses' keys (sources.place_key) on one street: the same name (run together either way too; a
    sound-alike is the older rules' business), the same directions, and no suffix said on both that differs."""
    from sizeup.cad import pagematch
    if _two_streets(mine[4], theirs[4]):
        return False
    return bool(pagematch.spellings(mine[4]) & pagematch.spellings(theirs[4])) and mine[2] == theirs[2] \
        and mine[5] == theirs[5] and not (mine[3] and theirs[3] and mine[3] != theirs[3])


def _in_town(page: Page, address: str) -> bool:
    """The call's town is one the page may be in (unknown on either side: not against)."""
    from sizeup.cad.sources import _town, _towns_agree
    town = _town(address)
    return _towns_agree(page.said, address) and not (town and page.towns and not _town(page.said)
                                                     and town.lower() not in {t.lower() for t in page.towns})


def _digit_off(heard: str, typed: str) -> bool:
    """A digit short or over (pagematch.number_fit): between two single numbers, or against one in a range."""
    from sizeup.cad import pagematch
    from sizeup.geo.houserange import parse_number
    return (parse_number(heard) is None or parse_number(typed) is None) \
        and pagematch.number_fit(heard, typed) == "misread"


def _numbers_apart(a: str, b: str) -> int | None:
    """How far two house numbers are, a range from its nearer end (0 inside it); None when either has none."""
    from sizeup.geo.houserange import parse_number
    ends = []
    for number in (a, b):
        r, one = parse_number(number), re.match(r"\d+", number or "")
        if r is None and one is None:
            return None
        ends.append((r.lo, r.hi) if r else (int(one[0]),) * 2)
    (lo, hi), (other_lo, other_hi) = ends
    return max(lo - other_hi, other_lo - hi, 0)


def same_place(page: Page, call: Open) -> bool:
    """The page's place is the call's: its address (number doubled, or one digit off), or the call's named place.
    With another number than the call's, only the same kind of call."""
    from sizeup.cad.upgrade import fit
    mine = _key(page.said)
    there = False
    for address in call.addresses:
        if not address or not _in_town(page, address):
            continue
        theirs = _key(address)
        numbered = mine and theirs and mine[0] == theirs[0] == "addr"
        if numbered and not _one_street(mine, theirs):
            continue
        if fit(page.said, address) == "same" or numbered and _digit_off(mine[1], theirs[1]):
            there = True
            break
    return (there or _named(page, call)) and (not other_number(page, call) or _kin(page, call))


def _kin(page: Page, call: Open) -> bool:
    """The same family of call; with no type on either side, only the rigs the page names being on it says so."""
    if page.family and call.family:
        return bool(page.family & call.family)
    return bool(page.units & call.units)


def _in_name(page: Page, call: Open) -> bool:
    said = f" {_plain(page.said)} "
    return any(f" {_plain(n)} " in said for n in call.names if len(_plain(n)) >= 6)


def _on_a_street(mine: tuple, call: Open) -> bool:
    return any((k := _key(a)) and k[0] == "addr" and _one_street(mine, k) for a in call.addresses if a)


def _named(page: Page, call: Open) -> bool:
    """The page says the call's named place, and its own address is no other street."""
    words = f" {_plain(page.said)} {_plain(page.text)} "
    if not any(len(n) >= 6 and f" {n} " in words for n in map(_plain, call.names)):
        return False
    mine = _key(page.said)
    return not (mine and mine[0] == "addr" and (mine[1] or mine[3])) or _in_name(page, call) or _on_a_street(mine, call)


def other_number(page: Page, call: Open) -> bool:
    """The page has a house number and the call has numbers, none of them it (said twice or a range's run together are)."""
    from sizeup.cad import pagematch
    from sizeup.cad.sources import halved
    mine = _key(page.said)
    if not mine or mine[0] != "addr" or not mine[1]:
        return False
    half = (_key(halved(page.said) or "") or ("", ""))[1]
    numbers = [k[1] for a in call.addresses if a and (k := _key(a)) and k[0] == "addr" and k[1]]
    return bool(numbers) and not any(
        pagematch.number_fit(mine[1], n, half) in ("exact", "doubled", "range") for n in numbers)


def says(page: Page, call: Open) -> str:
    """The page's own number and street when either is not the call's (the call and its alert show it), else ""."""
    mine = _key(page.said)
    if not mine or mine[0] != "addr" or not (mine[1] or mine[3]) or _in_name(page, call):
        return ""
    if _on_a_street(mine, call) and not other_number(page, call):
        return ""
    return page.said.split(",")[0].strip()


def _street_only(page: Page, call: Open) -> bool:
    mine = _key(page.said)
    if not mine or mine[0] != "addr" or mine[1] or not mine[3]:         # a street with its suffix, no number
        return False
    return any((k := _key(a)) and k[0] == "addr" and _one_street(mine, k)
               and _in_town(page, a) for a in call.addresses if a)


def near_place(page: Page, call: Open) -> bool:
    """A few numbers away on the same street, or on a cross street of the call."""
    mine = _key(page.said)
    if not mine or mine[0] != "addr":
        return False
    for address in call.addresses:
        k = _key(address)
        if not k or k[0] != "addr" or not _in_town(page, address):
            continue
        apart = _numbers_apart(mine[1], k[1])
        if apart is not None and apart <= FEW_NUMBERS and _one_street(mine, k):
            return True
    for cross in re.split(r"\s+and\s+|\s*[/&]\s*", str(call.crosses or "").lower()):
        k = _key(f"1 {cross.strip()}") if cross.strip() else None
        if k and k[0] == "addr" and _one_street(mine, k):
            return True
    return False


def never_joins(text: str) -> bool:
    """The page says it is another call, or cancels or stands somebody by."""
    return bool(_SEPARATE.search(text or "") or _NEVER.search(text or ""))


def page_call(page: Page, calls: Sequence[Open], theirs: bool = False) -> Join | None:
    """The open county call a page is part of. theirs: another town's or department's page. None: the older rules
    (a card of its own, "Same call?")."""
    if theirs or never_joins(page.text):
        return None
    county = [c for c in calls if c.county and c.dispatched <= page.at + AROUND_S]   # (never one begun since)
    same = [c for c in county if same_place(page, c)]
    mine = _key(page.said)
    if mine and mine[0] == "addr" and not mine[1]:           # no number: a recent call, or one whose place is named
        same = [c for c in same if _named(page, c) or page.at - c.dispatched <= STREET_ONLY_S]
    if not same:
        there = [c for c in county if _street_only(page, c)]
        same = there if len(there) == 1 and page.at - there[0].dispatched <= STREET_ONLY_S else []
    if len(same) > 1:                                      # two there: the one dispatched around the page
        same = [c for c in same if abs(page.at - c.dispatched) <= AROUND_S]
        if len(same) != 1:
            return None
    if same:
        return Join(same[0].id, "same")
    near = [c for c in county if near_place(page, c) and page.family & c.family        # the same family of call only
            and (page.units & c.units or len(calls) == 1)]
    return Join(near[0].id, "near") if len(near) == 1 else None


def own_event(page: Page, joined: Open, event: Open) -> bool:
    """A county event that came after the page joined a call: the page's own. The kind of call the page says (unknown
    on either side: not it), at the page's place, dispatched around the page, and closer to it than the joined call
    was."""
    return (event.county and event.id != joined.id and bool(page.family & event.family)
            and abs(page.at - event.dispatched) <= AROUND_S
            and abs(page.at - event.dispatched) < abs(page.at - joined.dispatched)
            and not never_joins(page.text) and same_place(page, event))
