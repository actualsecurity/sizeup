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
    own_event   the county's later event of the page's kind at its place, dispatched around the page
    rate        (#1707) how likely the page belongs to each open call, best first, in either dispatch mode: shown and
                stored, never acted on. unsure: whether that answer is a doubtful one"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass

AROUND_S = 10 * 60.0        # a county event dispatched this close to a page, either side, may be the page's own
STREET_ONLY_S = 60 * 60.0   # a street with no number: only a call begun this recently
FEW_NUMBERS = 10            # house numbers this far apart on one street are close by

# rate(): what speaks for a call. Nothing has proved these yet: the stored ratings are there to check them (#1707)
SAME_ADDRESS, NAMED_PLACE, DIGIT_OFF = 60, 45, 40
RIGS_ON_IT, UPGRADE_SAID, SAME_KIND = 25, 40, 20
CLOSE_BY, CROSS_STREET, STREET_NO_NUMBER, FAR_ON_STREET = 25, 25, 25, 10
JUST_DISPATCHED, THIS_HOUR = 10, 5      # within AROUND_S, within STREET_ONLY_S: never enough to list a call
OTHER_KIND = 15                         # taken off
VERY, LIKELY, POSSIBLE = 70, 45, 20     # the least score of each level; under POSSIBLE: not listed
AT_MOST = 3
LISTED_AFTER_S = 30 * 60.0   # a call dispatched this long after the page is still listed; past AROUND_S at most
#                              "possible" unless it is the same address
# unsure(): the two best closer than this. Above what the time alone adds, below what any evidence of its own does
CLOSE_SCORES = 15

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


def _on_cross(mine: tuple, call: Open) -> bool:
    """The street is one of the call's cross streets."""
    for cross in re.split(r"\s+and\s+|\s*[/&]\s*", str(call.crosses or "").lower()):
        k = _key(f"1 {cross.strip()}") if cross.strip() else None
        if k and k[0] == "addr" and _one_street(mine, k):
            return True
    return False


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
    return _on_cross(mine, call)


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


# -- how likely (#1707) ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rating:
    id: int
    level: str                  # "very likely" | "likely" | "possible"
    score: int                  # stored, never shown
    reasons: tuple[str, ...]    # in words, the place first


def level(score: int) -> str:
    return "very likely" if score >= VERY else "likely" if score >= LIKELY else "possible" if score >= POSSIBLE else ""


def _place(page: Page, addresses: Sequence[str], call: Open) -> tuple[int, str, bool]:
    """(score, words, one digit off) of the best tie between the page's place and the call's; (0, "", False): none.
    One digit off: in or out ("misread"). Another digit of the same length ("near": the house next door may be it) is
    only a number close by (pagematch: neither for nor against)."""
    from sizeup.cad import pagematch
    from sizeup.cad.sources import halved
    from sizeup.cad.upgrade import fit
    mine, best = _key(page.said), (0, "", False)
    half = (_key(halved(page.said) or "") or ("", ""))[1] if mine else ""
    for address in addresses:
        theirs = _key(address)
        if mine and theirs and mine[0] == theirs[0] == "addr":
            if not _one_street(mine, theirs):
                continue
            apart = _numbers_apart(mine[1], theirs[1])
            number = pagematch.number_fit(mine[1], theirs[1], half)
            if not mine[1] or not theirs[1]:
                got = (STREET_NO_NUMBER, "same street", False)
            elif number in ("exact", "doubled", "range"):
                got = (SAME_ADDRESS, "same address", False)
            elif number == "misread":
                got = (DIGIT_OFF, "one digit off", True)
            elif apart is not None and (number == "near" or apart <= FEW_NUMBERS):
                got = (CLOSE_BY, f"{apart} number{'s' * (apart != 1)} away", False)
            else:
                got = (FAR_ON_STREET, "same street", False)
        elif page.said and fit(page.said, address) == "same":            # an intersection, a mile marker
            got = (SAME_ADDRESS, "same address", False)
        else:
            continue
        best = max(best, got, key=lambda x: x[0])
    if best[0] < NAMED_PLACE and _named(page, call):
        best = (NAMED_PLACE, "same named place", False)
    if not best[0] and mine and mine[0] == "addr" and _on_cross(mine, call):
        best = (CROSS_STREET, "cross street", False)
    return best


def _ago(page: Page, call: Open) -> tuple[int, str]:
    gap = page.at - call.dispatched
    if abs(gap) > STREET_ONLY_S:
        return 0, ""
    mins = int(abs(gap) / 60 + 0.5)
    words = f"dispatched {mins} min {'before' if gap > 0 else 'after'}" if mins else "dispatched the same minute"
    return JUST_DISPATCHED if abs(gap) <= AROUND_S else THIS_HOUR, words


def _may_be_very(page: Page, call: Open, place: int, evidence: bool, chosen: bool) -> bool:
    """What "very likely" may rest on: the same address; a named place with other evidence; a digit in or out that a
    join accepts; the upgrade rules' own choice. Never a number close by, a cross street or the street alone."""
    if place == SAME_ADDRESS or chosen or place == NAMED_PLACE and evidence:
        return True
    return place == DIGIT_OFF and same_place(page, call)


def _rate_one(page: Page, call: Open, theirs: bool, last: int | None, chosen: bool) -> Rating | None:
    from sizeup.cad.upgrade import usable
    addresses = [a for a in call.addresses if a and _in_town(page, a)]
    if call.addresses and not addresses:                            # another town
        return None
    place, where, off = _place(page, addresses, call)
    rigs = sorted(page.units & call.units)
    upgraded = call.id == last
    kin = bool(page.family & call.family)
    differ = bool(page.family and call.family) and not kin
    # the page states a place, the call has one, and nothing ties them
    elsewhere = not place and usable(page.said) and any(map(usable, addresses))
    other = elsewhere or other_number(page, call)
    if differ and other and not (off or rigs or upgraded):          # another kind of call at another number
        return None
    if not (place or rigs or upgraded or kin and not elsewhere):    # nothing speaks for it
        return None
    when, ago = _ago(page, call)
    score = place + when + RIGS_ON_IT * bool(rigs) + UPGRADE_SAID * upgraded + SAME_KIND * kin - OTHER_KIND * differ
    reasons = [where, f"{rigs[0]} is on it" if len(rigs) == 1 else f"{', '.join(rigs)} on it" if rigs else "",
               "same kind of call" if kin else "", "says upgrade of the last alarm" if upgraded else "", ago,
               "another kind of call" if differ else ""]
    if not _may_be_very(page, call, place, kin or bool(rigs) or upgraded, chosen and upgraded):
        score = min(score, VERY - 1)
    if call.dispatched > page.at + AROUND_S and place != SAME_ADDRESS:     # the county's event came well after
        score = min(score, LIKELY - 1)
    against = [w for w, so in (("another address", elsewhere),
                               ("says another call", bool(_SEPARATE.search(page.text or ""))),
                               ("another town's or department's page", theirs)) if so]
    if against:                                                     # never more than "possible"
        score = min(score, LIKELY - 1)
    named = level(score)
    return Rating(call.id, named, score, tuple(x for x in (*reasons, *against) if x)) if named else None


def rate(page: Page, calls: Sequence[Open], theirs: bool = False, last: int | None = None,
         chosen: bool = False) -> list[Rating]:
    """The open calls the page is at all plausibly part of, best first, at most AT_MOST. calls: no notices. theirs:
    another town's or department's page. last: the call the upgrade rules say "your last alarm" is (upgrade.which_call);
    chosen: they chose it (else they only ask).
    Read by no join: page_call alone joins."""
    then = {c.id: abs(page.at - c.dispatched) for c in calls}
    got = [r for c in calls
           if c.dispatched <= page.at + LISTED_AFTER_S and (r := _rate_one(page, c, theirs, last, chosen))]
    return sorted(got, key=lambda r: (-r.score, then[r.id], r.id))[:AT_MOST]


def unsure(ratings: Sequence[Rating]) -> bool:
    """Some call is plausible, and none is "very likely" or the two best are close together."""
    return bool(ratings) and (ratings[0].level != "very likely"
                              or len(ratings) > 1 and ratings[0].score - ratings[1].score < CLOSE_SCORES)
