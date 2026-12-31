"""An open call that turns into something worse (a page or the feed saying so): the ONE place that decides it, and what
is written when it did. Read by the app's alerts (sizeup/push/sources.py: the call's alert sounds again) and the
console (static/cad.js, radio.js).

    worse      a step the call did not already have: a structure / working fire, a second or higher alarm, a person not
               breathing / CPR / cardiac arrest, a confirmed gas leak or an explosion on a call that was an alarm or an
               investigation, people trapped
    words      whole statements only, read clause by clause: a fire phrase that runs on into a system or a device is
               none, a negated or taken-back clause is none, an alarm level counts only as an order or a statement of the
               level, trapped only with a fire, a vehicle, a collapse, machinery, water or a fall (never an elevator, a
               door or a lock)
    already    the steps announced and what the call's first alert said (its page, its type). A page that was ignored
               leaves nothing behind. A person correcting the type clears them for what is said after
    once       each page is read once (worse_pages): a reread, a picked or a second reading never sounds. Computed and
               written in one transaction
    never      a closed call, a notice, a drill, another department's call (by its type and address), a page that is old
               (a replay, a backlog) or heard badly (stt_quality)
    phones     what the console showed and what the phones were told are kept apart. The county's type changing later
               than LATE_S after the call is shown only (no phone alert), so is a type a second reading filled in: a page
               saying it after that still sounds

Nothing here sends anything, and nothing goes to ntfy."""
from __future__ import annotations

import json
import re

from sizeup.cad import pagenest
from sizeup.cad.upgrade import UPGRADE as UPGRADE_SAID
from sizeup.cad.upgrade import read_upgrade
from sizeup.dispatch import INCIDENT_TYPES, SUFFIX, _norm
from sizeup.stt_quality import assess

# step -> what is said of it; the first of a call's new steps is the one its type follows
STEPS = {"fire": "Structure fire", "alarm2": "2nd alarm", "alarm3": "3rd alarm", "alarm4": "4th alarm",
         "alarm5": "5th alarm", "arrest": "Not breathing", "gas": "Gas leak", "explosion": "Explosion",
         "trapped": "People trapped"}
ALARM_OR_INVEST = ("ALARM", "INVEST")          # a gas leak or an explosion is worse only on one of these
NEVER_TYPES = ("MA", "DRILL", "NOTIF")
OPEN = ("queued", "pending", "active")
FRESH_S = 15 * 60.0                            # a page older than this is no news (a replay, a backlog)
PERSON_S = 4 * 3600.0                          # a person retyping a call older than this is putting the record right
LATE_S = 60 * 60.0                             # the county retyping a call older than this: no phone alert
UPGRADE = "upgrade:"                           # incident_worse.step of a page's upgrade (+ the page's id)
# the county's change sounded this long before the upgrade page: no second sound, unless the page says something worse
# (the other order needs no window: what the page said is on the call, so the county saying it is nothing new)
SAME_MOMENT_S = 120.0
UPGRADE_REPEAT_S = 300.0                       # the upgrade page sent again: no second alert

SCHEMA = (
    """
CREATE TABLE IF NOT EXISTS incident_worse (
  incident_id INTEGER NOT NULL,
  step TEXT NOT NULL,                   -- STEPS
  at REAL NOT NULL,
  label TEXT NOT NULL DEFAULT '',
  told INTEGER NOT NULL DEFAULT 0,      -- announced on the console
  undone_at REAL,                       -- a person took the announcement back
  heard INTEGER NOT NULL DEFAULT 1,     -- the phones know it (their first alert, or an announcement)
  phone_at REAL,                        -- when an announcement sounded them
  src INTEGER,                          -- the page card it came over from (a merge), else NULL
  cleared_at REAL,                      -- a person corrected the type since
  PRIMARY KEY (incident_id, step))""",
    "CREATE TABLE IF NOT EXISTS incident_worse_pages (page_id TEXT PRIMARY KEY, at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS page_upgrades (page_id TEXT PRIMARY KEY, incident_id INTEGER NOT NULL, at REAL NOT NULL, "
    "own INTEGER NOT NULL DEFAULT 0)",
    # the call as it was before a page's upgrade retyped it, written ahead of that: a refused announcement is read
    # again and must not take the page's own retype for the county's
    "CREATE TABLE IF NOT EXISTS page_flips (page_id TEXT PRIMARY KEY, at REAL NOT NULL, card_id INTEGER, "
    "before TEXT NOT NULL)",
    "CREATE TABLE IF NOT EXISTS incident_worse_fixed (incident_id INTEGER PRIMARY KEY, at REAL NOT NULL)",
    "CREATE TABLE IF NOT EXISTS incident_worse_follow (card_id INTEGER PRIMARY KEY, into_id INTEGER NOT NULL, "
    "before TEXT NOT NULL, after TEXT NOT NULL)",
)

# "10 75" / "1075" is a working fire, never a house number before its street
_NO_STREET = rf"(?!\s+(?:[a-z0-9]+\s+){{0,3}}(?:{SUFFIX})\b)"
_PHRASES = {name: phrases for name, _, phrases in INCIDENT_TYPES}


def _phrases(*names) -> str:
    return "|".join(p + _NO_STREET if p[0].isdigit() else re.escape(p) for n in names for p in _PHRASES[n]
                    if p != "reported structure")          # (cut short: "reported structure collapse")


# The words are read without their punctuation: speech-to-text puts commas and periods where it likes.
# These are fires whatever follows:
_WORKING = re.compile(rf"\b(?:{_phrases('Working fire')})\b")
_STRONG = ("working fire", "working structure fire", "structure fire", "structural fire", "fire in the building",
           "fire in a building", "10 75", "ten seventy five", "1075")
# a kind of building says it too, unless the next word makes it an alarm, a system or a device ("commercial fire alarm
# activation", "commercial fire and burglar")
_DEVICE = (r"(?! (?:(?:and|or) (?:a )?)?(?:burglar|security)\b)(?! (?:(?:and|or) )?(?:(?:fire|smoke|carbon monoxide|co) )?"
           r"(?:sprinklers?|suppression|protection|alarms?|a larm|trouble|signal|zone|panel|supervisory|pull|doors?|system|detection|detectors?|activation|"
           r"extinguisher|escape|code|inspection|drill|hydrant|prevention|department|dept|district|company|patrol|"
           r"headquarters|hose|lane|pump|safety|watch|service|marshal|damper|monitor\w*)\b)")
