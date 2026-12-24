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
                on one side only, another of the department's places named (the strict join's veto), a second alarm named, a more
                serious call heard in the page's words than the county's type is (serious), another kind of call (an airport event, or a family of call that isn't the county's), a map point more than FAR_M from the call's (the number not
                the same), a highway marker more than a mile from the call's. Clearly different: the page keeps its own
                full card, exactly as before.
    two calls   two or more open county calls the page could belong to: its own full card (a person picks).
    pops out    the county call closes, goes in service or drops off its feed's list while the page is undecided, or gets
                a page of its own from another page: its own card again (merge_state).
    for good    a page a person Separated, merged and undid, or Reopened is never nested again, and no automatic step
                joins it into the call it was Separated from.

Pure decisions here; Sources gathers the incidents (Sources._nest_target)."""

from __future__ import annotations

import math
import re

from sizeup.cad.pagematch import families
from sizeup.dispatch import EMD, MPDS, _norm, parse

FAR_M = 1200.0                       # a page's map point and the county's this far apart (with another number): another call
SECOND = re.compile(r"\b(?:(?:second|2nd|third|3rd|fourth|4th)\s+alarm|alarm\s+(?:two|2|three|3)\b|two\s+alarms?)", re.I)


def second_alarm(text: str) -> bool:
    """The page names a second (or later) alarm: another call, or the same one grown: never a copy of the first."""
    return bool(SECOND.search(text or ""))


PIN_M = 100.0                        # a nested page's own map point this far from the county call's: it keeps its pin

# A unit's name in a page's words ("Rescue 41", "Rescue forty one") is no call type: _without_units takes it out
ONES = {w: i for i, w in enumerate("zero one two three four five six seven eight nine".split())} | {"oh": 0}
TENS = {w: 10 * i for i, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_ONE, _TEN = "|".join(ONES), "|".join(TENS)
RESCUE_UNIT = re.compile(rf"(?<!\bwater )(?<!\bice )\brescue (?:number )?(\d{{1,4}}|(?:{_TEN})(?: (?:{_ONE}))?|(?:{_ONE})(?: (?:{_ONE}))+)\b")
RESCUE_NAMED = re.compile(r"\brescue company\b|\bpatrol (?:and )?rescue\b")
PAGE_HEAD = re.compile(r"60 control page \d{1,2}:\d{2}:", re.I)

_NOT_ALARM = r"(?!\s+(?:alarm|detector|department|company|police))"
SERIOUS = {
    "structure": re.compile(
        r"\b(?:(?:structure|house|building|apartment|commercial|residential|kitchen|basement|attic|chimney|roof|garage|room|bedroom)"
        r" fire|working (?:structure )?fire|10 75|ten seventy five|1075|reported structure|(?:fire|flames|smoke) showing|"
        r"fire in (?:a |the )?(?:building|house|basement|apartment|kitchen|attic|garage|structure)|"
        r"(?:house|building|apartment|garage) (?:is )?on fire)\b" + _NOT_ALARM),
    "vehicle": re.compile(r"\b(?:(?:car|vehicle|auto|truck|bus|van|motorcycle) fire|(?:car|vehicle|truck|bus|van) (?:is )?on fire)\b"
                          + _NOT_ALARM),
    "entrapment": re.compile(r"\b(?:entrap\w*|trapped|pinned|pin job|extricat\w*)\b"),
    "explosion": re.compile(r"\b(?:explosion|explod\w*)\b"),
    "rescue": re.compile(r"\b(?:rescue|drowning|trench|confined space|collapsed?)\b"),
    "ems": re.compile(r"\b(?:cardiac|cpr|unconscious|unresponsive|not (?:breathing|conscious)|(?:difficulty|trouble) breathing|"
                      r"chest pains?|overdose|seizure|stroke|choking|emergency medical|ems (?:call|assist)|assist ems|"
                      r"medical (?:emergency|call|assist|aid))\b"),
}


def _number(said: str) -> str:
    """"forty one" / "four one" / "41" -> "41"."""
    w = said.split()
    if w[0] in TENS:
        return str(TENS[w[0]] + (ONES[w[1]] if len(w) > 1 else 0))
    return "".join(str(ONES.get(x, x)) for x in w)


def _without_units(text: str, is_unit) -> tuple[str, bool]:
    """(the page's words with a rescue unit's name taken out, whether any was): a number is one only when it is a unit
    on the board (is_unit("Rescue 41")): "a rescue, 47 Sample Road" stays a rescue."""
    t = _norm(PAGE_HEAD.sub(" . ", text or ""))
    out = RESCUE_UNIT.sub(lambda m: " , " if is_unit(f"Rescue {_number(m.group(1))}") else m.group(0), t)
    out = RESCUE_NAMED.sub(" , ", out)
    return out, out != t


def rescue_is_a_unit(text: str, is_unit) -> bool:
    """The only "rescue" the page's words have is a unit's name."""
    out, changed = _without_units(text, is_unit)
    return changed and parse(out).incident_type != "Rescue"


def serious(text: str, typ: str, sub: str, is_unit) -> str:
    """A serious call heard in the page's words that the county's type (typ, sub) is not one of ('' none): a structure
    or vehicle fire, entrapment, an explosion, a rescue or an EMS emergency. Read from the words, so also for a page
    with no address or a blank parsed type. Never nested into a lesser (or untyped) call."""
    t, _ = _without_units(text, is_unit)
    typ, sub = str(typ or "").upper(), str(sub or "").upper()
    extri = typ == "MVA" and sub in ("", "EXTRI")
    fits = {"structure": typ == "STRU" or (typ, sub) == ("MA", "FIRE"), "vehicle": typ == "MVF",
            "entrapment": typ == "RESCUE" or extri, "explosion": typ == "STRU",
            "rescue": typ in ("RESCUE", "STRU") or extri, "ems": "ems" in families(typ, sub)}
    heard = [k for k, rx in SERIOUS.items() if rx.search(t)]
    m = EMD.search(t)
    if m and int(m.group(1)) in MPDS and "ems" not in heard:
        heard.append("ems")
    return next((k for k in heard if not fits[k]), "")


def metres(a: tuple, b: tuple) -> float:
    (la, oa), (lb, ob) = a, b
    x = math.radians(ob - oa) * math.cos(math.radians((la + lb) / 2))
    return 6371000.0 * math.hypot(x, math.radians(lb - la))


def different(*, kind: bool = False, business: bool = False, number: str, street: bool, town: str, mutual: bool, second: bool, far: bool, marker: str, other_street: bool = False) -> str:
    """Why the page is clearly another call ('' when it is not): number_fit's word for the page's house number against
    the county's ("" when either has none), whether the street is the county's (exact or one map reading), the town
    verdict ("differ" or ""), mutual aid on one side only, a second alarm named, the map points far apart, and the
    highway markers ("far" or ""), and a street of ours the page names exactly that is not the county's."""
    if kind:
        return "another kind of call"
    if business:
        return "names another place"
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
