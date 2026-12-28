"""Where a mutual-aid page's call is (from_monitor), beyond its own words:

    said_town   the other town the page says the call is in (dispatch.other_town: only beside a rig asked for by kind)
    other_page  only for a mutual aid page (said_town): another town's page within WINDOW_S for the same street, whose
                tones name a known town and whose tones or own address agree with ours, gives its clearly said house
                number to confirm ours, or fill it when ours was not heard (none, "000", or a number said twice and run
                together that fits it). Never over another number we heard clearly; two numbers said there: none. It
                never moves the call to another town. One indexed query of the pages around ours, never the whole log.
                What a person or a feed set is not touched here: this only reads into a page's own reading, which never
                overwrites them.
"""

from __future__ import annotations

import json
import re

from sizeup.dispatch import (SUFFIX, _norm, addresses, doubled_candidates, other_town, parse)
from sizeup.geo.pagegeo import home_towns

WINDOW_S = 900.0
MOST_PAGES = 40
OURS_STREET = re.compile(rf"(?:(\d+[a-z]?(?:-\d+)?) )?((?:[a-z]+ ){{1,4}}?{SUFFIX})")
def said_town(inc, known=()) -> str:
    """The one other town the incident's page readings say the call is in ('' for none, or two)."""
    found = {parse(t, known or None).town for t in getattr(inc, "page_text", None) or []} - {""}
    return found.pop() if len(found) == 1 else ""


def _street_key(street: str) -> str:
    from sizeup.cad.sources import _either_end, place_key
    k = place_key(f"1 {street}")
    if not k:
        return ""
    pre, suffix, name, post = st = k[2:]
    if post and _either_end(st, st):                      # "Sample Dr North" is "North Sample Dr"
        st = (post, suffix, name, frozenset())
    return repr(st)


def _numbers(text: str, key: str) -> set[str]:
    """The house numbers said clearly in front of that street (never "000": what is left of a run-together one)."""
    out = set()
    for a in addresses(text):
        num, street = a.split(" ", 1)
        if not num.startswith("0") and _street_key(street) == key:
            out.add(num)
    return out


def other_page(cad, inc, heard: str, town: str, at: float) -> dict | None:
    """{number, street, town, at, agrees} from another town's page for the same place, else None."""
    m = OURS_STREET.fullmatch(_norm(heard or "")) if town else None
    if m is None:
        return None
    number, street = m.group(1) or "", m.group(2)
    key = _street_key(street)
    if not key:
        return None
    texts = [str(t) for t in getattr(inc, "page_text", None) or []]
    mine = {number} if number and not number.startswith("0") else set()
    fits: set[str] = set()
    kind: set[str] = set()
    for t in texts:
        mine |= _numbers(t, key)
        fits |= doubled_candidates(t)
        kind.add(parse(t).category)
    kind -= {"unknown", "service"}
    rows = cad.store.q("SELECT id, start, text, tones FROM radio_traffic WHERE talkgroup IS NULL AND start >= ? AND "
                       "start <= ? AND tones != '' AND text != '' ORDER BY start DESC LIMIT ?",
                       (at - WINDOW_S, at + WINDOW_S, MOST_PAGES))
    pages = set(getattr(inc, "pages", None) or [])
    found: dict[str, dict] = {}
    for r in rows:
        if r["id"] in pages:
            continue
        try:
            tones = json.loads(r["tones"])
            names = [str(n) for t in tones for n in t.get("names") or [] if not t.get("other_page")]
            ours = any(t.get("ours") for t in tones if not t.get("other_page"))
        except (TypeError, ValueError, AttributeError):
            continue
        if ours or not names:                          # (unnamed tones may be ours: never "another town's")
            continue
        theirs = _numbers(r["text"], key)
        if not theirs:
            continue
        towns = home_towns(names)
        said_there = parse(r["text"]).town or other_town(_norm(r["text"]))
        if not towns or (said_there and said_there != town) or not (town in towns or said_there == town):
            continue
        their_kind = parse(r["text"]).category
        if kind and their_kind not in ("unknown", "service") and their_kind not in kind:
            continue                                   # a medical there and a fire here: two calls
        for n in theirs:
            found[n] = {"town": town, "at": r["start"]}
    if len(found) != 1:
        return None
    [(n, got)] = found.items()
    if (mine and mine != {n}) or (not mine and fits and n not in fits):
        return None                                    # we heard another number: another call, or theirs misheard
    return {"number": n, "street": street, "agrees": mine == {n}, **got}