_KINDS = r"(?:house|building|apartment|commercial|garage|kitchen)"
_STRUCTURE = r"(?:house|building|structure|home|dwelling|residence|garage|attic|walls?|roof)"
# "on fire", "heavy fire out the back", "fire in the walls", a fire that has spread into a building
_BURNING = (rf"\b(?:{_KINDS}|home) (?:is |s )?(?:now )?on fire\b|\bfire in (?:the |a )?(?:basement|attic|kitchen|walls?)\b|"
            rf"\b(?:spread\w*|extend\w*|extension) (?:in)?to (?:the |a |an )?{_STRUCTURE}\b")
_FIRE = re.compile("\\b(?:(?:%s)\\b(?! drill)|(?:%s) fire\\b%s)|%s" % (
    "|".join(p + _NO_STREET if p[0].isdigit() else p for p in _STRONG),
    "(?:house|building|apartment|commercial|garage|kitchen|attic|basement)", _DEVICE, _BURNING))
# said of a car or rubbish as much as of a building
_FIRE_SEEN = re.compile(r"\b(?:fully involved|(?:fire|flames) (?:showing|coming from)|heavy fire(?: conditions?)? "
                        r"(?:showing|coming|venting|through|out|from|on|in|at)\b(?! scene))\b")
_A_BUILDING = re.compile(r"\b(?:house|building|structure|apartment|commercial|garage|kitchen|roof|window|floor|basement|attic)\b")
_NOT_A_BUILDING = re.compile(r"\b(?:car|vehicle|auto|truck|bus|van|motorcycle|boat|dumpster|brush|grass|mulch|garbage|rubbish|"
                             r"pole|transformer|wires?|trash|refuse)\b")
_ARREST = re.compile(r"\b(?:cardiac arrest|not breathing|isn t breathing|stopped breathing|no longer breathing|cpr)\b"
                     r"(?! (?:class|training|certified|card|mask|precautions))"
                     r"(?! (?:(?:is|was) )?not (?:needed|necessary|required|in progress)\b)")
# CPR under way: a "no" before it answers a question ("is he breathing? no. CPR in progress")
_CPR_ON = re.compile(r" (?:(?:is|now|currently) )*(?:in progress|being (?:performed|administered|done))\b")
_CPR_DOING = re.compile(r"\b(?:doing|performing|administering) $")
_GAS = re.compile(r"\b(?:" + "|".join(p for p in _PHRASES["Gas leak"] if p.endswith("leak"))
                  + r"|leak of (?:natural )?gas)\b(?! (?:detector|detection|alarm))")
# (pagenest's "blast" left out: speech-to-text hears it in a street's name, and here it would sound a phone)
_EXPLOSION = re.compile(rf"\b(?:explosion|explod\w*)\b(?! proof)(?!\s+(?:{SUFFIX})\b)")
_TRAPPED = next(words for kind, words, _ in pagenest.EMERGENCY if kind == "entrapment")
_NEVER_TRAPPED = re.compile(r"\b(?:elevator|lift|doors?|lock(?:ed|out)?|lock (?:in|out))\b")
_HOLDS_PEOPLE = re.compile(r"\b(?:fire|flames|smoke|vehicle|car|truck|auto|bus|van|mva|m v a|accident|collision|crash\w*|"
                           r"roll ?over|overturn\w*|pin job|train|collaps\w*|cave in|machine\w*|conveyor|equipment|water|"
                           r"river|pond|pool|flood\w*|ice|fell|fall|fallen|confined space|trench|hole|shaft|debris)\b")
_NOT_PEOPLE = re.compile(r"\b(?:animal|bird|cat|dog|deer|raccoon|squirrel|water)s?(?: is| are)? $")
# somebody trapped, whatever holds them (a lift, a door: no step of its own): said beside the call (somebody_trapped)
_PERSON = (r"(?:persons?|people|someone|somebody|one|child|children|kid|baby|occupants?|residents?|patients?|man|woman|"
           r"male|female|party|parties|subjects?|workers?|victims?|members?|passengers?|drivers?)")
_STUCK = (rf"\b{_PERSON}(?: (?:is|are|was|now|still|currently|being))* stuck\b|"
          r"\bstuck (?:in|inside|on|behind) (?:a |an |the )?(?:elevator|lift|doors?|bathroom|room)\b")
_SOMEBODY = re.compile(rf"{_TRAPPED.pattern}|{_STUCK}")
# Its own denial, nothing to do with the steps' negation: these whole phrases, within one clause, are cut before looking.
# Anything else counts.
_NOBODY = re.compile(
    rf"\b(?:no one|nobody|no {_PERSON})(?: (?:is|are|was|were|appears to be))? (?:trapped|entrapped|stuck)\b|"
    r"\bno (?:injuries or )?entrapment\b|"
    r"\bextrication (?:(?:is|was) )?not (?:required|needed)\b(?P<last>)|"          # (at the end of its clause)
    rf"\b{_PERSON} (?:has|have) been extricated\b|"
    r"\bsmoke (?:is )?trapped in (?:the )?(?:attic|ceiling|walls?|void)\b")
SOMEONE = "someone"                            # incident_worse.step: it has been said on the call (+ ":<page id>": heard)
# incident_worse.step (+ ":<monitor incident>"): that page announced something worse or somebody trapped here
PAGE_SAID = "page_said"
_LEVEL = re.compile(r"\b(?P<n>second|2nd|third|3rd|fourth|4th|fifth|5th) alarm\b")
_LEVELS = {"second": "alarm2", "2nd": "alarm2", "third": "alarm3", "3rd": "alarm3", "fourth": "alarm4",
           "4th": "alarm4", "fifth": "alarm5", "5th": "alarm5"}
# what may stand before an alarm level (an order, a statement of it) and after it
_LEVEL_BEFORE = re.compile(r"(?:\b(?:transmit(?:ting|ted)?|strike|striking|struck|sound(?:ing)?|"
                           r"request(?:ing|ed)?|going to|go to|gone to|this is|it s|now|upgrad(?:e|ed|ing)(?: this)? to|"
                           r"declar(?:e|ed|ing)|respond(?:ing)?(?: on| to)?|operating at|we have|we re at|make (?:it|this)|"
                           r"give (?:me|us)) (?:(?:a|an|the|now|on) )*)$")
