"""A page that may be a county call's second copy, shown inside that call's card (nested) instead of as a card of its
own. The county feed's event comes first, 60 Control's page (read by speech-to-text) a little later; when its address is
misread nothing proves it is that call, and until now it made a full card of its own: a duplicate to find and dismiss.
The page's record is kept as before (its card, its audio, "Merge into #N"); only how it is shown changes: the county
call's card carries a "Same call?" row, and a person taps Merge (the existing merge_page) or Separate. A real call
hidden is far worse than a duplicate card: unsure is always a full card.

Three rules, all of which must hold. A tie is STRONG when the house number fits and the street is the same or
similar, else weak (one of the above alone).

    a tie       something ties the page to THAT call: the house number fits (exact, said twice, its range, a digit
                misheard), the street is the same or similar, its cross streets or intersection include the call's
                street or are by it (within NEAR_M), or it says the call's named place. "The only open county call" is
                never enough: no address and no such tie is a full card.
    the words   a weak tie needs the page to say the call's own kind of call (explained): a phrase of its family
                (alarm, detector, CO, gas odor, smoke odor, water, ...). A page that says only something else is a
                full card, whatever it is. Other words may be there (a real page's speech-to-text is full of noise),
                and the row shows them. Either way no emergency word the call's type does not cover, also
                one or two letters off (emergency: a veto, not the proof); mayday or a firefighter down always a full
                card; no transcript, a full card. Nor anything else that says another call (different): another house
                number or street (also a repeat's), another town, mutual aid, another of the department's places, a
                second alarm, another family of call, a far map point.
    one call    exactly one open county call passes both: live, on its feed's list, dispatched within 5 minutes of
                the page, with no page of its own and no other page nested in it.

A call the county gives no street at all has one more tie, for nesting only: every unit the page names (UNITS_OTHER
at least) is on it, the page says no house number, and it says a word of the call's place or line name
(Sources._units_tie; a strong tie; our own department's name, misheard, is no "fire", and in a rescue "man down" and
EMS asked for are its own call's words, as is "pain" but "chest pain" in the phrase of the person down).

One way. It is decided when the page's card is made, or when its county call arrives within ARRIVE_S (by the clock) of
that card. Once a card has been a full card for any reason (two calls, popped out, Separate, a merge undone, Reopen, the
call closed, reopened or off its feed's list, a person touching it) it is kept so (page_full, with why: a write that
fails is still full) and never nested again. A console keeps the full card a dispatcher has open, or is playing, until
they leave it (cad.js isNested). A nested
card pops out when any of the above stops holding, and on new words in a repeat of its page. A person's Separate also
keeps every automatic step from joining the page into that call. It can also be said after the card came back out
(maybe another call), queued or accepted, so that nothing that counts people reads the two as maybe one.

Pure decisions here; Sources gathers the incidents (Sources._nest_candidates)."""

from __future__ import annotations

import math
import re

from sizeup.cad.pagematch import families
from sizeup.dispatch import EMD, MPDS, SUFFIX, _norm, electrical_fire_as, parse

