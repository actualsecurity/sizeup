"""A page against the county feed's incident it may be: a scored decision, after the strict rules (sizeup/cad/sources.py
match_all: "match", "street only", "doubled", "misheard") found nothing to join. The feed is the primary, paging the
backup. A false join hides a real call, which is far worse than a duplicate card: a join needs the place itself, and
anything weaker is only a button for a person.

    candidates  every open incident a feed has whose feed event is still open (not closed, not in service), dispatched
                (else first seen) at most WINDOW_S before the page and AFTER_S after it
    strong      the page joins that incident (no card of its own; "Page hh:mm matched by: ..." on its timeline) only
                when ALL of:
                  - unique: it is the only such incident (two open county calls in the window: a person picks)
                  - no page is on it yet
                  - the street exactly the feed's (exact_street: the same name, directions and the same suffix, said
                    on both; a direction said at the other end, "Sample Rd W" for "W SAMPLE RD", and a name split or
                    joined, "Park View" for "PARKVIEW", are the same street, unless the town's list has
                    both as two streets); a street the page misheard ("snapped") is weak at most, but for one
                    letter off (below)
                  - one letter off (one_letter): the page's street one edit from the feed's in one word (a letter
                    wrong, in, out, or two swapped: one_letter_name; that word letters only, SHORT letters or more,
                    the other words the same), the same directions and suffix said, the feed's street on the map, a
                    street list for every one of the call's towns, and no other street there as close to the heard
                    name, its words run together in any order (spellings: the same, one edit, or within SNAP_MARGIN
                    of the feed's similarity: a street of ours one letter from another is never guessed at), the
                    house number exactly the feed's (never doubled, misread or near), the same family of call (both
                    known): then as an exact street
                  - the feed's location has a house number
                  - the feed is fresh: its last report "ok" and recent (the page's own event may simply be late)
                  - the page within STRONG_S (sources.SAME_CALL_S) of the feed's dispatch
                  - nothing against it (below)
                  - and the PLACE ITSELF: the named place (the feed's "@NAME", the department's common place at the
                    feed's address or its aliases, #575/#584/#612) said on the page, or the house number the same,
                    said twice and run together ("412412" for 412) or the feed's range run together ("3032" for
                    30-32). A name the places list also has at another address (a chain's two stores) never is, and
                    one that is only town names, department or agency words or the street's own words ("PORT
                    CHESTER", "SAMPLE POST" on Sample Post Rd) is no name. A
                    cross street, the family of call or being the only open call are supporting evidence only (shown),
                    never enough. A cross street the page says is compared as the map spells it (snapped over every
                    known street, any town); one near no known street at all (garbled) is no evidence either way
                    (with no street list, compared as said)
    against     on the street as typed, any house number but the same or doubled (one digit off, "418" or "413" for
                412, is the house next door); on a misheard street another number ("near" stays neutral there, a digit
                in or out is for it); another of the department's places on that street (a misheard one: the feed's)
                named, or the feed's own name when the list has it elsewhere too and the page says no number of ours;
                cross streets with none in
                common; apparatus on both sides, none in common (one building, two calls);
                another town the page says the call is in or goes to ("in / to <town>": a town named as a landmark,
                "by the Sample border", is no evidence); a mutual-aid page ("mutual aid", "to the City of ...")
                against an event that is not mutual aid
    units       (corroborated) strong too, without the place itself, when the page's own words and the feed's
                dispatch agree on the call: the street the same or snapped to the feed's; the page's apparatus on the
                feed's units (corroborated_units, our own counted: with the place's number, UNITS_MIN at least in
                common and half the page's; with a garbled number or none, UNITS_OTHER at least and every one of the
                page's); within STRONG_S; not taken, the feed fresh; never with another house number clearly said (a
                merge is offered) nor, without the place's number or name, a phrase plainly another call's;
                nothing else against it but another town said where both towns are ours, or the feed's street runs in
                both (town_near: a border street), for a house number that fits (FITS: the place's, misread or near).
                Never with mutual aid, other cross streets, another of our places named, or another town with another
                number. Two such on one street at once: the one whose number fits, if only one does; else a person
                picks (weak). A page's type is a guess (a unit's name, a cross street, a garbled word): never against
                a join (the feed's type stands after it), only for one when the families agree
    asked       strong too, without any street, when the page's requests are the county's (#1444, sizeup/cad/
                pagerequests.py: "<town>, one engine", "<town>, your tower ladder", "<town> full response" against the
                event's requirement codes and units): REQUESTS_MIN at least of a rig's kind ("full response" is on
                nearly every page of our own, and never counts), every request listed, no place stated or one that agrees in part with the
                call's (a street like it, with no other house number or suffix: Sources._same_place; or a street's
                name misheard as none: Sources._misheard_street, then within MISHEARD_S, and by LIKE_* when the name
                is like a street of another suffix), the only open
                county call dispatched within STRONG_S of the page, itself within REQUESTS_S (heard about as the county
                dispatches; a later page may be the next call, whose event is not listed yet), no page on it, the feed
                fresh, and nothing that says another call (Sources._asked: another address on the map, another town or
                place, another kind of call, a second alarm, a far map point, an emergency word its type does not
                cover). Fewer, or one not listed: weak (and nested, "Same call?", within REQUESTS_S)
    weak        the street the same (or snapped), not strong, at most one thing against it and never another house
                number, another town or mutual aid: the page makes its own card exactly as before (its notes, the
                dispatch mode's handling unchanged), and the card shows "Merge into #N" (a person decides,
                Sources.merge_page; unmerge_page undoes it). Kept in page_merges only: never a "possibly the same" note
    none        anything else

A weak or none page with something tying it to the one open feed call it may still be, and nothing against it, is not a
full card of its own: it is shown nested in that call's card, "Same call?", until a person merges or separates it
(sizeup/cad/pagenest.py).

Only ever a page's location (speech-to-text) against a feed's typed one. Pure: Sources gathers the incidents."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

WINDOW_S = 10 * 60.0          # the feed's dispatch at most this long before the page (a merge offered) ...
AFTER_S = 60.0                # ... or this long after it (the feed's event first seen after the page: its dispatch time)
STRONG_S = 5 * 60.0           # joined only this close (sources.SAME_CALL_S: "the 5-min rule alone decides")
UNITS_MIN = 2                 # apparatus a page and the feed's incident share for a join on the units (corroborated)
UNITS_OTHER = 3               # ... with another house number (or none): and every one the page names
REQUESTS_S = 90.0             # "asked": the page heard at most this long before or after the feed's dispatch
MISHEARD_S = 120.0            # ... or this long, where the address agrees in all but a street's name on no list
# ... and where that name is like a street listed under another suffix, only with all of this: requests of a rig's kind,
# the departments they are of, and this long about the dispatch
LIKE_REQUESTS_MIN, LIKE_DEPARTMENTS_MIN, LIKE_S = 3, 3, 30.0
REQUESTS_MIN = 2              # ... and this many requests of a rig's kind on the event at least ("full response" never)
FITS = ("exact", "doubled", "range", "misread", "near")   # a house number close enough beside the units (a digit
                                                         # garbled)
PLACE_NUMBER = ("exact", "doubled", "range")             # ... the place's own number (the place itself)

# The families of call a type and subtype are (data/cad_lists.json): two types are compatible when they share one. An
# alarm, a hazard or an investigation with no subtype may be several. A car fire is never a building's alarm.
FAMILY_SUB = {
    ("HAZARD", "GAS"): {"gas"}, ("HAZARD", "GAS-LEAK"): {"gas"}, ("HAZARD", "GAS-LINE"): {"gas"},
    ("INVEST", "GAS-ODOR"): {"gas"}, ("INVEST", "GAS-OUT"): {"gas"}, ("ALARM", "GAS"): {"gas"},
    ("ALARM", "CO-COMM"): {"co"}, ("ALARM", "CO-RESD"): {"co"}, ("INVEST", "CO-NO"): {"co"}, ("INVEST", "CO-YES"): {"co"},
    ("ALARM", "COMM"): {"building"}, ("ALARM", "RESD"): {"building"}, ("ALARM", "TROUB"): {"building"},
    ("ALARM", "MED"): {"ems"}, ("INVEST", "INSIDE"): {"building", "gas", "co"}, ("INVEST", "OUTSIDE"): {"outside", "gas"},
    ("INVEST", "ELECT"): {"electric", "building"}, ("HAZARD", "WIRES"): {"electric"}, ("HAZARD", "TRANS"): {"electric"},
    ("HAZARD", "TREE"): {"tree"}, ("HAZARD", "TREERD"): {"tree"}, ("HAZARD", "HAZMAT"): {"hazmat"},
    ("HAZARD", "FLUID"): {"hazmat"}, ("HAZARD", "BOMB"): {"police"}, ("HAZARD", "AIRCRAFT"): {"airport"},
    ("SERVICE", "SPRINK"): {"water", "building"}, ("SERVICE", "WEATHER"): {"water", "tree"},
    ("MA", "EMS"): {"ems"}, ("MA", "EMS-A"): {"ems"}, ("MA", "FIRE"): {"building"},
}
FAMILY_TYPE = {
    "STRU": {"building"}, "BRUSH": {"outside"}, "MVF": {"vehicle"}, "MVA": {"vehicle"}, "ALS": {"ems"}, "BLS": {"ems"},
    "RESCUE": {"rescue"}, "AIRPORT": {"airport"}, "SERVICE": {"service", "water"},
    "ALARM": {"building", "co", "gas"}, "INVEST": {"building", "outside", "gas", "co", "electric"},
    "HAZARD": {"gas", "electric", "hazmat", "tree"},
}
NAME_NOISE = {"the", "of", "and", "at", "inc", "llc", "corp", "co"}


def families(typ: str, sub: str = "") -> frozenset:
    """The families a type is ("HAZARD", "GAS" -> {"gas"}); empty: no type, or one that says nothing (DRILL, NOTIF)."""
    typ, sub = str(typ or "").upper(), str(sub or "").upper()
    got = FAMILY_SUB.get((typ, sub))
    if got is None:
        got = FAMILY_TYPE.get(typ, set())
    return frozenset(got)


def number_fit(heard: str, typed: str, halved: str = "") -> str:
    """A page's house number (heard) against a feed's (typed): "exact"; "doubled" (said twice, run together: halved is
    the page's number halved, sources.halved); "range" (the feed's range said with its two numbers run together:
    "3032" for "30-32"); "misread" (a digit in or out, fuzzy.misread: only a misheard street's);
    "near" (the same length, one digit another: neither for nor against); "other" (another number); "" when either
    side has none. A building's range ("14-16", sizeup/geo/houserange.py) is each of its numbers: "16" for "14-16" is
    exact; "18" (the house past it) is not; "17" or "15" (across the street) is not."""
    from sizeup.cad.fuzzy import misread
    from sizeup.geo import houserange
    a, b = str(heard or "").lower(), str(typed or "").lower()
    if not a or not b:
        return ""
    if a == b or houserange.same_number(a, b):
        return "exact"
    if halved and houserange.same_number(halved.lower(), b):
        return "doubled"
    ra, rb = houserange.parse_number(a), houserange.parse_number(b)
    if ra is None and rb is not None and len(a) >= 4 and a in {f"{rb.lo}{rb.hi}{rb.letter.lower()}",
                                                               re.sub(r"[^0-9a-z]", "", rb.written.lower())}:
        return "range"                               # "3032" for 30-32: the building's range said, run together
    if ra is not None or rb is not None:             # a range: the best fit of its numbers
        fits = {number_fit(x, y) for x in (sorted(ra.labels()) if ra else [a]) for y in (sorted(rb.labels()) if rb else [b])}
        return next((f for f in ("misread", "near") if f in fits), "other")
    if misread(a, b):
        return "misread"
    da, db = re.sub(r"\D", "", a), re.sub(r"\D", "", b)
    if da and len(da) == len(db) and sum(x != y for x, y in zip(da, db)) == 1:
        return "near"
    return "other"


def one_edit(a: str, b: str) -> bool:
    """Two street names (lower case) one edit apart: a letter wrong, one in or out, or two side by side swapped
    ("samplefird" / "sampleford", "sampel" / "sample"); never the same, never a name under fuzzy.SHORT letters."""
    from sizeup.cad.fuzzy import SHORT
    a, b = re.sub(r"[^a-z0-9]", "", str(a or "").lower()), re.sub(r"[^a-z0-9]", "", str(b or "").lower())
    if a == b or min(len(a), len(b)) < SHORT or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]]
                                  and a[diff[1]] == b[diff[0]])
    long, short = (a, b) if len(a) > len(b) else (b, a)
    return any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def one_letter_name(heard, typed) -> bool:
    """Two street names (_street's name words) one letter apart: as many words, all but one the same, and that one
    word one_edit from the other's, letters only (a digit is another road: "Route 120" / "Route 1201") and of
    fuzzy.SHORT letters or more on both sides ("Hill" / "Mill" are two streets)."""
    from sizeup.cad.fuzzy import SHORT
    h, t = set(heard or ()), set(typed or ())
    if len(h) != len(t) or len(h - t) != 1 or len(t - h) != 1:
        return False
    (a,), (b,) = h - t, t - h
    return (a.isalpha() and b.isalpha() and min(len(a), len(b)) >= SHORT and one_edit(a, b))


def spellings(words) -> set[str]:
    """A street name's words run together in every order ("sample fird" -> {"samplefird", "firdsample"}): how a page
    may say it with or without the space (at most four words: every order; more: as sorted)."""
    from itertools import permutations
    w = sorted(str(x).lower() for x in words or ())
    return {"".join(p) for p in permutations(w)} if len(w) <= 4 else {"".join(w)}


def name_words(name: str) -> list[str]:
    """A place's name (or a page's text) as compared: the place search's words (commonplaces.name_key), no filler."""
    from sizeup.cad.commonplaces import name_key
    return [w for w in name_key(name).split() if w not in NAME_NOISE]


def name_key_of(name: str) -> str:
    return " ".join(name_words(name))


def says_name(text_words: list[str], name: str) -> bool:
    """The page's words (name_words of its text) say this place's name: its words, in order, side by side. A name of
    one short word ("Ace") is too loose: never."""
    w = name_words(name)
    if not w or (len(w) == 1 and len(w[0]) < 5):
        return False
    n = len(w)
    return any(text_words[i:i + n] == w for i in range(len(text_words) - n + 1))


@dataclass
class Evidence:
    """One feed incident against the page: for (what joins it), against (what says another call), and the verdict."""
    inc: dict
    street: str = ""                                  # "" | "same" (exact_street) | "snapped" (misheard: the map's)
    one_letter: bool = False                          # snapped: one letter off the feed's, no other street that close
    number: str = ""                                  # number_fit's
    feed_numbered: bool = False                       # the feed's location has a house number
    place: str = ""                                   # the named place said on the page (for)
    other_place: str = ""                             # another place on that street said on the page (against)
    elsewhere: str = ""                               # the feed's name said, no number of ours, the list has it at
                                                      # another address too (against: never the place itself)
    elsewhere_near: bool = False                      # ... on that street, or in a town the page names
    cross: str = ""                                   # "" | "match" | "differ"
    family: str = ""                                  # "" | "same" | "differ"
    units: str = ""                                   # "" | "common" (one not ours) | "own" (only ours) | "differ"
    shared: int = 0                                   # apparatus in common (ours too)
    page_units: int = 0                               # apparatus the page names
    town: str = ""                                    # "" | "differ"
    town_ours: bool = False                           # ... both the page's and the event's among our tones' towns
    town_near: bool = False                           # ... both ours, or the feed's street runs in both (a border)
    town_border: bool = False                         # ... near only by the street on both towns' lists
    feed_town_ok: bool = True                         # the feed's town one the page may be in (its tones', said), or
                                                      # none given
    feed_town_border: bool = False                    # ... else a border street's other side (its street on both lists)
    dirs_same: bool = True                            # the directions before and after the name, as said on both
    mutual: str = ""                                  # "" | "differ" (a mutual-aid page, an event that isn't)
    emergency: bool = False                           # neither the call's number nor its name, units shared, and the
                                                      # page plainly says another call (pagenest.another_call)
    fresh: bool = False                               # the feed's last report ok and recent
    taken: bool = False                               # a page is on it already
    lag_s: float = 0.0                                # the page's time - the feed's dispatch
    asked: list = field(default_factory=list)         # the page's requests the event lists ("asked")
    window: float = 0.0                               # ... heard this long about its dispatch (0: REQUESTS_S)
    unlisted: list = field(default_factory=list)      # ... and those it doesn't
    decision: str = "none"
    why: list[str] = field(default_factory=list)      # "matched by" / "not joined: ..." as the timeline says it

    def _number_for(self) -> bool:
        return self._own_number() or (self.number == "misread" and self.street == "snapped")

    def _own_number(self) -> bool:
        """The place's own number: the same or said twice; its range run together only on the street as typed."""
        return self.number in ("exact", "doubled") or (self.number == "range" and self.street == "same")

    def _number_against(self) -> bool:
        if self.street == "same":
            return self.number in ("misread", "near", "other")
        return self.number == "other"

    def _the_place(self) -> bool:
        """The place itself: its name said, or its house number (the same, said twice, or its range run together)."""
        return bool(self.place) or self._own_number()

    def pros(self) -> list[str]:
        out = []
        if self.place:
            out.append(f"place {self.place}")
        if self._number_for():
            out.append({"exact": "house number", "doubled": "house number said twice",
                        "range": "house number (its range run together)",
                        "misread": "house number (a digit misheard)"}[self.number])
        if self.cross == "match":
            out.append("cross street")
        if self.family == "same":
            out.append("type family")
        return out

    def _street_ok(self) -> bool:
        """The street enough for a join: the feed's exactly, or one letter off it with the number exact and the same
        family of call."""
        return self.street == "same" or (self.street == "snapped" and self.one_letter and self.number == "exact"
                                         and self.family == "same")

    def kinds(self) -> list[str]:
        """The evidence's kinds, for the log (never a location or a name)."""
        if self.asked:
            return [f"requests {len(self.asked)}"]
        street = "street one letter" if self.street == "snapped" and self.one_letter else "street"
        return [street, *(k for k, on in (("place", self.place), ("number", self._number_for()),
                                             ("units", self.shared >= UNITS_MIN), ("cross", self.cross == "match"),
                                             ("type", self.family == "same"), ("border", self.town == "differ")) if on)]

    def cons(self) -> list[str]:
        out = []
        if self._number_against():
            out.append("another house number")
        if self.other_place:
            out.append(f"names {self.other_place}")
        if self.elsewhere:
            out.append(f"names {self.elsewhere} (also elsewhere)")
        if self.cross == "differ":
            out.append("other cross streets")
        if self.family == "differ" and not self.type_overruled():   # a page's type is a guess: never over the
            out.append("another kind of call")                      # apparatus dispatched there
        if self.units == "differ":
            out.append("other units")
        if self.town == "differ":
            out.append("another town")
        if self.mutual == "differ":
            out.append("mutual aid")
        return out

    def corroborated_units(self) -> bool:
        """The page's apparatus on the feed's: for the place's own number (PLACE_NUMBER) UNITS_MIN at least in common
        and at least half of what the page names; for any other number or none, UNITS_OTHER at least and every one the
        page names (two rigs sent next door is the house next door; three or more, all of them, is the same call)."""
        if self._own_number():
            return self.shared >= UNITS_MIN and self.shared * 2 >= self.page_units
        return self.shared >= UNITS_OTHER and self.shared >= self.page_units

    def type_overruled(self) -> bool:
        """The page's type (a guess) is no evidence against: its apparatus corroborate the call, and either one of
        them is not our own (ours go to every call of ours: two of them may be another call at one building) or
        UNITS_OTHER at least are shared."""
        return self.corroborated_units() and (self.units == "common" or self.shared >= UNITS_OTHER)

    def corroborated(self, any_number: bool = False) -> bool:
        """The units' join (module doc "units"), the uniqueness on the street aside. Never with another house number
        said (any_number: that aside, for a merge offered) or words plainly another call's."""
        if self.emergency or (self.number == "other" and not any_number):
            return False
        if not (self.street and self.corroborated_units() and -STRONG_S <= self.lag_s <= STRONG_S and not self.taken
                and self.fresh):
            return False
        if not self.feed_town_ok and not (self.feed_town_border and self._own_number()):
            return False                                 # the feed's town: only a border street's, at its own number
        if self.street == "snapped" and (not self.dirs_same or self.number not in FITS):
            return False                                 # "Sample Ave" for "S Sample Ave", or a misheard street and
        #                                                  another number: maybe another place
        if self.family == "differ" and not self.type_overruled():
            return False                                 # another kind of call, only our own two rigs on both
        if self.mutual == "differ" or self.cross == "differ" or self.other_place or self.elsewhere_near:
            return False
        if self.town == "differ" and not (self.town_near and (self._own_number() if self.town_border else
                                                              self.number in FITS)):
            return False                                 # our other town: a number that fits; a border street (a
        #                                                  name both towns have): its own number
        return True


def decide(evs: list[Evidence]) -> Evidence | None:
    """The verdict on each candidate (decision, why) and the one to act on: the single strong one, else the nearest
    weak one, else None."""
    unique = len(evs) == 1
    for e in evs:
        pros, cons = e.pros(), e.cons()
        timely = -STRONG_S <= e.lag_s <= STRONG_S
        offer = e.number == "other" and e.corroborated(any_number=True)   # all but the number: a person's to say
        if (not e.street or e.town == "differ" or e.mutual == "differ" or e._number_against()
                or len(cons) > 1) and not offer:
            e.decision = "none"
        elif (unique and not e.taken and e._street_ok() and e.feed_numbered and e.fresh and timely and not cons
              and e._the_place()):
            e.decision = "strong"
        else:
            e.decision = "weak"
        street = "street" + (" (one letter misheard)" if e.street == "snapped" and e.one_letter else
                             " (as the map spells it)" if e.street == "snapped" else "")
        misheard = ([] if e.street == "same" else
                    ["the street misheard"] if not e.one_letter else
                    [x for x, on in (("the street misheard, the house number not the county's exactly",
                                      e.number != "exact"),
                                     ("the street misheard, the type family not known the same", e.family != "same"))
                     if on])
        if e.decision == "strong":
            e.why = [street, "the only open county call", *pros]
        elif e.decision == "weak":
            e.why = [street, *pros] + [f"not joined: {x}" for x in (
                *([] if unique else ["another open county call"]), *(["a page is on it"] if e.taken else []),
                *misheard,
                *([] if e.feed_numbered else ["no house number from the county"]),
                *([] if e.fresh else ["the county feed not fresh"]),
                *([] if timely else [f"{round(abs(e.lag_s) / 60)} min from the county's dispatch"]),
                *cons, *([] if e._the_place() else ["neither the place's name nor its number"]))]
    strong = [e for e in evs if e.decision == "strong"]
    if strong:
        return strong[0]
    corr = _by_units(evs)
    if corr is not None:
        return corr
    weak = sorted((e for e in evs if e.decision == "weak"), key=lambda e: abs(e.lag_s))
    return weak[0] if weak else None


def _by_units(evs: list[Evidence]) -> Evidence | None:
    """The one candidate the units join (Evidence.corroborated) when nothing else was strong: alone of the open calls
    on the page's street, or the only one of them whose house number fits. Marked strong, with its why."""
    on = [e for e in evs if e.street]
    good = [e for e in on if e.corroborated()]
    if not good:
        return None
    if len(on) > 1:
        fit = [e for e in good if e.number in FITS]
        if len(fit) != 1 or any(x.number in FITS for x in on if x is not fit[0]):
            return None                                  # two calls on that street: a person picks
        good = fit
    e = good[0]
    e.decision = "strong"
    street = "street" + (" (as the map spells it)" if e.street == "snapped" else "")
    e.why = [street, f"{e.shared} units dispatched", *e.pros(),
             *(["town on the border"] if e.town == "differ" else []),
             *(["house number not the county's"] if not e._own_number() and e.number else [])]
    return e


def by_requests(e: Evidence) -> Evidence | None:
    """The verdict on the one open county call a page's requests are compared with (module doc "asked")."""
    if e.taken or not e.asked or len(e.unlisted) > len(e.asked):
        return None
    timely = abs(e.lag_s) <= (e.window or REQUESTS_S)
    rigs = [x for x in e.asked if not x.endswith("full response")]
    short = ([] if len(rigs) >= REQUESTS_MIN else ["fewer than two rigs asked"]) + \
        [f"{x} not listed" for x in e.unlisted] + ([] if timely else ["not at the county's dispatch"]) + \
        ([] if e.fresh else ["the county feed not fresh"])
    e.decision = "weak" if short else "strong"
    e.why = [f"asked for {', '.join(e.asked)}", *([f"not joined: {x}" for x in short] or ["the only open county call"])]
    return e


def exact_street(a: tuple, b: tuple, mapped=(), twin: bool = False) -> bool:
    """(pre, suffix, name, post) twice, strictly: the same name, the same directions and the same suffix said on both
    ("Sample Rd" is never "Sample", nor "N Sample Rd"). Two things speech-to-text does are no difference: a direction
    said at the other end ("Sample Rd W" for the feed's "W SAMPLE RD": the same direction, the same road) and the
    name's words split, joined or in another order ("Park View" for "Parkview": the same letters). Neither when a town's
    street list (mapped: per town, its streets as these tuples) has BOTH: then they are two streets. twin: the two
    names are one street's two spellings (sources.twin_names): the same, though the list has both."""
    if not (a[1] and a[1] == b[1]):
        return False
    if (a[0] | a[3]) != (b[0] | b[3]):
        return False
    if (a[0], a[3]) != (b[0], b[3]) and ((a[0] and a[3]) or (b[0] and b[3])):
        return False                                     # a direction at each end: no guessing which
    if not (a[2] == b[2] or twin or spellings(a[2]) & spellings(b[2])):
        return False
    return a == b or twin or not any(a in streets and b in streets for streets in mapped)


MUTUAL = re.compile(r"\bmutual\s*aid\b", re.I)


def mutual_aid(text: str, typ: str = "") -> bool:
    """A mutual-aid call: its type MA, or the words "mutual aid"."""
    return str(typ or "").upper() == "MA" or bool(MUTUAL.search(text or ""))