_LEVEL_FIRST = re.compile(r" *(?:and )?(?:(?:a|now|on|on a|on the|now a) )?")      # (first in its clause)
_ORDERED = re.compile(r"\b(?:transmit\w*|strik\w*|request\w*) (?:(?:a|an|the|now|on) )*$")
_FOR_PLACE = re.compile(r" for (?!(?:this|a|an|today|tonight|tomorrow|the (?:same|second|third))\b)")
_TRANSMITTED = r"(?:(?: (?:has been|is|was|being))* (?:transmitted|struck|requested|ordered|sounded|declared)\b.*)"
_LEVEL_AFTER = re.compile(r"(?: assignment| response)?(?: (?:structure|working) fire\b|(?: fire)?(?: on this fire)?"
                          r"(?:(?: (?:has been|is|was|being))* (?:transmitted|struck|requested|ordered|sounded|declared)\b.*"
                          r"|(?: at this time| now)?(?: (?:at|on) \d.*)?)?"
                          # (what starts the next thing said)
                          r"(?=$| (?:all|respond\w*|engine|ladder|tower|rescue|squad|truck|units?|members|companies|60 control|"
                          r"control|time|cross|please|port chester|rye|\d)))")
# a negation counts only directly before the statement, with nothing between but these
_FILLERS = (r"(?:(?:sign|signs|evidence|report|reports|indication|mention) of|(?:smoke|heat|flames?) (?:or|and|nor)|a|an|any|"
            r"the|active|visible|actual|going to be|longer|reported|further|of|more|such|one|is|are|currently|people|persons?|"
            r"occupants?|victims?)")
_NEGATOR = re.compile(r"\b(?:no|not|isn t|nobody|negative|without|denies|check(?:ing)? (?:for|on)|rule(?:d)? out|"
                      r"cancel(?:ling|led)?|disregard|unfounded|false|prior|previous|previously|earlier)(?: " + _FILLERS + r")* *$")
# a statement, right after it, that it is over
_TAKEN_BACK = re.compile(r"(?:(?: (?:is|was|s|has|been|now|all|reported|reportedly|being))* (?:extinguished|knocked down|"
                         r"under control|cancelled|canceled|unfounded|ruled out|put out(?! (?:a|an|the|on|another)\b))\b"
                         r"|(?: (?:is|was|s|has been))(?: now)? out\b(?! (?:of|the|front|rear|back|a|side)\b)"
                         r"| (?:disregard|false alarm)\b)")
# "fire out" alone ends it only at the end of its clause
_OUT = re.compile(r"(?: now)? out(?: on arrival)?\b")
_STOVE_OUT = re.compile(r"\bfood (?:on|in) (?:the |a )?(?:stove|oven|microwave)(?: is| was)?(?: now)? out on arrival\b")
# a page that sends people to headquarters or quarters is about another call, unless it says this one's address
# (a bare "stand by" is fireground talk)
_QUARTERS = r"(?:head ?quarters|quarters|fire ?house|station house)"
_SENT_AWAY = re.compile(rf"\b(?:stand(?:ing)? ?by|relocat\w+|report\w*|respond\w*(?= (?:to|at) (?:your |the )?(?:head|quart)))"
                        rf"(?: [a-z0-9]+){{0,5}}? {_QUARTERS}\b|\b{_QUARTERS}(?: [a-z0-9]+){{0,3}}? stand(?:ing)? ?by\b|"
                        r"\brelocat\w+(?: [a-z0-9]+){0,6}? station\b")      # (another town's firehouse, by its number)
_DIRECTIONS = {w: f"(?:{a}|{b})" for a, b in (("n", "north"), ("s", "south"), ("e", "east"), ("w", "west"))
               for w in (a, b)}
_UNSURE = re.compile(r"\b(?:possible|possibly|impossible|unknown|suspected|potential|odor of|smell of|smells? like)"
                     r"(?: (?:a|an|the|natural|gas|if|anyone|anybody|someone|somebody|is|of|party|parties|missing|underground|"
                     r"transformer|electrical|" + _FILLERS + r"))* *$")
# (for people trapped, "possible" and "reported" count, as for a fire)
_UNKNOWN = re.compile(r"\b(?:unknown|impossible)(?: (?:if|anyone|anybody|someone|somebody|is|of|party|parties|missing|"
                      + _FILLERS + r"))* *$")
_PRACTICE = re.compile(r"\b(?:this is (?:only )?(?:a |just a )?(?:drill|test)|test (?:page|paging|call|tone)|paging test|"
                       r"testing testing|just a (?:drill|test)|(?:a|fire) drill only|this is a training|"
                       r"for training purposes)\b")


def _words(text: str) -> tuple[str, set[int]]:
    """(the page's words without alarms, agencies, apparatus and punctuation; where in them a clause ended)."""
    t = re.sub(r"\bstructured fire\b", "structure fire", _norm(text))
    for skip in (pagenest.ALARMS, pagenest.AGENCY, pagenest.APPARATUS_SAID):
        t = skip.sub(lambda m: m[0] if _strong(m) else " , ", t)
    said: list[tuple[str, bool]] = []                     # (word, a clause ended after it)
    for w in t.split():
        bare = w.rstrip(".,;:")
        if bare:
            said.append((bare, bare != w))
        elif said:
            said[-1] = (said[-1][0], True)
        # "a second alarm second alarm", "working fire, working fire": said once
        for k in range(1, 7):
            if len(said) >= 2 * k and [w for w, _ in said[-k:]] == [w for w, _ in said[-2 * k:-k]]:
                del said[-2 * k:-k]
                break
    words, breaks, n = [], set(), 0
    for bare, ended in said:
        n += len(bare) + bool(words)
        words.append(bare)
        if ended:
            breaks.add(n)
    return " ".join(words), breaks


def _strong(m) -> bool:
    """A match of an alarm's or agency's words that is really the end of a fire's ("structure fire police on scene")."""
    before = m.string[:m.start()].rstrip(" .,;:")
    return m[0].startswith("fire ") and before.endswith(("working", "structure", "structural"))


