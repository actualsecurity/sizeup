"""A page that may be a county call's second copy, shown inside that call's card (nested) instead of as a card of its
own. The county feed's event comes first, 60 Control's page (read by speech-to-text) a little later; when its address is
misread nothing proves it is that call, and until now it made a full card of its own: a duplicate to find and dismiss.
The page's record is kept as before (its card, its audio, "Merge into #N"); only how it is shown changes: the county
call's card carries a "Same call?" row, and a person taps Merge (the existing merge_page) or Separate. A real call
hidden is far worse than a duplicate card: unsure is always a full card.

Three rules, all of which must hold:

    a tie       something ties the page to THAT call: the house number fits (exact, said twice, its range, a digit
                misheard), the street is the same or similar, its cross streets or intersection include the call's
                street or are by it (within NEAR_M), or it says the call's named place. "The only open county call" is
                never enough: no address and no such tie is a full card.
    no words    against it: the page's words, known alarm phrases and unit names taken out, have no emergency word the
                call's own type does not cover (emergency); mayday or a firefighter down is always a full card. Nor
                anything else that says another call (different): another house number or street, another town, mutual
                aid, another of the department's places, a second alarm, another family of call, a far map point.
    one call    exactly one open county call passes both: live, on its feed's list, dispatched within 5 minutes of
                the page, with no page of its own and no other page nested in it.

One way. It is decided when the page's card is made, or when its county call arrives within ARRIVE_S (by the clock) of
that card. Once a card has been a full card for any reason (two calls, popped out, Separate, a merge undone, Reopen, the
call closed or off its feed's list, a person touching it) it is kept so (page_full) and never nested again. A nested
card pops out when any of the above stops holding, and on new words in a repeat of its page. A person's Separate also
keeps every automatic step from joining the page into that call.

Pure decisions here; Sources gathers the incidents (Sources._nest_candidates)."""

from __future__ import annotations

import math
import re

from sizeup.cad.pagematch import families
from sizeup.dispatch import EMD, MPDS, _norm, parse

FAR_M = 1200.0                       # a page's map point and the county's this far apart (with another number): another call
NEAR_M = 250.0                       # a page's intersection or cross streets this close to the call's point: a tie
ARRIVE_S = 120.0                     # a county call arriving this long after a page's card was made may still take it in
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
RESCUE_NAMED = re.compile(r"\brescue (?:company|squad)\b|\bpatrol (?:and )?rescue\b")
PAGE_HEAD = re.compile(r"60 control page \d{1,2}:\d{2}:", re.I)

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


# Words that say nothing of an emergency, taken out before the page's words are read: an alarm as it is paged, a
# department's own name, and the other apparatus ("rescue" numbers are _without_units': only a unit on the board)
_WHAT = r"(?:smoke|fire|carbon monoxide|co|c o)"
ALARMS = re.compile(rf"\b{_WHAT}(?: (?:and )?{_WHAT})* (?:alarm|detector)s?(?: activations?)?\b|\bmedical alarm\b|"
                    r"\b(?:residential|commercial) co\b")
AGENCY = re.compile(r"\bfire (?:department|dept|district|patrol|police|company|chief|headquarters|hydrant|control)s?\b")
APPARATUS_SAID = re.compile(r"\b(?:tower ladder|engine|ladder|tower|squad|truck|battalion|car|chief|ambulance|medic|utility|"
                            r"tanker|brush) \d{1,4}\b")

_ROOM = (r"(?:structure|structural|house|building|dwelling|residence|residential|commercial|apartment|kitchen|basement|"
         r"attic|chimney|roof|garage|bedroom|room|store|office)")