# why a page's card is full (page_full.why): the first stands, but a later SEPARATED
NEVER = "never"                      # never shown inside a call
MAYBE_OTHER = "maybe_other"          # taken out: it may be another call (second page, correction, new words, second call)
CALL_OVER = "call_over"              # the county call closed, went in service or left the feed
PERSON = "person"                    # someone worked on it, or dismissed and reopened it
SEPARATED = "separated"              # a person says two calls: Separate, or a merge undone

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
ALARMS = re.compile(rf"\b{_WHAT}(?: (?:and )?{_WHAT})* (?:alarm|detector)s?(?: activations?)?\b|"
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
    ("entrapment", r"trapped|trapt|traped|entrap\w*|pinned|pin job|extricat\w*", lambda t, s: t == "RESCUE" or _EXTRI(t, s)),
    ("crash", r"accident|crash\w*|collision|struck|mva|m v a|mvc|roll ?over|overturn\w*|hit by", lambda t, s: t == "MVA"),
    ("water rescue", r"(?:water|ice) rescue|drown\w*|in the (?:water|river|pool|harbor)|(?:person|man) in water|overboard",
     lambda t, s: t == "RESCUE"),
    ("violence", r"gun|gunshot\w*|shooter|shots|weapon|knife|knives|assault\w*|fight|bomb|threat|hostage|domestic",
     lambda t, s: False),
    ("tree", r"tree|trees|limb|branch", lambda t, s: t == "HAZARD"),
    ("locked in", r"locked|lock ?in", lambda t, s: t in ("SERVICE", "RESCUE")),
    ("rescue", r"rescue|trench|confined space|collaps\w*|cave in|stranded",
     lambda t, s: t in ("RESCUE", "STRU") or _EXTRI(t, s)),
    ("ems", r"cardiac|cpr|unconscious|unresponsive|not (?:breathing|conscious|responding|awake)|breathing|short(?:ness)? of breath|"
            r"chest pains?|heart (?:attack|problem)|overdos\w*|seizure|stroke|chok\w*|bleeding|medical|ems|ambulance|"
            r"(?:man|woman|person|party|male|female|subject|patient) (?:is )?down|fall|fallen|fell|passed out|faint\w*|"
            r"shot|shooting|stab\w*|suicid\w*|electrocut\w*|labor|birth|delivery|pain|sick|diabet\w*|allerg\w*|burns|"
            r"hanging|jumper|over dose\w*|narcan|seizing|hart attack|lacerat\w*|amputat\w*|impaled?|broken|ledge|born|electric?ut\w*|breathe|asthma\w*|anaphyla\w*|vomit\w*|dizz\w*|nause\w*|mental status|syncope|"
            r"trauma|bite|threatening|to jump", _EMS),
    ("injury", r"injur\w*|hurt", lambda t, s: _EMS(t, s) or t in ("MVA", "RESCUE")),
    ("electrical", r"wires?|power lines?|lines down|arcing|sparking|transformer|electrical|electricity", _FAMILY("electric")),
    ("gas", r"gas|propane|fumes", _FAMILY("gas")),
    ("carbon monoxide", r"carbon monoxide", _FAMILY("co")),
    ("hazmat", r"hazmat|haz mat|hazardous|spill\w*", lambda t, s: t == "HAZARD"),
    ("down", r"down", lambda t, s: t == "HAZARD"),
    ("other danger", r"missing|evacuat\w*|get out|suspicious|powder|sinkhole|acid|leaking|sparks|over turned|"
                     r"(?:car|vehicle|truck) into|main break|boom|hit|helicopter|aircraft|caught in|horse|snake|machete|dog bite|chlorine|ammonia|radiation|screaming", lambda t, s: False),
    # an alarm of another kind is not the fire alarm the county has
    ("another alarm", r"(?:panic|police|hold ?up|burglar\w*|intrusion|intruder|robbery|duress|pool|life ?line|life ?alert|personal|"
                      r"pendant|elevator|door|car|weather|tornado) (?:alarm|detector)s?|people stuck|persons? stuck",
     lambda t, s: False),
))


# The few phrases that are plainly another call than the one whose rigs and street a page shares (another_call): a fire,
# smoke, gas, wires, an elevator or EMS on scene are most likely that call with more detail, and are not here
_PERSON = r"(?:man|male|woman|female|person|party|subject|patient|victim|individual|teenager|boy|girl|child)"


def _patient(t: str, s: str) -> bool:
    """A patient is part of these calls too: a fire, a rescue, a crash, carbon monoxide."""
    return t in ("STRU", "RESCUE", "MVA", "MVF") or s.startswith("CO-") or _EMS(t, s)


ANOTHER = tuple((re.compile(rf"\b(?:{words})\b"), covered) for words, covered in (
    (r"cardiac arrest|not breathing|unconscious|(?<!panel )(?<!alarm )(?<!system )(?<!elevator )unresponsive", _patient),
    # ("flames are shooting", "Shot Rock Road": only of a person, or said as the call itself)
    (rf"stabbed|stabbing|{_PERSON}(?: (?:is|was|been|has been))? shot|shots fired|gunshot|"
     r"(?:a|reported|possible) shooting|(?<=[,.] )shooting(?= ?(?:[,.]|$))|overdose|childbirth", _EMS),
    (r"drowning", lambda t, s: t == "RESCUE" or _EMS(t, s)),
    (r"motor vehicle accident|car accident|mva|m v a", lambda t, s: t in ("MVA", "MVF", "RESCUE", "HAZARD", "STRU")),
))
NEGATED = re.compile(r"\b(?:no|not|nobody|negative|without|denies|prior|previous)(?: [a-z]+){0,2} $")


def another_call(lines, typ: str, sub: str) -> bool:
    """The page's words have one of those phrases, not negated, that the county's type does not cover."""
    t = _norm(" . ".join(transcript(lines)))
    typ, sub = str(typ or "").upper(), str(sub or "").upper()
    return any(not covered(typ, sub) and any(not NEGATED.search(t[:m.start()]) for m in words.finditer(t))
               for words, covered in ANOTHER)