def _said(pattern, t: str, breaks: set[int], unsure=None):
    """The first time pattern is said and not negated, taken back (unsure: or only possible). None."""
    for m in pattern.finditer(t):
        before = t[:m.start()]
        negated = _NEGATOR.search(before) and not (m[0].startswith("not ") and before.strip().endswith("no"))
        if m[0] == "cpr" and (_CPR_ON.match(t, m.end()) or _CPR_DOING.search(before)):
            negated = False
        out = _OUT.match(t, m.end())
        if negated or _TAKEN_BACK.match(t, m.end()) or (out and (out.end() in breaks or out.end() == len(t))) \
                or (unsure and unsure.search(before)):
            continue
        return m
    return None


def somebody_trapped(text: str) -> str:
    """"person trapped" ("person trapped, elevator") when a page's words say somebody is trapped, stuck or entrapped;
    else "". Only the whole phrases of _NOBODY deny it: in doubt ("unknown if anyone is trapped") it counts."""
    t, breaks = _words(text)
    if _PRACTICE.search(t):
        return ""

    def cut(m) -> str:
        within = not any(m.start() < b < m.end() for b in breaks)
        ends = m["last"] is None or m.end() in breaks or m.end() == len(t)
        return "#" * len(m[0]) if within and ends else m[0]           # (its length kept: the clause ends stay put)

    t = _NOBODY.sub(cut, t)
    if not any(not _NOT_PEOPLE.search(t[:m.start()]) for m in _SOMEBODY.finditer(t)):
        return ""
    return "person trapped, elevator" if re.search(r"\belevator\b|\b(?:in|inside) (?:a |the )?lift\b", t) \
        else "person trapped"


def page_said(db, iid: int, monitor: str, at: float) -> None:
    """This page said more on the call (something worse, somebody trapped, the full department), announced at `at`: it
    is never split off to another event, unless that announcement is undone."""
    seen(db, iid, {f"{PAGE_SAID}:{monitor}": ""}, at)


def said_trapped(store, inc: dict, page_id: str) -> bool:
    """The call has it already: announced, this page heard before, or its type and first alert say so."""
    return "trapped" in known(store, inc, "radio") or store.one(
        "SELECT 1 AS x FROM incident_worse WHERE incident_id = ? AND step IN (?, ?)",
        (inc["id"], SOMEONE, f"{SOMEONE}:{page_id}")) is not None


def elsewhere(text: str, inc: dict) -> bool:
    """A stand-by or relocation page that doesn't say the open call's address or place."""
    from sizeup.cad.sources import street_part
    t = " ".join(re.sub(r"[.,;:]+(?= |$)", "", _norm(text)).split())
    if not _SENT_AWAY.search(t):
        return False
    for said in (inc.get("address"), inc.get("address_raw"), inc.get("place")):
        for part in re.split(r"\band\b|&", _norm(street_part(str(said or "")) or str(said or "").split(",")[0])):
            m = re.match(r"\s*(\d[\d-]*)?\s*(.*?)[ .,]*$", part.strip())
            number, street = (m[1] or ""), m[2]
            name = re.sub(rf"\s+(?:{SUFFIX})\.?$", "", street)
            if not name:
                continue
            words = " ".join(_DIRECTIONS.get(w, re.escape(w)) for w in name.split())
            if number and re.search(rf"\b{re.escape(number)} {words}\b", t):
                return False
            suffix = rf" (?:{SUFFIX})\b" if name != street else r"\b"
            for hit in re.finditer(rf"\b{words}{suffix}", t):
                other = re.search(r"(\d[\d-]*) *$", t[:hit.start()])
                if not (number and other and other[1] != number):
                    return False
    return True


def matches(text: str, typ: str = "", sub: str = "") -> list[tuple[str, str, str]]:
    """(step, the words that said it, their clause) for a page's words (one page, without its "60 Control page 14:31:"
    head). typ, sub: the call's, for "trapped"."""
    out: list[tuple[str, str, str]] = []
    t, breaks = _words(text)
    if _PRACTICE.search(t):
        return out

    def near(m, back: int, on: int) -> str:
        """The words around a match, the match too."""
        return " ".join(t[:m.start()].split()[-back:] + [m[0]] + t[m.end():].split()[:on])

    # what traps them may come from the call: a fire, a vehicle accident, a collapse, a water or technical rescue
    holds = typ in ("STRU", "MVF", "MVA", "BRUSH", "RESCUE") or bool(_HOLDS_PEOPLE.search(t))
    lifts = sub in ("ELEVATOR", "LIFT", "ANIMAL") or "LOCK" in sub
    m = None if _STOVE_OUT.search(t) else _said(_FIRE, t, breaks)
    if m is None and not _STOVE_OUT.search(t):
        seen = _said(_FIRE_SEEN, t, breaks)
        if seen and (_A_BUILDING.search(near(seen, 6, 6)) or not _NOT_A_BUILDING.search(near(seen, 6, 4))):
            m = seen
    if m:
        w = _said(_WORKING, t, breaks)
        out.append(("fire", (w or m)[0], near(m, 6, 6)))
    for m in _LEVEL.finditer(t):
        before = t[:m.start()]
        # ("the second alarm" alone may be one of two alarms: it takes its "has been transmitted")
        start = before[max((b for b in breaks if b <= m.start()), default=0):]
        said = _LEVEL_BEFORE.search(before) or _LEVEL_FIRST.fullmatch(start) or (start.strip() in ("the", "") and re.match(_TRANSMITTED, t[m.end():]))
        # ("transmitting second alarm for <town>")
        onward = _LEVEL_AFTER.match(t, m.end()) or (_ORDERED.search(before) and _FOR_PLACE.match(t, m.end()))
        if said and onward and not _NEGATOR.search(before) and not _TAKEN_BACK.match(t, m.end()):
            out.append((_LEVELS[m["n"]], m[0], near(m, 6, 6)))
    for step, pattern, unsure in (("arrest", _ARREST, None), ("gas", _GAS, _UNSURE), ("explosion", _EXPLOSION, _UNSURE)):
        m = _said(pattern, t, breaks, unsure)
        if m:
            out.append((step, m[0], near(m, 6, 6)))
    m = _said(_TRAPPED, t, breaks, unsure=_UNKNOWN)
    if m and holds and not lifts and not _NEVER_TRAPPED.search(near(m, 6, 6)) and not _NOT_PEOPLE.search(t[:m.start()]):
        out.append(("trapped", m[0], near(m, 6, 6)))
    return out


