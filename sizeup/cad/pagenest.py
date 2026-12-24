"""A page that may be a county call's second copy, shown inside that call's card (nested) instead of as a card of its
own. The county feed's event comes first, 60 Control's page (read by speech-to-text) a little later; when its address is
misread (a number twice, a letter off, a street missing) nothing proves it is that call, and until now it made a full
card of its own: a duplicate to find and dismiss. The page's record is kept as before (its card, its audio, "Merge into
#N"); only how it is shown changes: the county call's card carries a "Same call?" row, and a person taps Merge (the
existing merge_page) or Separate (its own card from then on, remembered in page_merges.separate_at).

    nested      the page's card is still queued, a page's own and untouched, and exactly ONE open county call could be
                the call: its dispatch within STRONG_S of the page (either way), its feed live and not over, no page
                on it yet, and nothing in the page clearly says another call. A person decides; nothing is merged here.
    clearly     a house number the page says that is not the county's (another number, the house next door, or a digit
    different   dropped or added with the street not the county's either: a number a misreading explains is not
                different), a street of ours named exactly that is not the county's, another town (the page says it, or its tones' towns don't include the call's), mutual aid
                on one side only, a second alarm named, another kind of call (an airport event, or a family of call that isn't the county's), a map point more than FAR_M from the call's (the number not
                the same), a highway marker more than a mile from the call's. Clearly different: the page keeps its own
                full card, exactly as before.
    two calls   two or more open county calls the page could belong to: its own full card (a person picks).
    pops out    the county call closes (or goes in service) while the page is undecided: its own card again (merge_state).

Pure decisions here; Sources gathers the incidents (Sources._nest_target)."""

from __future__ import annotations

import math
import re

FAR_M = 1200.0                       # a page's map point and the county's this far apart (with another number): another call
SECOND = re.compile(r"\b(?:(?:second|2nd|third|3rd|fourth|4th)\s+alarm|alarm\s+(?:two|2|three|3)\b|two\s+alarms?)", re.I)


def second_alarm(text: str) -> bool:
    """The page names a second (or later) alarm: another call, or the same one grown: never a copy of the first."""
    return bool(SECOND.search(text or ""))


def metres(a: tuple, b: tuple) -> float:
    (la, oa), (lb, ob) = a, b
    x = math.radians(ob - oa) * math.cos(math.radians((la + lb) / 2))
    return 6371000.0 * math.hypot(x, math.radians(lb - la))


def different(*, kind: bool = False, number: str, street: bool, town: str, mutual: bool, second: bool, far: bool, marker: str, other_street: bool = False) -> str:
    """Why the page is clearly another call ('' when it is not): number_fit's word for the page's house number against
    the county's ("" when either has none), whether the street is the county's (exact or one map reading), the town
    verdict ("differ" or ""), mutual aid on one side only, a second alarm named, the map points far apart, and the
    highway markers ("far" or ""), and a street of ours the page names exactly that is not the county's."""
    if kind:
        return "another kind of call"
    if second:
        return "names a second alarm"
    if mutual:
        return "mutual aid"
    if town == "differ":
        return "another town"
    if other_street:
        return "another street"
    if number in ("other", "near"):
        return "another house number"
    if number == "misread" and not street:
        return "another house number and street"
    if marker == "far":
        return "another mile marker"
    if far:
        return "another place on the map"
    return ""