# The words of each kind of call as 60 Control pages it (on normalised text), for a weak tie
PHRASES = {name: re.compile(rf"\b(?:{words})\b") for name, words in {
    "alarm": r"(?:(?:activated|automatic|general|commercial|residential) )*(?:(?:(?:smoke(?: and (?:carbon monoxide|co))?|"
             r"fire) )?(?:alarm|detector)s?(?: activations?)?|(?:water ?flow|sprinkler)(?: alarm)?(?: activations?)?|"
             r"pull station(?: activations?)?|(?:commercial|residential) (?:line|arms?))",
    "co": r"(?:(?:residential|commercial) )?(?:carbon monoxide|co|c o)(?: smoke)?(?: (?:alarm|detector)s?)?(?: activations?)?",
    "gas": r"(?:(?:inside|outside) )?(?:(?:odor|odors|smell|order|orders)(?: of)?(?: natural)? gas|gas (?:odor|leak|condition)|"
           r"natural gas)",
    "smoke": r"(?:odor|smell) of smoke|smoke condition|smoke investigation|(?:unknown )?odor(?: investigation)?",
    "water": r"water (?:condition|leak|problem)|flooding|flooded basement|water in the basement|pumping",
    "wires": r"wires? down|arcing wires|transformer|electrical odor",
    "tree": r"tree down",
    "mva": r"(?:motor )?vehicle (?:accident|collision)|(?:auto|car) accident|mva|m v a",
    "ems": r"ems(?: assist)?|assist ems|medical(?: emergency| call| assist| alarm)?|lift assist",
    "fire": r"(?:working )?(?:(?:structure|house|building|apartment|commercial) )?fire|10 75",
    "brush": r"(?:brush|grass|mulch|outside|dumpster|rubbish|garbage) fire",
    "vehicle": r"(?:car|vehicle|auto|truck) fire",
    "elevator": r"(?:stuck in an )?elevator(?: emergency)?",
    "lockout": r"lock ?out",
}.items()}
TOWNS_SAID = re.compile(r"\b(?:port chester|rye brook)(?: village)?(?: fire (?:department|district|patrol)| fire(?= ?[,.;:]))?")
# words of any page that say nothing of what the call is
PLAIN = frozenset("""full response respond responding all units unit please a an the at in on of to for and or between
cross street streets corner near across from rear front side time out hours reported report caller states sounding
district village town apt engines ladders company companies""".split())
# "parking" is only that before these: "outlet parking" is a "sparking" misheard
PARKING = re.compile(r"\bparking(?= (?:garage|lot|deck|level|area|structure)\b)")
_DIRECTION = {"n", "s", "e", "w", "north", "south", "east", "west"}
_SUFFIX = re.compile(SUFFIX)


def groups(typ: str, sub: str) -> tuple[str, ...]:
    """The PHRASES a county type's own pages are said with (none: a weak tie never nests in it)."""
    typ, sub = str(typ or "").upper(), str(sub or "").upper()
    if typ == "ALARM":
        return ("alarm", "co") if sub.startswith("CO") else ("alarm", "gas") if sub == "GAS" else \
            ("alarm", "ems") if sub == "MED" else ("alarm",)
    if typ == "INVEST":
        return ("co",) if sub.startswith("CO") else ("gas",) if sub.startswith("GAS") else \
            ("wires", "smoke") if sub == "ELECT" else ("smoke", "gas") if sub in ("INSIDE", "OUTSIDE") else ("smoke",)
    if typ == "HAZARD":
        return ("gas",) if sub.startswith("GAS") else ("wires",) if sub in ("WIRES", "TRANS") else \
            ("tree",) if sub.startswith("TREE") else ()
    if typ == "MA":
        return ("ems",) if sub.startswith("EMS") else ()
    return {"STRU": ("fire", "smoke", "alarm"), "MVF": ("vehicle",), "BRUSH": ("brush",), "MVA": ("mva",), "ALS": ("ems",),
            "BLS": ("ems",), "SERVICE": ("water", "lockout"), "RESCUE": ("elevator",)}.get(typ, ())


def transcript(lines) -> list[str]:
    """The words heard, each page line without its "60 Control page 14:31:" head; lines with no word left out."""
    out = [PAGE_HEAD.sub("", str(x)).strip() for x in lines or ()]
    return [x for x in dict.fromkeys(out) if re.search(r"[A-Za-z]", x)]