def word_steps(text: str, typ: str = "", sub: str = "") -> dict[str, str]:
    """{step: its label} that a page's words say (matches)."""
    out: dict[str, str] = {}
    for step, said, _ in matches(text, typ, sub):
        label = STEPS[step]
        if step == "fire" and _WORKING.fullmatch(said):
            label = "Working fire"
        elif step == "arrest":
            label = {"cpr": "CPR", "cardiac arrest": "Cardiac arrest"}.get(said, label)
        if out.get(step) != "Working fire":
            out[step] = label
    return out


def type_steps(typ: str, sub: str) -> dict[str, str]:
    """{step: its label} a type and subtype say by themselves."""
    if typ == "STRU":
        return {"fire": STEPS["fire"]}
    if typ == "HAZARD" and sub in ("GAS-LEAK", "GAS-LINE"):
        return {"gas": STEPS["gas"]}
    if (typ, sub) == ("ALS", "ECHO"):
        return {"arrest": "Cardiac arrest"}
    if (typ, sub) == ("MVA", "EXTRI"):
        return {"trapped": STEPS["trapped"]}
    return {}


def follow(typ: str, sub: str, new: dict, said: str = "") -> tuple[str, str] | None:
    """The type and subtype the call takes for these new steps, None: it keeps its own. said: the page's own
    structure fire subtype."""
    if "fire" in new:
        return None if typ == "STRU" else ("STRU", said)
    if "gas" in new and typ in ALARM_OR_INVEST:
        return ("HAZARD", "GAS-LEAK")
    if "arrest" in new and typ in ("", "BLS", "SERVICE", *ALARM_OR_INVEST):
        return ("ALS", "")
    if "trapped" in new and typ == "MVA" and sub != "EXTRI":
        return ("MVA", "EXTRI")
    return None


def known(store, inc: dict, by: str = "") -> set[str]:
    """The steps the call already has: its type's, and those announced or said by its first alert. by "" (a person's
    own change): those a correction cleared too. by a page or the county: not those the phones were never told."""
    out = set(type_steps(inc["type"], inc["subtype"]))
    rows = store.q("SELECT step, cleared_at, heard FROM incident_worse WHERE incident_id = ?", (inc["id"],))
    out |= {r["step"] for r in rows if not by or r["cleared_at"] is None}
    if by:
        out -= {r["step"] for r in rows if r["cleared_at"] is None and not r["heard"]}
    return out


def ours(store, inc: dict, typ: str) -> bool:
    """A call of ours, not a notice or a drill: what may be announced. By its type and address; only a card with no
    town goes by its "mutual aid" mark."""
    from sizeup.cad.sources import own_towns
    if inc["status"] not in OPEN or inc["type"] in NEVER_TYPES or typ in NEVER_TYPES:
        return False
    town = store.lists.event_town(inc)
    if town:
        if town.lower() not in own_towns() and "AIRPORT" not in (inc["type"], typ):
            return False
    elif str(inc.get("type_note") or "").lower().startswith("mutual aid"):
        return False
    return not store.notice(inc["id"])


def newly(store, inc: dict, found: dict, typ: str, by: str = "") -> dict[str, str]:
    """Of the steps found, the ones that make this open call worse, in STEPS' order. typ: the type it would now have."""
    if not found or not ours(store, inc, typ):
        return {}
    have = known(store, inc, by)
    return {k: found[k] for k in STEPS if k in found and k not in have
            and (k not in ("gas", "explosion") or inc["type"] in ALARM_OR_INVEST)}


def label(new: dict) -> str:
    words = list(new.values())
    return ", ".join([words[0], *(w if w == "CPR" else w[0].lower() + w[1:] for w in words[1:])])


def seen(db, iid: int, steps: dict, at: float, src: int | None = None) -> None:
    """Steps the call has without their being announced."""
    for step, said in steps.items():
        db.execute("INSERT OR IGNORE INTO incident_worse (incident_id, step, at, label, told, src) VALUES (?, ?, ?, ?, 0, ?)",
                   (iid, step, at, said, src))


def first_alert(db, iid: int, typ: str, sub: str, remarks: str, at: float) -> None:
    """A new event: what its own type and its first page say is heard with its alert."""
    found = type_steps(typ, sub)
    lines = pagenest.transcript([x for x in str(remarks or "").split("\n") if pagenest.PAGE_HEAD.match(x)][:1])
    for line in lines:
        found.update(word_steps(line, typ, sub))
    seen(db, iid, found, at)


def unheard(db, iid: int, typ: str, sub: str, at: float) -> None:
    """A second reading gave the card this type, silently: the phones were not told it."""
    for step, said in type_steps(typ, sub).items():
        db.execute("INSERT OR IGNORE INTO incident_worse (incident_id, step, at, label, told, heard) VALUES "
                   "(?, ?, ?, ?, 0, 0)", (iid, step, at, said))


def merged(db, card: int, into: int, typ: str, sub: str, at: float) -> None:
    """A page card folded into a call: what it said the phones heard with it."""
    db.execute("INSERT OR IGNORE INTO incident_worse (incident_id, step, at, label, told, heard, src) SELECT ?, step, at, "
               "label, 0, heard, ? FROM incident_worse WHERE incident_id = ? AND cleared_at IS NULL AND undone_at IS NULL",
               (into, card, card))
    seen(db, into, type_steps(typ, sub), at, src=card)


def corrects(db, inc: dict, typ: str, sub: str) -> bool:
    """A person's edit that puts the type right: another main type, or one without a step already announced. Picking
    a subtype is not."""
    if typ != inc["type"]:
        return True
    gone = set(type_steps(inc["type"], inc["subtype"])) - set(type_steps(typ, sub))
    return bool(gone) and any(r[0] in gone for r in db.execute(
        "SELECT step FROM incident_worse WHERE incident_id = ? AND told = 1 AND cleared_at IS NULL", (inc["id"],)))


def corrected(db, iid: int, at: float) -> None:
    """A person put the type right: what is said from now may announce again."""
    db.execute("UPDATE incident_worse SET cleared_at = ? WHERE incident_id = ? AND cleared_at IS NULL", (at, iid))
    db.execute("INSERT OR REPLACE INTO incident_worse_fixed (incident_id, at) VALUES (?, ?)", (iid, at))