_STRUCTURE = lambda t, s: t == "STRU" or (t, s) == ("MA", "FIRE")
_BURNS = lambda t, s: _STRUCTURE(t, s) or t in ("MVF", "BRUSH")
_EXTRI = lambda t, s: t == "MVA" and s in ("", "EXTRI")
_FAMILY = lambda name: (lambda t, s: name in families(t, s))
_EMS = _FAMILY("ems")
# (kind, the words, the county types that already say it): a word heard and the call's type not one of them is a full
# card. When in doubt a word belongs here: the cost is a duplicate card.
EMERGENCY = tuple((kind, re.compile(rf"\b(?:{words})\b"), covered) for kind, words, covered in (
    ("mayday", r"may ?day|(?:firefighter|fire fighter|fireman|member|officer)s? (?:is )?(?:down|trapped|missing|injured)|ff down|"
               r"emergency traffic", lambda t, s: False),
    ("structure fire", rf"{_ROOM} (?:a )?(?:fire|fires|far)|{_ROOM} (?:is )?on fire|fire (?:in|on|inside) (?:the|a|an)|"
                       r"(?:fire|flames|smoke) (?:showing|coming|from)|(?:smoke|flames) (?:in|inside) (?:the|a|an)|"
                       r"working (?:structure )?fire|10 75|ten seventy five|1075|reported structure", _STRUCTURE),
    ("vehicle fire", r"(?:car|vehicle|auto|truck|bus|van|motorcycle) (?:is )?(?:on )?fire", lambda t, s: t == "MVF"),
    ("fire", r"fires?|afire|flames?|burning|burned|burnt|blaze", _BURNS),
    ("smoke", r"smoke|smoking|smoky|smokey", lambda t, s: _BURNS(t, s) or t == "INVEST"),
    ("explosion", r"explosion|explod\w*|blast", lambda t, s: t == "STRU"),
    ("entrapment", r"trapped|entrap\w*|pinned|pin job|extricat\w*", lambda t, s: t == "RESCUE" or _EXTRI(t, s)),
    ("crash", r"accident|crash\w*|collision|struck|mva|m v a|mvc|roll ?over|overturn\w*|hit by", lambda t, s: t == "MVA"),
    ("water rescue", r"(?:water|ice) rescue|drown\w*|in the (?:water|river|pool|harbor)|(?:person|man) in water|overboard",
     lambda t, s: t == "RESCUE"),
    ("rescue", r"rescue|trench|confined space|collaps\w*|cave in|stranded",
     lambda t, s: t in ("RESCUE", "STRU") or _EXTRI(t, s)),
    ("ems", r"cardiac|cpr|unconscious|unresponsive|not (?:breathing|conscious|responding|awake)|breathing|short(?:ness)? of breath|"
            r"chest pains?|heart (?:attack|problem)|overdos\w*|seizure|stroke|chok\w*|bleeding|medical|ems|ambulance|"
            r"(?:man|woman|person|party|male|female|subject|patient) (?:is )?down|fall|fallen|fell|passed out|faint\w*|"
            r"shot|shooting|stab\w*|suicid\w*", _EMS),
    ("injury", r"injur\w*|hurt", lambda t, s: _EMS(t, s) or t in ("MVA", "RESCUE")),
    ("electrical", r"wires?|arcing|sparking|transformer|electrical", _FAMILY("electric")),
    ("gas", r"gas|propane|fumes", _FAMILY("gas")),
    ("carbon monoxide", r"carbon monoxide", _FAMILY("co")),
    ("hazmat", r"hazmat|haz mat|hazardous|spill\w*", lambda t, s: t == "HAZARD"),
    ("down", r"down", lambda t, s: t == "HAZARD"),
))


def emergency(text: str, typ: str, sub: str, is_unit) -> str:
    """The first kind of emergency the page's words have that the county's type (typ, sub) does not already cover, ''
    none. Read from the words, so also for a page with no address or a blank parsed type."""
    t, _ = _without_units(text, is_unit)
    t = APPARATUS_SAID.sub(" , ", AGENCY.sub(" , ", ALARMS.sub(" , ", t)))
    typ, sub = str(typ or "").upper(), str(sub or "").upper()
    for kind, words, covered in EMERGENCY:
        if words.search(t) and not covered(typ, sub):
            return kind
    m = EMD.search(t)
    if m and int(m.group(1)) in MPDS and not _EMS(typ, sub):
        return "ems"
    return ""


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