def _without_streets(text: str, streets) -> str:
    """The words with each street said (one of streets: sets of name words) and its suffix taken out."""
    t = re.findall(r"[a-z0-9]+|[.,:;]", text)
    gone = set()
    for i, w in enumerate(t):
        if not _SUFFIX.fullmatch(w):
            continue
        for k in (4, 3, 2, 1):
            name = [x for x in t[max(i - k, 0):i] if x not in _DIRECTION]
            if i >= k and name and frozenset(name) in streets:
                gone.update(range(i - k, i + 1))
                if i + 1 < len(t) and t[i + 1] in _DIRECTION:
                    gone.add(i + 1)
                break
    return " ".join(w for i, w in enumerate(t) if i not in gone)


def explained(text: str, typ: str, sub: str, is_unit, streets=(), names=()) -> tuple[bool, list[str]]:
    """(the words have a phrase of the county type's own, the words left that nothing accounts for): a weak tie nests
    only on True; the words left are read for near misses of emergency words (emergency). streets: the known and the call's streets (name words); names: the call's place."""
    t, _ = _without_units(text, is_unit)
    t = PARKING.sub(" , ", t)
    t = APPARATUS_SAID.sub(" , ", AGENCY.sub(" , ", TOWNS_SAID.sub(" , ", t)))
    t = _without_streets(t, set(streets))
    for n in names:
        n = _norm(n)
        if n:
            t = re.sub(rf"\b{re.escape(n)}\b", " , ", t)
    said = False
    for g in groups(typ, sub):
        t, n = PHRASES[g].subn(" , ", t)
        said = said or bool(n)
    return said, [w for w in re.findall(r"[a-z]+", t) if w not in PLAIN]


# the emergency words a mishearing is looked for near (4 letters or more), by EMERGENCY's kind
NEAR_WORDS = {kind: tuple(words.split()) for kind, words in {
    "mayday": "mayday",
    "fire": "fire flames burning", "smoke": "smoke smoking", "explosion": "explosion exploded",
    "entrapment": "trapped entrapment pinned", "crash": "accident crash collision struck rollover overturned",
    "water rescue": "drowning drowned", "rescue": "rescue collapse collapsed stranded",
    "ems": "cardiac unconscious unresponsive breathing overdose seizure stroke choking bleeding medical ambulance "
           "fainted shooting stabbing suicide electrocution labor", "injury": "injured injury injuries",
    "electrical": "wires arcing sparking transformer electrical", "gas": "propane fumes", "hazmat": "hazmat hazardous",
    "violence": "gunshot shooter weapon assault hostage", "locked in": "locked", "down": "down",
}.items()}


def _off(a: str, b: str, most: int) -> bool:
    """a and b at most `most` letters apart (one wrong, missing, extra, or two swapped)."""
    if abs(len(a) - len(b)) > most:
        return False
    d = [list(range(len(b) + 1))] + [[i] + [0] * len(b) for i in range(1, len(a) + 1)]
    for i in range(1, len(a) + 1):
        for j in range(1, len(b) + 1):
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)
    return d[-1][-1] <= most


def emergency(text: str, typ: str, sub: str, is_unit, streets=(), also=(), near_misses: bool = True) -> str:
    """The first kind of emergency the page's words have that the county's type (typ, sub) does not already cover, ''
    none. Read from the words, so also for a page with no address or a blank parsed type; a word the call's own phrases
    and the streets don't account for is also read one letter off (two, from five letters). A veto only: a weak tie
    needs explained(). also: kinds the caller knows are covered. near_misses False: only the words as written."""
    t, _ = _without_units(text, is_unit)
    t = electrical_fire_as(t, "fire")                   # "an electrical fire" in a building: a fire, not a wires call
    t = re.sub(r"\bc p r\b", "cpr", t)
    t = APPARATUS_SAID.sub(" , ", AGENCY.sub(" , ", ALARMS.sub(" , ", t)))
    typ, sub = str(typ or "").upper(), str(sub or "").upper()
    covered = {kind: ok(typ, sub) or kind in also for kind, _, ok in EMERGENCY}
    for kind, words, _ in EMERGENCY:
        if words.search(t) and not covered[kind]:
            return kind
    m = EMD.search(t)
    if m and int(m.group(1)) in MPDS and not _EMS(typ, sub):
        return "ems"
    for w in explained(t, typ, sub, is_unit, streets)[1] if near_misses else ():
        if len(w) >= 4:
            for kind, near in NEAR_WORDS.items():
                if not covered[kind] and any(_off(w, x, 1 if len(x) == 4 or len(w) == 4 else 2) for x in near):
                    return kind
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