def record(store, db, inc: dict, new: dict, at: float, by: str, operator: str, after: tuple[str, str],
           sounded: bool = False) -> None:
    """Inside the transaction that changes the call: the announcement, the upgrade, its timeline line and, for an
    automatic one (by: county | radio), its one-click undo. after: the type the call has now. sounded: the change made it
    an emergency, which sounds by itself. A step the console already showed only sounds the phones."""
    iid = inc["id"]
    phone = sounded or not (by == "county" and at - inc["created_at"] > LATE_S)
    shown = {r[0] for r in db.execute("SELECT step FROM incident_worse WHERE incident_id = ? AND told = 1 AND phone_at "
                                      "IS NULL AND cleared_at IS NULL AND undone_at IS NULL", (iid,))}
    if phone:
        for step in set(new) & shown:
            db.execute("UPDATE incident_worse SET phone_at = ?, heard = 1, label = ? WHERE incident_id = ? AND step = ?",
                       (at, label(new), iid, step))
        db.execute("INSERT OR REPLACE INTO incident_upgrades (incident_id, at) VALUES (?, ?)", (iid, at))
    fresh = {k: v for k, v in new.items() if k not in shown}
    if not fresh:
        return
    said = label(fresh)
    for step in fresh:
        db.execute("INSERT OR REPLACE INTO incident_worse (incident_id, step, at, label, told, heard, phone_at) VALUES "
                   "(?, ?, ?, ?, 1, ?, ?)", (iid, step, at, said, int(phone), at if phone else None))
    text = f"Now: {said}"
    if any(k.startswith(UPGRADE) for k in fresh):
        word, _, rest = said.partition(": ")
        if not rest:
            word, _, rest = said.partition(", ")
        text = f"{'Updated' if word == 'Update' else 'Upgraded'} {_hm(at)}" + (f": {rest}" if rest else "")
    store._event(db, iid, "auto" if by else "edit", text, operator, at=at)
    eid = db.execute("SELECT last_insert_rowid()").fetchone()[0]
    if by and db.execute("SELECT 1 FROM sqlite_master WHERE name = 'auto_steps'").fetchone():
        before = json.dumps({"type": inc["type"], "subtype": inc["subtype"], "emergency": inc["emergency"], "at": at,
                             "after": list(after)})
        db.execute("INSERT INTO auto_steps (incident_id, at, made_at, kind, source, ref, text, event_id) "
                   "VALUES (?, ?, ?, 'worse', ?, ?, ?, ?)", (iid, at, at, by, before, text, eid))


def _hm(at: float) -> str:
    from sizeup.cad.sources import _hm as hm
    return hm(at)


def upgrade_read(store, page_id: str) -> bool:
    """This upgrade page was acted on already (read twice, corrected later: once per page)."""
    return store.one("SELECT 1 AS x FROM page_upgrades WHERE page_id = ?", (str(page_id),)) is not None


def upgrade_seen(store, page_id: str, iid: int, own: bool = False) -> None:
    """Acted on, with no alert of its own (its own new card, an old page). own: iid is a card this page made."""
    with store.tx() as db:
        _mark(db, page_id, iid, store.clock(), own)


def _mark(db, page_id: str, iid: int, at: float, own: bool = False) -> None:
    db.execute("INSERT OR IGNORE INTO page_upgrades (page_id, incident_id, at, own) VALUES (?, ?, ?, ?)",
               (str(page_id), iid, at, int(own)))


def upgrade_cards(store, ids: list[int]) -> set[int]:
    """Of these events, the cards an upgrade page made (no call to join): their alert says Upgrade."""
    return {r["incident_id"] for r in store.q(
        "SELECT incident_id FROM page_upgrades WHERE own = 1 AND incident_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(ids)),))}


def upgraded(cad, iid: int, page_id: str, text: str, what: str, card: int | None = None, head: str = "Upgrade",
             always: bool = False, note: str = "", say_worse: bool = False, monitor: str = "") -> None:
    """A page says the open call grew ("upgrade of your last alarm"): it sounds again, saying so (the console, the
    phones: as a call that got worse), once per page. what: "full department response", the rigs named, or "". card:
    the page's own card being put on the call (its Undo takes the announcement back). say_worse: what makes it worse
    is the title ("Upgrade: Structure fire")."""
    store = cad.store
    if upgrade_read(store, page_id):
        return
    inc = store.incident(iid)
    now = store.clock()
    if inc["status"] not in OPEN or store.notice(iid):
        upgrade_seen(store, page_id, iid)
        return
    step = UPGRADE + str(page_id)
    found = newly(store, inc, word_steps(text, inc["type"], inc["subtype"]), inc["type"], "radio")
    head = "Upgrade" if found else head
    trapped = somebody_trapped(text) if cad.auto.mode() == "60control" else ""
    first = bool(trapped) and not said_trapped(store, inc, page_id)
    if trapped and not found:                              # "Update: Person trapped (Alarm · Commercial)", and it sounds
        full = "full department response"
        words = cad._with_call(iid, trapped)
        what = f"{full}, {words}" if full in what else words[0].upper() + words[1:]
        always = always or first
    said = f"{head}: {what}" if what else head
    if not always and not found and store.one("SELECT 1 AS x FROM incident_worse WHERE incident_id = ? AND step LIKE 'upgrade:%' AND "
                               "undone_at IS NULL AND at >= ?", (iid, now - UPGRADE_REPEAT_S)):
        upgrade_seen(store, page_id, iid)                  # the page sent out again, nothing worse in it
        return
    fields: dict = {}
    if not _hand_typed(store, cad.sources, inc):
        to = follow(inc["type"], inc["subtype"], found)
        if to:
            fields = {"type": to[0], "subtype": to[1], "type_note": ""}
        if not inc["emergency"] and head == "Upgrade":     # an "Update" alone makes nothing an emergency
            fields["emergency"] = 1
    flip = store.one("SELECT at, card_id, before FROM page_flips WHERE page_id = ?", (str(page_id),))
    if flip:                                               # read again: this page retyped it already
        card, before = card or flip["card_id"], json.loads(flip["before"])
    else:
        before = [inc["type"], inc["subtype"], inc["emergency"], inc["type_note"]]
        if fields:
            with store.tx() as db:
                db.execute("INSERT INTO page_flips (page_id, at, card_id, before) VALUES (?, ?, ?, ?)",
                           (str(page_id), now, card, json.dumps(before)))
    # the county's change sounded a moment ago (never this page's own retype)
    just = store.one("SELECT 1 AS x FROM incident_upgrades WHERE incident_id = ? AND at >= ? AND at < ?",
                     (iid, now - SAME_MOMENT_S, flip["at"] if flip else now + 1)) is not None
    after = store.update_incident(iid, fields, "Paging", log=False, announce=False) if fields else inc
    with store.tx() as db:
        if card is not None and (fields or flip):
            db.execute("INSERT OR REPLACE INTO incident_worse_follow (card_id, into_id, before, after) VALUES (?, ?, ?, ?)",
                       (card, iid, json.dumps(before), json.dumps([after["type"], after["subtype"]])))
        if just and not found and not always:                             # one alert: the one standing says upgrade too
            seen(db, iid, {**found, step: said}, now, src=card)
            db.execute("UPDATE incident_worse SET label = label || ', upgrade' WHERE incident_id = ? AND told = 1 AND "
                       "undone_at IS NULL AND phone_at >= ?", (iid, now - SAME_MOMENT_S))
            store._event(db, iid, "tones", f"Upgraded {_hm(now)}: {what or 'said on a page'}", "Paging", at=now)
        else:
            record(store, db, inc, {step: said, **found}, now, "radio", "Paging",
                   (after["type"], after["subtype"]))
            if card is not None:
                db.execute("UPDATE incident_worse SET src = ? WHERE incident_id = ? AND at = ? AND told = 1",
                           (card, iid, now))
        if say_worse and found:
            db.execute("UPDATE incident_worse SET label = ? WHERE incident_id = ? AND at = ? AND told = 1",
                       (f"Upgrade: {label(found)}", iid, now))
        if trapped:
            if found and "trapped" not in found:           # worse in another way: that, and this
                db.execute("UPDATE incident_worse SET label = label || ', ' || ? WHERE incident_id = ? AND at = ? AND "
                           "told = 1", (trapped, iid, now))
            seen(db, iid, {SOMEONE: trapped}, now, src=card)
        if monitor and (found or trapped or "full department" in what):
            page_said(db, iid, monitor, now)
        if note:                                           # "Page says <its address>": shown with the announcement
            db.execute("UPDATE incident_worse SET label = label || '. ' || ? WHERE incident_id = ? AND at = ? AND told = 1",
                       (note, iid, now))
            store._event(db, iid, "tones", note, "Paging", at=now)
        _mark(db, page_id, iid, now)                       # with the announcement: a refused write leaves it owed


def told(store, ids: list[int], phone: bool = False) -> dict[int, dict]:
    """{event id: {at, label}}: the latest announcement standing on each of those (phone: the one that sounded the
    phones, when it did)."""
    if not ids:
        return {}
    when = "phone_at" if phone else "at"
    rows = store.q(f"SELECT incident_id, {when} AS at, label FROM incident_worse WHERE told = 1 AND {when} IS NOT NULL AND "
                   "undone_at IS NULL AND cleared_at IS NULL AND incident_id IN (SELECT value FROM json_each(?)) "
                   f"ORDER BY {when}", (json.dumps(list(ids)),))
    return {r["incident_id"]: {"at": r["at"], "label": r["label"]} for r in rows}


def read_pages(store, pages, texts) -> None:
    """These pages' words have been read: another reading of one never sounds."""
    ids = [str(p) for p, t in zip(pages, texts) if p and str(t or "").strip()]
    if not ids or all(store.one("SELECT 1 AS x FROM incident_worse_pages WHERE page_id = ?", (p,)) for p in ids):
        return
    with store.tx() as db:
        # (a page older than FRESH_S never counts again, read or not: its row is done with)
        db.execute("DELETE FROM incident_worse_pages WHERE at < ?", (store.clock() - FRESH_S,))
        db.executemany("INSERT OR IGNORE INTO incident_worse_pages (page_id, at) VALUES (?, ?)",
                       [(p, store.clock()) for p in ids])


def _hand_typed(store, sources, inc: dict) -> bool:
    return inc["source"] == "manual" or "type" in sources.manual(inc["id"])


def undo(cad, inc: dict, step: dict, operator: str) -> None:
    """The one-click undo of an automatic "Now: ...": the announcement taken back, and the call's type as it was when it
    is still the one this step set (never over a person's later choice; a later step standing keeps its type). The step
    stays said: it is never announced again."""
    store = cad.store
    iid = inc["id"]
    before = json.loads(step["ref"])
    at = before["at"]
    later = store.one("SELECT 1 AS x FROM incident_worse WHERE incident_id = ? AND told = 1 AND undone_at IS NULL AND "
                      "cleared_at IS NULL AND at > ?", (iid, at))
    fixed = store.one("SELECT 1 AS x FROM incident_worse_fixed WHERE incident_id = ? AND at >= ?", (iid, at))
    if not later and not fixed and [inc["type"], inc["subtype"]] == before["after"]:
        undone = [json.loads(r["ref"]) for r in store.q(
            "SELECT ref FROM auto_steps WHERE incident_id = ? AND kind = 'worse' AND undone_at IS NOT NULL "
            "ORDER BY id DESC", (iid,))]
        for u in undone:                         # an earlier step already undone: back past it too
            if u["after"] == [before["type"], before["subtype"]]:
                before = u
        back = {k: before[k] for k in ("type", "subtype", "emergency") if before[k] != inc[k]}
        if not (before["type"] or inc["status"] == "queued"):
            back.pop("type", None)                     # (an accepted call keeps a type)
            back.pop("subtype", None)
        if back:
            store.update_incident(iid, back, operator, announce=False)
            cad.sources.mark_manual(iid, ["type"], operator)
    with store.tx() as db:
        db.execute("UPDATE incident_worse SET undone_at = ? WHERE incident_id = ? AND at = ? AND (told = 1 OR step "
                   "LIKE ?)", (store.clock(), iid, at, f"{PAGE_SAID}:%"))


def on_page(cad, iid: int, incident, f: dict, card: int | None = None) -> None:
    """A page's words on an open call (incident: the monitor's; f: the page's own fields). Each page once. card: the
    page's own card being put on the call (its Undo takes back what these words did)."""
    store = cad.store
    inc = store.incident(iid)
    now = store.clock()
    texts = list(getattr(incident, "page_text", None) or [])
    starts = list(getattr(incident, "page_starts", None) or []) or [incident.opened] * len(texts)
    pages = list(getattr(incident, "pages", None) or [])
    fixed = store.one("SELECT at FROM incident_worse_fixed WHERE incident_id = ?", (iid,))
    found: dict[str, str] = {}
    for page, text, start in zip(pages, texts, starts):
        if store.one("SELECT 1 AS x FROM incident_worse_pages WHERE page_id = ?", (str(page),)):
            continue
        if read_upgrade(text) == UPGRADE_SAID and not upgrade_read(store, page):
            continue                                       # its upgrade says it, once (upgraded())
        if now - start <= FRESH_S and not (fixed and start <= fixed["at"]) and not assess(text) and not elsewhere(text, inc):
            for step, said in word_steps(text, inc["type"], inc["subtype"]).items():
                if found.get(step) != "Working fire":
                    found[step] = said
    said = f.get("subtype") or "" if f.get("type") == "STRU" else ""
    new = apply(cad, inc, found, "radio", "Paging", said=said)
    if new:                                                # announced: the page said more here
        row = store.one("SELECT at FROM incident_worse WHERE incident_id = ? AND step = ? AND told = 1", (iid, new[0]))
        if row:
            with store.tx() as db:
                page_said(db, iid, str(incident.id), row["at"])
    if card is not None:
        _from_card(store, inc, card, found)


def _from_card(store, before: dict, card: int, found: dict) -> None:
    """The steps just announced and the type change they made are the card's (unmerge takes them off)."""
    iid = before["id"]
    after = store.incident(iid)
    with store.tx() as db:
        for step in found:
            db.execute("UPDATE incident_worse SET src = ? WHERE incident_id = ? AND step = ? AND told = 1 AND src IS NULL",
                       (card, iid, step))
        if [after["type"], after["subtype"], after["emergency"]] != [before["type"], before["subtype"], before["emergency"]]:
            now = json.dumps([after["type"], after["subtype"]])
            if not db.execute("UPDATE incident_worse_follow SET after = ? WHERE card_id = ? AND into_id = ?",
                              (now, card, iid)).rowcount:
                db.execute("INSERT OR REPLACE INTO incident_worse_follow (card_id, into_id, before, after) VALUES "
                           "(?, ?, ?, ?)", (card, iid, json.dumps([before["type"], before["subtype"], before["emergency"],
                                                                   before["type_note"]]), now))


def apply(cad, inc: dict, found: dict, by: str, operator: str, said: str = "") -> list[str]:
    """The steps found, written on the call: announced when they make it worse, its type following unless a person
    set it (then only the announcement). -> the steps announced."""
    store = cad.store
    iid = inc["id"]
    if store.one("SELECT 1 AS x FROM page_merges WHERE card_id = ? AND nested = 1", (iid,)):
        return []                  # (a card shown inside another call: not surely its own words)
    new = newly(store, inc, found, inc["type"], by)
    if not new:
        return []
    fields: dict = {}
    if not _hand_typed(store, cad.sources, inc):
        to = follow(inc["type"], inc["subtype"], new, said)
        if to:
            fields = {"type": to[0], "subtype": to[1], "type_note": ""}
        if not inc["emergency"]:
            fields["emergency"] = 1
    store.update_incident(iid, fields, operator, log=False, worse=new, by=by)
    return list(new)


def follow_card(cad, inc: dict, card: dict, lines) -> None:
    """A page's own card folded into the call it was about: what it said the phones heard with the card, so the call's
    type follows and nothing is said again. Kept for unmerge."""
    store = cad.store
    iid = inc["id"]
    typ, sub = card.get("type") or "", card.get("subtype") or ""
    found = type_steps(typ, sub)
    for line in pagenest.transcript(lines)[:1]:
        found.update(word_steps(line, typ, sub))
    for r in store.q("SELECT step, label FROM incident_worse WHERE incident_id = ? AND told = 1 AND undone_at IS NULL "
                     "AND cleared_at IS NULL", (card["id"],)):
        found[r["step"]] = r["label"]
    if not found or not ours(store, inc, inc["type"]):
        return
    with store.tx() as db:
        seen(db, iid, found, store.clock(), src=card["id"])
    if _hand_typed(store, cad.sources, inc):
        return
    if inc["type"] not in ALARM_OR_INVEST:
        found = {k: v for k, v in found.items() if k not in ("gas", "explosion")}
    to = follow(inc["type"], inc["subtype"], found, sub if typ == "STRU" else "")
    if to:
        after = store.update_incident(iid, {"type": to[0], "subtype": to[1], "type_note": ""}, "Paging", log=False,
                                      announce=False)
        with store.tx() as db:
            db.execute("INSERT OR REPLACE INTO incident_worse_follow (card_id, into_id, before, after) VALUES (?, ?, ?, ?)",
                       (card["id"], iid, json.dumps([inc["type"], inc["subtype"], inc["emergency"], inc["type_note"]]),
                        json.dumps([after["type"], after["subtype"]])))


def unmerge(cad, into: int, card: int) -> None:
    """The merge undone: the steps the card brought are off the call, and its type is as it was before them unless
    something changed it since."""
    store = cad.store
    row = store.one("SELECT before, after FROM incident_worse_follow WHERE card_id = ? AND into_id = ?", (card, into))
    with store.tx() as db:
        db.execute("DELETE FROM incident_worse WHERE incident_id = ? AND src = ?", (into, card))
        db.execute("DELETE FROM incident_worse_follow WHERE card_id = ?", (card,))
    if row is None:
        return
    inc = store.incident(into)
    if [inc["type"], inc["subtype"]] != json.loads(row["after"]) or inc["status"] not in OPEN \
            or "type" in cad.sources.manual(into):
        return
    typ, sub, emergency, note = json.loads(row["before"])
    store.update_incident(into, {"type": typ, "subtype": sub, "emergency": emergency, "type_note": note}, "Paging",
                          log=False, announce=False)
